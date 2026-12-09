import json
from datetime import datetime

import pytest

from src import config
from src.common.text import KST
from src.rag import indexer
from src.sources import feeds

NOW = datetime(2026, 12, 2, 13, 0, tzinfo=KST).timestamp()
GEEK, KR, COM = (next(f for f in feeds.FEEDS if f.name == n) for n in ("GeekNews", "인공지능신문", "AI TIMES"))
ALL_FEEDS = list(feeds.FEEDS)


@pytest.fixture(autouse=True)
def _three_feeds(monkeypatch):
    """수집 동작 테스트는 처음 세 매체로만(매체를 늘려도 기대값이 흔들리지 않게)."""
    monkeypatch.setattr(feeds, "FEEDS", [GEEK, KR, COM])


def rss(ids, host="www.aitimes.com", pub="Wed, 02 Dec 2026 12:00:00 +0900"):
    items = "".join(f"<item><title><![CDATA[기사 {i} &amp; 테스트]]></title><link>http://{host}/news/articleView.html?idxno={i}</link>"
                    f"<description><![CDATA[<p>설명 <b>{i}</b></p>]]></description><pubDate>{pub}</pubDate></item>" for i in ids)
    return f"<?xml version='1.0'?><rss><channel>{items}</channel></rss>".encode()


def atom(ids, pub="2026-12-02T12:00:00+09:00"):
    es = "".join(f"<entry><title><![CDATA[긱 {i}]]></title><link rel='alternate' href='https://news.hada.io/topic?id={i}&amp;utm_source=geeknews' />"
                 f"<id>https://news.hada.io/topic?id={i}</id><published>{pub}</published>"
                 f"<content type='html'><![CDATA[<div><ul><li><strong>핵심</strong> 하나</li><li>둘 {i}</li></ul></div>]]></content></entry>" for i in ids)
    return f"<?xml version='1.0'?><feed xmlns='http://www.w3.org/2005/Atom'>{es}</feed>".encode()


def test_parse_rss_canonicalizes_url_and_cleans_description():
    out = feeds.parse_feed(rss([218025, 218024]), COM)
    assert out[0]["url"] == "https://www.aitimes.com/news/articleView.html?idxno=218025"          # http→https, 도메인 통일
    assert out[0]["title"] == "기사 218025 & 테스트" and out[0]["summary"] == "설명 218025"          # CDATA·태그 제거
    assert out[0]["source_name"] == "AI TIMES" and out[0]["published_epoch"] == int(datetime(2026, 12, 2, 12, tzinfo=KST).timestamp())


def test_parse_atom_geeknews_strips_utm_and_flattens_list():
    out = feeds.parse_feed(atom([38242]), GEEK)
    assert out[0]["url"] == "https://news.hada.io/topic?id=38242" and out[0]["summary"] == "핵심 하나 둘 38242"
    assert out[0]["published_epoch"] == int(datetime(2026, 12, 2, 12, tzinfo=KST).timestamp())


def test_feed_with_entity_declaration_is_rejected():
    bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><rss><channel><item><title>&a;</title></item></channel></rss>'
    with pytest.raises(ValueError):
        feeds.parse_feed(bomb, COM)


def test_config_matches_requested_intervals_and_counts():
    assert (GEEK.interval_min, GEEK.max_items) == (30, 20)
    assert (KR.interval_min, KR.max_items) == (30, 50)
    assert KR.url.endswith("/rss/allArticle.xml")                      # 섹션 피드(S1N4)는 인공지능신문 기사의 약 4%만 담는다
    assert (COM.interval_min, COM.max_items) == (60, 40)


def test_added_outlets_are_distinct_companies_and_ai_only_flags():
    names = [f.name for f in ALL_FEEDS]
    assert len(names) == len(set(names)) == 10
    assert {"AI포스트", "AI매터스", "디지털투데이", "데이터넷", "아이티데일리", "IT조선", "테크42"} <= set(names)
    assert "바이라인네트워크" not in names                                   # 구글 서버 요청을 403으로 막아 뺌(Apps Script 목록과 같게)
    assert feeds.AI_ONLY_SOURCES == {"AI TIMES", "인공지능신문", "AI포스트", "AI매터스"}         # AI 전문지만 모든 기사를 AI 관련으로
    assert "컴퓨터월드" not in names and "CIO Korea" not in names           # 아이티데일리와 같은 발행인 / 영문 기사 피드


