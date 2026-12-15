"""봇 제어판(구글 시트 'AILAB 봇 제어판'의 '제어' 탭) 스위치.

탭 형식: 키 | 항목 | 켜짐(TRUE/FALSE) | 설명. emergency_stop이 켜져 있으면 모든 키가 꺼진 것으로 본다.
봇이 보는 키: bot_answer(질문 답변), bot_digest(정기 소식 게시), contest_send(공모전 게시), coding_send(코딩 문제 게시), bot_trace(질문 처리의 LangSmith 추적). Apps Script는 같은 탭의 다른 키를 본다(app_script/control.gs).

CONTROL_SHEET_CSV(.env)가 없으면 제어판을 쓰지 않는다(전부 켜짐).
읽기에 실패하면 마지막으로 읽은 값을 그대로 쓴다. 한 번도 읽지 못했으면 켜짐으로 본다(시트 접속 문제로 봇 전체가 멈추지 않게).
"""
from __future__ import annotations

import logging
import threading
import time

from src import config

log = logging.getLogger(__name__)

CACHE_SEC = 60
_lock = threading.Lock()
_state: dict[str, bool] | None = None
_checked = 0.0
_warned = False


def parse(rows: list[dict]) -> dict[str, bool]:
    out = {}
    for r in rows:
        key = (r.get("키") or "").strip()
        if key:
            out[key] = str(r.get("켜짐") or "").strip().upper() == "TRUE"
    return out


def _load() -> dict[str, bool] | None:
    """제어판을 읽는다. 쓰지 않으면 None. 실패하면 예외."""
    url = config.CONTROL_SHEET_CSV
    if not url:
        return None
    from src.sources.sheets import fetch_csv
    return parse(fetch_csv(url))


def current() -> dict[str, bool] | None:
    global _state, _checked, _warned
    with _lock:
        if time.time() - _checked < CACHE_SEC:
            return _state
        _checked = time.time()
        try:
            _state = _load()
            _warned = False
        except Exception as e:                       # 시트 주소는 비밀값처럼 다룬다: 로그에 남기지 않는다
            if not _warned:
                log.warning("제어판을 읽지 못해 %s 값을 씁니다: %s", "마지막으로 읽은" if _state is not None else "기본(켜짐)", type(e).__name__)
                _warned = True
        return _state


def allows(key: str) -> bool:
    c = current()
    if c is None:
        return True
    if c.get("emergency_stop"):
        return False
    return c.get(key, True)          # 행이 없으면 켜짐(봇 쪽 키는 나중에 추가될 수 있다)


def reset() -> None:
    """테스트용: 캐시를 비운다."""
    global _state, _checked, _warned
    with _lock:
        _state, _checked, _warned = None, 0.0, False
