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


def test_linkareer_prize_scale_fills_missing_amount(monkeypatch):
    """본문 시상 항목에 금액이 없어도 링커리어 '시상 규모'(만원) 숫자가 있으면 목록에 금액이 나오고 상금순 정렬에 쓰인다."""
    import json
    from src.contest import flow
    state = {"Activity:7": {"organizationName": "춘천MBC", "integers": [{"__ref": "ActivityInteger:1"}],
                            "benefits": [{"__ref": "Benefit:1"}]},
             "ActivityInteger:1": {"integer": "490", "type": {"__ref": "ActivityIntegerType:1"}},
             "ActivityIntegerType:1": {"name": "시상 규모", "unit": "만원"}, "Benefit:1": {"name": "상장 수여"}}
    html = '<script id="__NEXT_DATA__">' + json.dumps({"props": {"pageProps": {"__APOLLO_STATE__": state}}}) + "</script>"
    d = web.parse_linkareer_detail(html, "7")
    assert d["prize_man"] == 490 and d["sections"]["prize"] == "상장 수여"
    monkeypatch.setattr(web, "cache_get", lambda kind, key, *a, **k: d)
    it = flow._item({"activity_id": "7", "title": "춘천MBC AI영상 공모전", "url": "u"}, TODAY)
    assert it["prize"] == "상장 수여" and it["prize_won"] == 4_900_000
    from src.contest.render import render_item
    assert "시상: 총 상금 490만 원" in render_item({**it, "deadline": None, "host": "", "eligibility": ""}, TODAY)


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


def test_find_title_treats_shared_topic_words_as_a_search_not_a_title():
    from src.contest.query import find_title
    titles = {"1": "모바일 신분증을 활용한 2026 블록체인&AI 해커톤", "2": "AI 게임 해커톤 2026", "3": "제1회 선봄 AI 박람회"}
    assert find_title("AI 해커톤 공모전 알려줘", titles) is None                      # 두 공고가 같은 낱말을 공유 → 이름이 아니라 주제어
    assert find_title("AI 게임 해커톤 2026 시상 내역", titles) == "2"                  # 이름이 구체적이면 그 공고
    assert find_title("선봄 AI 박람회 마감", titles) == "3"


def test_overview_text_drops_title_line_and_cuts_dangling_tail():
    from src.contest.detail import OVERVIEW_STORED_CHARS, overview_text
    short = "공고 이름\n첫 줄입니다.\n둘째 줄입니다."
    assert overview_text(short, "공고 이름") == ("첫 줄입니다.\n둘째 줄입니다.", False)         # 저장 길이보다 짧으면 온전한 글
    long = "공고 이름\n" + "가나다라마바사. " * 60 + "\n■ 시상\n- 대상 1팀 1,000만원\n■ 특전\n끊긴 문장은 여기서 이어지지 않"
    assert len(long) >= OVERVIEW_STORED_CHARS
    text, cut = overview_text(long, "공고 이름")
    assert cut and "공고 이름" not in text and not text.endswith(("이어지지 않", "■ 특전")) and "1,000만원" in text


def test_prize_floor_is_read_as_a_facet_and_not_left_in_the_topic():
    from src.contest.query import analyze, prize_floor
    assert prize_floor("상금 1000만원 이상 공모전 있어?") == 10_000_000 and prize_floor("상금 1억 이상 대회") == 100_000_000
    assert prize_floor("시상금 500만 원 넘는 공모전") == 5_000_000 and prize_floor("이번 주 마감되는 공모전") == 0
    assert prize_floor("1000만원 이상 모집") == 0                                   # '상금' 말이 없으면 금액 하한으로 보지 않는다
    q = analyze("상금 1000만원 이상 공모전 있어?", date(2026, 12, 6))
    assert q.facets == {"prize_min": 10_000_000} and q.topic == ""


