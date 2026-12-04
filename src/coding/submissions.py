"""슬랙 스레드의 제출 코드 추출(순수 함수). 사용자별로 **마지막 코드 블록 하나**만 채점 대상으로 삼는다."""
import html
import re

_BLOCK = re.compile(r"```(.*?)```", re.S)
_LANG_LINE = re.compile(r"^[ \t]*(python3?|py3?)[ \t]*\r?\n", re.I)


def extract_code(text: str) -> str | None:
    """메시지 텍스트에서 마지막 코드 블록(```)의 내용. 없거나 비어 있으면 None.

    - 슬랙은 &, <, > 를 &amp; &lt; &gt; 로 바꿔 보내므로 되돌린다.
    - 첫 줄이 언어 표시(python 등)뿐이면 버린다(슬랙은 언어 지정을 지원하지 않아 코드 첫 줄로 들어옴).
    - 한 줄짜리 `인라인 코드`는 제출로 보지 않는다.
    """
    blocks = _BLOCK.findall(text or "")
    if not blocks:
        return None
    body = html.unescape(blocks[-1])
    body = _LANG_LINE.sub("", body, count=1).strip("\r\n")
    body = body.replace("\r\n", "\n").rstrip()
    return body if body.strip() else None


def last_submissions(messages: list[dict], root_ts: str, bot_user_id: str = "") -> dict[str, dict]:
    """스레드 메시지(루트 포함)에서 사용자별 마지막 코드. {user: {"code","ts","edited"}}.

    봇·앱 메시지와 루트(알림)는 제외한다. 코드가 없는 메시지는 건너뛰므로, 코드를 올린 뒤 일반 댓글을 달아도
    앞의 코드가 유지된다. 수정된 메시지는 conversations.replies가 수정 후 내용을 주므로 그대로 쓰면 된다.
    """
    out: dict[str, dict] = {}
    for m in sorted(messages, key=lambda x: float(x.get("ts", 0))):
        user = m.get("user")
        if m.get("ts") == root_ts or not user or user == bot_user_id or m.get("bot_id"):
            continue
        code = extract_code(m.get("text", ""))
        if code:
            out[user] = {"code": code, "ts": m["ts"], "edited": bool(m.get("edited"))}
    return out
