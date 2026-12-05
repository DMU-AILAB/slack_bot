"""MCP 서버(stdio). 봇이 자식 프로세스로 띄워 도구를 호출한다.  단독 실행: python mcp_server.py

도구는 src/toolbox/impl.py 의 함수를 그대로 노출한다. 쓰기 도구(add_reminder, cancel_reminder)는 봇이
실행 전에 요청한 사람의 승인을 받는다(src/toolbox/impl.py 의 DANGEROUS).
"""
import sys

from src import testmode

testmode.apply(sys.argv)     # 봇이 --test 로 실행됐다면 같은 환경변수(BOT_DATA_DIR 등)를 이어받는다

from fastmcp import FastMCP

from src.toolbox import impl

mcp = FastMCP("ailab-bot-tools")


@mcp.tool
def search_contests(query: str, limit: int = 5, only_open: bool = True) -> list[dict]:
    """공모전을 의미 검색한다. 제목, 링크, 마감일, 남은 일수를 돌려준다."""
    return impl.search_contests(query, limit, only_open)


@mcp.tool
def days_left(query: str) -> dict:
    """공모전 하나를 이름이나 activity_id로 찾아 마감일과 마감까지 남은 일수를 돌려준다."""
    return impl.days_left(query)


@mcp.tool
def recent_news(topic: str = "", days: int = 7, limit: int = 5) -> list[dict]:
    """최근 AI 기사의 제목, 매체, 날짜, 링크를 돌려준다. topic을 주면 그 주제와 가까운 기사만."""
    return impl.recent_news(topic, days, limit)


@mcp.tool
def list_reminders(user_hash: str) -> list[dict]:
    """사용자가 설정한 마감 알림 목록."""
    return impl.list_reminders(user_hash)


@mcp.tool
def add_reminder(activity_id: str, days_before: int, user_hash: str, channel: str, thread_ts: str) -> dict:
    """[승인 필요] 공모전 마감 N일 전에 같은 스레드로 알림을 보내도록 저장한다."""
    return impl.add_reminder(activity_id, days_before, user_hash, channel, thread_ts)


@mcp.tool
def cancel_reminder(reminder_id: int, user_hash: str) -> dict:
    """[승인 필요] 사용자의 마감 알림 하나를 취소한다."""
    return impl.cancel_reminder(reminder_id, user_hash)


if __name__ == "__main__":
    mcp.run(show_banner=False, log_level="WARNING")
