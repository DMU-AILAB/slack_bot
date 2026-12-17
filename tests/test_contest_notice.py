"""공모전 게시(src/contest/notice.py): 시트의 새 행만, 처음엔 기존 행을 올리지 않고, 메시지 모양은 예전 Apps Script와 같게."""
from datetime import date, datetime

import pytest

from src import control
from src.common import posting
from src.common.text import KST
from src.contest import notice
from src.sources.sheets import ContestRow


def row(i, collected, deadline=None, **kw):
    return ContestRow(str(i), kw.pop("title", f"AI 공모전 {i}"), f"https://linkareer.com/activity/{i}", collected, None, deadline,
                      "sheet" if deadline else "none", **kw)


NOW = datetime(2026, 12, 14, 13, 0, tzinfo=KST)
TODAY = NOW.date()


class Client:
    def __init__(self, member=True):
        self.member, self.sent = member, []

    def conversations_info(self, channel):
        return {"channel": {"id": channel, "is_member": self.member}}

    def chat_postMessage(self, **kw):
        self.sent.append(kw)
        return {"ts": "1.0"}


@pytest.fixture
def setup(tmp_data, monkeypatch):
    rows = []
    monkeypatch.setattr(notice, "read_rows", lambda: list(rows))
    monkeypatch.setattr(notice, "_off_logged", None)
    monkeypatch.setattr(notice, "_missing_logged", None)
    monkeypatch.setattr(posting.slack_history, "find_channel_id", lambda c, name: "C1")
    monkeypatch.setattr(control, "allows", lambda key: True)
    return rows


def test_first_run_marks_existing_rows_as_posted_then_posts_only_new_rows(setup):
    rows = setup
    rows += [row(1, datetime(2026, 12, 11, 12, 40, tzinfo=KST)), row(2, datetime(2026, 12, 14, 12, 40, tzinfo=KST))]
    c = Client()
    assert notice.check_and_post(c, NOW) == 0 and c.sent == []              # 처음: 지난 공고를 한꺼번에 올리지 않음
    rows.append(row(3, datetime(2026, 12, 14, 12, 41, tzinfo=KST), date(2026, 12, 31)))
    assert notice.check_and_post(c, NOW) == 1 and "AI 공모전 3" in c.sent[0]["text"]
    assert notice.check_and_post(c, NOW) == 0 and len(c.sent) == 1          # 같은 공고는 다시 올리지 않음
    assert c.sent[0]["channel"] == "C1" and c.sent[0]["unfurl_links"] is False


def test_catches_up_rows_recorded_while_the_bot_was_down_but_not_old_or_closed_ones(setup):
    rows = setup
    notice.save_state({"posted": []})
    rows += [row(1, datetime(2026, 12, 10, 12, 40, tzinfo=KST)),                      # 4일 전: 너무 오래됨
             row(2, datetime(2026, 12, 12, 12, 40, tzinfo=KST), date(2026, 12, 13)),  # 마감 지남
             row(4, datetime(2026, 12, 13, 12, 41, tzinfo=KST)),
             row(3, datetime(2026, 12, 12, 12, 40, tzinfo=KST), date(2026, 12, 20))]
    c = Client()
    assert notice.check_and_post(c, NOW) == 2
    assert [m["text"].split("\n")[0].split(" (")[0] for m in c.sent] == ["AI 공모전 3", "AI 공모전 4"]   # 기록 순
    assert notice.load_state()["posted"] == ["3", "4"]


def test_switch_off_or_bot_not_in_channel_posts_nothing_and_keeps_rows_for_later(setup, monkeypatch):
    rows = setup
    notice.save_state({"posted": []})
    rows.append(row(1, datetime(2026, 12, 14, 12, 40, tzinfo=KST)))
    monkeypatch.setattr(control, "allows", lambda key: key != "contest_send")
    c = Client()
    assert notice.check_and_post(c, NOW) == 0 and c.sent == []
    monkeypatch.setattr(control, "allows", lambda key: True)
    with pytest.raises(notice.NotInChannel):
        notice.check_and_post(Client(member=False), NOW)
    assert notice.load_state()["posted"] == []                               # 못 올린 공고는 다음에 다시
    assert notice.check_and_post(c, NOW) == 1


def test_failed_post_keeps_the_row_and_earlier_successes(setup):
    rows = setup
    notice.save_state({"posted": []})
    rows += [row(1, datetime(2026, 12, 14, 12, 40, tzinfo=KST)), row(2, datetime(2026, 12, 14, 12, 41, tzinfo=KST))]

    class Flaky(Client):
        def chat_postMessage(self, **kw):
            if self.sent:
                raise RuntimeError("rate_limited")
            return super().chat_postMessage(**kw)
    with pytest.raises(RuntimeError):
        notice.check_and_post(Flaky(), NOW)
    assert notice.load_state()["posted"] == ["1"]                            # 첫 건은 올라갔으니 다음에 둘째부터