def test_prize_floor_filters_and_explains_when_nothing_qualifies():
    from src.contest.flow import apply_facets
    items = [{"prize": "총상금 500만 원", "prize_won": 5_000_000, "title": "가", "eligibility": ""},
             {"prize": "상장 수여", "prize_won": 0, "title": "나", "eligibility": ""}]
    out, note = apply_facets(items, {"prize_min": 3_000_000})
    assert [i["title"] for i in out] == ["가"] and "300만 원 이상" in note
    out, note = apply_facets(items, {"prize_min": 10_000_000})                    # 해당 없음 → 금액이 확인되는 공고만, 이유를 밝힘
    assert [i["title"] for i in out] == ["가"] and "확인되는 공고는 없습니다" in note


def test_find_title_tolerates_spacing_and_transliteration():
    from src.contest.query import find_title
    titles = {"1": "춘천MBC AI영상 공모전", "2": "2026 제5회 대국민 K-water AI 경진대회", "3": "제1회 선봄 AI 박람회", "4": "AI 게임 해커톤 2026",
              "5": "모바일 신분증을 활용한 2026 블록체인&AI 해커톤"}
    assert find_title("춘천 MBC 공모전 심사기준", titles, allow_single=True) == "1"        # 띄어쓰기가 제목과 달라도
    assert find_title("케이워터 공모전 상금", titles, allow_single=True) == "2"             # 한글 음역
    assert find_title("선봄 박람회 어디서 해?", titles) == "3"                              # '공모전'이라는 말 없이 이름만
    assert find_title("AI 해커톤 공모전 알려줘", titles) is None                            # 두 공고가 공유하는 주제어는 이름이 아니다


def test_recent_uploads_are_the_new_intent():
    from src.contest.query import analyze
    for q in ("최근 올라온 공모전 보여줘", "방금 올라온 공모전", "새로 올라온 공모전"):
        assert analyze(q, date(2026, 12, 7)).intent == "new", q


def test_unsupported_conditions_are_named_instead_of_silently_ignored():
    from src.contest.query import ignored_conditions
    assert ignored_conditions("외국인도 되는 공모전") == ["외국인"] and ignored_conditions("무료로 참가하는 온라인 공모전") == ["무료", "온라인/오프라인"]
    assert ignored_conditions("서울에서 열리는 대회") == ["지역"] and ignored_conditions("대학생 영상 공모전") == []


def test_overview_cut_does_not_leave_a_broken_url():
    from src.contest.detail import overview_text
    filler = ("참가 방법을 안내합니다. " * 40)[:470]
    raw = ("공고\n" + filler + "\n- 접수 링크 : https://seonbom.kr/event/12")[:500]            # 저장 길이(500자)에서 잘린 개요: 끝줄에 URL이 걸쳐 있다
    assert len(raw) == 500 and "https://seonbom" in raw
    text, cut = overview_text(raw, "공고")
    assert cut and "seonbom" not in text and not text.rstrip().endswith("https://seonbom")


def test_detail_is_read_once_and_then_served_from_cache(monkeypatch):
    store = {"1": {"host": "캐시", "prize_man": 0}}
    monkeypatch.setattr(web, "cache_get", lambda kind, key, *a, **k: store.get(key))
    monkeypatch.setattr(web, "cache_put", lambda kind, key, v: store.__setitem__(key, v))
    fetched = []
    monkeypatch.setattr(web, "fetch_html", lambda url, **k: fetched.append(url) or (None if url.endswith("3") else "html"))
    monkeypatch.setattr(web, "parse_linkareer_detail", lambda h, aid: {"host": "새", "prize_man": 300})
    assert web.contest_detail("1", "https://linkareer.com/activity/1")["host"] == "캐시" and fetched == []
    assert web.contest_detail("2", "https://linkareer.com/activity/2")["prize_man"] == 300
    assert web.contest_detail("2", "https://linkareer.com/activity/2")["prize_man"] == 300 and len(fetched) == 1
    assert web.contest_detail("3", "https://linkareer.com/activity/3") is None and "3" not in store       # 못 읽으면 저장하지 않는다


