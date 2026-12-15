"""봇 제어판 스위치(src/control.py)."""
import pytest

from src import config, control


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    control.reset()
    yield
    control.reset()


def _sheet(monkeypatch, rows):
    monkeypatch.setattr(config, "CONTROL_SHEET_CSV", "https://example.invalid/control.csv")
    monkeypatch.setattr("src.sources.sheets.fetch_csv", lambda url: rows)


def test_no_control_sheet_means_everything_on(monkeypatch):
    monkeypatch.setattr(config, "CONTROL_SHEET_CSV", "")
    assert control.allows("bot_answer") and control.allows("bot_digest")


def test_switches_and_emergency_stop(monkeypatch):
    _sheet(monkeypatch, [{"키": "emergency_stop", "켜짐": "FALSE"}, {"키": "bot_answer", "켜짐": "TRUE"},
                         {"키": "bot_digest", "켜짐": "FALSE"}])
    assert control.allows("bot_answer") and not control.allows("bot_digest")
    assert control.allows("new_key")                                     # 행이 없으면 켜짐
    control.reset()
    _sheet(monkeypatch, [{"키": "emergency_stop", "켜짐": "TRUE"}, {"키": "bot_answer", "켜짐": "TRUE"}])
    assert not control.allows("bot_answer")                              # 비상정지는 모든 스위치보다 우선


def test_read_failure_keeps_last_known_state(monkeypatch):
    _sheet(monkeypatch, [{"키": "bot_answer", "켜짐": "FALSE"}])
    assert not control.allows("bot_answer")

    def boom(url):
        raise OSError("network")
    monkeypatch.setattr("src.sources.sheets.fetch_csv", boom)
    monkeypatch.setattr(control, "_checked", 0.0)                        # 캐시 시간이 지난 것처럼
    assert not control.allows("bot_answer")                              # 마지막으로 읽은 '꺼짐'을 유지


def test_first_read_failure_defaults_to_on(monkeypatch):
    monkeypatch.setattr(config, "CONTROL_SHEET_CSV", "https://example.invalid/control.csv")

    def boom(url):
        raise OSError("network")
    monkeypatch.setattr("src.sources.sheets.fetch_csv", boom)
    assert control.allows("bot_answer")


def test_bot_trace_off_disables_langsmith_for_the_call(monkeypatch):
    from langsmith.run_helpers import get_tracing_context
    from src.tracing import by_control
    seen = []
    f = by_control(lambda: seen.append(get_tracing_context().get("enabled")))
    _sheet(monkeypatch, [{"키": "bot_trace", "켜짐": "FALSE"}])
    f()
    control.reset()
    _sheet(monkeypatch, [{"키": "bot_trace", "켜짐": "TRUE"}])
    f()
    assert seen == [False, None]                       # 꺼짐: 추적 끔 / 켜짐: .env 설정 그대로(건드리지 않음)
