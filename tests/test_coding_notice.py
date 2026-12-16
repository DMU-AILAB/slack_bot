"""코딩 문제 게시(src/coding/notice.py): 평일 하루 한 번, NAS 기록이 기준, 시트 '완료'는 웹 앱으로 따라 적고 실패하면 다시."""
from datetime import date, datetime

import pytest

from src import config, control
from src.coding import notice
from src.common import posting
from src.common.text import KST

TUE_9 = datetime(2026, 12, 15, 9, 5, tzinfo=KST)

PRG = [{"row": 3, "num": "42576", "title": "완주하지 못한 선수", "tier": "Lv. 1", "d": 55278, "e": 0.5}]
SW = [{"row": 3, "num": "1204", "title": "최빈수 구하기", "tier": "D2", "d": 1204, "e": "70.21%", "hash": "AV5def"}]
BOJ = [{"row": 2, "num": "2438", "title": "별 찍기 - 1", "tier": "sprout", "d": "구현", "e": "214946"},
       {"row": 3, "num": "1271", "title": "엄청난 부자2", "tier": "B5", "d": "수학", "e": 28018}]


class Client:
    def __init__(self, member=True):
        self.member, self.sent = member, []

    def conversations_info(self, channel):
        return {"channel": {"id": channel, "is_member": self.member}}

    def chat_postMessage(self, **kw):
        self.sent.append(kw)
        return {"ts": "1.0"}


@pytest.fixture
def hk(tmp_data, monkeypatch):
    """웹 앱 모의: list는 cands를, done은 marked로. fail=True면 done이 실패. 시작일은 따로 시험하므로 끈다."""
    monkeypatch.setattr(config, "CODING_START_DATE", "")
    h = {"cands": {"programmers": list(PRG), "swea": list(SW), "baekjoon": list(BOJ)}, "done": [], "fail": False}

    def hook(action, **kw):
        if action == "list":
            return {"ok": True, "platforms": h["cands"]}
        if h["fail"]:
            raise notice.HookError("웹 앱 요청 실패(done): ConnectionError")
        h["done"].append(kw["items"])
        return {"ok": True, "marked": kw["items"], "notfound": []}

    monkeypatch.setattr(notice, "hook", hook)
    monkeypatch.setattr(posting.slack_history, "find_channel_id", lambda c, name: "C1")
    monkeypatch.setattr(control, "allows", lambda key: True)
    monkeypatch.setattr(notice, "_off_logged", None)
    return h


def test_posts_once_on_weekday_records_on_nas_then_marks_sheet(hk):
    c = Client()
    assert notice.check_and_post(c, TUE_9)
    assert not notice.check_and_post(c, TUE_9.replace(minute=30))            # 같은 날 두 번 보내지 않음
    assert len(c.sent) == 1
    st = notice.load_state()
    assert [(x["platform"], x["num"]) for x in st["sent"]] == [("baekjoon", "2438"), ("programmers", "42576"), ("swea", "1204")]
    assert st["days"] == ["2026-12-15"] and st["unsynced"] == []
    assert hk["done"] == [[{"platform": "baekjoon", "num": "2438"}, {"platform": "programmers", "num": "42576"}, {"platform": "swea", "num": "1204"}]]


def test_not_before_time_not_on_weekend_not_too_late(hk):
    c = Client()
    assert not notice.check_and_post(c, TUE_9.replace(hour=8, minute=59))
    assert not notice.check_and_post(c, datetime(2026, 12, 19, 10, 0, tzinfo=KST))        # 토요일
    assert not notice.check_and_post(c, TUE_9.replace(hour=17, minute=1))                  # 09:00 + 480분 지남
    assert notice.check_and_post(c, TUE_9.replace(hour=16, minute=59))                     # 늦게 켜져도 그 안이면 보냄
    assert len(c.sent) == 1



