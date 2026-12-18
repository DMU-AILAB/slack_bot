"""모델(Ollama) 호출 잠금. 질문 전체가 아니라 모델을 부르는 순간에만 잡는다.

파이(4GB)는 모델을 한 번에 하나만 올리고(OLLAMA_MAX_LOADED_MODELS=1), CPU라 호출 하나가 수십 초~수 분 걸린다.
질문 전체를 한 줄로 세우면 이슈 요약(7~8분)·수상작 분석(약 9분) 뒤에 '이번 주 마감 공모전' 같은 목록 질문도 그만큼 기다린다.
그래서 호출 단위로 잠그고, 질문 임베딩처럼 짧은 호출(urgent)이 기다리면 긴 호출보다 먼저 들여보낸다.
목록 질문은 긴 작업의 모델 호출 사이에 끼어 답한다(최대 호출 하나만 기다림).
"""
from __future__ import annotations

import contextvars
import threading
from contextlib import contextmanager
from typing import Callable


class ModelGate:
    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._busy = False
        self._owner: int | None = None
        self._urgent_waiting = 0

    @contextmanager
    def hold(self, urgent: bool = False, kind: str = ""):
        """kind='generate'면 생성 모델 호출. 이 질문의 진행 표시(listener)에 '기다리는 중'·'생성 중'을 알린다.
        같은 스레드가 이미 쥐고 있으면 그대로 통과한다(embed_query가 안에서 embed_documents를 부른다)."""
        if self._owner == threading.get_ident():
            yield
            return
        if self._busy or (not urgent and self._urgent_waiting):     # 표시용이라 잠금 밖에서 본다(슬랙 호출 중 다른 스레드를 막지 않게)
            _notify("wait")
        with self._cond:
            if urgent:
                self._urgent_waiting += 1
                try:
                    while self._busy:
                        self._cond.wait()
                finally:
                    self._urgent_waiting -= 1
            else:
                while self._busy or self._urgent_waiting:
                    self._cond.wait()
            self._busy = True
            self._owner = threading.get_ident()
        if kind:
            _notify(kind)
        try:
            yield
        finally:
            with self._cond:
                self._busy = False
                self._owner = None
                self._cond.notify_all()

    def busy(self) -> bool:
        return self._busy


GATE = ModelGate()

# 질문 하나를 처리하는 동안 진행 표시 함수를 걸어 둔다(LangGraph 노드에도 컨텍스트 변수가 이어진다)
listener: contextvars.ContextVar[Callable[[str], None] | None] = contextvars.ContextVar("model_gate_listener", default=None)


def _notify(event: str) -> None:
    fn = listener.get()
    if fn:
        try:
            fn(event)
        except Exception:          # 진행 표시 실패가 모델 호출을 막으면 안 된다
            pass


def announce(text: str) -> None:
    """오래 걸리는 작업이 진행 표시에 직접 안내문(예상 시간 등)을 건다. 이 질문의 진행 표시가 없으면(백그라운드) 아무것도 안 한다."""
    _notify(NOTE_PREFIX + text)


NOTE_PREFIX = "note:"
