"""코딩테스트 오늘의 문제: 시트의 문제 목록에서 플랫폼별로 하나씩 골라 기수별 코딩테스트 채널에 올린다 (목록은 시트, 게시는 봇).

- 시트는 코딩 Apps Script 웹 앱(app_script/coding_notice.gs)을 거쳐 읽는다(시트를 공개 공유하지 않아도 된다).
- 기수별 채널(CODING_CHANNEL_PATTERN '코딩테스트-{n}기', CODING_FIRST_COHORT 5기=2026년 입학): 채널은 시작 연도에 '1년' 탭(입문), 다음 해 '2년'(초급), 그다음 해 '3년'(중급)을 보낸다.
  3년이 지나면 그 채널에는 더 보내지 않는다(새 기수는 새 채널). 해마다 그해의 탭을 처음부터 보낸다.
- 시작일(CODING_START_DATE) 이후, 보내는 달(CODING_MONTHS, 기본 3~6월·9~12월)의 평일(공휴일 제외, CODING_SKIP_HOLIDAYS)
  CODING_POST_AT 이후 하루 한 번, 채널마다 백준·프로그래머스·SWEA에서 그해 그 채널이 아직 보내지 않은 첫 문제를 하나씩 모아 메시지 하나로 올린다.
  시트 F열에 '건너뜀'이라고 적은 문제는 보내지 않는다.
- 보낸 문제는 data/coding_notice_state.json에 채널·연도별로 남긴다(기준 기록). 그 뒤 웹 앱으로 그 탭 F열에 '완료 <연도>'를 적는다(사람이 보는 표시).
  시트 쓰기가 실패하면 unsynced에 남겨 다음 주기에 다시 적는다(같은 문제를 다시 보내지는 않는다).
- 봇이 늦게 켜져도 CODING_LATE_MIN 안이면 그날 문제를 보낸다. 제어판의 coding_send가 꺼져 있으면 보내지 않는다.
  채널이 아직 없거나 봇이 초대되지 않았으면 그 채널만 건너뛰고(시트도 읽지 않음, 오류 로그는 하루 한 번) 다른 채널은 보낸다.
  채널을 만들고 초대하면 그날 안에 다음 주기에 보낸다.

명령줄:
  python -m src.coding.notice --status [--date 2027-03-02]              채널별 진도와 다음 문제(상태 변경 없음)
  python -m src.coding.notice --preview [--date 2027-03-02]             그날 채널별로 보낼 메시지를 글로 출력(상태 변경 없음)
  python -m src.coding.notice --test-post --channel 봇-테스트 [--date …]  그 메시지를 [TEST]로 그 채널에 올림(상태 변경 없음)
  python -m src.coding.notice --forget 코딩테스트-6기 programmers 42576  그 채널의 올해 기록에서 지움(다시 보낸다)
  python -m src.coding.notice --sync                                    시트에 아직 적지 못한 '완료'를 지금 적음
"""
import argparse
import logging
import re
import threading
from datetime import date, datetime

import requests

from src import config, control
from src.common import posting
from src.common.files import read_json, write_json
from src.common.posting import NotInChannel  # noqa: F401  (밖에서 notice.NotInChannel로 잡는다)
from src.common.text import kst_now

log = logging.getLogger(__name__)

WEEKDAY_KO = "월화수목금토일"
PLATFORMS = [   # (키, 표시 이름) — 메시지 순서(2026-12-17: 백준 → 프로그래머스 → SWEA, 이름은 영문)
    ("baekjoon", "Baekjoon"),
    ("programmers", "Programmers"),
    ("swea", "Software Expert Academy"),
]
LABELS = dict(PLATFORMS)
YEAR_TABS = ("1년", "2년", "3년")   # 시트 탭 이름의 뒷부분('Baekjoon 1년' …). 기수 1년 차 입문, 2년 차 초급, 3년 차 중급


class HookError(RuntimeError):
    """코딩 웹 앱 요청 실패(주소·토큰 값은 메시지에 넣지 않는다)."""


