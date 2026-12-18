from datetime import date

import numpy as np

from src.news import cluster as cl
from src.news.window import analyze, parse_count, parse_window

TODAY = date(2026, 11, 21)  # 토요일


def test_window_parsing():
    assert parse_window("최근 3일 소식", TODAY)[:2] == (date(2026, 11, 19), TODAY)
    assert parse_window("이번 주 이슈", TODAY)[0] == date(2026, 11, 16)
    assert parse_window("지난주 소식", TODAY)[:2] == (date(2026, 11, 9), date(2026, 11, 15))
    assert parse_window("어제 소식 요약해줘", TODAY)[:2] == (date(2026, 11, 20), date(2026, 11, 20))
    assert parse_window("최근 이슈", TODAY)[0] == date(2026, 11, 15)      # 기본 7일


def test_count_parsing_and_cap():
    assert parse_count("이슈 3가지") == 3 and parse_count("이슈 5개") == 5
    assert parse_count("세 가지만") == 3 and parse_count("두 개") == 2
    assert parse_count("이슈 9가지") == 5 and parse_count("이슈 정리") == 3


def test_query_kind():
    assert analyze("최근 가장 중요한 이슈 3가지만 정리해줘", TODAY).kind == "issues"
    assert analyze("어제 소식 요약해줘", TODAY).kind == "issues"
    q = analyze("RAG 관련 최근 소식", TODAY)
    assert q.kind == "topic" and "RAG" in q.topic
    assert analyze("OpenAI 동향", TODAY).kind == "topic"


def test_ranking_is_outlets_then_articles_then_newest_same_as_the_digest():
    """질문 답도 정기 게시와 같은 순위: 함께 다룬 매체 수 → 기사 수 → 최신. GeekNews 글이 많아도 한 매체면 뒤로."""
    emb = np.array([[1, 0, 0], [0.98, 0.05, 0], [0.97, 0.04, 0.02],      # A: GeekNews 3건(한 매체)
                    [0, 1, 0], [0.02, 0.99, 0],                           # B: 두 매체 2건
                    [0, 0, 1]], dtype=float)                              # C: 1건(가장 최신)
    metas = [{"source_name": "GeekNews", "published_epoch": 10}, {"source_name": "GeekNews", "published_epoch": 11},
             {"source_name": "GeekNews", "published_epoch": 12}, {"source_name": "AI TIMES", "published_epoch": 5},
             {"source_name": "인공지능신문", "published_epoch": 6}, {"source_name": "AI TIMES", "published_epoch": 99}]
    top = cl.ranked_events(metas, emb)
    assert [(c.n_sources, c.n_articles) for c in top] == [(2, 2), (1, 3), (1, 1)]
    assert top[0].central and set(top[0].central) == {3, 4}                # 대표 기사·링크는 중심에 가까운 순


def test_single_doc_and_representatives():
    assert cl.cluster_embeddings(np.array([[1.0, 0.0]])) == [0]
    metas = [{"source_name": "A", "published_epoch": 5}, {"source_name": "A", "published_epoch": 9},
             {"source_name": "B", "published_epoch": 1}]
    c = cl.Cluster([0, 1, 2], 3, 2, 9)
    picked = cl.pick_representatives(c, metas, 2)
    assert {metas[i]["source_name"] for i in picked} == {"A", "B"}   # 서로 다른 매체 우선


def test_non_news_columns_are_recognized_by_title():
    from src.rag.indexer import is_news_title
    assert not is_news_title("[AI카툰] Bob, Senior IT guy - 밥, 휴먼러닝하기")
    assert not is_news_title("[AI리더의 서가] 에이전틱 코딩 완성의 기술")
    assert not is_news_title("[내면 지도 그리기] 44 Inner Mapping")
    assert is_news_title("[게시판] KT, 육군교육사령부와 AI 기반 지휘통제체계 고도화 등 단신")     # 단신 모음은 뉴스로 둔다
    assert is_news_title("[11월23일] 'GPT-6'가 로봇의 두뇌까지 맡기 시작했다는 것의 의미") and is_news_title("")


