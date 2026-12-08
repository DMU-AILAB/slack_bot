"""도구 경로의 그래프 노드 본체. 읽기 도구는 바로 답하고, 쓰기 도구는 승인 요청을 만든 뒤 승인되면 실행한다."""
import logging
from datetime import date, timedelta

from langgraph.types import interrupt

from src.common.text import dday, escape_slack, fmt_day, kst_today
from src.contest.query import find_title
from src.toolbox import client, reminders, route
from src.toolbox.impl import DANGEROUS

log = logging.getLogger(__name__)
MAX_ASK = 2


def _link(info: dict) -> str:
    return f"*<{info['url']}|{escape_slack(info['title'])}>*"


def _when(deadline: str, today: date) -> str:
    d = date.fromisoformat(deadline)
    n = (d - today).days
    return f"{'⏰ ' if 0 <= n <= 3 else ''}마감: {fmt_day(d, today)} · *{dday(n)}*"


def _notify_day(deadline: str, days_before: int, today: date) -> str:
    start = date.fromisoformat(deadline) - timedelta(days=days_before)
    return fmt_day(start, today) if start > today else "오늘"


def tool_line(log_: list[str], src: str = "") -> str:
    """답변 맨 아래 한 줄: 어떤 MCP 도구가 불렸는지(+근거). 'name(MCP)' / 'name(직접)' / '·승인됨' 표기를 읽기 쉽게 바꾼다."""
    names = []
    for e in dict.fromkeys(log_):
        name = e.split("(")[0]
        mark = "" if "(MCP)" in e else "(직접 호출)" if "(직접)" in e else "(거부, 실행 안 함)" if "거부" in e else ""
        names.append(f"`{name}`{mark}" + (" ✅승인" if "승인됨" in e else ""))
    return "🔧 MCP " + " → ".join(names) + (f" · 📚 {src}" if src else "")


def _calls(s) -> list[str]:
    return list(s.get("tool_calls") or [])


def _call(name: str, args: dict, log_: list[str]):
    res, via = client.call(name, args)
    log_.append(f"{name}({'MCP' if via == 'mcp' else '직접'})")
    return res


def _resolve(s, tc: dict, log_: list[str]):
    """(공고 정보 또는 None, 못 찾았을 때 보여 줄 안내와 후보 목록)"""
    query = tc.get("target_id") or tc.get("query") or ""
    if not query:
        return None, ("어느 공모전인지 알려 주세요. 예: `AI 해커톤 마감 며칠 남았어?`", [])
    info = _call("days_left", {"query": query}, log_)
    if info.get("found"):
        return info, None
    cands = _call("search_contests", {"query": query, "limit": 3}, log_)
    lines = ["정확히 맞는 공고를 찾지 못했습니다." + (" 혹시 아래 중 하나인가요? 공고 이름으로 다시 물어봐 주세요." if cands else "")]
    lines += [f"{i}. {_link(c)}" for i, c in enumerate(cands, 1)]
    return None, ("\n".join(lines), [{"id": c["id"], "title": c["title"], "url": c["url"]} for c in cands])


def _footer(log_: list[str], src: bool = True) -> str:
    return tool_line(log_, "공모전 시트" if src else "") if log_ else ""


