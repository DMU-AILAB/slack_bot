import re
from datetime import datetime

import numpy as np
import pytest

from src import config
from src.common.text import KST
from src.news import digest, flow

DAY = datetime(2026, 12, 1).date()


def at(day, h, m=0):
    return datetime(2026, 12, day, h, m, tzinfo=KST)       # 2026-12-01 화, 12-05 토


def test_due_jobs_follow_schedule_on_weekdays_only():
    assert digest.due_jobs(at(1, 9, 10), set()) == []                      # 예정 시각 전
    assert digest.due_jobs(at(1, 9, 20), set()) == ["morning"]
    assert digest.due_jobs(at(1, 9, 20), {"morning"}) == []                # 이미 함
    assert digest.due_jobs(at(1, 13, 25), set()) == [] and digest.due_jobs(at(1, 18, 35), set()) == []     # 하루 한 번(아침)만
    assert digest.due_jobs(at(5, 9, 30), set()) == []                      # 토요일은 하지 않음
    assert [k for k, *_ in config.DIGEST_SLOTS] == ["morning"]


def test_due_jobs_catch_up_but_not_too_late():
    assert digest.due_jobs(at(1, 11, 19), set()) == ["morning"]            # 09:20 + 120분 안(늦게 켜진 경우 따라잡기)
    assert digest.due_jobs(at(1, 11, 21), set()) == []                     # 허용 시간 지남


def _ctx():
    """0·1·2는 같은 사건(앤트로픽), 3·4는 각자 다른 단일 기사, 5는 앞선 시간대에 이미 올린 같은 사건 기사."""
    m = lambda t, u, s, e: {"title": t, "url": u, "source_name": s, "published_epoch": e, "summary": "요약"}
    metas = [
        m("앤트로픽, 양자내성암호 취약점 발견", "https://x/1", "AI TIMES", 1000),
        m("앤트로픽 암호 연구 공개", "https://x/2", "인공지능신문", 1100),
        m("앤트로픽 미공개 클로드 연구", "https://x/3", "GeekNews", 1200),
        m("엔비디아 실적 발표", "https://x/4", "GeekNews", 1300),
        m("구글 제미나이 업데이트", "https://x/5", "AI TIMES", 1400),
        m("앤트로픽 연구 발표 임박", "https://x/0", "AI TIMES", 500),
    ]
    emb = np.array([[1, 0, 0], [0.99, 0.05, 0], [0.98, 0.08, 0], [0, 1, 0], [0, 0, 1], [0.97, 0.1, 0]], dtype=float)
    return metas, emb


@pytest.fixture
def fake_llm(monkeypatch):
    monkeypatch.setattr(flow, "_summarize_cluster", lambda items: (items[0]["title"], "요약문"))


def test_body_is_only_the_hot_issues_and_everything_else_goes_to_the_thread(fake_llm):
    metas, emb = _ctx()
    new = {"https://x/1", "https://x/2", "https://x/3", "https://x/4", "https://x/5"}
    text, thread, used = digest.period_message(metas, emb, new, DAY)
    assert text.startswith("🔥 *12월 1일 화요일 · 뜨거운 감자*\n\n1. *") and "새 기사" not in text      # 제목 한 줄, 집계 줄 없음     # 날짜·구역 제목 한 줄 + 집계 한 줄
    assert text.count("요약문") == 1                                        # 같은 사건 2건 이상인 이슈만 모델 요약
    # 요약 문장 자체가 대표 기사 링크다. 기사 제목 줄도, 뒤에 붙는 매체 이름 링크도 없다(나머지 기사는 스레드)
    assert "1. *앤트로픽 미공개 클로드 연구*\n   <https://x/2|요약문>" in text and "https://x/3" not in text and "|GeekNews>" not in text   # 링크는 가장 최신 언론 기사(x/2 인공지능신문), GeekNews(x/3)는 링크 안 함
    assert "앞선 정리에서 다룬 같은 사건 기사 1건 있음" in text
    assert "앤트로픽 암호 연구 공개" not in text and "(기사 3건" not in text and "🔀" not in text          # 기사 제목·집계 군더더기 없음
    assert "엔비디아 실적" not in text and "구글 제미나이" not in text      # 1건짜리 기사는 본문에 두지 않는다
    assert "스레드" in text
    assert "뜨거운 감자 기사 전체" not in thread and "https://x/0|" not in thread                         # 스레드에 뜨거운 감자 구성 기사 목록은 없다, 앞선 기사도 제외
    assert "https://x/4|" in thread and "https://x/5|" in thread and set(used) == new                    # 1건짜리 기사의 링크는 스레드에
    assert "https://x/1|" in thread and "https://x/2|" in thread and "https://x/3|" not in thread         # 뜨거운 감자의 언론 기사 둘은 목록에 남기고 GeekNews 글은 뺀다


