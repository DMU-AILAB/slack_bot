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


def test_background_refresh_holds_the_model_lock_and_survives_errors(monkeypatch):
    import threading
    import app
    seen = {"locked": [], "calls": 0}
    sem = threading.Semaphore(1)

    def fake_refresh_all():
        seen["calls"] += 1
        seen["locked"].append(not sem.acquire(blocking=False))        # 갱신 중에는 질문 처리와 같은 잠금을 쥐고 있어야 한다
        if seen["calls"] == 1:
            raise RuntimeError("네트워크 오류")                         # 한 번 실패해도 다음 주기에 다시 시도한다
        return {"news": (True, "소식 3건")}
    ticks = iter([None, None, KeyboardInterrupt])

    def fake_sleep(_):
        nxt = next(ticks)
        if nxt is KeyboardInterrupt:
            raise KeyboardInterrupt
    monkeypatch.setattr(app.indexer, "refresh_all", fake_refresh_all)
    monkeypatch.setattr(app.time, "sleep", fake_sleep)
    monkeypatch.setattr(app, "warm_news_cache", lambda sem: None)      # 이슈 요약 미리 만들기는 실제 색인·Ollama를 쓰므로 여기선 빼고 따로 시험
    try:
        app.refresh_loop(sem, interval_sec=1)
    except KeyboardInterrupt:
        pass
    assert seen["calls"] == 2 and seen["locked"] == [True, True]


def test_warm_news_cache_runs_each_question_under_the_lock_and_survives_a_failure(monkeypatch):
    import threading
    import app
    from src.news import flow as news_flow
    sem = threading.Semaphore(1)
    seen = []

    def fake_answer(q, today=None):
        seen.append((q, not sem.acquire(blocking=False)))           # 실행 중에는 잠금을 쥐고 있어야 하고
        if len(seen) == 1:
            raise RuntimeError("모델 오류")                            # 하나가 실패해도 다음 질문은 이어서
        return "답", []
    monkeypatch.setattr(news_flow, "answer", fake_answer)
    app.warm_news_cache(sem)
    assert [q for q, _ in seen] == list(app.WARM_QUESTIONS) and all(locked for _, locked in seen)
    assert sem.acquire(blocking=False)                               # 끝난 뒤에는 잠금이 풀려 있다
