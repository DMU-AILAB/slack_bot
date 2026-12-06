"""터미널에서 봇 그래프를 직접 시험한다(슬랙·토큰 없음).  python terminal.py [--no-mcp] [--test]

질문을 입력하면 실행 경로(노드), 호출된 MCP 도구, 답과 📚 근거가 출력된다. 같은 세션 안에서는 같은 스레드로 취급하므로
"그 공고 마감 3일 전에 알려줘" 같은 이어 묻기와 ⏸ 승인 요청(승인/거부)도 그대로 시험할 수 있다. 종료는 빈 줄 또는 Ctrl-D.
"""
import os
import sys

from src import testmode

TEST_MODE = testmode.apply(sys.argv)
NO_MCP = "--no-mcp" in sys.argv
if NO_MCP:
    sys.argv.remove("--no-mcp")
    os.environ["MCP_ENABLED"] = "false"

from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from src.common.text import kst_today
from src.graph import build_graph
from src.toolbox import client


def main() -> int:
    graph = build_graph(MemorySaver())
    cfg = {"configurable": {"thread_id": "terminal:1"}}
    print(testmode.banner() if TEST_MODE else "운영 데이터(읽기 전용 질문 위주)로 실행합니다.")
    print("MCP 도구: " + ("끔(--no-mcp, 같은 함수를 직접 호출)" if NO_MCP else "켬(mcp_server.py를 자식 프로세스로 실행)"))
    print("질문을 입력하세요. 빈 줄이면 종료합니다.\n")
    try:
        while True:
            try:
                q = input("질문> ").strip()
            except EOFError:
                break
            if not sys.stdin.isatty():              # 파이프·파일로 질문을 넣을 때는 입력이 화면에 안 보이므로 되비춰 준다(캡처·재현용)
                print(q)
            if not q:
                break
            snap = graph.get_state(cfg)
            inp = Command(resume=q) if snap.next else {"question": q, "user_hash": "terminal", "today": kst_today().isoformat(),
                                                        "slack_channel": "terminal", "slack_thread": "terminal"}
            path, waiting = [], None
            for update in graph.stream(inp, cfg, stream_mode="updates"):
                for node, val in update.items():
                    if node == "__interrupt__":
                        waiting = val[0].value["text"]
                    else:
                        path.append(node)
            vals = graph.get_state(cfg).values
            print("경로:", " → ".join(path) or "(재개)")
            if vals.get("tool_calls"):
                print("MCP 도구:", ", ".join(dict.fromkeys(vals["tool_calls"])))
            print(waiting if waiting else vals.get("answer", ""))
            print()
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
