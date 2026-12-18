"""슬랙 봇 진입점 (Socket Mode, DM 전용).  python app.py [--test]

--test: 채널을 테스트 채널(TEST_CHANNEL_NAME, 기본 봇-테스트)로, 데이터 폴더를 data-test/ 로 바꿔서 실행한다.
"""
import sys

from src import testmode

TEST_MODE = testmode.apply(sys.argv)   # src.config를 import하기 전에 호출해야 한다

import logging
import re
import sqlite3
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone

from langgraph.types import Command

from src import config, control, llm, model_gate, slack_io, thread_memory
from src.common.logging_setup import setup_logging, short_q, user_hash
from src.common.text import kst_today
from src.graph import build_graph
from src.rag import indexer
from src.sources import web
from src.toolbox import client as tool_client
from src.tracing import by_control, run_config, setup_tracing, untraced

log = logging.getLogger("app")
# 모델 호출은 src.model_gate가 호출 단위로 직렬화한다. 질문 전체를 한 줄로 세우지 않으므로, 긴 요약이 도는 중에도
# 목록 질문은 모델 호출 사이에 끼어 바로 답한다. 같은 대화(스레드·DM)의 질문만 차례로 처리한다(대화 상태가 섞이지 않게).
_bg_lock = threading.Lock()         # 정기 갱신·이슈 요약 미리 만들기·정기 게시끼리만 차례로
_conv_locks: dict[str, threading.Lock] = {}
_waiting: dict[str, int] = {}
_wait_lock = threading.Lock()
_seen: "OrderedDict[str, float]" = OrderedDict()   # 슬랙 재전송 이벤트 중복 방지


_MENTION = re.compile(r"<@[UW][A-Z0-9]+(?:\|[^>]*)?>|<!(?:channel|here|everyone|subteam\^[A-Z0-9]+)(?:\|[^>]*)?>|<![^>]{0,30}>")
_SENT_USING = re.compile(r"\*?\s*(?:다음을 사용하여 보냄|Sent using)\s*\*?", re.I)      # 다른 앱이 사용자 대신 보낸 메시지에 슬랙이 붙이는 문구(질문이 아니다)


def strip_mention(text: str) -> str:
    """'<@U123> 질문' → '질문'. 질문 안의 다른 사용자 멘션과, 다른 앱이 대신 보냈다는 서명 문구('다음을 사용하여 보냄')도 지운다."""
    return re.sub(r"\s+", " ", _SENT_USING.sub(" ", _MENTION.sub(" ", text))).strip()


def _duplicate(key: str) -> bool:
    with _wait_lock:
        if key in _seen:
            return True
        _seen[key] = time.time()
        while len(_seen) > 500:
            _seen.popitem(last=False)
    return False


WARM_QUESTIONS = ("최근 7일 중요한 이슈 3가지", "이번 주 중요한 이슈 3가지")      # 자주 묻는 이슈 요약: 미리 만들어 두면 첫 질문도 바로 답한다


def warm_news_cache(sem) -> None:
    """이슈 요약(모델을 여러 번 불러 15~70초)을 미리 만든다. sem은 백그라운드 작업끼리의 잠금이고, 질문은 모델 호출 사이에 끼어든다."""
    from src.news import flow as news_flow
    for q in WARM_QUESTIONS:
        try:
            with sem:
                news_flow.answer(q, kst_today())
        except Exception:
            log.exception("이슈 요약 미리 만들기 실패: %s", q)


def prepare_after_start(sem, delay_sec: int = 20) -> None:
    """시작 직후 자주 묻는 이슈 답과 MCP 서버를 미리 준비한다(첫 질문도 기다리지 않게)."""
    time.sleep(delay_sec)
    if config.NEWS_WARM_ENABLED:
        warm_news_cache(sem)
    tool_client.warm()


def refresh_loop(sem, interval_sec: int = 300) -> None:
    """자료 갱신을 질문과 별개로 미리 해 둔다. 안 그러면 갱신 주기(기본 60분)가 지난 뒤 첫 질문이 임베딩이 끝날 때까지 기다린다.
    sem은 백그라운드 작업(갱신·미리 만들기·정기 게시)끼리만 차례로 돌게 하는 잠금이다. 질문은 막지 않는다:
    임베딩은 작은 묶음마다 모델 잠금(model_gate)을 풀어 그 사이 질문이 끼어든다. 갱신이 필요한 채널만 갱신한다."""
    last_prune = time.time()
    while True:
        time.sleep(interval_sec)
        try:
            with sem:
                done = indexer.refresh_all()
                for name, (ok, msg) in done.items():
                    log.info("정기 갱신 %s: %s", name, msg if ok else f"실패 - {msg}")
            if done:                                        # 색인이 바뀌었으면 MCP 서버를 미리 다시 띄워 둔다(질문 때 4~5초 기다리지 않게)
                tool_client.warm()
            if "news" in done and config.NEWS_WARM_ENABLED:   # 소식 자료가 갱신됐으면 캐시가 낡았으니 다시 만든다
                warm_news_cache(sem)
            if time.time() - last_prune > 86400:              # 하루에 한 번 오래된 대화 기억·캐시 파일 정리
                thread_memory.prune()
                n = web.prune_cache()
                if n:
                    log.info("오래된 캐시 파일 %d개 삭제(%d일 지남)", n, config.CACHE_KEEP_DAYS)
                last_prune = time.time()
        except Exception:
            log.exception("정기 갱신 실패")


