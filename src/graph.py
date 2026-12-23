"""LangGraph 구성 (상세구현명세서 7.3).

START → parse → (unsupported/ambiguous → ask(interrupt) | channel) → contest | news | winners | tool → format → END
tool: tool_run(읽기 전용 도구) → format

- 되묻기는 interrupt로 일시 정지하고, 같은 thread_id로 resume한다. 상태는 체크포인터에 저장된다.
- 상태에는 비밀값(계정, 쿠키)을 넣지 않는다.
- 필터·군집·링크 조립은 일반 함수가 하고 LLM은 문장 생성에만 쓴다.
"""
import logging
from datetime import date
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from src import router
from src.common.text import kst_today, norm_text
from src.contest import flow as contest_flow
from src.contest import winners
from src.contest.query import analyze as contest_analyze
from src.contest.query import find_title
from src.followup import out_of_range_text, resolve as resolve_followup
from src.news import flow as news_flow
from src.rag import indexer, state as rstate
from src.toolbox import flow as tool_flow, route as tool_route

log = logging.getLogger(__name__)


class BotState(TypedDict, total=False):
    # 입력·공통
    question: str
    user_hash: str
    today: str
    channel: str | None
    q: str
    intent: str | None
    candidates: list[str]
    unsupported: str | None
    answer: str | None
    stale: bool
    restart: bool          # 되묻기 중 사용자가 새 질문을 보내 처음부터 다시 해석할 때
    last_channel: str | None
    last_results: list[dict]
    # 수상작 분석
    topic: str
    queries: list[str]
    search_round: int
    results: list[dict]    # 웹 검색 결과(제목·주소·요약). 상태에 없으면 LangGraph가 버려 다음 단계로 넘어가지 않는다
    unavailable: bool
    to_read: list[dict]
    pages: list[dict]
    entries: list[dict]
    extracted_urls: list[str]
    features: list
    # 도구(마감 남은 날·기사 제목, src/toolbox)
    tool: dict | None
    tool_calls: list[str]
    slack_channel: str
    slack_thread: str


# 요청마다 초기화할 휘발성 키 (같은 thread_id의 이전 실행 값이 남지 않게)
VOLATILE = {
    "channel": None, "q": "", "intent": None, "candidates": [], "unsupported": None, "answer": None, "stale": False,
    "topic": "", "queries": [],
    "search_round": 0, "results": [], "unavailable": False, "to_read": [], "pages": [], "entries": [], "extracted_urls": [], "features": [],
    "tool": None, "tool_calls": [], "restart": False,
}


def _today(s: BotState) -> date:
    return date.fromisoformat(s["today"]) if s.get("today") else kst_today()


# ---------------------------------------------------------------- 노드
def _names_a_contest(question: str) -> bool:
    try:
        return find_title(question, contest_flow._all_titles()) is not None
    except Exception:                                          # 인덱스를 못 읽어도 되묻기로 넘어가면 된다
        log.exception("공고 이름 확인 실패")
        return False


def parse(s: BotState) -> dict:
    out: dict[str, Any] = dict(VOLATILE)
    out["today"] = s.get("today") or kst_today().isoformat()
    oob = out_of_range_text(s["question"], s.get("last_channel"), s.get("last_results"))
    if oob:                                    # 목록보다 큰 번호: 엉뚱한 공고를 찾아 답하지 않는다(직전 목록은 그대로 둔다)
        out.update(channel="contest", answer=oob)
        return out
    tc = tool_route.detect(s["question"], s.get("last_channel"), s.get("last_results"), _today({**s, "today": out["today"]}))
    if tc:                                     # 마감 일수·기사 제목 목록은 읽기 전용 도구로 처리한다
        out.update(channel="tool", tool=tc)
        return out
    fu = resolve_followup(s["question"], s.get("last_channel"), s.get("last_results"))
    if fu:
        out.update(channel=fu[0], q=fu[1])
        return out
    p = router.parse(s["question"])
    out.update(channel=p.channel, q=p.question, candidates=p.candidates, unsupported=p.unsupported)
    if not p.channel and not p.chat and not p.unsupported and _names_a_contest(s["question"]):
        out.update(channel="contest", candidates=[])           # '선봄 박람회 어디서 해?'처럼 '공모전'이라는 말 없이 공고 이름만 말해도 공모전으로 본다
    if p.unsupported:
        out["answer"] = router.unsupported_text(p.unsupported)
    elif p.retired:                                # 코딩테스트 채널 질문: 지원하지 않는 채널 안내
        out["answer"] = router.retired_text()
    elif p.chat:                                   # 인사·도움말: 자료를 검색하지 않고 바로 답한다
        out["answer"] = router.chat_text()
    return out


def ask(s: BotState) -> dict:
    """어느 채널인지 되묻는다. 답이 올 때까지 그래프가 멈춘다(체크포인터)."""
    text = router.ask_text(s.get("candidates", []))
    for _ in range(2):
        reply = interrupt({"text": text})
        ch = router.choice_from_reply(str(reply), s.get("candidates", []))
        if ch:
            return {"channel": ch}
        if len(norm_text(str(reply))) > router.CHOICE_MAX_CHARS:     # 번호·채널 이름이 아니라 새 질문이면 처음부터 다시 해석한다
            return {"question": str(reply), "restart": True}
        text = f"번호(1~{len(router.CHANNEL_LABEL)})나 채널 이름으로 답해 주세요.\n" + router.ask_text(s.get("candidates", []))
    return {"answer": "채널을 정하지 못해 질문을 취소했습니다. 질문을 다시 보내 주세요."}


