"""정기 소식 게시: 평일 오전·점심·오후에 그 시간대에 새로 들어온 기사를 정리해 소식 채널에 올린다.

- 순위를 매기지 않는다. 같은 사건을 다룬 기사가 2건 이상인 이슈만 모델로 요약하고, 나머지는 제목·링크만 나열한다.
  (기사 수와 매체 수는 센 값 그대로 보여 주며 "중요하다"고 판단하지 않는다.)
- 수집 스크립트(Apps Script)는 시트에만 기록하고, 슬랙에 올리는 일은 이 모듈이 한다.
- 이슈 요약은 질문에 답할 때와 같은 방식(src/news/flow.py)을 쓴다.
- 여러 대에서 중복 게시하지 않도록 기본은 꺼져 있다(config.DIGEST_ENABLED).
"""
import json
import logging
import re
import threading
import time
from collections import Counter
from datetime import datetime, timedelta

import numpy as np

from src import config, llm, slack_io
from src.common.text import escape_slack, kst_now
from src.news import cluster as cl
from src.news import flow
from src.rag import indexer
from src.sources import feeds
from src.rag.store import get_store

log = logging.getLogger(__name__)

MAX_LOOKBACK_H = 72          # 봇이 오래 꺼져 있었어도 이 시간보다 이전 기사는 고르지 않는다(금요일 저녁 → 월요일 아침이 약 63시간)
RETRY_SEC = 600


# ---------------------------------------------------------------- 상태 (중복 게시 방지)
def _state_path():
    return config.DATA_DIR / "digest_state.json"


def load_state() -> dict:
    try:
        return json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"done": {}, "posted_urls": [], "last_headline_epoch": 0}


def save_state(st: dict) -> None:
    days = sorted(st.get("done", {}))[-14:]                      # 오래된 날짜는 정리
    st["done"] = {d: st["done"][d] for d in days}
    st["posted_urls"] = st.get("posted_urls", [])[-600:]
    _state_path().parent.mkdir(parents=True, exist_ok=True)
    _state_path().write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")


def _jobs() -> list[tuple[str, str, int, int]]:
    """(키, 라벨, 시, 분) 시각순."""
    return sorted(config.DIGEST_SLOTS, key=lambda j: (j[2], j[3]))


def previous_slot_time(job: str, now: datetime) -> datetime:
    """이 작업 바로 앞의 예정 시각. 오전이면 직전 평일의 마지막 정리 시각(월요일 아침은 금요일 오후)."""
    jobs = _jobs()
    idx = next(i for i, j in enumerate(jobs) if j[0] == job)
    if idx > 0:
        _k, _l, h, m = jobs[idx - 1]
        return now.replace(hour=h, minute=m, second=0, microsecond=0)
    _k, _l, h, m = jobs[-1]
    d = now - timedelta(days=1)
    while d.weekday() not in config.DIGEST_WEEKDAYS:
        d -= timedelta(days=1)
    return d.replace(hour=h, minute=m, second=0, microsecond=0)


def due_jobs(now: datetime, done: set[str]) -> list[str]:
    """지금 해야 할 작업. 평일, 예정 시각 이후 DIGEST_LATE_MIN분 이내, 아직 하지 않은 것만(시각순)."""
    if now.weekday() not in config.DIGEST_WEEKDAYS:
        return []
    out = []
    for key, _label, h, m in _jobs():
        at = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if at <= now <= at + timedelta(minutes=config.DIGEST_LATE_MIN) and key not in done:
            out.append(key)
    return out


# ---------------------------------------------------------------- 기사 읽기
def collect(since_epoch: int, until_epoch: int) -> tuple[list[dict], np.ndarray | None]:
    store = get_store("news")
    where = {"$and": [{"published_epoch": {"$gte": int(since_epoch)}}, {"published_epoch": {"$lte": int(until_epoch)}}]}
    got = store.get(where=where, include=["embeddings", "metadatas"])
    metas = got["metadatas"]
    if metas is None or len(metas) == 0:
        return [], None
    keep = [i for i, m in enumerate(metas) if indexer.is_news_title(m.get("title", ""))]
    if not keep:
        return [], None
    return [metas[i] for i in keep], np.array(got["embeddings"])[keep]