def test_message_layout_matches_the_old_apps_script_one():
    r = row(4, NOW, date(2027, 1, 13), title="[인공지능팩토리] 「LangChain Agent Hackathon」 (~1/13)", host="인공지능팩토리",
            targets="대상 제한 없음", prize_man=100, benefits="인턴/정규직채용, 기술 세미나 발표",
            apply_url="https://aifactory.space/c/1", poster="https://img/4.png")
    m = notice.build_message(r, TODAY)
    assert m["text"].split("\n")[:5] == ["LangChain Agent Hackathon (D-30)", "마감 2027/01/13(수)", "대상 누구나",
                                         "시상 총 100만 원 · 인턴/정규직채용, 기술 세미나 발표", "주최 인공지능팩토리"]
    b = m["blocks"]
    assert b[0]["text"]["text"] == "*LangChain Agent Hackathon*  `D-30`"                       # 제목 옆 디데이
    assert [k["type"] for k in b] == ["section", "image", "section", "section", "actions"]   # 제목 → 포스터 → 정보 두 줄 → 버튼
    assert b[1]["image_url"] == "https://img/4.png"
    assert [[f["text"].split("\n")[0] for f in k["fields"]] for k in b[2:4]] == [["*마감*", "*대상*"], ["*시상*", "*주최*"]]
    assert [e["text"]["text"] for e in b[-1]["elements"]] == ["상세 내용 보기", "접수 페이지"]


def test_message_without_poster_deadline_or_apply_link_and_labels():
    m = notice.build_message(row(5, NOW), TODAY, test=True)
    assert m["text"].startswith("🧪 [TEST] AI 공모전 5\n") and [k["type"] for k in m["blocks"]] == ["section", "actions"]
    assert notice.dday_label(date(2026, 12, 16), TODAY) == "D-2 마감 임박" and notice.dday_label(TODAY, TODAY) == "오늘 마감"
    assert notice.won_label(12500) == "1억 2,500만 원"
    assert notice.display_title("[주최] 짧음") == "[주최] 짧음"                                # 꼬리표를 떼면 너무 짧으면 그대로


def test_posts_once_on_weekday_mornings_from_nine(setup):
    rows = setup
    notice.save_state({"posted": []})
    rows.append(row(1, datetime(2026, 12, 12, 12, 40, tzinfo=KST)))                    # 토요일 수집
    c = Client()
    assert notice.check_and_post(c, datetime(2026, 12, 13, 9, 30, tzinfo=KST)) == 0     # 일요일은 올리지 않음
    assert notice.check_and_post(c, datetime(2026, 12, 14, 8, 55, tzinfo=KST)) == 0     # 월요일 09시 전
    assert notice.check_and_post(c, datetime(2026, 12, 14, 9, 0, tzinfo=KST)) == 1      # 09시: 주말에 쌓인 공고
    rows.append(row(2, datetime(2026, 12, 14, 12, 40, tzinfo=KST)))                     # 그날 낮 수집분은
    assert notice.check_and_post(c, datetime(2026, 12, 14, 12, 50, tzinfo=KST)) == 0    # 오늘은 이미 함
    assert notice.check_and_post(c, datetime(2026, 12, 15, 9, 0, tzinfo=KST)) == 1      # 다음 날 09시에
    assert notice.check_and_post(c, datetime(2026, 12, 16, 17, 1, tzinfo=KST)) == 0 and len(c.sent) == 2   # 허용 시간(8시간) 지남


def test_switch_off_or_missing_channel_does_not_read_the_sheet_and_logs_once_a_day(setup, monkeypatch, caplog):
    """꺼져 있거나 채널이 없으면 시트를 읽지 않고(5분마다 읽지 않게), 로그는 하루 한 번."""
    notice.save_state({"posted": []})
    reads = []
    monkeypatch.setattr(notice, "read_rows", lambda: reads.append(1) or [])
    monkeypatch.setattr(control, "allows", lambda key: key != "contest_send")
    with caplog.at_level("INFO"):
        for m in (0, 5, 10):
            assert notice.check_and_post(Client(), NOW.replace(minute=m)) == 0
    assert reads == [] and sum("꺼져 있어" in r.getMessage() for r in caplog.records) == 1
    monkeypatch.setattr(control, "allows", lambda key: True)
    with pytest.raises(notice.NotInChannel):
        notice.check_and_post(Client(member=False), NOW)
    assert reads == []

    ticks = iter([False, False, True])

    class Stop:
        def is_set(self):
            return next(ticks)

        def wait(self, _):
            pass
    caplog.clear()
    monkeypatch.setattr(notice, "kst_now", lambda: NOW)
    with caplog.at_level("ERROR"):
        notice.loop(Client(member=False), Stop())
    assert sum("게시 못 함" in r.getMessage() for r in caplog.records) == 1


def test_same_contest_posted_again_under_a_new_id_is_skipped(setup):
    """링커리어에 같은 대회가 공고 두 개로 올라오면(마감일 같고 제목이 거의 같음) 두 번째는 올리지 않고 올린 것으로 표시한다."""
    rows = setup
    notice.save_state({"posted": ["1"]})
    d = date(2027, 1, 7)
    rows += [row(1, datetime(2026, 12, 13, 12, 40, tzinfo=KST), d, title="AI Co-Scientist Challenge Korea 2027 대회"),
             row(2, datetime(2026, 12, 14, 12, 40, tzinfo=KST), d, title="AI Co-Scientist Challenge Korea 2027 (AI 연구동료 경진대회)"),
             row(3, datetime(2026, 12, 14, 12, 41, tzinfo=KST), d, title="AI 영상 공모전"),
             row(4, datetime(2026, 12, 14, 12, 42, tzinfo=KST), d, title="AI 영상 공모전 (~1/7)")]   # 같은 회차에 새로 둘 다 들어온 경우도
    c = Client()
    assert notice.check_and_post(c, NOW) == 1
    assert [m["text"].split("\n")[0] for m in c.sent][0].startswith("AI 영상 공모전")
    assert notice.load_state()["posted"] == ["1", "2", "3", "4"]