def contest_prepare(s: BotState) -> dict:
    ok = indexer.refresh_if_stale("contest")
    return {"intent": contest_analyze(s["q"], _today(s)).intent, "stale": not ok}


def contest_answer(s: BotState) -> dict:
    text, last = contest_flow.answer(s["q"], _today(s))
    return {"answer": text, "last_results": last, "last_channel": "contest"}


def news_answer(s: BotState) -> dict:
    ok = indexer.refresh_if_stale("news")
    text, last = news_flow.answer(s["q"], _today(s))
    return {"answer": text, "last_results": last, "last_channel": "news", "stale": not ok, "intent": "news"}


# --- 수상작 분석
def w_queries(s: BotState) -> dict:
    return winners.step_make_queries({"question": s["q"]})


def w_search(s: BotState) -> dict:
    return winners.step_search(s)


def w_select(s: BotState) -> dict:
    return winners.step_select_pages(s)


def w_read(s: BotState) -> dict:
    return winners.step_read_pages(s)


def w_extract(s: BotState) -> dict:
    return winners.step_extract(s)


def w_synth(s: BotState) -> dict:
    return winners.step_synthesize(s)


def w_compose(s: BotState) -> dict:
    # 수상작 목록은 공고가 아니라 작품이다. 'contest'로 남기면 '그럼 시상은?'·'첫 번째 마감은?'이 작품 이름을 공고 이름으로 잘못 이어받는다.
    return {"answer": winners.compose(s), "last_channel": "winners", "last_results": [
        {"id": e["url"], "title": e["work"], "url": e["url"]} for e in s.get("entries", [])[:8]]}


def tool_run(s: BotState) -> dict:
    kind = (s.get("tool") or {}).get("kind")
    stale = False
    if kind == "days_left":
        stale = not indexer.refresh_if_stale("contest")
    elif kind == "news_titles":
        stale = not indexer.refresh_if_stale("news")
    return {**tool_flow.run(s), "stale": stale, "channel": "contest" if kind == "days_left" else "news" if kind == "news_titles" else "tool"}


def format_answer(s: BotState) -> dict:
    text = s.get("answer") or "답변을 만들지 못했습니다."
    if s.get("stale"):
        t = rstate.last_refresh(s.get("channel") or "")
        text += f"\n_(자료 갱신 실패, 마지막 갱신 {t.strftime('%m/%d %H:%M') if t else '확인 불가'})_"
    return {"answer": text}


# ---------------------------------------------------------------- 분기
def after_parse(s: BotState) -> str:
    if s.get("answer"):
        return "format"
    return s["channel"] if s.get("channel") else "ask"


def after_ask(s: BotState) -> str:
    if s.get("restart"):
        return "parse"
    return "format" if s.get("answer") else s["channel"]


def after_contest_prepare(s: BotState) -> str:
    return "w_queries" if s.get("intent") == "winners" else "contest_answer"


def after_w_search(s: BotState) -> str:
    return "w_compose" if s.get("unavailable") else "w_select"


def after_w_extract(s: BotState) -> str:
    if winners.enough(s):
        return "w_synth"
    return "w_search" if winners.can_research(s) else "w_compose"


# ---------------------------------------------------------------- 조립
def build_graph(checkpointer=None):
    g = StateGraph(BotState)
    for name, fn in [("parse", parse), ("ask", ask), ("contest_prepare", contest_prepare), ("contest_answer", contest_answer),
                     ("news_answer", news_answer), ("w_queries", w_queries), ("w_search", w_search),
                     ("w_select", w_select), ("w_read", w_read), ("w_extract", w_extract), ("w_synth", w_synth),
                     ("w_compose", w_compose), ("tool_run", tool_run), ("format", format_answer)]:
        g.add_node(name, fn)
    g.add_edge(START, "parse")
    g.add_conditional_edges("parse", after_parse, {"format": "format", "ask": "ask", "contest": "contest_prepare",
                                                    "news": "news_answer", "tool": "tool_run"})
    g.add_edge("tool_run", "format")
    g.add_conditional_edges("ask", after_ask, {"format": "format", "contest": "contest_prepare",
                                                "news": "news_answer", "parse": "parse"})
    g.add_conditional_edges("contest_prepare", after_contest_prepare, {"w_queries": "w_queries", "contest_answer": "contest_answer"})
    g.add_edge("contest_answer", "format")
    g.add_edge("news_answer", "format")
    g.add_edge("w_queries", "w_search")
    g.add_conditional_edges("w_search", after_w_search, {"w_compose": "w_compose", "w_select": "w_select"})
    g.add_edge("w_select", "w_read")
    g.add_edge("w_read", "w_extract")
    g.add_conditional_edges("w_extract", after_w_extract, {"w_synth": "w_synth", "w_search": "w_search", "w_compose": "w_compose"})
    g.add_edge("w_synth", "w_compose")
    g.add_edge("w_compose", "format")
    g.add_edge("format", END)
    return g.compile(checkpointer=checkpointer)
