"""매일 코딩 문제 운영 (프로그래머스부터).

새 문제 알림(Apps Script 웹훅)이 채널에 올라오면 봇이 두 가지를 한다.
  ① 직전 문제 마감 — 그 스레드의 답글에서 사용자별 '마지막 코드 블록'을 모아 예시로 채점하고,
     결과(이름 + 누적 정답 수)와 봇의 검증된 정답을 같은 스레드에 올린다.
  ② 새 문제 준비 — 문제 페이지를 읽어 SQL이거나 예시가 없으면 건너뛰고(아무것도 올리지 않음),
     아니면 비공개로 풀이를 검증한 뒤 알림의 스레드에 본문+입출력 예시와 힌트를 올린다.
제출은 실시간으로 감지하지 않는다. 사람들은 다음 문제가 올라올 때까지 자유롭게 올리고 수정한다.

주의: 채점은 문제 페이지에 있는 입출력 예시만 쓴다. 숨겨진 테스트와 효율성은 확인하지 못하므로
결과는 항상 "예시 통과"로 표시한다. 파이썬만 채점한다.
"""
import html
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta

from src import config, slack_io
from src.coding import generate, sandbox
from src.coding.problems import Problem, load_problem
from src.coding.submissions import last_submissions
from src.common.text import KST, escape_slack, kst_now
from src.rag import indexer
from src.sources import slack_history as sh

log = logging.getLogger(__name__)
MAX_PUBLISH_TRIES = 3
FIRST_RUN_LOOKBACK_DAYS = 3        # 처음 켤 때 이 기간 안의 가장 최근 알림 하나만 다룬다(과거 문제를 쏟아내지 않음)


# ---------------------------------------------------------------- 상태
def _path():
    return config.DATA_DIR / "coding_daily.json"


def load_state() -> dict:
    try:
        st = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    st.setdefault("cursor", None)       # 마지막으로 처리한 알림의 ts
    st.setdefault("threads", {})        # "채널:ts" → 문제별 기록
    st.setdefault("scores", {})         # 사용자 → {"name", "solved": {문제키: 날짜}}
    return st


