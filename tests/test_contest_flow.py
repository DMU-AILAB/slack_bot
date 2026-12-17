"""Chroma 필터(모집 중/마감 임박/신규)가 실제 벡터스토어에서 동작하는지 확인. 임베딩은 결정적 가짜를 쓴다."""
from datetime import date, datetime

import pytest
from langchain_core.embeddings import DeterministicFakeEmbedding

from src.common.text import KST
from src.contest import detail, flow, render
from src.rag import store
from src.rag.indexer import contest_docs
from src.sources.sheets import ContestRow

TODAY = date(2026, 11, 21)


def row(aid, title, deadline, collected=datetime(2026, 11, 18, 12, 40, tzinfo=KST), src="sheet"):
    return ContestRow(aid, title, f"https://linkareer.com/activity/{aid}", collected, None, deadline, src if deadline else "none")


@pytest.fixture
def seeded(tmp_data, monkeypatch):
    from src import config
    monkeypatch.setattr(config, "CHROMA_DIR", tmp_data / "chroma")
    monkeypatch.setattr(store, "HASH_FILE", tmp_data / "cache" / "index_hash.json")
    monkeypatch.setattr(store, "embeddings", lambda: DeterministicFakeEmbedding(size=32))
    store.get_store.cache_clear()
    rows = [
        row("1", "의료 데이터 해커톤", date(2026, 11, 22)),                       # 내일 마감
        row("2", "AI 서비스 기획 공모전", date(2026, 12, 20)),                    # 모집 중
        row("3", "지난 AI 경진대회", date(2026, 11, 1)),                          # 마감됨
        row("4", "마감일 미상 최근 공고", None),                                  # 확인 필요
        row("5", "마감일 미상 오래된 공고", None, collected=datetime(2026, 3, 1, tzinfo=KST)),  # 45일 초과
    ]
    docs = [d for r in rows for d in contest_docs(r, None)]
    store.upsert_changed("contest", docs)
    yield
    store.get_store.cache_clear()


def test_open_filter_excludes_closed_and_old_unknown(seeded):
    text, last = flow.answer("AI 공모전 알려줘", TODAY)
    ids = {x["id"] for x in last}
    assert {"1", "2", "4"} <= ids and not ({"3", "5"} & ids)
    assert "마감일 확인 필요" in text and "마감됨" not in text


def test_include_closed_when_asked(seeded):
    _, last = flow.answer("마감된 공모전 보여줘", TODAY)
    assert "3" in {x["id"] for x in last}


def test_deadline_soon_window(seeded):
    text, last = flow.answer("이번 주에 마감되는 공모전 알려줘", TODAY)     # 11/21 ~ 11/22
    assert [x["id"] for x in last] == ["1"] and "D-1" in text


def test_new_in_last_week_and_followup_detail(seeded):
    _, last = flow.answer("이번 주에 새로 올라온 공모전은?", TODAY)
    assert {x["id"] for x in last} == {"1", "2", "4"}   # 11/18 수집분, 마감된 3번은 기본적으로 제외
    text, _ = flow.answer("의료 데이터 해커톤 시상 내역 알려줘", TODAY)
    assert "의료 데이터 해커톤" in text and "시상" in text or "찾지 못했습니다" in text


def test_plain_section_strips_title_and_label():
    from src.contest.detail import plain_section as _plain_section
    assert _plain_section("2026 AI 공모전\n시상 내역: 최우수상 300만원\n우수상 50만원") == "최우수상 300만원\n우수상 50만원"
    assert _plain_section("제목만") == "제목만"


def test_host_from_sheet_and_period_without_start():
    from dataclasses import replace
    r = replace(row("77", "호스트 공모전", date(2026, 12, 14)), host="선봄")
    meta = {m["section"]: (m, t) for _, t, m in contest_docs(r, {"host": "상세페이지주최"})}
    assert meta["overview"][0]["host"] == "선봄"                        # 시트 값이 우선
    assert "접수 기간: 마감 2026-12-14" in meta["period"][1] and "?" not in meta["period"][1]


from src.contest.render import prize_amount  # noqa: E402

# ---------------------------------------------------------------- 표시·조건 거르기(수정분)
def _it(title, elig="", prize="", host=""):
    return {"id": title, "title": title, "url": "https://x/1", "deadline": date(2026, 12, 14), "start": None,
            "host": host, "eligibility": elig, "prize": prize, "prize_won": prize_amount(prize), "collected_ts": 0}