def test_find_title_ignores_matches_made_only_of_common_words():
    """'대학생이 참가할 수 있는 AI 공모전'은 조건 질문이다. 'AI'·'대학생'만 겹치는 제목 하나를 그 공고 이름으로 보지 않는다(12/08 버그)."""
    from src.contest.query import find_title
    titles = {"1": "2026년 안양시 공공데이터·AI 활용 대학생 경진대회", "2": "춘천MBC AI영상 공모전"}
    assert find_title("대학생이 참가할 수 있는 AI 공모전", titles) is None
    assert find_title("안양시 대학생 경진대회 시상 알려줘", titles, allow_single=True) == "1"


def test_broad_topic_means_browse_all_open_contests():
    from src.contest.query import analyze, is_broad
    q = analyze("대학생이 참가할 수 있는 AI 공모전", date(2026, 12, 9))
    assert q.facets.get("audience") == "대학생" and is_broad(q.topic)
    assert is_broad(analyze("모집 중인 공모전 알려줘", date(2026, 12, 9)).topic)
    assert not is_broad(analyze("의료 데이터 분석 공모전", date(2026, 12, 9)).topic)


def test_find_title_prefers_title_with_same_word_order():
    """'AI 게임 해커톤'은 같은 순서로 이어진 제목을 고른다. 낱말 둘뿐인 주제어('AI 해커톤')는 여전히 목록 검색."""
    from src.contest.query import find_title
    titles = {"1": "[HACK:ON] AI 게임 해커톤 2026, 로블록스·마인크래프트로 우리 동네 축제 만들기",
              "2": "NHN 게임 X AI 해커톤", "3": "2026 AI 해커톤 챌린지", "4": "제2회 AI 해커톤"}
    assert find_title("AI 게임 해커톤 심사 기준 알려줘", titles, allow_single=True) == "1"
    assert find_title("AI 해커톤 수상작 특징 분석해줘", titles) is None


def test_filler_words_are_not_a_topic():
    """'참가할 만한 거 추천해줘'는 주제 없는 모집 중 목록(모집 중 전체를 마감순)과 같아야 한다(2026-12-17 테스트 채널에서 다른 공고가 나옴)."""
    d = date(2026, 12, 17)
    for q in ("참가할 만한 거 추천해줘", "참가할 만한 공모전 추천", "들어갈만한 공모전 있어?"):
        t = cq.analyze(q, d).topic
        assert cq.is_broad(t), (q, t)
    assert cq.analyze("괜찮은 영상 공모전 추천해줘", d).topic == "영상"
    assert cq.analyze("해커톤 참가할 만한 거", d).topic == "해커톤"


def test_same_contest_posted_twice_on_linkareer_is_recognized():
    from src.contest.render import drop_same_contests, same_contest
    d = date(2027, 1, 7)
    assert same_contest("AI Co-Scientist Challenge Korea 2027 (AI 연구동료 경진대회)", d, "AI Co-Scientist Challenge Korea 2027 대회", d)
    assert same_contest("[과기정통부] AI 해커톤 2027 (~1/7)", d, "AI 해커톤 2027", d)
    assert not same_contest("AI Co-Scientist Challenge Korea 2027 대회", d, "AI Co-Scientist Challenge Korea 2027 대회", date(2027, 1, 8))  # 마감일이 다르면 다른 대회
    assert not same_contest("2027 AI 공모전 1차", d, "2027 AI 공모전 2차", d)                    # 숫자만 다르면 다른 회차
    assert not same_contest("AI 서비스 기획 공모전", d, "AI 영상 콘텐츠 공모전", d)
    assert not same_contest("공모전", None, "공모전", None)                                     # 마감일을 모르면 단정하지 않음
    items = [{"title": "AI 해커톤 2027", "deadline": d}, {"title": "AI 해커톤 2027 본선", "deadline": d}, {"title": "영상 공모전", "deadline": d}]
    assert [i["title"] for i in drop_same_contests(items)] == ["AI 해커톤 2027", "영상 공모전"]