def test_summary_uses_only_articles_of_this_period(fake_llm, monkeypatch):
    seen = []
    monkeypatch.setattr(flow, "_summarize_cluster", lambda items: seen.extend(it["url"] for it in items) or ("제목", "요약문"))
    metas, emb = _ctx()
    digest.period_message(metas, emb, {"https://x/1", "https://x/2", "https://x/3"}, DAY)
    assert "https://x/0" not in seen and set(seen) == {"https://x/1", "https://x/2", "https://x/3"}     # 앞선 기사는 모델에 주지 않음


def test_follow_up_single_is_marked_but_not_summarized(fake_llm):
    metas, emb = _ctx()
    text, thread, _ = digest.period_message(metas, emb, {"https://x/1"}, DAY)
    assert "요약문" not in text and "앞선 정리와 이어지는 사건" in thread     # 이 시간대 기사가 1건이면 요약하지 않고 이어짐만 표시


def test_window_is_the_previous_weekday_morning():
    assert digest.previous_slot_time("morning", at(2, 9, 20)) == at(1, 9, 20)                             # 수요일 아침 → 화요일 아침
    mon = datetime(2026, 11, 30, 9, 20, tzinfo=KST)
    assert digest.previous_slot_time("morning", mon) == datetime(2026, 11, 27, 9, 20, tzinfo=KST)         # 월요일 아침 → 금요일 아침(주말 포함)


def test_build_counts_only_articles_after_the_previous_post_as_new(fake_llm, monkeypatch):
    """화요일 아침 정리: 월요일 아침 정리(09:20) 이전 기사는 게시 기록이 없어도 새 기사가 아니다."""
    mk = lambda i, d, h, m: {"title": f"AI 기사 {i}", "url": f"https://x/{i}", "source_name": "AI TIMES",
                             "published_epoch": int(at(d, h, m).timestamp()), "summary": ""}
    metas = [{**mk(0, 1, 8, 0), "published_epoch": int(datetime(2026, 11, 30, 8, 0, tzinfo=KST).timestamp())},   # 11/30 08:00: 전날 아침 정리 이전
             mk(1, 2, 7, 0), mk(2, 1, 18, 0)]                                                                   # 12/02 07:00, 12/01 18:00
    def fake_collect(s, u):
        sel = [m for m in metas if s <= m["published_epoch"] <= u]
        return sel, np.eye(len(sel))
    monkeypatch.setattr(digest, "collect", fake_collect)
    text, thread, used = digest.build("morning", at(2, 9, 20), {})
    assert set(used) == {"https://x/1", "https://x/2"}                         # 전날 아침(12/01 09:20) 이전 기사(x/0)는 제외
    # 어제 정리가 실제로 게시됐다면(마지막 게시 12/01 09:22) 그 이후만, 건너뛰었다면(마지막 게시가 더 오래전) 그때부터 따라잡는다
    _, _, used2 = digest.build("morning", at(2, 9, 20), {"last_headline_epoch": int(datetime(2026, 11, 30, 7, 0, tzinfo=KST).timestamp()), "posted_urls": []})
    assert set(used2) == {"https://x/0", "https://x/1", "https://x/2"}


