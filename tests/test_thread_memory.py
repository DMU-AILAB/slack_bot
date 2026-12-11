"""오래된 스레드의 대화 기억만 지우는지, 수상작 페이지 본문이 상태에 남지 않는지 확인."""
import sqlite3

from langgraph.checkpoint.sqlite import SqliteSaver

from src import thread_memory
from src.contest import winners

DAY = 86400


def _db_with_threads(path, threads):
    conn = sqlite3.connect(str(path))
    saver = SqliteSaver(conn)
    saver.setup()
    for tid in threads:
        conn.execute("INSERT INTO checkpoints (thread_id, checkpoint_ns, checkpoint_id, type, checkpoint, metadata) VALUES (?, '', ?, 'json', x'00', x'00')", (tid, tid + "-1"))
        conn.execute("INSERT INTO writes (thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, type, value) VALUES (?, '', ?, 't', 0, 'c', 'json', x'00')", (tid, tid + "-1"))
    conn.commit()
    conn.close()


def _threads(path):
    with sqlite3.connect(str(path)) as c:
        return {r[0] for r in c.execute("SELECT DISTINCT thread_id FROM checkpoints")}, {r[0] for r in c.execute("SELECT DISTINCT thread_id FROM writes")}


def test_prune_removes_only_stale_threads(tmp_path):
    db = tmp_path / "cp.sqlite"
    _db_with_threads(db, ["C1:old", "C1:new"])
    now = 1_000 * DAY
    thread_memory.touch("C1:old", db, now=now - 8 * DAY)
    thread_memory.touch("C1:new", db, now=now - 1 * DAY)
    assert thread_memory.prune(db, ttl_days=7, now=now, vacuum=True) == 1
    assert _threads(db) == ({"C1:new"}, {"C1:new"})


def test_prune_keeps_untracked_threads_until_ttl(tmp_path):
    """이 기능 이전에 생긴 스레드는 처음 본 시각부터 TTL을 센다(바로 지우지 않음)."""
    db = tmp_path / "cp.sqlite"
    _db_with_threads(db, ["C1:legacy"])
    now = 1_000 * DAY
    assert thread_memory.prune(db, ttl_days=7, now=now) == 0
    assert thread_memory.prune(db, ttl_days=7, now=now + 8 * DAY) == 1
    assert _threads(db) == (set(), set())


def test_prune_without_db_is_noop(tmp_path):
    assert thread_memory.prune(tmp_path / "none.sqlite") == 0


def test_winners_pages_are_slimmed_after_extract(monkeypatch):
    monkeypatch.setattr(winners.llm, "generate_json", lambda *a, **k: {"entries": []})
    body = "제3회 공모전 결과\n대상은 한빛팀의 '스마트 온실 제어'가 받았다.\n" + "가" * 50_000
    s = {"pages": [{"url": "https://a.kr/1", "title": "결과", "text": body, "focus": body[:2000]}], "entries": [], "extracted_urls": []}
    out = winners.step_extract(s)
    assert out["entries"] and out["entries"][0]["work"] == "스마트 온실 제어"
    assert out["pages"] == [{"url": "https://a.kr/1", "title": "결과"}]


def test_winners_page_text_is_capped(monkeypatch):
    monkeypatch.setattr(winners.web, "fetch_html", lambda url: "<html>" + "나" * 100_000 + "</html>")
    monkeypatch.setattr(winners.web, "html_to_text", lambda h: "나" * 100_000)
    out = winners.step_read_pages({"pages": [], "to_read": [{"url": "https://a.kr/2", "title": "t", "snippet": ""}]})
    assert len(out["pages"][0]["text"]) == winners.PAGE_TEXT_LIMIT


def test_news_warm_can_be_disabled(monkeypatch):
    import app
    calls = []
    monkeypatch.setattr(app, "warm_news_cache", lambda sem: calls.append("warm"))
    monkeypatch.setattr(app.tool_client, "warm", lambda: calls.append("mcp"))
    monkeypatch.setattr(app.config, "NEWS_WARM_ENABLED", False)
    app.prepare_after_start(None, delay_sec=0)
    assert calls == ["mcp"]          # 이슈 요약 미리 만들기는 건너뛰고 MCP 서버만 준비
    monkeypatch.setattr(app.config, "NEWS_WARM_ENABLED", True)
    app.prepare_after_start(None, delay_sec=0)
    assert calls == ["mcp", "warm", "mcp"]