def test_ndsoft_date_without_timezone_is_read_as_kst():
    out = feeds.parse_feed(rss([721250], "www.digitaltoday.co.kr", pub="2026-12-07 17:29:16"),
                           next(f for f in ALL_FEEDS if f.name == "디지털투데이"))
    assert out[0]["url"] == "https://www.digitaltoday.co.kr/news/articleView.html?idxno=721250"
    assert out[0]["published_epoch"] == int(datetime(2026, 12, 7, 17, 29, 16, tzinfo=KST).timestamp())


def test_wordpress_feed_keeps_link_without_tracking_query():
    tech42 = next(f for f in ALL_FEEDS if f.name == "테크42")
    body = ("<?xml version='1.0'?><rss><channel><link>https://www.tech42.co.kr</link>"
            "<item><title>엔비디아 소식</title><link>http://www.tech42.co.kr/2026/12/1207-4/?utm_source=rss&amp;utm_medium=rss#c</link>"
            "<description>설명</description><pubDate>Mon, 07 Dec 2026 09:53:11 +0000</pubDate></item>"
            "<item><title>주소 없는 글</title><link>https://www.tech42.co.kr/</link></item></channel></rss>").encode()
    out = feeds.parse_feed(body, tech42)
    assert [o["url"] for o in out] == ["https://www.tech42.co.kr/2026/12/1207-4/"]
    assert out[0]["published_epoch"] == int(datetime(2026, 12, 7, 18, 53, 11, tzinfo=KST).timestamp())


def _serve(monkeypatch, bodies):
    monkeypatch.setattr(feeds, "_fetch", lambda f: bodies[f.name] if not isinstance(bodies[f.name], Exception) else (_ for _ in ()).throw(bodies[f.name]))


def test_first_poll_seeds_old_articles_with_publication_time_then_new_ones_use_first_seen_time(tmp_data, monkeypatch):
    _serve(monkeypatch, {"GeekNews": atom([2, 1]), "인공지능신문": rss([20], "www.aitimes.kr"), "AI TIMES": rss([102, 101])})
    r = feeds.poll_once(force=True, now=NOW)
    assert r == {"GeekNews": 2, "인공지능신문": 1, "AI TIMES": 2}
    items = {i["url"]: i for i in feeds.load_items()}
    assert all(i["collected_epoch"] == i["published_epoch"] for i in items.values())             # 처음 읽을 때는 과거 글로 취급(쏟아짐 방지)
    _serve(monkeypatch, {"GeekNews": atom([3, 2, 1]), "인공지능신문": rss([20], "www.aitimes.kr"), "AI TIMES": rss([102, 101])})
    assert feeds.poll_once(force=True, now=NOW + 1800) == {"GeekNews": 1, "인공지능신문": 0, "AI TIMES": 0}
    new = {i["url"]: i for i in feeds.load_items()}["https://news.hada.io/topic?id=3"]
    assert new["collected_epoch"] == int(NOW + 1800)                                              # 새 글은 처음 본 시각


def test_changing_feed_url_reseeds_with_publication_time(tmp_data, monkeypatch):
    """읽는 주소를 바꾸면 밀려 들어오는 옛 글을 '지금 처음 본 글'로 찍지 않고 발행 시각을 쓴다."""
    _serve(monkeypatch, {"GeekNews": atom([1]), "인공지능신문": rss([20], "www.aitimes.kr"), "AI TIMES": rss([101])})
    feeds.poll_once(force=True, now=NOW)
    st = feeds.load_store()
    st["seeded"]["인공지능신문"] = "https://www.aitimes.kr/rss/S1N4.xml"            # 예전 주소로 읽던 상태를 흉내
    feeds._save_store(st)
    _serve(monkeypatch, {"GeekNews": atom([1]), "인공지능신문": rss([20, 21], "www.aitimes.kr"), "AI TIMES": rss([101])})
    assert feeds.poll_once(force=True, now=NOW + 7200)["인공지능신문"] == 1             # 21번만 새 글
    new = {i["url"]: i for i in feeds.load_items()}["https://www.aitimes.kr/news/articleView.html?idxno=21"]
    assert new["collected_epoch"] == new["published_epoch"] != int(NOW + 7200)       # 발행 시각을 쓴다
    assert feeds.load_store()["seeded"]["인공지능신문"] == KR.url


