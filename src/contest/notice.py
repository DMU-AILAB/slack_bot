"""공모전 게시: Apps Script가 시트에 기록한 새 공고를 공모전 채널에 올린다 (수집은 Apps Script, 게시는 봇).

- 평일 09:00(CONTEST_POST_AT)에 하루 한 번, 시트에서 아직 올리지 않은 행을 오래된 것부터 올린다. 모델은 쓰지 않는다.
  봇이 늦게 켜져도 CONTEST_LATE_MIN분 안이면 그날 올린다. 주말에 수집된 공고는 월요일에 올라간다.
- 올린 공고 ID는 data/contest_notice_state.json에 남긴다(봇은 시트에 쓰지 않는다).
  처음 켜질 때는 시트에 이미 있는 공고를 모두 '올린 것'으로 표시해 지난 공고를 한꺼번에 올리지 않는다.
- 봇이 꺼져 있던 동안 기록된 행도 CONTEST_CATCHUP_DAYS일 안이고 마감 전이면 켜질 때 올린다(늦어질 뿐 빠지지 않음).
- 제어판의 contest_send가 꺼져 있으면 올리지 않는다(켜면 그동안 쌓인 행을 위 기간 안에서 올림).
- 메시지 모양은 예전 Apps Script(contest_linkareer.gs)의 것을 옮겼다: 제목·디데이 → 포스터 → 마감/대상, 시상/주최 → 버튼.

명령줄(시험용, 상태를 바꾸지 않음):
  python -m src.contest.notice --preview 2                 최근 2건의 메시지를 글로만 출력
  python -m src.contest.notice --test-post 2 --channel 봇-테스트   최근 2건을 [TEST] 표시로 그 채널에 올림
"""
import argparse
import logging
import re
import threading
from datetime import date, datetime, timedelta

from src import config, control
from src.common import posting
from src.common.files import read_json, write_json
from src.common.posting import NotInChannel  # noqa: F401  (밖에서 notice.NotInChannel로 잡는다)
from src.common.text import kst_now
from src.contest.render import same_contest
from src.sources import sheets

log = logging.getLogger(__name__)

WEEKDAY_KO = "월화수목금토일"
LINKAREER = "https://linkareer.com/activity/"


# ---------------------------------------------------------------- 상태
def _state_path():
    return config.DATA_DIR / "contest_notice_state.json"


def load_state() -> dict | None:
    """없으면 None(처음 실행)."""
    return read_json(_state_path())


def save_state(st: dict) -> None:
    st["posted"] = st.get("posted", [])[-2000:]
    write_json(_state_path(), st)


# ---------------------------------------------------------------- 고르기
def pending(rows: list[sheets.ContestRow], posted: set[str], now: datetime) -> list[sheets.ContestRow]:
    """아직 올리지 않았고, 최근 CONTEST_CATCHUP_DAYS일 안에 기록됐고, 마감이 지나지 않은 행(기록 순)."""
    since = now - timedelta(days=config.CONTEST_CATCHUP_DAYS)
    out, seen = [], set()
    for r in rows:
        if r.activity_id in posted or r.activity_id in seen or r.collected_at is None or r.collected_at < since:
            continue
        if r.deadline is not None and r.deadline < now.date():
            continue
        seen.add(r.activity_id)
        out.append(r)
    return sorted(out, key=lambda r: r.collected_at)


# ---------------------------------------------------------------- 메시지
def display_title(t: str) -> str:
    """끝의 (~M/D)와 『』「」 괄호, 맨 앞 [주최] 꼬리표를 뗀다(남는 게 너무 짧으면 꼬리표는 둔다)."""
    s = re.sub(r"\s*\(~\s*\d{1,2}/\d{1,2}\)\s*$", "", str(t))
    s = re.sub(r"[『』「」]", "", s)
    body = re.sub(r"^\s*(\[[^\]]{1,30}\]\s*)+", "", s)
    return re.sub(r"\s+", " ", body if len(body) >= 6 else s).strip()


