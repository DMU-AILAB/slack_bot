"""도구 경로(읽기 전용): 규칙 라우터, 그래프 연결, 도구 본체, LangSmith 설정."""
from datetime import date

import pytest
from langgraph.checkpoint.memory import MemorySaver

from src import config
from src.graph import build_graph
from src.toolbox import impl, route

TODAY = date(2026, 12, 5)
LIST = [{"id": "1", "title": "A 공모전", "url": "u1"}, {"id": "2", "title": "B 해커톤", "url": "u2"}]
INFO = {"found": True, "id": "2", "title": "B 해커톤", "url": "https://x/2", "deadline": "2026-12-10", "days_left": 5}


# ---------------------------------------------------------------- 라우터
@pytest.mark.parametrize("q,kind", [
    ("두 번째 공고 마감 며칠 남았어?", "days_left"),
    ("AI 해커톤 마감 며칠 남았어", "days_left"),
    ("최근 3일 엔비디아 기사 제목만 보여줘", "news_titles"),
])
def test_route_detects_tool_questions(q, kind):
    assert route.detect(q, "contest", LIST, TODAY)["kind"] == kind


@pytest.mark.parametrize("q", ["마감 임박 공모전 알려줘", "이번 주 중요한 이슈 알려줘", "AI 해커톤 추천해줘", "프로그래머스 181936번 풀이",
                               "그 공고 마감 3일 전에 알려줘"])
def test_route_leaves_ordinary_questions_to_rag(q):
    assert route.detect(q, "contest", LIST, TODAY) is None


def test_route_target_from_previous_list():
    assert route.detect("두 번째 공고 마감 며칠 남았어", "contest", LIST, TODAY)["target_id"] == "2"
    one = route.detect("그 공고 마감 며칠 남았어", "contest", LIST[:1], TODAY)
    assert one["target_id"] == "1"
    many = route.detect("그 공고 마감 며칠 남았어", "contest", LIST, TODAY)       # 후보가 둘이면 단정하지 않는다
    assert many["target_id"] is None and many["query"] == ""


# ---------------------------------------------------------------- 그래프
@pytest.fixture
def env(tmp_data, monkeypatch):
    fake = lambda query, today=None: INFO if query in ("2", "B 해커톤") else {"found": False}
    monkeypatch.setitem(impl.REGISTRY, "days_left", fake)
    monkeypatch.setitem(impl.REGISTRY, "search_contests", lambda query, limit=5, only_open=True: [{"id": "2", "title": "B 해커톤", "url": "u"}])
    return build_graph(MemorySaver())


def ask(graph, text, thread="t1", user="u1"):
    cfg = {"configurable": {"thread_id": thread}}
    from langgraph.types import Command
    snap = graph.get_state(cfg)
    inp = Command(resume=text) if snap.next else {"question": text, "user_hash": user, "today": TODAY.isoformat(),
                                                  "slack_channel": "C1", "slack_thread": "1.1"}
    for _ in graph.stream(inp, cfg, stream_mode="updates"):
        pass
    return graph.get_state(cfg)


def test_days_left_answers_directly(env):
    st = ask(env, "B 해커톤 마감 며칠 남았어")
    ans = st.values["answer"]
    assert not st.next and "*D-5*" in ans and "\n📚 _근거: 공모전 시트_" in ans and "MCP" not in ans
    assert st.values["tool_calls"] == ["days_left"]


def test_unknown_contest_offers_candidates(env):
    st = ask(env, "없는공고 마감 며칠 남았어", "t5")
    assert "찾지 못했습니다" in st.values["answer"] and "B 해커톤" in st.values["answer"]


# ---------------------------------------------------------------- LangSmith(선택)
def test_background_work_is_not_traced_but_can_be_turned_on(monkeypatch):
    """색인 갱신·이슈 미리 만들기·정기 게시는 LangSmith 추적을 끈 채로 돈다(사용자 질문만 추적)."""
    from langsmith import tracing_context
    from langsmith import utils as ls_utils
    from src import config
    from src.tracing import untraced
    seen = []
    job = untraced(lambda: seen.append(ls_utils.tracing_is_enabled()))
    with tracing_context(enabled=True):                 # 추적이 켜진 봇 안에서
        monkeypatch.setattr(config, "TRACE_BACKGROUND", False)
        job()
        monkeypatch.setattr(config, "TRACE_BACKGROUND", True)
        job()
    assert seen[0] is False and seen[1] is True


def test_bot_starts_without_langsmith_and_tracing_is_off(monkeypatch):
    """LangSmith 키는 선택: 없어도 필수 변수로 묻지 않고, 추적은 꺼진다. 키가 있으면 .env의 LANGSMITH_TRACING대로."""
    import os
    from src.tracing import setup_tracing
    assert not {"LANGSMITH_API_KEY", "LANGSMITH_TRACING"} & set(config.APP_REQUIRED)
    monkeypatch.setenv("LANGSMITH_API_KEY", "")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    assert setup_tracing() == ["LANGSMITH_API_KEY"] and os.environ["LANGSMITH_TRACING"] == "false"
    monkeypatch.setenv("LANGSMITH_API_KEY", "x")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    assert setup_tracing() == [] and os.environ["LANGSMITH_TRACING"] == "true"


