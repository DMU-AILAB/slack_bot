"""코딩 문제 게시(src/coding/notice.py): 기수별 채널마다 그해 연차 탭을 하루 한 번, NAS 기록(채널·연도별)이 기준,
시트 F열 표시는 웹 앱으로 따라 적고 실패하면 다시."""
from datetime import date, datetime

import pytest

from src import config, control
from src.coding import notice
from src.common import posting
from src.common.text import KST

TUE_9 = datetime(2027, 3, 2, 9, 5, tzinfo=KST)        # 2027학년도 첫 게시일(3/1 삼일절 다음)

PRG = [{"row": 3, "num": "42576", "title": "완주하지 못한 선수", "tier": "Lv. 1", "d": 55278, "e": 0.5, "f": ""}]
SW = [{"row": 3, "num": "1204", "title": "최빈수 구하기", "tier": "D2", "d": 1204, "e": "70.21%", "hash": "AV5def", "f": ""}]
BOJ = [{"row": 2, "num": "2438", "title": "별 찍기 - 1", "tier": "sprout", "d": "구현", "e": "214946", "f": ""},
       {"row": 3, "num": "1271", "title": "엄청난 부자2", "tier": "B5", "d": "수학", "e": 28018, "f": ""}]
Y2 = {"programmers": [{"row": 2, "num": "12906", "title": "같은 숫자는 싫어", "tier": "Lv. 1", "d": 1, "e": 0.7, "f": ""}],
      "swea": [{"row": 2, "num": "1859", "title": "백만 장자 프로젝트", "tier": "D3", "d": 1, "e": 0.4, "hash": "AVx", "f": ""}],
      "baekjoon": [{"row": 2, "num": "2750", "title": "수 정렬하기", "tier": "B2", "d": "정렬", "e": 1, "f": ""}]}


class Client:
    def __init__(self, member=True, missing=()):
        self.member, self.missing, self.sent = member, set(missing), []

    def conversations_info(self, channel):
        return {"channel": {"id": channel, "is_member": self.member and channel not in self.missing}}

    def chat_postMessage(self, **kw):
        self.sent.append(kw)
        return {"ts": "1.0"}


@pytest.fixture
def hk(tmp_data, monkeypatch):
    """웹 앱 모의: list(tab)는 tabs[tab]을, done은 marked로. fail=True면 done이 실패. 채널은 2027년 시작 기수 하나."""
    monkeypatch.setattr(config, "CODING_START_DATE", "")
    monkeypatch.setattr(config, "CODING_COHORTS", ((2027, "코딩-1기"),))
    h = {"tabs": {"1년": {"programmers": list(PRG), "swea": list(SW), "baekjoon": list(BOJ)}, "2년": Y2, "3년": {}},
         "done": [], "fail": False, "lists": []}

    def hook(action, **kw):
        if action == "list":
            h["lists"].append(kw["tab"])
            return {"ok": True, "platforms": h["tabs"][kw["tab"]]}
        if h["fail"]:
            raise notice.HookError("웹 앱 요청 실패(done): ConnectionError")
        h["done"].append(kw["items"])
        return {"ok": True, "marked": kw["items"], "notfound": []}

    monkeypatch.setattr(notice, "hook", hook)
    monkeypatch.setattr(posting.slack_history, "find_channel_id", lambda c, name: name)
    monkeypatch.setattr(control, "allows", lambda key: True)
    monkeypatch.setattr(notice, "_off_logged", None)
    return h


def test_posts_once_on_weekday_records_on_nas_then_marks_sheet(hk):
    c = Client()
    assert notice.check_and_post(c, TUE_9)
    assert not notice.check_and_post(c, TUE_9.replace(minute=30))            # 같은 날 두 번 보내지 않음
    assert len(c.sent) == 1 and c.sent[0]["channel"] == "코딩-1기"
    ch = notice.load_state()["channels"]["코딩-1기"]
    assert [(x["year"], x["platform"], x["num"]) for x in ch["sent"]] == [(2027, "baekjoon", "2438"), (2027, "programmers", "42576"), (2027, "swea", "1204")]
    assert ch["days"] == ["2027-03-02"] and notice.load_state()["unsynced"] == []
    assert hk["done"] == [[{"tab": "1년", "platform": "baekjoon", "num": "2438", "mark": "완료 2027"},
                           {"tab": "1년", "platform": "programmers", "num": "42576", "mark": "완료 2027"},
                           {"tab": "1년", "platform": "swea", "num": "1204", "mark": "완료 2027"}]]


