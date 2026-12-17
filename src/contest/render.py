"""공모전 목록 한 건의 표시 규칙. 입출력 없이 문자열만 다루므로 단위 테스트로 직접 검증한다."""
import re
from datetime import date

from src.common.text import brief, dday, escape_slack, fmt_day, norm_text

PRIZE_WORDS = re.compile(r"상금|상장|상품|증정|지급|부상|혜택|포상|[대최우장]\w?상|금상|은상|동상|\d\s*(?:억|천만|백만|만)?\s*원")
_NOT_PRIZE_START = ("공모 일정", "일시", "일정", "장소")


def dedupe_words(t: str) -> str:
    """원문 제목의 '공모전 공모전'처럼 바로 이어 반복된 낱말을 한 번으로."""
    return re.sub(r"(\S{2,})(\s+\1)+", r"\1", t)


def _title_key(t: str) -> str:
    """비교용 제목: 앞의 [꼬리표]와 끝의 (~M/D)를 떼고 글자·숫자만(소문자)."""
    s = re.sub(r"^\s*(\[[^\]]*\]\s*)+", "", str(t or ""))
    s = re.sub(r"\(\s*~[^)]*\)\s*$", "", s)
    return re.sub(r"[^0-9a-z가-힣]", "", s.lower())


def same_contest(title_a: str, deadline_a, title_b: str, deadline_b) -> bool:
    """링커리어에 같은 대회가 공고 두 개로 올라온 경우(2026-12-14·17 'AI Co-Scientist Challenge Korea 2027'):
    마감일이 같고, 제목 앞부분이 짧은 쪽의 80% 이상 같으면 같은 대회로 본다. 'OO 1차'·'OO 2차'처럼 숫자만 다르면 다른 대회."""
    if not deadline_a or deadline_a != deadline_b:
        return False
    a, b = _title_key(title_a), _title_key(title_b)
    if min(len(a), len(b)) < 6:
        return bool(a) and a == b
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]:
        n += 1
    if n < len(a) and n < len(b) and a[n].isdigit() and b[n].isdigit():
        return False
    return n >= 0.8 * min(len(a), len(b))


def drop_same_contests(items: list[dict]) -> list[dict]:
    """목록에서 같은 대회의 두 번째 공고부터 뺀다(앞의 것이 남는다). 항목은 title·deadline을 가진 dict."""
    out: list[dict] = []
    for i in items:
        if not any(same_contest(i["title"], i.get("deadline"), o["title"], o.get("deadline")) for o in out):
            out.append(i)
    return out


# ---------------------------------------------------------------- 시상
def prize_text_ok(t: str) -> bool:
    """'시상' 칸에 일정표·안내문 같은 엉뚱한 글이 들어온 경우를 거른다: 상금·상장·등급 같은 시상 낱말이 있어야 한다."""
    t = t.strip()
    return bool(t) and not t.lstrip("-· ").startswith(_NOT_PRIZE_START) and "참가자 모집" not in t and bool(PRIZE_WORDS.search(t))


def prize_amount(t: str) -> int:
    """시상 문구에서 가장 큰 금액(원). '1억 2,000만 원'처럼 이어진 금액도 읽는다. 금액이 없으면 0."""
    best = 0
    for m in re.finditer(r"(\d[\d,]*)\s*억\s*(?:(\d[\d,]*)\s*만)?\s*원?", t or ""):
        best = max(best, int(m[1].replace(",", "")) * 10 ** 8 + int((m[2] or "0").replace(",", "")) * 10 ** 4)
    for m in re.finditer(r"(\d[\d,]*(?:\.\d+)?)\s*(천만|백만|만)?\s*원", t or ""):
        n = float(m[1].replace(",", ""))
        n *= {"천만": 10 ** 7, "백만": 10 ** 6, "만": 10 ** 4}.get(m[2] or "", 1)
        best = max(best, int(n))
    return best


