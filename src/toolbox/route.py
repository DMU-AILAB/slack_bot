"""질문 → 도구 호출 의도 (규칙만 사용, 모델 호출 없음). 맞지 않으면 None이라 기존 RAG 경로로 간다.

kind: days_left(마감까지 남은 일수) | news_titles(기사 제목 목록)
"""
import re
from datetime import date

from src.common.text import kst_today, norm_text
from src.followup import ordinal_index

_DAYS_LEFT = re.compile(r"(며칠|몇\s*일|디데이|d-?day|남았|남은|얼마나\s*남)", re.I)
_NEWS_LIST = re.compile(r"(제목만|헤드라인|제목\s*위주|목록|리스트|링크\s*만|링크\s*(?:좀\s*)?(?:줘|보여))")
_THAT = re.compile(r"그\s*공고|그\s*공모전|이\s*공고|이\s*공모전|방금|그거|이거")
_NOISE = re.compile(r"(마감|며칠|몇\s*일|남았[어나요]*|남아요?|남은|얼마나|디데이|d-?day|알려\s*줘|알려|주세요|"
                    r"까지|공고|공모전|이거|그거|[?!.,])", re.I)


def _target(q: str, last_channel: str | None, last_results: list[dict] | None) -> dict:
    """질문이 가리키는 공고: 직전 목록의 번호('두 번째')·지시어('그 공고') 또는 이름."""
    if last_channel == "contest" and last_results:
        i = ordinal_index(q, len(last_results))
        if i is not None:
            return {"target_id": last_results[i]["id"], "query": last_results[i]["title"]}
        if _THAT.search(q) and len(last_results) == 1:
            return {"target_id": last_results[0]["id"], "query": last_results[0]["title"]}
    return {"target_id": None, "query": norm_text(_NOISE.sub(" ", _THAT.sub(" ", q)))}


def detect(question: str, last_channel: str | None = None, last_results: list[dict] | None = None,
           today: date | None = None) -> dict | None:
    q = norm_text(question)
    if "마감" in q and _DAYS_LEFT.search(q):
        return {"kind": "days_left", **_target(q, last_channel, last_results)}
    if re.search(r"기사|뉴스", q) and _NEWS_LIST.search(q):
        from src.news import window
        since, until, label = window.parse_window(q, today or kst_today())
        topic = window.extract_topic(re.sub(r"보여\s*줘|보여줘|보여|줘", " ", _NEWS_LIST.sub(" ", q)))
        return {"kind": "news_titles", "topic": topic, "days": (until - since).days + 1, "label": label}
    return None
