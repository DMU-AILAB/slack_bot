import urllib.robotparser as rp

import pytest

from src import config
from src.sources import feeds, web
from tests.test_feeds import COM, GEEK, atom, rss


def _robots(text):
    p = rp.RobotFileParser()
    p.parse(text.splitlines())
    return p


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(web, "_robots", {})
    monkeypatch.setattr(web, "_host_last", {})
    monkeypatch.setattr(feeds, "_blocked_until", {})
    monkeypatch.setattr(feeds, "_backoff", {})
    monkeypatch.setattr(feeds, "_last_try", {})


def test_crawl_delay_from_robots_is_honored_per_host(monkeypatch):
    monkeypatch.setattr(web, "_robots", {"https://www.aitimes.com": _robots("User-agent: *\nCrawl-delay: 30\n"),
                                         "https://news.hada.io": None})        # 실제 robots.txt를 받으러 인터넷에 나가지 않게
    sleeps = []
    monkeypatch.setattr(web.time, "sleep", lambda s: sleeps.append(s))
    t = [1_800_000_000.0]
    monkeypatch.setattr(web.time, "time", lambda: t[0])
    web.polite_wait("https://www.aitimes.com/rss/allArticle.xml")           # 첫 요청은 기다리지 않음
    t[0] += 5
    web.polite_wait("https://www.aitimes.com/news/articleView.html?idxno=1")  # 5초 뒤 → 약 25초 대기
    assert sleeps == [pytest.approx(25.0)]
    web.polite_wait("https://news.hada.io/topic?id=1")                      # 다른 사이트는 영향 없음(기본 간격만)
    assert len(sleeps) == 1 and web.MAX_CRAWL_DELAY == 60


def test_absurd_crawl_delay_is_capped(monkeypatch):
    monkeypatch.setattr(web, "_robots", {"https://x.test": _robots("User-agent: *\nCrawl-delay: 99999\n")})
    assert web.crawl_delay("https://x.test/a") == web.MAX_CRAWL_DELAY


def test_feed_fetch_respects_robots_disallow(monkeypatch):
    monkeypatch.setattr(web, "_robots", {"https://www.aitimes.com": _robots("User-agent: *\nDisallow: /rss/\n")})
    with pytest.raises(RuntimeError, match="robots"):
        feeds._fetch(COM)


@pytest.mark.parametrize("status", [403, 429, 503])
def test_fetch_raises_blocked_for_rejection_statuses(monkeypatch, status):
    class R:
        content = b""
    R.status_code = status
    monkeypatch.setattr(web, "robots_allows", lambda u: True)
    monkeypatch.setattr(web, "polite_wait", lambda u: None)
    monkeypatch.setattr(feeds.requests, "get", lambda *a, **k: R())
    with pytest.raises(feeds.Blocked):
        feeds._fetch(GEEK)


def test_blocked_feed_backs_off_with_doubling_and_force_does_not_override(tmp_data, monkeypatch):
    clock = [10_000.0]
    monkeypatch.setattr(feeds.time, "monotonic", lambda: clock[0])
    calls = []
    def fetch(feed):
        calls.append(feed.name)
        raise feeds.Blocked("HTTP 429")
    monkeypatch.setattr(feeds, "_fetch", fetch)
    assert set(feeds.poll_once(force=True, now=1_800_000_000).values()) == {-1} and len(calls) == len(feeds.FEEDS)
    assert feeds._backoff["GeekNews"] == feeds.BACKOFF_START_MIN                  # 첫 후퇴 60분
    clock[0] += 600
    assert feeds.poll_once(force=True, now=1_800_000_600) == {} and len(calls) == len(feeds.FEEDS)   # 후퇴 중에는 강제 갱신도 요청하지 않음
    clock[0] += feeds.BACKOFF_START_MIN * 60
    feeds.poll_once(force=True, now=1_800_004_000)
    assert feeds._backoff["GeekNews"] == feeds.BACKOFF_START_MIN * 2 and len(calls) == 2 * len(feeds.FEEDS)      # 풀리면 다시 시도, 또 거부되면 120분
    for _ in range(8):                                                             # 계속 거부되어도 상한(12시간)을 넘지 않음
        clock[0] += feeds.BACKOFF_MAX_MIN * 60 + 1
        feeds.poll_once(force=True, now=1_800_100_000)
    assert feeds._backoff["GeekNews"] == feeds.BACKOFF_MAX_MIN


def test_successful_poll_resets_backoff(tmp_data, monkeypatch):
    clock = [10_000.0]
    monkeypatch.setattr(feeds.time, "monotonic", lambda: clock[0])
    feeds._backoff["GeekNews"] = 240
    monkeypatch.setattr(feeds, "_fetch", lambda f: atom([1]) if f.kind == "atom" else rss([1], f.host))
    feeds.poll_once(force=True, now=1_800_000_000)
    assert "GeekNews" not in feeds._backoff


def test_user_agent_does_not_leak_project_name():
    assert "ailab" not in config.HTTP_USER_AGENT.lower() and "slack" not in config.HTTP_USER_AGENT.lower()


def test_body_fetch_stops_when_time_budget_is_spent(monkeypatch):
    from src.news import cluster as cl, flow
    opened = []
    monkeypatch.setattr(flow, "article_excerpt", lambda url, limit=600: opened.append(url) or "본문")
    monkeypatch.setattr(flow.sm, "summarize_cluster", lambda items: ("제목", "요약"))
    monkeypatch.setattr(config, "NEWS_FETCH_BUDGET_SEC", 0)
    metas = [{"title": f"t{i}", "url": f"https://x/{i}", "source_name": "AI TIMES", "published_epoch": 100 + i, "summary": ""} for i in range(6)]
    top = [cl.Cluster(members=list(range(6)), n_articles=6, n_sources=1, newest_epoch=0)]
    flow.render_issues(top, metas)                                             # 시간 예산이 0이면 하나도 열지 않는다
    assert opened == []
