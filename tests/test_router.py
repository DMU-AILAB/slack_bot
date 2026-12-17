from src import router


def test_explicit_channel_forms():
    assert router.parse("#2-공모전 이번 주 마감").channel == "contest"
    assert router.parse("<#C123ABC|인공지능-소식> 이슈 3가지").channel == "news"
    assert router.parse("#코딩테스트 오늘 문제").question == "오늘 문제"


def test_unsupported_channel():
    p = router.parse("#general 공지 알려줘")
    assert p.channel is None and p.unsupported == "general"


def test_keyword_inference_single_channel():
    assert router.parse("의학 데이터분석 공모전 나가고 싶은데 모집중인 것 있어?").channel == "contest"
    assert router.parse("RAG 관련 최근 소식").channel == "news"



def test_coding_questions_get_retired_notice():
    """코딩테스트 채널은 지원하지 않음: 코딩 질문은 다른 채널로 보내지 않고 지원 채널 안내만 한다."""
    for q in ("181936번 풀이", "답은 말고 힌트만 줘", "오늘의 문제 알려줘", "#코딩테스트-6기 문제", "프로그래머스 문제 추천"):
        p = router.parse(q)
        assert p.retired and p.channel is None, q
    assert not router.parse("공모전 힌트").retired                      # 다른 채널 키워드가 있으면 그 채널로
    assert router.retired_text().startswith("코딩테스트 문제는 학기 중 평일 09:00에 `#코딩테스트-N기` 채널") and "답하지 않고" in router.retired_text() and "더 이상" not in router.retired_text()


def test_ambiguous_asks_back():
    p = router.parse("오늘 올라온 거 알려줘")
    assert p.channel is None and len(p.candidates) == 2
    p2 = router.parse("공모전 소식 알려줘")   # 공모전 + 소식
    assert p2.channel is None and set(p2.candidates) == {"contest", "news"}


def test_choice_from_reply():
    assert router.choice_from_reply("2", []) == "news" and router.choice_from_reply("3", []) is None
    assert router.choice_from_reply("공모전", []) == "contest"
    assert router.choice_from_reply("#인공지능-소식", []) == "news"
    assert router.choice_from_reply("글쎄", []) is None


def test_weak_keywords_alone_do_not_decide_channel():
    for q in ("프로그램 참가 신청 방법 알려줘", "발표 자료 만드는 법 알려줘", "신제품 출시 일정"):
        p = router.parse(q)
        assert p.channel is None and p.candidates and len(p.candidates) < 2
    assert router.parse("공모전 참가 자격 알려줘").channel == "contest"
    assert router.parse("AI 소식 중 오픈AI 발표 내용").channel == "news"
