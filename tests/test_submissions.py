from src.coding.submissions import extract_code, last_submissions


def test_extract_code_handles_language_tag_escapes_and_last_block():
    assert extract_code("```python\ndef solution(a):\n    return a &lt; 3\n```") == "def solution(a):\n    return a < 3"
    assert extract_code("```py\nx = 1```") == "x = 1"
    assert extract_code("```def solution(a):\n    return a```") == "def solution(a):\n    return a"       # 언어 표시가 없는 한 줄 시작
    assert extract_code("먼저 이렇게 했는데\n```\nprint(1)\n```\n수정:\n```\nprint(2)\n```") == "print(2)"      # 마지막 블록
    assert extract_code("a &amp;&amp; b → ```x = 1 &gt; 0```") == "x = 1 > 0"
    assert extract_code("```Python3\r\nx = 1\r\n```") == "x = 1"


def test_extract_code_ignores_inline_code_and_empty_blocks():
    assert extract_code("`print(1)` 이렇게 하면 되나요?") is None
    assert extract_code("코드 없음") is None
    assert extract_code("```\n\n```") is None
    assert extract_code("") is None and extract_code(None) is None


def _m(ts, user, text, **kw):
    return {"ts": ts, "user": user, "text": text, **kw}


def test_last_submission_per_user_ignores_bots_root_and_comments():
    msgs = [
        _m("100.0", "UBOT", "📘 본문", bot_id="B1"),
        _m("101.0", "U1", "```\nprint(1)\n```"),
        _m("102.0", "U2", "```\nprint('b')\n```"),
        _m("103.0", "U1", "```\nprint(2)\n```", edited={"user": "U1", "ts": "104.0"}),       # 수정된 최종 내용
        _m("104.0", "U1", "이게 맞을까요?"),                                                   # 코드 없는 댓글은 앞의 코드를 지우지 않음
        _m("105.0", "UBOT", "```\nprint('bot')\n```"),                                      # 봇 자신
        _m("106.0", "U3", "그냥 구경", ),
        _m("107.0", "UX", "```\nprint('app')\n```", bot_id="B2"),                           # 다른 앱
    ]
    out = last_submissions(msgs, root_ts="100.0", bot_user_id="UBOT")
    assert set(out) == {"U1", "U2"}
    assert out["U1"]["code"] == "print(2)" and out["U1"]["edited"] is True and out["U2"]["code"] == "print('b')"


def test_messages_are_ordered_by_time_not_by_list_order():
    msgs = [_m("205.0", "U1", "```\nnew\n```"), _m("201.0", "U1", "```\nold\n```")]
    assert last_submissions(msgs, "200.0")["U1"]["code"] == "new"