# ---------------------------------------------------------------- 메시지 만들기
# 매체 성격에 따른 구역. 분류가 아니라 출처(매체)와 수집 때 정해 둔 AI 관련 여부(ai_related)만 쓴다.
SECTIONS = [
    ("news", "📰 *AI 뉴스*  (AI타임스·인공지능신문)"),
    ("community", "🛠 *개발자 커뮤니티*  (GeekNews 중 AI 관련)"),
    ("dev", "🧩 *개발 일반*  (GeekNews 중 AI와 무관한 글)"),
]
BODY_MAX = {"news": 3, "community": 3, "dev": 3}            # 구역별 본문 기사별 한 줄 요약 수(나머지는 스레드 목록에만). 한 구역이 다른 구역을 밀어내지 않게
ONE_LINE_CHARS = {"news": 110, "community": 160, "dev": 160}   # GeekNews 설명은 핵심 목록이라 더 길게 싣는다
THREAD_LIST_MAX = 150         # 스레드 기사 목록의 안전 상한(월요일 아침 등). 넘치면 개수만 알린다


def _group(labels) -> list[list[int]]:
    groups: dict[int, list[int]] = {}
    for i, lb in enumerate(labels):
        groups.setdefault(lb, []).append(i)
    return list(groups.values())


def period_message(context: list[dict], emb, new_urls: set[str], posted: set[str], now_epoch: float,
                   label: str, day) -> tuple[str | None, str | None, list[str]]:
    """그 시간대의 새 기사를 정리한다. (본문, 스레드 답글 또는 None, 소화한 URL들).

    context: 오늘 기사 전체(새 기사 + 앞선 시간대 기사). 같은 사건이 시간대를 걸쳐도 한 이슈로 묶기 위해 함께 군집화한다.
    정렬은 점수가 아니라 센 값(기사 수 → 매체 수 → 최신)만 쓴다.
    """
    if not new_urls:
        return None, None, []
    groups = _group(cl.cluster_embeddings(np.array(emb)))
    clusters, earlier_of = [], {}
    for members in groups:
        new_members = [i for i in members if context[i]["url"] in new_urls]
        if not new_members:
            continue                                    # 새 기사가 없는 이슈는 이미 앞서 다룸
        c = cl.Cluster(members=new_members, n_articles=len(new_members),
                       n_sources=len({context[i].get("source_name", "") for i in new_members}),
                       newest_epoch=max(int(context[i].get("published_epoch", 0)) for i in new_members))
        earlier_of[id(c)] = len(members) - len(new_members)     # 앞선 시간대의 같은 사건 기사 수(표시에만 사용, 요약·목록에는 쓰지 않음)
        clusters.append(c)
    clusters.sort(key=lambda c: (-c.n_articles, -c.n_sources, -c.newest_epoch))
    def has_ai(c: cl.Cluster) -> bool:
        return any(context[i].get("ai_related", True) for i in c.members)

    multi = [c for c in clusters if c.n_articles >= 2 and has_ai(c)]      # AI와 무관한 글끼리의 묶음은 모델로 요약하지 않는다
    shown, rest_multi = multi[: config.DIGEST_MAX_ISSUES], multi[config.DIGEST_MAX_ISSUES:]
    singles = [c for c in clusters if c.n_articles == 1 or not has_ai(c)]

    blocks, _ = flow.render_issues(shown, context, fetch_max=config.DIGEST_BODY_FETCH_MAX,
                                   budget_sec=config.DIGEST_FETCH_BUDGET_SEC)
    for k, c in enumerate(shown):
        kinds = {"community" if context[i].get("source_name") == "GeekNews" else "news" for i in c.members}
        tag = "🔀 언론 + 개발자 커뮤니티가 함께 다룸" if kinds == {"news", "community"} else ("🛠 개발자 커뮤니티" if kinds == {"community"} else "")
        if tag:
            blocks[k] = re.sub(r"^(\d+\. )", r"\1[" + tag + "] ", blocks[k], count=1)
        if earlier_of[id(c)]:
            blocks[k] += f"\n   _앞선 정리에서 다룬 같은 사건 기사 {earlier_of[id(c)]}건 있음_"

    n_new = len(new_urls)
    srcs = " · ".join(f"{s} {n}건" for s, n in Counter(
        context[i].get("source_name", "") for c in clusters for i in c.members).most_common())
    head = f"{label} *뉴스 정리* · {day:%m/%d}  (새 기사 {n_new}건 → 이슈 {len(clusters)}개 · {srcs})"
    parts = [head]
    if blocks:
        parts.append("*같은 사건을 여러 기사가 다룬 이슈*  (2건 이상 다룬 것만 모델이 요약)\n\n" + "\n\n".join(blocks))

    def art(i: int) -> str:
        m = context[i]
        return f"• <{m['url']}|{escape_slack(m['title'])[:55]}> ({m.get('source_name', '')})"

    def is_ai(c: cl.Cluster) -> bool:
        return any(indexer.AI_KEYWORDS.search(f"{context[i]['title']} {context[i].get('summary', '')}") for i in c.members)

    # 이슈로 묶이지 않은(또는 상한을 넘긴) 기사들: 구역별 기사별 한 줄 요약의 대상.
    # 순위가 아니라 분류 — AI 뉴스 구역은 AI 키워드가 있는 기사를 앞에 두고(숨기지는 않음), 그 안에서는 최신순.
    def section_of(i: int) -> str:
        m = context[i]
        if m.get("source_name") == "GeekNews":
            return "community" if m.get("ai_related", True) else "dev"
        return "news"

    def kw(i: int) -> bool:
        return bool(indexer.AI_KEYWORDS.search(f"{context[i]['title']} {context[i].get('summary', '')}"))

    def pub(i: int) -> int:
        return -int(context[i].get("published_epoch", 0))

    rest_all = [i for c in rest_multi + singles for i in c.members]
    by_sec = {k: sorted([i for i in rest_all if section_of(i) == k], key=(lambda i: (not kw(i), pub(i))) if k == "news" else pub)
              for k, _t in SECTIONS}
    follow = {context[i]["url"] for c in rest_multi + singles if earlier_of.get(id(c)) for i in c.members}

    def one_line(i: int, sec: str) -> str:
        m = context[i]
        summ = re.sub(r"[*_`~]", "", (m.get("summary") or "")).strip()      # 설명 안의 마크다운이 슬랙에서 굵은 글씨 등으로 보이지 않게
        summ = summ if summ and "요약 정보가 없습니다" not in summ else ""
        lim = ONE_LINE_CHARS[sec]
        summ = (summ[:lim].rstrip() + "…") if len(summ) > lim else summ
        return f"• *{escape_slack(m['title'])[:60]}*" + (f" — {escape_slack(summ)}" if summ else "") + f" ({m.get('source_name', '')})"

    for key, title in SECTIONS:
        idx = by_sec[key]
        if not idx:
            continue
        shown_idx, more = idx[:BODY_MAX[key]], idx[BODY_MAX[key]:]
        parts.append(title + "\n" + "\n".join(one_line(i, key) for i in shown_idx)
                     + (f"\n_외 {len(more)}건은 스레드에서 확인하세요_" if more else ""))
    if not blocks and not rest_all:
        parts.append("_이 시간대에 새 기사가 없었습니다._")

    # 스레드: ① 같은 사건 이슈에 쓴 기사(구성 기사 전부) ② 구역별 나머지 기사 전체(링크)
    thread_parts = []
    if shown:
        used_lines = []
        for k, c in enumerate(shown):
            m = re.search(r"\*(.+?)\* —", blocks[k])
            used_lines.append(f"{k + 1}. *{m[1] if m else escape_slack(context[c.members[0]]['title'])}* (기사 {c.n_articles}건)")
            used_lines += ["   " + art(i) for i in sorted(c.members, key=pub)]
        thread_parts.append(f"*이슈 요약에 사용한 기사* ({sum(c.n_articles for c in shown)}건)\n" + "\n".join(used_lines))
    budget = THREAD_LIST_MAX
    for key, title in SECTIONS:
        idx = by_sec[key]
        if not idx:
            continue
        lines = [art(i) + (" · 앞선 정리와 이어지는 사건" if context[i]["url"] in follow else "") for i in idx[:max(budget, 0)]]
        budget -= len(lines)
        omitted = len(idx) - len(lines)
        if omitted > 0:
            lines.append(f"_외 {omitted}건은 생략(시트에서 확인)_")
        thread_parts.append(f"{title.split('  (')[0]} 기사 목록 ({len(idx)}건)\n" + "\n".join(lines))
    thread = "\n\n".join(thread_parts) or None
    if thread:
        parts.append("_기사 링크는 스레드에 있습니다. 기사 수·매체 수는 센 값이며 중요도 순위가 아닙니다._")
    used = [context[i]["url"] for c in clusters for i in c.members]
    return "\n\n".join(parts), thread, used


