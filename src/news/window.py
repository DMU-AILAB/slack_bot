"""기간·개수·질문 유형 파싱 (상세구현명세서 8.2)."""
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from src import config
from src.common.text import KST, norm_text

_KO_NUM = {"한": 1, "하나": 1, "두": 2, "둘": 2, "세": 3, "셋": 3, "네": 4, "넷": 4, "다섯": 5}


@dataclass
class NewsQuery:
    since: datetime
    until: datetime
    label: str
    top_n: int
    kind: str      # issues | topic
    topic: str
    raw: str
    source: str = ""     # 질문에 매체 이름이 있으면 그 매체(source_name)


def parse_window(q: str, today: date) -> tuple[date, date, str]:
    """(시작일, 종료일(포함), 라벨)"""
    m = re.search(r"최근\s*(\d+)\s*일", q)
    if m:
        n = int(m[1])
        return today - timedelta(days=n - 1), today, f"최근 {n}일"
    m = re.search(r"(?:최근|지난)\s*(\d+)\s*주(?!일)", q)
    if m:
        n = int(m[1]) * 7
        return today - timedelta(days=n - 1), today, f"최근 {m[1]}주"
    if re.search(r"일주일|1\s*주일|한\s*주", q):
        return today - timedelta(days=6), today, "최근 7일"
    m = re.search(r"(?:최근|지난)\s*(\d+)\s*(?:개월|달)", q)
    if m or re.search(r"한\s*달\s*(?:간|동안)|최근\s*한\s*달", q):
        k = int(m[1]) if m else 1
        return today - timedelta(days=30 * k - 1), today, f"최근 {k}개월"
    if "어제" in q:
        d = today - timedelta(days=1)
        return d, d, "어제"
    if "오늘" in q:
        return today, today, "오늘"
    if "지난주" in q or "지난 주" in q:
        mon = today - timedelta(days=today.weekday() + 7)
        return mon, mon + timedelta(days=6), "지난주"
    if "이번 주" in q or "이번주" in q:
        if today.weekday() < 2:          # 월·화요일은 이번 주 분량이 하루~이틀뿐이라 최근 7일로 넓힌다
            return today - timedelta(days=6), today, "최근 7일(이번 주가 막 시작돼 넓힘)"
        return today - timedelta(days=today.weekday()), today, "이번 주"
    if re.search(r"지난\s*달", q):
        last = today.replace(day=1) - timedelta(days=1)
        return last.replace(day=1), last, "지난달"
    if "작년" in q:
        return date(today.year - 1, 1, 1), date(today.year - 1, 12, 31), "작년"
    if "올해" in q:
        return date(today.year, 1, 1), today, "올해"
    if "이번 달" in q or "이번달" in q:
        return today.replace(day=1), today, "이번 달"
    n = config.NEWS_DEFAULT_DAYS
    return today - timedelta(days=n - 1), today, f"최근 {n}일"


def parse_count(q: str) -> int:
    if re.search(r"(?<![가-힣])(하나|1개|한\s*개)(?![가-힣])|(이슈|소식|뉴스)\s*(하나|한\s*가지)", q):
        return 1
    m = re.search(r"(\d+)\s*(가지|개)", q)
    if m:
        n = int(m[1])
    else:
        m = re.search(r"(한|하나|두|둘|세|셋|네|넷|다섯)\s*(가지|개)", q)
        n = _KO_NUM[m[1]] if m else config.NEWS_TOP_N
    return max(1, min(n, config.NEWS_MAX_N))


_GENERIC = re.compile(
    r"(최근|이번\s*주|지난\s*주|이번\s*달|지난\s*달|작년|올해|어제|오늘|일주일|\d+\s*(?:일|주|개월|달|줄)|가장|중요한|중요|이슈|소식|뉴스|기사|동향|정리해?\s*줘|정리|요약해?\s*줘|요약|"
    r"한\s*달|한\s*주|알려\s*줘|알려주세요|보여\s*줘|링크|제목만|\d+\s*(가지|개)|(한|두|세|네|다섯)\s*(가지|개)|하나만?|만|좀|관련|에\s*대한|"
    r"(?<![가-힣])인공지능(?![가-힣])|(?<![A-Za-z가-힣])AI(?![A-Za-z])|있어요?|있나요?|있는지|들|줘|영어로|한국어로|간단히|짧게|"
    r"[ㄱ-ㅎㅏ-ㅣᄀ-ᇿ]+)", re.I)
_PARTICLE_WORD = re.compile(r"(에서|으로|에게|이랑|하고|까지|부터|에는|[을를은는])(?=\s)")


_SOURCES = [("AI TIMES", re.compile(r"(?<![A-Za-z])ai\s*타임스|(?<![a-z])ai\s*times|aitimes\.com|에이아이\s*타임스", re.I)),
            ("GeekNews", re.compile(r"geek\s*news|긱\s*뉴스|괴변|hada\.io", re.I)),
            ("인공지능신문", re.compile(r"인공지능\s*신문")),
            ("AI포스트", re.compile(r"(?<![A-Za-z])ai\s*포스트|ai\s*post|에이아이\s*포스트|aipostkorea", re.I)),
            ("AI매터스", re.compile(r"(?<![A-Za-z])ai\s*매터스|ai\s*matters|에이아이\s*매터스", re.I)),
            ("디지털투데이", re.compile(r"디지털\s*투데이|digital\s*today", re.I)),
            ("데이터넷", re.compile(r"데이터넷|datanet", re.I)),
            ("아이티데일리", re.compile(r"아이티\s*데일리|it\s*daily|itdaily", re.I)),
            ("IT조선", re.compile(r"(?<![A-Za-z])it\s*조선|아이티\s*조선", re.I)),
            ("바이라인네트워크", re.compile(r"바이라인\s*(?:네트워크)?|byline(?:\s*network)?", re.I)),
            ("테크42", re.compile(r"테크\s*42|tech\s*42", re.I))]


def detect_source(q: str) -> str:
    """질문에 든 매체 이름('AI 타임스', '긱뉴스', '바이라인' 등) → 색인의 source_name. 없으면 빈 문자열."""
    return next((name for name, rx in _SOURCES if rx.search(q)), "")


def extract_topic(q: str) -> str:
    """질문에서 기간·개수·'소식' 같은 말을 걷어 낸 주제어. 이름 끝 글자('제미나이'의 이)를 조사로 오인해 자르지 않도록 조사는 뚜렷한 것만 뗀다."""
    t = q
    for _, rx in _SOURCES:                                         # 매체 이름은 주제가 아니다
        t = rx.sub(" ", t)
    t = _GENERIC.sub(" ", norm_text(t))
    t = _PARTICLE_WORD.sub("", t + " ")
    t = re.sub(r"[?!.]", " ", t)
    return " ".join(w for w in norm_text(t).split() if len(w) > 1 or not re.fullmatch(r"[가-힣]", w))      # 홀로 남은 조사('오늘의'의 '의') 제거


def analyze(q: str, today: date) -> NewsQuery:
    q = norm_text(q)
    s, e, label = parse_window(q, today)
    topic = extract_topic(q)
    source = detect_source(q)
    kind = "topic" if len(topic) >= 2 or source else "issues"        # 매체 이름만 말해도 그 매체의 기사 목록
    return NewsQuery(
        since=datetime.combine(s, time.min, KST), until=datetime.combine(e, time.max, KST),
        label=label, top_n=parse_count(q), kind=kind, topic=topic, raw=q, source=source)
