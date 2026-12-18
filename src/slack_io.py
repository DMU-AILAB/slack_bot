"""슬랙 답변 포맷, 메시지 분할, ack/update, 진행 상황 (상세구현명세서 7.1)."""
import logging
import time

from src import config
from src.model_gate import NOTE_PREFIX

log = logging.getLogger(__name__)

MSG_READING = "읽는 중…"
MSG_QUEUED = "읽는 중… ({n}번째 대기)"
MSG_OLLAMA_DOWN = "답을 만드는 모델이 응답하지 않습니다. 잠시 뒤(1~2분) 다시 질문해 주세요. 계속되면 운영자에게 알려 주세요."
# 모델 호출 단계별 안내(질문이나 자료 내용은 넣지 않는다)
MODEL_EVENT_LABELS = {
    "wait": "다른 질문의 답을 만드는 중이라 잠시 기다리는 중…",
    "generate": "답을 생성하는 중… (모델이 문장을 쓰는 단계라 몇 분 걸릴 수 있습니다. 오래 걸리면 다 된 뒤 새 메시지로 알려 드립니다)",
}
MSG_ERROR = "처리 중 오류가 났습니다. 잠시 뒤 다시 시도해 주세요."
MSG_PAUSED = "지금은 운영자가 봇 답변을 잠시 멈춰 두었습니다. 잠시 뒤 다시 질문해 주세요."
MSG_ANSWER_BELOW = "답을 다 만들어 아래 새 메시지로 올렸습니다."
MSG_NOTIFY_HINT = "다 되면 답을 새 메시지로 올려 알림이 가게 할게요. 다른 일을 하다 오셔도 됩니다."
MSG_EXPIRED = "이전 질문의 답변 대기 시간이 지났습니다. 질문을 다시 보내 주세요."

# 그래프 노드 이름 → 진행 문구 (사용자 질문이나 자료 내용은 넣지 않는다)
PROGRESS_LABELS = {
    "parse": "질문을 읽는 중…",
    "contest_prepare": "공모전 자료를 확인하는 중…",
    "contest_answer": "공모전 답변을 정리하는 중…",
    "news_answer": "기사를 모아 정리하는 중…",
    "c_resolve": "대상 문제를 찾는 중…",
    "c_fetch": "문제 페이지를 읽는 중…",
    "c_generate": "풀이를 생성하는 중…",
    "c_run": "예시로 실행해 검증하는 중…",
    "w_queries": "검색어를 만드는 중…",
    "w_search": "웹에서 검색하는 중…",
    "w_select": "읽을 페이지를 고르는 중…",
    "w_read": "페이지를 읽는 중…",
    "w_extract": "수상 항목을 추출하는 중…",
    "w_synth": "공통 특징을 정리하는 중…",
}


def split_message(text: str, limit: int = config.MAX_CHARS_PER_MESSAGE) -> list[str]:
    """문단 단위로 묶어 limit 이하로 나눈다. 코드블록이 잘리면 닫고 다음 조각에서 다시 연다."""
    if len(text) <= limit:
        return [text]
    chunks, cur = [], ""
    for para in text.split("\n\n"):
        piece = para if not cur else "\n\n" + para
        if len(cur) + len(piece) <= limit:
            cur += piece
            continue
        if cur:
            chunks.append(cur)
        while len(para) > limit:  # 한 문단이 너무 길면 줄 단위로 자름
            cut = para.rfind("\n", 0, limit)
            cut = cut if cut > 0 else limit
            chunks.append(para[:cut])
            para = para[cut:].lstrip("\n")
        cur = para
    if cur:
        chunks.append(cur)
    fixed, reopen = [], False
    for c in chunks:
        if reopen:
            c = "```\n" + c
        reopen = c.count("```") % 2 == 1
        fixed.append(c + ("\n```" if reopen else ""))
    return fixed


def post_answer(client, channel: str, thread_ts: str | None, ack_ts: str, text: str, notify_user: str | None = None) -> None:
    """첫 조각은 '읽는 중…' 메시지를 교체하고, 나머지는 같은 스레드에(thread_ts가 None이면 채널에 이어서) 보낸다.
    notify_user가 있으면(오래 걸린 답) 고쳐 쓴 메시지는 알림이 가지 않으므로 답을 모두 새 메시지로 올리고,
    채널에서는 질문한 사람을 불러 알림이 가게 한다(DM은 새 메시지만으로 알림이 간다). '읽는 중…' 메시지는 안내 한 줄로 바꾼다."""
    parts = split_message(text)
    opts = dict(unfurl_links=False, unfurl_media=False)
    where = {"thread_ts": thread_ts} if thread_ts else {}
    if notify_user:
        try:
            client.chat_update(channel=channel, ts=ack_ts, text=MSG_ANSWER_BELOW)
        except Exception:
            log.debug("안내 문구로 바꾸기 실패", exc_info=True)
        if not channel.startswith("D"):
            parts[0] = f"<@{notify_user}> " + parts[0]
        for p in parts:
            client.chat_postMessage(channel=channel, text=p, **where, **opts)
        return
    client.chat_update(channel=channel, ts=ack_ts, text=parts[0], **opts)
    for p in parts[1:]:
        client.chat_postMessage(channel=channel, text=p, **where, **opts)


class Progress:
    """같은 메시지를 갱신해 진행 상황을 보인다. 슬랙 호출 제한 때문에 최소 간격을 둔다.
    작업이 안내문(예상 시간)을 걸면 그 뒤로는 일반 문구('생성하는 중…')로 덮지 않고, 답은 알림이 가도록 새 메시지로 올린다."""

    def __init__(self, client, channel: str, ack_ts: str):
        self.client, self.channel, self.ack_ts = client, channel, ack_ts
        self.last_sent, self.last_text = 0.0, MSG_READING
        self.started = time.time()
        self.note: str | None = None

    def update(self, node: str, extra: str = "") -> None:
        label = PROGRESS_LABELS.get(node)
        if not label or self.note:
            return
        self._send(label + (f" {extra}" if extra else ""))

    def model_event(self, event: str) -> None:
        """모델 잠금에서 오는 알림('wait', 'generate', 'note:안내문'). 사용자가 알아야 하므로 간격 제한 없이 바로 보인다."""
        if event.startswith(NOTE_PREFIX):
            self.note = event[len(NOTE_PREFIX):]
            self._send(self.note, force=True)
            return
        if self.note:
            if event == "wait":
                self._send(self.note + "\n_(지금은 다른 질문의 답을 먼저 만드는 중이라, 그 뒤에 이어서 합니다)_", force=True)
            elif event == "generate":
                self._send(self.note, force=True)
            return
        label = MODEL_EVENT_LABELS.get(event)
        if label:
            self._send(label, force=True)

    def should_notify(self) -> bool:
        """예상 시간을 안내했거나 NOTIFY_AFTER_SEC를 넘겼으면 답을 새 메시지로(알림이 가게)."""
        return bool(self.note) or time.time() - self.started >= config.NOTIFY_AFTER_SEC

    def _send(self, text: str, force: bool = False) -> None:
        now = time.time()
        if text == self.last_text or (not force and now - self.last_sent < config.PROGRESS_MIN_INTERVAL_SEC):
            return
        try:
            self.client.chat_update(channel=self.channel, ts=self.ack_ts, text=text)
            self.last_sent, self.last_text = now, text
        except Exception:  # 진행 표시 실패가 답변을 막으면 안 된다
            log.debug("진행 상황 갱신 실패", exc_info=True)
