"""슬랙 채널 이름 → ID 찾기. 채널 ID는 코드에 쓰지 않고 시작할 때 이름으로 조회한다.

예전에는 수집 스크립트가 채널에 올린 메시지를 여기서 읽어 색인했지만(2026-12 이전), 지금 자료는 시트에서만 읽는다.
"""


def find_channel_id(client, name: str) -> str | None:
    """채널 목록을 끝까지(next_cursor) 넘기며 이름이 같은 채널의 ID를 찾는다. 없으면 None."""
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
