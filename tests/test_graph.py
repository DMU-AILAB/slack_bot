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


def test_ambiguous_interrupts_then_resumes_with_choice(graph):
    c = cfg("amb")
    out = graph.invoke({"question": "오늘 올라온 거 알려줘", "today": "2026-11-14"}, c)
    assert out["__interrupt__"][0].value["text"].startswith("어느 채널")
    assert graph.get_state(c).next == ("ask",)
    done = graph.invoke(Command(resume="3"), c)      # 코딩테스트 선택 → 문제 목록이 비어 있어 안내 문구
    assert "문제 목록을 아직 읽지 못했습니다" in done["answer"]
    assert done["channel"] == "coding" and not graph.get_state(c).next


def test_bad_reply_asks_again_then_gives_up(graph):
    c = cfg("bad")
    graph.invoke({"question": "오늘 올라온 거 알려줘", "today": "2026-11-14"}, c)
    again = graph.invoke(Command(resume="글쎄"), c)
    assert "번호(1~3)" in again["__interrupt__"][0].value["text"]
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
