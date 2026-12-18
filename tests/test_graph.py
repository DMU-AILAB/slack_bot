import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from src.graph import build_graph


@pytest.fixture
def graph(tmp_data):
    return build_graph(MemorySaver())


def cfg(i="t1"):
    return {"configurable": {"thread_id": i}}


def test_unsupported_channel_answers_immediately(graph):
    out = graph.invoke({"question": "#general 공지 알려줘", "today": "2026-11-14"}, cfg())
    assert "지원하지 않습니다" in out["answer"] and "공모전" in out["answer"]


def test_ambiguous_interrupts_then_resumes_with_choice(graph, monkeypatch):
    from src.graph import news_flow
    monkeypatch.setattr(news_flow, "answer", lambda q, today: ("소식 답", []))    # 실제 Ollama 없이(없는 PC에서는 2분 넘게 기다리다 실패했다)
    c = cfg("amb")
    out = graph.invoke({"question": "오늘 올라온 거 알려줘", "today": "2026-11-14"}, c)
    assert out["__interrupt__"][0].value["text"].startswith("어느 채널")
    assert graph.get_state(c).next == ("ask",)
    done = graph.invoke(Command(resume="2"), c)      # 인공지능-소식 선택 → 같은 스레드에서 이어서 답한다
    assert done["answer"] and not done["answer"].startswith("어느 채널")
    assert done["channel"] == "news" and not graph.get_state(c).next


def test_bad_reply_asks_again_then_gives_up(graph):
    c = cfg("bad")
    graph.invoke({"question": "오늘 올라온 거 알려줘", "today": "2026-11-14"}, c)
    again = graph.invoke(Command(resume="글쎄"), c)
    assert "번호(1~2)" in again["__interrupt__"][0].value["text"]
    done = graph.invoke(Command(resume="음"), c)
    assert "취소" in done["answer"]


def test_volatile_state_reset_between_requests(graph):
    c = cfg("reset")
    graph.invoke({"question": "#general a", "today": "2026-11-14"}, c)
    out = graph.invoke({"question": "오늘 올라온 거", "today": "2026-11-14"}, c)
    assert "__interrupt__" in out        # 이전 요청의 answer가 남아 있지 않아 새로 되묻는다


# ---------------------------------------------------------------- 인사·도움말은 검색 없이 바로 답한다
@pytest.mark.parametrize("q", ["안녕하세요", "안녕", "뭘 할 수 있어?", "도움말", "고마워요", "hi"])
def test_greetings_and_help_answer_without_asking_or_searching(graph, q):
    out = graph.invoke({"question": q, "user_hash": "u", "today": "2026-12-06"}, {"configurable": {"thread_id": "chat:" + q}})
    assert "검색하지 않고" in out["answer"] and "📚 근거 없음" in out["answer"]
    assert not out.get("candidates") or out.get("channel") is None            # 되묻기(채널 선택)로 가지 않는다


@pytest.mark.parametrize("q", ["안녕하세요 공모전 알려줘", "고마워 그럼 이번 주 뉴스 정리해줘", "마감 임박한 공모전 도와줘"])
def test_chat_words_do_not_hijack_real_questions(q):
    from src import router
    assert router.parse(q).chat is False


def test_greeting_in_jamo_and_whoami_are_chat_not_a_channel_menu():
    from src.router import parse
    for q in ("ㅎㅇ", "ㅎㅇㅎㅇ", "너 누구야", "하이", "뭐 할 수 있어?"):
        assert parse(q).chat, q
    assert not parse("점심 뭐 먹지").chat and parse("점심 뭐 먹지").channel is None             # 상관없는 말은 인사가 아니다


def test_a_new_question_during_the_channel_menu_is_re_parsed_not_taken_as_a_choice(monkeypatch):
    """채널 되묻기 중에 '이번 주 마감 공모전 알려줘'를 보내면 '공모전' 선택으로 보고 원래 질문에 답해 버리면 안 된다."""
    from src import graph as G, router
    assert router.choice_from_reply("공모전", []) == "contest" and router.choice_from_reply("2", []) == "news"
    assert router.choice_from_reply("이번 주 마감 공모전 알려줘", []) is None
    monkeypatch.setattr(G, "interrupt", lambda payload: "이번 주 마감 공모전 알려줘")
    out = G.ask({"candidates": [], "question": "점심 뭐 먹지"})
    assert out == {"question": "이번 주 마감 공모전 알려줘", "restart": True} and G.after_ask({**out, "channel": None}) == "parse"


def test_coding_question_gets_retired_notice_without_search(graph):
    out = graph.invoke({"question": "181936번 힌트 줘", "today": "2026-11-14"}, cfg("retired"))
    assert "코딩 질문에는 답하지 않고" in out["answer"] and "__interrupt__" not in out