# ---------------------------------------------------------------- 실행
def post(client, text: str, thread_text: str | None = None) -> None:
    cid = indexer.channel_id("news")
    if not cid:
        raise RuntimeError("소식 채널을 찾지 못했습니다(봇이 채널에 초대되어 있는지 확인)")
    first = None
    for chunk in slack_io.split_message(text):
        r = client.chat_postMessage(channel=cid, text=chunk, unfurl_links=False, unfurl_media=False)
        first = first or r["ts"]
    for chunk in slack_io.split_message(thread_text or "") if thread_text else []:
        client.chat_postMessage(channel=cid, thread_ts=first, text=chunk, unfurl_links=False, unfurl_media=False)


def build(job: str, now: datetime | None = None, state: dict | None = None) -> tuple[str | None, str | None, list[str]]:
    """작업 이름 → (본문, 스레드 답글, 소화한 URL들). 읽기 전용(슬랙에 쓰지 않고 상태도 바꾸지 않음)."""
    now = now or kst_now()
    st = state if state is not None else load_state()
    now_epoch = now.timestamp()
    label = next((l for k, l, *_ in config.DIGEST_SLOTS if k == job), None)
    if label is None:
        raise ValueError(f"알 수 없는 작업: {job}")
    sched = previous_slot_time(job, now).timestamp()                       # 직전 예정 시각
    last = st.get("last_headline_epoch") or 0
    # 직전 정리를 건너뛰었으면(봇이 꺼져 있었음) 마지막 게시 이후부터 따라잡는다. 이미 올린 기사는 posted로 걸러진다.
    since = max(min(sched, last) if last else sched, now_epoch - MAX_LOOKBACK_H * 3600)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    posted = set(st.get("posted_urls", []))
    context, emb = collect(min(since, day_start), now_epoch)
    if not context:
        return None, None, []
    new_urls = {m["url"] for m in context if int(m.get("published_epoch", 0)) > since and m["url"] not in posted}
    return period_message(context, emb, new_urls, posted, now_epoch, label, now.date())