def test_period_skips_when_nothing_new_and_skips_clusters_without_new_articles(fake_llm):
    metas, emb = _ctx()
    assert digest.period_message(metas, emb, set(), DAY) == (None, None, [])
    text, thread, used = digest.period_message(metas, emb, {"https://x/4"}, DAY)
    assert "앤트로픽" not in text and "앤트로픽" not in (thread or "") and used == ["https://x/4"]            # 새 기사가 없는 이슈는 다시 다루지 않음
    assert "엔비디아 실적" in thread and "구글 제미나이" not in thread                                        # 새 기사(x/4)만 스레드에


def test_a_day_without_overlapping_issues_says_so_and_lists_everything_in_the_thread(fake_llm):
    metas = [{"title": f"단일 기사 {i}", "url": f"https://x/s{i}", "source_name": "AI TIMES", "published_epoch": 100 + i, "summary": f"설명 {i}"} for i in range(20)]
    text, thread, _ = digest.period_message(metas, np.eye(20) + 0.0, {m["url"] for m in metas}, DAY)
    assert "_이번에는 여러 매체가 함께 다룬 이슈가 없습니다._" in text and "이슈 0건" not in text          # 1건짜리로 채우지 않는다
    assert "— 설명" not in text                                              # 본문에는 기사 한 줄 요약이 없다
    assert thread.count("• <https://x/") == 20 and "기사 목록 (20건)" in thread                        # 전부 스레드에


def test_message_does_not_look_like_an_article_message(fake_llm):
    """봇이 올린 글을 봇의 슬랙 수집 파서가 기사로 오인하면 안 된다."""
    from src.sources import slack_history as sh
    metas, emb = _ctx()
    text, _, _ = digest.period_message(metas, emb, {"https://x/1", "https://x/4"}, DAY)
    assert sh.parse_news_message({"text": text, "ts": "1"}) is None


def test_run_job_posts_once_records_state_and_preview_is_read_only(tmp_data, fake_llm, monkeypatch):
    metas, emb = _ctx()
    now = at(1, 9, 20)
    for i, m in enumerate(metas):                                            # 모두 직전 정리(전날 아침) 이후 기사로
        m["published_epoch"] = int(now.timestamp()) - 7200 + i * 60
    posted = []
    monkeypatch.setattr(digest, "collect", lambda s, u: (metas, emb))
    monkeypatch.setattr(digest, "post", lambda client, text, thread=None: posted.append((text, thread)))
    monkeypatch.setattr(digest.indexer, "refresh_channel", lambda n: (True, "ok"))
    assert digest.run_job("morning", object(), now=now)
    st = digest.load_state()
    assert st["done"]["2026-12-01"] == ["morning"] and st["last_headline_epoch"] == int(now.timestamp())
    assert {"https://x/1", "https://x/4"} <= set(st["posted_urls"])
    assert digest.due_jobs(now, {"morning"}) == []
    before = digest.load_state()
    digest.run_job("morning", None, do_post=False, now=at(1, 9, 30))        # 미리보기는 게시도 상태 변경도 하지 않음
    assert len(posted) == 1 and digest.load_state() == before
    # 같은 기사를 다시 올리지 않는다
    assert digest.run_job("morning", object(), now=at(1, 9, 40)) is None and len(posted) == 1


def test_ai_keyword_articles_come_first_and_thread_list_is_capped(fake_llm, monkeypatch):
    monkeypatch.setattr(digest, "THREAD_LIST_MAX", 30)
    mk = lambda i, title: {"title": title, "url": f"https://x/{i}", "source_name": "AI TIMES", "published_epoch": 100 + i, "summary": ""}
    metas = [mk(0, "미 상원, 태양광 인허가 차별")] + [mk(i, f"AI 소식 {i}") for i in range(1, 60)]
    text, thread, _ = digest.period_message(metas, np.eye(60), {m["url"] for m in metas}, DAY)
    assert thread.count("• <https://x/") == 30 and "30건은 생략" in thread
    assert "태양광" not in text                                                # AI 키워드 없는 뉴스는 본문 상한 밖으로 밀림(숨김이 아니라 스레드에서 확인)


