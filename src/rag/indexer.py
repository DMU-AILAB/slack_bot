"""수집·분할·저장 (상세구현명세서 6장). 실패해도 기존 인덱스를 그대로 쓴다."""
import logging
import re
from concurrent.futures import ThreadPoolExecutor
import threading
import time
from datetime import timedelta

from langchain_text_splitters import RecursiveCharacterTextSplitter

from src import config
from src.common.text import date_int, kst_now, kst_today, parse_date, tidy_punct, url_key
from src.rag import state
from src.rag.store import reset_all, stamp_embed_model, stamped_embed_model, upsert_changed
from src.sources import feeds, sheets, slack_history, web

log = logging.getLogger(__name__)
_splitter = RecursiveCharacterTextSplitter(chunk_size=config.CHUNK_SIZE, chunk_overlap=config.CHUNK_OVERLAP)

AI_KEYWORDS = re.compile(
    r"\bAI\b|인공지능|LLM|GPT|딥러닝|머신러닝|생성형|에이전트|챗봇|오픈AI|OpenAI|Anthropic|Claude|Gemini|제미나이|"
    r"엔비디아|NVIDIA|딥시크|DeepSeek|앤트로픽|클로드|코파일럿|퍼플렉시티|그록|딥마인드|미스트랄|허깅페이스|RAG|파인튜닝|트랜스포머|모델|학습|추론|GPU|거대 ?언어|자율주행|로봇",
    re.I)

# 이슈로 묶을 사건 기사가 아닌 고정 코너(만평·서평·연재 칼럼). 색인에는 그대로 두고 이슈 요약·정기 게시에서만 뺀다.
NON_NEWS_TITLE = re.compile(r"^\s*\[(AI카툰|AI리더의 서가|내면 지도 그리기)\]")


def is_news_title(title: str) -> bool:
    return not NON_NEWS_TITLE.match(title or "")


# ---------------------------------------------------------------- 슬랙 클라이언트
_client = None
_channel_ids: dict[str, str | None] = {}


def slack_client():
    global _client
    token = config.env("SLACK_BOT_TOKEN")
    if not token:
        return None
    if _client is None:
        from slack_sdk import WebClient
        _client = WebClient(token=token)
    return _client


def channel_id(key: str) -> str | None:
    c = slack_client()
    if c is None:
        return None
    if key not in _channel_ids:
        _channel_ids[key] = slack_history.find_channel_id(c, config.CHANNEL_NAMES[key])
        if not _channel_ids[key]:
            log.warning("슬랙 채널 '%s'를 찾지 못함 (봇 초대 여부 확인)", config.CHANNEL_NAMES[key])
    return _channel_ids[key]


def _oldest(key: str, backfill_days: int) -> str:
    return state.slack_last_ts(key) or str((kst_now() - timedelta(days=backfill_days)).timestamp())


# ---------------------------------------------------------------- 공모전
def contest_docs(row: sheets.ContestRow, detail: dict | None) -> list[tuple[str, str, dict]]:
    detail = detail or {}
    sec = detail.get("sections") or {}
    host, topic = row.host or detail.get("host", ""), row.interests or detail.get("topic", "")      # 시트 값을 먼저
    start = row.start or parse_date(detail.get("start"))
    deadline = row.deadline or parse_date(detail.get("deadline"))
    src = row.deadline_source if row.deadline_source != "none" else ("detail" if deadline else "none")
    base = {
        "channel": "contest", "source": "링커리어", "title": row.title, "url": row.url,
        "date": row.collected_at.isoformat() if row.collected_at else "",
        "activity_id": row.activity_id, "collected_ts": date_int(row.collected_at.date()) if row.collected_at else 0,
        "start_ts": date_int(start), "deadline_ts": date_int(deadline), "has_deadline": deadline is not None,
        "deadline_source": src, "host": host, "topic": topic, "eligibility": (sec.get("eligibility") or "")[:200],
        "targets": row.targets, "sheet_prize_man": row.prize_man, "benefits": row.benefits[:200],
    }
    # 링커리어 API에는 시작일이 없다. 시작일을 모를 때 '? ~ 마감'으로 쓰면 모르는 값이 있는 것처럼 보이므로 마감만 적는다.
    period = f"{start} ~ {deadline or '확인 필요'}" if start else f"마감 {deadline or '확인 필요'}"
    texts = {
        "overview": "\n".join(x for x in (
            row.title, f"주최: {host or '정보 없음'}", f"분야: {topic or '정보 없음'}", f"접수 기간: {period}",
            f"참가 대상: {row.targets}" if row.targets else "",                                   # 시트(링커리어 분류)
            f"시상: 총 {row.prize_man:,}만 원" if row.prize_man else "", f"혜택: {row.benefits}" if row.benefits else "",
            detail.get("overview", "")[:300]) if x),
        "period": f"{row.title}\n접수 기간: {period}\n{sec.get('period', '')}",
        "eligibility": f"{row.title}\n참가 대상: {sec['eligibility']}" if sec.get("eligibility") else "",
        "prize": f"{row.title}\n시상 내역: {sec['prize']}" if sec.get("prize") else "",
        "theme": f"{row.title}\n공모 주제: {sec['theme']}" if sec.get("theme") else "",
        "criteria": f"{row.title}\n심사 기준: {sec['criteria']}" if sec.get("criteria") else "",
    }
    docs = []
    for section, text in texts.items():
        if not text:
            continue
        for i, chunk in enumerate(_splitter.split_text(text) if len(text) > config.CHUNK_SIZE else [text]):
            docs.append((f"contest:{row.activity_id}:{section}:{i}", chunk, {**base, "section": section}))
    return docs