def test_topic_answer_is_assembled_by_code_without_the_model(monkeypatch):
    """주제 검색은 근거 기사를 그대로 늘어놓는다 — 모델을 부르면 실패하도록 막아 두고, 번호가 어긋날 여지가 없음을 확인."""
    from types import SimpleNamespace as NS
    from src import llm
    from src.news import flow
    from src.news.window import NewsQuery

    def doc(i, title, summary, src="AI TIMES"):
        return NS(metadata={"title": title, "url": f"https://x/{i}", "source_name": src, "date": "2026-12-01", "summary": summary})
    hits = [(doc(1, "로봇 수출 제한", "중국이 군사 활용 가능한 *로봇* 수출을 제한했다. 핵심 기술도 통제한다."), 0.30),
            (doc(2, "[AI카툰] 로봇 만평", "만평"), 0.31), (doc(3, "먼 기사", "관련 없음"), 0.9)]
    store = NS(similarity_search_with_score=lambda *a, **k: hits)
    monkeypatch.setattr(flow, "get_store", lambda name: store)
    monkeypatch.setattr(flow, "_footer", lambda nq, lib=None: "_푸터_")
    monkeypatch.setattr(llm, "generate", lambda *a, **k: (_ for _ in ()).throw(AssertionError("모델을 부르면 안 된다")))
    from datetime import datetime
    from src.common.text import KST
    nq = NewsQuery(kind="topic", since=datetime(2026, 11, 30, tzinfo=KST), until=datetime(2026, 12, 6, tzinfo=KST), label="최근 7일", top_n=3, topic="로봇", raw="로봇 소식")
    text, shown = flow.answer_topic(nq)
    assert "관련 소식 1건" in text and "<https://x/1|로봇 수출 제한>" in text and "12/01" in text
    assert "중국이 군사 활용 가능한 로봇 수출을 제한했다." in text and "*로봇*" not in text      # 원문 첫 문장, 마크다운 기호 제거
    assert "만평" not in text and "먼 기사" not in text and [s["url"] for s in shown] == ["https://x/1"]


def test_year_and_last_month_are_windows_not_topics():
    today = date(2026, 12, 6)
    q = analyze("작년 AI 소식 알려줘", today)
    assert q.label == "작년" and q.kind == "issues" and q.since.date() == date(2025, 1, 1) and q.until.date() == date(2025, 12, 31)
    q = analyze("지난달 소식 알려줘", today)
    assert (q.since.date(), q.until.date(), q.kind) == (date(2026, 11, 1), date(2026, 11, 30), "issues")
    q = analyze("올해 엔비디아 소식", today)
    assert q.kind == "topic" and q.topic == "엔비디아" and q.since.date() == date(2026, 1, 1)


def test_window_before_collection_gets_a_notice_instead_of_unrelated_articles(monkeypatch):
    from src.news import flow
    monkeypatch.setattr(flow, "library_info", lambda *a: flow.NS(first=1_774_000_000, last_by_source={}, last=0))       # 2026-03 무렵부터 수집
    monkeypatch.setattr(flow, "_footer", lambda nq, lib=None: "_푸터_")
    text, shown = flow.answer("작년 AI 소식 알려줘", date(2026, 12, 6))
    assert "작년 기사는 자료에 없습니다" in text and "부터입니다" in text and shown == []


def test_topic_keeps_names_intact():
    """'오픈AI'의 AI, '제미나이'의 이, '인공지능신문'의 인공지능을 조사·일반어로 오인해 이름을 자르면 엉뚱한 기사를 찾는다."""
    from src.news.window import extract_topic
    assert extract_topic("오픈AI 소식 알려줘") == "오픈AI" and extract_topic("구글 제미나이 소식") == "구글 제미나이"
    assert extract_topic("AI 뉴스 알려줘") == "" and extract_topic("OpenAI 소식 정리해줘") == "OpenAI"
    assert extract_topic("오늘의 AI 뉴스 3줄 요약") == "" and extract_topic("소식 알려줘 ㅋㅋ") == ""         # 홀로 남은 조사·자모·'3줄'은 주제가 아니다
    assert extract_topic("기사 링크만 줘") == "" and extract_topic("가장 중요한 이슈 하나") == ""


def test_week_month_and_count_words():
    from src.news.window import parse_count
    q = analyze("최근 2주 소식", TODAY)
    assert q.label == "최근 2주" and (TODAY - q.since.date()).days == 13 and q.kind == "issues"
    assert analyze("최근 한 달 소식", TODAY).label == "최근 1개월" and analyze("일주일 소식", TODAY).label == "최근 7일"
    assert parse_count("가장 중요한 이슈 하나") == 1 and parse_count("이슈 3가지") == 3 and parse_count("이슈 정리") == 3


def test_source_name_is_a_filter_not_a_topic():
    from src.news.window import detect_source
    for q, src in (("AI 타임스 기사", "AI TIMES"), ("긱뉴스 글 알려줘", "GeekNews"), ("GeekNews 에이전트 소식", "GeekNews"), ("인공지능신문 기사 최근 3개", "인공지능신문")):
        n = analyze(q, TODAY)
        assert detect_source(q) == src and n.source == src and n.kind == "topic", q
    n = analyze("긱뉴스 에이전트 소식", TODAY)
    assert n.topic == "에이전트" and n.source == "GeekNews"
    assert detect_source("엔비디아 소식") == ""