def run_job(job: str, client=None, *, do_post: bool = True, refresh: bool = True, now: datetime | None = None,
            schedule_only: bool = False) -> str | None:
    """작업 하나를 실행한다. do_post=False면 메시지만 만들어 돌려준다(상태 변경 없음)."""
    now = now or kst_now()
    if refresh:
        try:
            feeds.poll_once(force=True)         # 요약 전에 모든 피드를 한 번씩 새로 읽어 최신 기사로 정리한다
        except Exception:
            log.exception("정리 직전 RSS 갱신 실패, 기존 저장분으로 진행")
        ok, msg = indexer.refresh_channel("news")
        if not ok:
            log.warning("정기 게시 전 소식 갱신 실패, 기존 인덱스로 진행: %s", msg)
    st = load_state()
    text, thread, used = build(job, now, {} if schedule_only else st)       # 과거 시점 미리보기(--at)는 저장된 게시 기록을 무시
    if not do_post:
        return (text + ("\n\n— 스레드 답글 —\n" + thread if thread else "")) if text else None
    if text:
        post(client, text, thread)
        st["posted_urls"] = st.get("posted_urls", []) + used
        st["last_headline_epoch"] = int(now.timestamp())
        log.info("정기 게시 완료: %s (%d자)", job, len(text))
    else:
        log.info("정기 게시 건너뜀(새 기사 없음): %s", job)
    st.setdefault("done", {}).setdefault(now.date().isoformat(), []).append(job)
    save_state(st)
    return text


def scheduler_loop(client, lock: threading.Lock, stop: threading.Event | None = None, tick: int = 30) -> None:
    """백그라운드 스레드로 돌며 예정 시각이 되면 게시한다. 실패하면 RETRY_SEC 뒤에 다시 시도(늦은 허용 시간 안에서)."""
    stop = stop or threading.Event()
    last_try: dict[str, float] = {}
    log.info("정기 소식 게시 켜짐: 평일 %s",
             ", ".join(f"{h:02d}:{m:02d}" for _k, _l, h, m in _jobs()))
    while not stop.is_set():
        try:
            now = kst_now()
            done = set(load_state().get("done", {}).get(now.date().isoformat(), []))
            for job in due_jobs(now, done):
                if time.monotonic() - last_try.get(job, -1e9) < RETRY_SEC:
                    continue
                last_try[job] = time.monotonic()
                with lock:                      # Ollama는 한 번에 하나만 처리하므로 질문 처리와 직렬화
                    run_job(job, client)
        except llm.LLMUnavailable:
            log.warning("정기 게시: 모델 서버에 연결하지 못해 %d초 뒤 다시 시도", RETRY_SEC)
        except Exception:
            log.exception("정기 게시 실패")
        stop.wait(tick)