# ---------------------------------------------------------------- 웹 앱
def hook(action: str, **kw) -> dict:
    if not config.CODING_HOOK_URL or len(config.CODING_HOOK_TOKEN) < 32:
        raise HookError("CODING_HOOK_URL 또는 CODING_HOOK_TOKEN(32자 이상)이 없습니다")
    try:
        r = requests.post(config.CODING_HOOK_URL, json={"token": config.CODING_HOOK_TOKEN, "action": action, **kw},
                          timeout=config.HTTP_TIMEOUT_SEC * 3)   # Apps Script는 시트를 열어 응답이 느릴 수 있다
        data = r.json()
    except Exception as e:
        raise HookError(f"웹 앱 요청 실패({action}): {type(e).__name__}") from None
    if not data.get("ok"):
        raise HookError(f"웹 앱이 거절({action}): {data.get('error', r.status_code)}")
    return data


def list_candidates(tab: str) -> dict[str, list[dict] | None]:
    """그 연차 탭('1년' …)의 행 전부(플랫폼별, 위에서부터). 탭이 없는 플랫폼은 None."""
    return hook("list", tab=tab)["platforms"]


# ---------------------------------------------------------------- 기수·연차
def stage(start_year: int, year: int) -> int | None:
    """시작 연도가 start_year인 채널이 year에 보낼 연차(0='1년' 1='2년' 2='3년'). 시작 전이거나 3년이 지났으면 None."""
    k = year - start_year
    return k if 0 <= k < len(YEAR_TABS) else None


def cohorts(year: int) -> list[tuple[int, str]]:
    """그해 보낼 수 있는 기수 채널 [(입학 연도, 채널 이름)]. CODING_COHORTS를 직접 적었으면 그것, 아니면 패턴으로 계산
    (그해와 앞의 두 해에 입학한 기수, 첫 기수보다 앞은 빼고)."""
    if config.CODING_COHORTS:
        return list(config.CODING_COHORTS)
    first_n, first_year = config.CODING_FIRST_COHORT
    return [(y, config.CODING_CHANNEL_PATTERN.format(n=first_n + y - first_year))
            for y in range(max(first_year, year - len(YEAR_TABS) + 1), year + 1)]


def active_channels(year: int) -> list[tuple[str, str]]:
    """그해 보내는 채널들 [(채널, 연차 탭)]."""
    out = []
    for start, name in cohorts(year):
        k = stage(start, year)
        if k is not None:
            out.append((name, YEAR_TABS[k]))
    return out


# ---------------------------------------------------------------- 상태
# {"channels": {채널: {"sent": [{year, date, platform, num, title, level}], "days": ["YYYY-MM-DD"]}},
#  "unsynced": [{tab, platform, num, mark}]}
def _state_path():
    return config.DATA_DIR / "coding_notice_state.json"


def load_state() -> dict:
    st = read_json(_state_path()) or {}
    st.setdefault("channels", {})
    st.setdefault("unsynced", [])
    return st


def _ch(st: dict, name: str) -> dict:
    ch = st["channels"].setdefault(name, {})
    ch.setdefault("sent", [])
    ch.setdefault("days", [])
    return ch


def save_state(st: dict) -> None:
    for ch in st["channels"].values():
        ch["days"] = ch.get("days", [])[-60:]
    write_json(_state_path(), st, indent=1)


def _num(num) -> str:
    s = str(num).strip()
    if s.endswith(".0") and s[:-2].isdigit():   # 시트 숫자 칸이 42576.0으로 올 때
        s = s[:-2]
    return s


def _key(platform: str, num) -> str:
    return f"{platform}:{_num(num)}"


def sent_keys(st: dict, channel: str, year: int) -> set[str]:
    """그 채널이 그해 보낸 문제(해가 바뀌면 다른 탭이므로 그해 것만 본다)."""
    return {_key(x["platform"], x["num"]) for x in _ch(st, channel)["sent"] if x.get("year") == year}


