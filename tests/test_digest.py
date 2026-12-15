from datetime import datetime

import numpy as np
import pytest

from src import config
from src.common.text import KST
from src.news import digest, flow
from src.news import summary as sm


@pytest.fixture(autouse=True)
def _no_event_check(monkeypatch):
    """기본은 모델 확인을 끈 채 거리 기준만 시험한다(켜는 테스트는 따로 켠다)."""
    monkeypatch.setattr(config, "DIGEST_EVENT_CHECK", False)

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
        m("앤트로픽 미공개 클로드 연구", "https://x/3", "데이터넷", 1200),
        m("엔비디아 실적 발표", "https://x/4", "GeekNews", 1300),
        m("구글 제미나이 업데이트", "https://x/5", "AI TIMES", 1400),
        m("앤트로픽 연구 발표 임박", "https://x/0", "AI TIMES", 500),
    ]
    emb = np.array([[1, 0, 0], [0.99, 0.05, 0], [0.98, 0.08, 0], [0, 1, 0], [0, 0, 1], [0.97, 0.1, 0]], dtype=float)
    return metas, emb


@pytest.fixture(autouse=True)
def three_sources(monkeypatch):
    """아래 시나리오들은 매체 3곳 기준으로 짜여 있다(기본값 4곳은 test_default_threshold_is_four_new_sources에서)."""
    monkeypatch.setattr(digest, "MIN_SOURCES", 3)


@pytest.fixture
def fake_llm(monkeypatch):
    monkeypatch.setattr(sm, "summarize_cluster", lambda items: (items[0]["title"], "요약문"))


def test_body_is_only_the_hot_issues_and_other_articles_are_not_posted(fake_llm):
    metas, emb = _ctx()
    new = {"https://x/1", "https://x/2", "https://x/3", "https://x/4", "https://x/5"}
    text, used = digest.period_message(metas, emb, new, DAY)
    assert text.startswith("*12월 1일 화요일*\n\n" + digest.NO_HOT2 + "\n\n*🔥 뜨거운 감자*\n\n1. ")                                # 날짜 한 줄, 그 아래 묶음 제목, 집계 줄 없음
    assert text.count("요약문") == 1                                        # 같은 사건 2건 이상인 이슈만 모델 요약
    # 요약 문장 자체가 대표 기사 링크다. 기사 제목 줄도, 뒤에 붙는 매체 이름 링크도 없다
    assert "<https://x/2|요약문>" in text and "https://x/3" not in text   # 대표·링크는 묶음 중심에 가장 가까운 언론 기사(x/2) 하나만
    assert "1. *앤트로픽 암호 연구 공개*\n   <https://x/2|요약문>" in text and "새 기사" not in text   # 앞선 기사(x/0)가 1건뿐이면 🔄 없음
    assert text.endswith("\n\n" + digest.FOOTER) and digest.CARRY_NOTE not in text                    # 🔄가 없으면 설명 줄도 없음
    assert "앤트로픽, 양자내성암호 취약점 발견" not in text and "(기사 3건" not in text and "🔀" not in text          # 기사 제목·집계 군더더기 없음
    assert "엔비디아 실적" not in text and "구글 제미나이" not in text      # 1건짜리 기사는 본문에 두지 않는다
    assert "https://x/4" not in text and "https://x/5" not in text and set(used) == new                  # 나머지 기사는 올리지 않지만 다룬 것으로 기록
    assert digest.FOOTER in text and "스레드" not in text                                         # 봇에게 묻는 방법 안내


def test_summary_uses_only_articles_of_this_period(fake_llm, monkeypatch):
    seen = []
    monkeypatch.setattr(sm, "summarize_cluster", lambda items: seen.extend(it["url"] for it in items) or ("제목", "요약문"))
    metas, emb = _ctx()
    digest.period_message(metas, emb, {"https://x/1", "https://x/2", "https://x/3"}, DAY)
    assert "https://x/0" not in seen and set(seen) == {"https://x/1", "https://x/2", "https://x/3"}     # 앞선 기사는 모델에 주지 않음


def test_follow_up_single_is_not_summarized(fake_llm):
    metas, emb = _ctx()
    text, _ = digest.period_message(metas, emb, {"https://x/1"}, DAY)
    assert "요약문" not in text and digest.NO_HOT1 in text     # 이 시간대 기사가 1건이면 요약하지 않는다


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
    text, used = digest.build("morning", at(2, 9, 20), {})
    assert set(used) == {"https://x/1", "https://x/2"}                         # 전날 아침(12/01 09:20) 이전 기사(x/0)는 제외
    # 어제 정리가 실제로 게시됐다면(마지막 게시 12/01 09:22) 그 이후만, 건너뛰었다면(마지막 게시가 더 오래전) 그때부터 따라잡는다
    _, used2 = digest.build("morning", at(2, 9, 20), {"last_headline_epoch": int(datetime(2026, 11, 30, 7, 0, tzinfo=KST).timestamp()), "posted_urls": []})
    assert set(used2) == {"https://x/0", "https://x/1", "https://x/2"}


