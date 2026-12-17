"""채널 파싱·추정 (상세구현명세서 7.2). 규칙만 쓰므로 LLM 호출이 없다."""
import re
import unicodedata
from dataclasses import dataclass, field

from src import config
from src.common.text import norm_text

CHANNEL_LABEL = {"contest": "공모전", "news": "인공지능-소식"}

ALIASES = {
    "contest": ["2-공모전", "공모전"],
    "news": ["인공지능-소식", "인공지능 소식", "인공지능소식", "ai 소식", "ai-소식", "ai소식"],
}
# 코딩테스트 채널은 봇이 지원하지 않는다(2026-12-08 봇에서 코딩 기능 제거). 코딩 질문은 다른 채널로 잘못 보내지 않고
# 다른 지원 외 채널과 같은 '지원하지 않습니다' 안내로 답한다.
RETIRED_ALIASES = ["2026-코딩테스트", "코딩테스트", "코딩-테스트", "코테"]
RETIRED_KEYWORDS = ["코딩테스트", "코딩 테스트", "코테", "오늘의 문제", "프로그래머스", "programmers", "swea", "swexpert",
                    "풀이", "해설", "힌트"]

KEYWORDS = {
    "contest": ["공모전", "대회", "해커톤", "경진대회", "마감", "접수", "시상", "수상", "우수작", "상금", "심사 기준", "심사기준", "참가 자격", "참가자격",
                "contest", "competition", "hackathon", "deadline"],
    "news": ["소식", "뉴스", "이슈", "기사", "동향", "news", "headline", "article", "트렌드", "핫해", "핫한", "화제", "geeknews", "긱뉴스", "aitimes", "ai times", "ai타임스", "인공지능신문"],
}
# 일상어로도 자주 쓰이는 단어. 강한 키워드가 하나도 없을 때는 채널을 단정하지 않고 되묻기 후보로만 쓴다.
WEAK_KEYWORDS = {"contest": ["참가"], "news": ["발표", "출시", "나왔"]}
_NUM_PROBLEM = re.compile(r"\d{2,}\s*번")
# 인사·고마움·도움말은 자료를 검색하지 않고 바로 답한다(채널 키워드가 하나도 없고 짧을 때만)
# (한글 자모 'ㅎㅇ'는 norm_text(NFKC)를 거치면 모양이 바뀌므로 패턴도 같은 방식으로 맞춘다)
_CHAT = re.compile(unicodedata.normalize("NFKC", r"^(안녕|하이|헬로|hello|hi\b|반가|고마워|감사|수고|ㅎㅇ|ㅎㅇㅎㅇ|ㅂㅇ|ㅅㄱ|ㄱㅅ)|뭘?\s*할\s*수|뭐\s*해\??$|도와\s*줘|도움말|사용법|\bhelp\b|"
                                                  r"^(너|넌|당신|이\s*봇)\s*(누구|뭐|무엇)|누구\s*(야|세요|십니까|냐|니)\??$|정체|자기\s*소개|무슨\s*봇|뭐\s*하는\s*(봇|애|거)"), re.I)
_CHAT_MAX_CHARS = 30
CHOICE_MAX_CHARS = 14


@dataclass
class Parsed:
    channel: str | None
    question: str
    candidates: list[str] = field(default_factory=list)
    unsupported: str | None = None
    chat: bool = False             # 인사·도움말: 검색 없이 바로 답한다
    retired: bool = False          # 지원하지 않는 코딩테스트 채널에 대한 질문: 지원 채널 안내만 한다


def _to_hash_form(text: str) -> str:
    """슬랙 자동완성 `<#C123|이름>`을 `#이름`으로."""
    return re.sub(r"<#[A-Z0-9]+\|([^>]*)>", r"#\1", text)


def _alias_channel(name: str) -> str | None:
    n = norm_text(name).lower()
    for ch, names in ALIASES.items():
        if any(n == a.lower() or a.lower() in n for a in names):
            return ch
    return None


# 오타('공모젼', '해커톤' 의 '해커통') 보정: 세 글자 이상 핵심어와 한 글자(음절)만 다른 낱말은 그 핵심어로 본다.
_FUZZY = {"contest": ["공모전", "해커톤", "경진대회"], "news": ["인공지능"]}


