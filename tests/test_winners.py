from src.contest import winners as w


def test_verify_entries_drops_hallucinated_evidence():
    page = "올해 대상은 팀 알파의 '폐암 조기진단 AI'가 차지했다. 우수상은 팀 베타."
    entries = [
        {"award": "대상", "work": "폐암 조기진단 AI", "evidence": "대상은 팀 알파의 '폐암 조기진단 AI'가 차지했다"},
        {"award": "대상", "work": "지어낸 작품", "evidence": "이 문장은 본문에 존재하지 않는다 정말로"},
        {"award": "우수상", "work": "", "evidence": "우수상은 팀 베타."},
        {"award": "x", "work": "짧음", "evidence": "대상"},
    ]
    kept = w.verify_entries(entries, page)
    assert [e["work"] for e in kept] == ["폐암 조기진단 AI"]


def test_parse_features_needs_two_valid_refs_and_counts_in_code():
    text = "1. 의료 영상 분야 비중이 높다 [1][3]\n- 사용 기술이 다양하다 [2]\n- 근거 번호가 범위 밖이다 [9][10]\n• 대부분 팀 프로젝트다 [1][2][3]"
    feats = w.parse_features(text, 3)
    assert [r for _, r in feats] == [[1, 3], [1, 2, 3]]


def test_enough_and_research_rules():
    e = lambda u: {"work": "a", "url": u}
    assert not w.enough({"entries": [e("u1")]})
    assert not w.enough({"entries": [e("u1"), e("u1")]})          # 출처가 하나뿐
    assert w.enough({"entries": [e("u1"), e("u2")]})
    assert w.can_research({"queries": ["a", "b", "c"], "search_round": 1})
    assert not w.can_research({"queries": ["a", "b", "c"], "search_round": 2})
    assert not w.can_research({"queries": ["a", "b", "c"], "search_round": 1, "unavailable": True})


def test_compose_insufficient_and_unavailable():
    s = {"topic": "AI", "entries": [], "pages": [{"url": "https://x.kr/a", "title": "후기"}], "queries": ["q"]}
    assert "충분히 찾지 못했습니다" in w.compose(s)
    assert w.compose({"topic": "AI", "unavailable": True, "entries": []}) == w.UNAVAILABLE_MSG


def test_compose_full_answer_with_codes_counts():
    es = [{"award": "대상", "work": "알파", "summary": "폐암 진단", "tech": "", "evidence": "e", "url": "https://a.kr", "title": "t"},
          {"award": "우수상", "work": "베타", "summary": "당뇨 예측", "tech": "", "evidence": "e", "url": "https://b.kr", "title": "t"}]
    s = {"topic": "의료", "entries": es, "pages": [{}, {}], "features": [("의료 분야 중심", [1, 2])]}
    out = w.compose(s)
    assert "사례 2/2건" in out and "<https://a.kr|출처>" in out
    es[0]["urls"] = ["https://a.kr", "https://c.kr"]          # 여러 출처는 번호를 붙여 모두 보여 준다
    assert "<https://c.kr|출처2>" in w.compose({**s, "entries": es}) and "정확하지 않을 수" in out


def test_topic_of_strips_generic_words():
    assert w.topic_of("AI 공모전 대상 수상작들의 특징을 분석해줘") == "AI"


def test_regex_entries_and_template_echo_rejected():
    page = "올해 대상은 팀 알파의 '폐암 조기진단 AI'가 차지했다. 우수상은 베타팀의 “당뇨 예측 모델”이다."
    es = w.regex_entries(page)
    assert [(e["award"], e["work"]) for e in es] == [("대상", "폐암 조기진단 AI"), ("우수상", "당뇨 예측 모델")]
    assert len(w.verify_entries(es, page)) == 2
    # 모델이 스키마 설명을 그대로 베낀 출력은 근거 검증에서 걸러진다
    echo = [{"award": "대상 등 등급", "work": "작품 또는 팀 이름", "evidence": "자료에서 그대로 옮긴 40자 이내 문장"}]
    assert w.verify_entries(echo, page) == []


