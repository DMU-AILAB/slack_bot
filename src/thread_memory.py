"""스레드별 대화 기억(LangGraph 체크포인트) 정리.

체크포인트 DB에는 스레드마다 마지막으로 쓴 시각이 없으므로, 같은 DB에 작은 표(thread_seen)를 두고 질문을 처리할 때마다 기록한다.
TTL(기본 7일) 동안 쓰지 않은 스레드의 체크포인트만 지운다. 운영 중에도 파일이 끝없이 커지지 않게 하려는 것.
"""
from __future__ import annotations

import logging
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from src import config

log = logging.getLogger(__name__)


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=30)
    conn.execute("CREATE TABLE IF NOT EXISTS thread_seen (thread_id TEXT PRIMARY KEY, last_used REAL NOT NULL)")
    return conn


def touch(thread_id: str, path: Path | None = None, now: float | None = None) -> None:
    """이 스레드를 방금 썼다고 기록한다. 실패해도 답변에는 영향을 주지 않는다."""
    try:
        with closing(_connect(path or config.CHECKPOINT_DB)) as conn, conn:
            conn.execute("INSERT INTO thread_seen VALUES (?, ?) ON CONFLICT(thread_id) DO UPDATE SET last_used = excluded.last_used",
                         (thread_id, now if now is not None else time.time()))
    except sqlite3.Error:
        log.exception("스레드 사용 시각 기록 실패")


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def prune(path: Path | None = None, ttl_days: float | None = None, now: float | None = None, vacuum: bool = False) -> int:
    """TTL 동안 쓰지 않은 스레드의 체크포인트를 지우고, 지운 스레드 수를 돌려준다.
    사용 시각 기록이 없는 스레드(이 기능 이전에 생긴 것)는 지금 처음 본 것으로 기록해 TTL 뒤에 지운다.
    vacuum=True면 파일 크기도 줄인다(다른 연결이 쓰는 중이 아닐 때, 즉 시작 시에만)."""
    path = path or config.CHECKPOINT_DB
    if not path.exists():
        return 0
    now = now if now is not None else time.time()
    cutoff = now - (ttl_days if ttl_days is not None else config.CHECKPOINT_TTL_DAYS) * 86400
    with closing(_connect(path)) as conn, conn:
        tables = _tables(conn) & {"checkpoints", "writes"}
        if "checkpoints" not in tables:
            return 0
        conn.execute("INSERT OR IGNORE INTO thread_seen SELECT DISTINCT thread_id, ? FROM checkpoints", (now,))
        old = [r[0] for r in conn.execute("SELECT thread_id FROM thread_seen WHERE last_used < ?", (cutoff,))]
        for tid in old:
            for t in tables:
                conn.execute(f"DELETE FROM {t} WHERE thread_id = ?", (tid,))
            conn.execute("DELETE FROM thread_seen WHERE thread_id = ?", (tid,))
    if old:
        log.info("오래된 대화 기억 정리: 스레드 %d개", len(old))
    if vacuum and old:
        conn = sqlite3.connect(str(path), timeout=30)
        try:
            conn.execute("VACUUM")
        finally:
            conn.close()
    return len(old)