def test_issue_answers_are_reused_until_the_data_refreshes(monkeypatch):
    from datetime import datetime
    from src.news import flow
    flow._ISSUE_CACHE.clear()
    calls = []
    monkeypatch.setattr(flow, "_compute_issues", lambda nq, lib=None: (calls.append(1) or ("답", [{"id": "u", "title": "t", "url": "u"}])))
    refreshed = [datetime(2026, 12, 7, 9, 0)]
    monkeypatch.setattr(flow.state, "last_refresh", lambda name: refreshed[0])
    nq = analyze("이번 주 중요한 이슈 3가지", TODAY)
    assert flow.answer_issues(nq)[0] == "답" and flow.answer_issues(nq)[0] == "답" and len(calls) == 1      # 두 번째는 모델을 부르지 않는다
    refreshed[0] = datetime(2026, 12, 7, 9, 30)                                                              # 자료가 갱신되면 다시 만든다
    flow.answer_issues(nq)
    assert len(calls) == 2
    flow._ISSUE_CACHE.clear()


def test_topic_match_needs_the_word_in_the_article_when_the_meaning_is_only_loosely_close(monkeypatch):
    from src import config
    from src.news import flow
    for k, v in (("NEWS_TOPIC_MAX_DISTANCE", 0.56), ("NEWS_TOPIC_STRICT", 0.47), ("NEWS_TOPIC_LOOSE", 0.64)):
        monkeypatch.setattr(config, k, v)
    art = {"title": "EU, 클라우드에 빅테크 규제 적용 추진", "summary": "유럽연합이 규제를 확대한다"}
    assert flow._topic_match("엔비디아", art, 0.40)                       # 가까우면 낱말이 없어도 의미로 인정
    assert flow._topic_match("규제", art, 0.58)                           # 멀어도(추상적인 짧은 낱말) 기사에 낱말이 있으면 인정
    assert not flow._topic_match("비트코인", {"title": "다른 글", "summary": "무관"}, 0.54)    # 애매한 거리에 낱말도 없으면 탈락
    assert not flow._topic_match("규제", art, 0.70)                       # 아무리 낱말이 있어도 너무 멀면 탈락
    assert not flow._topic_match("규제", {"title": "[AI카툰] 규제 만평", "summary": ""}, 0.30)      # 고정 코너는 제외


def test_cluster_title_falls_back_to_a_concrete_article_headline():
    from src.news.summary import grounded_title, short_headline
    items = [{"title": "젠슨 황, 청문회서 여야 집중 추궁...\"수출 관리 문제\"", "excerpt": ""}, {"title": "트럼프, 초당적 추궁에도 젠슨 황 지지", "excerpt": ""}]
    assert grounded_title("젠슨 황 추궁과 지지", items) == "젠슨 황 추궁과 지지"                    # 기사들이 함께 다루는 이름('젠슨 황')이 있으면 모델 제목을 쓴다
    assert grounded_title("AI 기술 통제 및 중요성", items) == "젠슨 황, 청문회서 여야 집중 추궁"       # 뭉뚱그린 제목은 대표 기사 제목으로
    assert short_headline("가" * 10 + " " + "나" * 60).endswith("…") and len(short_headline("가" * 10 + " " + "나" * 60)) <= 47
    assert short_headline("짧은 제목...뒤의 부연") == "짧은 제목"


def test_summary_not_backed_by_the_articles_is_replaced_with_the_articles_own_sentence():
    from src.news.summary import grounded_summary, summary_support
    items = [{"title": "젠슨 황, 청문회서 여야 집중 추궁", "excerpt": "엔비디아 CEO가 미국 상원 청문회에서 수출 관리 문제로 추궁을 받았다. 이어서 다른 내용."},
             {"title": "트럼프, 초당적 추궁에도 젠슨 황 지지", "excerpt": ""}]
    good = "젠슨 황 엔비디아 CEO가 상원 청문회에서 수출 관리 문제로 추궁을 받았습니다."
    bad = "젠슨 황 CEO가 중국 정보기관과의 연계 의혹으로 형사 처벌 가능성이 제기되었습니다."
    assert summary_support(good, items) >= 0.7 and grounded_summary(good, items) == good
    assert summary_support(bad, items) < 0.7
    assert grounded_summary(bad, items).startswith("엔비디아 CEO가 미국 상원 청문회에서")                   # 기사 설명의 첫 문장으로 대체
    no_excerpt = [{"title": "젠슨 황, 청문회서 여야 집중 추궁...\"수출 관리\"", "excerpt": ""}]
    assert grounded_summary(bad, no_excerpt) == "젠슨 황, 청문회서 여야 집중 추궁"                          # 설명도 없으면 기사 제목


def test_summary_is_capped_to_two_sentences_and_about_180_chars():
    from src.news.summary import cap_summary
    three = "오픈AI가 미공개 모델로 난제를 반증했다고 주장했다. 네이처는 이를 손꼽히는 성과로 꼽았다. 증명이 확인되면 120년 만의 일이다."
    assert cap_summary(three) == "오픈AI가 미공개 모델로 난제를 반증했다고 주장했다. 네이처는 이를 손꼽히는 성과로 꼽았다."
    short = "한 문장입니다."
    assert cap_summary(short) == short
    long_one = "가나라 " * 80
    out = cap_summary(long_one)
    assert len(out) <= 181 and out.endswith("…")



