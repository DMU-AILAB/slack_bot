"""공모전 질의 분석 (상세구현명세서 8.1). 규칙을 우선하고, 주제는 정리한 질문 문장을 그대로 임베딩 검색에 쓴다."""
import calendar
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from src.common.text import norm_text, week_bounds

ASPECTS = {
    "prize": ["시상", "상금", "혜택", "포상", "상품"],
    "eligibility": ["참가 자격", "참가자격", "자격", "참가 대상", "참가대상", "지원 대상", "응모 자격"],
    "period": ["접수 기간", "접수기간", "일정", "언제까지", "기간", "마감일", "마감 언제", "마감이 언제", "언제야", "며칠"],
    "theme": ["주제", "과제", "공모 분야"],
    "criteria": ["심사", "평가 기준", "평가기준"],
    "host": ["주최", "주관"],
}
_STOP = re.compile(
    r"(알려\s*줘|알려주세요|알려\s*주세요|있어\??|있나요\??|뭐(?:야|가|라도)?\??|무슨|어떤|좀|지금|현재|모집\s*중(인|이야|인가)?|"
    r"나가고\s*싶은데|나가고\s*싶어|참가하고\s*싶은데|(참가|참여|지원|응모)할\s*수\s*있는|나갈\s*수\s*있는|공모전|대회|(이번|다음|지난)\s*(주|달)(에)?|새로\s*올라온|마감(되는|임박)?|"
    r"찾아\s*줘|추천해\s*줘|보여\s*줘|정리해\s*줘|분석해\s*줘|특징|수상작들?|우수작|"
    r"(상금|시상금)?\s*\d[\d,.]*\s*(억|천만|백만|만)?\s*원?\s*(이상|넘는|넘게|초과|부터)|\?)")


@dataclass
class ContestQuery:
    intent: str = "search"          # search | deadline_soon | new | winners
    topic: str = ""                 # 임베딩 검색에 쓸 정리된 문장
    aspects: list[str] = field(default_factory=list)
    since: date | None = None       # deadline_soon의 첫 날(없으면 오늘)
    facets: dict = field(default_factory=dict)   # 조건: audience(대학생 등), kinds(영상 등), team, prize_sort, prize_min(상금 하한, 원)
    include_closed: bool = False
    window_days: int = 7
    until: date | None = None       # deadline_soon의 마지막 날
    raw: str = ""


def _month_range(year: int, month: int) -> tuple[date, date]:
    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