def test_same_work_in_two_pages_merges_sources(monkeypatch):
    monkeypatch.setattr(w.llm, "generate_json", lambda *a, **k: None)      # 모델은 못 뽑고 정규식만 동작
    pg = lambda u, t: {"url": u, "title": "t", "text": t, "focus": t}
    s = {"pages": [pg("https://a.kr", "올해 대상은 팀 알파의 '폐암 조기진단 AI'가 차지했다."),
                   pg("https://b.kr", "우수상은 팀 알파의 '폐암 조기진단 AI'에게 돌아갔고 최우수상은 팀 델타의 '응급실 혼잡도 예측'이었다.")]}
    out = w.step_extract(s)
    works = {e["work"]: e["urls"] for e in out["entries"]}
    assert works["폐암 조기진단 AI"] == ["https://a.kr", "https://b.kr"] and "응급실 혼잡도 예측" in works
    assert w.enough(out)


# ---------------------------------------------------------------- 그래프 전체 통과
# 상태 정의(BotState)에 빠진 칸이 있으면 LangGraph가 그 값을 버려 다음 단계에서 KeyError가 났다(2026-12-09, 'results').
from langgraph.checkpoint.memory import MemorySaver  # noqa: E402

from src import llm  # noqa: E402
from src.graph import build_graph  # noqa: E402
from src.sources import search as search_mod  # noqa: E402
from src.sources import web  # noqa: E402

PAGES = {
    "https://a.example/award": "제5회 AI 해커톤 결과 발표. 대상은 한빛팀의 '스마트 온실 제어'가 받았다. 이 서비스는 센서 데이터로 온실을 제어한다. "
                               "우수상은 푸른팀의 '병해충 사진 진단'이 받았다. " + "본문 " * 60,
    "https://b.example/review": "AI 해커톤 수상 후기. 최우수상은 바다팀의 '수질 예측 모델'이 받았다. 장려상은 별팀의 '음성 메모 요약'이 받았다. " + "후기 " * 60,
}


def _fake_search(query, top_k=8):
    return [search_mod.SearchResult("AI 해커톤 수상작 발표", u, "대상 수상", "") for u in PAGES]


def test_winners_question_runs_through_the_whole_graph(tmp_data, monkeypatch):
    monkeypatch.setattr(search_mod, "search", _fake_search)
    monkeypatch.setattr(web, "fetch_html", lambda url, *a, **k: f"<html><body><p>{PAGES.get(url, '')}</p></body></html>")
    monkeypatch.setattr(llm, "generate_json", lambda *a, **k: {"entries": []})          # 정규식으로 뽑은 항목만 쓴다
    monkeypatch.setattr(llm, "generate", lambda *a, **k: "센서·예측 데이터를 쓴 서비스가 많다 [1][3]")
    graph = build_graph(MemorySaver())
    cfg = {"configurable": {"thread_id": "t:winners"}}
    path = [n for u in graph.stream({"question": "AI 해커톤 수상작 특징 분석해줘", "user_hash": "t", "today": "2026-12-09",
                                     "slack_channel": "t", "slack_thread": "t"}, cfg, stream_mode="updates") for n in u]
    answer = graph.get_state(cfg).values["answer"]
    assert "w_select" in path and "w_read" in path and "w_extract" in path                  # 검색 결과가 다음 단계로 넘어감
    assert "수상작 분석" in answer and "스마트 온실 제어" in answer and "웹 검색을 쓸 수 없어" not in answer


def test_attachment_download_urls_are_not_read():
    """'fileDownload.do?fileKey=…'·'/download.do'는 첨부파일이라 본문을 읽을 수 없다(실제 검색에서 5개 중 4개가 이런 주소였음)."""
    res = [{"title": t, "url": u, "snippet": "대상 수상"} for t, u in (
        ("해커톤 수상작 모음집", "https://www.kpf.or.kr/commonfile/fileidDownLoad.do?file_id=1"),
        ("수상작 모음", "https://bk4.pusan.ac.kr/bbs/14402/839613/download.do"),
        ("해커톤_경진대회_공고문.hwp", "https://www.dsu.ac.kr/index.php?mode=fdn&idx=2162"),        # 주소로는 몰라도 제목이 파일 이름
        ("AI 해커톤 수상작 발표", "https://news.example.com/article/123"))]
    picked = [r["url"] for r in w.step_select_pages({"results": res})["to_read"]]
    assert picked == ["https://news.example.com/article/123"]