def test_period_skips_when_nothing_new_and_skips_clusters_without_new_articles(fake_llm):
    metas, emb = _ctx()
    assert digest.period_message(metas, emb, set(), DAY) == (None, [])
    text, used = digest.period_message(metas, emb, {"https://x/4"}, DAY)
    assert "앤트로픽" not in text and used == ["https://x/4"]                                                 # 새 기사가 없는 이슈는 다시 다루지 않음


def test_a_day_without_overlapping_issues_says_so(fake_llm):
    metas = [{"title": f"단일 기사 {i}", "url": f"https://x/s{i}", "source_name": "AI TIMES", "published_epoch": 100 + i, "summary": f"설명 {i}"} for i in range(20)]
    text, _ = digest.period_message(metas, np.eye(20) + 0.0, {m["url"] for m in metas}, DAY)
    assert digest.NO_HOT1 in text and digest.NO_HOT2 not in text and "이슈 0건" not in text          # 1건짜리로 채우지 않는다
    assert "— 설명" not in text and "https://x/" not in text and text.endswith(digest.FOOTER)            # 기사 목록 없이 안내만


def test_message_does_not_look_like_an_article_message(fake_llm):
    """봇이 올린 글을 봇의 슬랙 수집 파서가 기사로 오인하면 안 된다."""
    from src.sources import slack_history as sh
    metas, emb = _ctx()
    text, _ = digest.period_message(metas, emb, {"https://x/1", "https://x/4"}, DAY)
    assert sh.parse_news_message({"text": text, "ts": "1"}) is None


def test_run_job_posts_once_records_state_and_preview_is_read_only(tmp_data, fake_llm, monkeypatch):
    metas, emb = _ctx()
    now = at(1, 9, 20)
    for i, m in enumerate(metas):                                            # 모두 직전 정리(전날 아침) 이후 기사로
        m["published_epoch"] = int(now.timestamp()) - 7200 + i * 60
    posted = []
    monkeypatch.setattr(digest, "collect", lambda s, u: (metas, emb))
    monkeypatch.setattr(digest, "post", lambda client, text, start=0: posted.append(text))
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


def test_cluster_summary_drops_repeated_format_lines(monkeypatch):
    monkeypatch.setattr(sm.llm, "generate", lambda *a, **k: "제목: 안전 기준 논의\n요약: 제목: 안전 기준 논의\n오픈AI가 한계를 설정했다.")
    items = [{"title": "오픈AI, 안전 기준 논의 시작", "source_name": "x", "published_epoch": 0, "excerpt": "오픈AI가 한계를 설정했다"}]       # 모델 제목이 기사 제목의 낱말을 쓰면 그대로 쓴다
    title, summary = sm.summarize_cluster(items)
    assert title == "안전 기준 논의" and "제목:" not in summary and "오픈AI가 한계를 설정했다" in summary


def test_digest_opens_all_needed_article_bodies_but_chat_keeps_its_limit(monkeypatch):
    monkeypatch.setattr(digest, "MIN_SOURCES", 2)                                  # 본문 읽기 한도만 보는 테스트(매체 2곳짜리 이슈)
    opened = []
    monkeypatch.setattr(flow, "article_excerpt", lambda url, limit=600: opened.append(url) or "본문")
    monkeypatch.setattr(sm, "summarize_cluster", lambda items: ("제목", "요약"))
    # 5개 이슈 × 4건 = 20건, 설명(요약)이 없는 기사들
    metas = []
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
    monkeypatch.setattr(sm, "summarize_cluster", lambda items: calls.append(items[0]["url"]) or (items[0]["title"], "모델요약"))
    monkeypatch.setattr(config, "DIGEST_MODEL_ISSUES", 3)
    monkeypatch.setattr(digest, "MIN_SOURCES", 2)
    metas, rows = [], []
    for k in range(6):                                                            # 겹친 이슈 6개(각 2건), 기사 수가 달라 순위가 정해짐
        for j in range(2 + (1 if k < 2 else 0)):
            metas.append({"title": f"이슈{k} 기사{j}", "url": f"https://x/{k}-{j}", "source_name": "AI TIMES" if j % 2 == 0 else "인공지능신문",
                          "published_epoch": 100 + k * 10 + j, "summary": f"이슈{k}의 설명 문장입니다. 두 번째 문장."})
            rows.append([1.0 if c == k else 0.01 * j for c in range(6)])
    text, _ = digest.period_message(metas, np.array(rows), {m["url"] for m in metas}, DAY)
    assert all(f"{n}. *" in text for n in range(1, 7)) and "7. *" not in text        # 겹친 이슈는 전부(6개) 본문에
    assert len(calls) == 3 and text.count("모델요약") == 3                           # 모델 요약은 앞쪽 3개만
    assert text.count("의 설명 문장이다.") == 3 and "두 번째 문장" not in text        # 나머지는 기사 설명의 첫 문장(말투도 한다체로)