def test_issue_link_is_the_newest_press_article_and_never_geeknews():
    from src.news.flow import newest_press_article
    metas = [{"source_name": "AI TIMES", "url": "https://x/a1", "published_epoch": 100},
             {"source_name": "인공지능신문", "url": "https://x/k1", "published_epoch": 300},
             {"source_name": "GeekNews", "url": "https://x/g1", "published_epoch": 900},
             {"source_name": "AI TIMES", "url": "https://x/a2", "published_epoch": 200}]
    assert newest_press_article([0, 1, 2, 3], metas)["url"] == "https://x/k1"        # 가장 최신 언론 기사(GeekNews가 더 최신이어도 제외)
    assert newest_press_article([2], metas) is None                                    # GeekNews 글뿐이면 링크 없음


def test_fallback_uses_a_complete_first_sentence_never_a_cut_with_ellipsis():
    from src.news.summary import first_sentence, grounded_summary
    assert first_sentence("오픈AI가 새 모델을 공개했다. 두 번째 문장.") == "오픈AI가 새 모델을 공개했다."
    assert first_sentence("문장 끝이 없는 긱뉴스식 설명 " * 20) == ""                       # 완결된 문장이 없으면 쓰지 않는다
    assert first_sentence("가" * 200 + ".") == ""                                          # 너무 길면 쓰지 않는다
    items = [{"title": "젠슨 황, 청문회서 여야 집중 추궁...\"수출 관리\"", "source_name": "GeekNews", "excerpt": "끝맺지 않은 설명 " * 30}]
    out = grounded_summary("전혀 관계없는 낱말들로 지어낸 문장입니다", items)
    assert out == "젠슨 황, 청문회서 여야 집중 추궁" and not out.endswith(("…", "..."))       # 문장이 없으면 기사 제목


def test_cut_headline_has_no_dangling_open_quote():
    from src.news.summary import short_headline
    for t in ("유럽중앙은행 부이치치 부총재, “AI 기술 주권 확보와 신속한 도입 병행해야”...누가 통제하는가",
              "부총재, “AI 기술 주권 확보와 신속한 도입 병행해야…누가"):
        h = short_headline(t)
        assert h.count("“") == h.count("”") and "AI 기술 주권 확보와 신속한 도입 병행해야" in h          # 열린 채 끝나는 따옴표가 없다


def test_model_title_with_a_made_up_word_is_replaced_by_the_headline():
    from src.news.summary import grounded_title
    items = [{"title": "오픈AI, 연환산 매출 500억달러서 두달째 정체...전망치 하회", "excerpt": "오픈AI의 매출이 정체됐다. 투자 유치 목표를 낮췄다."},
             {"title": "오픈AI 매출 부진에 글로벌 AI주 급락", "excerpt": "투자 심리가 위축됐다."}]
    assert grounded_title("오픈AI 매출 정체, 투자 심기찬감", items) == "오픈AI, 연환산 매출 500억달러서 두달째 정체"      # 기사에 없는 낱말 → 기사 제목
    assert grounded_title("오픈AI 매출 정체", items) == "오픈AI 매출 정체"                                         # 모두 기사에 있는 낱말이면 그대로


def test_headline_with_an_unpaired_single_quote_from_the_source_is_cleaned():
    from src.news.summary import short_headline
    assert short_headline("AI 브라우저' 어사이드, 80억 시드 투자 유치...YC 후속 투자") == "AI 브라우저 어사이드, 80억 시드 투자 유치"
    h = short_headline("'큐원4' 공개...노트북서 구동")
    assert h.count("'") % 2 == 0 and "큐원4" in h and "공개" in h                                          # 어느 경우든 짝 없는 따옴표가 남지 않는다


def test_summary_endings_are_turned_into_plain_news_style():
    from src.news.summary import plain_tone
    assert plain_tone("MS가 모델을 출시했습니다.") == "MS가 모델을 출시했다."
    assert plain_tone("목표를 낮춥니다. 지원하고 있습니다.") == "목표를 낮춘다. 지원하고 있다."
    assert plain_tone("집중한다는 내용입니다.") == "집중한다는 내용이다." and plain_tone("변화가 예상됩니다") == "변화가 예상된다"
    assert plain_tone("이미 공개했다. 아니다.") == "이미 공개했다. 아니다."                                   # 한다체는 그대로


def test_cap_does_not_cut_inside_a_sentence_at_a_word_ending_in_da():
    from src.news.summary import cap_summary
    t = "MS가 1시간 분량의 음성을 6초 미만에 받아쓰는 모델을 공개했다. 기존 모델보다 단어 오류율이 줄었다."
    assert cap_summary(t) == t                                                       # '모델보다'의 '다'는 문장 끝이 아니다
    long2 = "MS가 1시간 분량의 음성을 6초 미만에 받아쓰는 AI 모델을 공개했다. " + "기존 모델보다 " + "오류율이 크게 줄었고 " * 12 + "속도도 빨라졌다."
    assert cap_summary(long2) == "MS가 1시간 분량의 음성을 6초 미만에 받아쓰는 AI 모델을 공개했다."   # 길면 두 번째 문장을 통째로 뺀다