# ---------------------------------------------------------------- 고르기
def pick(cands: dict, sent: set[str]) -> tuple[list[tuple[str, dict]], list[str]]:
    """플랫폼마다 보내지 않은 첫 행. (고른 것 [(플랫폼, 행)], 보낼 게 없는 플랫폼 이름).
    난이도로 거르지 않는다: 보낼 문제와 순서는 시트의 탭이 정한다. F열이 '건너뜀'인 행은 뺀다."""
    picks, empty = [], []
    for key, label in PLATFORMS:
        row = next((r for r in (cands.get(key) or [])
                    if _key(key, r["num"]) not in sent and str(r.get("f") or "").strip() != "건너뜀"), None)
        if row:
            picks.append((key, row))
        else:
            empty.append(label)
    return picks, empty


# ---------------------------------------------------------------- 메시지
# 세 사이트 공통 난이도 묶음(2026-12-16, 문제 제목·백준 태그를 보고 경계를 다시 잡음). 메시지에는 묶음만 보인다.
#   입문(입출력·조건·반복)            : 프로그래머스 Lv.0 · SWEA D1 · 백준 새싹~B4
#   초급(배열·문자열 구현, 작은 완전탐색): Lv.1 · D2 · B3~B1
#   중급(스택·큐·해시, 그리디, BFS/DFS, 기초 DP): Lv.2 · D3 · 실버
#   고급(최단경로·MST·서로소 집합·심화 DP)    : Lv.3 이상 · D4 이상 · 골드 이상
# 백준 태그 기준: B4까지 기초 태그만인 문제가 92% 이상, S5부터 중급 개념이 절반 이상. SWEA D4는 MST·서로소 집합·플로이드가 중심.
# 프로그래머스 SQL 문제와 묶음 안의 예외(SWEA D2의 스택·BFS, Lv.2 끝의 고난도)는 사이트 등급 그대로 둔다.
LEVELS = ("입문", "초급", "중급", "고급")


def level_rank(platform: str, tier) -> int | None:
    """시트의 사이트 고유 난이도 → 묶음 번호(0 입문 ~ 3 고급). 읽을 수 없으면 None."""
    t = str(tier or "").strip()
    if not t:
        return None
    if platform == "programmers":
        m = re.search(r"\d+", t)
        return min(int(m.group()), 3) if m else None
    if platform == "swea":
        m = re.fullmatch(r"[Dd]\s*(\d+)", t)
        if not m:
            return None
        return min(max(int(m.group(1)) - 1, 0), 3)   # D1 입문, D2 초급, D3 중급, D4 이상 고급
    if t.lower() == "sprout":
        return 0
    if len(t) < 2 or not t[1:].strip().isdigit():
        return None
    g, n = t[0].upper(), int(t[1:].strip())
    if g == "B":
        return 0 if n >= 4 else 1
    return {"S": 2, "G": 3, "P": 3, "D": 3, "R": 3}.get(g)


def level_label(platform: str, tier) -> str:
    rank = level_rank(platform, tier)
    return LEVELS[rank] if rank is not None else "난이도 -"


def percent(v) -> str:
    s = str(v).strip()
    if "%" in s:
        return s
    try:
        return f"{float(s) * 100:.2f}%"
    except ValueError:
        return s


def _count(v) -> str:
    try:
        return f"{int(float(str(v).replace(',', ''))):,}"
    except ValueError:
        return ""


def url_for(platform: str, r: dict) -> str:
    num = _num(r["num"])
    if platform == "programmers":
        return f"https://school.programmers.co.kr/learn/courses/30/lessons/{num}"
    if platform == "swea":
        return f"https://swexpertacademy.com/main/code/problem/problemDetail.do?contestProbId={r.get('hash', '')}"
    return f"https://www.acmicpc.net/problem/{num}"


def stats(platform: str, r: dict) -> str:
    out = []
    if platform == "baekjoon":
        if str(r.get("d") or "").strip():
            out.append(f"분류: {str(r['d']).strip()}")
        if _count(r.get("e")):
            out.append(f"맞힌 사람 {_count(r['e'])}명")
    else:
        if _count(r.get("d")):
            out.append(f"참여 {_count(r['d'])}명")
        if str(r.get("e") or "").strip():
            out.append(f"정답률 {percent(r['e'])}")
    return " · ".join(out)


