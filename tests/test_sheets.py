from datetime import date

from src.sources import sheets

CONTEST = """수집시간,공모전 제목,주소,시작일,마감일
2026-03-27 11:09,"의료 AI 해커톤 (~11/30)",https://linkareer.com/activity/365981,,
2026-11-10 12:40,데이터 분석 대회,https://linkareer.com/activity/111,2026-11-01,2026-12-05
2026-11-10 12:41,주소 없음,,,
"""
NEWS = """수집시간,기사 제목,주소
2026-03-29 4:08,오픈AI 발표,https://www.aitimes.kr/news/articleView.html?idxno=1
2026-10-30 9:00,구글 발표,https://www.aitimes.com/news/articleView.html?idxno=2
"""


def test_contest_rows_header_mapping_and_deadline_fallback():
    rows = sheets.parse_contest_rows(sheets.parse_csv_text(CONTEST))
    assert len(rows) == 2                                  # 주소 없는 행은 건너뜀
    assert rows[0].deadline == date(2026, 11, 30) and rows[0].deadline_source == "title"
    assert rows[0].start is None
    assert rows[1].deadline == date(2026, 12, 5) and rows[1].deadline_source == "sheet"
    assert rows[0].activity_id == "365981"


def test_news_rows_source_names():
    rows = sheets.parse_news_rows(sheets.parse_csv_text(NEWS))
    assert [r.source_name for r in rows] == ["인공지능신문", "AI TIMES"]
    assert rows[0].collected_at.hour == 4 and rows[0].collected_at.minute == 8


def test_csv_extra_columns_are_ignored():
    """헤더보다 칸이 많은 행(예: 남아 있는 D열 값)이 있어도 파싱이 깨지지 않는다."""
    from src.sources.sheets import parse_csv_text
    rows = parse_csv_text("수집시간,기사 제목,주소\n2026-11-20 09:00:00,제목,https://x.test/a,2026-11-19\n")
    assert rows == [{"수집시간": "2026-11-20 09:00:00", "기사 제목": "제목", "주소": "https://x.test/a"}]


def test_csv_url_converts_edit_links_only():
    from src.sources.sheets import csv_url
    assert csv_url("https://docs.google.com/spreadsheets/d/ABC_def-1/edit?usp=sharing#gid=42") == \
        "https://docs.google.com/spreadsheets/d/ABC_def-1/export?format=csv&gid=42"
    assert csv_url("https://docs.google.com/spreadsheets/d/ABC/edit") == \
        "https://docs.google.com/spreadsheets/d/ABC/export?format=csv"
    pub = "https://docs.google.com/spreadsheets/d/e/2PACX-xyz/pub?output=csv"
    assert csv_url(pub) == pub


def test_fetch_csv_rejects_html(monkeypatch):
    import pytest
    from src.sources import sheets

    class R:
        headers = {"content-type": "text/html; charset=utf-8"}
        text = "<!DOCTYPE html><html></html>"
        def raise_for_status(self): pass
    monkeypatch.setattr(sheets.requests, "get", lambda *a, **k: R())
    with pytest.raises(sheets.SheetNotCsv):
        sheets.fetch_csv("https://example.test/x")


def test_news_rows_read_summary_column_and_tolerate_old_three_column_sheets():
    from src.sources import sheets
    rows = [
        {"수집시간": "2026-12-01 09:05", "기사 제목": "새 기사", "주소": "https://www.aitimes.kr/news/articleView.html?idxno=1", "요약": "RSS 설명입니다."},
        {"수집시간": "2026-11-30 09:05", "기사 제목": "옛 기사", "주소": "https://www.aitimes.com/news/articleView.html?idxno=2"},      # 요약 열이 없던 시절
        {"수집시간": "2026-12-01 09:06", "기사 제목": "긱뉴스", "주소": "https://news.hada.io/topic?id=3&utm_source=geeknews", "요약": "목록 요약", "발행시각": "2026-12-01T09:00:00+09:00"},
    ]
    out = sheets.parse_news_rows(rows)
    assert [r.summary for r in out] == ["RSS 설명입니다.", "", "목록 요약"]
    assert out[2].source_name == "GeekNews" and "utm_" not in out[2].url


def test_geeknews_sheet_url_is_optional_for_startup():
    from src import config
    assert "SHEET_CSV_NEWS_GEEKNEWS" not in config.APP_REQUIRED and "news_geeknews" in config.SHEET_URL_VARS


def test_contest_host_column_is_read_and_optional():
    head = "수집시간,공모전 제목,주소,시작일,마감일"
    a = sheets.parse_contest_rows(sheets.parse_csv_text(
        head + ",주최\n2026-12-02 12:40,A 공모전,https://linkareer.com/activity/1,,2026-12-14,  선봄(SEONBOM) \n"))
    assert a[0].host == "선봄(SEONBOM)" and a[0].deadline.isoformat() == "2026-12-14"
    b = sheets.parse_contest_rows(sheets.parse_csv_text(head + "\n2026-12-02 12:40,B 공모전,https://linkareer.com/activity/2,,\n"))
    assert b[0].host == ""                       # 옛 시트(주최 열 없음)도 그대로 읽는다