def test_typo_detector_finds_model_typos_but_not_normal_mixed_writing():
    from src.news.summary import find_typos
    items = [{"title": "미스트랄, 자동차 충돌 예측 AI '크래스트랄' 공개", "excerpt": "Mistral AI가 Crashtral을 공개했다. OpenAI가 GPU를 샀다."}]
    assert find_typos("미스트ral AI가 모델을 공개했다.", items) == ["미스트ral"]                          # 한글 뒤에 영어 소문자
    assert find_typos("미스트랄이 新的 모델을 공개했다.", items) == ["新的"]                               # 기사에 없는 한자
    assert find_typos("깨진 글자�가 있다.", items) == ["�"]
    assert find_typos("OpenAI가 GPU를 샀고 Mistral AI가 Crashtral을 공개했다.", items) == []              # 영어 뒤 조사는 정상


def test_summary_with_a_typo_is_retried_and_the_clean_one_is_used(monkeypatch):
    from src import llm
    from src.news import summary as sm
    items = [{"title": "미스트랄, 자동차 충돌 예측 AI '크래스트랄' 공개", "source_name": "AI TIMES", "published_epoch": 1,
              "excerpt": "미스트랄 AI가 자동차 충돌 시 차량 구조 변형을 수초 만에 예측하는 모델 크래스트랄을 공개했다."}]
    outs = iter(["제목: 미스트랄 크래스트랄 공개\n요약: 미스트ral AI가 차량 구조 변형을 예측하는 모델 크래스트랄을 공개했다.",
                 "제목: 미스트랄 크래스트랄 공개\n요약: 미스트랄 AI가 차량 구조 변형을 예측하는 모델 크래스트랄을 공개했다."])
    calls = []
    monkeypatch.setattr(llm, "generate", lambda *a, **k: calls.append(1) or next(outs))
    _, summary = sm.summarize_cluster(items)
    assert len(calls) == 2 and "미스트ral" not in summary and summary.startswith("미스트랄 AI가")         # 다시 요약한 깨끗한 문장


def test_summary_still_typo_after_retry_falls_back_to_the_article_sentence(monkeypatch):
    from src import llm
    from src.news import summary as sm
    items = [{"title": "미스트랄, 자동차 충돌 예측 AI '크래스트랄' 공개", "source_name": "AI TIMES", "published_epoch": 1,
              "excerpt": "미스트랄 AI가 자동차 충돌 시 차량 구조 변형을 수초 만에 예측하는 모델 크래스트랄을 공개했다. 다음 문장."}]
    monkeypatch.setattr(llm, "generate", lambda *a, **k: "제목: 크래스트랄 공개\n요약: 미스트ral AI가 크래스트랄을 공개했다.")
    _, summary = sm.summarize_cluster(items)
    assert summary == "미스트랄 AI가 자동차 충돌 시 차량 구조 변형을 수초 만에 예측하는 모델 크래스트랄을 공개했다."     # 기사의 완결된 첫 문장


def test_brief_cuts_only_at_sentence_punctuation_and_clip_at_word_boundary():
    from src.common.text import brief, clip
    assert brief("기존 모델보다 오류율이 줄었다. 다음 문장.", 110) == "기존 모델보다 오류율이 줄었다."
    assert brief("가" * 50 + " " + "나" * 80, 110) == "가" * 50 + "…"
    assert brief("과학기술정보통신부 / 한국지능정보사회진흥원", 30, clauses=True) == "과학기술정보통신부"
    assert clip("A & B 공모전 (대학생 부문) 안내", 16) == "A & B 공모전…" and clip("짧다", 10) == "짧다"


def test_model_title_with_a_typo_is_replaced_by_the_article_title():
    from src.news.summary import grounded_title
    items = [{"title": "미스트랄, 충돌 예측 모델 크래스트랄 공개", "excerpt": ""}, {"title": "미스트랄 크래스트랄 출시", "excerpt": ""}]
    assert grounded_title("미스트ral 크래스트랄 공개", items) == "미스트랄, 충돌 예측 모델 크래스트랄 공개"
    assert grounded_title("미스트랄 크래스트랄 공개", items) == "미스트랄 크래스트랄 공개"


def test_model_failure_falls_back_to_a_clean_article_sentence(monkeypatch):
    from src import llm
    from src.news import summary as sm
    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(llm, "generate", boom)
    items = [{"title": "MS, 음성 모델 공개...6초 만에 받아쓰기", "source_name": "AI TIMES", "published_epoch": 1,
              "excerpt": "MS가 1시간 음성을 6초 만에 받아쓰는 모델을 공개했습니다. 기존 모델보다 정확하다."}]
    assert sm.summarize_cluster(items) == ("MS, 음성 모델 공개", "MS가 1시간 음성을 6초 만에 받아쓰는 모델을 공개했다.")