def dday_label(end: date | None, today: date) -> str:
    if end is None:
        return ""
    left = (end - today).days
    if left > 3:
        return f"D-{left}"
    if left > 0:
        return f"D-{left} 마감 임박"
    return "오늘 마감" if left == 0 else "마감됨"


def day_label(end: date, today: date) -> str:
    return (f"{end.year}/" if end.year != today.year else "") + f"{end.month:02d}/{end.day:02d}({WEEKDAY_KO[end.weekday()]})"


def won_label(man: int) -> str:
    eok, rest = divmod(int(man), 10000)
    parts = ([f"{eok:,}억"] if eok else []) + ([f"{rest:,}만"] if rest else [])
    return " ".join(parts) + " 원"


def build_message(r: sheets.ContestRow, today: date, test: bool = False) -> dict:
    title = ("🧪 [TEST] " if test else "") + display_title(r.title)
    dday = dday_label(r.deadline, today)
    info = []
    if r.deadline:
        info.append(("마감", day_label(r.deadline, today)))
    who = r.targets.replace("대상 제한 없음", "누구나") if r.targets else ""
    if who:
        info.append(("대상", who))
    prize = " · ".join(x for x in (f"총 {won_label(r.prize_man)}" if r.prize_man else "", r.benefits) if x)
    if prize:
        info.append(("시상", prize))
    if r.host:
        info.append(("주최", r.host))

    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": f"*{title}*" + (f"  `{dday}`" if dday else "")}}]
    if r.poster.startswith("http"):
        blocks.append({"type": "image", "image_url": r.poster, "alt_text": "공모전 포스터"})
    for i in range(0, len(info), 2):          # 두 칸씩 따로 섹션으로(한 섹션의 줄 사이는 붙어 보인다)
        blocks.append({"type": "section", "fields": [{"type": "mrkdwn", "text": f"*{k}*\n{v}"} for k, v in info[i:i + 2]]})
    buttons = [{"type": "button", "text": {"type": "plain_text", "text": "상세 내용 보기"}, "url": r.url, "action_id": "open_detail"}]
    if r.apply_url.startswith("http") and r.apply_url != r.url:
        buttons.append({"type": "button", "text": {"type": "plain_text", "text": "접수 페이지"}, "url": r.apply_url, "action_id": "open_apply"})
    blocks.append({"type": "actions", "elements": buttons})
    text = "\n".join([title + (f" ({dday})" if dday else "")] + [f"{k} {v}" for k, v in info] + [r.url])   # 알림 미리보기·검색용
    return {"text": text, "blocks": blocks}


# ---------------------------------------------------------------- 게시
def channel_for(client, name: str) -> str:
    return posting.channel_for(client, name, "공모전 게시")


def post(client, cid: str, r: sheets.ContestRow, today: date, test: bool = False) -> None:
    msg = build_message(r, today, test)
    client.chat_postMessage(channel=cid, text=msg["text"], blocks=msg["blocks"], unfurl_links=False, unfurl_media=False)


def read_rows() -> list[sheets.ContestRow]:
    return sheets.parse_contest_rows(sheets.fetch_csv(config.env(config.SHEET_URL_VARS["contest"])))


def due(now: datetime) -> bool:
    return posting.in_window(now, config.CONTEST_POST_AT, config.CONTEST_WEEKDAYS, config.CONTEST_LATE_MIN)


_off_logged: str | None = None          # 제어판에서 꺼져 있다는 로그는 하루 한 번
_missing_logged: str | None = None      # 채널이 없거나 초대 전이라는 오류 로그도 하루 한 번