def test_interval_is_respected_unless_forced(tmp_data, monkeypatch):
    calls = []
    monkeypatch.setattr(feeds, "_fetch", lambda f: calls.append(f.name) or (atom([1]) if f.kind == "atom" else rss([1], f.host)))
    feeds.poll_once(now=NOW)
    assert sorted(calls) == ["AI TIMES", "GeekNews", "인공지능신문"]
    calls.clear()
    feeds.poll_once(now=NOW + 60)                                      # 간격(30·60분) 전에는 다시 읽지 않는다
    assert calls == []
    feeds.poll_once(force=True, now=NOW + 120)                         # 정리 직전: 간격과 무관하게 전부
    assert sorted(calls) == ["AI TIMES", "GeekNews", "인공지능신문"]


def test_only_newest_40_of_aitimes_feed_are_taken(tmp_data, monkeypatch):
    _serve(monkeypatch, {"GeekNews": atom([]), "인공지능신문": rss([]), "AI TIMES": rss(range(300, 250, -1))})     # 50건(최신순)
    assert feeds.poll_once(force=True, now=NOW)["AI TIMES"] == 40
    urls = {i["url"] for i in feeds.load_items()}
    assert "https://www.aitimes.com/news/articleView.html?idxno=300" in urls and "https://www.aitimes.com/news/articleView.html?idxno=261" in urls
    assert "https://www.aitimes.com/news/articleView.html?idxno=260" not in urls


def test_one_feed_failure_does_not_stop_the_others(tmp_data, monkeypatch):
    _serve(monkeypatch, {"GeekNews": RuntimeError("HTTP 503"), "인공지능신문": rss([20], "www.aitimes.kr"), "AI TIMES": "<rss>깨진 xml".encode()})
    r = feeds.poll_once(force=True, now=NOW)
    assert r["GeekNews"] == -1 and r["AI TIMES"] == -1 and r["인공지능신문"] == 1
    assert [i["url"] for i in feeds.load_items()] == ["https://www.aitimes.kr/news/articleView.html?idxno=20"]


def test_old_items_are_pruned_and_store_is_valid_json(tmp_data, monkeypatch):
    _serve(monkeypatch, {"GeekNews": atom([1]), "인공지능신문": rss([]), "AI TIMES": rss([])})
    feeds.poll_once(force=True, now=NOW)
    later = NOW + (config.FEED_RETENTION_DAYS + 1) * 86400
    _serve(monkeypatch, {"GeekNews": atom([]), "인공지능신문": rss([]), "AI TIMES": rss([])})
    feeds.poll_once(force=True, now=later)
    assert feeds.load_items() == [] and json.loads(feeds._path().read_text(encoding="utf-8"))["seeded"]["GeekNews"]


def test_merge_into_index_keeps_sheet_time_fills_empty_summary_and_adds_new():
    recs = {"aitimes101": {"title": "시트 기사", "url": "https://www.aitimes.com/news/articleView.html?idxno=101", "summary": "", "source_name": "AI TIMES",
                           "published_epoch": 1000, "truncated": False, "topic_id": ""}}
    items = [
        {"title": "시트 기사", "url": "https://www.aitimes.com/news/articleView.html?idxno=101", "summary": "RSS 설명", "source_name": "AI TIMES", "collected_epoch": 5000},
        {"title": "새 기사", "url": "https://www.aitimes.com/news/articleView.html?idxno=102", "summary": "새 설명", "source_name": "AI TIMES", "collected_epoch": 6000},
        {"title": "긱", "url": "https://news.hada.io/topic?id=38000", "summary": "긱 설명", "source_name": "GeekNews", "collected_epoch": 7000},
    ]
    assert indexer._merge_feed(recs, items) == 2
    assert recs["aitimes101"]["published_epoch"] == 1000 and recs["aitimes101"]["summary"] == "RSS 설명"     # 시각은 유지, 요약만 보충
    assert recs["aitimes102"]["published_epoch"] == 6000 and recs["geek38000"]["topic_id"] == "38000"