def test_contest_targets_column_is_read_and_optional():
    head = "수집시간,공모전 제목,주소,시작일,마감일,주최,참가 대상"
    a = sheets.parse_contest_rows(sheets.parse_csv_text(head + "\n2026-12-02 12:40,A,https://linkareer.com/activity/1,,2026-12-14,X,\"청소년, 대학생\"\n"))
    assert a[0].targets == "청소년, 대학생"
    b = sheets.parse_contest_rows(sheets.parse_csv_text("수집시간,공모전 제목,주소\n2026-12-02 12:40,B,https://linkareer.com/activity/2\n"))
    assert b[0].targets == ""


def test_news_rows_read_published_time_and_fall_back_to_collection_time():
    rows = [
        {"수집시간": "2026-12-04 9:07", "기사 제목": "발행시각 있음", "주소": "https://www.aitimes.kr/news/articleView.html?idxno=1", "요약": "s", "발행시각": "2026-12-03 18:30"},
        {"수집시간": "2026-12-04 9:07", "기사 제목": "발행시각 없음(옛 행)", "주소": "https://www.aitimes.com/news/articleView.html?idxno=2"},
    ]
    a, b = sheets.parse_news_rows(rows)
    assert (a.published_at.day, a.published_at.hour, a.collected_at.day) == (3, 18, 4) and a.source_name == "인공지능신문"
    assert b.published_at is None and b.summary == ""                                    # 옛 3열 시트도 그대로 읽는다


def test_contest_prize_and_benefit_columns_are_read():
    head = "수집시간,공모전 제목,주소,시작일,마감일,주최,참가 대상,시상 규모(만원),혜택"
    a = sheets.parse_contest_rows(sheets.parse_csv_text(head + "\n2026-12-02 12:40,A,https://linkareer.com/activity/1,,,X,대학생,\"1,000\",\"인턴/정규직채용, 기술 세미나 발표\"\n"))
    assert a[0].prize_man == 1000 and a[0].benefits == "인턴/정규직채용, 기술 세미나 발표"
    b = sheets.parse_contest_rows(sheets.parse_csv_text(head + "\n2026-12-02 12:40,B,https://linkareer.com/activity/2,,,X,,,\n"))
    assert b[0].prize_man == 0 and b[0].benefits == ""


def test_news_rows_take_source_name_from_column_when_present():
    rows = [{"수집시간": "2026-12-09 9:00", "기사 제목": "A", "주소": "https://www.tech42.co.kr/2026/12/8-557/", "매체": "테크42"},
            {"수집시간": "2026-12-09 9:00", "기사 제목": "B", "주소": "https://www.aitimes.kr/news/articleView.html?idxno=1"}]
    a, b = sheets.parse_news_rows(rows)
    assert a.source_name == "테크42" and b.source_name == "인공지능신문"


def test_extra_tab_rows_get_source_name_from_domain():
    rows = [{"수집시간": "2026-12-09 9:00", "기사 제목": t, "주소": u} for t, u in (
        ("A", "https://www.datanet.co.kr/news/articleView.html?idxno=2"), ("B", "https://aimatters.co.kr/news-report/64888/"),
        ("C", "https://www.aipostkorea.com/news/articleView.html?idxno=5"), ("D", "https://example.com/x"))]
    assert [r.source_name for r in sheets.parse_news_rows(rows)] == ["데이터넷", "AI매터스", "AI포스트", "기타"]


