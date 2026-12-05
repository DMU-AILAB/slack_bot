"""시트의 발행시각이 있으면 그것을, 없으면(옛 행) 수집시간을 기사 기준 시각으로 쓰는지 확인한다."""
from datetime import datetime

from src.common.text import KST
from src.rag import indexer
from src.sources.sheets import NewsRow


def row(pub=None):
    return NewsRow("제목", "u", "AI TIMES", datetime(2026, 12, 4, 9, 7, tzinfo=KST), "요약", pub)


def test_published_time_is_the_reference_time_when_present():
    pub = datetime(2026, 12, 3, 18, 30, tzinfo=KST)
    assert indexer._news_rec(row(pub))["published_epoch"] == int(pub.timestamp())
    assert indexer._news_rec(row())["published_epoch"] == int(datetime(2026, 12, 4, 9, 7, tzinfo=KST).timestamp())   # 옛 행은 수집시간
