"""MCP 도구 경로: 규칙 라우터, 마감 알림 저장소, 승인(HITL) 흐름, 요청자만 승인, MCP 서버 왕복."""
from datetime import date

import pytest
from langgraph.checkpoint.memory import MemorySaver

import app
from src import config
from src.graph import build_graph
from src.toolbox import client, impl, reminders, route

TODAY = date(2026, 12, 5)
LIST = [{"id": "1", "title": "A 공모전", "url": "u1"}, {"id": "2", "title": "B 해커톤", "url": "u2"}]
INFO = {"found": True, "id": "2", "title": "B 해커톤", "url": "https://x/2", "deadline": "2026-12-10", "days_left": 5}


# ---------------------------------------------------------------- 라우터
@pytest.mark.parametrize("q,kind", [
    ("두 번째 공고 마감 며칠 남았어?", "days_left"),
    ("AI 해커톤 마감 며칠 남았어", "days_left"),
    ("그 공고 마감 3일 전에 알려줘", "add_reminder"),
    ("마감 알림 설정해줘 춘천MBC 공모전", "add_reminder"),
    ("내 알림 목록 보여줘", "list_reminders"),
    ("1번 알림 취소해줘", "cancel_reminder"),
    ("최근 3일 엔비디아 기사 제목만 보여줘", "news_titles"),
])
def test_route_detects_tool_questions(q, kind):
    assert route.detect(q, "contest", LIST, TODAY)["kind"] == kind


@pytest.mark.parametrize("q", ["마감 임박 공모전 알려줘", "이번 주 중요한 이슈 알려줘", "AI 해커톤 추천해줘", "프로그래머스 181936번 풀이"])
def test_route_leaves_ordinary_questions_to_rag(q):
    assert route.detect(q, "contest", LIST, TODAY) is None


def test_route_target_from_previous_list_and_days():
    tc = route.detect("두 번째 공고 마감 5일 전에 알려줘", "contest", LIST, TODAY)
    assert tc["target_id"] == "2" and tc["days"] == 5
    assert route.detect("마감 알림 설정해줘", None, None, TODAY)["days"] == config.REMINDER_DEFAULT_DAYS
    one = route.detect("그 공고 마감 며칠 남았어", "contest", LIST[:1], TODAY)
    assert one["target_id"] == "1"
    many = route.detect("그 공고 마감 며칠 남았어", "contest", LIST, TODAY)       # 후보가 둘이면 단정하지 않는다
    assert many["target_id"] is None and many["query"] == ""


def test_approval_words():
    assert [route.approval(x) for x in ["승인", " 네! ", "OK", "거부", "아니요", "글쎄"]] == [True, True, True, False, False, None]
    assert route.approval("승인합니다 *다음을 사용하여 보냄*") is True and route.approval("네, 해주세요") is True      # 뒤에 말이 붙어도 첫 낱말로 판단
    assert route.approval("거부할게요") is False and route.approval("중단") is False


# ---------------------------------------------------------------- 알림 저장소
def test_reminder_add_dedupe_limit_cancel_and_privacy(tmp_data):
    r = reminders.add("u1", "C1", "1.1", {"id": "2", "title": "B", "url": "u", "deadline": "2026-12-10"}, 3, TODAY)
    assert r["ok"] and not r["updated"]
    again = reminders.add("u1", "C1", "2.2", {"id": "2", "title": "B", "url": "u", "deadline": "2026-12-10"}, 1, TODAY)
    assert again["updated"] and len(reminders.list_for("u1")) == 1 and reminders.list_for("u1")[0]["days_before"] == 1
    assert reminders.cancel("u2", r["id"])["ok"] is False                   # 남의 알림은 취소 불가
    for k in range(reminders.MAX_PER_USER):
        reminders.add("u3", "C", "t", {"id": str(k), "title": "t", "url": "u", "deadline": "2026-12-20"}, 1, TODAY)
    assert reminders.add("u3", "C", "t", {"id": "x", "title": "t", "url": "u", "deadline": "2026-12-20"}, 1, TODAY)["ok"] is False
    assert reminders.cancel("u1", r["id"])["ok"] and reminders.list_for("u1") == []
    assert "U0" not in (config.DATA_DIR / "reminders.json").read_text(encoding="utf-8")      # 원본 사용자 ID가 아니라 해시만 저장


def test_due_and_send_once(tmp_data):
    info = {"id": "2", "title": "B & C", "url": "https://x/2", "deadline": "2026-12-10"}
    rid = reminders.add("u1", "C1", "1.1", info, 3, TODAY)["id"]
    assert reminders.due(date(2026, 12, 6)) == []                           # 12/07부터
    assert [i["id"] for i in reminders.due(date(2026, 12, 7))] == [rid]
    assert reminders.due(date(2026, 12, 11)) == []                          # 마감이 지나면 보내지 않는다

    class Slack:
        def __init__(self):
            self.posts = []

        def chat_postMessage(self, **kw):
            self.posts.append(kw)
    sl = Slack()
    assert reminders.send_due(sl, date(2026, 12, 7)) == 1
    assert sl.posts[0]["channel"] == "C1" and sl.posts[0]["thread_ts"] == "1.1" and "마감 3일 전" in sl.posts[0]["text"]
    assert "&amp;" in sl.posts[0]["text"]
    assert reminders.send_due(sl, date(2026, 12, 8)) == 0                   # 한 번만


