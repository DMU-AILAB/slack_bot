"""도구 경로의 그래프 노드 본체. 도구는 모두 읽기 전용이라 바로 답한다."""
import logging
from datetime import date

from src.common.text import dday, escape_slack, fmt_day, kst_today
from src.toolbox import client

log = logging.getLogger(__name__)


def _link(info: dict) -> str:
    return f"*<{info['url']}|{escape_slack(info['title'])}>*"


def tool_line(log_: list[str], src: str = "") -> str:
    """답변 맨 아래 한 줄: 어떤 MCP 도구가 불렸는지(+근거). 'name(MCP)' / 'name(직접)' 표기를 읽기 쉽게 바꾼다."""
    names = [f"`{e.split('(')[0]}`" + ("(직접 호출)" if "(직접)" in e else "") for e in dict.fromkeys(log_)]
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


def _footer(log_: list[str]) -> str:
    return tool_line(log_, "공모전 시트") if log_ else ""


def run(s) -> dict:
    """도구 호출 의도(s['tool'])를 처리한다: news_titles(기사 제목 목록) 또는 days_left(마감까지 남은 일수)."""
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

    # days_left: 공고를 찾는다
    info, miss = _resolve(s, tc, log_)
    if not info:
        out["answer"], out["last_results"] = miss[0], miss[1]
        out["last_channel"] = "contest"
        return out
    out.update(last_channel="contest", last_results=[{"id": info["id"], "title": info["title"], "url": info["url"]}])
    if not info["deadline"]:
        out["answer"] = f"{_link(info)}\n마감일 정보가 없어 남은 일수를 계산할 수 없습니다. 상세 페이지에서 확인해 주세요.\n{_footer(log_)}"
        return out
    left = info["days_left"]
    icon = "⏳" if left >= 0 else "🔒"
    d = date.fromisoformat(info["deadline"])
    head = f"{icon} *{dday(left)}*  ·  {fmt_day(d, today)} 마감" if left >= 0 else f"{icon} *마감됨*  ·  {fmt_day(d, today)} 마감 ({-left}일 지남)"
    out["answer"] = f"{head}\n{_link(info)}\n{_footer(log_)}"
    return out
