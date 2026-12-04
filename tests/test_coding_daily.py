import threading
from datetime import datetime

import pytest

from src import config
from src.common.text import KST
from src.coding import daily, sandbox
from src.coding.problems import Problem

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=KST)


def notice_text(pid, title):
    return (f"오늘의 프로그래머스 문제  -  1\n*`레벨 0`*  <https://school.programmers.co.kr/learn/courses/30/lessons/{pid}|{pid}번 : {title}>\n"
            "참여 인원 : *1,000명*\t정답률 : *90.00%*\t전송일 : *26/12/07*")


class FakeSlack:
    def __init__(self):
        self.history, self.replies, self.posts, self.users = [], {}, [], {}
    def auth_test(self): return {"user_id": "UBOT"}
    def conversations_list(self, **kw): return {"channels": [{"id": "C1", "name": config.CHANNEL_NAMES["coding"]}]}
    def conversations_history(self, channel, oldest="0", limit=200, cursor=None):
        return {"messages": [m for m in self.history if float(m["ts"]) > float(oldest)]}
    def conversations_replies(self, channel, ts, limit=200, cursor=None): return {"messages": self.replies.get(ts, [])}
    def chat_postMessage(self, **kw):
        self.posts.append(kw); return {"ts": f"9{len(self.posts):03d}.0"}
    def users_info(self, user):
        if user not in self.users: raise RuntimeError("missing_scope")
        return {"user": {"profile": {"display_name": self.users[user]}}}


def add_notice(c, ts, pid, title):
    c.history.append({"ts": ts, "text": notice_text(pid, title)})


def prob(pid, kind="function", examples=True):
    ex = [{"args": [1, 2], "expected": 3}, {"args": [5, 5], "expected": 10}] if examples else []
    return Problem(platform="programmers", problem_id=pid, title=f"문제{pid}", url=f"https://school.programmers.co.kr/learn/courses/30/lessons/{pid}",
                   statement="두 수를 더하세요.", examples=ex, kind=kind, params=["a", "b"])


@pytest.fixture
def env(tmp_data, monkeypatch):
    monkeypatch.setattr(daily.indexer, "channel_id", lambda key: "C1")
    problems = {"100": prob("100"), "101": prob("101"), "102": prob("102", kind="sql"), "103": prob("103", examples=False)}
    monkeypatch.setattr(daily, "load_problem", lambda plat, pid, title, url: problems[pid])
    monkeypatch.setattr(daily, "solve_privately", lambda p: ("두 수를 더한다", "def solution(a, b):\n    return a + b", True))
    monkeypatch.setattr(daily.generate, "hints_from_solution", lambda p, approach: "힌트 1: 더하기\n핵심 개념: 덧셈")
    monkeypatch.setattr(daily.generate, "hints", lambda p: "힌트 1: 일반\n핵심 개념: 일반")
    monkeypatch.setattr(config, "CODING_DAILY_PLATFORMS", ("programmers",))
    monkeypatch.setattr(daily, "FIRST_RUN_LOOKBACK_DAYS", 10**5)        # 가짜 알림의 ts(1000.0 등)가 조회 범위에 들어오도록
    return FakeSlack()


def grade_ok_fake(monkeypatch):
    """도커 없이: 'a + b'가 들어 있는 코드는 통과, 아니면 실패."""
    def fake(kind, code, examples):
        good = "a + b" in code
        return [sandbox.RunResult(i, good, None, ex["expected"], "" if good else "") for i, ex in enumerate(examples)]
    monkeypatch.setattr(daily.sandbox, "run_examples", fake)


