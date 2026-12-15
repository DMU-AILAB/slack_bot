"""정해진 시각에 채널에 올리는 기능(정기 소식·공모전·코딩 문제)의 공통 부품.

- 게시 시각: 정해진 요일의 HH:MM 이후 late_min분 안이면 올릴 때(봇이 늦게 켜져도 그 안이면 따라잡는다)
- 채널 확인: 오래 걸리는 준비(요약 등) 전에 채널을 찾고 봇이 들어가 있는지 확인한다
"""
import logging
from datetime import datetime, timedelta

from src.sources import slack_history

log = logging.getLogger(__name__)


class NotInChannel(RuntimeError):
    """봇이 채널에 없거나 채널을 찾지 못해 올릴 수 없다(2026-12-14: 요약을 28분 만든 뒤에야 not_in_channel로 실패했다)."""


def slot_on(day: datetime, at: tuple[int, int]) -> datetime:
    return day.replace(hour=at[0], minute=at[1], second=0, microsecond=0)


def in_window(now: datetime, at: tuple[int, int], weekdays, late_min: int) -> bool:
    """오늘이 올리는 요일이고, 올리는 시각 이후 late_min분 안인가."""
    if now.weekday() not in weekdays:
        return False
    start = slot_on(now, at)
    return start <= now <= start + timedelta(minutes=late_min)


def previous_slot(now: datetime, at: tuple[int, int], weekdays) -> datetime:
    """직전 올리는 날(오늘 제외)의 게시 시각. 월요일이면 금요일."""
    d = now - timedelta(days=1)
    while d.weekday() not in weekdays:
        d -= timedelta(days=1)
    return slot_on(d, at)


def require_member(client, cid: str | None, name: str, what: str) -> str:
    """채널 ID를 돌려준다. 채널이 없거나 봇이 들어가 있지 않으면 NotInChannel.
    확인 요청 자체가 실패하면(권한·일시 오류) 막지 않고 게시 단계에 맡긴다."""
    if not cid:
        raise NotInChannel(f"채널 '{name}'를 찾지 못했습니다(채널 이름·봇 초대 확인)")
    info = getattr(client, "conversations_info", None)
    if info is None:
        return cid
    try:
        ch = info(channel=cid)["channel"]
    except Exception as e:
        log.warning("%s 사전 확인 실패(게시 단계에서 다시 확인): %s", what, e)
        return cid
    if ch.get("is_member") is False:
        raise NotInChannel(f"봇이 채널 '{name}'에 없습니다. 채널에서 /invite 로 봇을 초대하세요")
    return cid


def channel_for(client, name: str, what: str) -> str:
    """채널 이름 → 확인된 채널 ID."""
    return require_member(client, slack_history.find_channel_id(client, name), name, what)