def _mix():
    m = lambda i, t, src, ai, summ="설명", e=100: {"title": t, "url": f"https://x/{i}", "source_name": src, "published_epoch": e + i, "summary": summ, "ai_related": ai}
    return [
        m(1, "구글 AI 에이전트 MCP 의무화", "AI TIMES", True), m(2, "Google, AI 에이전트의 Workspace 접근에 MCP 의무", "GeekNews", True),
        m(3, "엔비디아 실적 발표", "AI TIMES", True), m(4, "인공지능신문 단독 기사", "인공지능신문", True),
        m(5, "LLM 서빙 최적화 글", "GeekNews", True), m(6, "Rust로 만든 드라이버", "GeekNews", False), m(7, "노트 필기법", "GeekNews", False),
        m(8, "구글, AI 에이전트 MCP 필수로", "AI포스트", True),
    ]


def test_hot_issue_block_is_plain_without_tags_or_counts(fake_llm, monkeypatch):
    monkeypatch.setattr(digest, "MIN_SOURCES", 2)                                  # 모양만 보는 테스트(언론 2곳 + 커뮤니티 글 이슈)
    metas = _mix()
    emb = np.array([[1, 0, 0, 0, 0, 0], [0.99, 0.05, 0, 0, 0, 0], [0, 1, 0, 0, 0, 0], [0, 0, 1, 0, 0, 0],
                    [0, 0, 0, 1, 0, 0], [0, 0, 0, 0, 1, 0], [0, 0, 0, 0, 0, 1], [0.995, 0.02, 0, 0, 0, 0]], dtype=float)   # 1·2·8번이 같은 사건
    text, _ = digest.period_message(metas, emb, {m["url"] for m in metas}, DAY)
    block = next(b for b in text.split("\n\n") if "1. *" in b)
    first, second, third = block.split("\n")
    assert first.startswith("1. *") and first.endswith("*") and "—" not in first                         # 번호 + 굵은 제목
    assert second in ("   <https://x/1|요약문>", "   <https://x/8|요약문>")                                    # 요약 문장이 언론 기사 링크
    assert third == "💬 개발자 커뮤니티 · <https://x/2|Google, AI 에이전트의 Workspace 접근에 MCP 의무>"      # GeekNews 글은 커뮤니티 링크로
    assert "MCP 의무" not in second and "(기사" not in block and "🔀" not in text                         # 기사 제목 줄·집계·태그 없음


def test_non_ai_geeknews_pairs_are_not_summarized_by_the_model(monkeypatch):
    called = []
    monkeypatch.setattr(sm, "summarize_cluster", lambda items: called.append(1) or ("제목", "요약"))
    m = lambda i: {"title": f"개발 글 {i}", "url": f"https://x/{i}", "source_name": "GeekNews", "published_epoch": 100 + i, "summary": "설명", "ai_related": False}
    metas = [m(1), m(2)]
    text, _ = digest.period_message(metas, np.array([[1.0, 0], [0.99, 0.05]]), {x["url"] for x in metas}, DAY)
    assert not called and digest.NO_HOT1 in text


def test_cluster_summary_drops_leading_label_prefix(monkeypatch):
    monkeypatch.setattr(sm.llm, "generate", lambda *a, **k: "제목: 챗GPT 업데이트\\n요약: 주제: 오픈AI가 새 모델을 탑재했다.")
    items = [{"title": "원제목", "source_name": "x", "published_epoch": 0, "excerpt": "오픈AI가 새 모델을 탑재했다"}]
    _, summary = sm.summarize_cluster(items)
    assert summary == "오픈AI가 새 모델을 탑재했다."


def test_summary_output_drops_leading_markdown_bold(monkeypatch):
    items = [{"title": "원제목", "source_name": "x", "published_epoch": 0, "excerpt": ""}]
    t, s = sm.parse_cluster_output("제목: **오픈AI 새 모델**\n요약: ** 버지니아주가 SpaceX를 제소했다.", items)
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
    text, _ = digest.period_message(metas, emb, {"https://x/1", "https://x/2"}, mon, since_epoch=since)
    assert text.startswith("*11월 27일(금)~30일(월)*\n\n") and "이후 새 기사" not in text     # 여러 날이면 제목에 기간, 기준 시각 줄은 없음



def test_title_shows_a_date_range_when_the_window_spans_several_days():
    fri = datetime(2026, 12, 4, 9, 20, tzinfo=KST).timestamp()
    assert digest.title_date(datetime(2026, 12, 7).date(), fri) == "12월 4일(금)~7일(월)"                     # 월요일: 주말 포함
    assert digest.title_date(datetime(2026, 12, 8).date(), datetime(2026, 12, 7, 9, 20, tzinfo=KST).timestamp()) == "12월 8일 화요일"
    assert digest.title_date(datetime(2026, 12, 1).date(), datetime(2026, 11, 27, 9, 20, tzinfo=KST).timestamp()) == "11월 27일(금)~12월 1일(화)"   # 달이 바뀌면 달도