def test_cohort_stage_by_year_then_stops(monkeypatch):
    assert [notice.stage(2027, y) for y in (2026, 2027, 2028, 2029, 2030, 2031)] == [None, 0, 1, 2, None, None]   # 3년 뒤 멈춤
    monkeypatch.setattr(config, "CODING_COHORTS", ((2027, "a"), (2028, "b"), (2029, "c")))
    assert notice.active_channels(2027) == [("a", "1년")]
    assert notice.active_channels(2028) == [("a", "2년"), ("b", "1년")]
    assert notice.active_channels(2029) == [("a", "3년"), ("b", "2년"), ("c", "1년")]
    assert notice.active_channels(2030) == [("b", "3년"), ("c", "2년")]
    assert notice.active_channels(2032) == []
    assert config._cohorts("2028=b, 2027=#a,x=y,2029=") == ((2027, "a"), (2028, "b"))


def test_each_cohort_channel_gets_its_year_tab(hk, monkeypatch):
    monkeypatch.setattr(config, "CODING_COHORTS", ((2027, "코딩-1기"), (2028, "코딩-2기")))
    c = Client()
    assert notice.check_and_post(c, TUE_9.replace(year=2028, day=2))           # 2028-03-02(목)
    by = {m["channel"]: m["text"] for m in c.sent}
    assert "수 정렬하기" in by["코딩-1기"] and "별 찍기 - 1" in by["코딩-2기"]       # 1기는 2년 탭, 2기는 1년 탭
    assert sorted(hk["lists"]) == ["1년", "2년"]                                # 탭마다 한 번만 읽음


def test_progress_is_per_channel_and_restarts_each_year(hk):
    c = Client()
    assert notice.check_and_post(c, TUE_9)
    assert notice.check_and_post(c, TUE_9.replace(day=3))
    assert "엄청난 부자2" in c.sent[1]["text"]                                   # 1년 탭 다음 문제
    st = notice.load_state()
    st["channels"]["코딩-1기"]["sent"] = [dict(x, year=2026) for x in st["channels"]["코딩-1기"]["sent"]]
    notice.save_state(st)                                                       # 작년 기록은 올해 진도에 영향 없음
    assert notice.check_and_post(c, TUE_9.replace(day=4))
    assert "별 찍기 - 1" in c.sent[2]["text"]


def test_not_before_time_not_on_weekend_not_too_late(hk):
    c = Client()
    assert not notice.check_and_post(c, TUE_9.replace(hour=8, minute=59))
    assert not notice.check_and_post(c, datetime(2027, 3, 6, 10, 0, tzinfo=KST))         # 토요일
    assert not notice.check_and_post(c, TUE_9.replace(hour=17, minute=1))                  # 09:00 + 480분 지남
    assert notice.check_and_post(c, TUE_9.replace(hour=16, minute=59))                     # 늦게 켜져도 그 안이면 보냄
    assert len(c.sent) == 1


def test_only_in_semester_months(hk, monkeypatch):
    c = Client()
    assert config.CODING_MONTHS == (3, 4, 5, 6, 9, 10, 11, 12)
    for d in (date(2027, 1, 5), date(2027, 2, 2), date(2027, 7, 6), date(2027, 8, 3)):   # 방학 중 화요일
        assert not notice.check_and_post(c, datetime(d.year, d.month, d.day, 9, 5, tzinfo=KST))
    assert c.sent == []
    assert notice.check_and_post(c, TUE_9)
    monkeypatch.setattr(config, "CODING_MONTHS", (1,))
    assert not notice.check_and_post(c, TUE_9.replace(day=3))


def test_skips_korean_holidays(hk, monkeypatch):
    c = Client()
    for d in (date(2027, 3, 1), date(2027, 9, 15), date(2027, 10, 4), date(2027, 10, 11)):   # 삼일절, 추석, 개천절·한글날 대체공휴일
        assert notice.is_holiday(d)
        assert not notice.check_and_post(c, datetime(d.year, d.month, d.day, 9, 5, tzinfo=KST))
    assert c.sent == [] and not notice.is_holiday(date(2027, 3, 2))
    monkeypatch.setattr(config, "CODING_SKIP_HOLIDAYS", False)
    assert notice.check_and_post(c, datetime(2027, 3, 1, 9, 5, tzinfo=KST))


def test_waits_until_start_date(hk, monkeypatch):
    monkeypatch.setattr(config, "CODING_START_DATE", "2027-03-03")
    c = Client()
    assert not notice.check_and_post(c, TUE_9)
    assert notice.check_and_post(c, TUE_9.replace(day=3))