def test_clip_does_not_cut_mid_parenthesis_or_segment():
    from src.common.text import brief
    assert brief("대한민국 국민 누구나(개인 또는 3인 이하 팀으로 참가 가능)", 26, clauses=True) == "대한민국 국민 누구나…"
    assert render.dedupe_words("2026 AI 플레이 콘텐츠 제작 공모전 공모전") == "2026 AI 플레이 콘텐츠 제작 공모전"
    assert not render.prize_text_ok("- 일시 : 2026. 12. 19(토), 오프라인")
    assert render.clean_eligibility("- 대한민국 국민 누구나") == "대한민국 국민 누구나"


def test_prize_amount():
    assert render.prize_amount("총상금 500만 원 · 대상 1팀 · 300만 원") == 5_000_000
    assert render.prize_amount("총상금 1,000만원") == 10_000_000
    assert render.prize_amount("상장 수여") == 0
    assert render.prize_amount("대상 : 1억 2,000만원") == 120_000_000


def test_lead_amount_shows_money_first():
    t = "시상 내역: - 총 상훈 6점(장관상 포함)\n- 총 상금 850만원 규모\n상장"
    assert render.lead_amount(t).startswith("총 상금 850만원 규모")
    assert render.lead_amount("상장 수여") == "상장 수여"


def test_drop_title_lead():
    t = "2026 제5회 K-water AI 경진대회"
    assert detail.drop_title_lead(t + "의 참가 대상은 누구나 무료로 참여 가능합니다.", t) == "참가 대상은 누구나 무료로 참여 가능합니다."
    assert detail.drop_title_lead("대한민국 국민 누구나", t) == "대한민국 국민 누구나"


def test_generic_list_question_has_no_topic():
    from src.contest import query
    assert query.analyze("공모전 뭐 있어?", TODAY).topic == ""


def test_short_title():
    assert render.short_title("[HACK:ON] AI 게임 해커톤 2026, 로블록스·마인크래프트로 우리 동네 축제 만들기") == "AI 게임 해커톤 2026"
    assert render.short_title("[데이콘]스마트 창고 출고 지연 예측 AI 경진대회(~5/4)") == "스마트 창고 출고 지연 예측 AI 경진대회"
    assert render.short_title("『2026 SVC Seoul AI 해커톤』 ¦ 하나투어 관광 AI 아이디어 도전") == "2026 SVC Seoul AI 해커톤"
    assert render.short_title("[AI] 공모전") == "[AI] 공모전"                       # 너무 짧아지면 원문
    assert render.short_title("JB금융그룹 Fin:AI Challenge") == "JB금융그룹 Fin:AI Challenge"


@pytest.mark.parametrize("raw,label", [
    ("대한민국 국민 누구나 무료로 참가할 수 있습니다", "누구나, 무료"),
    ("대학생, 직장인/일반인", "대학생/일반인"),
    ("만 14세이상 ~ 만 18세 이하 하나은행 고객", "만 14~18세"),
    ("국내 대학교에 재학·휴학 중인 대학생 (개인 또는 3인 이하 팀)", "대학생, 3인 이하 팀"),
    ("전국 초·중·고등학교 재학생", "청소년"),
    ("제한 없음", "누구나"), ("", "")])
def test_eligibility_label(raw, label):
    assert render.eligibility_label(raw) == label


def test_detail_text_escapes_slack_characters(seeded):
    detail = {"host": "A & B", "sections": {"eligibility": "누구나 <개인|팀> 참가"}, "overview": "", "topic": ""}
    store.upsert_changed("contest", [d for d in contest_docs(row("55", "특수문자 대회", date(2026, 12, 20)), detail)])
    text, _ = flow.answer("특수문자 대회 참가 자격 알려줘", TODAY)
    assert "&lt;개인¦팀&gt;" in text and "<개인" not in text


def test_render_item_escapes_slack_characters():
    it = _it("공모전", host="LIG Defense & Aerospace <팀>")
    assert "주최: LIG Defense &amp; Aerospace &lt;팀&gt;" in render.render_item(it, date(2026, 12, 6))