def test_first_run_posts_body_and_hint_for_latest_notice_only(env):
    add_notice(env, "1000.0", "100", "옛 문제"); add_notice(env, "2000.0", "101", "최신 문제")
    daily.tick(env, threading.Lock(), now=NOW)
    assert [p["thread_ts"] for p in env.posts] == ["2000.0", "2000.0"]                       # 알림의 스레드에, 본문과 힌트 두 개
    assert "오늘의 문제 본문" in env.posts[0]["text"] and "solution(1, 2)  →  3" in env.posts[0]["text"]
    assert "마지막 코드 블록" in env.posts[0]["text"] and "💡 *힌트*" in env.posts[1]["text"]
    st = daily.load_state()
    assert st["cursor"] == "2000.0" and st["threads"]["C1:2000.0"]["status"] == "published" and "C1:1000.0" not in st["threads"]


def test_sql_and_no_example_problems_are_skipped_silently(env):
    add_notice(env, "1000.0", "102", "SQL 문제")
    daily.tick(env, threading.Lock(), now=NOW)
    assert env.posts == [] and daily.load_state()["threads"]["C1:1000.0"]["status"] == "skipped"
    add_notice(env, "2000.0", "103", "예시 없음")
    daily.tick(env, threading.Lock(), now=NOW)
    assert env.posts == [] and daily.load_state()["threads"]["C1:2000.0"]["reason"] == "입출력 예시가 없음"


def test_next_notice_grades_last_code_per_user_and_reveals_answer(env, monkeypatch):
    grade_ok_fake(monkeypatch)
    env.users = {"U1": "철수", "U2": "영희"}
    add_notice(env, "1000.0", "100", "첫 문제")
    daily.tick(env, threading.Lock(), now=NOW)
    env.posts.clear()
    env.replies["1000.0"] = [
        {"ts": "1000.0", "text": "알림", "bot_id": "B0"},
        {"ts": "1001.0", "user": "U1", "text": "```\ndef solution(a, b):\n    return a - b\n```"},
        {"ts": "1002.0", "user": "U1", "text": "```python\ndef solution(a, b):\n    return a + b\n```", "edited": {}},       # 마지막 코드만 채점
        {"ts": "1003.0", "user": "U2", "text": "```\ndef solution(a, b):\n    return a * b\n```"},
        {"ts": "1004.0", "user": "U3", "text": "코드 없이 댓글만"},
    ]
    add_notice(env, "3000.0", "101", "둘째 문제")
    daily.tick(env, threading.Lock(), now=NOW)
    result = next(p for p in env.posts if "채점 결과" in p["text"])
    assert result["thread_ts"] == "1000.0"                                                    # 직전 문제의 스레드에
    assert "• 철수 — ✅ 예시 2/2 통과 · 누적 정답 1" in result["text"] and "• 영희 — ❌ 예시 0/2 통과" in result["text"] and "누적 정답 0" in result["text"]
    assert "<@" not in result["text"] and "U3" not in result["text"] and "사용자" not in result["text"]      # 멘션 없음, 코드 없는 사람은 제외
    reveal = next(p for p in env.posts if "봇의 풀이" in p["text"])
    assert "return a + b" in reveal["text"] and reveal["thread_ts"] == "1000.0"
    assert any(p["thread_ts"] == "3000.0" and "오늘의 문제 본문" in p["text"] for p in env.posts)           # 새 문제도 올라감
    assert daily.load_state()["threads"]["C1:1000.0"]["status"] == "closed"


def test_cumulative_score_counts_each_problem_once_and_across_problems(env, monkeypatch):
    grade_ok_fake(monkeypatch)
    env.users = {"U1": "철수"}
    good = {"ts": "1001.0", "user": "U1", "text": "```\ndef solution(a, b):\n    return a + b\n```"}
    add_notice(env, "1000.0", "100", "첫"); daily.tick(env, threading.Lock(), now=NOW)
    env.replies["1000.0"] = [good]
    add_notice(env, "3000.0", "101", "둘째"); daily.tick(env, threading.Lock(), now=NOW)
    env.replies["3000.0"] = [{**good, "ts": "3001.0"}]
    add_notice(env, "5000.0", "100", "셋째(같은 번호 재출제)"); daily.tick(env, threading.Lock(), now=NOW)
    last = [p for p in env.posts if "채점 결과" in p["text"]][-1]
    assert "누적 정답 2" in last["text"]                                                       # 두 문제를 맞힘
    daily.tick(env, threading.Lock(), now=NOW)
    assert len([p for p in env.posts if "채점 결과" in p["text"]]) == 2                          # 다시 돌려도 중복 채점 없음


