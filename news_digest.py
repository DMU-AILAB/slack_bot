"""정기 소식 게시를 손으로 실행/미리보기.  python news_digest.py --job morning|lunch|evening [--post] [--test] [--no-refresh]

기본은 미리보기(슬랙에 쓰지 않고 상태도 바꾸지 않음). --post 를 주면 소식 채널에 실제로 올리고 '했음'으로 기록한다.
--test: 테스트 채널·data-test 로 실행(운영 채널은 건드리지 않음).
"""
import argparse
import sys

from src import testmode

TEST_MODE = testmode.apply(sys.argv)   # src.config를 import하기 전에 호출해야 한다

from src import config
from src.common.logging_setup import setup_logging
from src.news import digest


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--job", required=True, choices=[k for k, *_ in config.DIGEST_SLOTS])
    ap.add_argument("--post", action="store_true", help="소식 채널에 실제로 게시")
    ap.add_argument("--no-refresh", action="store_true", help="슬랙·시트를 다시 읽지 않고 현재 인덱스로")
    ap.add_argument("--at", help="이 시각(KST, 예: '2026-11-27 18:30')에 실행한 것으로 미리보기. --post와 함께 쓸 수 없음")
    args = ap.parse_args()
    if args.at and args.post:
        ap.error("--at은 미리보기 전용입니다(--post와 함께 쓸 수 없음)")
    config.ensure_dirs()
    setup_logging()
    if TEST_MODE:
        print(testmode.banner())
    client = None
    if args.post:
        from src.rag.indexer import slack_client
        client = slack_client()
    now = None
    if args.at:
        from datetime import datetime
        from src.common.text import KST
        now = datetime.strptime(args.at, "%Y-%m-%d %H:%M").replace(tzinfo=KST)
    text = digest.run_job(args.job, client, do_post=args.post, refresh=not args.no_refresh, now=now,
                          schedule_only=bool(args.at))
    if args.post:
        print("✅ 게시했습니다." if text else "게시할 새 기사가 없어 건너뛰었습니다.")
    else:
        print(text or "(게시할 새 기사가 없습니다)")
        print("\n— 미리보기입니다. 실제로 올리려면 --post")
    return 0


if __name__ == "__main__":
    sys.exit(main())
