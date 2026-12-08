"""봇 멈춤 메일 알림의 봇 쪽(src/heartbeat.py): 신호 내용과 실패해도 봇을 멈추지 않는지."""
import requests

from src import config, heartbeat, llm


class Resp:
    def __init__(self, code=200, body=None):
        self.status_code, self._b = code, body if body is not None else {"ok": True}

    def json(self):
        return self._b


def _setup(monkeypatch, resp=None, exc=None, ollama=True):
    sent = []
    monkeypatch.setattr(config, "HEARTBEAT_URL", "https://script.test/exec")
    monkeypatch.setattr(config, "HEARTBEAT_TOKEN", "tok")
    monkeypatch.setattr(llm, "ollama_alive", lambda: ollama)

    def post(url, json=None, timeout=None):
        sent.append((url, json))
        if exc:
            raise exc
        return resp or Resp()
    monkeypatch.setattr(requests, "post", post)
    return sent


def test_beat_sends_token_and_ollama_slack_status(monkeypatch):
    sent = _setup(monkeypatch, ollama=False)
    assert heartbeat.beat(lambda: True) is True
    url, body = sent[0]
    assert url == "https://script.test/exec"
    assert body["token"] == "tok" and body["ollama"] is False and body["slack"] is True and body["model"] == config.GEN_MODEL


def test_beat_failures_return_false_without_raising_or_logging_secrets(monkeypatch, caplog):
    _setup(monkeypatch, exc=requests.ConnectionError("https://script.test/exec?x"))
    assert heartbeat.beat(lambda: True) is False
    _setup(monkeypatch, resp=Resp(200, {"ok": False, "error": "bad token"}))
    assert heartbeat.beat(lambda: True) is False
    _setup(monkeypatch, resp=Resp(500, {}))
    assert heartbeat.beat(lambda: True) is False
    assert "script.test" not in caplog.text and "tok" not in caplog.text