def index_contest() -> str:
    """시트 행 → 공모전 문서. 상세 페이지는 이미 읽어 둔 본문(세부 질문 때 읽은 것 포함)만 쓰고, 새로 읽지 않는다.
    비상용 설정을 켰을 때만 색인 때 읽는다: CONTEST_PREFETCH_DETAIL(모집 중 공고 전부), ENRICH_UNKNOWN_DEADLINE(마감일 빈 최근 공고)."""
    rows = sheets.parse_contest_rows(sheets.fetch_csv(config.sheet_url("contest")))
    today, budget, docs, fetched = kst_today(), config.ENRICH_MAX_PER_RUN, [], 0
    for r in rows:
        detail = web.cache_get("contests", r.activity_id)
        if not detail:
            prefetch = config.CONTEST_PREFETCH_DETAIL and r.deadline is not None and r.deadline >= today
            enrich = (config.ENRICH_UNKNOWN_DEADLINE and budget > 0 and r.deadline is None and r.collected_at is not None
                      and (today - r.collected_at.date()).days <= config.ENRICH_BACKFILL_DAYS)
            if prefetch or enrich:
                budget -= enrich
                detail = web.contest_detail(r.activity_id, r.url)
                fetched += bool(detail)
        docs.extend(contest_docs(r, detail))
    changed, total = upsert_changed("contest", docs)
    return f"공모전 {len(rows)}건, 문서 {total}개 중 {changed}개 갱신 (상세 페이지 새로 읽음 {fetched}건)"


# ---------------------------------------------------------------- 소식
def _merge_feed(recs: dict[str, dict], items: list[dict]) -> int:
    """봇이 RSS로 직접 모은 항목을 합친다. 시트·슬랙에 이미 있는 글은 시각을 유지하고, 요약은 RSS 쪽이 있으면 그것을 쓴다."""
    added = 0
    for it in items:
        k = _news_key(it["url"])
        prev = recs.get(k)
        if prev:
            if it.get("summary"):           # 봇이 RSS에서 직접 정리한 요약이 시트 요약보다 깨끗하다(강조 태그 자리의 '제안 을' 같은 공백 없음)
                prev["summary"] = it["summary"]
            continue
        t = re.search(r"[?&]id=(\d+)", it["url"]) if it.get("source_name") == "GeekNews" else None
        recs[k] = {"title": it["title"], "url": it["url"], "summary": it.get("summary", ""), "source_name": it["source_name"],
                   "published_epoch": int(it.get("collected_epoch") or it.get("published_epoch") or 0), "truncated": False,
                   "topic_id": t[1] if t else ""}
        added += 1
    return added


def _news_key(url: str) -> str:
    m = re.search(r"idxno=(\d+)", url)
    if m and "aitimes" in url:
        return f"aitimes{m[1]}"
    t = re.search(r"news\.hada\.io/topic\?id=(\d+)", url)
    return f"geek{t[1]}" if t else url_key(url)


def _news_rec(r) -> dict:
    """시트 한 행 → 기사 기록. 기준 시각은 발행시각이 있으면 그것, 없으면 수집시간(옛 행)."""
    t = r.published_at or r.collected_at
    return {"title": r.title, "url": r.url, "summary": r.summary, "source_name": r.source_name,
            "published_epoch": int(t.timestamp()) if t else 0, "truncated": False, "topic_id": ""}


