"""뉴스 RSS 직접 수집: 봇이 켜져 있는 동안 정해진 간격으로 피드를 읽어 data/news_feed.json 에 쌓는다.

- 수집 스크립트(Apps Script)와 슬랙 채널 기록은 보완용으로 계속 읽는다(indexer가 주소로 합침).
- 매체별 간격과 건수: GeekNews 30분(피드 전체), 인공지능신문 30분(최신 50건), AI타임스 60분(최신 40건).
  GeekNews 피드는 한 번에 최대 20건(약 6시간분)이고 인자로 늘릴 수 없어서 자주 읽는다.
- 정리(digest) 직전에는 간격과 상관없이 전부 한 번씩 강제로 읽는다(poll_once(force=True)).
- 기사 기준 시각은 '처음 본 시각'이다. 한 매체를 처음 읽을 때는 기존 글이 쏟아져 들어오는 것을 막으려고
  발행 시각을 쓴다(과거 글로 취급).
"""
import html
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree as ET

import requests

from src import config
from src.common.text import norm_text
from src.sources import web

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Feed:
    name: str            # source_name (AI TIMES / 인공지능신문 / GeekNews)
    url: str
    kind: str            # "rss" | "atom"
    interval_min: int
    max_items: int
    host: str = ""       # 기사 주소를 통일할 때 쓰는 도메인(AI타임스 계열)


FEEDS = [
    Feed("GeekNews", "https://news.hada.io/rss/news", "atom", 30, 20),
    Feed("인공지능신문", "https://www.aitimes.kr/rss/allArticle.xml", "rss", 30, 50, host="www.aitimes.kr"),   # 전체 기사 피드(섹션 피드 S1N4는 기사의 약 4%만 담는다)
    Feed("AI TIMES", "https://www.aitimes.com/rss/allArticle.xml", "rss", 60, 40, host="www.aitimes.com"),
]
SUMMARY_MAX = 300
_lock = threading.Lock()
_last_try: dict[str, float] = {}
_blocked_until: dict[str, float] = {}      # 매체 → 이 시각(monotonic)까지 요청하지 않음(차단·과다 요청 응답을 받았을 때)
_backoff: dict[str, int] = {}
BACKOFF_STATUS = {403, 429, 503}
BACKOFF_START_MIN, BACKOFF_MAX_MIN = 60, 720


class Blocked(RuntimeError):
    """차단이나 요청 과다로 보이는 응답(HTTP 403/429/503)."""


# ---------------------------------------------------------------- 파싱
def _strip_html(s: str) -> str:
    s = re.sub(r"</(li|p|div|br)\s*>|<br\s*/?>", " ", s or "", flags=re.I)
    return norm_text(html.unescape(re.sub(r"<[^>]*>", " ", s)))


def _safe_root(content: bytes) -> ET.Element:
    head = content[:2000].lower()
    if b"<!doctype" in head or b"<!entity" in content[:20000].lower():      # 외부 입력의 엔티티 확장(XML 폭탄) 차단
        raise ValueError("DOCTYPE/ENTITY가 있는 피드는 읽지 않습니다")
    return ET.fromstring(content)


def _epoch(s: str | None) -> int:
    if not s:
        return 0
    s = s.strip()
    try:
        return int(parsedate_to_datetime(s).timestamp())                   # RSS: RFC 822
    except (TypeError, ValueError):
        pass
    try:
        return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())   # Atom: ISO 8601
    except ValueError:
        return 0


def parse_feed(content: bytes, feed: Feed) -> list[dict]:
    """피드 본문 → 항목 목록(최신순 그대로). 읽지 못하는 항목은 건너뛴다."""
    root = _safe_root(content)
    out: list[dict] = []
    if feed.kind == "atom":
        for e in root.findall(".//{*}entry"):
            title = (e.findtext("{*}title") or "").strip()
            ident = (e.findtext("{*}id") or "") + " " + " ".join(l.get("href", "") for l in e.findall("{*}link"))
            m = re.search(r"topic\?id=(\d+)", ident)
            if not title or not m:
                continue
            out.append({"title": norm_text(html.unescape(title)), "url": f"https://news.hada.io/topic?id={m[1]}",
                        "summary": _strip_html(e.findtext("{*}content") or e.findtext("{*}summary") or "")[:SUMMARY_MAX],
                        "published_epoch": _epoch(e.findtext("{*}published") or e.findtext("{*}updated")), "source_name": feed.name})
    else:
        for it in root.iter("item"):
            title = (it.findtext("title") or "").strip()
            m = re.search(r"idxno=(\d+)", it.findtext("link") or "")
            if not title or not m:
                continue
            desc = _strip_html(it.findtext("description") or "")
            out.append({"title": norm_text(html.unescape(title)), "url": f"https://{feed.host}/news/articleView.html?idxno={m[1]}",
                        "summary": desc[:SUMMARY_MAX], "published_epoch": _epoch(it.findtext("pubDate")), "source_name": feed.name})
    return out