def test_langsmith_monthly_limit_pauses_tracing_for_a_day_and_checks_again(tmp_data):
    """월 한도 초과 경고를 보면 다음 날 0시까지 추적을 멈추고(파일에 남겨 재시작해도 유지), 그때 다시 켠다.
    또 넘으면 하루 더(매일 점검), 경고가 없으면 아무것도 하지 않는다."""
    import logging
    from datetime import datetime
    from src import tracing
    from src.common.text import KST
    tracing.install_quota_guard()
    logging.getLogger("langsmith.client").warning("Failed to send: 429 Too Many Requests")          # 다른 429는 무시
    assert not tracing.quota_paused() and tracing.pause_until() is None
    logging.getLogger("langsmith.client").warning(
        'LangSmithRateLimitError: {"error":"Too many requests: tenant exceeded usage limits: Monthly unique traces usage limit exceeded"}')
    assert tracing.quota_paused() and not tracing.tracing_allowed()
    tracing._pause.update(until=None, loaded=False)                                                 # 재시작: 파일에서 다시 읽음
    assert tracing.quota_paused()

    k = lambda *a: datetime(*a, tzinfo=KST)
    assert tracing.pause_for_quota(k(2026, 12, 23, 16)) == k(2026, 12, 24)
    assert tracing.quota_paused(k(2026, 12, 23, 23, 59)) and not tracing.quota_paused(k(2026, 12, 24))
    assert tracing.pause_for_quota(k(2026, 12, 31, 0, 5)) == k(2027, 1, 1)      # 다시 켰는데 또 넘음 → 하루 더


def test_question_is_not_traced_while_paused_and_is_again_after(monkeypatch, tmp_data):
    from datetime import timedelta
    from langsmith import tracing_context
    from langsmith import utils as ls_utils
    from src import control, tracing
    from src.common.text import kst_now
    monkeypatch.setattr(control, "allows", lambda key: True)
    seen = []
    job = tracing.by_control(lambda: seen.append(ls_utils.tracing_is_enabled()))
    with tracing_context(enabled=True):
        tracing._pause.update(until=kst_now() + timedelta(hours=1), loaded=True)
        job()
        tracing.pause_for_quota()                                                                  # 파일에도 기록
        tracing._pause.update(until=kst_now() - timedelta(seconds=1), loaded=True)                  # 멈춤 시각이 지남
        job()
    assert seen == [False, True] and tracing._pause["until"] is None and not tracing._pause_file().exists()


def test_index_reads_are_reused_until_the_index_changes(monkeypatch):
    """질문마다 컬렉션 전체를 읽지 않고, 문서 수나 마지막 갱신 시각이 바뀔 때만 다시 읽는다. 값은 하나만 두고 덮어쓴다."""
    from src.rag import state as rstate, store as st

    class Coll:
        n = 3
        def count(self):
            return self.n

    class S:
        _collection = Coll()
    s, calls, stamp = S(), [], ["t1"]
    monkeypatch.setattr(st, "_MEMO", {})
    monkeypatch.setattr(st, "_WRITES", {})
    monkeypatch.setattr(rstate, "last_refresh", lambda name: stamp[0])
    build = lambda store: calls.append(1) or len(calls)
    assert st.memo(s, "news", "x", build) == 1 and st.memo(s, "news", "x", build) == 1      # 그대로면 다시 읽지 않음
    stamp[0] = "t2"
    assert st.memo(s, "news", "x", build) == 2                                              # 갱신 → 다시 읽음
    S._collection.n = 4
    assert st.memo(s, "news", "x", build) == 3 and len(st._MEMO) == 1                       # 문서 수 변화 → 다시 읽음, 하나만 보관
    st._wrote("news")
    assert st.memo(s, "news", "x", build) == 4                                              # 문서 수가 같은 고침(메타데이터만) → 다시 읽음
    assert st.memo(S(), "news", "x", build) == 5                                            # 상태가 같아도 다른 스토어면 다시 읽음


# ---------------------------------------------------------------- 도구 본체(impl): 모델 없이 결정적으로
class _Doc:
    def __init__(self, m):
        self.metadata, self.page_content = m, ""


class FakeStore:
    """Chroma 대신: get은 메타데이터 전부, 검색은 넣어 둔 순서와 거리 그대로."""
    def __init__(self, metas, hits=()):
        self.metas, self.hits, self.calls = metas, list(hits), []

    def get(self, where=None, include=None):
        return {"metadatas": list(self.metas)}

    def similarity_search_with_score(self, query, k=4, filter=None):
        self.calls.append((query, k, filter))
        return [(_Doc(m), d) for m, d in self.hits][:k]


def _contest(aid, title, deadline=None):
    return {"activity_id": aid, "title": title, "url": f"https://x/{aid}", "section": "overview",
            "has_deadline": deadline is not None, "deadline_ts": int(deadline.strftime("%Y%m%d")) if deadline else 0}