def _esc(s: str) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("|", "｜")


def today_label(d: date) -> str:
    return f"{d.month:02d}/{d.day:02d}({WEEKDAY_KO[d.weekday()]})"


def build_message(picks: list[tuple[str, dict]], empty: list[str], today: date, test: bool = False, note: str = "") -> dict:
    """note는 시험 게시에서 어느 채널용인지 적을 때만(실제 게시에는 넣지 않는다)."""
    header = ("🧪 [TEST] " if test else "") + "오늘의 코딩테스트 문제 · " + today_label(today) + (f" ({note})" if note else "")
    blocks = [{"type": "header", "text": {"type": "plain_text", "text": header, "emoji": True}},
              {"type": "context", "elements": [{"type": "mrkdwn", "text": "세 문제 중 하나를 골라 풀어 보세요."}]}]
    lines = [header]
    for key, r in picks:
        url, level = url_for(key, r), level_label(key, r.get("tier"))
        title = f"{_num(r['num'])}번 : {r.get('title', '')}"
        st = stats(key, r)
        blocks.append({"type": "divider"})
        # 버튼 없이 굵은 제목이 곧 문제 링크(2026-12-16: 버튼과 제목 링크가 같은 일을 해 하나로)
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f"*{LABELS[key]}*  `{level}`\n*<{url}|{_esc(title)}>*"}})
        if st:
            blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": st}]})
        lines.append(f"{LABELS[key]} [{level}] {title} {url}")
    if empty:
        note = ", ".join(empty) + ": 오늘은 보낼 문제가 없습니다."
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": note}]})
        lines.append(note)
    return {"text": "\n".join(lines), "blocks": blocks}   # text는 알림 미리보기용


# ---------------------------------------------------------------- 게시
def channel_for(client, name: str) -> str:
    return posting.channel_for(client, name, "코딩 게시")


_holidays = None


def is_holiday(d: date) -> bool:
    """한국 공휴일인가(설·추석 등 음력 공휴일과 대체공휴일 포함, holidays 라이브러리가 해마다 계산).
    라이브러리를 불러오지 못하면 공휴일이 아닌 것으로 본다(보내지 않는 것보다 보내는 편이 낫다)."""
    global _holidays
    if _holidays is None:
        try:
            import holidays
            _holidays = holidays.country_holidays("KR")
        except Exception as e:
            log.warning("공휴일 목록을 불러오지 못해 공휴일에도 보냄: %s", type(e).__name__)
            _holidays = {}
    return d in _holidays


def due(now: datetime) -> bool:
    """시작일(CODING_START_DATE) 이후, 보내는 달(CODING_MONTHS)의 평일, 공휴일이 아니고, 게시 시각 이후 CODING_LATE_MIN 안."""
    if now.month not in config.CODING_MONTHS:
        return False
    if config.CODING_START_DATE and now.date().isoformat() < config.CODING_START_DATE:
        return False
    if config.CODING_SKIP_HOLIDAYS and is_holiday(now.date()):
        return False
    return posting.in_window(now, config.CODING_POST_AT, config.CODING_WEEKDAYS, config.CODING_LATE_MIN)


def sync(st: dict | None = None) -> int:
    """시트에 아직 적지 못한 '완료'를 적는다. 적은 수를 돌려준다."""
    st = st or load_state()
    if not st["unsynced"]:
        return 0
    res = hook("done", items=st["unsynced"])
    done = res.get("marked", []) + res.get("notfound", [])
    gone = {(x.get("tab"), _key(x["platform"], x["num"])) for x in done}
    for x in res.get("notfound", []):
        log.warning("코딩 완료 표시: 시트 %s 탭에서 %s %s번을 찾지 못함(건너뜀)", x.get("tab"), LABELS.get(x["platform"], x["platform"]), x["num"])
    st["unsynced"] = [x for x in st["unsynced"] if (x.get("tab"), _key(x["platform"], x["num"])) not in gone]
    save_state(st)
    return len(res.get("marked", []))


