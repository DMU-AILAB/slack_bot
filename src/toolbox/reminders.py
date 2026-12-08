"""마감 알림 저장소(data/reminders.json)와 발송 루프.

봇에게 말로 만든 알림은 요청한 스레드에 보내므로 사용자 ID를 저장하지 않는다(해시만).
공모전 메시지의 '알람 등록' 버튼으로 만든 알림은 보낼 스레드가 없어 DM으로 보내므로 사용자 ID(user_id)도 저장한다.
기록은 마감 뒤 KEEP_DAYS가 지나면 항목째 지운다."""
import json
import logging
import os
import threading
import time
from datetime import date, datetime, timedelta

from src import config
from src.common.text import KST, escape_slack, kst_today

log = logging.getLogger(__name__)
_lock = threading.Lock()
MAX_PER_USER = 10
KEEP_DAYS = 14        # 마감이 지난 뒤 기록을 남겨 두는 기간
MAX_DAYS_BEFORE = 30


def _path():
    return config.DATA_DIR / "reminders.json"


def _load() -> dict:
    try:
        st = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    st.setdefault("next_id", 1)
    st.setdefault("items", [])
    return st


def _save(st: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def check(deadline: str | None, days_before: int, today: date) -> str | None:
    """알림을 만들 수 있으면 None, 없으면 사람에게 보일 사유. 말로 만든 알림·버튼 알림이 같은 규칙을 쓴다.
    남은 날보다 긴 '며칠 전'은 허용한다(그날이 이미 지났으므로 다음 발송 때 바로 보낸다)."""
    if not deadline:
        return "마감일 정보가 없어 알림을 만들 수 없습니다."
    if (date.fromisoformat(deadline) - today).days < 0:
        return "이미 마감된 공고입니다."
    if not 0 <= days_before <= MAX_DAYS_BEFORE:
        return f"알림은 마감 당일부터 {MAX_DAYS_BEFORE}일 전 사이로 정해 주세요."
    return None


def add(user_hash: str, channel: str, thread_ts: str, info: dict, days_before: int, today: date, user_id: str = "") -> dict:
    """user_id가 있으면(버튼으로 만든 알림) channel·thread 대신 그 사람에게 DM으로 보낸다.
    같은 공고를 다시 등록하면 날짜와 받는 곳(스레드/DM)을 마지막 등록대로 바꾼다."""
    reason = check(info.get("deadline"), days_before, today)
    if reason:
        return {"ok": False, "reason": reason}
    with _lock:
        st = _load()
        mine = [i for i in st["items"] if i["user_hash"] == user_hash and not i.get("sent")]
        same = next((i for i in mine if i["activity_id"] == info["id"]), None)
        if same:                                            # 같은 공고는 한 건만: 날짜만 바꾼다
            same.update(days_before=days_before, channel=channel, thread_ts=thread_ts)
            if user_id:
                same["user_id"] = user_id
            else:
                same.pop("user_id", None)                   # 말로 다시 등록하면 그 스레드로 보낸다(안내 문구와 맞춤)
            _save(st)
            return {"ok": True, "updated": True, **_view(same)}
        if len(mine) >= MAX_PER_USER:
            return {"ok": False, "reason": f"알림은 최대 {MAX_PER_USER}개까지 만들 수 있습니다. 하나를 취소해 주세요."}
        item = {"id": st["next_id"], "user_hash": user_hash, "channel": channel, "thread_ts": thread_ts,
                "activity_id": info["id"], "title": info["title"], "url": info["url"], "deadline": info["deadline"],
                "days_before": days_before, "created": today.isoformat(), "sent": False}
        if user_id:
            item["user_id"] = user_id
        st["next_id"] += 1
        st["items"].append(item)
        _save(st)
    return {"ok": True, "updated": False, **_view(item)}


def _view(i: dict) -> dict:
    return {"id": i["id"], "title": i["title"], "url": i["url"], "deadline": i["deadline"], "days_before": i["days_before"]}


def list_for(user_hash: str) -> list[dict]:
    with _lock:
        return [_view(i) for i in _load()["items"] if i["user_hash"] == user_hash and not i.get("sent")]


def cancel(user_hash: str, rid: int) -> dict:
    with _lock:
        st = _load()
        for i in st["items"]:
            if i["id"] == rid and i["user_hash"] == user_hash and not i.get("sent"):     # 남의 알림은 취소할 수 없다
                st["items"].remove(i)
                _save(st)
                return {"ok": True, **_view(i)}
    return {"ok": False, "reason": "해당 알림을 찾지 못했습니다."}


def due(today: date) -> list[dict]:
    """오늘 보낼 알림: (마감 - N일) 이후이고 마감 전(당일 포함)이며 아직 보내지 않은 것."""
    out = []
    with _lock:
        for i in _load()["items"]:
            if i.get("sent"):
                continue
            dl = date.fromisoformat(i["deadline"])
            if dl - timedelta(days=i["days_before"]) <= today <= dl:
                out.append(i)
    return out


def mark_sent(rid: int) -> None:
    with _lock:
        st = _load()
        for i in st["items"]:
            if i["id"] == rid:
                i["sent"] = True
        _save(st)


def prune(today: date) -> None:
    with _lock:
        st = _load()
        keep = [i for i in st["items"] if date.fromisoformat(i["deadline"]) >= today - timedelta(days=KEEP_DAYS)]
        if len(keep) != len(st["items"]):
            st["items"] = keep
            _save(st)


def message(i: dict, today: date) -> str:
    left = (date.fromisoformat(i["deadline"]) - today).days
    when = "오늘 마감" if left == 0 else f"마감 {left}일 전"
    return f"⏰ *{when}* 알림: <{i['url']}|{escape_slack(i['title'])}>  (마감 {i['deadline']})"


def send_due(client, today: date | None = None) -> int:
    """보낼 알림을 요청한 스레드(버튼 알림은 DM)에 게시한다. 게시에 성공한 것만 보냄 표시를 한다."""
    today = today or kst_today()
    n = 0
    for i in due(today):
        try:
            if i.get("user_id"):
                dm = client.conversations_open(users=i["user_id"])["channel"]["id"]
                client.chat_postMessage(channel=dm, text=message(i, today), unfurl_links=False)
            else:
                client.chat_postMessage(channel=i["channel"], thread_ts=i["thread_ts"], text=message(i, today), unfurl_links=False)
        except Exception as e:
            log.warning("알림 게시 실패 id=%s: %s", i["id"], type(e).__name__)
            continue
        mark_sent(i["id"])
        n += 1
    prune(today)
    return n


def poll_loop(client, stop: threading.Event | None = None, tick: int = 60) -> None:
    """봇이 켜져 있는 동안 매일 REMINDER_HOUR시 이후 한 번 보낸다(그 시각에 꺼져 있었다면 켜진 뒤 바로)."""
    stop = stop or threading.Event()
    log.info("마감 알림 발송 켜짐: 매일 %d시", config.REMINDER_HOUR)
    while not stop.is_set():
        try:
            if datetime.now(KST).hour >= config.REMINDER_HOUR:
                send_due(client)
        except Exception:
            log.exception("마감 알림 루프 오류")
        stop.wait(tick)