def _edit1(a: str, b: str) -> bool:
    """음절 단위로 한 글자만 바꾸거나 넣거나 빼면 같아지는가(같은 낱말은 제외)."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


def _fuzzy_hits(t: str) -> list[str]:
    toks = [w for w in re.findall(r"[가-힣]{3,}", t)]
    return [ch for ch, kws in _FUZZY.items() if ch != "news" and any(_edit1(w, k) for w in toks for k in kws if len(k) >= 3)]


def parse(text: str) -> Parsed:
    t = norm_text(_to_hash_form(text))
    # 1) 명시된 채널
    m = re.search(r"#([^\s#]+)", t)
    if m:
        ch = _alias_channel(m[1])
        rest = norm_text(t.replace(m[0], " ", 1))
        if ch:
            return Parsed(ch, rest)
        if any(norm_text(m[1]).lower() == a or a in norm_text(m[1]).lower() for a in RETIRED_ALIASES):
            return Parsed(None, rest, retired=True)
        return Parsed(None, rest, unsupported=m[1])
    # 2) 키워드 추정
    low = t.lower()
    hits = [ch for ch, kws in KEYWORDS.items() if any(k in low for k in kws)]
    if not hits:
        hits = _fuzzy_hits(t)
    if not hits and (any(k in low for k in RETIRED_KEYWORDS) or _NUM_PROBLEM.search(t)):
        return Parsed(None, t, retired=True)
    if len(hits) == 1:
        return Parsed(hits[0], t)
    if not hits and len(t) <= _CHAT_MAX_CHARS and _CHAT.search(t):
        return Parsed(None, t, chat=True)
    if not hits:
        weak = [ch for ch, kws in WEAK_KEYWORDS.items() if any(k in low for k in kws)]
        if weak:
            return Parsed(None, t, candidates=weak)
    # 둘 이상이거나 하나도 없으면 되묻기
    return Parsed(None, t, candidates=hits or list(CHANNEL_LABEL))


def choice_from_reply(text: str, candidates: list[str]) -> str | None:
    """되묻기 답변(번호 또는 채널 이름)을 채널 키로."""
    t = norm_text(text)
    m = re.fullmatch(r"(\d)\s*[.번]?", t)
    order = list(CHANNEL_LABEL)  # 1.공모전 2.인공지능-소식
    if m and 1 <= int(m[1]) <= len(order):
        return order[int(m[1]) - 1]
    name = t.lstrip("#")
    if len(name) > CHOICE_MAX_CHARS:                 # 긴 문장은 채널 선택이 아니라 새 질문이다('이번 주 마감 공모전 알려줘'에 '공모전'이 들었다고 선택으로 보지 않는다)
        return None
    return _alias_channel(name)


def ask_text(candidates: list[str]) -> str:
    lines = ["어느 채널 자료로 답할까요? 번호나 채널 이름으로 답해 주세요."]
    for i, ch in enumerate(CHANNEL_LABEL, 1):
        lines.append(f"{i}. {CHANNEL_LABEL[ch]}" + (" (추정)" if ch in candidates and len(candidates) < len(CHANNEL_LABEL) else ""))
    return "\n".join(lines)


def unsupported_text(name: str) -> str:
    return (f"`#{name}` 채널은 지원하지 않습니다. 지원 채널은 아래 2개입니다.\n"
            "1. 공모전 (`#2-공모전`)\n2. 인공지능-소식 (`#인공지능-소식`)")


def retired_text() -> str:
    """코딩 질문: 봇이 답하지 않는다는 것과 함께 문제가 어디에 올라오는지 알려 준다(기수별 채널 #코딩테스트-N기)."""
    ch = config.CODING_CHANNEL_PATTERN.format(n="N")
    return (f"코딩테스트 문제는 학기 중 평일 09:00에 `#{ch}` 채널(기수별)에 올라옵니다. 봇은 코딩 질문에는 답하지 않고, "
            "아래 2개 채널 자료로 답합니다.\n1. 공모전 (`#2-공모전`)\n2. 인공지능-소식 (`#인공지능-소식`)")


def chat_text() -> str:
    """인사·도움말에 검색 없이 하는 답. 무엇을 물을 수 있는지 예시를 보여 준다."""
    return ("안녕하세요! 동아리 채널 자료로 답하는 도우미입니다. 이런 걸 물어보세요.\n"
            "• 공모전: `다음 주에 마감되는 공모전`, `대학생이 참가할 수 있는 영상 공모전`, `OO 공모전 시상 내역`\n"
            "• 인공지능 소식: `최근 3일 중요한 이슈 3가지`, `엔비디아 관련 소식`\n"
            "• 도구: `OO 공모전 마감 며칠 남았어?`, `최근 3일 엔비디아 기사 제목만`\n"
            "_이 답은 자료를 검색하지 않고 바로 드렸습니다(📚 근거 없음)._")