def test_render_item_one_field_per_line():
    it = _it("공모전", elig="누구나", prize="총상금 500만 원 · 대상 1팀", host="한국수자원공사")
    lines = render.render_item(it, date(2026, 12, 6)).split("\n")
    assert len(lines) == 5 and lines[1].startswith("마감")
    assert lines[2:] == ["대상: 누구나", "시상: 총상금 500만 원", "주최: 한국수자원공사"]      # 중요한 순서: 마감 → 대상 → 시상 → 주최
    bare = render.render_item(_it("공모전", prize="상장 수여"), date(2026, 12, 6)).split("\n")
    assert len(bare) == 2 and "시상" not in "".join(bare)            # 값이 없는 줄은 만들지 않는다


def test_prize_text_check_and_focus():
    assert render.prize_text_ok("총 1,000만원 규모 시상")                       # '만원'처럼 단위가 끼어도 금액으로 본다
    sched = "참가자 모집 : 2026. 11. 12.(목) ~ 12. 6.(일) 14:00\n서류심사 : 2026. 12. 7.\n발표 심사 및 시상 : 2026. 12. 15."
    assert not render.prize_text_ok(sched) and render.prize_text_ok("대상 1팀 · 300만 원") and render.prize_text_ok("최우수상 : 상장")
    t = "- 대한민국 국민 누구나(개인 또는 3인 이하 팀)\n● 접수기간: 2026. 12. 2.\n● 작품규격: 1분 내외\n* https://forms.gle/abc"
    assert detail.focus("eligibility", t) == "- 대한민국 국민 누구나(개인 또는 3인 이하 팀)"
    assert detail.focus("eligibility", "접수 안내") == "접수 안내"                     # 다 빠지면 원문


def test_tabular_text_is_compacted():
    t = "- 총 상금 850만원 규모\n시상명\n시상 수\n상금\n상장\n대상\n1\n300만원"
    assert detail.is_tabular(t) and not detail.is_tabular("대학생 및 일반인\n개인 또는 팀으로 참가 가능")
    out = detail.compact_table(t)
    assert "총 상금 850만원" in out and "시상명" not in out and "원문에서 확인" in out
    assert render.eligibility_label("참가 규모 50인 내외 대학생") == "대학생"


def test_label_hides_schedule_text_and_amount_with_scale():
    assert render.eligibility_label("■ 공모기간: 2026. 10. 1 ~ 11. 20") == ""
    assert render.amount_phrase("총 1,000만원 규모 시상 · 대상 1팀") == "총 1,000만원 규모"


def test_no_ellipsis_in_list_fields_and_age_labels():
    assert render.amount_phrase("• 대상 1팀 : 300만원 · 우수상 : 100만원") == "최고 300만 원"
    assert render.amount_phrase("경영관리상 : 4,200,100원") == "최고 약 420만 원"
    assert render.amount_phrase("대상 : 1억 2,000만원") == "최고 1억 2,000만 원"
    assert render.eligibility_label("만 19세 이상 ~ 39세 이하 청년") == "만 19~39세"
    assert render.eligibility_label("만 19세 이상 누구나") == "누구나/만 19세 이상"
    assert render.eligibility_label("참고사항 - 본 부문은 자유주제형이며 별도 제한이 있습니다") == ""
    assert render.eligibility_label("전국 청소년 (2008~2013년생 / 만 12~18세), 2~3인 팀 구성") == "청소년/만 12~18세, 3인 팀"
    assert render.eligibility_label("청소년 및 청년 누구나 참여 가능\n- 만 39세까지 지원 가능") == "누구나/만 39세 이하"
    assert render.eligibility_label("충남도민") == "충남도민"
    assert render.eligibility_label("공공데이터와 AI기술을 모두 활용하여 서비스를 개발할 수 있는 누구나 참가 가능한 사람") != ""   # '누구나'는 라벨로 잡힌다
    assert render.short_title("2026 모두의 AI 라운지(수도권) <마이 AI 랩> 참여팀 공모") == "2026 모두의 AI 라운지(수도권) <마이 AI 랩>"
    assert render.short_title("제주 바이오 AX 해커톤: AI로 설계하는 제주 바이오의 미래 참가팀 모집") == "제주 바이오 AX 해커톤"


def test_amount_phrase():
    assert render.amount_phrase("총 6개 팀, 총상금 1,000만원 · 대상 1팀") == "총상금 1,000만원"
    assert render.amount_phrase("1등 500만 원 · 2등 300만 원") == "최고 500만 원"