def test_one_answer_reads_the_whole_article_store_only_once(monkeypatch):
    from datetime import date
    from src.news import flow
    full_reads = []

    class Store:
        def get(self, where=None, include=None):
            if where is not None:
                return {"metadatas": [], "embeddings": []}             # 기간 조건 검색: 해당 기간 기사 없음
            full_reads.append(1)                                       # 조건 없이 전체를 읽은 횟수
            return {"metadatas": [{"source_name": "AI TIMES", "published_epoch": 1_796_000_000 + k, "title": "t", "url": f"u{k}"} for k in range(6)],
                    "embeddings": None}

        def similarity_search_with_score(self, *a, **k):
            return []
    monkeypatch.setattr(flow, "get_store", lambda name: Store())
    flow.answer("양자컴퓨터 관련 소식", date(2026, 12, 7))                     # 결과 없음 → 안내 + 꼬리말
    flow.answer("오늘 이슈", date(2026, 12, 7))                               # 기간 내 기사 없음 → 최근 기사 날짜 안내 + 꼬리말
    assert len(full_reads) == 2                                            # 질문마다 한 번


def test_footer_counts_outlets_and_names_only_the_ones_that_stopped(monkeypatch):
    """매체가 11곳이라 전부 나열하지 않고, 마지막 기사가 STALE_DAYS일보다 오래된(수집이 멈춘 듯한) 매체만 적는다."""
    from datetime import datetime
    from src.common.text import KST
    from src.news import flow
    from src.news.window import analyze
    monkeypatch.setattr(flow.state, "last_refresh", lambda ch: None)
    day = lambda d: int(datetime(2026, 12, d, 12, tzinfo=KST).timestamp())
    lib = flow.NS(first=0, last=day(7), last_by_source={"AI TIMES": day(7), "테크42": day(4), "데이터넷": day(1)})   # 테크42는 주말 쉼(3일), 데이터넷은 6일 끊김
    f = flow._footer(analyze("이번 주 소식", datetime(2026, 12, 7).date()), lib)
    assert "매체 3곳" in f and "데이터넷(12/01까지)" in f and "테크42" not in f and "AI TIMES" not in f


def test_byline_is_removed_from_article_description_but_tags_stay():
    from src.news.summary import strip_byline
    assert strip_byline("[디지털투데이 홍진주 기자] 미국 상원이 추궁한다.") == "미국 상원이 추궁한다."
    assert strip_byline("(서울=연합뉴스) 홍길동 기자 = 오픈AI가 발표했다.") == "오픈AI가 발표했다."
    assert strip_byline("[단독] 오픈AI 새 모델") == "[단독] 오픈AI 새 모델"                  # 기사 성격 표기는 남김


def test_glued_sentences_from_feed_descriptions_are_split():
    """일부 매체 설명은 '밝혔다.양사는'처럼 마침표 뒤에 띄어쓰기가 없어 요약이 세 문장 넘게 이어 붙은 채 '…'로 잘렸다."""
    from src.news.summary import cap_summary, first_sentence, space_sentences
    t = "SK네트웍스서비스는 시선AI와 제휴를 체결했다고 7일 밝혔다.양사 협력은 AX 컨설팅을 아우른다.양사는 이번 협력을 바탕으로"
    assert cap_summary(t) == "SK네트웍스서비스는 시선AI와 제휴를 체결했다고 7일 밝혔다. 양사 협력은 AX 컨설팅을 아우른다."
    assert first_sentence(space_sentences(t)) == "SK네트웍스서비스는 시선AI와 제휴를 체결했다고 7일 밝혔다."
    assert space_sentences("버전 3.5와 U.S. 시장") == "버전 3.5와 U.S. 시장"           # 숫자·영문 약어는 그대로


def test_second_sentence_that_adds_interpretation_is_dropped():
    """전체 요약은 근거 비율을 넘어도 둘째 문장만 기사에 없는 해석이면 뺀다(12/07 사흘치 qwen3 출력)."""
    from src.news.summary import grounded_summary
    items = [{"title": "오픈AI·앤트로픽, 암호화 취약점 인정", "source_name": "AI TIMES",
              "excerpt": "오픈AI와 앤트로픽이 미공개 AI 모델을 테스트하는 과정에서 인터넷 암호화 체계의 취약점을 각각 발견했다."}]
    s1 = "오픈AI와 앤트로픽이 미공개 AI 모델 테스트 과정에서 인터넷 암호화 체계의 취약점을 각각 발견했다."
    assert grounded_summary(s1 + " 대중의 불안을 진화했다.", items) == s1                     # 전체는 통과(0.8대), 둘째 문장만 근거 없음
    assert grounded_summary(s1 + " 취약점은 인터넷 암호화 체계에서 발견했다.", items).count(".") == 2       # 뒷받침되는 둘째 문장은 둔다