def test_news_extra_variable_takes_several_tab_urls(tmp_data, monkeypatch):
    from src.rag import indexer
    seen = []
    monkeypatch.setenv("SHEET_CSV_NEWS_EXTRA", "https://x/pub?gid=1&output=csv, https://x/pub?gid=2&output=csv")
    for k in ("SHEET_CSV_NEWS_INAI", "SHEET_CSV_NEWS_AITIMES", "SHEET_CSV_NEWS_GEEKNEWS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(indexer.sheets, "fetch_csv", lambda u: seen.append(u) or [])
    monkeypatch.setattr(indexer, "channel_id", lambda n: None)
    monkeypatch.setattr(indexer, "upsert_changed", lambda n, docs: (0, len(docs)))
    indexer.index_news()
    assert seen == ["https://x/pub?gid=1&output=csv", "https://x/pub?gid=2&output=csv"]


def test_news_title_html_entities_are_decoded():
    rows = [{"수집시간": "2026-12-09 9:00", "기사 제목": "정수론 난제 &#8216;abc 추측&#8217; 증명", "주소": "https://aimatters.co.kr/news-report/65031/",
             "요약": "A &amp; B"}]
    r = sheets.parse_news_rows(rows)[0]
    assert r.title == "정수론 난제 ‘abc 추측’ 증명" and r.summary == "A & B"


def test_news_older_than_keep_days_is_not_indexed_and_is_deleted(tmp_data, monkeypatch):
    from datetime import timedelta
    from src import config
    from src.common.text import kst_now
    from src.rag import indexer
    monkeypatch.setenv("SHEET_CSV_NEWS_INAI", "https://x/pub?gid=1&output=csv")
    for k in ("SHEET_CSV_NEWS_AITIMES", "SHEET_CSV_NEWS_GEEKNEWS", "SHEET_CSV_NEWS_EXTRA"):
        monkeypatch.delenv(k, raising=False)
    fmt = lambda d: (kst_now() - timedelta(days=d)).strftime("%Y-%m-%d %H:%M")
    rows = [{"수집시간": fmt(d), "기사 제목": f"AI 기사 {d}", "주소": f"https://www.aitimes.kr/news/articleView.html?idxno={d}"} for d in (1, 89, 91, 200)]
    monkeypatch.setattr(indexer.sheets, "fetch_csv", lambda u: rows)
    got, deleted = [], []
    monkeypatch.setattr(indexer, "upsert_changed", lambda n, docs: got.extend(docs) or (len(docs), len(docs)))
    monkeypatch.setattr(indexer, "delete_older", lambda n, f, before: deleted.append((n, f, before)) or 2)
    msg = indexer.index_news()
    assert sorted(m["title"] for _, _, m in got) == ["AI 기사 1", "AI 기사 89"]             # 90일 지난 행은 색인하지 않음
    assert deleted[0][:2] == ("news", "published_epoch") and "2건 제외" in msg and "오래된 문서 2개 삭제" in msg
    assert abs(deleted[0][2] - (kst_now() - timedelta(days=config.NEWS_KEEP_DAYS)).timestamp()) < 5


def test_old_cache_files_are_pruned_but_top_level_files_are_kept(tmp_data):
    import os
    import time
    from src import config
    from src.sources import web
    web.cache_put("articles", "new", {"a": 1})
    web.cache_put("articles", "old", {"a": 1})
    old = web.cache_path("articles", "old")
    os.utime(old, (time.time() - 100 * 86400,) * 2)
    top = config.CACHE_DIR / "index_hash.json"
    top.write_text("{}")
    os.utime(top, (time.time() - 100 * 86400,) * 2)
    assert web.prune_cache(90) == 1
    assert not old.exists() and web.cache_path("articles", "new").exists() and top.exists()


def test_delete_older_removes_only_old_documents_and_their_hashes(tmp_data, monkeypatch):
    from src.common.files import read_json, write_json
    from src.rag import store
    monkeypatch.setattr(store, "HASH_FILE", tmp_data / "cache" / "index_hash.json")
    store.get_store.cache_clear()
    col = store.get_store("news")._collection
    col.add(ids=["a", "b", "c"], embeddings=[[1.0, 0.0], [0.0, 1.0], [1.0, 1.0]],
            metadatas=[{"published_epoch": 100}, {"published_epoch": 300}, {"published_epoch": 0}], documents=["a", "b", "c"])
    write_json(store.HASH_FILE, {"news:a": "h", "news:b": "h", "news:c": "h"})
    assert store.delete_older("news", "published_epoch", 200) == 1
    assert sorted(col.get()["ids"]) == ["b", "c"]                                   # 시각 모름(0)은 남긴다
    assert read_json(store.HASH_FILE) == {"news:b": "h", "news:c": "h"}             # 지운 문서의 해시도 지워 다시 들어오면 새로 색인
    store.get_store.cache_clear()


def test_news_refresh_fails_when_no_sheet_could_be_read_and_notes_partial_failures(tmp_data, monkeypatch):
    """시트를 하나도 못 읽으면 갱신 실패(답에 '갱신 실패' 안내, 다음에 다시 시도). 일부만 실패하면 메시지에 몇 개인지 남긴다."""
    from src.rag import indexer
    monkeypatch.setenv("SHEET_CSV_NEWS_INAI", "https://x/pub?gid=1&output=csv")
    monkeypatch.setenv("SHEET_CSV_NEWS_AITIMES", "https://x/pub?gid=2&output=csv")
    for k in ("SHEET_CSV_NEWS_GEEKNEWS", "SHEET_CSV_NEWS_EXTRA"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(indexer, "upsert_changed", lambda n, docs: (0, len(docs)))
    monkeypatch.setattr(indexer, "delete_older", lambda *a: 0)
    monkeypatch.setattr(indexer, "ensure_embedding_model", lambda: False)

    def boom(u):
        raise RuntimeError("HTTPError")
    monkeypatch.setattr(indexer.sheets, "fetch_csv", boom)
    ok, msg = indexer.refresh_channel("news")
    assert not ok and indexer.state.is_stale("news")
    monkeypatch.setattr(indexer.sheets, "fetch_csv", lambda u: boom(u) if "gid=2" in u else [])
    ok, msg = indexer.refresh_channel("news")
    assert ok and "시트 2개 중 1개 읽기 실패" in msg
