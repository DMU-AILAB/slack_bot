"""코딩테스트 오늘의 문제: 시트의 문제 목록에서 플랫폼별로 하나씩 골라 코딩테스트 채널에 올린다 (목록은 시트, 게시는 봇).

- 시트는 코딩 Apps Script 웹 앱(app_script/coding_notice.gs)을 거쳐 읽는다(시트를 공개 공유하지 않아도 된다).
- 보내는 달(CODING_MONTHS, 기본 3~6월·9~12월)의 평일(공휴일 제외, CODING_SKIP_HOLIDAYS) CODING_POST_AT 이후 하루 한 번, 프로그래머스·SWEA·백준에서 '보내지 않은 첫 문제'를 하나씩 모아 메시지 하나로 올린다.
  '보내지 않은 것' = 시트에 '완료'가 아니고 NAS 기록에도 없는 것. 사람이 시트에 '완료'를 적어 두면 그 문제는 건너뛴다.
- 보낸 문제는 data/coding_notice_state.json에 남긴다(기준 기록). 그 뒤 웹 앱으로 시트 F열에도 '완료'를 적는다.
  시트 쓰기가 실패하면 unsynced에 남겨 다음 주기에 다시 적는다(같은 문제를 다시 보내지는 않는다).
- 봇이 늦게 켜져도 CODING_LATE_MIN 안이면 그날 문제를 보낸다. 제어판의 coding_send가 꺼져 있으면 보내지 않는다.

명령줄:
  python -m src.coding.notice --status                       보낸 기록 요약과 다음 문제(상태 변경 없음)
  python -m src.coding.notice --preview                      다음에 보낼 메시지를 글로 출력(상태 변경 없음)
  python -m src.coding.notice --test-post --channel 봇-테스트   다음 메시지를 [TEST]로 그 채널에 올림(상태 변경 없음)
  python -m src.coding.notice --forget programmers 42576     NAS 기록에서 지움(다시 보내려면 시트의 '완료'도 지운다)
  python -m src.coding.notice --sync                         시트에 아직 적지 못한 '완료'를 지금 적음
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
PLATFORMS = [   # (키, 표시 이름) — 메시지 순서(2026-12-17: 백준 → 프로그래머스 → SWEA, 이름은 영문 정식 이름)
    ("baekjoon", "Baekjoon Online Judge"),
    ("programmers", "Programmers"),
    ("swea", "SW Expert Academy"),
]
LABELS = dict(PLATFORMS)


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


def list_candidates(limit: int = 20) -> dict[str, list[dict] | None]:
    return hook("list", limit=limit)["platforms"]


# ---------------------------------------------------------------- 상태
def _state_path():
    return config.DATA_DIR / "coding_notice_state.json"


def load_state() -> dict:
    st = read_json(_state_path()) or {}
    st.setdefault("sent", [])
    st.setdefault("days", [])
    st.setdefault("unsynced", [])
    return st


def save_state(st: dict) -> None:
    st["days"] = st["days"][-60:]
    write_json(_state_path(), st, indent=1)


def _num(num) -> str:
    s = str(num).strip()
    if s.endswith(".0") and s[:-2].isdigit():   # 시트 숫자 칸이 42576.0으로 올 때
        s = s[:-2]
    return s


def _key(platform: str, num) -> str:
    return f"{platform}:{_num(num)}"


def sent_keys(st: dict) -> set[str]:
    return {_key(x["platform"], x["num"]) for x in st["sent"]}


# ---------------------------------------------------------------- 고르기
def pick(cands: dict, sent: set[str]) -> tuple[list[tuple[str, dict]], list[str]]:
    """플랫폼마다 보내지 않은 첫 행. (고른 것 [(플랫폼, 행)], 보낼 게 없는 플랫폼 이름).
    난이도로 거르지 않는다: 보낼 문제와 순서는 시트의 전송 탭이 정한다."""
    picks, empty = [], []
    for key, label in PLATFORMS:
        row = next((r for r in (cands.get(key) or []) if _key(key, r["num"]) not in sent), None)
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


def build_message(picks: list[tuple[str, dict]], empty: list[str], today: date, test: bool = False) -> dict:
    header = ("🧪 [TEST] " if test else "") + "오늘의 코딩테스트 문제 · " + today_label(today)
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
    gone = {_key(x["platform"], x["num"]) for x in res.get("marked", []) + res.get("notfound", [])}
    for x in res.get("notfound", []):
        log.warning("코딩 완료 표시: 시트에서 %s %s번을 찾지 못함(건너뜀)", LABELS.get(x["platform"], x["platform"]), x["num"])
    st["unsynced"] = [x for x in st["unsynced"] if _key(x["platform"], x["num"]) not in gone]
    save_state(st)
    return len(res.get("marked", []))


_off_logged: str | None = None


def check_and_post(client, now: datetime | None = None) -> bool:
    """보낼 때가 되었으면 오늘의 문제를 올린다. 올렸으면 True."""
    global _off_logged
    now = now or kst_now()
    st = load_state()
    today = now.date().isoformat()
    if today in st["days"] or not due(now):
        return False
    if not control.allows("coding_send"):
        if _off_logged != today:
            log.info("코딩 문제: 제어판에서 꺼져 있어 오늘은 보내지 않음")
            _off_logged = today
        return False
    picks, empty = pick(list_candidates(), sent_keys(st))
    if not picks:
        log.error("코딩 문제: 세 플랫폼 모두 보낼 문제가 없습니다. 시트에 문제를 추가하세요")
        st["days"].append(today)        # 오늘은 더 시도하지 않는다
        save_state(st)
        return False
    cid = channel_for(client, config.CODING_CHANNEL_NAME)
    msg = build_message(picks, empty, now.date())
    client.chat_postMessage(channel=cid, text=msg["text"], blocks=msg["blocks"], unfurl_links=False, unfurl_media=False)
    for key, r in picks:
        num = _num(r["num"])
        st["sent"].append({"date": today, "platform": key, "num": num, "title": r.get("title", ""), "level": level_label(key, r.get("tier"))})
        st["unsynced"].append({"platform": key, "num": num})
        log.info("코딩 문제 게시: %s %s번 %s", LABELS[key], num, r.get("title", ""))
    st["days"].append(today)
    save_state(st)                      # 기준 기록을 먼저 남기고 시트는 그다음(실패해도 다시 보내지 않음)
    try:
        sync(st)
    except HookError as e:
        log.warning("코딩 완료 표시를 시트에 적지 못함(다음 주기에 다시): %s", e)
    return True


def loop(client, stop: threading.Event | None = None) -> None:
    stop = stop or threading.Event()
    log.info("코딩 문제 게시 켜짐: 평일 %02d:%02d, %s월, 공휴일 %s, 시작일 %s, #%s", *config.CODING_POST_AT,
             "·".join(map(str, config.CODING_MONTHS)), "쉼" if config.CODING_SKIP_HOLIDAYS else "보냄",
             config.CODING_START_DATE or "없음", config.CODING_CHANNEL_NAME)
    while not stop.is_set():
        try:
            st = load_state()
            if st["unsynced"]:
                sync(st)
            check_and_post(client)
        except NotInChannel as e:
            log.error("코딩 문제 게시 못 함: %s", e)
        except HookError as e:
            log.warning("코딩 문제: %s (다음 주기에 다시)", e)
        except Exception:
            log.exception("코딩 문제 게시 실패(다음 주기에 다시 시도)")
        stop.wait(config.CODING_POLL_MIN * 60)


# ---------------------------------------------------------------- 명령줄
def status_text(st: dict, cands: dict | None) -> str:
    lines = []
    for key, label in PLATFORMS:
        mine = [x for x in st["sent"] if x["platform"] == key]
        last = f"마지막 {mine[-1]['date']} {mine[-1]['num']}번 {mine[-1]['title']}" if mine else "보낸 문제 없음"
        nxt = ""
        if cands is not None:
            picks, _ = pick({key: cands.get(key)}, sent_keys(st))
            nxt = f" / 다음 {picks[0][1]['num']}번 {picks[0][1].get('title', '')}" if picks else " / 다음 없음"
        lines.append(f"{label}: {len(mine)}문제 보냄, {last}{nxt}")
    lines.append(f"보낸 날: {len(st['days'])}일 (마지막 {st['days'][-1] if st['days'] else '-'})")
    lines.append(f"시트에 아직 적지 못한 완료: {len(st['unsynced'])}건")
    return "\n".join(lines)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="코딩 문제 게시 상태 확인·시험(--forget 외에는 상태를 바꾸지 않음)")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--test-post", action="store_true")
    ap.add_argument("--channel", default="봇-테스트")
    ap.add_argument("--forget", nargs=2, metavar=("PLATFORM", "NUM"))
    ap.add_argument("--sync", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    st = load_state()
    if a.forget:
        k = _key(*a.forget)
        before = len(st["sent"])
        st["sent"] = [x for x in st["sent"] if _key(x["platform"], x["num"]) != k]
        st["unsynced"] = [x for x in st["unsynced"] if _key(x["platform"], x["num"]) != k]
        save_state(st)
        print(f"{k}: NAS 기록 {before - len(st['sent'])}건 지움. 다시 보내려면 시트의 '완료'도 지우세요")
        return
    if a.sync:
        print(f"시트에 완료 {sync(st)}건 적음")
        return
    cands = list_candidates() if (a.status or a.preview or a.test_post) else None
    if a.status:
        print(status_text(st, cands))
    if a.preview or a.test_post:
        picks, empty = pick(cands, sent_keys(st))
        msg = build_message(picks, empty, kst_now().date(), test=a.test_post)
        if a.preview:
            print(msg["text"])
        if a.test_post:
            from slack_sdk import WebClient
            client = WebClient(token=config.env("SLACK_BOT_TOKEN"))
            client.chat_postMessage(channel=channel_for(client, a.channel), text=msg["text"], blocks=msg["blocks"],
                                    unfurl_links=False, unfurl_media=False)
            print(f"#{a.channel}에 올렸습니다")


if __name__ == "__main__":
    main()