def test_pairs_from_a_single_source_are_not_hot_issues(fake_llm):
    """한 매체 안에서만 묶인 것(GeekNews의 Qwen4 공개 글과 실험 글 등)은 대개 '같은 사건'이 아니라 '비슷한 주제'라 본문에 올리지 않는다."""
    m = lambda i, src: {"title": f"{src} AI 글 {i}", "url": f"https://x/{i}", "source_name": src, "published_epoch": 100 + i, "summary": "AI 설명", "ai_related": True}
    metas = [m(1, "GeekNews"), m(2, "GeekNews"), m(3, "AI TIMES"), m(4, "AI TIMES")]
    emb = np.array([[1.0, 0], [0.99, 0.05], [0, 1.0], [0.05, 0.99]])                     # GeekNews 둘, AI TIMES 둘이 각각 묶임
    text, _ = digest.period_message(metas, emb, {x["url"] for x in metas}, DAY)
    assert digest.NO_HOT1 in text and "요약문" not in text


def test_story_cluster_is_split_into_events_each_counted_separately(fake_llm):
    """0.35 묶음에 주제만 같은 다른 사건이 붙어도, 0.25로 나눈 갈래마다 따로 세고 따로 올린다(매체 수가 합쳐져 부풀지 않게)."""
    m = lambda i, src, t: {"title": t, "url": f"https://x/{i}", "source_name": src, "published_epoch": 100 + i, "summary": "AI 설명", "ai_related": True}
    metas = [m(1, "AI TIMES", "NSA 암호 연구 제한"), m(2, "AI포스트", "NSA 연구 멈춰라"), m(3, "데이터넷", "NSA AI 암호학 제한"),
             m(4, "디지털투데이", "모델 보안 레벨3"), m(5, "AI매터스", "모델 보안 부족")]
    a, b = np.array([1.0, 0, 0]), np.array([0.7, 0.714, 0])          # 두 사건: 서로 코사인 거리 약 0.3 → 0.35로는 한 묶음, 0.25로는 둘
    emb = np.array([a, a + [0, 0.02, 0], a + [0, 0, 0.02], b, b + [0, 0, 0.02]])
    from src.news import cluster as cl
    assert len(set(cl.cluster_embeddings(emb))) == 1                    # 이야기 단위로는 하나(매체 5곳)
    assert sorted(map(sorted, cl.split_events([0, 1, 2, 3, 4], emb))) == [[0, 1, 2], [3, 4]]
    assert cl.by_centrality([0, 1, 2], emb)[0] == 0                    # 중심에 가장 가까운 기사가 먼저
    text, used = digest.period_message(metas, emb, {x["url"] for x in metas}, DAY)
    assert "1. *NSA 암호 연구 제한*" in text and "2. *" not in text       # 매체 3곳인 NSA 갈래만 뜨거운 감자, 2곳짜리 '모델 보안'은 아님
    assert set(used) == {x["url"] for x in metas}


def test_core_split_keeps_all_articles_recorded_as_used(fake_llm, monkeypatch):
    monkeypatch.setattr(digest.cl, "cluster_embeddings", lambda emb, threshold=None: [0] * len(emb) if threshold is None else list(range(len(emb))))
    m = lambda i, src: {"title": f"AI {i}", "url": f"https://x/{i}", "source_name": src, "published_epoch": 100 + i, "summary": "AI 설명", "ai_related": True}
    metas = [m(1, "AI TIMES"), m(2, "데이터넷"), m(3, "IT조선")]
    text, used = digest.period_message(metas, np.eye(3), {x["url"] for x in metas}, DAY)
    assert digest.NO_HOT1 in text and set(used) == {x["url"] for x in metas}   # 핵심이 1건으로 쪼개지면 이슈 아님, 기사는 다룬 것으로 기록


def test_issue_covered_by_only_two_outlets_is_not_hot(fake_llm):
    m = lambda i, src: {"title": f"AI 기사 {i}", "url": f"https://x/{i}", "source_name": src, "published_epoch": 100 + i, "summary": "AI 설명", "ai_related": True}
    metas = [m(1, "데이터넷"), m(2, "아이티데일리")]                       # 보도자료를 두 매체가 받아쓴 경우 등
    text, _ = digest.period_message(metas, np.array([[1.0, 0], [0.99, 0.05]]), {x["url"] for x in metas}, DAY)
    assert digest.NO_HOT1 in text