def parse_window(q: str, today: date) -> tuple[date, date] | None:
    """'마감' 질문의 기간 표현 → (첫 날, 마지막 날). 표현이 없으면 None."""
    if re.search(r"다음\s*주", q):
        mon = week_bounds(today)[0] + timedelta(days=7)
        return mon, mon + timedelta(days=6)
    if re.search(r"이번\s*주", q):
        return today, week_bounds(today)[1]
    if "오늘" in q:
        return today, today
    if "내일" in q:
        t = today + timedelta(days=1)
        return (today, t) if "까지" in q else (t, t)
    if re.search(r"다음\s*달", q):
        y, m = (today.year + (today.month == 12), today.month % 12 + 1)
        return _month_range(y, m)
    if re.search(r"이번\s*달", q):
        return today, _month_range(today.year, today.month)[1]
    m = re.search(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일\s*까지|(\d{1,2})\s*/\s*(\d{1,2})\s*까지", q)
    if m:
        mo, d = int(m[1] or m[3]), int(m[2] or m[4])
        try:
            end = date(today.year, mo, d)
            if end < today:
                end = date(today.year + 1, mo, d)
            return today, end
        except ValueError:
            return None
    if re.search(r"지난\s*달|저번\s*달|전\s*달", q):
        y, m = (today.year - (today.month == 1), (today.month - 2) % 12 + 1)
        return _month_range(y, m)
    m = re.search(r"(\d{1,2})\s*월\s*(?:안|내|중|말|까지|에|동안)", q)
    if m and 1 <= int(m[1]) <= 12 and re.search(r"마감된|지난|종료된|끝난", q):      # 이미 지난 달: 올해(아직 안 온 달이면 작년) 그 달 전체
        mo = int(m[1])
        return _month_range(today.year - (mo > today.month), mo)
    if m and 1 <= int(m[1]) <= 12:
        mo = int(m[1])
        y = today.year + (mo < today.month)
        first, last = _month_range(y, mo)
        return max(first, today), last
    m = re.search(r"(\d+)\s*(일|주)\s*(이내|안에|내)", q)
    if m:
        days = int(m[1]) * (7 if m[2] == "주" else 1)
        return today, today + timedelta(days=days)
    if re.search(r"(일주일|한\s*주)\s*(이내|안에|내)", q):
        return today, today + timedelta(days=7)
    return None


_AUDIENCES = {"대학생": r"대학생|대학원생|재학생", "청소년": r"청소년|중학생|고등학생|초등학생", "일반인": r"일반인|직장인|성인"}
KINDS = {"영상": r"영상|동영상|숏폼|비디오|영화|릴스",
          "해커톤": r"해커톤|hack(?:athon)?\b|프롬프톤|데이터톤",
          "아이디어": r"아이디어|기획|창업|제안",
          "개발": r"웹[·ᆞ\s]*앱|앱[·ᆞ\s]*웹|웹\s*개발|앱\s*개발|개발\s*(부문|공모|대회)|구현|플랫폼\s*구축",
          "데이터 분석": r"데이터|분석|예측|알고리즘",
          "디자인·창작": r"디자인|포스터|그림|일러스트|캐릭터|웹툰|창작|채널아트|콘텐츠",
          "경진대회": r"챌린지|challenge|경진|대회|competition"}


_PRIZE_MIN = re.compile(r"(?:상금|시상금)?\s*(\d[\d,]*(?:\.\d+)?)\s*(억|천만|백만|만)?\s*원?\s*(?:이상|넘는|넘게|초과|부터)")


def prize_floor(q: str) -> int:
    """'상금 1000만원 이상'처럼 하한 금액(원)을 읽는다. 없으면 0. 단위가 없으면 만 원으로 본다('상금 500 이상')."""
    m = _PRIZE_MIN.search(q) if re.search(r"상금|시상|금액", q) else None
    if not m:
        return 0
    n = float(m[1].replace(",", ""))
    unit = {"억": 10 ** 8, "천만": 10 ** 7, "백만": 10 ** 6, "만": 10 ** 4}.get(m[2] or "만", 10 ** 4)
    return int(n * unit) if (m[2] or n < 100000) else int(n)


def detect_facets(q: str) -> dict:
    """질문의 조건을 규칙으로 뽑는다. 비어 있으면 조건 없음."""
    f: dict = {}
    for name, rx in _AUDIENCES.items():
        if re.search(rx, q):
            f["audience"] = name
            break
    kinds = [name for name, rx in KINDS.items() if re.search(rx, q, re.I)]
    if kinds:
        f["kinds"] = kinds
    if re.search(r"팀(으로|원|\s*참가|\s*단위)|단체|같이\s*나가|여럿이", q):
        f["team"] = True
    if floor := prize_floor(q):
        f["prize_min"] = floor
    if re.search(r"상금.{0,4}(큰|높|많)|(큰|높|많은).{0,4}상금|시상금.{0,4}(큰|높|많)", q):
        f["prize_sort"] = True
    return f


_UNFILTERED = [("외국인", r"외국인|해외\s*거주"), ("무료", r"무료|참가비\s*없"), ("개인 참가", r"혼자|개인\s*(?:으로|참가|전)"), ("온라인/오프라인", r"온라인|오프라인|비대면|대면"),
               ("지역", r"서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충청|충북|충남|전라|전북|전남|경상|경북|경남|제주|수도권")]


def ignored_conditions(q: str) -> list[str]:
    """질문에 있지만 이 봇이 공고에서 걸러 내지 못하는 조건. 조용히 무시하면 조건이 적용된 결과로 오해하므로 답에 밝힌다."""
    return [name for name, rx in _UNFILTERED if re.search(rx, q)]


# 주제가 아닌 군말(2026-12-17: '참가할 만한 거 추천해줘'가 주제 '참가할 만한 거'로 검색되어 모집 중 목록과 다른 공고가 나왔다)
_FILLER = re.compile(r"^(?:(?:참가|참여|지원|응모|도전)(?:할|해\s*볼)?|나갈|들어갈|해\s*볼|할)?\s*만한$|^(?:거|것|추천|추천해|괜찮은?|좋은)$")


def clean_topic(q: str) -> str:
    t = _STOP.sub(" ", norm_text(q))
    t = re.sub(r"[을를이가은는에서의도로]\s+", " ", t + " ")
    t = re.sub(r"((?:참가|참여|지원|응모|도전)(?:할|해\s*볼)?|나갈|들어갈|해\s*볼|할)\s+만한", r"\1만한", t)   # '참가할 만한' → 한 낱말
    return norm_text(" ".join(w for w in t.split() if not _FILLER.match(w)))


_BROAD = {"ai", "인공지능", "대학생", "대학원생", "청소년", "일반인", "직장인", "학생", "누구나"}


def is_broad(topic: str) -> bool:
    """주제가 'AI'·'대학생'처럼 모든 공고에 해당하는 말뿐인가(수집 자체가 AI 공고만 모으고, 대상은 facets로 거른다).
    이런 질문은 검색 순위가 아니라 모집 중 전체를 마감 순으로 보여 준다."""
    words = {w for w in re.findall(r"[0-9A-Za-z가-힣]+", (topic or "").lower()) if len(w) >= 2}
    return not (words - _BROAD)


def detect_aspects(q: str) -> list[str]:
    """질문에 들어 있는 항목을 모두(시상과 참가 자격을 함께 물으면 둘 다)."""
    return [asp for asp, kws in ASPECTS.items() if any(k in q for k in kws)]


def analyze(q: str, today: date) -> ContestQuery:
    q = norm_text(q)
    asps = detect_aspects(q)
    cq = ContestQuery(raw=q, aspects=asps, facets=detect_facets(q))
    cq.include_closed = bool(re.search(r"마감된|지난|종료된|끝난|예전", q))

    if re.search(r"수상작|우수작|입상작|수상자|우승작|(대상|최우수상).{0,6}(분석|특징)|수상.{0,6}특징", q):
        cq.intent = "winners"
        return cq
    win = parse_window(q, today)
    soon = re.search(r"마감\s*임박|곧\s*마감|마감.{0,4}임박|마감되는|마감인|마감하는", q) or (win and "마감" in q)
    if soon and not (cq.aspects == ["period"] and not win and "마감되는" not in q and "임박" not in q):
        cq.intent = "deadline_soon"
        cq.since, cq.until = win if win else (today, today + timedelta(days=7))
        if cq.include_closed and win:                       # '마감된'은 이미 지난 것만
            cq.until = min(cq.until, today - timedelta(days=1))
        cq.window_days = (cq.until - today).days
        cq.topic = clean_topic(q)
        return cq
    if re.search(r"새로\s*올라온|최근\s*올라온|방금\s*올라온|올라온\s*지\s*얼마|신규|새\s*공고|새로운\s*공모전|이번\s*주.{0,6}올라", q):
        cq.intent = "new"
        cq.window_days = 7
        cq.topic = clean_topic(q)
        return cq
    cq.topic = clean_topic(q)
    cq.intent = "search"
    return cq


_TITLE_STOP = {"공모전", "대회", "알려줘", "알려", "시상", "내역", "참가", "자격", "대상", "있어", "뭐야", "주제", "심사",
               "기준", "접수", "기간", "일정", "상금", "혜택", "대한", "관련", "모집", "현재", "지금", "마감", "마감일", "언제", "언제야", "언제까지",
               "며칠", "몇일", "알려주세요", "심사기준", "시상내역", "참가자격", "참가대상", "접수기간", "시상금", "상금액", "궁금", "얼마", "공모", "주최", "주관", "어디", "어디야", "어디서", "누구"}
_PARTICLE = re.compile(r"(에서는|에서|에게|으로|이랑|하고|이나|까지|부터|에는|은|는|이|가|을|를|의|에|도|로|와|과|랑)$")


_ALIAS = {"케이워터": "K-water", "케이-워터": "K-water", "케이 워터": "K-water"}


def _squash(s: str) -> str:
    """자주 쓰는 음역('케이워터')을 영문 표기로 바꾼다."""
    for k, v in _ALIAS.items():
        s = s.replace(k, v)
    return s


def _strip(t: str) -> str:
    """'날개를' → '날개'. 조사를 떼어 질문과 제목의 낱말이 맞게 한다(떼고 두 글자 미만이 되면 그대로)."""
    r = _PARTICLE.sub("", t)
    return r if len(r) >= 2 and re.search(r"[가-힣]", t) else t


def _tokens(s: str) -> set[str]:
    return {_strip(t) for t in re.findall(r"[0-9A-Za-z가-힣]+", _squash(norm_text(s)).lower()) if len(t) >= 2 and t not in _TITLE_STOP} - _TITLE_STOP


_GENERIC = {"인공지능", "해커톤", "데이터", "경진대회", "아이디어", "ai", "대학생", "영상", "챌린지", "서비스", "기획", "개발", "해결", "활용"}


def _ordered(s: str) -> list[str]:
    return [_strip(t) for t in re.findall(r"[0-9A-Za-z가-힣]+", _squash(norm_text(s)).lower()) if len(t) >= 2 and t not in _TITLE_STOP and _strip(t) not in _TITLE_STOP]


def _phrase_match(q: str, title: str) -> bool:
    """질문과 제목에 같은 순서로 이어진 낱말 둘 이상(여섯 글자 이상, 흔한 말만으로는 안 됨)이 있으면 그 공모전을 가리키는 것으로 본다.
    질문에 군더더기가 길게 붙어도 이름 부분이 그대로 있으면 찾기 위한 보완."""
    qs, ts = _ordered(q), _ordered(title)
    for i in range(len(qs)):
        for j in range(len(ts)):
            k = 0
            while i + k < len(qs) and j + k < len(ts) and qs[i + k] == ts[j + k]:
                k += 1
            run = qs[i:i + k]
            if k >= 2 and sum(len(t) for t in run) >= 6 and any(t not in _GENERIC for t in run):
                return True
    return False


def _longest_run(q: str, title: str) -> int:
    """질문과 제목에 같은 순서로 이어진 낱말의 최대 개수."""
    qs, ts = _ordered(q), _ordered(title)
    best = 0
    for i in range(len(qs)):
        for j in range(len(ts)):
            k = 0
            while i + k < len(qs) and j + k < len(ts) and qs[i + k] == ts[j + k]:
                k += 1
            best = max(best, k)
    return best


def find_title(q: str, titles: dict[str, str], allow_single: bool = False) -> str | None:
    """질문에 들어 있는 공모전 이름을 시트 제목과 비교해 activity_id를 돌려준다. 확실하지 않으면 None.
    allow_single: 상세 항목(시상·심사 등)을 물은 질문이면, 질문의 이름 낱말이 하나뿐이어도 제목 하나에만 있으면 그 공고로 본다."""
    qt, ql = _tokens(q), _squash(norm_text(q)).lower()
    scored: list[tuple[int, str]] = []
    for aid, title in titles.items():
        tt = _tokens(title)
        if not tt or not qt:
            continue
        qo, to = _ordered(q), _ordered(title)
        qj, tj = {a + b for a, b in zip(qo, qo[1:])}, {a + b for a, b in zip(to, to[1:])}
        # 인접한 두 낱말을 붙인 것이 상대의 한 낱말과 같으면('춘천 MBC' = '춘천MBC') 두 낱말이 맞은 것으로 센다
        score = len(qt & tt) + 2 * len(qj & tt) + 2 * len(tj & qt)
        whole = _squash(norm_text(title)).lower() in ql
        if whole:
            score += 5
        elif not ((qt & tt) - _GENERIC) and not (qj & tt) and not (tj & qt):
            continue        # 겹친 낱말이 'AI'·'대학생' 같은 흔한 말뿐이면 이름이 아니라 조건이다('대학생이 참가할 수 있는 AI 공모전')
        if score >= 2 and (score / max(len(qt), 1) >= 0.5 or _phrase_match(q, title)):
            scored.append((score, aid))
    best, best_score = None, 0
    if scored:
        best_score, best = max(scored, key=lambda x: x[0])
        tied = {norm_text(titles[a]).lower() for sc, a in scored if sc == best_score}
        if best_score < 5 and len(tied) > 1:          # 제목 전체가 질문에 없고 서로 다른 제목이 같은 점수면 이름이 아니라 주제어('AI 해커톤')다 → 목록 검색으로 넘긴다
            # 단, 질문의 낱말 셋 이상이 같은 순서로 이어진 제목이 하나뿐이면 그 공고다
            # ('AI 게임 해커톤' → 'AI 게임 해커톤 2026'이지 'NHN 게임 X AI 해커톤'이 아님)
            runs = {a: _longest_run(q, titles[a]) for sc, a in scored if sc == best_score}
            top = max(runs.values())
            winners = [a for a, r in runs.items() if r == top]
            best = winners[0] if top >= 3 and len(winners) == 1 else None
    if best is None and allow_single and len(qt) == 1:
        (tok,) = qt
        if len(tok) >= 3 and tok not in _GENERIC:
            hit = [aid for aid, title in titles.items() if tok in _tokens(title)]
            if len(hit) == 1:
                return hit[0]
    return best