def test_cluster_summary_drops_repeated_format_lines(monkeypatch):
    monkeypatch.setattr(flow.llm, "generate", lambda *a, **k: "제목: 안전 기준 논의\n요약: 제목: 안전 기준 논의\n오픈AI가 한계를 설정했다.")
    items = [{"title": "오픈AI, 안전 기준 논의 시작", "source_name": "x", "published_epoch": 0, "excerpt": "오픈AI가 한계를 설정했다"}]       # 모델 제목이 기사 제목의 낱말을 쓰면 그대로 쓴다
    title, summary = flow._summarize_cluster(items)
    assert title == "안전 기준 논의" and "제목:" not in summary and "오픈AI가 한계를 설정했다" in summary


def test_digest_opens_all_needed_article_bodies_but_chat_keeps_its_limit(monkeypatch):
    opened = []
    monkeypatch.setattr(flow, "article_excerpt", lambda url, limit=600: opened.append(url) or "본문")
    monkeypatch.setattr(flow, "_summarize_cluster", lambda items: ("제목", "요약"))
    # 5개 이슈 × 4건 = 20건, 설명(요약)이 없는 기사들
    metas, labels = [], []
    for k in range(5):
        for j in range(4):
            metas.append({"title": f"t{k}-{j}", "url": f"https://x/{k}-{j}", "source_name": "AI TIMES" if j % 2 else "인공지능신문", "published_epoch": 100 + k * 10 + j, "summary": ""})
    emb = np.array([[1.0 if c == k else 0.01 * j for c in range(5)] for k in range(5) for j in range(4)])
    digest.period_message(metas, emb, {m["url"] for m in metas}, DAY)
    assert len(opened) == 20 <= config.DIGEST_BODY_FETCH_MAX == config.DIGEST_MODEL_ISSUES * config.SUMMARY_ARTICLES_PER_CLUSTER     # 정기 게시: 필요한 본문을 모두
    opened.clear()
    from src.news import cluster as cl
    top = [cl.Cluster(members=list(range(k * 4, k * 4 + 4)), n_articles=4, n_sources=1, newest_epoch=0) for k in range(5)]
    flow.render_issues(top, metas)
    assert len(opened) == config.NEWS_BODY_FETCH_MAX == 12                       # 질문 답변: 기다리는 사람이 있어 12건


def test_every_overlapping_issue_is_in_the_body_but_only_the_first_few_use_the_model(monkeypatch):
    calls = []
    monkeypatch.setattr(flow, "_summarize_cluster", lambda items: calls.append(items[0]["url"]) or (items[0]["title"], "모델요약"))
    monkeypatch.setattr(config, "DIGEST_MODEL_ISSUES", 3)
    metas, rows = [], []
    for k in range(6):                                                            # 겹친 이슈 6개(각 2건), 기사 수가 달라 순위가 정해짐
        for j in range(2 + (1 if k < 2 else 0)):
            metas.append({"title": f"이슈{k} 기사{j}", "url": f"https://x/{k}-{j}", "source_name": "AI TIMES" if j % 2 == 0 else "GeekNews",
                          "published_epoch": 100 + k * 10 + j, "summary": f"이슈{k}의 설명 문장입니다. 두 번째 문장."})
            rows.append([1.0 if c == k else 0.01 * j for c in range(6)])
    text, _, _ = digest.period_message(metas, np.array(rows), {m["url"] for m in metas}, DAY)
    assert all(f"{n}. *" in text for n in range(1, 7)) and "7. *" not in text        # 겹친 이슈는 전부(6개) 본문에
    assert len(calls) == 3 and text.count("모델요약") == 3                           # 모델 요약은 앞쪽 3개만
    assert text.count("의 설명 문장이다.") == 3 and "두 번째 문장" not in text        # 나머지는 기사 설명의 첫 문장(말투도 한다체로)


