from datetime import date

from src.contest import query as cq
from src.sources import web

TODAY = date(2026, 11, 21)  # 토요일


def test_intents():
    assert cq.analyze("이번 주에 마감되는 공모전 알려줘", TODAY).intent == "deadline_soon"
    assert cq.analyze("이번 주에 마감되는 공모전 알려줘", TODAY).until == date(2026, 11, 22)
    assert cq.analyze("3일 이내 마감 공모전", TODAY).window_days == 3
    assert cq.analyze("이번 주에 새로 올라온 공모전은?", TODAY).intent == "new"
    assert cq.analyze("AI 공모전 대상 수상작들의 특징을 분석해줘", TODAY).intent == "winners"
    q = cq.analyze("의학 데이터분석 공모전에 나가고 싶은데, 지금 모집 중인 게 있어?", TODAY)
    assert q.intent == "search" and "의학" in q.topic and "공모전" not in q.topic
    assert cq.analyze("지난 마감된 공모전 보여줘", TODAY).include_closed


def test_aspect_detection():
    assert cq.detect_aspects("OO 공모전 시상 내역 알려줘") == ["prize"]
    assert cq.detect_aspects("대학생 개인 참가 자격") == ["eligibility"]
    assert cq.detect_aspects("의료 AI 공모전 있어?") == []


def test_find_title_requires_real_overlap():
    titles = {"1": "2026 포항 MICE 창업 해커톤", "2": "의료 데이터 분석 경진대회"}
    assert cq.find_title("포항 MICE 창업 해커톤 시상 내역 알려줘", titles) == "1"
    assert cq.find_title("대학생 개인으로 참가할 수 있는 AI 공모전 있어?", titles) is None
    assert cq.find_title("의료 데이터 분석 경진대회 참가 자격", titles) == "2"


def test_linkareer_detail_parser(fixtures):
    d = web.parse_linkareer_detail((fixtures / "linkareer_detail.html").read_text(encoding="utf-8"), "365981")
    assert d["host"] == "포항시" and d["start"] == "2026-11-20" and d["deadline"] == "2026-11-30"
    assert "총상금" in d["sections"]["prize"] and "누구나" in d["sections"]["eligibility"]
    assert web.parse_linkareer_detail("<html></html>", "1") is None


def test_split_sections_headings():
    text = "공모 개요입니다\n■ 참가 대상\n- 대학생\n■ 시상 내역\n- 대상 100만원\n■ 심사 기준\n- 창의성"
    s = web.split_sections(text)
    assert "대학생" in s["eligibility"] and "100만원" in s["prize"] and "창의성" in s["criteria"]


def test_ssrf_guard():
    assert not web.is_safe_url("http://localhost:8080/x")
    assert not web.is_safe_url("http://127.0.0.1/")
    assert not web.is_safe_url("http://192.168.0.10/")
    assert not web.is_safe_url("file:///etc/passwd")


# ---------------------------------------------------------------- 기간 표현·조건·이름 찾기(수정분)
import pytest

D = date(2026, 12, 5)   # 토요일


@pytest.mark.parametrize("q,since,until", [
    ("다음 주에 마감되는 공모전", date(2026, 12, 7), date(2026, 12, 13)),
    ("이번 주에 마감되는 공모전", date(2026, 12, 5), date(2026, 12, 6)),
    ("12월 안에 마감되는 공모전", date(2026, 12, 5), date(2026, 12, 31)),
    ("이번 달 마감 공모전", date(2026, 12, 5), date(2026, 12, 31)),
    ("다음 달에 마감되는 공모전", date(2027, 1, 1), date(2027, 1, 31)),
    ("1월 안에 마감되는 공모전", date(2027, 1, 1), date(2027, 1, 31)),          # 지난 달 번호는 내년으로
    ("오늘 마감인 공모전 있어?", D, D),
    ("내일 마감되는 공모전", date(2026, 12, 6), date(2026, 12, 6)),
    ("내일까지 마감되는 공모전", D, date(2026, 12, 6)),
    ("12월 20일까지 마감되는 공모전", D, date(2026, 12, 20)),
    ("2주 이내 마감 공모전", D, date(2026, 12, 19)),
    ("마감 임박한 공모전", D, date(2026, 12, 12)),
])
def test_deadline_windows(q, since, until):
    c = cq.analyze(q, D)
    assert c.intent == "deadline_soon" and (c.since, c.until) == (since, until)