def test_only_in_semester_months(hk, monkeypatch):
    c = Client()
    assert config.CODING_MONTHS == (3, 4, 5, 6, 9, 10, 11, 12)
    for d in (date(2027, 1, 5), date(2027, 2, 2), date(2027, 7, 6), date(2027, 8, 3)):   # 방학 중 화요일
        assert not notice.check_and_post(c, datetime(d.year, d.month, d.day, 9, 5, tzinfo=KST))
    assert c.sent == []
    assert notice.check_and_post(c, datetime(2027, 3, 2, 9, 5, tzinfo=KST))               # 3월 첫 평일(3/1 삼일절 다음)에 다시 시작
    monkeypatch.setattr(config, "CODING_MONTHS", (1,))
    assert not notice.check_and_post(c, datetime(2027, 3, 3, 9, 5, tzinfo=KST))


def test_skips_korean_holidays(hk, monkeypatch):
    c = Client()
    for d in (date(2027, 3, 1), date(2027, 9, 15), date(2027, 10, 4), date(2027, 10, 11)):   # 삼일절, 추석, 개천절·한글날 대체공휴일
        assert notice.is_holiday(d)
        assert not notice.check_and_post(c, datetime(d.year, d.month, d.day, 9, 5, tzinfo=KST))
    assert c.sent == [] and not notice.is_holiday(date(2027, 3, 2))
    monkeypatch.setattr(config, "CODING_SKIP_HOLIDAYS", False)
    assert notice.check_and_post(c, datetime(2027, 3, 1, 9, 5, tzinfo=KST))


def test_waits_until_start_date(hk, monkeypatch):
    monkeypatch.setattr(config, "CODING_START_DATE", "2027-03-01")
    c = Client()
    assert not notice.check_and_post(c, TUE_9)                                            # 2026-12-15: 시작 전
    assert not notice.check_and_post(c, datetime(2027, 3, 1, 9, 5, tzinfo=KST))            # 시작일이지만 삼일절
    assert notice.check_and_post(c, datetime(2027, 3, 2, 9, 5, tzinfo=KST))

def test_sheet_failure_does_not_resend_and_is_retried(hk):
    hk["fail"] = True
    c = Client()
    assert notice.check_and_post(c, TUE_9)
    st = notice.load_state()
    assert len(st["unsynced"]) == 3 and len(st["sent"]) == 3
    # 다음 날: 시트가 아직 '완료'가 아니어서 같은 행이 다시 와도 NAS 기록으로 건너뛴다
    hk["fail"] = False
    assert notice.sync() == 3 and notice.load_state()["unsynced"] == []
    assert notice.check_and_post(c, TUE_9.replace(day=16))
    t = c.sent[1]["text"]
    assert "42576" not in t and "Baekjoon Online Judge [입문] 1271번 : 엄청난 부자2" in t
    assert "Programmers, SW Expert Academy: 오늘은 보낼 문제가 없습니다." in t


def test_switch_off_or_not_in_channel_posts_nothing_and_keeps_day_open(hk, monkeypatch):
    monkeypatch.setattr(control, "allows", lambda key: key != "coding_send")
    c = Client()
    assert not notice.check_and_post(c, TUE_9) and c.sent == []
    monkeypatch.setattr(control, "allows", lambda key: True)
    with pytest.raises(notice.NotInChannel):
        notice.check_and_post(Client(member=False), TUE_9)
    st = notice.load_state()
    assert st["sent"] == [] and st["days"] == []                             # 초대 후 다시 켜면 그날 보낸다
    assert notice.check_and_post(c, TUE_9.replace(minute=40))


def test_all_empty_posts_nothing_and_closes_the_day(hk):
    hk["cands"] = {"programmers": [], "swea": [], "baekjoon": None}
    c = Client()
    assert not notice.check_and_post(c, TUE_9) and c.sent == []
    assert notice.load_state()["days"] == ["2026-12-15"]