def _mix():
    m = lambda i, t, src, ai, summ="설명", e=100: {"title": t, "url": f"https://x/{i}", "source_name": src, "published_epoch": e + i, "summary": summ, "ai_related": ai}
    return [
        m(1, "구글 AI 에이전트 MCP 의무화", "AI TIMES", True), m(2, "Google, AI 에이전트의 Workspace 접근에 MCP 의무", "GeekNews", True),
        m(3, "엔비디아 실적 발표", "AI TIMES", True), m(4, "인공지능신문 단독 기사", "인공지능신문", True),
        m(5, "LLM 서빙 최적화 글", "GeekNews", True), m(6, "Rust로 만든 드라이버", "GeekNews", False), m(7, "노트 필기법", "GeekNews", False),
    ]


def test_thread_lists_split_by_source_character_and_non_ai_geeknews_gets_its_own(fake_llm):
    metas = _mix()
    emb = np.array([[1, 0, 0, 0, 0, 0], [0.99, 0.05, 0, 0, 0, 0], [0, 1, 0, 0, 0, 0], [0, 0, 1, 0, 0, 0], [0, 0, 0, 1, 0, 0], [0, 0, 0, 0, 1, 0], [0, 0, 0, 0, 0, 1]], dtype=float)
    text, thread, _ = digest.period_message(metas, emb, {m["url"] for m in metas}, DAY)
    assert "엔비디아 실적" not in text and "Rust로 만든" not in text                                        # 본문(뜨거운 감자)에는 겹친 이슈만
    news, comm, dev = (thread.split(h)[1].split("🛠")[0].split("🧩")[0] if h != "🧩" else thread.split("🧩")[1] for h in ("📰", "🛠", "🧩"))
    assert "엔비디아 실적" in news and "인공지능신문 단독" in news and "LLM 서빙" not in news
    assert "LLM 서빙" in comm and "Rust로 만든" not in comm
    assert "Rust로 만든" in dev and "노트 필기법" in dev                         # AI와 무관한 GeekNews 글은 개발 일반 목록
    assert "🧩 *개발 일반* 기사 목록 (2건)" in thread and "📰 *AI 뉴스* 기사 목록" in thread


def test_hot_issue_block_is_plain_without_tags_or_counts(fake_llm):
    metas = _mix()
    emb = np.array([[1, 0, 0, 0, 0, 0], [0.99, 0.05, 0, 0, 0, 0], [0, 1, 0, 0, 0, 0], [0, 0, 1, 0, 0, 0],
                    [0, 0, 0, 1, 0, 0], [0, 0, 0, 0, 1, 0], [0, 0, 0, 0, 0, 1]], dtype=float)          # 1·2번만 같은 사건(언론+커뮤니티)
    text, thread, _ = digest.period_message(metas, emb, {m["url"] for m in metas}, DAY)
    block = next(b for b in text.split("\n\n") if "1. *" in b)
    first, second = block.split("\n")
    assert first.startswith("1. *") and first.endswith("*") and "—" not in first                         # 번호 + 굵은 제목
    assert second == "   <https://x/1|요약문>"                                                                # 요약 문장이 언론 기사(AI TIMES) 링크, GeekNews 글(x/2)은 링크 안 함
    assert "MCP 의무" not in second and "(기사" not in block and "🔀" not in text                         # 기사 제목 줄·집계·태그 없음
    assert "(기사 2건" not in thread and "https://x/1|" in thread and "https://x/2|" not in thread       # 뜨거운 감자의 언론 기사(x/1)는 목록에, 같은 사건의 GeekNews 글(x/2)은 뺀다


