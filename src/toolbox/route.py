"""질문 → 도구 호출 의도 (규칙만 사용, 모델 호출 없음). 맞지 않으면 None이라 기존 RAG 경로로 간다.

kind: days_left(마감까지 남은 일수) | add_reminder(마감 알림 설정) | cancel_reminder | list_reminders | news_titles(기사 제목 목록)
"""
import re
from datetime import date

from src import config
from src.common.text import kst_today, norm_text
from src.followup import ordinal_index

_CANCEL = re.compile(r"알림.*(취소|해제|삭제|지워|그만|끄)|(취소|해제|삭제).*알림")
_LIST = re.compile(r"(내|등록|설정|걸어\s*둔).{0,6}알림|알림.{0,6}(목록|리스트|뭐|뭘|있|보여|확인|몇)")
_ADD_WORD = re.compile(r"(알림|리마인더?).{0,8}(설정|등록|걸어|해\s*줘|해줘|받|추가|만들|주세요|부탁)")
_ADD_BEFORE = re.compile(r"((\d+)\s*일|하루|이틀|사흘|당일)\s*(전|전에|전까지)?\s*(에|까지)?\s*(미리\s*)?알려")
_DAYS_LEFT = re.compile(r"(며칠|몇\s*일|디데이|d-?day|남았|남은|얼마나\s*남)", re.I)
_NEWS_LIST = re.compile(r"(제목만|헤드라인|제목\s*위주|목록|리스트|링크\s*만|링크\s*(?:좀\s*)?(?:줘|보여))")
_THAT = re.compile(r"그\s*공고|그\s*공모전|이\s*공고|이\s*공모전|방금|그거|이거")
_WORD_DAYS = {"하루": 1, "이틀": 2, "사흘": 3, "당일": 0}
_NOISE = re.compile(r"(마감|며칠|몇\s*일|남았[어나요]*|남아요?|남은|얼마나|디데이|d-?day|알려\s*줘|알려|알림|리마인더?|설정|등록|해\s*줘|해줘|주세요|"
                    r"취소|해제|삭제|\d+\s*일|하루|이틀|사흘|당일|전에|전까지|전|까지|미리|공고|공모전|이거|그거|[?!.,])", re.I)


def _days(q: str) -> int:
    m = re.search(r"(\d+)\s*일\s*전", q)
    if m:
        return int(m[1])
    for w, n in _WORD_DAYS.items():
        if w in q:
            return n
    return config.REMINDER_DEFAULT_DAYS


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
    if _CANCEL.search(q):
        m = re.search(r"(\d+)\s*번", q)
        return {"kind": "cancel_reminder", "number": int(m[1]) if m else None, "query": norm_text(_NOISE.sub(" ", q))}
    if _LIST.search(q) and "알림" in q and not _ADD_WORD.search(q):
        return {"kind": "list_reminders"}
    is_add = _ADD_WORD.search(q) or (_ADD_BEFORE.search(q) and ("마감" in q or last_channel == "contest"))
    if is_add:
        return {"kind": "add_reminder", "days": _days(q), **_target(q, last_channel, last_results)}
    if "마감" in q and _DAYS_LEFT.search(q):
        return {"kind": "days_left", **_target(q, last_channel, last_results)}
    if re.search(r"기사|뉴스", q) and _NEWS_LIST.search(q):
        from src.news import window
        since, until, label = window.parse_window(q, today or kst_today())
        topic = window.extract_topic(re.sub(r"보여\s*줘|보여줘|보여|줘", " ", _NEWS_LIST.sub(" ", q)))
        return {"kind": "news_titles", "topic": topic, "days": (until - since).days + 1, "label": label}
    return None


# ---- 승인 응답
_YES = ("네", "예", "응", "ㅇㅇ", "ok", "okay", "yes", "y", "해줘")
_NO = ("거부", "거절", "아니", "싫", "취소", "그만", "하지마", "중단")


def approval(reply: str) -> bool | None:
    """첫 낱말로 판단한다('승인합니다', '네, 해주세요'도 승인). 승인이면 True, 거부면 False, 알 수 없으면 None."""
    words = [w for w in re.split(r"[\s,.!~*:;]+", norm_text(str(reply)).lower()) if w]
    if not words:
        return None
    w = words[0]
    if w in ("no", "n") or w.startswith(_NO):
        return False
    if w in _YES or w.startswith(("승인", "진행", "동의", "좋아", "확인")):
        return True
    return None
