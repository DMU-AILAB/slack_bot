"""MCP 도구 경로(읽기 전용): 규칙 라우터, 그래프 연결, MCP 서버 왕복."""
from datetime import date

import pytest
from langgraph.checkpoint.memory import MemorySaver

from src import config
from src.graph import build_graph
from src.toolbox import client, impl, route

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
    monkeypatch.setattr(config, "MCP_ENABLED", False)                       # 단위 시험은 서버를 띄우지 않고 같은 함수를 직접 호출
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
    assert not st.next and "*D-5*" in st.values["answer"] and "`days_left`(직접 호출)" in st.values["answer"]


def test_unknown_contest_offers_candidates(env):
    st = ask(env, "없는공고 마감 며칠 남았어", "t5")
    assert "찾지 못했습니다" in st.values["answer"] and "B 해커톤" in st.values["answer"]


# ---------------------------------------------------------------- 실제 MCP 서버 왕복
def test_mcp_server_round_trip(tmp_data, monkeypatch):
    monkeypatch.setenv("BOT_DATA_DIR", str(tmp_data))
    monkeypatch.setattr(config, "MCP_ENABLED", True)
    c = client.ToolClient()
    try:
        res, via = c.call("recent_news", {"topic": "", "days": 1, "limit": 1})
        assert via == "mcp" and res == []
    finally:
        c.close()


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


def test_warm_restarts_the_server_only_when_the_index_changed(monkeypatch, tmp_data):
    """색인 갱신 직후 미리 띄워 두면 질문 때 서버 시작(4~5초)을 기다리지 않는다. 바뀐 게 없으면 다시 띄우지 않는다."""
    import os
    from src import config
    from src.toolbox import client as mc
    monkeypatch.setattr(config, "MCP_ENABLED", True)
    config.STATE_FILE.write_text("{}", encoding="utf-8")
    tc, started = mc.ToolClient(), []
    monkeypatch.setattr(tc, "_start", lambda: (started.append(1), setattr(tc, "_client", object()), setattr(tc, "_stamp", tc._state_stamp())))
    monkeypatch.setattr(tc, "close", lambda: setattr(tc, "_client", None))
    assert tc.warm() and tc.warm() and started == [1]                 # 이미 떠 있고 색인 그대로면 다시 띄우지 않음
    st = config.STATE_FILE.stat().st_mtime + 5
    os.utime(config.STATE_FILE, (st, st))                            # 색인 갱신
    assert tc.warm() and started == [1, 1]