def test_sheet_failure_does_not_resend_and_is_retried(hk):
    hk["fail"] = True
    c = Client()
    assert notice.check_and_post(c, TUE_9)
    st = notice.load_state()
    assert len(st["unsynced"]) == 3 and len(st["channels"]["코딩-1기"]["sent"]) == 3
    hk["fail"] = False
    assert notice.sync() == 3 and notice.load_state()["unsynced"] == []
    assert notice.check_and_post(c, TUE_9.replace(day=3))
    t = c.sent[1]["text"]
    assert "42576" not in t and "Baekjoon [입문] 1271번 : 엄청난 부자2" in t
    assert "Programmers, Software Expert Academy: 오늘은 보낼 문제가 없습니다." in t


def test_skip_mark_in_sheet(hk):
    hk["tabs"]["1년"]["baekjoon"] = [dict(BOJ[0], f="건너뜀"), BOJ[1]]
    c = Client()
    assert notice.check_and_post(c, TUE_9)
    assert "엄청난 부자2" in c.sent[0]["text"] and "별 찍기" not in c.sent[0]["text"]


def test_switch_off_or_not_in_channel(hk, monkeypatch):
    monkeypatch.setattr(control, "allows", lambda key: key != "coding_send")
    c = Client()
    assert not notice.check_and_post(c, TUE_9) and c.sent == []
    monkeypatch.setattr(control, "allows", lambda key: True)
    monkeypatch.setattr(config, "CODING_COHORTS", ((2027, "코딩-1기"), (2027, "코딩-x")))
    c2 = Client(missing={"코딩-1기"})                                             # 초대되지 않은 채널만 건너뜀
    assert notice.check_and_post(c2, TUE_9)
    assert [m["channel"] for m in c2.sent] == ["코딩-x"]
    st = notice.load_state()
    assert st["channels"]["코딩-1기"]["days"] == []                             # 초대 후 그날 다시 시도
    assert notice.check_and_post(c, TUE_9.replace(minute=40)) and [m["channel"] for m in c.sent] == ["코딩-1기"]


def test_all_empty_posts_nothing_and_closes_the_day(hk):
    hk["tabs"]["1년"] = {"programmers": [], "swea": [], "baekjoon": None}
    c = Client()
    assert not notice.check_and_post(c, TUE_9) and c.sent == []
    assert notice.load_state()["channels"]["코딩-1기"]["days"] == ["2027-03-02"]


def test_message_layout_matches_old_script():
    picks, empty = notice.pick({"programmers": PRG, "swea": SW, "baekjoon": BOJ}, set())
    m = notice.build_message(picks, empty, date(2026, 12, 15))
    t = m["text"]
    assert t.startswith("오늘의 코딩테스트 문제 · 12/15(화)")
    assert "Programmers [초급] 42576번 : 완주하지 못한 선수 https://school.programmers.co.kr/learn/courses/30/lessons/42576" in t
    assert "Software Expert Academy [초급] 1204번 : 최빈수 구하기" in t and "contestProbId=AV5def" in t
    assert "Baekjoon [입문] 2438번 : 별 찍기 - 1 https://www.acmicpc.net/problem/2438" in t
    secs = [b for b in m["blocks"] if b["type"] == "section"]
    assert [s["text"]["text"].split("*")[1] for s in secs] == ["Baekjoon", "Programmers", "Software Expert Academy"]
    assert not any(b["type"] == "actions" or "accessory" in b for b in m["blocks"])        # 버튼 없이 제목이 링크
    assert secs[0]["text"]["text"] == "*Baekjoon*  `입문`\n*<https://www.acmicpc.net/problem/2438|2438번 : 별 찍기 - 1>*"
    notes = [b["elements"][0]["text"] for b in m["blocks"] if b["type"] == "context"][1:]
    assert notes[0] == "분류: 구현 · 맞힌 사람 214,946명"
    assert notes[1] == "참여 55,278명 · 정답률 50.00%" and "정답률 70.21%" in notes[2]
    assert notice.build_message(picks, empty, date(2026, 12, 15), test=True)["text"].startswith("🧪 [TEST] ")
    assert notice.build_message(picks, empty, date(2026, 12, 15), test=True, note="#코딩-1기 · 1년 탭")["text"].startswith(
        "🧪 [TEST] 오늘의 코딩테스트 문제 · 12/15(화) (#코딩-1기 · 1년 탭)")


def test_labels_and_keys():
    lv = notice.level_label
    assert [lv("programmers", t) for t in ("Lv. 0", "Lv. 1", "Lv. 2", "Lv. 3", "Lv. 5")] == ["입문", "초급", "중급", "고급", "고급"]
    assert [lv("swea", t) for t in ("D1", "d2", "D3", "D4", "D5", "D8")] == ["입문", "초급", "중급", "고급", "고급", "고급"]
    assert [lv("baekjoon", t) for t in ("sprout", "B5", "B4", "B3", "B1", "S5", "S1", "G4", "P1")] == ["입문", "입문", "입문", "초급", "초급", "중급", "중급", "고급", "고급"]
    assert lv("programmers", "") == "난이도 -" and lv("swea", "?") == "난이도 -" and notice._key("baekjoon", 1000.0) == "baekjoon:1000"