def test_grounded_and_trim():
    src = "총상금 500만 원 대상 1팀 300만 원 최우수상 1팀 150만 원"
    assert detail.grounded("총상금은 500만 원이며 대상은 300만 원입니다.", src)
    assert not detail.grounded("총상금은 900만 원입니다.", src)                 # 원문에 없는 숫자
    assert not detail.grounded("우승팀에게 해외 연수 기회를 제공합니다.", src)    # 원문에 없는 내용
    assert detail.trim("가나다. " * 200, 100).endswith("…") and len(detail.trim("가나다. " * 200, 100)) <= 104
    assert detail.trim("짧은 글", 100) == "짧은 글"


def test_apply_facets_audience_kind_team_and_fallback():
    a = _it("AI 영상 공모전", elig="대학생")
    b = _it("해커톤", elig="중학생만")
    c = _it("아이디어 공모전", elig="")
    d = _it("누구나 챌린지", elig="대한민국 국민 누구나(3인 이하 팀 가능)")
    out, note = flow.apply_facets([a, b, c, d], {"audience": "대학생"})
    assert [i["title"] for i in out] == ["AI 영상 공모전", "아이디어 공모전", "누구나 챌린지"] and "확인하지 못한 1건" in note
    assert [i["title"] for i in flow.apply_facets([a, b, c, d], {"kinds": ["영상"]})[0]] == ["AI 영상 공모전"]
    assert [i["title"] for i in flow.apply_facets([a, b, c, d], {"team": True})[0]] == ["누구나 챌린지"]
    out, note = flow.apply_facets([b], {"audience": "대학생"})          # 하나도 안 맞으면 거르지 않고 알린다
    assert out == [b] and "찾지 못해" in note
    assert flow.apply_facets([a], {"prize_sort": True}) == ([a], "")    # 정렬만 요청: 안내 문구 없음


def test_deadline_windows_in_flow(seeded):
    text, last = flow.answer("다음 주에 마감되는 공모전", TODAY)        # 11/23 ~ 11/29: 해당 없음
    assert last == [] and "가장 가까운 마감은" in text and "12/20" in text
    text, last = flow.answer("오늘 마감인 공모전 있어?", TODAY)
    assert last == [] and "11/21" in text
    _, last = flow.answer("12월 안에 마감되는 공모전", TODAY)
    assert [x["id"] for x in last] == ["2"]


def test_detail_uses_whole_section_not_just_the_last_chunk(seeded, monkeypatch):
    """항목이 500자를 넘어 청크가 둘 이상일 때 마지막 청크(뒷부분)만 보여 주던 오류."""
    from src.contest import detail
    from src.sources import web
    monkeypatch.setattr(detail.llm, "generate", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("모델 없음")))   # 요약 대신 원문을 줄여 쓰는 경로로
    head = "총상금 1,000만 원\n- 대상 1팀: 우승 트로피와 부상"                                # 카드(맨 윗줄)에는 금액만 나오므로 '우승 트로피'는 상세 본문에서만 확인된다
    prize = head + "\n" + "\n".join(f"- 부대 안내 {i}: 참가자 전원에게 기념품과 멘토링 기회를 제공합니다." for i in range(14))   # 700자 안팎 → 청크 2개
    detail = {"host": "포항시", "sections": {"prize": prize}, "overview": "", "topic": ""}
    r = row("42", "긴 시상 해커톤", date(2026, 12, 20))
    docs = [d for d in contest_docs(r, detail)]
    assert sum(1 for i, _, m in docs if m["section"] == "prize") >= 2                         # 실제로 나뉘었는지 먼저 확인
    store.upsert_changed("contest", docs)
    web.cache_put("contests", "42", detail)
    text, _ = flow.answer("긴 시상 해커톤 시상 내역 알려줘", TODAY)
    assert "우승 트로피" in text                                                                # 시상 목록의 첫 부분이 나온다(마지막 청크의 부대 안내만이 아니라)


def test_past_month_window_and_unknown_name_note(seeded):
    text, last = flow.answer("11월에 마감된 공모전", TODAY)          # 오늘이 11/21이므로 11/01~11/30 중 지난 공고
    assert [x["id"] for x in last] == ["3"] and "11/01" in text
    text, _ = flow.answer("존재하지않는공모전이름 시상 내역", TODAY)
    assert "이름을 찾지 못해" in text