def run(s) -> dict:
    """도구 호출 의도(s['tool'])를 처리한다. 쓰기 도구는 pending에 담아 승인 단계로 넘긴다."""
    tc, log_ = s["tool"], _calls(s)
    today = date.fromisoformat(s["today"]) if s.get("today") else kst_today()
    kind = tc["kind"]
    out: dict = {"tool_calls": log_, "intent": kind}

    if kind == "news_titles":
        items = _call("recent_news", {"topic": tc["topic"], "days": tc["days"], "limit": 5}, log_)
        what = f"'{tc['topic']}' " if tc["topic"] else ""
        if items:
            head = f"*{tc['label']} {what}기사 {len(items)}건*  · 최신순"
            body = "\n".join(f"{i}. <{a['url']}|{escape_slack(a['title'])[:60]}>  ·  {a['source']} {a['date'][5:].replace('-', '/')}"
                             for i, a in enumerate(items, 1))
            out["answer"] = f"{head}\n{body}\n{tool_line(log_, '뉴스 인덱스')}"
        else:
            out["answer"] = f"{tc['label']} {what}기사를 자료에서 찾지 못했습니다.\n{tool_line(log_, '뉴스 인덱스')}"
        out.update(last_channel="news", last_results=[{"id": a["url"], "title": a["title"], "url": a["url"]} for a in items])
        return out

    if kind == "list_reminders":
        items = _call("list_reminders", {"user_hash": s["user_hash"]}, log_)
        if items:
            rows = [f"{i}. {_link(r)}\n    {_when(r['deadline'], today)}  →  🔔 {_notify_day(r['deadline'], r['days_before'], today)} 알림"
                    for i, r in enumerate(items, 1)]
            out["answer"] = f"*내 마감 알림 {len(items)}건*\n" + "\n".join(rows) + "\n취소는 `@봇 1번 알림 취소`처럼 말해 주세요.\n" + _footer(log_, False)
        else:
            out["answer"] = "설정한 마감 알림이 없습니다. 예: `@봇 AI 해커톤 마감 3일 전에 알려줘`\n" + _footer(log_, False)
        return out

    if kind == "cancel_reminder":
        items = _call("list_reminders", {"user_hash": s["user_hash"]}, log_)
        pick = None
        if tc.get("number") and 1 <= tc["number"] <= len(items):
            pick = items[tc["number"] - 1]
        elif len(items) == 1:
            pick = items[0]
        elif tc.get("query"):
            aid = find_title(tc["query"], {str(r["id"]): r["title"] for r in items})
            pick = next((r for r in items if str(r["id"]) == aid), None)
        if not items:
            out["answer"] = "취소할 마감 알림이 없습니다."
        elif not pick:
            out["answer"] = "어느 알림을 취소할까요? 번호로 다시 말해 주세요. 예: `@봇 1번 알림 취소`\n" + "\n".join(
                f"{i}. {_link(r)}  ·  마감 {fmt_day(date.fromisoformat(r['deadline']), today)}" for i, r in enumerate(items, 1))
        else:
            out["pending"] = {"name": "cancel_reminder", "args": {"reminder_id": pick["id"]}, "title": pick["title"]}
            out["confirm_text"] = ("⏸ *승인이 필요합니다* — 마감 알림 취소\n"
                                   f"> {_link(pick)}\n> {_when(pick['deadline'], today)}\n"
                                   "👉 `@봇 승인` 하면 취소하고, `@봇 거부` 하면 그대로 둡니다. (요청하신 분만 가능)")
        return out

    # days_left, add_reminder: 공고를 찾는다
    info, miss = _resolve(s, tc, log_)
    if not info:
        out["answer"], out["last_results"] = miss[0], miss[1]
        out["last_channel"] = "contest"
        return out
    out.update(last_channel="contest", last_results=[{"id": info["id"], "title": info["title"], "url": info["url"]}])
    if not info["deadline"] and kind == "days_left":
        out["answer"] = f"{_link(info)}\n마감일 정보가 없어 남은 일수를 계산할 수 없습니다. 상세 페이지에서 확인해 주세요.\n{_footer(log_)}"
        return out
    left = info["days_left"]
    if kind == "days_left":
        icon = "⏳" if left >= 0 else "🔒"
        d = date.fromisoformat(info["deadline"])
        head = f"{icon} *{dday(left)}*  ·  {fmt_day(d, today)} 마감" if left >= 0 else f"{icon} *마감됨*  ·  {fmt_day(d, today)} 마감 ({-left}일 지남)"
        out["answer"] = f"{head}\n{_link(info)}\n{_footer(log_)}"
        return out
    days = tc["days"]
    reason = reminders.check(info["deadline"], days, today)          # 버튼 알림과 같은 규칙
    if reason:
        out["answer"] = f"{_link(info)}\n{reason}\n{_footer(log_)}"
        return out
    out["pending"] = {"name": "add_reminder", "args": {"activity_id": info["id"], "days_before": days}, "title": info["title"],
                      "deadline": info["deadline"]}
    out["confirm_text"] = ("⏸ *승인이 필요합니다* — 마감 알림 설정\n"
                           f"> {_link(info)}\n> {_when(info['deadline'], today)}\n"
                           f"> 🔔 {_notify_day(info['deadline'], days, today)} 오전부터 이 스레드로 알림\n"
                           "👉 `@봇 승인` 하면 설정하고, `@봇 거부` 하면 설정하지 않습니다. (요청하신 분만 가능)")
    return out


def confirm(s) -> dict:
    """승인 단계(HITL): 요청한 사람의 승인을 받으면 쓰기 도구를 실행한다. interrupt 앞에는 부작용이 없어야 한다(재개 시 다시 실행됨)."""
    p, log_ = s["pending"], _calls(s)
    if p["name"] not in DANGEROUS:
        raise ValueError(f"승인 대상이 아닌 도구입니다: {p['name']}")
    today = date.fromisoformat(s["today"]) if s.get("today") else kst_today()
    text = s["confirm_text"]
    for _ in range(MAX_ASK):
        ok = route.approval(interrupt({"text": text, "kind": "approval"}))
        if ok is not None:
            break
        text = "`승인` 또는 `거부`로 답해 주세요. (위 승인 요청에 대한 답입니다)"
    if not ok:
        msg = "❎ 거부했습니다. 변경하지 않았습니다." if ok is False else "❎ 승인 여부를 확인하지 못해 취소했습니다. 변경하지 않았습니다."
        return {"answer": msg + "\n" + tool_line(log_ + [f"{p['name']}(승인 거부, 실행 안 함)"]), "pending": None,
                "tool_calls": log_ + [f"{p['name']}(승인 거부, 실행 안 함)"]}
    args = dict(p["args"], user_hash=s["user_hash"])
    if p["name"] == "add_reminder":
        args.update(channel=s.get("slack_channel") or "", thread_ts=s.get("slack_thread") or "")
    res = _call(p["name"], args, log_)
    log_[-1] += "·승인됨"
    if not res.get("ok"):
        ans = f"⚠️ 실행하지 못했습니다: {res.get('reason', '알 수 없는 오류')}"
    elif p["name"] == "add_reminder":
        ans = (f"✅ *마감 알림을 {'바꿨' if res.get('updated') else '설정했'}습니다*\n{_link(res)}  ·  {_when(res['deadline'], today)}\n"
               f"🔔 {_notify_day(res['deadline'], res['days_before'], today)} 오전부터 이 스레드로 알려 드립니다.")
    else:
        ans = f"🗑 *마감 알림을 취소했습니다*\n{_link(res)}"
    return {"answer": ans + "\n" + tool_line(log_), "pending": None, "tool_calls": log_}