def lead_amount(t: str) -> str:
    """금액이 든 항목(가장 큰 금액)을 맨 앞으로 옮긴다."""
    segs = [x.strip().lstrip("-·* ").strip() for x in re.split(r"\s*[·\n]\s*", t) if x.strip()]
    best = max(segs, key=prize_amount, default="")
    return " · ".join([best] + [x for x in segs if x != best]) if prize_amount(best) else t


def fmt_won(n: int) -> str:
    """원 단위 금액 → '300만 원', '1억 2,000만 원'. 만 원 아래는 어림한다(약)."""
    eok, man = divmod(n // 10000, 10000)
    t = " ".join(x for x in (f"{eok:,}억" if eok else "", f"{man:,}만" if man else "") if x) or f"{n:,}"
    return f"{'약 ' if n % 10000 and n >= 10000 else ''}{t} 원"


def amount_phrase(t: str) -> str:
    """목록용 시상: 글을 자르지 않고 금액만. '총상금 …'이 있으면 그것, 없으면 가장 큰 금액을 '최고 …'로."""
    lead = lead_amount(t).split(" · ")[0]
    m = re.search(r"(?:총\s*상금|시상금|상금|총)[:\s]*\d[\d,.]*\s*(?:억|천만|백만|만)?\s*원(?:\s*규모)?", lead)
    if m:
        return m[0]
    n = prize_amount(t)
    return f"최고 {fmt_won(n)}" if n else ""


# ---------------------------------------------------------------- 제목
_TITLE_CUT = re.compile(r",\s|:\s|\s[¦|\-]\s|\sl\s")


def short_title(t: str) -> str:
    """목록에 보일 제목. 앞쪽 [기관]·『』, 끝의 (~M/D)·'참가자 모집', 쉼표·콜론 뒤 부제를 줄인다(링크는 그대로). 줄일 수 없으면 원문."""
    orig = dedupe_words(t)
    s = re.sub(r"\s*\(~[^)]*\)\s*$", "", orig)
    s = re.sub(r"\s*(?:참가자|참가팀|참여팀|참가|참여자)\s*(?:모집|공모)\s*$", "", s)
    while (n := re.sub(r"^\s*(?:\[[^\]]{1,30}\]|【[^】]{1,30}】)\s*", "", s)) != s:
        s = n
    s = re.sub(r"[『』「」]", "", s).strip()
    if len(s) > 28 and (m := _TITLE_CUT.search(s)) and m.start() >= 6:
        s = s[:m.start()].strip()
    return s if len(s) >= 6 else orig


# ---------------------------------------------------------------- 참가 대상
_GROUPS = (("대학생", r"대학생|대학원생|대학\(원\)생|대학교?.{0,8}(재학|휴학)"),
           ("청소년", r"청소년|중학생|고등학생|초등학생|중·고|초·중|(초등|중|고등)학교"),
           ("일반인", r"일반인|직장인|성인"))
_NOT_ELIGIBILITY = re.compile(r"공모\s*기간|접수\s*기간|일정|참고사항|\d{4}\s*\.|^[■□▶▷◆◇●○※]")


def clean_eligibility(t: str) -> str:
    return re.sub(r"^[\s\-·•\*]*(대상\s*)?[\-·:]*\s*", "", t).strip()


def _age_label(t: str) -> str:
    rng = re.search(r"(\d+)\s*세?\s*~\s*(?:만\s*)?(\d+)\s*세", t)
    if rng:
        return f"만 {rng[1]}~{rng[2]}세"
    ages = sorted({int(x) for x in re.findall(r"(\d+)\s*세", t) if 1 <= int(x) <= 100})
    if len(ages) >= 2:
        return f"만 {ages[0]}~{ages[-1]}세"
    if ages:
        under, over = bool(re.search(r"이하|까지|미만", t)), "이상" in t
        if under != over:                       # 이상·이하가 함께 있거나 둘 다 없으면 방향을 알 수 없어 뺀다
            return f"만 {ages[0]}세 " + ("이하" if under else "이상")
    return ""


def _team_label(t: str) -> str:
    if re.search(r"개인\s*(참가)?\s*(만|단독)", t):
        return "개인만"
    m = next((x for x in re.finditer(r"(\d+)\s*인\s*(이하|이내)?", t) if int(x[1]) <= 10), None)   # 50인처럼 큰 숫자는 모집 규모
    if m:
        return "개인" if m[1] == "1" else f"{m[1]}인{' ' + m[2] if m[2] else ''} 팀"
    return "팀 가능" if re.search(r"팀|단체", t) else ""


_TARGET_NAMES = {"대상 제한 없음": "누구나", "직장인/일반인": "일반인"}


def targets_label(targets: str) -> str:
    """시트 G열(링커리어 분류 '대학생, 직장인/일반인') → '대학생/일반인'. '대상 제한 없음'이 있으면 '누구나'."""
    names = [t.strip() for t in (targets or "").split(",") if t.strip()]
    if "대상 제한 없음" in names:
        return "누구나"
    return "/".join(_TARGET_NAMES.get(n, n) for n in names)


def eligibility_label(t: str, targets: str = "") -> str:
    """참가 대상을 '누구나, 무료, 5인 팀' 같은 짧은 라벨로. 누구인지는 시트의 링커리어 분류(targets)를 먼저 쓰고,
    나이·무료·팀 규모는 본문에서 붙인다. 규칙에 걸리는 게 없으면 짧은 원문만 쓰고, 긴 문장은 뺀다."""
    t = clean_eligibility(t)
    if who_sheet := targets_label(targets):
        age = _age_label(t)
        extras = [x for x in ("무료" if "무료" in t else "", _team_label(t)) if x]
        return ", ".join([who_sheet + (f"/{age}" if age else "")] + extras)
    if not t:
        return ""
    if re.search(r"제한\s*없|누구나|누구든|무관", t):
        who = ["누구나"]
    else:
        who = [name for name, rx in _GROUPS if re.search(rx, t)] or (["누구나"] if "국민" in t else [])
    if age := _age_label(t):
        who.append(age)
    parts = ["/".join(who)] if who else []
    if "무료" in t:
        parts.append("무료")
    if team := _team_label(t):
        parts.append(team)
    if parts:
        return ", ".join(parts)
    if _NOT_ELIGIBILITY.search(t):
        return ""                               # 일정·안내 문구가 대상 칸에 들어온 경우
    return norm_text(t) if len(norm_text(t)) <= 22 else ""      # 짧은 원문('충남도민')만. 긴 문장은 자르지 않고 뺀다(질문하면 전체를 보여 준다)


# ---------------------------------------------------------------- 한 건
def render_item(it: dict, today: date) -> str:
    """항목마다 한 줄씩, 판단에 중요한 순서: 제목(링크) / 마감 / 대상 / 시상(금액이 있을 때만) / 주최. 값이 없는 줄은 뺀다.
    항목 이름과 값을 ':'로 나눈다('대상: 대학생'). 마감이 3일 이내면 ⏰."""
    lines = [f"*<{it['url']}|{escape_slack(short_title(it['title']))}>*"]
    if it["deadline"]:
        n = (it["deadline"] - today).days
        lines.append(f"{'⏰ ' if 0 <= n <= 3 else ''}마감: {fmt_day(it['deadline'], today)} · *{dday(n)}*")
    else:
        lines.append("마감: 확인 필요")
    if label := eligibility_label(it["eligibility"], it.get("targets", "")):
        lines.append(f"대상: {escape_slack(label)}")
    if it.get("sheet_prize_won"):                       # 시트의 링커리어 '시상 규모'(총액)를 먼저 쓴다
        pz = f"총 상금 {fmt_won(it['sheet_prize_won'])}"
    else:
        pz = amount_phrase(it["prize"]) if prize_text_ok(it["prize"]) else ""
        if not pz and it.get("prize_won"):              # 본문에 금액이 없고 상세 페이지의 '시상 규모'만 있는 공고
            pz = f"총 상금 {fmt_won(it['prize_won'])}"
    if pz:
        lines.append(f"시상: {escape_slack(pz)}")
    if it["host"]:
        lines.append(f"주최: {escape_slack(brief(norm_text(it['host']), 30, clauses=True))}")
    return "\n".join(lines)