def test_non_ai_geeknews_pairs_are_not_summarized_by_the_model(monkeypatch):
    called = []
    monkeypatch.setattr(flow, "_summarize_cluster", lambda items: called.append(1) or ("제목", "요약"))
    m = lambda i: {"title": f"개발 글 {i}", "url": f"https://x/{i}", "source_name": "GeekNews", "published_epoch": 100 + i, "summary": "설명", "ai_related": False}
    metas = [m(1), m(2)]
    text, thread, _ = digest.period_message(metas, np.array([[1.0, 0], [0.99, 0.05]]), {x["url"] for x in metas}, DAY)
    assert not called and "여러 매체가 함께 다룬 이슈가 없습니다" in text and "🧩 *개발 일반* 기사 목록 (2건)" in thread


def test_cluster_summary_drops_leading_label_prefix(monkeypatch):
    monkeypatch.setattr(flow.llm, "generate", lambda *a, **k: "제목: 챗GPT 업데이트\\n요약: 주제: 오픈AI가 새 모델을 탑재했다.")
    items = [{"title": "원제목", "source_name": "x", "published_epoch": 0, "excerpt": "오픈AI가 새 모델을 탑재했다"}]
    _, summary = flow._summarize_cluster(items)
    assert summary == "오픈AI가 새 모델을 탑재했다."


def test_summary_output_drops_leading_markdown_bold(monkeypatch):
    items = [{"title": "원제목", "source_name": "x", "published_epoch": 0, "excerpt": ""}]
    t, s = flow.parse_cluster_output("제목: **오픈AI 새 모델**\n요약: ** 버지니아주가 SpaceX를 제소했다.", items)
    assert s == "버지니아주가 SpaceX를 제소했다." and t == "오픈AI 새 모델"


@pytest.mark.parametrize("model,think,expected", [("qwen3:1.7b", "auto", True), ("gemma3:1b", "auto", False), ("exaone3.5:2.4b", "auto", False),
                                                   ("gemma3:1b", "off", True), ("qwen3:1.7b", "on", False)])
def test_thinking_is_turned_off_only_where_needed(monkeypatch, model, think, expected):
    import importlib
    from src import config, llm
    monkeypatch.setenv("GEN_MODEL", model); monkeypatch.setenv("GEN_THINK", think)
    importlib.reload(config)
    seen = {}
    class Fake:
        def __init__(self, **kw): seen.update(kw)
    import langchain_ollama
    monkeypatch.setattr(langchain_ollama, "ChatOllama", Fake)
    llm._chat.cache_clear()
    llm._chat(0.2, 300, False)
    assert ("reasoning" in seen and seen["reasoning"] is False) == expected
    llm._chat.cache_clear()
    monkeypatch.undo(); importlib.reload(config)


def test_title_shows_the_window_start_so_monday_articles_from_friday_are_not_a_surprise(fake_llm):
    metas, emb = _ctx()
    since = at(27, 9, 20).timestamp() if False else datetime(2026, 11, 27, 9, 20, tzinfo=KST).timestamp()       # 금요일 아침
    mon = datetime(2026, 11, 30).date()
    text, _, _ = digest.period_message(metas, emb, {"https://x/1", "https://x/2"}, mon, since_epoch=since)
    assert text.startswith("🔥 *11월 27일(금)~30일(월) · 뜨거운 감자*\n\n") and "이후 새 기사" not in text     # 여러 날이면 제목에 기간, 기준 시각 줄은 없음



def test_title_shows_a_date_range_when_the_window_spans_several_days():
    fri = datetime(2026, 12, 4, 9, 20, tzinfo=KST).timestamp()
    assert digest.title_date(datetime(2026, 12, 7).date(), fri) == "12월 4일(금)~7일(월)"                     # 월요일: 주말 포함
    assert digest.title_date(datetime(2026, 12, 8).date(), datetime(2026, 12, 7, 9, 20, tzinfo=KST).timestamp()) == "12월 8일 화요일"
    assert digest.title_date(datetime(2026, 12, 1).date(), datetime(2026, 11, 27, 9, 20, tzinfo=KST).timestamp()) == "11월 27일(금)~12월 1일(화)"   # 달이 바뀌면 달도


