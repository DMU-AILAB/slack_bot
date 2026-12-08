"""공모전 '알람 등록' 버튼: 선택지 구성, 저장(사용자 ID 포함), 직접 지정 범위, DM 발송."""
import json
from datetime import date

import pytest

from src import config
from src.toolbox import remind_button as rb
from src.toolbox import reminders

TODAY = date(2026, 12, 8)
VALUE = json.dumps({"id": "369171", "dl": "2026-12-21", "t": "LangChain 해커톤"}, ensure_ascii=False)


@pytest.fixture(autouse=True)
def _store(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)


def test_parse_value():
    assert rb.parse_value(VALUE) == {"id": "369171", "title": "LangChain 해커톤", "url": "https://linkareer.com/activity/369171",
                                     "deadline": "2026-12-21"}
    for bad in ("", "x", '{"id": "1"}', '{"id": "a/b", "dl": "2026-12-21"}', '{"id": "1", "dl": "12/21"}'):
        assert rb.parse_value(bad) is None


def test_choices_drop_presets_longer_than_days_left():
    info = rb.parse_value(VALUE)
    _, blocks = rb.choice_blocks(info, TODAY)
    assert [b["text"]["text"] for b in blocks[1]["elements"]] == ["3일 전", "1일 전", "직접 지정"]
    _, blocks = rb.choice_blocks({**info, "deadline": "2026-12-10"}, TODAY)          # D-2
    assert [b["text"]["text"] for b in blocks[1]["elements"]] == ["1일 전", "직접 지정"]
    _, blocks = rb.choice_blocks({**info, "deadline": "2026-12-08"}, TODAY)          # 오늘 마감
    assert len(blocks) == 1 and "만들 수 없습니다" in blocks[0]["text"]["text"]


def test_register_saves_user_id_and_updates_same_contest():
    info = rb.parse_value(VALUE)
    ok, msg = rb.register_reminder(info, 3, "U123", TODAY)
    assert ok and "12/18(금)" in msg and "등록했습니다" in msg
    ok, msg = rb.register_reminder(info, 5, "U123", TODAY)
    assert ok and "바꿨습니다" in msg
    items = json.loads((config.DATA_DIR / "reminders.json").read_text(encoding="utf-8"))["items"]
    assert len(items) == 1 and items[0]["user_id"] == "U123" and items[0]["days_before"] == 5


def test_register_uses_the_same_rules_as_chat_reminders():
    """규칙은 reminders.check 한 곳: 0~30일 전, 마감 지난 공고 불가. 남은 날보다 길면 곧 보낸다고 안내."""
    info = rb.parse_value(VALUE)                                                    # D-13
    assert rb.register_reminder(info, 31, "U1", TODAY) == (False, "알림은 마감 당일부터 30일 전 사이로 정해 주세요.")
    assert rb.register_reminder(info, -1, "U1", TODAY)[0] is False
    assert rb.register_reminder({**info, "deadline": "2026-12-07"}, 1, "U1", TODAY) == (False, "이미 마감된 공고입니다.")
    ok, msg = rb.register_reminder(info, 20, "U2", TODAY)
    assert ok and "이미 지났으면 곧" in msg
    assert reminders.check(None, 3, TODAY) == "마감일 정보가 없어 알림을 만들 수 없습니다."


def test_re_registering_follows_the_latest_way():
    """버튼(DM)으로 만든 뒤 말로 다시 등록하면 그 스레드로, 다시 버튼이면 DM으로(안내 문구와 받는 곳이 어긋나지 않게)."""
    from src.common.logging_setup import user_hash
    info = rb.parse_value(VALUE)
    rb.register_reminder(info, 3, "U7", TODAY)
    reminders.add(user_hash("U7"), "C1", "9.9", info, 2, TODAY)                    # 말로 다시 등록
    item = json.loads((config.DATA_DIR / "reminders.json").read_text(encoding="utf-8"))["items"][0]
    assert "user_id" not in item and (item["channel"], item["thread_ts"], item["days_before"]) == ("C1", "9.9", 2)
    rb.register_reminder(info, 1, "U7", TODAY)
    item = json.loads((config.DATA_DIR / "reminders.json").read_text(encoding="utf-8"))["items"][0]
    assert item["user_id"] == "U7" and item["days_before"] == 1


def test_custom_modal_limits_to_days_left():
    m = rb.custom_modal(rb.parse_value(VALUE), TODAY, {"r": "https://hooks/resp", "c": "C1"})
    el = m["blocks"][1]["element"]
    assert (el["min_value"], el["max_value"]) == ("1", "13") and m["callback_id"] == rb.VIEW_CUSTOM
    assert json.loads(m["private_metadata"])["c"] == "C1"


def test_button_reminder_is_sent_by_dm_and_thread_reminder_unchanged():
    class Client:
        def __init__(self):
            self.posts = []

        def conversations_open(self, users):
            return {"channel": {"id": "D-" + users}}

        def chat_postMessage(self, **k):
            self.posts.append(k)

    rb.register_reminder(rb.parse_value(VALUE), 3, "U9", TODAY)
    reminders.add("hash", "C5", "111.1", {"id": "2", "title": "다른 공고", "url": "u", "deadline": "2026-12-20"}, 3, TODAY)
    c = Client()
    assert reminders.send_due(c, date(2026, 12, 18)) == 2
    assert {(p["channel"], p.get("thread_ts")) for p in c.posts} == {("D-U9", None), ("C5", "111.1")}