def test_hot_issues_rank_by_number_of_outlets_and_are_capped(fake_llm, monkeypatch):
    """함께 다룬 매체가 많은 이슈가 먼저(기사 수가 많아도 한 매체 위주면 뒤로), 최대 DIGEST_MAX_ISSUES개."""
    monkeypatch.setattr(config, "DIGEST_MAX_ISSUES", 2)
    metas, rows = [], []
    def issue(k, sources):
        for j, s in enumerate(sources):
            metas.append({"title": f"이슈{k} AI 기사{j}", "url": f"https://x/{k}-{j}", "source_name": s, "published_epoch": 1000 + k,
                          "summary": "AI 설명", "ai_related": True})
            v = np.zeros(4); v[k] = 1; v[(k + 1) % 4] = 0.01 * j
            rows.append(v)
    issue(0, ["AI TIMES", "AI TIMES", "AI TIMES", "인공지능신문", "테크42"])   # 기사 5건, 매체 3곳
    issue(1, ["AI TIMES", "데이터넷", "바이라인네트워크", "IT조선"])       # 기사 4건, 매체 4곳 → 1등
    issue(2, ["AI포스트", "IT조선", "데이터넷"])                         # 기사 3건, 매체 3곳 → 잘림
    text, used = digest.period_message(metas, np.array(rows), {m["url"] for m in metas}, DAY)
    assert text.index("*이슈1") < text.index("*이슈0") and "*이슈2" not in text and "3. *" not in text
    assert {m["url"] for m in metas} == set(used)                     # 잘린 이슈도 다룬 것으로 기록(다음 게시에 다시 나오지 않음)


def test_post_uses_a_large_header_block_divider_sections_and_a_small_footer():
    text = "🔥 *12월 4일(금)~7일(월) · 뜨거운 감자*\n\n1. *제목1*\n   <https://x/1|요약1>\n\n2. *제목2*\n   요약2\n\n_다른 기사는 봇에게 물어보세요._"
    fallback, messages = digest.to_blocks(text)
    assert fallback == "🔥 12월 4일(금)~7일(월) · 뜨거운 감자" and len(messages) == 1
    b = messages[0]
    assert b[0] == {"type": "header", "text": {"type": "plain_text", "text": "🔥 12월 4일(금)~7일(월) · 뜨거운 감자", "emoji": True}}
    assert b[1]["type"] == "divider" and b[2]["text"]["text"] == "1. *제목1*\n   <https://x/1|요약1>\n\n2. *제목2*\n   요약2"   # 이슈들은 한 section에 빈 줄로
    assert b[-2]["type"] == "divider" and b[-1]["type"] == "context" and "봇에게" in b[-1]["elements"][0]["text"]   # 안내는 가로줄 아래
    long_text = "🔥 *제목*\n\n" + "\n\n".join(f"{i}. *이슈{i}*\n   " + "가" * 400 for i in range(1, 21)) + "\n\n_끝_"
    _, msgs = digest.to_blocks(long_text)
    secs = [blk for m in msgs for blk in m if blk["type"] == "section"]
    assert all(len(s["text"]["text"]) <= digest.SECTION_MAX_CHARS for s in secs) and sum(s["text"]["text"].count("*이슈") for s in secs) == 20


def test_post_sends_one_block_message_and_no_thread_reply(monkeypatch):
    sent = []

    class Client:
        def chat_postMessage(self, **kw):
            sent.append(kw)
            return {"ts": "1.0"}
    monkeypatch.setattr(digest.indexer, "channel_id", lambda name: "C1")
    digest.post(Client(), "🔥 *제목*\n\n1. *이슈*\n   요약\n\n_끝_")
    assert len(sent) == 1 and sent[0]["blocks"][0]["type"] == "header" and sent[0]["text"] == "🔥 제목" and "thread_ts" not in sent[0]


def test_model_check_merges_split_parts_of_the_same_event(fake_llm, monkeypatch):
    """거리로 갈라진 같은 사건(예: 뤼튼 IPO 기사 3건이 2곳+1곳으로)을 모델이 같다고 하면 다시 합쳐 매체 3곳 이슈가 된다."""
    m = lambda i, src, t: {"title": t, "url": f"https://x/{i}", "source_name": src, "published_epoch": 100 + i, "summary": "AI 설명", "ai_related": True}
    metas = [m(1, "아이티데일리", "뤼튼 IPO 주관사 추가"), m(2, "IT조선", "뤼튼 주관사 확대"), m(3, "AI TIMES", "뤼튼 IPO, 범용 AI 존속 미정")]
    a, b = np.array([1.0, 0, 0]), np.array([0.7, 0.714, 0])
    emb = np.array([a, a + [0, 0, 0.02], b])
    asked = []
    monkeypatch.setattr(sm, "same_event", lambda x, y: asked.append((x["url"], y["url"])) or True)
    monkeypatch.setattr(config, "DIGEST_EVENT_CHECK", False)
    assert digest.NO_HOT1 in digest.period_message(metas, emb, {x["url"] for x in metas}, DAY)[0]
    monkeypatch.setattr(config, "DIGEST_EVENT_CHECK", True)
    text, _ = digest.period_message(metas, emb, {x["url"] for x in metas}, DAY)
    assert "1. *" in text and len(asked) == 1                           # 합치면 3곳이 되는 쌍 하나만 물음


