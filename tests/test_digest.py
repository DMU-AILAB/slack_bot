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
    assert digest.due_jobs(at(1, 13, 25), {"morning"}) == ["lunch"]
    assert digest.due_jobs(at(1, 18, 35), {"morning", "lunch"}) == ["evening"]
    assert digest.due_jobs(at(5, 9, 30), set()) == []                      # 토요일은 하지 않음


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


def test_period_body_has_per_article_summaries_and_thread_has_article_links(fake_llm):
    metas, emb = _ctx()
    new = {"https://x/1", "https://x/2", "https://x/3", "https://x/4", "https://x/5"}
    text, thread, used = digest.period_message(metas, emb, new, {"https://x/0"}, 1500, "🌅 아침", DAY)
    assert "새 기사 5건 → 이슈 3개" in text and "GeekNews 2건" in text
    assert text.count("요약문") == 1                                        # 같은 사건 2건 이상인 이슈만 모델 요약
    assert "앞선 정리에서 다룬 같은 사건 기사 1건 있음" in text
    # 본문: 이슈로 묶이지 않은 기사는 RSS 설명 그대로 한 줄 요약(모델 없이), 링크는 스레드로
    assert "📰 *AI 뉴스*" in text and "🛠 *개발자 커뮤니티*" in text
    assert "• *구글 제미나이 업데이트* — 요약" in text and "• *엔비디아 실적 발표* — 요약" in text
    assert "• <https://x/" not in text and "스레드" in text
    used_part, list_part = thread.split("기사 목록")[0], thread
    assert "*이슈 요약에 사용한 기사* (3건)" in used_part and "https://x/0|" not in thread       # 앞선 시간대 기사는 제외
    assert "https://x/4|" in list_part and "https://x/5|" in list_part                          # 기사별 요약 대상의 링크
    assert "중요도 순위가 아닙니다" in text and set(used) == new


def test_summary_uses_only_articles_of_this_period(fake_llm, monkeypatch):
    seen = []
    monkeypatch.setattr(flow, "_summarize_cluster", lambda items: seen.extend(it["url"] for it in items) or ("제목", "요약문"))
    metas, emb = _ctx()
    digest.period_message(metas, emb, {"https://x/1", "https://x/2", "https://x/3"}, {"https://x/0"}, 1500, "x", DAY)
    assert "https://x/0" not in seen and set(seen) == {"https://x/1", "https://x/2", "https://x/3"}     # 앞선 기사는 모델에 주지 않음


def test_follow_up_single_is_marked_but_not_summarized(fake_llm):
    metas, emb = _ctx()
    text, thread, _ = digest.period_message(metas, emb, {"https://x/1"}, {"https://x/0", "https://x/2", "https://x/3"}, 1500, "x", DAY)
    assert "요약문" not in text and "앞선 정리와 이어지는 사건" in thread     # 이 시간대 기사가 1건이면 요약하지 않고 이어짐만 표시


def test_window_is_previous_scheduled_slot_not_24_hours():
    assert digest.previous_slot_time("evening", at(1, 18, 20)) == at(1, 13, 20)     # 오후 정리는 점심 정리 이후 기사만
    assert digest.previous_slot_time("lunch", at(1, 13, 20)) == at(1, 9, 20)
    assert digest.previous_slot_time("morning", at(2, 9, 20)) == at(1, 18, 20)      # 수요일 아침 → 화요일 오후
    mon = datetime(2026, 11, 30, 9, 20, tzinfo=KST)
    assert digest.previous_slot_time("morning", mon) == datetime(2026, 11, 27, 18, 20, tzinfo=KST)   # 월요일 아침 → 금요일 오후