def test_no_submissions_and_unverified_solution(env, monkeypatch):
    monkeypatch.setattr(daily, "solve_privately", lambda p: ("", "def solution(a, b):\n    return 0", False))
    add_notice(env, "1000.0", "100", "첫"); daily.tick(env, threading.Lock(), now=NOW)
    assert "일반 힌트만" in env.posts[1]["text"] and "일반" in env.posts[1]["text"]                  # 검증 못 했으면 일반 힌트
    env.replies["1000.0"] = []
    add_notice(env, "3000.0", "102", "SQL"); daily.tick(env, threading.Lock(), now=NOW)             # 다음 문제가 SQL이어도 직전 문제는 마감
    texts = " ".join(p["text"] for p in env.posts)
    assert "제출된 코드가 없었습니다" in texts and "정답은 공개하지 않습니다" in texts and "return 0" not in texts


def test_missed_notices_while_bot_was_down_are_not_all_published(env):
    add_notice(env, "1000.0", "100", "첫"); daily.tick(env, threading.Lock(), now=NOW)
    env.posts.clear()
    add_notice(env, "3000.0", "101", "둘째"); add_notice(env, "4000.0", "100", "셋째")             # 꺼져 있는 동안 두 개가 올라옴
    daily.tick(env, threading.Lock(), now=NOW)
    st = daily.load_state()["threads"]
    assert st["C1:3000.0"]["status"] == "skipped" and st["C1:4000.0"]["status"] == "published"
    assert not any(p["thread_ts"] == "3000.0" for p in env.posts)


def test_dry_run_posts_and_saves_nothing(env):
    add_notice(env, "1000.0", "100", "첫")
    lines = daily.tick(env, threading.Lock(), dry_run=True, now=NOW)
    assert env.posts == [] and len(lines) == 2 and daily.load_state()["cursor"] is None


def test_name_falls_back_to_short_id_when_users_read_scope_is_missing(env):
    scores = {}
    assert daily.display_name(env, "U12345678", scores) == "사용자 …5678"
    env.users = {"U12345678": "철수"}
    assert daily.display_name(env, "U12345678", scores) == "철수" and scores["U12345678"]["name"] == "철수"


def test_real_sandbox_grades_a_correct_and_a_wrong_submission():
    p = prob("100")
    ok, why, n = daily.grade_one(p, "def solution(a, b):\n    return a + b")
    assert ok and n == 2 and why == ""
    ok, why, n = daily.grade_one(p, "def solution(a, b):\n    return a * b")
    assert not ok and n == 0 and "예시 1 불일치" in why
    ok, why, _ = daily.grade_one(p, "def solution(a, b):\n    raise ValueError('x')")
    assert not ok and "오류" in why
    ok, why, _ = daily.grade_one(p, "x" * (config.CODING_MAX_CODE_CHARS + 1))
    assert not ok and "너무 깁니다" in why


def test_statement_display_drops_the_flattened_example_table_but_keeps_explanations():
    st = ("두 수의 차를 return 하세요.\n제한사항\n-50000 ≤ num1 ≤ 50000\n입출력 예\nnum1\nnum2\nresult\n2\n3\n-1\n"
          "입출력 예 설명\n입출력 예 #1\n2 - 3 = -1")
    out = daily.display_statement(st)
    assert "num1\nnum2\nresult" not in out and "제한사항" in out and out.endswith("2 - 3 = -1") and "입출력 예 설명" in out
    assert daily.display_statement("표가 없는 본문") == "표가 없는 본문"
