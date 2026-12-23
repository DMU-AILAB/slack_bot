import os
from pathlib import Path

os.environ["LANGSMITH_TRACING"] = "false"      # 시험 실행이 LangSmith로 추적을 보내지 않게(.env보다 먼저, dotenv는 이미 있는 값을 덮지 않음)

import pytest

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path_factory, monkeypatch):
    """모든 테스트에서 캐시(기사 본문·공모전 상세·이슈 요약 저장분)를 임시 폴더로: 운영 data/cache에 쓰지도, 거기서 읽지도 않게."""
    from src import config
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path_factory.mktemp("cache"))


@pytest.fixture(autouse=True)
def _no_real_slack(monkeypatch):
    """테스트는 실제 슬랙에 닿지 않는다. 개발 PC의 .env 토큰으로 채널을 조회해 그 PC에서만 통과하던 테스트가 있었다(2026-12-18, 새 PC에서 실패).
    슬랙이 필요한 테스트는 가짜 클라이언트를 넘기거나 이 함수들을 다시 지정한다."""
    from src.rag import indexer
    monkeypatch.setattr(indexer, "slack_client", lambda: None)
    monkeypatch.setattr(indexer, "_channel_ids", {})
    monkeypatch.setenv("SLACK_BOT_TOKEN", "")
    from src import tracing                                     # LangSmith 월 한도 멈춤 상태도 테스트마다 새로(실제 data/의 기록을 읽지 않음)
    monkeypatch.setattr(tracing, "_pause", {"until": None, "loaded": True})


@pytest.fixture
def fixtures():
    return FIX


@pytest.fixture(autouse=True)
def _isolated_checkpoint_db(tmp_path, monkeypatch):
    """질문 처리가 스레드 사용 시각을 기록하므로(thread_memory.touch) 운영 대화 기억 파일을 건드리지 않게 한다."""
    from src import config
    monkeypatch.setattr(config, "CHECKPOINT_DB", tmp_path / "checkpoints.sqlite")


@pytest.fixture
def tmp_data(tmp_path, monkeypatch):
    """data/ 를 건드리지 않도록 상태·캐시 경로를 임시 폴더로 바꾼다."""
    from src import config
    from src.rag import indexer
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(config, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(config, "CHROMA_DIR", tmp_path / "chroma")          # 운영 벡터스토어를 건드리지 않도록
    # 테스트가 실제 슬랙·시트·네트워크에 닿지 않게 한다(봇이 채널에 초대되면 결과가 달라지는 문제 방지).
    monkeypatch.setattr(indexer, "refresh_if_stale", lambda name: False)
    from src.sources import feeds
    def _no_network(feed):
        raise RuntimeError("테스트에서는 RSS 네트워크를 쓰지 않습니다")
    monkeypatch.setattr(feeds, "_fetch", _no_network)            # RSS 직접 수집도 테스트에서는 막는다(개별 테스트가 필요하면 다시 지정)
    monkeypatch.setattr(feeds, "_last_try", {})
    from src.sources import web
    monkeypatch.setattr(web, "fetch_html", lambda *a, **k: None)   # 공모전 상세 페이지도 읽지 않는다(질문 때 바로 읽는 경로가 있음)
    for sub in ("articles", "contests", "search"):
        (tmp_path / "cache" / sub).mkdir(parents=True)
    return tmp_path
