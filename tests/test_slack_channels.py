"""슬랙 채널 찾기(이름 → ID, 목록 페이지 넘김)와 테스트용 채널 이름·데이터 폴더 바꾸기."""
import importlib

from src import config
from src.sources import slack_history as sh


class PagedChannels:
    """conversations_list를 한 페이지에 2개씩 돌려준다(next_cursor로 이어짐)."""

    def __init__(self, names):
        self.channels = [{"id": f"C{i}", "name": n} for i, n in enumerate(names, 1)]
        self.calls = 0

    def conversations_list(self, cursor=None, **kw):
        self.calls += 1
        start = int(cursor or 0)
        more = start + 2 < len(self.channels)
        return {"channels": self.channels[start:start + 2], "response_metadata": {"next_cursor": str(start + 2) if more else ""}}


def test_find_channel_id_reads_every_page_and_returns_none_when_missing():
    c = PagedChannels(["일반", "잡담", "공지", "봇-테스트", "인공지능-소식"])
    assert sh.find_channel_id(c, "인공지능-소식") == "C5" and c.calls == 3       # 세 번째 페이지에 있음
    assert sh.find_channel_id(PagedChannels(["일반"]), "없는채널") is None


def test_channel_name_overrides(monkeypatch):
    monkeypatch.setenv("CHANNEL_NAME_ALL", "봇-테스트")
    monkeypatch.setenv("CHANNEL_NAME_NEWS", "뉴스-테스트")
    monkeypatch.setenv("BOT_DATA_DIR", "data-test")
    try:
        importlib.reload(config)
        assert config.CHANNEL_NAMES == {"contest": "봇-테스트", "news": "뉴스-테스트"}
        assert config.DATA_DIR.name == "data-test" and config.CACHE_DIR.parent.name == "data-test"
    finally:
        monkeypatch.undo()
        importlib.reload(config)
    assert config.CHANNEL_NAMES["news"] == "인공지능-소식" and config.DATA_DIR.name == "data"
