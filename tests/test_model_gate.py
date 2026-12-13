"""모델 호출 잠금(질문 전체가 아니라 호출 단위)과 대화별 처리 순서."""
import threading
import time

from src import model_gate
from src.model_gate import ModelGate


def test_urgent_call_goes_before_waiting_normal_call():
    gate, order = ModelGate(), []
    started = threading.Event()

    def long_call():
        with gate.hold():
            started.set()
            time.sleep(0.2)

    def call(name, urgent):
        with gate.hold(urgent=urgent):
            order.append(name)

    t0 = threading.Thread(target=long_call)
    t0.start()
    started.wait()
    normal = threading.Thread(target=call, args=("요약 다음 호출", False))
    normal.start()
    time.sleep(0.05)                                   # 일반 호출이 먼저 줄을 섰어도
    urgent = threading.Thread(target=call, args=("질문 임베딩", True))
    urgent.start()
    for t in (t0, normal, urgent):
        t.join(2)
    assert order == ["질문 임베딩", "요약 다음 호출"]


def test_listener_hears_wait_and_generate():
    gate, events = ModelGate(), []
    token = model_gate.listener.set(events.append)
    try:
        with gate.hold(kind="generate"):
            pass
        gate._busy = True                              # 다른 질문이 모델을 쓰는 중
        t = threading.Thread(target=lambda: (time.sleep(0.05), setattr(gate, "_busy", False),
                                             gate._cond.acquire(), gate._cond.notify_all(), gate._cond.release()))
        t.start()
        with gate.hold(urgent=True):
            pass
        t.join(1)
    finally:
        model_gate.listener.reset(token)
    assert events == ["generate", "wait"]


def test_llm_generate_takes_the_gate(monkeypatch):
    from src import llm
    seen = []

    class FakeChat:
        def invoke(self, text, config=None):
            seen.append(model_gate.GATE.busy())
            return type("R", (), {"content": "답"})()
    monkeypatch.setattr(llm, "_chat", lambda *a, **k: FakeChat())
    assert llm.generate("질문") == "답" and seen == [True] and not model_gate.GATE.busy()


def test_other_conversation_is_not_blocked_but_same_conversation_waits():
    import app
    release, log = threading.Event(), []

    def slow(ack_ts):
        log.append("느린 시작")
        release.wait(2)
        log.append("느린 끝")

    acks = []
    t1 = threading.Thread(target=app.run_in_conversation, args=("C1:1", lambda first: acks.append(first) or "a1", slow))
    t1.start()
    time.sleep(0.05)
    app.run_in_conversation("C2:9", lambda first: acks.append(first) or "a2", lambda ack: log.append("다른 대화"))
    assert log == ["느린 시작", "다른 대화"]           # 다른 대화는 기다리지 않는다
    t2 = threading.Thread(target=app.run_in_conversation, args=("C1:1", lambda first: acks.append(first) or "a3",
                                                                  lambda ack: log.append("같은 대화 다음")))
    t2.start()
    time.sleep(0.05)
    assert "같은 대화 다음" not in log                  # 같은 대화는 앞 질문이 끝날 때까지 기다린다
    release.set()
    t1.join(2)
    t2.join(2)
    assert log[-2:] == ["느린 끝", "같은 대화 다음"]
    from src import slack_io
    assert acks[-1] == slack_io.MSG_QUEUED.format(n=1) and acks[0] == slack_io.MSG_READING
    assert not app._conv_locks and not app._waiting      # 끝나면 정리된다


def test_refresh_if_stale_does_not_wait_for_a_running_refresh(monkeypatch):
    from src.rag import indexer
    monkeypatch.setattr(indexer.state, "is_stale", lambda n: True)
    monkeypatch.setattr(indexer, "_refresh_channel", lambda n: (_ for _ in ()).throw(AssertionError("두 번 갱신하면 안 됨")))
    lock = indexer._refresh_locks.setdefault("news", threading.Lock())
    with lock:                                         # 정기 갱신이 도는 중
        t0 = time.time()
        assert indexer.refresh_if_stale("news") is True
        assert time.time() - t0 < 0.5


def test_progress_shows_model_events_immediately():
    from src import slack_io

    class C:
        def __init__(self):
            self.texts = []

        def chat_update(self, channel, ts, text):
            self.texts.append(text)
    c = C()
    p = slack_io.Progress(c, "D1", "1.0")
    p.update("parse")
    p.model_event("generate")                          # 간격 제한 안이어도 바로 보인다
    p.model_event("unknown")
    assert c.texts == [slack_io.PROGRESS_LABELS["parse"], slack_io.MODEL_EVENT_LABELS["generate"]]


def test_same_thread_can_reenter_the_gate():
    gate = ModelGate()
    with gate.hold(urgent=True):          # embed_query 안에서 embed_documents가 다시 잡는 경우
        with gate.hold():
            pass
        assert gate.busy()
    assert not gate.busy()