def test_send_failure_keeps_reminder_for_retry(tmp_data):
    reminders.add("u1", "C1", "1.1", {"id": "2", "title": "B", "url": "u", "deadline": "2026-12-10"}, 3, TODAY)

    class Broken:
        def chat_postMessage(self, **kw):
            raise RuntimeError("slack down")
    assert reminders.send_due(Broken(), date(2026, 12, 7)) == 0
    assert len(reminders.due(date(2026, 12, 7))) == 1


# ---------------------------------------------------------------- 그래프: 승인 흐름
@pytest.fixture
def env(tmp_data, monkeypatch):
    monkeypatch.setattr(config, "MCP_ENABLED", False)                       # 단위 시험은 서버를 띄우지 않고 같은 함수를 직접 호출
    fake = lambda query, today=None: INFO if query in ("2", "B 해커톤") else {"found": False}
    monkeypatch.setattr(impl, "days_left", fake)                              # add_reminder가 모듈 안에서 직접 부른다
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


def test_days_left_reads_without_approval(env):
    st = ask(env, "B 해커톤 마감 며칠 남았어")
    assert not st.next and "*D-5*" in st.values["answer"] and "`days_left`(직접 호출)" in st.values["answer"]


def test_add_reminder_waits_for_approval_then_saves(env, tmp_data):
    st = ask(env, "B 해커톤 마감 3일 전에 알려줘")
    assert st.next == ("tool_confirm",) and reminders.list_for("u1") == []   # 승인 전에는 저장하지 않는다
    st = ask(env, "승인")
    assert not st.next and "✅" in st.values["answer"] and "`add_reminder`(직접 호출) ✅승인" in st.values["answer"]
    assert reminders.list_for("u1")[0]["days_before"] == 3


def test_reject_and_unclear_reply_do_not_write(env):
    ask(env, "B 해커톤 마감 3일 전에 알려줘", "t2")
    st = ask(env, "거부", "t2")
    assert "변경하지 않았습니다" in st.values["answer"] and reminders.list_for("u1") == []
    ask(env, "B 해커톤 마감 3일 전에 알려줘", "t3")
    assert ask(env, "글쎄", "t3").next                                      # 한 번은 다시 묻는다
    st = ask(env, "음", "t3")
    assert "취소했습니다" in st.values["answer"] and reminders.list_for("u1") == []


def test_followup_that_contest_uses_previous_list(env):
    ask(env, "B 해커톤 마감 며칠 남았어", "t4")                              # 직전 답이 목록 1건을 남긴다
    st = ask(env, "그 공고 마감 2일 전에 알려줘", "t4")
    assert st.next == ("tool_confirm",) and st.values["pending"]["args"] == {"activity_id": "2", "days_before": 2}


def test_unknown_contest_offers_candidates(env):
    st = ask(env, "없는공고 마감 며칠 남았어", "t5")
    assert "찾지 못했습니다" in st.values["answer"] and "B 해커톤" in st.values["answer"]


def test_cancel_reminder_needs_approval(env):
    ask(env, "B 해커톤 마감 3일 전에 알려줘", "t6"); ask(env, "승인", "t6")
    st = ask(env, "알림 취소해줘", "t7")
    assert st.next == ("tool_confirm",) and len(reminders.list_for("u1")) == 1
    ask(env, "승인", "t7")
    assert reminders.list_for("u1") == []


# ---------------------------------------------------------------- 슬랙: 요청한 사람만 승인
class FakeSlack:
    def __init__(self):
        self.updates = []

    def chat_update(self, **kw):
        self.updates.append(kw)

    def chat_postMessage(self, **kw):
        pass


def test_only_requester_can_approve(env, tmp_data):
    c = FakeSlack()
    app.handle(env, c, "C1", "U1", "B 해커톤 마감 3일 전에 알려줘", "1.2", "1.1", "1.3")
    assert "승인이 필요합니다" in c.updates[-1]["text"]
    app.handle(env, c, "C1", "U2", "승인", "1.4", "1.1", "1.5")              # 다른 사람
    assert "요청하신 분만" in c.updates[-1]["text"] and reminders.list_for(app.user_hash("U1")) == []
    app.handle(env, c, "C1", "U1", "승인", "1.6", "1.1", "1.7")
    assert "✅" in c.updates[-1]["text"] and len(reminders.list_for(app.user_hash("U1"))) == 1
    assert "U1" not in (config.DATA_DIR / "reminders.json").read_text(encoding="utf-8")


# ---------------------------------------------------------------- 실제 MCP 서버 왕복
def test_mcp_server_round_trip(tmp_data, monkeypatch):
    monkeypatch.setenv("BOT_DATA_DIR", str(tmp_data))
    monkeypatch.setattr(config, "MCP_ENABLED", True)
    c = client.ToolClient()
    try:
        res, via = c.call("list_reminders", {"user_hash": "nobody"})
        assert via == "mcp" and res == []
    finally:
        c.close()
