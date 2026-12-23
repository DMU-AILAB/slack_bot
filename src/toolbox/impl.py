"""읽기 전용 도구 3개(마감 남은 날·공모전 찾기·최근 기사)의 본체. 모델을 쓰지 않는 결정적 함수이고, 그래프의 tool_run 노드가 직접 부른다
(2026-12-22까지는 MCP 서버를 거쳤으나 과제 요건이 끝나 걷어냄).
공모전·뉴스 자료는 기존 인덱스(Chroma)를 읽기만 한다(쓰기 도구 없음).
"""
from datetime import date, datetime, timedelta

from src import config
from src.common.text import KST, kst_today
from src.contest import flow as contest_flow
from src.contest.query import find_title
from src.rag.indexer import is_news_title
from src.rag.store import get_store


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
    # 만평·서평 같은 고정 코너는 소식 답과 같이 뺀다(is_news_title)
    if topic.strip():
        res = [(d.metadata, s) for d, s in store.similarity_search_with_score(topic, k=limit * 3, filter=flt)
               if s <= config.NEWS_TOPIC_MAX_DISTANCE and is_news_title(d.metadata.get("title", ""))]
        metas = sorted([m for m, _ in res][:limit], key=lambda m: -m.get("published_epoch", 0))
    else:
        got = store.get(where=flt, include=["metadatas"])["metadatas"] or []
        metas = sorted((m for m in got if is_news_title(m.get("title", ""))), key=lambda m: -m.get("published_epoch", 0))[:limit]
    return [{"title": m["title"], "source": m.get("source_name", ""), "date": m.get("date", ""), "url": m["url"]} for m in metas]


REGISTRY = {"search_contests": search_contests, "days_left": days_left, "recent_news": recent_news}