def test_digest_reads_only_the_sheet_unless_bot_rss_is_turned_on(tmp_data, monkeypatch):
    """기본(봇은 시트만 읽음)에서는 RSS를 직접 읽지 않고, FEED_POLL_ENABLED를 켰을 때만 정리 전에 모든 피드를 한 번 읽는다."""
    from src import config
    from src.news import digest
    seen = []
    monkeypatch.setattr(config, "FEED_POLL_ENABLED", False)
    monkeypatch.setattr(digest.feeds, "poll_once", lambda **kw: seen.append(kw) or {})
    monkeypatch.setattr(digest.indexer, "refresh_channel", lambda n: (True, "ok"))
    monkeypatch.setattr(digest, "collect", lambda s, u: ([], None))
    digest.run_job("morning", None, do_post=False, now=datetime(2026, 12, 2, 9, 20, tzinfo=KST))
    assert seen == []
    monkeypatch.setattr(config, "FEED_POLL_ENABLED", True)
    monkeypatch.setattr(digest.feeds, "poll_once", lambda **kw: seen.append(kw) or {})
    monkeypatch.setattr(digest.indexer, "refresh_channel", lambda n: (True, "ok"))
    monkeypatch.setattr(digest, "collect", lambda s, u: ([], None))
    digest.run_job("morning", None, do_post=False, now=datetime(2026, 12, 2, 9, 20, tzinfo=KST))
    assert seen == [{"force": True}]
    seen.clear()
    digest.run_job("morning", None, do_post=False, refresh=False, now=datetime(2026, 12, 2, 9, 20, tzinfo=KST))
    assert seen == []                                                                              # --no-refresh면 읽지 않음


def test_articles_older_than_retention_are_not_stored_or_counted(tmp_data, monkeypatch):
    old = "Mon, 01 Sep 2026 12:00:00 +0900"                                  # 보관 기한(60일)보다 오래됨
    _serve(monkeypatch, {"GeekNews": atom([]), "인공지능신문": rss([5], "www.aitimes.kr", pub=old) + b"", "AI TIMES": rss([])})
    r1 = feeds.poll_once(force=True, now=NOW)
    r2 = feeds.poll_once(force=True, now=NOW + 60)
    assert r1["인공지능신문"] == 0 and r2["인공지능신문"] == 0 and feeds.load_items() == []   # 매번 "새 글"로 세지 않음


def test_strip_html_drops_inline_tags_without_adding_spaces():
    """'<strong>제안</strong>을'이 '제안 을'로, '<b>Vega</b> 를 공개함</li>'가 '공개함 .'처럼 벌어지지 않게."""
    from src.sources.feeds import _strip_html
    got = _strip_html("<ul><li><strong>재작성 제안</strong>을 거절함</li><li><a href='x'>Vega</a>를 공개함<b></b>.</li></ul>")
    assert got == "재작성 제안을 거절함 Vega를 공개함."


def test_tidy_punct_removes_space_before_punctuation_only():
    from src.common.text import tidy_punct
    assert tidy_punct("Vega 를 공개함 . 속도는 비슷했지만 , 더 느림 (예: A )") == "Vega 를 공개함. 속도는 비슷했지만, 더 느림 (예: A)"
    assert tidy_punct("3.5 버전, v1.2") == "3.5 버전, v1.2"


def test_merge_prefers_clean_rss_summary_over_sheet_summary():
    recs = {"geek1": {"title": "긱", "url": "https://news.hada.io/topic?id=1", "summary": "접근 제한 을 확대함 .", "source_name": "GeekNews",
                      "published_epoch": 1000, "truncated": False, "topic_id": "1"}}
    indexer._merge_feed(recs, [{"title": "긱", "url": "https://news.hada.io/topic?id=1", "summary": "접근 제한을 확대함.", "source_name": "GeekNews", "collected_epoch": 9}])
    assert recs["geek1"]["summary"] == "접근 제한을 확대함." and recs["geek1"]["published_epoch"] == 1000
    indexer._merge_feed(recs, [{"title": "긱", "url": "https://news.hada.io/topic?id=1", "summary": "", "source_name": "GeekNews", "collected_epoch": 9}])
    assert recs["geek1"]["summary"] == "접근 제한을 확대함."                      # RSS 요약이 비어 있으면 그대로
