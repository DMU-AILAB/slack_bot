"""같은 스레드의 후속 질문 해석 (상세구현명세서 7.3). 직전 답변에 보여 준 목록(last_results)만 참조한다."""
import re

from src.common.text import norm_text

_ORD = re.compile(r"(첫|두|세|네|다섯|여섯|일곱|여덟|아홉|열|\d+)\s*번째|마지막")
_ORD_NUM = {"첫": 1, "두": 2, "세": 3, "네": 4, "다섯": 5, "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9, "열": 10}
_THAT_CONTEST = re.compile(r"(이|그|저)\s*(공모전|공고|대회)|그거|이거|방금|위\s*(공모전|공고)|거기")


def ordinal_index(q: str, n: int) -> int | None:
    m = _ORD.search(q)
    if not m:
        return None
    if m[0] == "마지막":
        return n - 1
    k = _ORD_NUM.get(m[1]) or int(m[1])
    return k - 1 if 1 <= k <= n else None


def out_of_range_text(question: str, last_channel: str | None, last_results: list[dict] | None) -> str | None:
    """직전 공모전 목록보다 큰 번호('여섯 번째', 목록은 5건)를 물으면 엉뚱한 검색 대신 고를 수 있는 범위를 알려 준다."""
    if last_channel != "contest" or not last_results:
        return None
    m = _ORD.search(norm_text(question))
    if not m or m[0] == "마지막":
        return None
    k = _ORD_NUM.get(m[1]) or int(m[1])
    n = len(last_results)
    if 1 <= k <= n:
        return None
    pick = "1번째" if n == 1 else f"1~{n}번째"
    return f"직전 목록은 {n}건입니다. {pick} 중에서 골라 다시 물어봐 주세요. (다른 공모전이면 이름을 함께 알려 주세요)"


def _resolve_single_contest(q: str, last_results: list[dict]) -> tuple[str, str] | None:
    """직전 답이 공고 한 건일 때 '그럼 이 공모전 시상은?'·'그거 마감 언제야?'처럼 지시어로 이어 묻는 질문.
    새 주제로 바꾸는 말('그럼 해커톤 알려줘')을 잘못 묶지 않도록, 시상·마감 같은 항목을 묻는 질문일 때만 이어받는다."""
    from src.contest.query import detect_aspects
    if len(last_results) != 1:
        return None
    deictic = _THAT_CONTEST.search(q)
    rest = norm_text(_THAT_CONTEST.sub(" ", re.sub(r"^그럼\s*", "", q)))
    if not (deictic or q.startswith("그럼")) or not detect_aspects(rest):
        return None
    return "contest", f"{last_results[0]['title']} {rest}".strip()


def resolve(question: str, last_channel: str | None, last_results: list[dict] | None) -> tuple[str, str] | None:
    """(채널, 풀어쓴 질문) 또는 None. 해석할 수 없으면 None이라 일반 질문으로 처리한다."""
    if not last_channel or not last_results:
        return None
    q = norm_text(question)
    if last_channel == "contest":
        i = ordinal_index(q, len(last_results))
        if i is None:
            return _resolve_single_contest(q, last_results)
        rest = norm_text(re.sub(r"^그럼\s*", "", _ORD.sub(" ", q).replace("공고", " ").replace("그 중", " ").replace("그중", " ").strip()))
        return "contest", f"{last_results[i]['title']} {rest}".strip()
    return None
