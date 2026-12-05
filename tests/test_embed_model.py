"""임베딩 모델이 바뀌면 인덱스를 자동으로 처음부터 다시 만드는지(옛 벡터를 섞어 쓰지 않는지) 확인한다."""
import pytest
from langchain_core.embeddings import DeterministicFakeEmbedding

from src import config
from src.rag import indexer, state, store


@pytest.fixture
def seeded(tmp_data, monkeypatch):
    monkeypatch.setattr(store, "HASH_FILE", tmp_data / "cache" / "index_hash.json")
    monkeypatch.setattr(store, "embeddings", lambda: DeterministicFakeEmbedding(size=16))
    monkeypatch.setattr(config, "EMBED_MODEL", "model-a")
    store.get_store.cache_clear()
    store.upsert_changed("contest", [("d1", "공모전 하나", {"section": "overview"})])
    state.mark_refreshed("contest")
    yield tmp_data
    store.get_store.cache_clear()


def _count() -> int:
    return len(store.get_store("contest").get()["ids"])


def test_first_run_without_stamp_only_records_current_model(seeded):
    assert store.stamped_embed_model() is None
    assert indexer.ensure_embedding_model() is False                  # 기능 이전에 만든 인덱스는 지우지 않는다
    assert store.stamped_embed_model() == "model-a" and _count() == 1


def test_same_model_keeps_index(seeded):
    indexer.ensure_embedding_model()
    assert indexer.ensure_embedding_model() is False
    assert _count() == 1 and state.last_refresh("contest") is not None


def test_changed_model_wipes_vectors_hashes_and_state(seeded, monkeypatch):
    indexer.ensure_embedding_model()
    monkeypatch.setattr(config, "EMBED_MODEL", "model-b")
    assert indexer.ensure_embedding_model() is True
    assert store.stamped_embed_model() == "model-b"
    assert _count() == 0                                              # 옛 벡터가 남지 않는다
    assert not store.HASH_FILE.exists()                               # 해시가 남으면 '바뀐 문서 없음'으로 건너뛴다
    assert state.is_stale("contest")                                  # 다음 갱신이 전부 다시 읽도록
    assert indexer.ensure_embedding_model() is False                  # 한 번만 다시 만든다
    assert store.upsert_changed("contest", [("d1", "공모전 하나", {"section": "overview"})]) == (1, 1)


def test_refresh_channel_runs_the_check_first(seeded, monkeypatch):
    indexer.ensure_embedding_model()
    monkeypatch.setattr(config, "EMBED_MODEL", "model-b")
    monkeypatch.setitem(indexer.CHANNELS, "contest", lambda: "ok")
    assert indexer.refresh_channel("contest") == (True, "ok")
    assert store.stamped_embed_model() == "model-b" and _count() == 0