def test_model_check_is_skipped_when_merge_cannot_reach_the_threshold_and_respects_budget():
    from src.news import cluster as cl
    metas = [{"source_name": s} for s in ["A", "A", "B", "C", "D"]]
    emb = np.eye(5)
    asked = []
    judge = lambda x, y: asked.append(1) or False
    parts, n = cl.merge_same_events([[0], [1], [2]], metas, emb, judge, 3, 10)
    assert n == 0 and asked == []                                         # 어떻게 합쳐도 매체 2곳(A, B)뿐 → 묻지 않음
    parts, n = cl.merge_same_events([[0, 2], [3], [4]], metas, emb, judge, 3, 1)
    assert n == 1 and len(parts) == 3                                     # 한도 1회에서 멈춤, '다름'이면 그대로


def test_same_event_answer_parsing(monkeypatch):
    for out, want in [("같음", True), (" 같음\n", True), ("답: **같음**", True), ("**답: 같음**\n\n**이", True), ("## 답: 다름", False), ("답: 다름", False), ("다름", False), ("같지 않다, 다름", False), ("네", None), ("모르겠다", None)]:
        monkeypatch.setattr(sm.llm, "generate", lambda *a, **k: out)
        assert sm.same_event({"title": "a"}, {"title": "b"}) is want
    def down(*a, **k):
        raise sm.llm.LLMUnavailable("ConnectError")
    monkeypatch.setattr(sm.llm, "generate", down)
    assert sm.same_event({"title": "a"}, {"title": "b"}) is None        # 모델이 꺼져도 게시는 계속


def test_sources_are_counted_from_new_articles_only_and_earlier_articles_only_add_the_carry_mark(fake_llm):
    """매체 수는 새 기사만으로 센다(2026-12-15): 새 기사를 쓴 매체가 기준(여기서는 3곳) 이상이어야 올리고, 같은 사건의 앞선 기사가 2건 이상이면 🔄(지난 게시에 실렸는지는 보지 않음).
    앞선 기사의 매체로 수를 채워 '뜨거운 감자'가 되지 않는다."""
    m = lambda u, s, e: {"title": f"오픈AI 새 모델 발표 {u}", "url": f"https://x/{u}", "source_name": s, "published_epoch": e, "summary": "요약"}
    metas = [m("a", "AI TIMES", 500), m("b", "인공지능신문", 500), m("c", "디지털투데이", 500),   # 직전 정리 이전 기사
             m("d", "데이터넷", 1100), m("e", "AI포스트", 1200), m("f", "IT조선", 1300)]          # 새 기사
    emb = np.array([[1, 0, 0]] * 6, dtype=float) + np.arange(6)[:, None] * 0.001
    text, used = digest.period_message(metas, emb, {"https://x/d", "https://x/e", "https://x/f"}, DAY)
    assert "* 🔄\n" in text and text.count("1. *") == 1 and text.endswith(digest.CARRY_NOTE + "\n" + digest.FOOTER)   # 앞선 기사 3건(a, b, c) + 새 매체 3곳
    assert "https://x/a" not in text and set(used) == {"https://x/d", "https://x/e", "https://x/f"}   # 링크·기록은 새 기사만
    text, _ = digest.period_message(metas, emb, {"https://x/d", "https://x/e"}, DAY)
    assert "1. *" not in text                                     # 새 매체 2곳 + 앞선 매체 3곳: 올리지 않음
    text, _ = digest.period_message(metas[2:], emb[2:], {"https://x/d", "https://x/e", "https://x/f"}, DAY)
    assert "1. *" in text and "🔄" not in text                    # 앞선 기사 1건(c)뿐: 올리되 표시 없음
    text, _ = digest.period_message(metas[1:], emb[1:], {"https://x/d", "https://x/e", "https://x/f"}, DAY)
    assert "* 🔄\n" in text                                       # 2건(b, c)이면 🔄
    two_from_one = [m("a2", "AI TIMES", 600)] + metas[:1] + metas[3:]
    text, _ = digest.period_message(two_from_one, emb[:5], {"https://x/d", "https://x/e", "https://x/f"}, DAY)
    assert "* 🔄\n" in text                                       # 같은 매체의 2건이어도 기사 수로 센다
    fresh_only = metas[3:]
    text, _ = digest.period_message(fresh_only, emb[3:], {"https://x/d", "https://x/e", "https://x/f"}, DAY)
    assert "1. *" in text and "🔄" not in text                    # 앞선 기사가 없으면 표시 없음


def test_footer_with_the_carry_note_stays_small_gray_text():
    """맨 아래 안내가 두 줄(🔄 설명 포함)이어도 context 블록(작은 회색 글씨)으로 보낸다."""
    text = "🔥 *12월 9일 수요일 · 뜨거운 감자*\n\n1. *이슈* 🔄\n   <https://x/1|요약>\n\n" + digest.CARRY_NOTE + "\n" + digest.FOOTER
    _, messages = digest.to_blocks(text)
    blocks = messages[0]
    assert blocks[-1]["type"] == "context" and [e["text"] for e in blocks[-1]["elements"]] == [digest.CARRY_NOTE, digest.FOOTER]
    assert not any(b["type"] == "section" and "표시는" in b["text"]["text"] for b in blocks)