def test_detail_answers_every_requested_aspect(seeded):
    detail = {"host": "포항시", "sections": {"prize": "총상금 500만 원", "eligibility": "대학생"}, "overview": "", "topic": ""}
    r = row("9", "상세 해커톤", date(2026, 12, 20))
    store.upsert_changed("contest", [d for d in contest_docs(r, detail)])
    text, last = flow.answer("상세 해커톤 시상 내역이랑 참가 자격 알려줘", TODAY)
    assert "*시상 내역*" in text and "총상금 500만 원" in text and "*참가 대상*" in text and "대학생" in text
    assert last[0]["id"] == "9"


def test_returned_list_follows_the_order_shown_on_screen(seeded):
    """'첫 번째 공모전'은 화면의 1번을 가리켜야 한다. 검색은 관련도 순으로 모으고 화면은 마감 임박순으로 보여 주므로 두 순서가 달라지기 쉽다."""
    import re
    for q in ("AI 공모전 알려줘", "이번 주에 새로 올라온 공모전은?", "공모전 뭐 있어?"):
        text, last = flow.answer(q, TODAY)
        shown_urls = re.findall(r"^\d+\. \*<([^|>]+)\|", text, re.M)
        assert shown_urls == [i["url"] for i in last][: len(shown_urls)], q


def test_below_college_rule_matches_the_collection_script():
    assert flow.below_college_only("청소년")
    assert not flow.below_college_only("청소년, 대학생") and not flow.below_college_only("청소년, 직장인/일반인")
    assert not flow.below_college_only("") and not flow.below_college_only("대상 제한 없음")


def test_open_list_drops_youth_only_contests_and_says_so(tmp_data, monkeypatch):
    """대상을 말하지 않은 '모집 중인 공모전'은 청소년만 참가하는 공고를 빼고 몇 건 뺐는지 알린다. '청소년 공모전'은 그대로."""
    from src import config
    monkeypatch.setattr(config, "CHROMA_DIR", tmp_data / "chroma")
    monkeypatch.setattr(store, "HASH_FILE", tmp_data / "cache" / "index_hash.json")
    monkeypatch.setattr(store, "embeddings", lambda: DeterministicFakeEmbedding(size=32))
    store.get_store.cache_clear()
    rows = [row("11", "청소년 AI 코딩 대회", date(2026, 12, 1)), row("12", "대학생 AI 해커톤", date(2026, 12, 5))]
    rows[0].targets, rows[1].targets = "청소년", "대학생, 직장인/일반인"
    store.upsert_changed("contest", [d for r in rows for d in contest_docs(r, None)])
    try:
        text, _ = flow.answer("모집 중인 공모전 알려줘", TODAY)
        assert "대학생 AI 해커톤" in text and "청소년 AI 코딩 대회" not in text
        assert "청소년만 참가할 수 있는 공고 1건은 제외했습니다" in text
        text, _ = flow.answer("청소년이 참가할 수 있는 공모전", TODAY)
        assert "청소년 AI 코딩 대회" in text and "제외했습니다" not in text
        assert "청소년만 참가하는 공고는 새로 모으지 않습니다" in text                      # 수집 방침을 알려 준다
    finally:
        store.get_store.cache_clear()


def test_metadata_only_change_updates_without_reembedding(tmp_data, monkeypatch):
    """본문은 그대로이고 메타데이터만 바뀌면 임베딩을 다시 하지 않는다."""
    from src import config
    monkeypatch.setattr(config, "CHROMA_DIR", tmp_data / "chroma")
    monkeypatch.setattr(store, "HASH_FILE", tmp_data / "cache" / "index_hash.json")
    calls = []

    class Counting(DeterministicFakeEmbedding):
        def embed_documents(self, texts):
            calls.append(len(texts))
            return super().embed_documents(texts)
    monkeypatch.setattr(store, "embeddings", lambda: Counting(size=16))
    store.get_store.cache_clear()
    try:
        r = row("21", "AI 공모전", date(2026, 12, 1))
        store.upsert_changed("contest", contest_docs(r, None))
        first = sum(calls)
        r.collected_at = datetime(2026, 11, 19, 12, 40, tzinfo=KST)                  # 본문에 나오지 않는 값(수집 시각)만 바뀜
        changed, _ = store.upsert_changed("contest", contest_docs(r, None))
        assert changed > 0 and sum(calls) == first                                   # 바뀌었지만 임베딩 호출은 없음
        got = store.get_store("contest").get(where={"activity_id": "21"}, include=["metadatas"])["metadatas"]
        assert got and all(m["collected_ts"] == 20261119 for m in got)
    finally:
        store.get_store.cache_clear()