# ---------------------------------------------------------------- 저장소
def _path():
    return config.DATA_DIR / "news_feed.json"


def load_store() -> dict:
    try:
        st = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    st.setdefault("items", {})
    st.setdefault("seeded", {})
    return st


def _save_store(st: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)                                              # 쓰는 도중 꺼져도 기존 파일이 깨지지 않게


def load_items() -> list[dict]:
    """저장된 항목 전부(indexer용). collected_epoch가 기준 시각."""
    return list(load_store()["items"].values())


# ---------------------------------------------------------------- 수집
def _fetch(feed: Feed) -> bytes:
    if not web.robots_allows(feed.url):
        raise RuntimeError("robots.txt에서 허용되지 않음")
    web.polite_wait(feed.url)                       # robots.txt의 Crawl-delay(AI타임스 30초)를 지킨다
    r = requests.get(feed.url, timeout=config.HTTP_TIMEOUT_SEC, headers={"User-Agent": config.HTTP_USER_AGENT})
    if r.status_code in BACKOFF_STATUS:
        raise Blocked(f"HTTP {r.status_code}")
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    return r.content


def poll_once(*, force: bool = False, now: float | None = None) -> dict[str, int]:
    """간격이 지난 피드(force면 전부)를 읽어 새 항목을 저장한다. {매체: 새 항목 수, 실패는 -1, 건너뜀은 생략}."""
    now = time.time() if now is None else now
    cutoff = now - config.FEED_RETENTION_DAYS * 86400
    result: dict[str, int] = {}
    with _lock:
        st, changed = load_store(), False
        for feed in FEEDS:
            mono = time.monotonic()
            if mono < _blocked_until.get(feed.name, 0):
                continue                                             # 차단 응답 뒤에는 강제 갱신(force)도 후퇴가 끝날 때까지 요청하지 않는다
            if not force and mono - _last_try.get(feed.name, -1e12) < feed.interval_min * 60:
                continue
            _last_try[feed.name] = mono                                  # 실패해도 간격을 지켜 사이트를 두드리지 않는다
            try:
                items = parse_feed(_fetch(feed), feed)[: feed.max_items]
            except Blocked as e:
                mins = min(_backoff.get(feed.name, BACKOFF_START_MIN // 2) * 2, BACKOFF_MAX_MIN)
                _backoff[feed.name] = mins
                _blocked_until[feed.name] = mono + mins * 60
                log.warning("RSS 요청이 거부되어 %d분 동안 쉽니다 %s: %s", mins, feed.name, e)
                result[feed.name] = -1
                continue
            except Exception as e:
                log.warning("RSS 수집 실패 %s: %s", feed.name, type(e).__name__)
                result[feed.name] = -1
                continue
            _backoff.pop(feed.name, None)
            first = st["seeded"].get(feed.name) != feed.url          # 처음 읽는 매체이거나 읽는 주소가 바뀌었을 때(밀려 들어오는 옛 글을 지금 시각으로 찍지 않으려고 발행 시각을 쓴다)
            new = 0
            for it in items:
                if it["url"] in st["items"]:
                    continue
                pub = it["published_epoch"] or now
                if pub < cutoff:
                    continue                                              # 발행이 보관 기한보다 오래된 글은 새 글이 아니므로 저장하지 않는다(매번 새 글로 되살아나는 것 방지)
                st["items"][it["url"]] = {**it, "collected_epoch": int(min(pub, now) if first else now)}
                new += 1
            st["seeded"][feed.name] = feed.url
            changed = changed or new > 0 or first
            result[feed.name] = new
        stale = [u for u, v in st["items"].items() if v.get("collected_epoch", 0) < cutoff]
        for u in stale:
            del st["items"][u]
        if changed or stale:
            _save_store(st)
    if any(v > 0 for v in result.values()):
        log.info("RSS 새 항목: %s", {k: v for k, v in result.items() if v > 0})
    return result


def poll_loop(stop: threading.Event | None = None, tick: int = 60) -> None:
    """봇이 켜져 있는 동안 백그라운드로 돈다. 시작하자마자 한 번 읽고, 이후 매체별 간격마다 읽는다."""
    stop = stop or threading.Event()
    log.info("뉴스 RSS 수집 켜짐: %s", ", ".join(f"{f.name} {f.interval_min}분/{f.max_items}건" for f in FEEDS))
    while not stop.is_set():
        try:
            poll_once()
        except Exception:
            log.exception("RSS 수집 루프 오류")
        stop.wait(tick)
