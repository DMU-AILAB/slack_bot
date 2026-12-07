import app


def test_strip_mention_basic():
    assert app.strip_mention("<@U0ABC123> 현재 모집 중인 공모전 알려줘") == "현재 모집 중인 공모전 알려줘"


def test_strip_mention_middle_and_label():
    assert app.strip_mention("안녕 <@U0ABC123|inso_bot>   이번 주 뉴스") == "안녕 이번 주 뉴스"


def test_strip_mention_only_mention_is_empty():
    assert app.strip_mention("<@U0ABC123>") == ""


def test_strip_mention_removes_sent_using_signature_added_for_other_apps():
    assert app.strip_mention("<@U0ABC123|Inso Bot> 최근 3일 인공지능 소식 알려줘\n*다음을 사용하여 보냄* <@U0AHZPT3YJD|Claude>") == "최근 3일 인공지능 소식 알려줘"
    assert app.strip_mention("<@U0ABC123> 공모전 뭐 있어? Sent using <@U0AHZPT3YJD|Claude>") == "공모전 뭐 있어?"


def test_special_mentions_and_channel_pings_are_removed_from_the_question():
    from app import strip_mention
    assert strip_mention("<@U0CLZ4FLRDE> <!channel> 엔비디아 소식 <!here> <!everyone>") == "엔비디아 소식"
    assert strip_mention("<!subteam^S123|@팀> 공모전") == "공모전"