def test_cluster_summary_is_reused_for_the_same_articles_and_failures_are_not_saved(monkeypatch):
    """매시간 색인을 갱신해도 기사 묶음이 그대로인 이슈는 모델을 다시 부르지 않는다. 모델 실패로 만든 대체 문장은 저장하지 않는다."""
    from src import llm
    from src.news import summary as sm
    items = [{"title": "MS, 음성 모델 공개", "source_name": "AI TIMES", "published_epoch": 1,
              "excerpt": "MS가 1시간 음성을 6초 만에 받아쓰는 모델을 공개했다."}]
    calls = []

    def boom(*a, **k):
        calls.append("x")
        raise RuntimeError("x")
    monkeypatch.setattr(llm, "generate", boom)
    sm.summarize_cluster(items)
    monkeypatch.setattr(llm, "generate", lambda *a, **k: calls.append(1) or "제목: MS 음성 모델 공개\n요약: MS가 1시간 음성을 6초 만에 받아쓰는 모델을 공개했다.")
    first = sm.summarize_cluster(items)                              # 실패는 저장되지 않았으므로 다시 부른다
    again = sm.summarize_cluster(items)
    assert first == again and calls == ["x", 1]                      # 두 번째 성공 호출은 저장분
    other = [dict(items[0], excerpt="MS가 새 음성 모델을 공개했다. 받아쓰기가 빨라졌다.")]
    sm.summarize_cluster(other)
    assert len(calls) > 2                                            # 발췌가 바뀌면(새 기사 등) 다시 요약


def test_issue_answer_layout_title_summary_then_counts(monkeypatch):
    """이슈 답: 제목 / 요약 / '기사 N건 · 매체 M곳' + 링크를 줄을 나눠(매체 수는 묶음 전체 기준)."""
    from src.news import flow as nf, summary as nsm
    from src.news.cluster import Cluster
    monkeypatch.setattr(nsm, "summarize_cluster", lambda items: ("제목", "요약 문장이다."))
    metas = [{"title": f"기사 {i} 제목", "url": f"https://ex.com/{i}", "source_name": s, "summary": "설명.",
              "published_epoch": 1797400000 + i} for i, s in enumerate(["IT조선", "데이터넷", "테크42", "디지털투데이"])]
    c = Cluster(members=[0, 1, 2, 3], n_articles=4, n_sources=4, newest_epoch=1797400003, central=[0, 1, 2])
    block = nf.render_issues([c], metas)[0][0]
    lines = block.split("\n")
    assert lines[0] == "1. *제목*" and lines[1].strip() == "요약 문장이다." and lines[2].strip().startswith("_기사 4건 · 매체 4곳_ · <https://ex.com/")


def test_article_excerpt_cache_does_not_mix_urls_with_the_same_ending(tmp_data, monkeypatch):
    from src.news import flow
    from src.sources import web
    tail = "/news/articleView.html?idxno=" + "1" * 80
    pages = {"https://a.example" + tail: "<article><p>" + "가" * 40 + "</p></article>",
             "https://b.example" + tail: "<article><p>" + "나" * 40 + "</p></article>"}
    monkeypatch.setattr(web, "fetch_html", lambda url: pages[url])
    a, b = (flow.article_excerpt(u) for u in pages)
    assert a.startswith("가") and b.startswith("나")


def test_name_typo_in_summary_is_restored_from_the_title():
    """12/16 정기 게시: 제목은 '퀀텀에이아이'인데 요약은 '퀴텀에이아이'. 한 글자 틀린 고유명사는 기사 표기로 되돌린다."""
    from src.news import summary as sm
    items = [{"title": "퀀텀에이아이, 신한라이프 'AI 개발 에이전트' 구축 사업 착수", "url": "u", "source_name": "디지털투데이",
              "excerpt": "퀀텀에이아이는 신한라이프의 AX 기반 지능형 개발 에이전트 구축 사업에 착수했다고 15일 밝혔다."}]
    out = sm.grounded_summary("퀴텀에이아이는 신한라이프의 지능형 개발 에이전트 구축 사업에 착수했다.", items)
    assert "퀀텀에이아이는" in out and "퀴텀" not in out
    assert sm.fix_name_typos("신한라이프가 착수했다고 밝혔다.", items) == "신한라이프가 착수했다고 밝혔다."    # 맞는 말은 그대로
    assert sm.fix_name_typos("발표한다고", [{"title": "구글 발표했다고", "excerpt": ""}]) == "발표한다고"         # 활용형은 기준이 아님