def test_message_layout_matches_old_script():
    picks, empty = notice.pick({"programmers": PRG, "swea": SW, "baekjoon": BOJ}, set())
    m = notice.build_message(picks, empty, date(2026, 12, 15))
    t = m["text"]
    assert t.startswith("오늘의 코딩테스트 문제 · 12/15(화)")
    assert "Programmers [초급] 42576번 : 완주하지 못한 선수 https://school.programmers.co.kr/learn/courses/30/lessons/42576" in t
    assert "SW Expert Academy [초급] 1204번 : 최빈수 구하기" in t and "contestProbId=AV5def" in t
    assert "Baekjoon Online Judge [입문] 2438번 : 별 찍기 - 1 https://www.acmicpc.net/problem/2438" in t
    secs = [b for b in m["blocks"] if b["type"] == "section"]
    assert [s["text"]["text"].split("*")[1] for s in secs] == ["Baekjoon Online Judge", "Programmers", "SW Expert Academy"]
    assert not any(b["type"] == "actions" or "accessory" in b for b in m["blocks"])        # 버튼 없이 제목이 링크
    assert secs[0]["text"]["text"] == "*Baekjoon Online Judge*  `입문`\n*<https://www.acmicpc.net/problem/2438|2438번 : 별 찍기 - 1>*"
    notes = [b["elements"][0]["text"] for b in m["blocks"] if b["type"] == "context"][1:]
    assert notes[0] == "분류: 구현 · 맞힌 사람 214,946명"
    assert notes[1] == "참여 55,278명 · 정답률 50.00%" and "정답률 70.21%" in notes[2]
    assert notice.build_message(picks, empty, date(2026, 12, 15), test=True)["text"].startswith("🧪 [TEST] ")


def test_labels_and_keys():
    lv = notice.level_label
    assert [lv("programmers", t) for t in ("Lv. 0", "Lv. 1", "Lv. 2", "Lv. 3", "Lv. 5")] == ["입문", "초급", "중급", "고급", "고급"]
    assert [lv("swea", t) for t in ("D1", "d2", "D3", "D4", "D5", "D8")] == ["입문", "초급", "중급", "고급", "고급", "고급"]
    assert [lv("baekjoon", t) for t in ("sprout", "B5", "B4", "B3", "B1", "S5", "S1", "G4", "P1")] == ["입문", "입문", "입문", "초급", "초급", "중급", "중급", "고급", "고급"]
    assert lv("programmers", "") == "난이도 -" and lv("swea", "?") == "난이도 -" and notice._key("baekjoon", 1000.0) == "baekjoon:1000"


def test_forget_and_status(hk, capsys):
    notice.check_and_post(Client(), TUE_9)
    notice.main(["--forget", "baekjoon", "2438"])
    st = notice.load_state()
    assert [x["num"] for x in st["sent"]] == ["42576", "1204"]
    s = notice.status_text(st, hk["cands"])
    assert "Baekjoon Online Judge: 0문제 보냄, 보낸 문제 없음 / 다음 2438번 별 찍기 - 1" in s
    assert "Programmers: 1문제 보냄, 마지막 2026-12-15 42576번 완주하지 못한 선수 / 다음 없음" in s


def test_hook_requires_url_and_long_token(monkeypatch):
    monkeypatch.setattr(config, "CODING_HOOK_URL", "")
    with pytest.raises(notice.HookError):
        notice.hook("list")


def test_pick_sends_sheet_rows_regardless_of_level():
    cands = {"programmers": [{"num": "1", "title": "Lv3", "tier": "Lv. 3"}],
             "swea": [{"num": "3", "title": "D4 문제", "tier": "D4"}],
             "baekjoon": [{"num": "4", "title": "실버", "tier": "S1"}]}
    picks, empty = notice.pick(cands, set())
    assert [(k, r["num"]) for k, r in picks] == [("baekjoon", "4"), ("programmers", "1"), ("swea", "3")] and empty == []