def handle(graph, client, channel: str, user: str, text: str, ts: str, thread_ts: str, ack_ts: str,
           post_ts: str | None = ...) -> None:
    """thread_ts는 대화 상태를 구분하는 키, post_ts는 답을 달 스레드(None이면 스레드 없이 채널에 이어 씀). 생략하면 둘이 같다."""
    post_ts = thread_ts if post_ts is ... else post_ts
    thread_id = f"{channel}:{thread_ts}"
    thread_memory.touch(thread_id)
    uh = user_hash(user)
    cfg = run_config(None, None, uh, thread_id)
    progress = slack_io.Progress(client, channel, ack_ts)
    token = model_gate.listener.set(progress.model_event)
    try:
        snap = graph.get_state(cfg)
        resume = False
        if snap.next:  # 되묻기로 멈춰 있는 스레드
            created = datetime.fromisoformat(snap.created_at) if snap.created_at else None
            age = (datetime.now(timezone.utc) - created).total_seconds() / 60 if created else 0
            if age > config.PENDING_TTL_MIN:
                slack_io.post_answer(client, channel, post_ts, ack_ts, slack_io.MSG_EXPIRED)
                graph.update_state(cfg, {"answer": None}, as_node="format")  # 대기 종료
                return
            resume = True
        inp = Command(resume=text) if resume else {"question": text, "user_hash": uh, "today": kst_today().isoformat(),
                                                    "slack_channel": channel, "slack_thread": post_ts or ts}
        interrupt_text = None
        for update in graph.stream(inp, cfg, stream_mode="updates"):
            for node, val in update.items():
                if node == "__interrupt__":
                    interrupt_text = val[0].value["text"]
                else:
                    progress.update(node)
        if interrupt_text:
            slack_io.post_answer(client, channel, post_ts, ack_ts, interrupt_text)
            return
        answer = graph.get_state(cfg).values.get("answer") or "답변을 만들지 못했습니다."
        slack_io.post_answer(client, channel, post_ts, ack_ts, answer, notify_user=user if progress.should_notify() else None)
        log.info("처리 완료 user=%s q=%s", uh, short_q(text))
    except llm.LLMUnavailable:
        log.warning("Ollama 연결 실패 user=%s", uh)
        slack_io.post_answer(client, channel, post_ts, ack_ts, slack_io.MSG_OLLAMA_DOWN, notify_user=user if progress.should_notify() else None)
    except Exception:
        log.exception("처리 실패 user=%s q=%s", uh, short_q(text))
        slack_io.post_answer(client, channel, post_ts, ack_ts, slack_io.MSG_ERROR, notify_user=user if progress.should_notify() else None)
    finally:
        model_gate.listener.reset(token)


def run_in_conversation(key: str, post_ack, run) -> None:
    """같은 대화(key)의 질문만 차례로 처리한다. 다른 대화의 질문은 기다리지 않는다(모델 호출만 model_gate에서 차례로).
    post_ack(첫 문구) → 안내 메시지 ts, run(ack_ts)로 실제 처리."""
    with _wait_lock:
        lock = _conv_locks.setdefault(key, threading.Lock())
        _waiting[key] = _waiting.get(key, 0) + 1
        pos = _waiting[key]
    try:
        ack_ts = post_ack(slack_io.MSG_READING if pos == 1 else slack_io.MSG_QUEUED.format(n=pos - 1))
        with lock:
            run(ack_ts)
    finally:
        with _wait_lock:
            _waiting[key] -= 1
            if not _waiting[key]:
                _waiting.pop(key, None)
                _conv_locks.pop(key, None)


