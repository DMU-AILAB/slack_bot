"""공모전 채널 메시지의 '알람 등록' 버튼 처리.

흐름: 버튼(contest_remind) → 누른 사람에게만 보이는 선택지 [3일 전][1일 전][직접 지정]
     → 고르면 알림 저장(DM으로 발송) / '직접 지정'은 며칠 전인지 입력하는 창(모달)을 띄운다.
버튼 값에 공고 ID·마감일·제목을 담아 보내므로(Apps Script가 넣음) 봇 인덱스에 아직 없는 새 공고도 바로 등록된다.
Slack 호출 없이 시험할 수 있게, 화면(블록)을 만드는 함수와 등록 함수는 순수 함수로 두고 register()가 Bolt에 연결한다.
"""
import json
import logging
from datetime import date, timedelta

from src import config
from src.common.logging_setup import user_hash
from src.common.text import escape_slack, kst_today
from src.toolbox import reminders

log = logging.getLogger(__name__)
ACTION_OPEN = "contest_remind"            # 공모전 메시지의 버튼 (Apps Script와 같은 이름)
ACTION_DAYS = "contest_remind_days"
ACTION_CUSTOM = "contest_remind_custom"
VIEW_CUSTOM = "contest_remind_modal"
PRESETS = (3, 1)
_WD = "월화수목금토일"


def parse_value(raw: str) -> dict | None:
    """버튼 값 {"id","dl","t"} → {id,title,url,deadline}. 형식이 틀리면 None."""
    try:
        v = json.loads(raw or "")
        aid, dl = str(v["id"]), date.fromisoformat(v["dl"])
    except (ValueError, KeyError, TypeError):
        return None
    if not aid.isdigit():
        return None
    return {"id": aid, "title": str(v.get("t") or "공모전")[:200], "url": f"https://linkareer.com/activity/{aid}",
            "deadline": dl.isoformat()}


def _value(info: dict, **extra) -> str:
    return json.dumps({"id": info["id"], "dl": info["deadline"], "t": info["title"], **extra}, ensure_ascii=False)


def _day(d: date) -> str:
    return f"{d.month}/{d.day}({_WD[d.weekday()]})"


def choice_blocks(info: dict, today: date) -> tuple[str, list[dict]]:
    """누른 사람에게만 보이는 선택지. 남은 날보다 긴 선택지는 뺀다(이미 지난 날에 알릴 수 없으므로)."""
    dl = date.fromisoformat(info["deadline"])
    left = (dl - today).days
    head = f"*{escape_slack(info['title'])}*\n마감 {_day(dl)} · " + (f"D-{left}" if left > 0 else "오늘 마감")
    if left <= 0:
        return "오늘 마감", [{"type": "section", "text": {"type": "mrkdwn", "text": head + "\n오늘 마감이라 알림을 만들 수 없습니다."}}]
    buttons = [{"type": "button", "text": {"type": "plain_text", "text": f"{n}일 전"}, "action_id": f"{ACTION_DAYS}_{n}",
                "value": _value(info, n=n)} for n in PRESETS if n <= left]
    buttons.append({"type": "button", "text": {"type": "plain_text", "text": "직접 지정"}, "action_id": ACTION_CUSTOM,
                    "value": _value(info)})
    return "알림 시점을 골라 주세요", [
        {"type": "section", "text": {"type": "mrkdwn", "text": head + "\n언제 알려 드릴까요? (그날 오전 "
                                                                f"{config.REMINDER_HOUR}시쯤 DM으로 보냅니다)"}},
        {"type": "actions", "elements": buttons}]


def custom_modal(info: dict, today: date, meta: dict) -> dict:
    left = (date.fromisoformat(info["deadline"]) - today).days
    top = max(1, min(left, reminders.MAX_DAYS_BEFORE))
    return {
        "type": "modal", "callback_id": VIEW_CUSTOM, "private_metadata": json.dumps({**meta, "v": _value(info)}, ensure_ascii=False),
        "title": {"type": "plain_text", "text": "알람 등록"}, "submit": {"type": "plain_text", "text": "등록"},
        "close": {"type": "plain_text", "text": "취소"},
        "blocks": [
            {"type": "section", "text": {"type": "mrkdwn", "text": f"*{escape_slack(info['title'])}*\n마감 {_day(date.fromisoformat(info['deadline']))} · D-{left}"}},
            {"type": "input", "block_id": "days", "label": {"type": "plain_text", "text": "마감 며칠 전에 알릴까요?"},
             "hint": {"type": "plain_text", "text": f"1~{top} 사이 숫자. 그날 오전 {config.REMINDER_HOUR}시쯤 DM으로 보냅니다."},
             "element": {"type": "number_input", "action_id": "n", "is_decimal_allowed": False,
                         "min_value": "1", "max_value": str(top), "initial_value": str(min(2, top))}}]}