def test_prize_question_falls_back_to_sheet_prize_and_benefits(tmp_data, monkeypatch):
    """상세 페이지 본문에 시상 항목이 없으면 시트의 시상 규모·혜택으로 답한다('찾지 못했습니다' 대신)."""
    from src import config
    monkeypatch.setattr(config, "CHROMA_DIR", tmp_data / "chroma")
    monkeypatch.setattr(store, "HASH_FILE", tmp_data / "cache" / "index_hash.json")
    monkeypatch.setattr(store, "embeddings", lambda: DeterministicFakeEmbedding(size=32))
    store.get_store.cache_clear()
    a, b = row("31", "랭체인 개인 에이전트 해커톤", date(2026, 12, 21)), row("32", "데이터 분석 경진대회", date(2026, 12, 25))
    a.benefits = "인턴/정규직채용, 기술 세미나 발표"
    b.prize_man = 300
    store.upsert_changed("contest", [d for r in (a, b) for d in contest_docs(r, None)])
    try:
        text, _ = flow.answer("랭체인 개인 에이전트 해커톤 시상 내역 알려줘", TODAY)
        assert "혜택: 인턴/정규직채용, 기술 세미나 발표" in text and "찾지 못했습니다" not in text
        text, _ = flow.answer("데이터 분석 경진대회 시상 내역 알려줘", TODAY)
        assert "총 상금 300만 원" in text
    finally:
        store.get_store.cache_clear()


def test_detail_question_reads_the_page_once_when_not_cached(tmp_data, monkeypatch):
    """목록은 시트로, 세부 질문은 본문으로: 본문을 아직 안 읽은 공고면 질문 때 한 번 읽어 답한다."""
    from src import config
    from src.sources import web
    monkeypatch.setattr(config, "CHROMA_DIR", tmp_data / "chroma")
    monkeypatch.setattr(store, "HASH_FILE", tmp_data / "cache" / "index_hash.json")
    monkeypatch.setattr(store, "embeddings", lambda: DeterministicFakeEmbedding(size=32))
    store.get_store.cache_clear()
    calls = []

    def fake_detail(aid, url, refresh=False):
        calls.append(aid)
        d = {"activity_id": aid, "sections": {"criteria": "창의성 40%, 완성도 60%"}}
        web.cache_put("contests", aid, d)
        return d
    monkeypatch.setattr(web, "contest_detail", fake_detail)
    store.upsert_changed("contest", contest_docs(row("41", "메디컬 데이터 해커톤", date(2026, 12, 21)), None))
    try:
        text, _ = flow.answer("메디컬 데이터 해커톤 심사 기준 알려줘", TODAY)
        assert "창의성 40%" in text and calls == ["41"]
        flow.answer("메디컬 데이터 해커톤 심사 기준 알려줘", TODAY)
        assert calls == ["41"]                                                     # 두 번째는 저장된 본문
    finally:
        store.get_store.cache_clear()


def test_card_uses_sheet_targets_and_total_prize_first():
    it = {"title": "A 공모전", "url": "https://linkareer.com/activity/1", "deadline": date(2026, 12, 21), "start": None,
          "host": "", "eligibility": "대학(원)생 3인 이하 팀, 참가비 무료", "prize": "대상 100만원", "prize_won": 4_000_000,
          "sheet_prize_won": 4_000_000, "targets": "대학생, 직장인/일반인"}
    card = render.render_item(it, TODAY)
    assert "대상: 대학생/일반인, 무료, 3인 이하 팀" in card and "시상: 총 상금 400만 원" in card


