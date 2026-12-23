"""LangSmith 추적 설정 (상세구현명세서 10장). 선택 사항: 키가 없으면 추적을 끄고 그대로 동작한다(과제 때는 필수였음)."""
import logging
import os
from datetime import datetime, timedelta

from src import config
from src.common.files import read_json, write_json
from src.common.text import kst_now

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
        install_quota_guard()
    return missing


# ---------------------------------------------------------------- 월 한도 초과 시 하루씩 멈췄다가 다시 켜 보기
# LangSmith 무료 플랜은 월 추적 수 한도가 있다. 넘으면 업로드마다 429(Monthly unique traces usage limit exceeded)가
# langsmith.client 경고로 찍히고 추적은 쌓이지 않는다(답에는 영향 없음). 이 경고를 보면 다음 날 0시(KST)까지 추적을 멈추고,
# 그때 다시 켠다. 또 경고가 나면 하루 더 멈추고(매일 점검), 경고가 없으면 아무것도 하지 않는다(평소대로 추적).
# 한도가 언제 풀리는지(가입일 기준인지 달력 기준인지) 몰라도 풀린 다음 날부터 저절로 추적이 다시 쌓인다.
# 멈춘 시각은 파일에 남겨 재시작해도 유지한다.
QUOTA_MARK = "usage limit"            # 월 한도 초과 응답에만 있는 문구(짧은 시간 요청 과다의 429와 구분)
_pause: dict = {"until": None, "loaded": False}


def _pause_file():
    return config.DATA_DIR / "langsmith_pause.json"


def pause_until() -> datetime | None:
    """추적을 멈춰 둔 시각(이 시각까지 멈춤). 멈추지 않았으면 None."""
    if not _pause["loaded"]:
        v = (read_json(_pause_file()) or {}).get("until")
        _pause.update(until=datetime.fromisoformat(v) if v else None, loaded=True)
    return _pause["until"]


def quota_paused(now: datetime | None = None) -> bool:
    until = pause_until()
    return until is not None and (now or kst_now()) < until


def pause_for_quota(now: datetime | None = None) -> datetime:
    """월 한도 초과: 다음 날 0시(KST)까지 추적을 멈춘다."""
    now = now or kst_now()
    until = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    if pause_until() != until:
        _pause.update(until=until, loaded=True)
        try:
            write_json(_pause_file(), {"until": until.isoformat(), "since": now.isoformat()})
        except OSError:
            log.exception("LangSmith 멈춤 시각 저장 실패")
        log.warning("LangSmith 월 추적 한도를 넘어 %s까지 추적을 멈춥니다(그때 다시 켜 보고, 또 넘으면 하루 더)", until.strftime("%m/%d %H:%M"))
    return until


class _QuotaGuard(logging.Handler):
    def emit(self, record):
        try:
            if QUOTA_MARK in record.getMessage().lower() and not quota_paused():
                pause_for_quota()
        except Exception:
            pass                                       # 로그 처리 중 오류가 봇을 멈추게 하지 않는다


def install_quota_guard() -> None:
    lg = logging.getLogger("langsmith")
    if not any(isinstance(h, _QuotaGuard) for h in lg.handlers):
        lg.addHandler(_QuotaGuard(level=logging.WARNING))


def tracing_allowed() -> bool:
    """월 한도로 멈춘 동안은 False. 멈춤 시각이 지나면 저절로 True(다시 켰다고 한 번 로그)."""
    if quota_paused():
        return False
    if _pause["until"] is not None:                    # 멈춤 시각이 지남: 기록을 지워 재시작 때 다시 알리지 않게
        log.info("LangSmith 추적 멈춤 시각(%s)이 지나 다시 켭니다", _pause["until"].strftime("%m/%d %H:%M"))
        _pause["until"] = None
        _pause_file().unlink(missing_ok=True)
    return True


def _without_tracing(fn, a, k):
    from langsmith import tracing_context
    with tracing_context(enabled=False):
        return fn(*a, **k)


def untraced(fn):
    """백그라운드 작업(색인 갱신·이슈 미리 만들기·정기 게시)은 LangSmith에 추적을 보내지 않는다. 사용자 질문만 추적해
    무료 한도(월 추적 수)를 아끼고, 추적 화면에 질문 처리만 남게 한다. TRACE_BACKGROUND=true면 그대로 추적."""
    import functools

    @functools.wraps(fn)
    def run(*a, **k):
        if config.TRACE_BACKGROUND and tracing_allowed():
            return fn(*a, **k)
        return _without_tracing(fn, a, k)
    return run


def by_control(fn):
    """제어판 bot_trace가 꺼져 있으면 이 호출(사용자 질문 처리)을 LangSmith에 추적하지 않는다. 1분 안에 따른다(재시작 불필요).
    행이 없거나 제어판을 쓰지 않으면 .env의 LANGSMITH_TRACING대로."""
    import functools

    @functools.wraps(fn)
    def run(*a, **k):
        from src import control
        if control.allows("bot_trace") and tracing_allowed():
            return fn(*a, **k)
        return _without_tracing(fn, a, k)
    return run


def run_config(channel: str | None, intent: str | None, user_hash: str, thread_id: str) -> dict:
    """요청 1건 = 추적 1건. 사용자 ID는 해시로만 남긴다."""
    return {
        "configurable": {"thread_id": thread_id},
        "run_name": f"{channel or 'unrouted'}:{intent or 'n/a'}",
        "tags": [channel or "unrouted"],
        "metadata": {"user": user_hash, "model": config.GEN_MODEL},
    }