def test_pairs_from_a_single_source_are_not_hot_issues_but_stay_in_the_thread(fake_llm):
    """한 매체 안에서만 묶인 것(GeekNews의 Qwen4 공개 글과 실험 글 등)은 대개 '같은 사건'이 아니라 '비슷한 주제'라 본문에 올리지 않는다."""
    m = lambda i, src: {"title": f"{src} AI 글 {i}", "url": f"https://x/{i}", "source_name": src, "published_epoch": 100 + i, "summary": "AI 설명", "ai_related": True}
    metas = [m(1, "GeekNews"), m(2, "GeekNews"), m(3, "AI TIMES"), m(4, "AI TIMES")]
    emb = np.array([[1.0, 0], [0.99, 0.05], [0, 1.0], [0.05, 0.99]])                     # GeekNews 둘, AI TIMES 둘이 각각 묶임
    text, thread, _ = digest.period_message(metas, emb, {x["url"] for x in metas}, DAY)
    assert "여러 매체가 함께 다룬 이슈가 없습니다" in text and "요약문" not in text
    assert all(f"https://x/{i}|" in thread for i in (1, 2, 3, 4))                         # 기사는 스레드 목록에 그대로


def test_post_uses_a_large_header_block_divider_sections_and_a_small_footer():
    text = "🔥 *12월 4일(금)~7일(월) · 뜨거운 감자*\n\n1. *제목1*\n   <https://x/1|요약1>\n\n2. *제목2*\n   요약2\n\n_나머지 기사는 스레드에서 확인하세요._"
    fallback, messages = digest.to_blocks(text)
    assert fallback == "🔥 12월 4일(금)~7일(월) · 뜨거운 감자" and len(messages) == 1
    b = messages[0]
    assert b[0] == {"type": "header", "text": {"type": "plain_text", "text": "🔥 12월 4일(금)~7일(월) · 뜨거운 감자", "emoji": True}}
    assert b[1]["type"] == "divider" and b[2]["type"] == "section" and "1. *제목1*" in b[2]["text"]["text"] and "2. *제목2*" in b[2]["text"]["text"]
    assert b[-1]["type"] == "context" and "스레드" in b[-1]["elements"][0]["text"]
    long_text = "🔥 *제목*\n\n" + "\n\n".join(f"{i}. *이슈{i}*\n   " + "가" * 400 for i in range(1, 21)) + "\n\n_끝_"
    _, msgs = digest.to_blocks(long_text)
    secs = [blk for m in msgs for blk in m if blk["type"] == "section"]
    assert all(len(s["text"]["text"]) <= digest.SECTION_MAX_CHARS for s in secs) and sum(s["text"]["text"].count("*이슈") for s in secs) == 20


def test_post_sends_blocks_with_fallback_text_and_thread_reply(monkeypatch):
    sent = []

    class Client:
        def chat_postMessage(self, **kw):
            sent.append(kw)
            return {"ts": "1.0"}
    monkeypatch.setattr(digest.indexer, "channel_id", lambda name: "C1")
    digest.post(Client(), "🔥 *제목*\n\n1. *이슈*\n   요약\n\n_끝_", "스레드 내용")
    assert sent[0]["blocks"][0]["type"] == "header" and sent[0]["text"] == "🔥 제목"
    assert sent[1]["thread_ts"] == "1.0" and sent[1]["text"] == "스레드 내용" and "blocks" not in sent[1]
    assert sent[1]["thread_ts"] == "1.0" and sent[1]["text"] == "스레드 내용" and "blocks" not in sent[1]


def test_thread_lists_have_no_source_suffix_and_footer_matches_the_thread(fake_llm):
    metas = _mix()
    text, thread, _ = digest.period_message(metas, np.eye(len(metas)), {m["url"] for m in metas}, DAY)
    assert thread and not re.search(r"> \((AI TIMES|GeekNews|인공지능신문)\)", thread)                  # 목록 뒤 '(매체)' 없음
    assert text.endswith("_나머지 기사는 스레드에서 확인하세요._")