def test_indexing_reads_only_the_sheet_and_cached_pages(tmp_data, monkeypatch):
    """기본 설정에서 색인은 상세 페이지를 새로 읽지 않는다(시트에 대상·상금·분야가 있다). 이미 읽어 둔 본문은 쓴다."""
    from src import config
    from src.rag import indexer
    from src.sources import sheets, web
    monkeypatch.setattr(config, "CONTEST_PREFETCH_DETAIL", False)
    monkeypatch.setattr(config, "ENRICH_UNKNOWN_DEADLINE", False)
    monkeypatch.setattr(web, "contest_detail", lambda *a, **k: (_ for _ in ()).throw(AssertionError("상세 페이지를 읽으면 안 됨")))
    a, b = row("51", "의료 AI 해커톤", date(2026, 12, 21)), row("52", "데이터 경진대회", None)
    a.targets, a.prize_man, a.interests = "대학생", 300, "과학/공학/기술/IT"
    web.cache_put("contests", "52", {"activity_id": "52", "sections": {"criteria": "창의성"}})
    monkeypatch.setattr(sheets, "fetch_csv", lambda u: [])
    monkeypatch.setattr(sheets, "parse_contest_rows", lambda rows: [a, b])
    got = {}
    monkeypatch.setattr(indexer, "upsert_changed", lambda n, docs: got.setdefault("docs", docs) and (0, len(docs)))
    indexer.index_contest()
    texts = {d[0]: d[1] for d in got["docs"]}
    assert "참가 대상: 대학생" in texts["contest:51:overview:0"] and "시상: 총 300만 원" in texts["contest:51:overview:0"]
    assert "분야: 과학/공학/기술/IT" in texts["contest:51:overview:0"]
    assert "contest:52:criteria:0" in texts                                    # 읽어 둔 본문은 그대로 색인


def test_deadline_enrichment_alone_does_not_prefetch_every_open_contest(tmp_data, monkeypatch):
    """ENRICH_UNKNOWN_DEADLINE만 켜면 마감일이 빈 최근 공고만 읽는다(모집 중 공고 전부를 읽는 것은 CONTEST_PREFETCH_DETAIL)."""
    from src import config
    from src.rag import indexer
    from src.sources import sheets, web
    monkeypatch.setattr(config, "CONTEST_PREFETCH_DETAIL", False)
    monkeypatch.setattr(config, "ENRICH_UNKNOWN_DEADLINE", True)
    read = []
    monkeypatch.setattr(web, "contest_detail", lambda aid, url, **k: read.append(aid) or None)
    rows = [row("61", "모집 중 공고", date(2026, 12, 21), collected=datetime.now(KST)), row("62", "마감일 빈 최근 공고", None, collected=datetime.now(KST))]
    monkeypatch.setattr(sheets, "fetch_csv", lambda u: [])
    monkeypatch.setattr(sheets, "parse_contest_rows", lambda r: rows)
    monkeypatch.setattr(indexer, "upsert_changed", lambda n, docs: (0, len(docs)))
    indexer.index_contest()
    assert read == ["62"]


@pytest.fixture
def seeded_many(tmp_data, monkeypatch):
    """새로 올라온 공고가 LIST_MAX보다 많고, 같은 대회가 공고 두 개로 들어 있는 색인."""
    from src import config
    monkeypatch.setattr(config, "CHROMA_DIR", tmp_data / "chroma")
    monkeypatch.setattr(store, "HASH_FILE", tmp_data / "cache" / "index_hash.json")
    monkeypatch.setattr(store, "embeddings", lambda: DeterministicFakeEmbedding(size=32))
    store.get_store.cache_clear()
    rows = [row(str(i), f"AI 공모전 주제{chr(0xAC00 + i * 100)}", date(2026, 12, i + 1),
                collected=datetime(2026, 11, 18, 12, i, tzinfo=KST)) for i in range(1, 13)]
    rows += [row("90", "AI Co-Scientist Challenge Korea 2027 대회", date(2027, 1, 7)),
             row("91", "AI Co-Scientist Challenge Korea 2027 (AI 연구동료 경진대회)", date(2027, 1, 7))]
    store.upsert_changed("contest", [d for r in rows for d in contest_docs(r, None)])
    yield
    store.get_store.cache_clear()


def test_new_list_says_how_many_and_same_contest_shows_once(seeded_many):
    text, last = flow.answer("이번 주에 새로 올라온 공모전은?", TODAY)
    assert "새로 올라온 공모전 13건 중 10건" in text.split("\n")[0] and "외 3건이 더 있습니다" in text      # 14건 중 같은 대회 1건은 하나로
    text, last = flow.answer("모집 중인 공모전 알려줘", TODAY)
    assert sum("Co-Scientist" in x["title"] for x in last) <= 1
    text, last = flow.answer("Co-Scientist 공모전", TODAY)
    assert sum("Co-Scientist" in x["title"] for x in last) == 1