def register_reminder(info: dict, days: int, user_id: str, today: date) -> tuple[bool, str]:
    """알림 저장 후 (성공 여부, 누른 사람에게 보일 문구)."""
    dl = date.fromisoformat(info["deadline"])
    left = (dl - today).days
    if left <= 0:
        return False, "이미 마감됐거나 오늘 마감이라 알림을 만들 수 없습니다."
    if not 1 <= days <= min(left, reminders.MAX_DAYS_BEFORE):
        return False, f"1~{min(left, reminders.MAX_DAYS_BEFORE)}일 전 사이로 골라 주세요."
    res = reminders.add(user_hash(user_id), "", "", info, days, today, user_id=user_id)
    if not res.get("ok"):
        return False, res.get("reason", "알림을 저장하지 못했습니다.")
    when = dl - timedelta(days=days)
    msg = (f"✅ *{escape_slack(info['title'])}* 알림을 {'바꿨' if res.get('updated') else '등록했'}습니다. "
           f"마감 {days}일 전인 {_day(when)} 오전 {config.REMINDER_HOUR}시쯤 DM으로 알려 드릴게요.\n"
           "_목록·취소는 봇에게 `내 알림 목록`, `알림 취소`라고 말해 주세요._")
    if not config.REMINDER_ENABLED:
        msg += "\n_(지금은 알림 발송이 꺼져 있어 저장만 됩니다. 관리자에게 알려 주세요.)_"
    return True, msg


def register(app) -> None:
    """Bolt 앱에 버튼·모달 처리기를 붙인다."""
    import re

    @app.action(ACTION_OPEN)
    def on_open(ack, body, client):
        ack()
        user, channel = body["user"]["id"], (body.get("channel") or {}).get("id")
        info = parse_value(body["actions"][0].get("value", ""))
        if not info:
            client.chat_postEphemeral(channel=channel, user=user, text="이 공고는 마감일 정보가 없어 알림을 만들 수 없습니다.")
            return
        text, blocks = choice_blocks(info, kst_today())
        client.chat_postEphemeral(channel=channel, user=user, text=text, blocks=blocks)

    @app.action(re.compile(rf"^{ACTION_DAYS}_\d+$"))
    def on_days(ack, body, respond):
        ack()
        raw = body["actions"][0].get("value", "")
        info = parse_value(raw)
        days = int(json.loads(raw).get("n", 0)) if info else 0
        ok, msg = register_reminder(info, days, body["user"]["id"], kst_today()) if info else (False, "공고 정보를 읽지 못했습니다.")
        respond(replace_original=True, text=msg)

    @app.action(ACTION_CUSTOM)
    def on_custom(ack, body, client):
        ack()
        info = parse_value(body["actions"][0].get("value", ""))
        if not info:
            return
        meta = {"r": body.get("response_url", ""), "c": (body.get("channel") or {}).get("id", "")}
        client.views_open(trigger_id=body["trigger_id"], view=custom_modal(info, kst_today(), meta))

    @app.view(VIEW_CUSTOM)
    def on_submit(ack, body, client):
        meta = json.loads(body["view"].get("private_metadata") or "{}")
        info = parse_value(meta.get("v", ""))
        raw = ((body["view"]["state"]["values"].get("days") or {}).get("n") or {}).get("value") or ""
        days = int(raw) if raw.isdigit() else 0
        user = body["user"]["id"]
        ok, msg = register_reminder(info, days, user, kst_today()) if info else (False, "공고 정보를 읽지 못했습니다.")
        if not ok:
            ack(response_action="errors", errors={"days": msg})
            return
        ack()
        try:                                    # 선택지 메시지를 결과로 바꾼다(실패하면 DM으로)
            import requests
            if meta.get("r"):
                requests.post(meta["r"], json={"replace_original": True, "text": msg}, timeout=10).raise_for_status()
            else:
                raise ValueError("no response_url")
        except Exception:
            dm = client.conversations_open(users=user)["channel"]["id"]
            client.chat_postMessage(channel=dm, text=msg)
