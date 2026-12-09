"""봇 쪽 MCP 클라이언트. mcp_server.py 를 자식 프로세스(stdio)로 띄우고 도구를 호출한다.

- 서버는 처음 호출할 때 한 번 띄우고 계속 쓴다. 인덱스가 갱신되면(state.json 변경) 서버를 다시 띄워 새 인덱스를 읽게 한다.
- MCP_ENABLED=false 이거나 서버를 띄우지 못하면 같은 함수를 직접 호출한다(결과의 via 가 'direct').
"""
import asyncio
import json
import logging
import os
import sys
import threading

from src import config
from src.toolbox import impl

log = logging.getLogger(__name__)
SERVER = config.ROOT / "mcp_server.py"
CALL_TIMEOUT_SEC = 60


class ToolClient:
    def __init__(self):
        self._loop = None
        self._thread = None
        self._client = None
        self._stamp = None
        self._lock = threading.Lock()

    # ---- 서버 수명
    def _state_stamp(self):
        try:
            return config.STATE_FILE.stat().st_mtime
        except OSError:
            return None

    def _run(self, coro, timeout=CALL_TIMEOUT_SEC):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    def _start(self):
        from fastmcp import Client
        from fastmcp.client.transports import StdioTransport
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
            self._thread = threading.Thread(target=self._loop.run_forever, daemon=True, name="mcp-client")
            self._thread.start()
        transport = StdioTransport(command=sys.executable, args=[str(SERVER)], env=dict(os.environ), cwd=str(config.ROOT))
        client = Client(transport)

        async def go():
            await client.__aenter__()
        self._run(go(), timeout=60)
        self._client, self._stamp = client, self._state_stamp()
        log.info("MCP 서버 시작")

    def close(self):
        if self._client is not None:
            try:
                self._run(self._client.__aexit__(None, None, None), timeout=10)
            except Exception:
                log.exception("MCP 서버 종료 중 오류")
            self._client = None

    def warm(self) -> bool:
        """MCP 서버를 미리 띄워 둔다(색인이 바뀌었으면 다시 띄움). 서버 시작에 4~5초가 걸려서, 색인 갱신 직후 백그라운드에서
        불러 두면 그다음 질문의 도구 호출은 기다리지 않는다(떠 있는 서버 호출은 약 0.02초). 실패해도 질문 때 다시 시도한다."""
        if not config.MCP_ENABLED:
            return False
        try:
            with self._lock:
                if self._client is not None and self._stamp != self._state_stamp():
                    self.close()
                if self._client is None:
                    self._start()
            return True
        except Exception as e:
            log.warning("MCP 서버 미리 띄우기 실패: %s", type(e).__name__)
            with self._lock:
                self.close()
            return False

    # ---- 호출
    def call(self, name: str, args: dict):
        """(결과, 경로) 를 돌려준다. 경로는 'mcp' 또는 'direct'."""
        if name not in impl.REGISTRY:
            raise ValueError(f"알 수 없는 도구: {name}")
        if config.MCP_ENABLED:
            try:
                with self._lock:
                    if self._client is not None and self._stamp != self._state_stamp():
                        self.close()                                  # 새 인덱스를 읽도록 서버를 다시 띄운다
                    if self._client is None:
                        self._start()
                    res = self._run(self._client.call_tool(name, args))
                return _unwrap(res), "mcp"
            except Exception as e:                      # FutureTimeout 포함
                log.warning("MCP 호출 실패(%s: %s), 직접 호출로 대체", name, type(e).__name__)
                with self._lock:
                    self.close()                        # 서버 자식 프로세스를 남기지 않고 정리한다(다음 호출 때 새로 띄움)
        return impl.REGISTRY[name](**args), "direct"


def _unwrap(res):
    data = getattr(res, "data", None)
    if data is None:
        sc = getattr(res, "structured_content", None)
        data = sc.get("result", sc) if isinstance(sc, dict) else sc
    if data is None:
        text = "".join(getattr(c, "text", "") for c in getattr(res, "content", []))
        data = json.loads(text) if text else None
    return _plain(data)


def _plain(x):
    """fastmcp가 돌려주는 객체(dataclass 등)를 dict/list로 정리."""
    if isinstance(x, list):
        return [_plain(i) for i in x]
    if isinstance(x, dict):
        return {k: _plain(v) for k, v in x.items()}
    if hasattr(x, "model_dump"):
        return _plain(x.model_dump())
    if hasattr(x, "__dict__") and not isinstance(x, (str, int, float, bool)):
        return _plain(vars(x))
    return x


_client = ToolClient()


def call(name: str, args: dict):
    return _client.call(name, args)


def warm() -> bool:
    return _client.warm()


def close() -> None:
    _client.close()