def check_and_post(client, now: datetime | None = None) -> int:
    """올릴 때가 되었으면 새 공고를 올리고 올린 수를 돌려준다. 한 건씩 올릴 때마다 상태를 저장한다(중간에 멈춰도 다시 올리지 않게).
    다 올렸으면(올릴 것이 없었어도) 오늘은 끝(days). 제어판에서 꺼져 있거나 실패하면 허용 시간 안에서 다음 주기에 다시.
    제어판과 채널을 먼저 확인하고 시트는 그다음에 읽는다(꺼져 있거나 채널이 없을 때 5분마다 시트를 읽지 않게)."""
    global _off_logged
    now = now or kst_now()
    st = load_state()
    today = now.date().isoformat()
    if not due(now) or (st is not None and today in st.get("days", [])):
        return 0
    if st is None:                              # 처음: 시트의 기존 공고는 이미 올린 것으로(예전에는 Apps Script가 올렸다)
        rows = read_rows()
        st = {"posted": [r.activity_id for r in rows], "started": now.isoformat(timespec="minutes")}
        save_state(st)
        log.info("공모전 게시 시작: 시트의 기존 공고 %d건은 이미 올린 것으로 봅니다", len(st["posted"]))
        return 0
    if not control.allows("contest_send"):      # 꺼져 있거나 채널이 없으면 시트를 읽지 않는다(5분마다 읽고 로그 남기지 않게)
        if _off_logged != today:
            log.info("공모전 게시: 제어판에서 꺼져 있어 오늘은 올리지 않음(켜면 허용 시간 안에서 올림)")
            _off_logged = today
        return 0
    cid = channel_for(client, config.CHANNEL_NAMES["contest"])
    rows = read_rows()
    posted_ids = set(st.get("posted", []))
    todo = pending(rows, posted_ids, now)
    if not todo:
        _done_today(st, today)
        return 0
    done = [r for r in rows if r.activity_id in posted_ids]
    n = 0
    for r in todo:
        twin = next((p for p in done if same_contest(r.title, r.deadline, p.title, p.deadline)), None)
        if twin:                                # 같은 대회의 다른 공고(링커리어에 두 번 올라옴): 올리지 않고 올린 것으로 표시
            st.setdefault("posted", []).append(r.activity_id)
            save_state(st)
            log.info("공모전 게시 건너뜀(이미 올린 '%s'와 같은 대회): %s", twin.title, r.title)
            continue
        post(client, cid, r, now.date())
        st.setdefault("posted", []).append(r.activity_id)
        save_state(st)
        done.append(r)
        n += 1
        log.info("공모전 게시: %s (마감 %s)", r.title, r.deadline or "-")
    _done_today(st, today)
    return n


def _done_today(st: dict, today: str) -> None:
    st["days"] = (st.get("days", []) + [today])[-30:]
    save_state(st)


def loop(client, stop: threading.Event | None = None) -> None:
    """백그라운드 스레드. 실패하면 다음 주기에 다시(올리지 못한 공고는 상태에 없으므로 그대로 남는다)."""
    global _missing_logged
    stop = stop or threading.Event()
    log.info("공모전 게시 켜짐: 평일 %02d:%02d, #%s", *config.CONTEST_POST_AT, config.CHANNEL_NAMES["contest"])
    while not stop.is_set():
        try:
            check_and_post(client)
        except NotInChannel as e:
            day = kst_now().date().isoformat()
            if _missing_logged != day:
                log.error("공모전 게시 못 함: %s", e)
                _missing_logged = day
        except Exception:
            log.exception("공모전 게시 실패(다음 주기에 다시 시도)")
        stop.wait(config.CONTEST_POLL_MIN * 60)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="공모전 메시지 미리보기·시험 게시(상태는 바꾸지 않음)")
    ap.add_argument("--preview", type=int, default=0, help="최근 N건의 메시지를 글로 출력")
    ap.add_argument("--test-post", type=int, default=0, help="최근 N건을 [TEST] 표시로 --channel에 올림")
    ap.add_argument("--channel", default="봇-테스트")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    rows = sorted((r for r in read_rows() if r.collected_at), key=lambda r: r.collected_at)
    today = kst_now().date()
    for r in rows[-a.preview:] if a.preview else []:
        print(build_message(r, today)["text"], end="\n\n")
    if a.test_post:
        from slack_sdk import WebClient
        client = WebClient(token=config.env("SLACK_BOT_TOKEN"))
        cid = channel_for(client, a.channel)
        for r in rows[-a.test_post:]:
            post(client, cid, r, today, test=True)
        print(f"{a.test_post}건을 #{a.channel}에 올렸습니다")


if __name__ == "__main__":
    main()