def test_build_counts_only_articles_after_previous_slot_as_new(fake_llm, monkeypatch):
    """18:20 정리: 점심 정리(13:20) 이전 기사는 게시 기록이 없어도 새 기사가 아니다(어제 미리보기가 24시간치를 읽은 문제)."""
    mk = lambda i, h, m: {"title": f"AI 기사 {i}", "url": f"https://x/{i}", "source_name": "AI TIMES",
                          "published_epoch": int(at(1, h, m).timestamp()), "summary": ""}
    metas = [mk(0, 8, 0), mk(1, 12, 0), mk(2, 14, 0), mk(3, 17, 30)]
    monkeypatch.setattr(digest, "collect", lambda s, u: ([m for m in metas if s <= m["published_epoch"] <= u], np.eye(4)))
    text, thread, used = digest.build("evening", at(1, 18, 20), {})
    assert "새 기사 2건" in text and set(used) == {"https://x/2", "https://x/3"}
    assert "https://x/0|" not in (thread or "") and "https://x/1|" not in (thread or "")
    # 점심 정리가 실제로 13:22에 게시됐다면 그 이후 기사만, 건너뛰었다면(마지막 게시가 오전) 오전 정리 이후부터 따라잡는다
    text2, _, used2 = digest.build("evening", at(1, 18, 20), {"last_headline_epoch": int(at(1, 9, 22).timestamp()), "posted_urls": []})
    assert set(used2) == {"https://x/1", "https://x/2", "https://x/3"}



def test_period_skips_when_nothing_new_and_skips_clusters_without_new_articles(fake_llm):
    metas, emb = _ctx()
    assert digest.period_message(metas, emb, set(), set(), 1500, "x", DAY) == (None, None, [])
    text, _, used = digest.period_message(metas, emb, {"https://x/4"}, {m["url"] for m in metas} - {"https://x/4"}, 1500, "x", DAY)
    assert "앤트로픽" not in text and used == ["https://x/4"]                # 새 기사가 없는 이슈는 다시 다루지 않음
    assert "엔비디아 실적" in text and "구글 제미나이" not in text           # 새 기사(x/4)만 다룸


def test_period_with_only_singles_summarizes_up_to_cap_and_lists_all_in_thread(fake_llm):
    metas = [{"title": f"단일 기사 {i}", "url": f"https://x/s{i}", "source_name": "AI TIMES", "published_epoch": 100 + i, "summary": f"설명 {i}"} for i in range(20)]
    text, thread, _ = digest.period_message(metas, np.eye(20) + 0.0, {m["url"] for m in metas}, set(), 500, "x", DAY)
    assert "같은 사건을 여러 기사가" not in text                              # 이슈가 없어도 요약 섹션이 비지 않는다(기사별 한 줄 요약이 본문)
    cap = digest.BODY_MAX["news"]
    assert text.count("— 설명") == cap and f"외 {20 - cap}건은 스레드" in text
    assert thread.count("• <https://x/") == 20 and "기사 목록 (20건)" in thread  # 본문에 못 실은 기사도 스레드에는 전부


def test_one_line_summary_truncates_and_ignores_placeholder(fake_llm):
    m = lambda i, summ: {"title": f"기사 {i}", "url": f"https://x/{i}", "source_name": "GeekNews", "published_epoch": 100 + i, "summary": summ}
    metas = [m(0, "가" * 300), m(1, "요약 정보가 없습니다."), m(2, "")]
    text, _, _ = digest.period_message(metas, np.eye(3) + 0.0, {x["url"] for x in metas}, set(), 500, "x", DAY)
    lim = digest.ONE_LINE_CHARS["community"]                                  # GeekNews는 뉴스보다 길게(핵심 목록이라)
    assert lim > digest.ONE_LINE_CHARS["news"]
    assert "가" * lim + "…" in text and "가" * (lim + 1) not in text
    assert "요약 정보가 없습니다" not in text and "• *기사 1* (GeekNews)" in text and "• *기사 2* (GeekNews)" in text