class _Client:
    """conversations.info와 chat.postMessage만 흉내 낸다. fail_at번째 게시에서 not_in_channel처럼 실패."""
    def __init__(self, member=True, fail_at=None):
        self.member, self.fail_at, self.sent = member, fail_at, []

    def conversations_info(self, channel):
        return {"channel": {"id": channel, "is_member": self.member}}

    def chat_postMessage(self, **kw):
        if self.fail_at is not None and len(self.sent) == self.fail_at:
            self.fail_at = None
            raise RuntimeError("not_in_channel")
        self.sent.append(kw)
        return {"ts": "1.0"}


def test_not_in_channel_is_found_before_the_slow_summary(tmp_data, monkeypatch):
    monkeypatch.setattr(digest.indexer, "channel_id", lambda name: "C1")
    built = []
    monkeypatch.setattr(digest, "build", lambda *a, **k: built.append(1) or ("x", []))
    monkeypatch.setattr(digest.indexer, "refresh_channel", lambda n: built.append("refresh") or (True, "ok"))
    with pytest.raises(digest.NotInChannel):
        digest.run_job("morning", _Client(member=False), now=at(1, 9, 20))
    assert built == [] and digest.load_state().get("done", {}) == {}


def test_failed_post_is_retried_without_rebuilding_and_continues_after_sent_parts(tmp_data, monkeypatch):
    monkeypatch.setattr(digest.indexer, "channel_id", lambda name: "C1")
    monkeypatch.setattr(digest, "_pending", {})
    builds = []
    monkeypatch.setattr(digest, "build", lambda *a, **k: builds.append(1) or ("🔥 *제목*\n\n1. *이슈*\n   요약", ["https://x/1"]))
    monkeypatch.setattr(digest.indexer, "refresh_channel", lambda n: (True, "ok"))
    monkeypatch.setattr(digest, "to_blocks", lambda text: ("제목", [[{"n": 1}], [{"n": 2}]]))   # 두 메시지로 나뉘는 긴 글
    c = _Client(fail_at=1)                                    # 첫 메시지는 올라가고 둘째에서 실패
    with pytest.raises(digest.PostFailed):
        digest.run_job("morning", c, now=at(1, 9, 20))
    assert len(c.sent) == 1 and "morning" not in digest.load_state().get("done", {}).get("2026-12-01", [])
    assert digest.run_job("morning", c, now=at(1, 9, 30))     # 재시도: 다시 만들지 않고 둘째 메시지부터
    assert builds == [1] and [m["blocks"] for m in c.sent] == [[{"n": 1}], [{"n": 2}]]
    st = digest.load_state()
    assert st["done"]["2026-12-01"] == ["morning"] and st["posted_urls"] == ["https://x/1"] and digest._pending == {}


def test_default_threshold_is_four_new_sources(fake_llm, monkeypatch):
    """기본 기준은 새 기사를 쓴 매체 4곳(2026-12-15). 3곳짜리 이슈는 올리지 않는다."""
    monkeypatch.setattr(digest, "MIN_SOURCES", config.DIGEST_MIN_SOURCES)
    assert config.DIGEST_MIN_SOURCES == 4
    m = lambda u, s: {"title": f"오픈AI 새 모델 발표 {u}", "url": f"https://x/{u}", "source_name": s, "published_epoch": 1100, "summary": "요약"}
    three = [m("d", "데이터넷"), m("e", "AI포스트"), m("f", "IT조선")]
    emb = np.array([[1, 0, 0]] * 4, dtype=float) + np.arange(4)[:, None] * 0.001
    text, _ = digest.period_message(three, emb[:3], {x["url"] for x in three}, DAY)
    assert "1. *" not in text
    four = three + [m("g", "AI TIMES")]
    text, _ = digest.period_message(four, emb, {x["url"] for x in four}, DAY)
    assert "1. *" in text


def test_geeknews_is_not_a_source_but_a_community_link(fake_llm):
    """GeekNews는 매체 수에 넣지 않는다(2026-12-15). 언론 3곳이 다룬 이슈에 같은 이야기의 GeekNews 글이 있으면 💬 링크로 붙인다."""
    m = lambda u, s: {"title": f"오픈AI 스카이다이브 {u}", "url": f"https://x/{u}", "source_name": s, "published_epoch": 1100, "summary": "요약"}
    emb = np.array([[1, 0, 0]] * 4, dtype=float) + np.arange(4)[:, None] * 0.001
    two_press = [m("a", "AI TIMES"), m("b", "AI매터스"), m("g", "GeekNews")]
    text, _ = digest.period_message(two_press, emb[:3], {x["url"] for x in two_press}, DAY)
    assert "1. *" not in text                                         # 언론 2곳 + GeekNews = 2곳
    three = two_press + [m("c", "디지털투데이")]
    text, used = digest.period_message(three, emb, {x["url"] for x in three}, DAY)
    assert "1. *" in text and "💬 개발자 커뮤니티 · <https://x/g|오픈AI 스카이다이브 g>" in text
    assert "https://x/g" in used


