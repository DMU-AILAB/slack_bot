
from src.sources import slack_history as sh


def test_geeknews_title_topic_id_utm_and_truncation(slack_msgs):
    a = sh.parse_news_message(slack_msgs["geeknews"])
    assert a.source_name == "GeekNews" and a.title == "새로운 LLM 추론 서버 공개"
    assert a.url == "https://news.hada.io/topic?id=37140" and a.topic_id == "37140"
    assert a.truncated and "처리량" in a.summary


def test_aitimes_from_blocks(slack_msgs):
    a = sh.parse_news_message(slack_msgs["aitimes"])
    assert a.source_name == "AI TIMES" and a.url.endswith("idxno=203456")
    assert a.summary.startswith("오픈AI가") and a.truncated


def test_other_and_system_messages_ignored(slack_msgs):
    assert sh.parse_news_message(slack_msgs["other"]) is None
    for k in ("programmers", "swea", "exhausted"):                         # 코딩 문제 알림(채널을 함께 쓸 때)은 기사로 읽지 않는다
        assert sh.parse_news_message(slack_msgs[k]) is None