def test_message_does_not_look_like_an_article_message(fake_llm):
    """봇이 올린 글을 봇의 슬랙 수집 파서가 기사로 오인하면 안 된다."""
    from src.sources import slack_history as sh
    metas, emb = _ctx()
    text, _, _ = digest.period_message(metas, emb, {"https://x/1", "https://x/4"}, set(), 1500, "🌅 오전", DAY)
    assert sh.parse_news_message({"text": text, "ts": "1"}) is None


def test_run_job_posts_once_records_state_and_preview_is_read_only(tmp_data, fake_llm, monkeypatch):
    metas, emb = _ctx()
    now = at(1, 9, 20)
    for i, m in enumerate(metas):                                            # 모두 아침 시간대(07:00~)에 수집된 기사로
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
    digest.run_job("lunch", None, do_post=False, now=at(1, 13, 20))        # 미리보기는 게시도 상태 변경도 하지 않음
    assert len(posted) == 1 and digest.load_state() == before
    # 같은 기사를 다음 시간대에 다시 올리지 않는다
    assert digest.run_job("lunch", object(), now=at(1, 13, 20)) is None and len(posted) == 1


def test_ai_keyword_articles_come_first_and_thread_list_is_capped(fake_llm, monkeypatch):
    monkeypatch.setattr(digest, "THREAD_LIST_MAX", 30)
    mk = lambda i, title: {"title": title, "url": f"https://x/{i}", "source_name": "AI TIMES", "published_epoch": 100 + i, "summary": ""}
    metas = [mk(0, "미 상원, 태양광 인허가 차별")] + [mk(i, f"AI 소식 {i}") for i in range(1, 60)]
    text, thread, _ = digest.period_message(metas, np.eye(60), {m["url"] for m in metas}, set(), 500, "x", DAY)
    assert thread.count("• <https://x/") == 30 and "30건은 생략" in thread
    assert "태양광" not in text                                                # AI 키워드 없는 뉴스는 본문 상한 밖으로 밀림(숨김이 아니라 스레드에서 확인)


def test_markdown_in_descriptions_is_stripped_in_body(fake_llm):
    m = {"title": "긱뉴스 글", "url": "https://x/1", "source_name": "GeekNews", "published_epoch": 100, "summary": "*굵게* 와 `코드` 와 _기울임_"}
    text, _, _ = digest.period_message([m], np.eye(1), {"https://x/1"}, set(), 500, "x", DAY)
    assert "굵게 와 코드 와 기울임" in text and "*굵게*" not in text


def test_cluster_summary_drops_repeated_format_lines(monkeypatch):
    monkeypatch.setattr(flow.llm, "generate", lambda *a, **k: "제목: 안전 기준 논의\n요약: 제목: 안전 기준 논의\n오픈AI가 한계를 설정했다.")
    items = [{"title": "오픈AI, 안전 기준 논의 시작", "source_name": "x", "published_epoch": 0, "excerpt": ""}]       # 모델 제목이 기사 제목의 낱말을 쓰면 그대로 쓴다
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
            metas.append({"title": f"t{k}-{j}", "url": f"https://x/{k}-{j}", "source_name": "AI TIMES", "published_epoch": 100 + k * 10 + j, "summary": ""})
    emb = np.array([[1.0 if c == k else 0.01 * j for c in range(5)] for k in range(5) for j in range(4)])
    digest.period_message(metas, emb, {m["url"] for m in metas}, set(), 500, "x", DAY)
    assert len(opened) == config.DIGEST_BODY_FETCH_MAX == 20                     # 정기 게시: 필요한 본문을 모두
    opened.clear()
    from src.news import cluster as cl
    top = [cl.Cluster(members=list(range(k * 4, k * 4 + 4)), n_articles=4, n_sources=1, newest_epoch=0) for k in range(5)]
    flow.render_issues(top, metas)
    assert len(opened) == config.NEWS_BODY_FETCH_MAX == 12                       # 질문 답변: 기다리는 사람이 있어 12건