def main() -> int:
    config.ensure_dirs()
    setup_logging()
    missing = config.missing_env(config.APP_REQUIRED)
    if missing:  # 값은 출력하지 않고 이름만
        print("필수 환경변수가 없습니다: " + ", ".join(missing), file=sys.stderr)
        return 1
    setup_tracing(required=True)
    if not llm.ollama_alive():
        log.warning("Ollama에 연결할 수 없습니다. 질문이 들어오면 안내 문구로 답합니다.")

    thread_memory.prune(vacuum=True)          # 7일 넘게 쓰지 않은 스레드의 대화 기억만 지우고 파일 크기를 줄인다
    from langgraph.checkpoint.sqlite import SqliteSaver
    saver = SqliteSaver(sqlite3.connect(str(config.CHECKPOINT_DB), check_same_thread=False))
    graph = build_graph(saver)

    # 시작 시 따라잡기: 실패해도 봇은 시작한다
    try:
        for name, (ok, msg) in indexer.refresh_all(force=True).items():
            log.info("시작 갱신 %s: %s", name, msg)
    except Exception:
        log.exception("시작 시 갱신 실패 (기존 인덱스로 시작)")

    from slack_bolt import App
    from slack_bolt.adapter.socket_mode import SocketModeHandler
    app = App(token=config.env("SLACK_BOT_TOKEN"))

    def process(event, client, text):
        if not text or _duplicate(event.get("client_msg_id") or event["ts"]):
            return
        channel, user, ts = event["channel"], event["user"], event["ts"]
        thread_ts = event.get("thread_ts") or ts
        dm_flat = event.get("channel_type") == "im" and not event.get("thread_ts")
        if dm_flat:                    # DM의 최상위 메시지는 스레드를 만들지 않고 DM 하나를 한 대화로 이어 간다('그럼 첫 번째 시상은?'이 앞 답을 이어받도록)
            thread_ts, post_ts = "dm", None
        else:
            post_ts = thread_ts
        if not control.allows("bot_answer"):      # 제어판에서 봇 답변을 꺼 두면 질문을 처리하지 않고 안내만 한다
            log.info("제어판에서 봇 답변이 꺼져 있어 안내만 함")
            client.chat_postMessage(channel=channel, text=slack_io.MSG_PAUSED, **({"thread_ts": post_ts} if post_ts else {}))
            return
        run_in_conversation(f"{channel}:{thread_ts}", lambda first: client.chat_postMessage(
            channel=channel, text=first, **({"thread_ts": post_ts} if post_ts else {}))["ts"],
            lambda ack_ts: by_control(handle)(graph, client, channel, user, text, ts, thread_ts, ack_ts, post_ts))   # 제어판 bot_trace: LangSmith 추적

    @app.event("message")
    def on_message(event, client):
        if event.get("channel_type") != "im" or event.get("bot_id") or event.get("subtype"):
            return
        process(event, client, strip_mention(event.get("text") or ""))   # DM도 다른 앱 서명 문구·멘션을 지운다

    @app.event("app_mention")
    def on_mention(event, client):
        """채널에서 @봇 으로 부른 경우. 답변은 해당 메시지의 스레드에 단다(후속 질문도 같은 스레드에서 @봇)."""
        if event.get("bot_id") or event.get("subtype"):
            return
        process(event, client, strip_mention(event.get("text") or ""))

    if TEST_MODE:
        banner = testmode.banner()
        log.warning(banner)
        print(banner)
    # 백그라운드 작업은 추적하지 않는다(untraced): LangSmith에는 사용자 질문 처리만 남긴다
    threading.Thread(target=untraced(refresh_loop), args=(_bg_lock,), daemon=True, name="index-refresh").start()
    threading.Thread(target=untraced(prepare_after_start), args=(_bg_lock,), daemon=True, name="news-warm").start()
    if config.FEED_POLL_ENABLED:
        from src.sources import feeds
        threading.Thread(target=feeds.poll_loop, daemon=True, name="news-feeds").start()    # 네트워크만 쓰므로 모델 잠금과 무관
    if config.DIGEST_ENABLED:
        from src.news import digest
        threading.Thread(target=untraced(digest.scheduler_loop), args=(app.client, _bg_lock), daemon=True, name="news-digest").start()
    else:
        log.info("정기 소식 게시는 꺼져 있습니다 (켜려면 .env에 DIGEST_ENABLED=true)")
    if config.CONTEST_POST_ENABLED:            # 시트만 읽고 모델을 쓰지 않으므로 잠금과 무관
        from src.contest import notice
        threading.Thread(target=untraced(notice.loop), args=(app.client,), daemon=True, name="contest-notice").start()
    else:
        log.info("공모전 게시는 꺼져 있습니다 (켜려면 .env에 CONTEST_POST_ENABLED=true)")
    if config.CODING_POST_ENABLED:             # 웹 앱으로 시트만 읽고 모델을 쓰지 않으므로 잠금과 무관
        from src.coding import notice as coding_notice
        threading.Thread(target=untraced(coding_notice.loop), args=(app.client,), daemon=True, name="coding-notice").start()
    else:
        log.info("코딩 문제 게시는 꺼져 있습니다 (켜려면 .env에 CODING_POST_ENABLED=true)")
    handler = SocketModeHandler(app, config.env("SLACK_APP_TOKEN"))
    if config.HEARTBEAT_URL and config.HEARTBEAT_TOKEN and not TEST_MODE:    # 테스트로 켠 봇이 운영 봇의 멈춤을 가리지 않게
        from src import heartbeat
        threading.Thread(target=heartbeat.loop, args=(lambda: handler.client.is_connected(),), daemon=True, name="heartbeat").start()
    log.info("봇 시작 (모델 %s)", config.GEN_MODEL)
    handler.start()
    return 0


if __name__ == "__main__":
    sys.exit(main())
