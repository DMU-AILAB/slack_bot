"""슬랙 채널 찾기·기록 읽기와 blocks → 텍스트 변환.

예전에는 수집 스크립트가 채널에 올린 기사 메시지를 여기서 파싱해 색인했지만(2026-12 이전), 지금 기사는 시트에서만 읽는다.
웹훅 메시지는 blocks 중심이므로 blocks를 먼저 읽고, 비어 있으면 text를 쓴다.
"""
import html
import logging

log = logging.getLogger(__name__)


# ---------------------------------------------------------------- blocks → 텍스트
def flatten_blocks(blocks: list[dict] | None) -> tuple[str, list[str], list[str]]:
    """(줄바꿈으로 이은 텍스트, 버튼 URL 목록, 이미지 URL 목록)"""
    lines, urls, images = [], [], []
    for b in blocks or []:
        t = b.get("type")
        if t in ("header", "section"):
            tx = (b.get("text") or {}).get("text")
            if tx:
                lines.append(tx)
            for f in b.get("fields") or []:
                if f.get("text"):
                    lines.append(f["text"])
            acc = b.get("accessory") or {}
            if acc.get("type") == "image" and acc.get("image_url"):     # 공모전 메시지(12/8~): 포스터를 오른쪽 작은 그림으로
                images.append(acc["image_url"])
        elif t == "context":
            parts = [e.get("text", "") for e in b.get("elements") or [] if e.get("text")]
            if parts:
                lines.append(" ".join(parts))
        elif t == "actions":
            for e in b.get("elements") or []:
                if e.get("url"):
                    urls.append(e["url"])
        elif t == "image" and b.get("image_url"):
            images.append(b["image_url"])
    return "\n".join(lines), urls, images


def message_text(msg: dict) -> str:
    text, _, _ = flatten_blocks(msg.get("blocks"))
    return html.unescape(text if text.strip() else (msg.get("text") or ""))


# ---------------------------------------------------------------- 수집기
def find_channel_id(client, name: str) -> str | None:
    """채널 ID는 코드에 쓰지 않고 이름으로 조회한다."""
    cursor = None
    while True:
        res = client.conversations_list(types="public_channel,private_channel", limit=200,
                                        cursor=cursor, exclude_archived=True)
        for c in res.get("channels", []):
            if c.get("name") == name:
                return c["id"]
        cursor = (res.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            return None


def fetch_history(client, channel_id: str, oldest: str | float = 0):
    """conversations.history를 next_cursor가 없을 때까지 돌며 메시지를 낸다."""
    cursor = None
    while True:
        res = client.conversations_history(channel=channel_id, oldest=str(oldest), limit=200, cursor=cursor)
        yield from res.get("messages", [])
        cursor = (res.get("response_metadata") or {}).get("next_cursor")
        if not (res.get("has_more") and cursor):
            return
