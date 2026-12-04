"""매일 코딩 문제 운영을 손으로 실행/미리보기.  python coding_daily.py [--post] [--test]

기본은 미리보기(슬랙에 쓰지 않고 상태도 저장하지 않음). 비공개 풀이 검증은 실제로 돌리므로 몇 분 걸릴 수 있다.
--post: 새 알림이 있으면 직전 문제를 채점·정답 공개하고 새 문제 본문+힌트를 실제로 올린다.
--test: 테스트 채널·data-test 로 실행(운영 채널은 건드리지 않음).
"""
import argparse
import sys
import threading

from src import testmode

TEST_MODE = testmode.apply(sys.argv)   # src.config를 import하기 전에 호출해야 한다

from src import config
from src.common.logging_setup import setup_logging
from src.coding import daily
from src.rag.indexer import slack_client


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--post", action="store_true", help="채널에 실제로 게시하고 상태를 저장")
    args = ap.parse_args()
    config.ensure_dirs()
    setup_logging()
    if TEST_MODE:
        print(testmode.banner())
    lines = daily.tick(slack_client(), threading.Lock(), dry_run=not args.post)
    if not lines:
        print("처리할 새 알림이 없습니다.")
    for i, text in enumerate(lines, 1):
        print(f"\n── 메시지 {i} ─────────────────\n{text}")
    print("\n✅ 게시했습니다." if args.post and lines else ("\n— 미리보기입니다. 실제로 올리려면 --post" if not args.post else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