def test_summary_is_reused_when_the_same_articles_are_regrouped(monkeypatch):
    """기간이 다른 질문·다시 묶은 이슈·정기 게시처럼 대표 기사가 조금 달라도 두 건 이상 겹치면 모델을 다시 부르지 않는다."""
    from src import llm
    from src.news import summary as sm

    def art(n, src):
        return {"title": f"오픈AI, 새 추론 모델 공개 {n}", "url": f"https://news.example/{n}", "source_name": src,
                "published_epoch": n, "excerpt": "오픈AI가 새 추론 모델을 공개했다."}
    calls = []
    monkeypatch.setattr(llm, "generate", lambda *a, **k: calls.append(1) or "제목: 오픈AI 새 추론 모델 공개\n요약: 오픈AI가 새 추론 모델을 공개했다.")
    first = sm.summarize_cluster([art(1, "A"), art(2, "B"), art(3, "C")])
    assert len(calls) == 1
    again = sm.summarize_cluster([art(2, "B"), art(3, "C"), art(4, "D")])          # 두 건 겹침: 같은 사건
    assert again == first and len(calls) == 1
    sm.summarize_cluster([art(3, "C"), art(5, "E"), art(6, "F")])                    # 한 건만 겹치면 다른 묶음일 수 있으니 새로 요약
    assert len(calls) == 2
    assert sm.summarize_cluster([art(1, "A")]) == first and len(calls) == 2          # 기사 하나짜리는 그 기사가 든 묶음의 요약


def test_question_waits_for_the_same_issue_answer_being_prepared(monkeypatch):
    """미리 만들기가 같은 답을 만드는 중에 질문이 오면 따로 만들지 않고 그 결과를 쓴다(모델을 나눠 써 둘 다 느려지던 문제)."""
    import threading
    import time as _t
    from datetime import datetime
    from src.news import flow
    flow._ISSUE_CACHE.clear()
    calls, started = [], threading.Event()

    def slow(nq, lib=None):
        calls.append(1)
        started.set()
        _t.sleep(0.3)
        return "답", [{"id": "u", "title": "t", "url": "u"}]
    monkeypatch.setattr(flow, "_compute_issues", slow)
    monkeypatch.setattr(flow.state, "last_refresh", lambda name: datetime(2026, 12, 7, 9, 0))
    nq = analyze("이번 주 중요한 이슈 3가지", TODAY)
    warm = threading.Thread(target=flow.answer_issues, args=(nq,))
    warm.start()
    started.wait(2)
    assert flow.answer_issues(nq)[0] == "답"
    warm.join()
    assert len(calls) == 1
    flow._ISSUE_CACHE.clear()


def test_issue_answer_announces_how_many_need_summarizing_and_the_expected_time(monkeypatch):
    """저장된 요약이 없는 이슈만 세어 '3개 중 2개(1/2) · 남은 시간 약 N분 · 새 메시지로 알림'을 진행 표시에 건다."""
    from src import config, model_gate
    from src.news import flow as nf, summary as nsm
    from src.news.cluster import Cluster
    metas = [{"title": f"기사 {i} 제목", "url": f"https://ex.com/{i}", "source_name": f"매체{i}", "summary": "설명.",
              "published_epoch": 1797400000 + i} for i in range(3)]
    top = [Cluster(members=[i], n_articles=1, n_sources=1, newest_epoch=1797400000 + i, central=[i]) for i in range(3)]
    monkeypatch.setattr(nsm, "cached_summary", lambda items: ("저장", "저장된 요약.") if items[0]["url"].endswith("/1") else None)
    monkeypatch.setattr(nsm, "summarize_cluster", lambda items: ("제목", "요약."))
    monkeypatch.setattr(nsm, "_avg_sec", None)
    monkeypatch.setattr(config, "NEWS_SUMMARY_EST_SEC", 150)
    notes = []
    token = model_gate.listener.set(notes.append)
    try:
        nf.render_issues(top, metas)
        nf.render_issues(top, metas, digest=True)                                  # 정기 게시는 기다리는 사람이 없어 안내하지 않는다
    finally:
        model_gate.listener.reset(token)
    assert len(notes) == 2 and all(n.startswith(model_gate.NOTE_PREFIX) for n in notes)
    assert "3개 중 2개" in notes[0] and "(1/2)" in notes[0] and "약 5분" in notes[0] and "알림" in notes[0]
    assert "(2/2)" in notes[1] and "약 2분" in notes[1]


def test_question_waiting_for_the_same_answer_is_told_so(monkeypatch):
    import threading
    from datetime import datetime
    from src import model_gate
    from src.news import flow
    flow._ISSUE_CACHE.clear()
    monkeypatch.setattr(flow, "_compute_issues", lambda nq, lib=None: ("답", [{"id": "u", "title": "t", "url": "u"}]))
    monkeypatch.setattr(flow.state, "last_refresh", lambda name: datetime(2026, 12, 7, 9, 0))
    nq = analyze("이번 주 중요한 이슈 3가지", TODAY)
    t = flow.state.last_refresh("news")
    lock = flow._key_lock((nq.since.date(), nq.until.date(), nq.top_n, t.timestamp()))
    notes = []
    lock.acquire()
    threading.Timer(0.2, lock.release).start()                                     # 미리 만들기가 잠시 뒤 끝난다
    token = model_gate.listener.set(notes.append)
    try:
        assert flow.answer_issues(nq)[0] == "답"
    finally:
        model_gate.listener.reset(token)
    assert notes and "만들고 있습니다" in notes[0]
    flow._ISSUE_CACHE.clear()
