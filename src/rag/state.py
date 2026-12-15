"""data/state.json: 마지막 갱신·수집 시각 (상세구현명세서 5.3)."""
from datetime import datetime

from src import config
from src.common.files import read_json, write_json
from src.common.text import KST, kst_now


def load() -> dict:
    return read_json(config.STATE_FILE) or {"refresh": {}}


def save(state: dict) -> None:
    write_json(config.STATE_FILE, state, indent=1)


def mark_refreshed(channel: str) -> None:
    s = load()
    s.setdefault("refresh", {})[channel] = kst_now().isoformat()
    s["last_refresh"] = s["refresh"][channel]
    save(s)


def last_refresh(channel: str) -> datetime | None:
    v = load().get("refresh", {}).get(channel)
    return datetime.fromisoformat(v).astimezone(KST) if v else None


def is_stale(channel: str, minutes: int = config.REFRESH_INTERVAL_MIN) -> bool:
    t = last_refresh(channel)
    return t is None or (kst_now() - t).total_seconds() > minutes * 60
