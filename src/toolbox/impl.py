"""MCP 서버가 노출하는 도구의 본체. 모델을 쓰지 않는 결정적 함수라서 MCP 없이도(--no-mcp) 같은 결과가 나온다.
공모전·뉴스 자료는 기존 인덱스(Chroma)를 읽기만 한다. 쓰기는 마감 알림 저장소 하나뿐이다.
"""
from datetime import date, datetime, timedelta

from src.common.text import KST, kst_today
from src.contest import flow as contest_flow
from src.contest.query import find_title
from src.rag.store import get_store
from src.toolbox import reminders

NEWS_TOPIC_MAX_DISTANCE = 0.62


def _info(meta: dict, today: date) -> dict:
    dl = contest_flow.int_to_date(meta.get("deadline_ts", 0)) if meta.get("has_deadline") else None
    return {"id": meta["activity_id"], "title": meta["title"], "url": meta["url"],
            "deadline": dl.isoformat() if dl else None, "days_left": (dl - today).days if dl else None}


def search_contests(query: str, limit: int = 5, only_open: bool = True, today: date | None = None) -> list[dict]:
    """공모전을 의미 검색한다. 마감일이 있으면 남은 일수를 함께 돌려준다."""
    today = today or kst_today()
    limit = max(1, min(int(limit), 10))
    store = get_store("contest")
    flt = {"$and": [{"section": "overview"}, contest_flow.open_filter(today)]} if only_open else {"section": "overview"}
    res = store.similarity_search_with_score(query, k=limit * 4, filter=flt)
    return [_info(m, today) for m, _ in contest_flow.unique_by_activity(res, limit)]


def days_left(query: str, today: date | None = None) -> dict:
    """공모전 하나를 이름(또는 activity_id)으로 찾아 마감일과 남은 일수를 돌려준다. 못 찾으면 found=False."""
    today = today or kst_today()
    store = get_store("contest")
    got = store.get(where={"section": "overview"}, include=["metadatas"])
    metas = {m["activity_id"]: m for m in got.get("metadatas", [])}
    aid = query if query in metas else find_title(query, {k: m["title"] for k, m in metas.items()})
    if not aid:
        res = store.similarity_search_with_score(query, k=1, filter={"section": "overview"})
        if res and res[0][1] <= contest_flow.LOW_RELEVANCE_DISTANCE:
            aid = res[0][0].metadata["activity_id"]
    if not aid:
        return {"found": False, "query": query}
    return {"found": True, **_info(metas[aid], today)}


def recent_news(topic: str = "", days: int = 7, limit: int = 5, today: date | None = None) -> list[dict]:
    """최근 기사 제목·매체·날짜·링크. 주제가 있으면 의미 검색, 없으면 최신순."""
    today = today or kst_today()
    days, limit = max(1, min(int(days), 60)), max(1, min(int(limit), 10))
    since = int(datetime.combine(today - timedelta(days=days - 1), datetime.min.time(), tzinfo=KST).timestamp())
    store = get_store("news")
    flt = {"published_epoch": {"$gte": since}}
    if topic.strip():
        res = [(d.metadata, s) for d, s in store.similarity_search_with_score(topic, k=limit * 2, filter=flt)
               if s <= NEWS_TOPIC_MAX_DISTANCE]
        metas = sorted([m for m, _ in res][:limit], key=lambda m: -m.get("published_epoch", 0))
    else:
        metas = sorted(store.get(where=flt, include=["metadatas"])["metadatas"], key=lambda m: -m.get("published_epoch", 0))[:limit]
    return [{"title": m["title"], "source": m.get("source_name", ""), "date": m.get("date", ""), "url": m["url"]} for m in metas]


# --- 쓰기 도구 (승인 필요: 봇의 DANGEROUS 목록) ---
def add_reminder(activity_id: str, days_before: int, user_hash: str, channel: str, thread_ts: str, today: date | None = None) -> dict:
    """공모전 마감 N일 전에 같은 스레드로 알림을 보내도록 저장한다."""
    today = today or kst_today()
    info = days_left(activity_id, today)
    if not info.get("found"):
        return {"ok": False, "reason": "공고를 찾지 못했습니다."}
    if not info.get("deadline"):
        return {"ok": False, "reason": "마감일 정보가 없어 알림을 만들 수 없습니다."}
    if info["days_left"] < 0:
        return {"ok": False, "reason": "이미 마감된 공고입니다."}
    return reminders.add(user_hash, channel, thread_ts, info, int(days_before), today)


def list_reminders(user_hash: str) -> list[dict]:
    return reminders.list_for(user_hash)


def cancel_reminder(reminder_id: int, user_hash: str) -> dict:
    return reminders.cancel(user_hash, int(reminder_id))


READ_TOOLS = {"search_contests", "days_left", "recent_news", "list_reminders"}
DANGEROUS = {"add_reminder", "cancel_reminder"}          # 실행 전에 요청한 사람의 승인이 필요한 도구
REGISTRY = {"search_contests": search_contests, "days_left": days_left, "recent_news": recent_news, "list_reminders": list_reminders,
            "add_reminder": add_reminder, "cancel_reminder": cancel_reminder}