def test_deadline_question_about_one_contest_is_not_a_list():
    c = cq.analyze("스타트업에 날개를 공모전 마감 언제야?", D)
    assert c.intent == "search" and c.aspects == ["period"]
    assert cq.analyze("마감된 공모전 보여줘", D).intent == "search"        # '마감된'은 지난 공고 요청


def test_multiple_aspects_and_facets():
    assert cq.analyze("시상 내역이랑 참가 자격 알려줘", D).aspects == ["prize", "eligibility"]
    f = cq.analyze("대학생 영상 공모전 중 상금 큰 거", D).facets
    assert f == {"audience": "대학생", "kinds": ["영상"], "prize_sort": True}
    assert cq.analyze("팀으로 참가 가능한 공모전", D).facets == {"team": True}
    assert cq.analyze("AI 공모전 있어?", D).facets == {}


def test_find_title_ignores_particles_and_question_words():
    titles = {"1": "한국벤처투자 '스타트업에 날개를!' 대국민 AI 영상 공모전", "2": "2026 제5회 대국민 K-water AI 경진대회"}
    assert cq.find_title("스타트업에 날개를 공모전 마감 언제야?", titles) == "1"
    assert cq.find_title("K-water AI 경진대회 시상 내역이랑 참가 자격 알려줘", titles) == "2"
    assert cq.find_title("대학생 영상 공모전 있어?", titles) is None


def test_find_title_survives_long_filler_but_not_generic_words():
    titles = {"1": "한국벤처투자 '스타트업에 날개를!' 대국민 AI 영상 공모전", "2": "2026 서울 AI 디지털 배움터 청년 해커톤"}
    q = "스타트업에 날개를 공모전 마감 언제야? 다음을 사용하여 보냄 혹시 알 수 있을까요 부탁드립니다"
    assert cq.find_title(q, titles) == "1"                                      # 이름 부분이 그대로 이어져 있으면 찾는다
    assert cq.find_title("인공지능 해커톤 공모전 알려줘 좀 부탁드립니다 감사합니다", titles) is None   # 흔한 말만 겹치면 목록 질문


@pytest.mark.parametrize("title,kind", [
    ("2026 AI 영상 공모전", "영상"), ("[국립중앙과학관] 2026 AI HACK CAMP", "해커톤"),
    ("관광데이터 활용 공모전 웹·앱 개발 부문", "개발"), ("제6회 K-인공지능 제조데이터 분석 경진대회", "데이터 분석"),
    ("성북구 대표 AI캐릭터 공모전", "디자인·창작"), ("AI 아이디어 공모전", "아이디어"), ("Fin:AI Challenge", "경진대회")])
def test_kind_labels(title, kind):
    assert kind in cq.detect_facets(title).get("kinds", [])


def test_past_month_windows_and_host_aspect():
    t = date(2026, 12, 6)
    assert cq.parse_window("지난달에 마감된 공모전", t) == (date(2026, 11, 1), date(2026, 11, 30))
    assert cq.parse_window("11월에 마감된 공모전", t) == (date(2026, 11, 1), date(2026, 11, 30))
    assert cq.parse_window("12월에 마감된 공모전", t) == (date(2026, 12, 1), date(2026, 12, 31))
    assert cq.parse_window("12월 안에 마감되는 공모전", t) == (t, date(2026, 12, 31))        # 지나지 않은 이번 달은 오늘부터
    c = cq.analyze("11월에 마감된 공모전", t)
    assert c.intent == "deadline_soon" and (c.since, c.until) == (date(2026, 11, 1), date(2026, 11, 30))
    assert cq.analyze("마감된 공모전 보여줘", t).intent == "search"
    assert cq.detect_aspects("K-water 공모전 주최가 어디야?") == ["host"]


def test_find_title_single_distinctive_word():
    titles = {"1": "춘천MBC AI영상 공모전", "2": "2026 AI 영상 챌린지", "3": "AI 해커톤"}
    assert cq.find_title("춘천MBC 공모전 심사 기준 알려줘", titles) is None
    assert cq.find_title("춘천MBC 공모전 심사 기준 알려줘", titles, allow_single=True) == "1"
    assert cq.find_title("해커톤 심사 기준", titles, allow_single=True) is None           # 흔한 말은 이름이 아니다