def plan(st: dict, day: date, cands_for=None, only=None) -> list[tuple[str, str, list, list]]:
    """그날 채널별로 보낼 것 [(채널, 탭, picks, empty)]. 이미 보낸 채널은 뺀다(only를 주면 그 채널만). 탭 목록은 탭마다 한 번만 읽는다."""
    cache, out = {}, []
    cands_for = cands_for or list_candidates
    for name, tab in active_channels(day.year):
        if day.isoformat() in _ch(st, name)["days"] or (only is not None and name not in only):
            continue
        if tab not in cache:
            cache[tab] = cands_for(tab)
        picks, empty = pick(cache[tab], sent_keys(st, name, day.year))
        out.append((name, tab, picks, empty))
    return out


_off_logged: str | None = None
_missing_logged: set[tuple[str, str]] = set()    # (날짜, 채널): 채널이 없거나 초대 전이면 하루 한 번만 오류 로그


def check_and_post(client, now: datetime | None = None) -> bool:
    """보낼 때가 되었으면 채널마다 오늘의 문제를 올린다. 하나라도 올렸으면 True."""
    global _off_logged
    now = now or kst_now()
    if not due(now):
        return False
    st = load_state()
    today = now.date()
    todo = [(name, tab) for name, tab in active_channels(today.year) if today.isoformat() not in _ch(st, name)["days"]]
    if not todo:
        return False
    if not control.allows("coding_send"):
        if _off_logged != today.isoformat():
            log.info("코딩 문제: 제어판에서 꺼져 있어 오늘은 보내지 않음")
            _off_logged = today.isoformat()
        return False
    cids = {}
    for name, _tab in todo:                              # 채널부터 확인: 없거나 초대 전이면 시트도 읽지 않고 그날은 열어 둔다
        try:
            cids[name] = channel_for(client, name)
        except NotInChannel as e:
            if (today.isoformat(), name) not in _missing_logged:
                _missing_logged.add((today.isoformat(), name))
                log.error("코딩 문제 게시 못 함: %s", e)
    if not cids:
        return False
    posted = False
    for name, tab, picks, empty in plan(st, today, only=cids):
        ch, cid = _ch(st, name), cids[name]
        if not picks:
            log.error("코딩 문제: #%s(%s 탭)에 보낼 문제가 없습니다. 시트를 확인하세요", name, tab)
            ch["days"].append(today.isoformat())        # 오늘은 더 시도하지 않는다
            save_state(st)
            continue
        msg = build_message(picks, empty, today)
        client.chat_postMessage(channel=cid, text=msg["text"], blocks=msg["blocks"], unfurl_links=False, unfurl_media=False)
        for key, r in picks:
            num = _num(r["num"])
            ch["sent"].append({"year": today.year, "date": today.isoformat(), "platform": key, "num": num,
                               "title": r.get("title", ""), "level": level_label(key, r.get("tier"))})
            st["unsynced"].append({"tab": tab, "platform": key, "num": num, "mark": f"완료 {today.year}"})
            log.info("코딩 문제 게시: #%s %s %s번 %s", name, LABELS[key], num, r.get("title", ""))
        ch["days"].append(today.isoformat())
        posted = True
        save_state(st)                  # 채널마다 바로 저장: 다음 채널에서 오류가 나도 이 채널에 다시 보내지 않는다.
                                        # 기준 기록을 먼저 남기고 시트는 그다음(시트 쓰기가 실패해도 다시 보내지 않음)
    if posted:
        try:
            sync(st)
        except HookError as e:
            log.warning("코딩 완료 표시를 시트에 적지 못함(다음 주기에 다시): %s", e)
    return posted