def test_big_issue_is_half_of_the_press_that_published_at_least_five(fake_llm, monkeypatch):
    """대형 이슈: 그 기간에 새 기사를 3건 이상 낸 언론 수의 절반(올림) 이상, 최소 5곳. 맨 위에 따로 묶는다."""
    monkeypatch.setattr(config, "DIGEST_BIG_MIN_SOURCES", 5)
    monkeypatch.setattr(config, "DIGEST_ACTIVE_MIN_ARTICLES", 3)
    outlets = ["AI TIMES", "인공지능신문", "AI포스트", "AI매터스", "디지털투데이", "데이터넷", "아이티데일리", "IT조선"]
    metas, rows = [], []
    def add(t, src, vec):
        metas.append({"title": t, "url": f"https://x/{len(metas)}", "source_name": src, "published_epoch": 1100 + len(metas), "summary": "AI 설명"})
        rows.append(vec)
    for k, src in enumerate(outlets):                       # 8곳 모두 그날 기사 3건 이상(분모 8 → 기준 4, 최소 5곳)
        for j in range(3):
            v = [0.0] * 20; v[3 + k * 2 + (j % 2)] = 1.0
            add(f"{src} 단독 {j}", src, v)
    for src in outlets[:5]:                                 # 대형: 5곳
        add(f"대형 사건 {src}", src, [1.0, 0, 0] + [0.0] * 17)
    for src in outlets[5:]:                                 # 뜨거운 감자: 3곳
        add(f"보통 사건 {src}", src, [0, 1.0, 0] + [0.0] * 17)
    emb = np.array(rows) + np.arange(len(rows))[:, None] * 1e-4
    assert digest.big_threshold(metas, {x["url"] for x in metas}) == 5
    text, _ = digest.period_message(metas, emb, {x["url"] for x in metas}, DAY)
    paras = text.split("\n\n")
    assert paras[0] == "*12월 1일 화요일*" and paras[1] == "*🔥🔥 엄청 뜨거운 감자*"
    assert paras[2].startswith("1. *대형 사건") and paras[3] == "*🔥 뜨거운 감자*" and paras[4].startswith("1. *보통 사건")   # 번호는 묶음마다 1부터
    few = [x for x in metas if not x["title"].startswith(("AI TIMES 단독", "인공지능신문 단독"))]   # 분모가 줄어도 최소 5곳
    assert digest.big_threshold(few, {x["url"] for x in few}) == 5
    monkeypatch.setattr(config, "DIGEST_BIG_MIN_SOURCES", 3)
    assert digest.big_threshold(metas, {x["url"] for x in metas}) == 4                 # 분모 8 → 4


def test_no_big_issue_keeps_the_plain_list(fake_llm):
    metas, emb = _ctx()
    text, _ = digest.period_message(metas, emb, {"https://x/1", "https://x/2", "https://x/3"}, DAY)
    assert "🔥🔥" not in text and "*🔥 뜨거운 감자*" in text
    assert text.index(digest.NO_HOT2) < text.index(digest.HOT1_HEADING)                  # 대형 이슈가 없다는 한 줄을 먼저
    _, (b,) = digest.to_blocks(text)
    t = [x["text"]["text"] for x in b if x["type"] == "section"]
    assert t[:3] == [digest.NO_HOT2, digest.SPACER, digest.HOT1_HEADING]                # 그 아래 빈 줄 하나 띄우고 🔥 묶음


def test_group_headings_issues_community_and_footer_blocks():
    text = ("*12월 15일 화요일*\n\n" + digest.HOT2_HEADING + "\n\n1. *가*\n   <https://x/1|요약>\n💬 개발자 커뮤니티 · <https://x/g|글>\n\n2. *라*\n   요약\n\n"
            + digest.HOT1_HEADING + "\n\n1. *나*\n   요약\n\n2. *다*\n   요약\n\n" + digest.FOOTER)
    title, (b,) = digest.to_blocks(text)
    assert title == "12월 15일 화요일"
    assert [x["type"] for x in b] == ["header", "divider", "section", "section", "context", "section", "section", "section", "section", "divider", "context"]
    t = lambda x: x["text"]["text"] if x["type"] == "section" else x["elements"][0]["text"]
    assert [t(x) for x in b[2:9]] == [digest.HOT2_HEADING, "1. *가*\n   <https://x/1|요약>", "💬 개발자 커뮤니티 · <https://x/g|글>",
                                     digest.SPACER + "\n2. *라*\n   요약",              # 작은 글씨 줄 다음 이슈도 빈 줄 하나 띄우고
                                     digest.SPACER, digest.HOT1_HEADING, "1. *나*\n   요약\n\n2. *다*\n   요약"]   # 이슈들은 한 블록 안에서 빈 줄로