def test_days_left_by_id_title_or_close_meaning_and_not_found(monkeypatch):
    metas = [_contest("1", "AI 해커톤 2026", date(2026, 12, 10)), _contest("2", "영상 공모전")]
    store = FakeStore(metas, hits=[(metas[0], 0.3)])
    monkeypatch.setattr(impl, "get_store", lambda name: store)
    assert impl.days_left("1", TODAY) == {"found": True, "id": "1", "title": "AI 해커톤 2026", "url": "https://x/1",
                                          "deadline": "2026-12-10", "days_left": 5}
    assert impl.days_left("영상 공모전", TODAY)["deadline"] is None                        # 마감일 미상은 None(지어내지 않음)
    assert impl.days_left("인공지능 대회", TODAY)["id"] == "1"                              # 제목이 안 맞으면 의미 검색(충분히 가까울 때만)
    store.hits = [(metas[0], 0.9)]
    assert impl.days_left("요리 대회", TODAY) == {"found": False, "query": "요리 대회"}


def test_search_contests_limits_dedupes_and_filters_open(monkeypatch):
    a, b = _contest("1", "A", date(2026, 12, 9)), _contest("2", "B", date(2026, 12, 6))
    store = FakeStore([a, b], hits=[(a, 0.1), (a, 0.2), (b, 0.3)])                        # 같은 공고의 다른 조각은 한 번만
    monkeypatch.setattr(impl, "get_store", lambda name: store)
    got = impl.search_contests("AI", limit=50, today=TODAY)
    assert [(x["id"], x["days_left"]) for x in got] == [("1", 4), ("2", 1)]
    assert store.calls[-1][1] == 40 and "$and" in store.calls[-1][2]                      # limit은 10까지, 모집 중 조건 포함
    impl.search_contests("AI", only_open=False, today=TODAY)
    assert store.calls[-1][2] == {"section": "overview"}


def test_recent_news_topic_by_distance_then_newest_and_plain_latest(monkeypatch):
    m = [{"title": f"기사{i}", "source_name": "S", "date": f"2026-12-0{i}", "url": f"u{i}", "published_epoch": i} for i in range(1, 5)]
    store = FakeStore(m, hits=[(m[0], 0.1), (m[2], 0.2), (m[3], config.NEWS_TOPIC_MAX_DISTANCE + 0.01)])
    monkeypatch.setattr(impl, "get_store", lambda name: store)
    assert [x["title"] for x in impl.recent_news("엔비디아", today=TODAY)] == ["기사3", "기사1"]   # 먼 기사는 빼고 최신순
    assert [x["title"] for x in impl.recent_news("", limit=2, today=TODAY)] == ["기사4", "기사3"]
    assert store.calls[-1][2]["published_epoch"]["$gte"] > 0
    assert impl.recent_news("", days=999, limit=0, today=TODAY)[0]["title"] == "기사4"            # 범위를 벗어난 값은 1~60일, 1~10건으로


def test_recent_news_skips_fixed_corners_like_cartoons(monkeypatch):
    m = [{"title": "[AI카툰] 이번 주 만평", "source_name": "S", "date": "2026-12-05", "url": "c", "published_epoch": 9},
         {"title": "엔비디아 신제품", "source_name": "S", "date": "2026-12-04", "url": "n", "published_epoch": 8}]
    store = FakeStore(m, hits=[(m[0], 0.1), (m[1], 0.2)])
    monkeypatch.setattr(impl, "get_store", lambda name: store)
    assert [x["url"] for x in impl.recent_news("", today=TODAY)] == ["n"]
    assert [x["url"] for x in impl.recent_news("엔비디아", today=TODAY)] == ["n"]


def test_ordinal_beyond_the_last_list_asks_to_pick_within_range(env):
    from src import followup
    last = [{"id": str(i), "title": f"공모전 {i}", "url": "u"} for i in range(1, 6)]
    assert followup.out_of_range_text("여섯 번째 공모전 마감은?", "contest", last).startswith("직전 목록은 5건입니다. 1~5번째")
    assert followup.out_of_range_text("7번째 시상 알려줘", "contest", last)
    assert followup.out_of_range_text("다섯 번째 공모전 마감은?", "contest", last) is None
    assert followup.out_of_range_text("마지막 공모전", "contest", last) is None
    assert followup.out_of_range_text("여섯 번째 기사", "news", last) is None
    assert followup.resolve("여섯 번째 공고 시상은?", "contest", last + [{"id": "6", "title": "공모전 6", "url": "u"}])[1].startswith("공모전 6")
    graph = env
    cfg = {"configurable": {"thread_id": "oob"}}
    graph.update_state(cfg, {"last_channel": "contest", "last_results": last}, as_node="format")
    st = ask(graph, "여섯 번째 공모전 마감 며칠 남았어?", thread="oob")
    assert st.values["answer"].startswith("직전 목록은 5건입니다") and st.values["last_results"] == last
