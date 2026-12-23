"""LangSmith 추적 설정 (상세구현명세서 10장). 선택 사항: 키가 없으면 추적을 끄고 그대로 동작한다(과제 때는 필수였음)."""
import logging
import os

from src import config

log = logging.getLogger(__name__)


def setup_tracing(required: bool = False) -> list[str]:
    """누락된 변수 이름 목록을 돌려준다. 키가 없으면 추적을 끈다(LANGSMITH_TRACING=false). required이면 누락 시 SystemExit."""
    missing = config.missing_env(["LANGSMITH_API_KEY"])
    if missing and required:
        raise SystemExit("LangSmith 설정이 없습니다. .env에 다음 변수를 넣어 주세요: " + ", ".join(missing))
    if missing:
        os.environ["LANGSMITH_TRACING"] = "false"
        log.info("LANGSMITH_API_KEY가 없어 LangSmith 추적 없이 실행합니다")
    else:
        os.environ.setdefault("LANGSMITH_PROJECT", config.env("LANGSMITH_PROJECT", "ailab-slack-bot"))
        os.environ["LANGSMITH_TRACING"] = config.env("LANGSMITH_TRACING", "true")
    return missing


def untraced(fn):
    """백그라운드 작업(색인 갱신·이슈 미리 만들기·정기 게시)은 LangSmith에 추적을 보내지 않는다. 사용자 질문만 추적해
    무료 한도(월 추적 수)를 아끼고, 추적 화면에 질문 처리만 남게 한다. TRACE_BACKGROUND=true면 그대로 추적."""
    import functools

    @functools.wraps(fn)
    def run(*a, **k):
        if config.TRACE_BACKGROUND:
            return fn(*a, **k)
        from langsmith import tracing_context
        with tracing_context(enabled=False):
            return fn(*a, **k)
    return run


def by_control(fn):
    """제어판 bot_trace가 꺼져 있으면 이 호출(사용자 질문 처리)을 LangSmith에 추적하지 않는다. 1분 안에 따른다(재시작 불필요).
    행이 없거나 제어판을 쓰지 않으면 .env의 LANGSMITH_TRACING대로."""
    import functools

    @functools.wraps(fn)
    def run(*a, **k):
        from src import control
        if control.allows("bot_trace"):
            return fn(*a, **k)
        from langsmith import tracing_context
        with tracing_context(enabled=False):
            return fn(*a, **k)
    return run


def run_config(channel: str | None, intent: str | None, user_hash: str, thread_id: str) -> dict:
    """요청 1건 = 추적 1건. 사용자 ID는 해시로만 남긴다."""
    return {
        "configurable": {"thread_id": thread_id},
        "run_name": f"{channel or 'unrouted'}:{intent or 'n/a'}",
        "tags": [channel or "unrouted"],
        "metadata": {"user": user_hash, "model": config.GEN_MODEL},
    }