def loop(client, stop: threading.Event | None = None) -> None:
    stop = stop or threading.Event()
    log.info("코딩 문제 게시 켜짐: 평일 %02d:%02d, %s월, 공휴일 %s, 시작일 %s, 채널 %s", *config.CODING_POST_AT,
             "·".join(map(str, config.CODING_MONTHS)), "쉼" if config.CODING_SKIP_HOLIDAYS else "보냄",
             config.CODING_START_DATE or "없음",
             ", ".join(f"#{n}({y}~)" for y, n in config.CODING_COHORTS) or
             "#%s (%d기=%d년 입학부터)" % (config.CODING_CHANNEL_PATTERN, *config.CODING_FIRST_COHORT))
    while not stop.is_set():
        try:
            st = load_state()
            if st["unsynced"]:
                sync(st)
            check_and_post(client)
        except HookError as e:
            log.warning("코딩 문제: %s (다음 주기에 다시)", e)
        except Exception:
            log.exception("코딩 문제 게시 실패(다음 주기에 다시 시도)")
        stop.wait(config.CODING_POLL_MIN * 60)


# ---------------------------------------------------------------- 명령줄
def status_text(st: dict, day: date, cands_for=None) -> str:
    lines = []
    cache = {}
    cands_for = cands_for or list_candidates
    for name, tab in active_channels(day.year) or []:
        mine = [x for x in _ch(st, name)["sent"] if x.get("year") == day.year]
        last = f"마지막 {mine[-1]['date']} {LABELS[mine[-1]['platform']]} {mine[-1]['num']}번" if mine else "보낸 문제 없음"
        if tab not in cache:
            cache[tab] = cands_for(tab)
        picks, _ = pick(cache[tab], sent_keys(st, name, day.year))
        nxt = ", ".join(f"{LABELS[k]} {r['num']}번" for k, r in picks) or "없음"
        lines.append(f"#{name} ({day.year}년 {tab} 탭): {len(mine)}문제 보냄, {last} / 다음 {nxt}")
    if not lines:
        lines.append(f"{day.year}년에 보내는 채널이 없습니다({cohorts(day.year)})")
    lines.append(f"시트에 아직 적지 못한 완료: {len(st['unsynced'])}건")
    return "\n".join(lines)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="코딩 문제 게시 상태 확인·시험(--forget 외에는 상태를 바꾸지 않음)")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--test-post", action="store_true")
    ap.add_argument("--channel", default="봇-테스트")
    ap.add_argument("--date", help="이 날짜 기준으로 보기(YYYY-MM-DD, 기본 오늘)")
    ap.add_argument("--forget", nargs=3, metavar=("CHANNEL", "PLATFORM", "NUM"))
    ap.add_argument("--sync", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    st = load_state()
    day = date.fromisoformat(a.date) if a.date else kst_now().date()
    if a.forget:
        name, plat, num = a.forget
        name, k = name.lstrip("#"), _key(plat, num)
        ch = _ch(st, name)
        before = len(ch["sent"])
        ch["sent"] = [x for x in ch["sent"] if not (x.get("year") == day.year and _key(x["platform"], x["num"]) == k)]
        save_state(st)
        print(f"#{name} {day.year}년 {k}: 기록 {before - len(ch['sent'])}건 지움")
        return
    if a.sync:
        print(f"시트에 완료 {sync(st)}건 적음")
        return
    if a.status:
        print(status_text(st, day))
    if a.preview or a.test_post:
        client = None
        if a.test_post:
            from slack_sdk import WebClient
            client = WebClient(token=config.env("SLACK_BOT_TOKEN"))
        items = plan(st, day)
        if not items:
            print(f"{day}에 보낼 채널이 없습니다")
        for name, tab, picks, empty in items:
            msg = build_message(picks, empty, day, test=a.test_post, note=f"#{name} · {tab} 탭" if a.test_post else "")
            if a.preview:
                print(f"--- #{name} ({tab} 탭)\n{msg['text']}")
            if a.test_post:
                client.chat_postMessage(channel=channel_for(client, a.channel), text=msg["text"], blocks=msg["blocks"],
                                        unfurl_links=False, unfurl_media=False)
                print(f"#{name}용 메시지를 #{a.channel}에 올렸습니다")


if __name__ == "__main__":
    main()