def test_forget_and_status(hk, capsys):
    notice.check_and_post(Client(), TUE_9)
    notice.main(["--forget", "#코딩-1기", "baekjoon", "2438", "--date", "2027-03-02"])
    st = notice.load_state()
    assert [x["num"] for x in st["channels"]["코딩-1기"]["sent"]] == ["42576", "1204"]
    s = notice.status_text(st, date(2027, 3, 2))
    assert "#코딩-1기 (2027년 1년 탭): 2문제 보냄" in s and "다음 Baekjoon 2438번" in s
    assert "2026년에 보내는 채널이 없습니다" in notice.status_text(st, date(2026, 12, 17))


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


def test_pattern_channels_by_year(monkeypatch):
    """기본(패턴): 5기=2026 입학. 2027년 5기 2년 탭·6기 1년 탭, 해마다 새 기수가 저절로 붙고 3년 지난 기수는 빠진다. 4기 이전은 없음."""
    monkeypatch.setattr(config, "CODING_COHORTS", ())
    monkeypatch.setattr(config, "CODING_CHANNEL_PATTERN", "코딩테스트-{n}기")
    monkeypatch.setattr(config, "CODING_FIRST_COHORT", (5, 2026))
    assert notice.active_channels(2026) == [("코딩테스트-5기", "1년")]
    assert notice.active_channels(2027) == [("코딩테스트-5기", "2년"), ("코딩테스트-6기", "1년")]
    assert notice.active_channels(2028) == [("코딩테스트-5기", "3년"), ("코딩테스트-6기", "2년"), ("코딩테스트-7기", "1년")]
    assert notice.active_channels(2029) == [("코딩테스트-6기", "3년"), ("코딩테스트-7기", "2년"), ("코딩테스트-8기", "1년")]
    assert notice.active_channels(2035) == [("코딩테스트-12기", "3년"), ("코딩테스트-13기", "2년"), ("코딩테스트-14기", "1년")]


def test_missing_channel_logged_once_a_day(hk, monkeypatch, caplog):
    """아직 만들지 않은 채널(새 기수)은 건너뛰고 오류 로그는 하루 한 번."""
    monkeypatch.setattr(notice, "_missing_logged", set())
    monkeypatch.setattr(posting.slack_history, "find_channel_id", lambda c, name: None)
    c = Client()
    with caplog.at_level("ERROR"):
        assert not notice.check_and_post(c, TUE_9)
        assert not notice.check_and_post(c, TUE_9.replace(minute=40))
    assert c.sent == [] and sum("찾지 못했습니다" in r.getMessage() for r in caplog.records) == 1
    assert hk["lists"] == []                                                       # 채널이 없으면 시트도 읽지 않음


def test_cohort_config_parsing_falls_back():
    assert config._pattern("코딩-{n}기") == "코딩-{n}기"
    assert config._pattern("코딩-{x}기") == config._pattern("코딩") == config._pattern("{}") == "코딩테스트-{n}기"
    assert config._first_cohort("7=2028") == (7, 2028)
    assert config._first_cohort("오기=2026") == config._first_cohort("") == (5, 2026)


def test_failure_on_second_channel_does_not_resend_to_the_first(hk, monkeypatch):
    """앞 채널에 올린 뒤 다음 채널에서 오류가 나도 앞 채널 기록은 남아, 다음 주기에 앞 채널에 다시 보내지 않는다."""
    monkeypatch.setattr(config, "CODING_COHORTS", ((2026, "코딩-0기"), (2027, "코딩-1기")))

    class Flaky(Client):
        def chat_postMessage(self, **kw):
            if kw["channel"] == "코딩-1기" and not getattr(self, "ok", False):
                raise RuntimeError("rate_limited")
            return super().chat_postMessage(**kw)
    c = Flaky()
    with pytest.raises(RuntimeError):
        notice.check_and_post(c, TUE_9)
    assert [m["channel"] for m in c.sent] == ["코딩-0기"]
    assert notice.load_state()["channels"]["코딩-0기"]["days"] == ["2027-03-02"]
    c.ok = True
    assert notice.check_and_post(c, TUE_9.replace(minute=10))
    assert [m["channel"] for m in c.sent] == ["코딩-0기", "코딩-1기"]                # 0기에는 한 번만