def save_state(st: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


class Out:
    """슬랙에 쓰는 일을 한 곳으로 모아, 미리보기(dry-run)에서는 쓰지 않고 내용만 모은다."""
    def __init__(self, client, channel: str, dry: bool):
        self.client, self.channel, self.dry, self.log = client, channel, dry, []

    def post(self, thread_ts: str, text: str) -> str:
        first = ""
        for chunk in slack_io.split_message(text):
            self.log.append(chunk)
            if self.dry:
                continue
            r = self.client.chat_postMessage(channel=self.channel, thread_ts=thread_ts, text=chunk,
                                             unfurl_links=False, unfurl_media=False)
            first = first or r["ts"]
        return first or "dry"


# ---------------------------------------------------------------- ① 준비: 비공개 풀이·본문·힌트
def solve_privately(p: Problem) -> tuple[str, str, bool]:
    """올리기 전에 비공개로 풀어 예시로 검증한다. (접근 설명, 코드, 검증 통과 여부).

    기다리는 사람이 없으므로 질문 답변(MAX_REGEN=3)보다 많이 시도한다.
    """
    approach, code, feedback = "", "", None
    for _ in range(config.CODING_PRIVATE_ATTEMPTS):
        approach, code = generate.solve(p, feedback, code)
        if not code:
            feedback = "앞의 응답에 코드가 없었다. ```python 코드블록으로 전체 코드를 다시 써라."
            continue
        res = sandbox.run_examples(p.kind, code, p.examples)
        if res and all(r.passed for r in res):
            return approach, code, True
        i = next((k for k, r in enumerate(res) if not r.passed), 0)
        feedback = generate.feedback_block(res[i], p.examples[i], p.kind) if res else "실행 결과를 읽지 못했다."
    return approach, code, False


def _fmt_example(p: Problem, ex: dict) -> str:
    if p.kind == "stdio":
        return f"입력\n{ex.get('input', '')}\n출력\n{ex.get('expected', '')}"
    args = ", ".join(repr(a) for a in ex.get("args", []))
    return f"solution({args})  →  {ex.get('expected')!r}"


def display_statement(statement: str) -> str:
    """본문에서 '입출력 예' 표(칸마다 줄바꿈되어 읽기 어렵고 아래의 정리된 예시와 중복)를 빼고, '입출력 예 설명'은 남긴다."""
    st = statement or ""
    i = st.find("입출력 예\n")
    j = st.find("입출력 예 설명")
    if i == -1:
        return st.strip()
    head = st[:i].strip()
    return (head + ("\n\n" + st[j:].strip() if j > i else "")).strip()


def compose_body(p: Problem, ent: dict) -> str:
    examples = "\n".join(f"{i}. `{html.escape(_fmt_example(p, ex), quote=False)}`" if p.kind != "stdio"
                         else f"{i}.\n```{html.escape(_fmt_example(p, ex), quote=False)}```"
                         for i, ex in enumerate(p.examples[:6], 1))
    return (f"📘 *오늘의 문제 본문* — <{ent['url']}|{escape_slack(p.title or ent['title'])}>\n\n"
            f"{escape_slack(display_statement(p.statement))}\n\n*입출력 예시*\n{examples}\n\n"
            "✍️ *제출 방법*: 이 스레드에 파이썬 풀이를 *코드 블록*(입력창의 코드 블록 서식)으로 올려 주세요. 예:\n"
            "```\ndef solution(a, b):\n    return a + b\n```\n"
            "다음 문제가 올라올 때까지 메시지를 *수정해도 되고*, 그때 *마지막 코드 블록*만 한꺼번에 채점합니다.\n"
            "_채점은 위 예시 기준이며 숨겨진 테스트와 효율성은 반영되지 않습니다._")


def publish(client, lock, ent: dict, out: Out) -> None:
    p = load_problem(ent["platform"], ent["problem_id"], ent["title"], ent["url"])
    if p.error:
        ent["tries"] = ent.get("tries", 0) + 1
        ent["status"], ent["reason"] = ("skipped" if ent["tries"] >= MAX_PUBLISH_TRIES else "error"), f"문제를 읽지 못함: {p.error}"
        return
    if p.kind not in ("function", "stdio") or not p.examples:
        ent["status"], ent["reason"] = "skipped", "SQL 문제" if p.kind == "sql" else "입출력 예시가 없음"
        log.info("코딩 문제 건너뜀(%s): %s %s", ent["reason"], ent["platform"], ent["problem_id"])
        return
    with lock:                                   # Ollama는 한 번에 하나만 처리하므로 질문 처리와 직렬화
        approach, code, verified = solve_privately(p)
        hint = (generate.hints_from_solution(p, approach) if verified else None) or generate.hints(p)
    out.post(ent["ts"], compose_body(p, ent))
    note = "" if verified else "\n_봇이 이 문제의 풀이를 검증하지 못해 일반 힌트만 드립니다(정답 공개도 없습니다)._"
    out.post(ent["ts"], "💡 *힌트*\n" + escape_slack(generate.tidy_hints(hint)) + note)
    ent.update(status="published", published_at=kst_now().isoformat(),
               solution={"approach": approach, "code": code, "verified": verified}, kind=p.kind)


# ---------------------------------------------------------------- ② 마감: 채점·정답 공개
def _bot_user_id(client) -> str:
    try:
        return client.auth_test().get("user_id", "")
    except Exception:
        return ""


def _replies(client, channel: str, ts: str) -> list[dict]:
    msgs, cursor = [], None
    while True:
        r = client.conversations_replies(channel=channel, ts=ts, limit=200, cursor=cursor)
        msgs += r.get("messages", [])
        cursor = (r.get("response_metadata") or {}).get("next_cursor")
        if not (r.get("has_more") and cursor):
            return msgs


def display_name(client, uid: str, scores: dict) -> str:
    """멘션(@)이 아니라 이름 글자로 표시한다. users:read 권한이 없으면 짧은 ID로 대신한다."""
    rec = scores.setdefault(uid, {"name": "", "solved": {}})
    if rec.get("name"):
        return rec["name"]
    try:
        prof = client.users_info(user=uid)["user"]
        pr = prof.get("profile", {})
        rec["name"] = pr.get("display_name") or pr.get("real_name") or prof.get("real_name") or prof.get("name") or ""
    except Exception as e:
        log.warning("사용자 이름 조회 실패(슬랙 앱에 users:read 권한이 필요): %s", type(e).__name__)
    return rec.get("name") or f"사용자 …{uid[-4:]}"


def _failure_note(p: Problem, results, examples) -> str:
    i = next((k for k, r in enumerate(results) if not r.passed), 0)
    r, ex = results[i], examples[i]
    if r.timed_out:
        return f"예시 {i + 1}에서 시간 초과"
    if r.stderr:
        return f"예시 {i + 1}에서 오류: {escape_slack(r.stderr.strip().splitlines()[-1][:90])}"
    got = repr(r.actual) if p.kind != "stdio" else repr(str(r.actual).strip())
    return f"예시 {i + 1} 불일치 (기대 {str(r.expected)[:40]} / 실제 {got[:40]})"


def grade_one(p: Problem, code: str) -> tuple[bool, str, int]:
    """(통과 여부, 설명, 통과한 예시 수). 파이썬 코드를 격리된 샌드박스에서 예시로 실행한다."""
    if len(code) > config.CODING_MAX_CODE_CHARS:
        return False, "코드가 너무 깁니다", 0
    res = sandbox.run_examples(p.kind, code, p.examples)
    if not res:
        return False, "채점할 수 없음", 0
    n_ok = sum(1 for r in res if r.passed)
    return n_ok == len(res), ("" if n_ok == len(res) else _failure_note(p, res, p.examples)), n_ok


def close(client, ent: dict, st: dict, out: Out) -> None:
    p = load_problem(ent["platform"], ent["problem_id"], ent["title"], ent["url"])
    subs = last_submissions(_replies(client, ent["channel"], ent["ts"]), ent["ts"], _bot_user_id(client))
    key, today = f"{ent['platform']}:{ent['problem_id']}", kst_now().date().isoformat()
    lines, total = [], len(p.examples)
    for uid, sub in subs.items():
        name = display_name(client, uid, st["scores"])
        ok, why, n_ok = grade_one(p, sub["code"])
        rec = st["scores"][uid]
        if ok:
            rec["solved"].setdefault(key, today)
        solved = len(rec["solved"])
        lines.append((not ok, name, f"• {escape_slack(name)} — " + (f"✅ 예시 {n_ok}/{total} 통과" if ok
                                                                    else f"❌ 예시 {n_ok}/{total} 통과 ({why})") + f" · 누적 정답 {solved}"))
    lines.sort()
    head = f"📝 *채점 결과* — {escape_slack(ent['title'])}  _(문제 페이지의 입출력 예시 {total}개 기준 · 숨겨진 테스트는 반영되지 않음)_"
    out.post(ent["ts"], head + "\n" + ("\n".join(l[2] for l in lines) if lines else "이번 문제에는 제출된 코드가 없었습니다."))
    sol = ent.get("solution") or {}
    if sol.get("verified") and sol.get("code"):
        out.post(ent["ts"], "🔑 *봇의 풀이* _(예시 통과로 검증 · 숨겨진 테스트는 확인하지 못함)_\n"
                 + (escape_slack(sol["approach"]) + "\n" if sol.get("approach") else "")
                 + "```" + html.escape(sol["code"], quote=False) + "```")
    else:
        out.post(ent["ts"], "🔑 봇이 이 문제의 풀이를 검증하지 못해 정답은 공개하지 않습니다.")
    ent.update(status="closed", closed_at=kst_now().isoformat(), graded=len(lines))


# ---------------------------------------------------------------- 진행
def tick(client, lock, *, dry_run: bool = False, now: datetime | None = None) -> list[str]:
    """새 알림이 있으면 ① 직전 문제를 마감하고 ② 새 문제를 올린다. 올린(또는 올릴) 메시지 목록을 돌려준다."""
    now = now or kst_now()
    cid = indexer.channel_id("coding")
    if not cid:
        raise RuntimeError("코딩테스트 채널을 찾지 못했습니다(봇이 초대되어 있는지 확인)")
    out, st = Out(client, cid, dry_run), load_state()
    first = st["cursor"] is None
    oldest = (now - timedelta(days=FIRST_RUN_LOOKBACK_DAYS)).timestamp() if first else st["cursor"]
    notices, _ = sh.collect_notices(client, cid, oldest)
    notices = sorted((n for n in notices if n.platform in config.CODING_DAILY_PLATFORMS and n.ts), key=lambda n: float(n.ts))
    if first:
        notices = notices[-1:]                                     # 처음에는 가장 최근 알림 하나만
        if not notices and not dry_run:
            st["cursor"] = f"{now.timestamp():.6f}"
            save_state(st)
    for i, n in enumerate(notices):
        key = f"{cid}:{n.ts}"
        ent = st["threads"].setdefault(key, {"platform": n.platform, "problem_id": n.problem_id, "title": n.title, "url": n.url,
                                              "ts": n.ts, "channel": cid, "status": "pending", "tries": 0})
        for old in sorted(st["threads"].values(), key=lambda e: float(e["ts"])):      # 같은 플랫폼의 이전 문제를 모두 마감
            if old["platform"] == n.platform and old["status"] == "published" and float(old["ts"]) < float(n.ts):
                close(client, old, st, out)
                if not dry_run:
                    save_state(st)
        if i < len(notices) - 1:                                    # 봇이 꺼져 있는 동안 지나간 문제는 올리지 않는다
            ent["status"], ent["reason"] = "skipped", "봇이 꺼져 있는 동안 다음 문제가 올라옴"
        if not dry_run:
            st["cursor"] = n.ts
            save_state(st)
    latest = {}
    for e in st["threads"].values():
        latest[e["platform"]] = max(latest.get(e["platform"], 0.0), float(e["ts"]))
    for ent in st["threads"].values():                              # 아직 올리지 못한 문제(새 알림 또는 재시도)
        if ent["status"] in ("pending", "error"):
            if float(ent["ts"]) < latest[ent["platform"]]:
                ent["status"], ent["reason"] = "skipped", "다음 문제가 이미 올라옴"      # 늦게 올리지 않는다
                continue
            publish(client, lock, ent, out)
            if not dry_run:
                save_state(st)
    return out.log


def poll_loop(client, lock: threading.Lock, stop: threading.Event | None = None) -> None:
    """봇이 켜져 있는 동안 CODING_POLL_MIN 간격으로 새 알림을 확인한다."""
    stop = stop or threading.Event()
    log.info("매일 코딩 문제 운영 켜짐: %d분 간격, 대상 %s", config.CODING_POLL_MIN, ", ".join(config.CODING_DAILY_PLATFORMS))
    while not stop.is_set():
        try:
            tick(client, lock)
        except Exception:
            log.exception("매일 코딩 문제 처리 실패")
        stop.wait(config.CODING_POLL_MIN * 60)