def index_news() -> str:
    recs: dict[str, dict] = {}
    tabs = [(k, config.sheet_url(k)) for k in ("news_inai", "news_aitimes", "news_geeknews")]   # 한 파일의 탭들(탭마다 CSV 주소가 다르다)
    tabs += [(f"news_extra#{i + 1}", u) for i, u in enumerate(re.split(r"[\s,]+", config.sheet_url("news_extra") or "")) if u]
    tabs = [(k, u) for k, u in tabs if u]

    def fetch(u):
        try:
            return sheets.fetch_csv(u)
        except Exception as e:  # 한 탭 실패가 전체를 막지 않게
            return e
    with ThreadPoolExecutor(max_workers=max(1, min(12, len(tabs)))) as ex:   # 탭 11개를 차례로 받으면 10초 넘게 걸려(그동안 질문이 기다림) 동시에 받는다
        got = list(ex.map(fetch, [u for _, u in tabs]))
    for (key, _), res in zip(tabs, got):                # 합치는 순서는 탭 순서 그대로
        if isinstance(res, Exception):
            log.warning("소식 시트 %s 읽기 실패: %s", key, type(res).__name__)
            continue
        for r in sheets.parse_news_rows(res):
            recs[_news_key(r.url)] = _news_rec(r)

    feed_n = _merge_feed(recs, feeds.load_items()) if config.FEED_POLL_ENABLED else 0   # 봇이 직접 읽은 RSS(켰을 때만)

    cid, slack_n = (channel_id("news") if config.SLACK_NEWS_HISTORY else None), 0
    if cid:
        arts, last = slack_history.collect_news(slack_client(), cid, _oldest("news", config.SLACK_BACKFILL_DAYS))
        for a in arts:
            k = _news_key(a.url)
            prev = recs.get(k, {})
            recs[k] = {
                "title": a.title or prev.get("title", ""), "url": a.url, "summary": a.summary or prev.get("summary", ""),
                "source_name": a.source_name,
                "published_epoch": prev.get("published_epoch") or a.published_epoch,
                "truncated": a.truncated, "topic_id": a.topic_id,
            }
        slack_n = len(arts)
        state.set_slack_last_ts("news", last)

    docs = []
    for k, r in recs.items():
        if not r["title"]:
            continue
        r["summary"] = tidy_punct(r["summary"])        # 시트·슬랙에 이미 쌓인 요약의 '공개함 .' 같은 공백도 정리
        text = f"{r['title']}\n{r['summary'][:200]}".strip()
        pub = r["published_epoch"]
        docs.append((f"news:{k}", text, {
            "channel": "news", "source": r["source_name"], "title": r["title"], "url": r["url"],
            "date": time.strftime("%Y-%m-%d", time.localtime(pub)) if pub else "", "source_name": r["source_name"],
            "published_epoch": pub, "topic_id": r["topic_id"], "truncated": r["truncated"],
            "summary": r["summary"][:400], "ai_related": r["source_name"] in feeds.AI_ONLY_SOURCES or bool(AI_KEYWORDS.search(text)),
            "body_fetched": False,
        }))
    changed, total = upsert_changed("news", docs)
    return f"소식 {len(recs)}건(슬랙 {slack_n}건, RSS로 추가 {feed_n}건), 문서 {total}개 중 {changed}개 갱신"


# ---------------------------------------------------------------- 진입점
CHANNELS = {"contest": index_contest, "news": index_news}


_model_lock = threading.Lock()


def ensure_embedding_model() -> bool:
    """임베딩 모델이 인덱스를 만들 때와 달라졌으면 벡터를 전부 지우고 처음부터 다시 만들도록 준비한다(True).
    변경 감지 해시는 문서 내용만 보므로, 이 검사가 없으면 모델을 바꿔도 옛 벡터를 그대로 쓰게 된다.
    기록이 없으면(이 기능 이전에 만든 인덱스) 지금 모델로 만든 것으로 보고 기록만 남긴다."""
    with _model_lock:
        old = stamped_embed_model()
        if old == config.EMBED_MODEL:
            return False
        if old is None:
            stamp_embed_model()
            return False
        log.warning("임베딩 모델이 %s → %s 로 바뀌어 벡터스토어를 처음부터 다시 만듭니다", old, config.EMBED_MODEL)
        rebuild()
        stamp_embed_model()
        return True


_refresh_locks: dict[str, threading.Lock] = {}


def refresh_channel(name: str, wait: bool = True) -> tuple[bool, str]:
    """(성공 여부, 메시지). 실패해도 예외를 밖으로 던지지 않는다.
    같은 채널을 두 곳(정기 갱신, 질문 처리)에서 동시에 갱신하지 않는다. wait=False면 이미 갱신 중일 때 기다리지 않고
    기존 색인으로 답하게 한다(질문이 갱신 끝날 때까지 몇 분씩 기다리지 않게)."""
    lock = _refresh_locks.setdefault(name, threading.Lock())
    if not lock.acquire(blocking=wait):
        return True, f"{name} 갱신 중(기존 색인 사용)"
    try:
        return _refresh_channel(name)
    finally:
        lock.release()


def _refresh_channel(name: str) -> tuple[bool, str]:
    try:
        ensure_embedding_model()
        msg = CHANNELS[name]()
        state.mark_refreshed(name)
        log.info(msg)
        return True, msg
    except Exception as e:
        log.exception("%s 갱신 실패", name)
        return False, f"{name} 갱신 실패: {type(e).__name__}"


def refresh_all(force: bool = False) -> dict[str, tuple[bool, str]]:
    return {n: refresh_channel(n) for n in CHANNELS if force or state.is_stale(n)}


def refresh_if_stale(name: str) -> bool:
    """질문 처리 전에 호출. 갱신이 필요한데 실패했으면 False(답변 끝에 안내문을 붙임)."""
    if not state.is_stale(name):
        return True
    return refresh_channel(name, wait=False)[0]


def rebuild() -> None:
    reset_all()
    config.STATE_FILE.unlink(missing_ok=True)
    (config.CACHE_DIR / "coding_index.json").unlink(missing_ok=True)       # 2026-12-08 없앤 코딩 기능의 예전 캐시