def _mix():
    m = lambda i, t, src, ai, summ="설명", e=100: {"title": t, "url": f"https://x/{i}", "source_name": src, "published_epoch": e + i, "summary": summ, "ai_related": ai}
    return [
        m(1, "구글 AI 에이전트 MCP 의무화", "AI TIMES", True), m(2, "Google, AI 에이전트의 Workspace 접근에 MCP 의무", "GeekNews", True),
        m(3, "엔비디아 실적 발표", "AI TIMES", True), m(4, "인공지능신문 단독 기사", "인공지능신문", True),
        m(5, "LLM 서빙 최적화 글", "GeekNews", True), m(6, "Rust로 만든 드라이버", "GeekNews", False), m(7, "노트 필기법", "GeekNews", False),
    ]


def test_sections_split_by_source_character_and_non_ai_geeknews_gets_its_own(fake_llm):
    metas = _mix()
    emb = np.array([[1, 0, 0, 0, 0, 0], [0.99, 0.05, 0, 0, 0, 0], [0, 1, 0, 0, 0, 0], [0, 0, 1, 0, 0, 0], [0, 0, 0, 1, 0, 0], [0, 0, 0, 0, 1, 0], [0, 0, 0, 0, 0, 1]], dtype=float)
    text, thread, _ = digest.period_message(metas, emb, {m["url"] for m in metas}, set(), 500, "x", DAY)
    news, comm, dev = (text.split(h)[1].split("🛠")[0].split("🧩")[0] if h != "🧩" else text.split("🧩")[1] for h in ("📰", "🛠", "🧩"))
    assert "엔비디아 실적" in news and "인공지능신문 단독" in news and "LLM 서빙" not in news
    assert "LLM 서빙" in comm and "Rust로 만든" not in comm
    assert "Rust로 만든" in dev and "노트 필기법" in dev                         # AI와 무관한 GeekNews 글은 개발 일반 구역
    assert "🧩 *개발 일반* 기사 목록 (2건)" in thread and "📰 *AI 뉴스* 기사 목록" in thread


def test_issue_covered_by_both_press_and_community_is_tagged(fake_llm):
    metas = _mix()
    emb = np.array([[1, 0, 0, 0, 0, 0], [0.99, 0.05, 0, 0, 0, 0], [0, 1, 0, 0, 0, 0], [0, 0, 1, 0, 0, 0],
                    [0, 0, 0, 1, 0, 0], [0, 0, 0, 0, 1, 0], [0, 0, 0, 0, 0, 1]], dtype=float)          # 1·2번만 같은 사건
    text, _, _ = digest.period_message(metas, emb, {m["url"] for m in metas}, set(), 500, "x", DAY)
    assert "[🔀 언론 + 개발자 커뮤니티가 함께 다룸]" in text


def test_non_ai_geeknews_pairs_are_not_summarized_by_the_model(monkeypatch):
    called = []
    monkeypatch.setattr(flow, "_summarize_cluster", lambda items: called.append(1) or ("제목", "요약"))
    m = lambda i: {"title": f"개발 글 {i}", "url": f"https://x/{i}", "source_name": "GeekNews", "published_epoch": 100 + i, "summary": "설명", "ai_related": False}
    metas = [m(1), m(2)]
    text, _, _ = digest.period_message(metas, np.array([[1.0, 0], [0.99, 0.05]]), {x["url"] for x in metas}, set(), 500, "x", DAY)
    assert not called and "🧩 *개발 일반*" in text and "같은 사건을 여러 기사가" not in text


def test_sections_do_not_crowd_each_other_out():
    assert digest.BODY_MAX["community"] > 0 and digest.BODY_MAX["dev"] > 0 and digest.BODY_MAX["news"] > 0


def test_cluster_summary_drops_leading_label_prefix(monkeypatch):
    monkeypatch.setattr(flow.llm, "generate", lambda *a, **k: "제목: 챗GPT 업데이트\\n요약: 주제: 오픈AI가 새 모델을 탑재했다.")
    items = [{"title": "원제목", "source_name": "x", "published_epoch": 0, "excerpt": ""}]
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
