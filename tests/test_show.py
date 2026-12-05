"""index.py --show 의 요약 출력: 출처별 Document 수·청크 수·metadata가 보이는지."""
from datetime import date, datetime

from langchain_core.embeddings import DeterministicFakeEmbedding

from src.common.text import KST
from src.rag import show, store
from src.rag.indexer import contest_docs
from src.sources.sheets import ContestRow


def test_show_summarizes_documents_chunks_and_metadata(tmp_data, monkeypatch):
    from src import config
    monkeypatch.setattr(config, "CHROMA_DIR", tmp_data / "chroma")
    monkeypatch.setattr(store, "HASH_FILE", tmp_data / "cache" / "index_hash.json")
    monkeypatch.setattr(store, "embeddings", lambda: DeterministicFakeEmbedding(size=16))
    store.get_store.cache_clear()
    r = ContestRow("1", "의료 데이터 해커톤", "https://linkareer.com/activity/1", datetime(2026, 12, 1, tzinfo=KST), None, date(2026, 12, 20), "sheet", host="서울대병원")
    r2 = ContestRow("2", "AI 영상 공모전", "https://linkareer.com/activity/2", datetime(2026, 12, 1, tzinfo=KST), None, date(2026, 12, 25), "sheet")
    store.upsert_changed("contest", [d for x in (r, r2) for d in contest_docs(x, None)])
    out = show.show("contest", samples=1)
    assert "Document 2개" in out and "청크" in out and "링커리어: Document 2개" in out
    assert "overview" in out and "metadata:" in out and "https://linkareer.com/activity/" in out
    assert "소식" not in out                                              # 채널을 고르면 그 채널만
    store.get_store.cache_clear()
