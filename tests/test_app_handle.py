"""app.handle()을 가짜 슬랙 클라이언트로 검증: 되묻기 → 재개, 지원 외 채널, 만료, Ollama 오류 문구."""
import pytest
from langgraph.checkpoint.memory import MemorySaver

import app
from src import config, llm, slack_io
from src.graph import build_graph


class FakeSlack:
    def __init__(self):
        self.updates, self.posts = [], []

    def chat_update(self, **kw):
        self.updates.append(kw)

    def chat_postMessage(self, **kw):
        self.posts.append(kw)


@pytest.fixture
def env(tmp_data):
    return build_graph(MemorySaver()), FakeSlack()


def run(graph, client, text, thread="100.1"):
    app.handle(graph, client, "D1", "U1", text, "100.2", thread, "100.3")


def test_unsupported_channel_replaces_ack_message(env):
    graph, c = env
    run(graph, c, "#general 공지 알려줘")
    last = c.updates[-1]
    assert last["ts"] == "100.3" and "지원하지 않습니다" in last["text"] and last["unfurl_links"] is False


def test_ambiguous_then_choice_resumes_same_thread(env, monkeypatch):
    graph, c = env
    from src.graph import contest_flow, news_flow
    monkeypatch.setattr("src.graph.indexer.refresh_if_stale", lambda n: True)           # 실제 Ollama·색인 없이(빠르고 PC마다 같게)
    monkeypatch.setattr(contest_flow, "answer", lambda q, today: ("공모전 답", []))
    monkeypatch.setattr(news_flow, "answer", lambda q, today: ("소식 답", []))
    run(graph, c, "오늘 올라온 거 알려줘")
    assert c.updates[-1]["text"].startswith("어느 채널")
    run(graph, c, "2")
    assert c.updates[-1]["text"] in ("공모전 답", "소식 답")


def test_expired_pending_asks_to_resend(env, monkeypatch):
    graph, c = env
    run(graph, c, "오늘 올라온 거 알려줘")
    monkeypatch.setattr(config, "PENDING_TTL_MIN", -1)
    run(graph, c, "3")
    assert c.updates[-1]["text"] == slack_io.MSG_EXPIRED


def test_ollama_down_message(env, monkeypatch):
    graph, c = env
    from src.graph import contest_flow

    def boom(*a, **k):
        raise llm.LLMUnavailable("ConnectError")
    monkeypatch.setattr(contest_flow, "answer", boom)
    monkeypatch.setattr("src.graph.indexer.refresh_if_stale", lambda n: True)
    run(graph, c, "#공모전 이번 주 마감", thread="200.1")
    assert c.updates[-1]["text"] == slack_io.MSG_OLLAMA_DOWN


def test_unexpected_error_hides_details(env, monkeypatch):
    graph, c = env
    from src.graph import contest_flow
    monkeypatch.setattr(contest_flow, "answer", lambda *a, **k: 1 / 0)
    monkeypatch.setattr("src.graph.indexer.refresh_if_stale", lambda n: True)
    run(graph, c, "#공모전 이번 주 마감", thread="300.1")
    assert c.updates[-1]["text"] == slack_io.MSG_ERROR and "ZeroDivision" not in c.updates[-1]["text"]


def test_slow_answer_in_a_channel_is_posted_as_a_new_message_mentioning_the_asker(env, monkeypatch):
    """handle()이 진행 표시의 판단(오래 걸림)을 답 올리기까지 이어 주는지: 새 메시지 + 질문자 호출, 읽는 중 메시지는 안내로."""
    graph, c = env
    from src.graph import news_flow
    monkeypatch.setattr("src.graph.indexer.refresh_if_stale", lambda n: True)
    monkeypatch.setattr(news_flow, "answer", lambda q, today: ("소식 답", []))
    monkeypatch.setattr(config, "NOTIFY_AFTER_SEC", 0)
    app.handle(graph, c, "C1", "U1", "이번 주 인공지능 소식 알려줘", "100.2", "100.1", "100.3")
    assert c.posts and c.posts[-1]["text"] == "<@U1> 소식 답" and c.posts[-1]["thread_ts"] == "100.1"
    assert c.updates[-1]["text"] == slack_io.MSG_ANSWER_BELOW


def test_error_after_a_long_wait_is_also_posted_as_a_new_message(env, monkeypatch):
    """예상 시간을 보고 기다린 사람에게 오류 안내도 알림이 가야 한다(고쳐 쓰면 알림이 없다)."""
    graph, c = env
    from src.graph import news_flow

    def boom(q, today):
        raise RuntimeError("x")
    monkeypatch.setattr("src.graph.indexer.refresh_if_stale", lambda n: True)
    monkeypatch.setattr(news_flow, "answer", boom)
    monkeypatch.setattr(config, "NOTIFY_AFTER_SEC", 0)
    app.handle(graph, c, "C1", "U1", "이번 주 인공지능 소식 알려줘", "100.2", "100.1", "100.3")
    assert c.posts and c.posts[-1]["text"] == "<@U1> " + slack_io.MSG_ERROR
