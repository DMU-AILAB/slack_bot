"""Apps Script의 TEST_MODE가 운영 데이터를 건드리지 않는지 Node 하네스(모의 Apps Script 전역)로 검증한다."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node가 필요합니다")
HARNESS = Path(__file__).parent / "appscript" / "harness.js"


@pytest.fixture(scope="module")
def r():
    p = subprocess.run(["node", str(HARNESS)], capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def hooks(x):
    return {p["url"] for p in x["posts"]}


# ---------------------------------------------------------------- 공모전
def test_contest_normal_mode_unchanged(r):
    x = r["contest_normal"]
    assert hooks(x) == {"https://hooks.test/PROD"} and len(x["posts"]) == 3      # 1, 2, 4번 (TRAIN·그림책은 키워드 없음/단어 경계로 제외)
    assert len(x["appended"]) == 3 and "sentIdsArray" in x["propSets"]
    by_title = {row[1]: row for row in x["appended"]}
    assert by_title["의료 AI 해커톤"][4] == "2026-11-30"          # API의 recruitCloseAt(ms) → KST 날짜
    assert by_title["데이터 경진대회 (~12/31)"][4] == "2026-12-31"  # API 필드가 없으면 제목의 (~12/31)로 보완
    assert by_title["의료 AI 해커톤"][5] == "서울대병원"              # F열: 주최(organizationName)
    assert by_title["LangChain Personal Agent Hackathon"][4] == "2026-12-21"   # 확장한 키워드(Agent, Hackathon)
    first = next(p["text"] for p in x["posts"] if "의료" in p["text"])
    assert "마감 11/30(월)" in first and "(D-9)" in first.splitlines()[0] and "주최 서울대병원" in first   # 디데이는 제목 줄, 마감·주최는 아래


def test_contest_syncs_deadline_extension_without_resending(r):
    x = r["contest_sync"]
    assert [1, 5, "2026-11-30"] not in x["setValues"] and [2, 5, "2026-11-30"] in x["setValues"]   # 마감 연장 반영
    assert [2, 6, "서울대병원"] in x["setValues"] and [1, 6, "주최"] in x["setValues"]               # 주최·헤더 보충
    assert all("의료" not in p["text"] for p in x["posts"])                                          # 이미 보낸 공고는 다시 보내지 않음


def test_contest_failure_alert_after_two_consecutive_fails(r):
    one, two, slack = r["contest_fail_first"], r["contest_fail_second"], r["contest_fail_slack_alert"]
    assert "failCount" in one["propSets"] and one["mails"] == [] and one["posts"] == []              # 1회 실패는 알리지 않음
    assert len(two["mails"]) == 1                                                                    # 2회 연속이면 메일
    assert [p["url"] for p in slack["posts"]] == ["https://hooks.test/ALERT"] and slack["mails"] == []   # 알림 웹훅이 있으면 슬랙
    assert "-failCount" in r["contest_fail_then_ok"]["propSets"]                                     # 성공하면 횟수 초기화
    t = r["contest_test_fail"]
    assert t["mails"] == [] and t["posts"] == [] and "failCount" not in t["propSets"]                # 테스트 모드는 기록·알림 없음


def test_contest_test_mode_isolated(r):
    x = r["contest_test"]
    assert hooks(x) == {"https://hooks.test/TEST"}                                  # 테스트 웹훅으로만
    assert x["posts"] and all("[TEST]" in p["text"] for p in x["posts"])
    assert x["appended"] == [] and x["propSets"] == []                              # 시트·기록 변경 없음
    assert len(x["posts"]) == 3                                                     # 이미 보낸 ID여도 다시 보냄(중복 무시)


def test_contest_test_mode_without_test_webhook_sends_nothing(r):
    x = r["contest_test_no_webhook"]
    assert x["posts"] == [] and any("SLACK_WEBHOOK_URL_TEST" in l for l in x["logs"])


# ---------------------------------------------------------------- 뉴스
def test_news_normal_vs_test(r):
    n, t = r["news_normal"], r["news_test"]
    assert hooks(n) == {"https://hooks.test/PROD"} and len(n["posts"]) == 5 and len(n["appended"]) == 5
    assert "sentArticleKeys" in n["propSets"]
    assert hooks(t) == {"https://hooks.test/TEST"} and len(t["posts"]) == 3        # 이미 보낸 기사여도 최신 3건
    assert all("[TEST]" in p["text"] for p in t["posts"]) and t["appended"] == [] and t["propSets"] == []


# ---------------------------------------------------------------- 코딩테스트
def test_coding_sends_three_platforms_in_one_message_on_weekdays(r):
    assert r["coding_sat_normal"]["posts"] == []                                    # 토요일은 보내지 않음
    for key in ("coding_tue_normal", "coding_old_trigger_name"):                    # 평일 하루 한 메시지(예전 트리거 이름으로 불려도 같음)
        n = r[key]
        assert hooks(n) == {"https://hooks.test/PROD"} and len(n["posts"]) == 1, key
        t = n["posts"][0]["text"]
        assert "오늘의 코딩테스트 문제" in t and "181937번" in t and "contestProbId=AV5def" in t and "acmicpc.net/problem/2438" in t, key
        assert "프로그래머스 [레벨 1]" in t and "SWEA [레벨 2]" in t and "백준 [새싹] 2438번 : 별 찍기 - 1" in t, key
        b = n["posts"][0]["blocks"]
        secs = [k for k in b if k["type"] == "section"]
        assert [k["text"]["text"].split("*")[1] for k in secs] == ["프로그래머스", "SWEA", "백준"], key
        assert all(k["accessory"]["text"]["text"] == "풀러 가기" for k in secs), key
        assert n["setValues"] == [[3, 6, "완료"], [3, 6, "완료"], [3, 6, "완료"]], key   # 세 탭 모두 보낸 행(3행)에 완료
        assert n["appended"] == [], key                                             # 행을 새로 붙이지 않는다
    blk = [k for k in r["coding_tue_normal"]["posts"][0]["blocks"] if k["type"] == "section"][2]["text"]["text"]
    assert "분류: 구현 · 맞힌 사람 214,946명" in blk


def test_coding_baekjoon_goes_through_the_tab_in_order(r):
    b = r["coding_boj_bronze"]                                                      # 새싹을 다 보냈으면 다음 행(브론즈 5)
    assert "백준 [브론즈 5] 1271번 : 엄청난 부자2" in b["posts"][0]["text"] and [4, 6, "완료"] in b["setValues"]


def test_coding_baekjoon_exhausted_still_sends_other_two(r):
    x = r["coding_boj_done"]
    t = x["posts"][0]["text"]
    assert "181937번" in t and "AV5def" in t and "acmicpc" not in t and "백준: 오늘은 보낼 문제가 없습니다." in t
    e = r["coding_all_empty"]                                                       # 셋 다 없으면 시트에 추가하라는 안내만
    assert len(e["posts"]) == 1 and "보낼 코딩 문제가 없습니다" in e["posts"][0]["text"] and e["setValues"] == []


def test_coding_test_mode_sends_without_marking(r):
    t = r["coding_test_mode"]                                                       # 토요일이어도 테스트는 보냄
    assert hooks(t) == {"https://hooks.test/TEST"} and len(t["posts"]) == 1 and t["setValues"] == [] and t["appended"] == []
    assert "[TEST]" in t["posts"][0]["text"]
    p = r["coding_boj_probe"]                                                       # testBaekjoon: 로그만, 전송·시트 변경 없음
    assert p["posts"] == [] and p["rangeSets"] == [] and any("다음 백준 문제: 2438번 별 찍기 - 1 [새싹] (3행)" in l for l in p["logs"])


def test_start_coding_notices_replaces_old_trigger(r):
    x = r["coding_start"]
    assert x["deleted"] == ["sendDailyProgrammers/CLOCK"]                           # 다른 함수의 트리거는 그대로
    assert [(c["fn"], c["every"], c["hour"]) for c in x["created"]] == [("sendCodingProblem", 1, 9)]


# ---------------------------------------------------------------- 편집기에서 고르는 test… 함수
def test_test_functions_enable_test_mode_without_property(r):
    for key in ("contest_wrapper", "news_wrapper", "coding_wrapper_sat"):
        x = r[key]
        assert x["posts"], key
        assert hooks(x) == {"https://hooks.test/TEST"}, key                        # 운영 웹훅으로는 가지 않음
        assert x["appended"] == [] and x["setValues"] == [] and x["propSets"] == [], key   # 운영 데이터 변경 없음
        assert all("[TEST]" in p["text"] for p in x["posts"]), key


def test_test_function_missing_test_webhook_sends_nothing(r):
    # 운영 웹훅만 있고 테스트 웹훅이 없으면 운영 채널로 새어 나가지 않는다(coding_after_wrapper는 테스트 웹훅 없음)
    x = r["coding_after_wrapper_tue_normal"]
    assert x["posts"] == [] and any("SLACK_WEBHOOK_URL_TEST" in l for l in x["logs"])


# ---------------------------------------------------------------- 뉴스 트리거 설정 함수
def test_setup_news_triggers_replaces_only_own_clock_triggers(r):
    x = r["news_setup_triggers"]
    assert sorted(x["deleted"]) == ["fetchAITimesAndSendToSlack/CLOCK", "sendAiTimesNews/CLOCK"]     # 다른 함수·다른 유형은 그대로
    assert x["created"] == [{"fn": "collectNews", "hours": 1}]                                       # 매시간 트리거 하나(봇은 시트만 읽으므로 자주 모은다)
    assert any("1개 생성" in l for l in x["logs"])


def test_trigger_count_never_exceeds_the_apps_script_limit(r):
    """운영에서 7요일×3시각=21개를 만들다 '스크립트에 트리거가 너무 많습니다'로 실패했다. 어떤 시작 경로든 한도(20개) 안이어야 한다."""
    for key in ("news_setup_triggers", "news_start", "news_auto_triggers_first"):
        x = r[key]
        assert len(x["created"]) <= 20 and not any("너무 많" in l for l in x["logs"]), key


def test_news_overflow_posts_newest_ten_and_records_rest_in_sheet(r):
    x = r["news_overflow"]
    posted = [p["text"] for p in x["posts"]]
    assert len(posted) == 10 and hooks(x) == {"https://hooks.test/PROD"}
    assert all(any(f"기사 {i}>" in t for t in posted) for i in range(1, 11))          # 최신 10건(기사 1~10)
    assert not any(f"기사 {i}>" in t for t in posted for i in (11, 12, 13, 14))          # 나머지는 슬랙에 없음
    titles = [row[1] for row in x["appended"]]
    assert len(titles) == 14 and set(titles) == {f"기사 {i}" for i in range(1, 15)}     # 시트에는 14건 모두
    assert titles[:4] == ["기사 14", "기사 13", "기사 12", "기사 11"]                    # 시트에만 기록한 것이 먼저(오래된 순)
    assert any("슬랙 10건, 시트에만 기록 4건" in l for l in x["logs"])


def test_news_overflow_not_reposted_next_run(r):
    x = r["news_overflow_second_run"]                                                   # 14건 모두 이미 기록된 상태
    assert x["posts"] == [] and x["appended"] == [] and any("새 기사 없음" in l for l in x["logs"])


def test_news_rows_have_collected_time_title_link_and_summary(r):
    for key in ("news_normal", "news_overflow"):
        assert r[key]["appended"] and all(len(row) == 5 for row in r[key]["appended"]), key   # 수집시간, 제목, 주소, 요약(RSS 설명), 발행시각
        assert all(row[3] and row[4] == "2026-11-21 12:00" for row in r[key]["appended"]), key   # 발행시각은 RSS pubDate를 한국 시각으로


def test_news_default_records_sheet_only_and_does_not_post_to_slack(r):
    """기본값(MAX_SLACK_POSTS=0): 슬랙에는 올리지 않고 시트에만 기록. 채널에는 봇이 정리해서 올린다."""
    x = r["news_default"]
    assert x["posts"] == []
    assert len(x["appended"]) == 14 and all(len(row) == 5 for row in x["appended"])
    assert "sentArticleKeys" in x["propSets"]                                            # 다음 실행에서 중복 기록 방지
    assert any("슬랙 0건, 시트에만 기록 14건" in l for l in x["logs"])


def test_news_run_auto_refreshes_triggers_once_after_new_code(r):
    first, again, test = r["news_auto_triggers_first"], r["news_auto_triggers_again"], r["news_auto_triggers_test_mode"]
    assert len(first["created"]) == 1 and first["deleted"] == ["sendAiTimesNews/CLOCK"]      # 자기 트리거만 교체, 다른 함수는 그대로
    assert "TRIGGERS_VERSION" in first["propSets"] and any("자동 갱신" in l for l in first["logs"])
    assert again["created"] == [] and again["deleted"] == []                                    # 이미 최신이면 건드리지 않음
    assert test["created"] == [] and test["deleted"] == []                                      # 테스트 실행은 트리거를 바꾸지 않음


def test_empty_tab_made_by_hand_gets_the_full_header_before_articles(r):
    x = r["news_empty_geek_tab"]
    assert "GeekNews" in x["headers"] and any("빈 'GeekNews' 탭" in l for l in x["logs"])          # 빈 탭에 헤더 5칸을 적는다
    assert len(x["byTab"]["GeekNews"]) == 2 and x["byTab"]["GeekNews"][0][2].startswith("https://news.hada.io/topic?id=")


def test_paused_deploy_collects_and_posts_nothing_and_deletes_clock_triggers(r):
    x = r["news_paused"]
    assert x["posts"] == [] and x["appended"] == [] and x["created"] == [] and "TRIGGERS_VERSION" not in x["propSets"]     # 수집·게시·트리거 재생성 모두 없음
    assert sorted(x["deleted"]) == ["fetchAITimesAndSendToSlack/CLOCK", "sendAiTimesNews/CLOCK"]                         # 시간 트리거만 지움
    assert any("일시정지" in l for l in x["logs"])


def test_start_news_collection_installs_triggers_and_collects_once_unless_paused(r):
    x, p = r["news_start"], r["news_start_while_paused"]
    assert x["created"] == [{"fn": "collectNews", "hours": 1}] and x["deleted"] == ["sendAiTimesNews/CLOCK"]   # 옛 이름 트리거는 새 이름으로 교체
    assert "TRIGGERS_VERSION" in x["propSets"] and len(x["appended"]) >= 2                                                                    # 첫 수집까지 바로 실행
    assert p["created"] == [] and p["deleted"] == [] and p["appended"] == [] and any("시작하지 않습니다" in l for l in p["logs"])


def test_test_functions_still_work_while_paused_and_leave_production_alone(r):
    t, sh = r["news_paused_slack_test"], r["news_paused_sheet_test"]
    assert t["posts"] and all(p["url"].endswith("/TEST") for p in t["posts"]) and t["appended"] == [] and t["deleted"] == [] and t["created"] == []   # 테스트 웹훅으로만
    assert sh["posts"] == [] and sh["deleted"] == [] and sh["created"] == [] and sh["appended"]                                                      # 시트 시험은 기록하되 슬랙·트리거는 그대로
    assert set(sh["byTab"]) <= {"테스트_인공지능신문", "테스트_AI TIMES", "테스트_GeekNews"} and set(sh["byTab"])                                         # 운영 탭에는 쓰지 않음


def test_deploy_script_can_ship_the_news_script_paused_without_touching_the_source():
    import subprocess, tempfile, shutil
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "app_script"
    src = (root / "news_aitimes_rss.gs").read_text(encoding="utf-8")
    assert "var PAUSED_ = false;" in src                                                       # 저장소 원본은 항상 정상 동작 상태
    tmp = Path(tempfile.mkdtemp())
    try:
        shutil.copytree(root, tmp / "app_script", ignore=shutil.ignore_patterns("node_modules"))
        d = tmp / "app_script"
        (d / "projects" / "news").mkdir(parents=True, exist_ok=True)
        (d / "projects" / "news" / ".clasp.json").write_text("{}", encoding="utf-8")
        subprocess.run(["bash", "deploy.sh", "news"], cwd=d, env={"PATH": "/usr/bin:/bin", "DRY": "1", "PAUSED": "1"}, check=True, capture_output=True)
        assert "var PAUSED_ = true;" in (d / "projects" / "news" / "news_aitimes_rss.gs").read_text(encoding="utf-8")
        assert "var PAUSED_ = false;" in (d / "news_aitimes_rss.gs").read_text(encoding="utf-8")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- 한 스프레드시트의 매체별 탭
def test_each_source_goes_to_its_own_tab_with_header_and_five_columns(r):
    x = r["news_both_sites"]
    assert set(x["byTab"]) == {"전송기록", "인공지능신문", "GeekNews"}                         # AI TIMES는 예전 탭 이름('전송기록')이 남아 있으면 그 탭을 쓴다
    assert x["insertedSheets"] == ["인공지능신문", "GeekNews"] and x["headers"] == ["인공지능신문", "GeekNews"]   # 없는 탭만 만들고 헤더를 적는다
    assert all("aitimes.com" in row[2] for row in x["byTab"]["전송기록"]) and len(x["byTab"]["전송기록"]) == 3
    assert all("aitimes.kr" in row[2] for row in x["byTab"]["인공지능신문"]) and len(x["byTab"]["인공지능신문"]) == 3
    assert all("news.hada.io" in row[2] for row in x["byTab"]["GeekNews"]) and len(x["byTab"]["GeekNews"]) == 3
    assert all(len(row) == 5 for row in x["appended"])
    assert x["posts"] == [] and not any("SLACK_WEBHOOK_URL" in l for l in x["logs"])         # 시트에만 기록할 때는 웹훅이 필요 없다


def test_geeknews_newest_last_and_published_time_formatted(r):
    geek = r["geek_first"]["byTab"]["GeekNews"]
    assert [row[2] for row in geek] == [f"https://news.hada.io/topic?id={i}" for i in (38003, 38002, 38001)]   # 오래된 글부터
    assert geek[0][1] == "GeekNews 글 38003 & 테스트"                                        # CDATA·엔티티 처리
    assert geek[0][3] == "AI 에이전트로 일하는 방식이 바뀜 두 번째 항목 38003" and "utm" not in geek[0][2]
    assert geek[0][4] == "2026-12-01 15:33"                                                  # 발행시각(ISO)을 한국 시각 'yyyy-MM-dd HH:mm'으로
    assert any("GeekNews 새 글 3건" in l for l in r["geek_first"]["logs"]) and r["geek_first"]["posts"] == []   # 슬랙에는 올리지 않음


def test_geeknews_skips_links_already_in_its_tab(r):
    x = r["geek_existing"]
    assert [row[2] for row in x["byTab"]["GeekNews"]] == ["https://news.hada.io/topic?id=38003"]      # byTab은 이번에 새로 쓴 행만 and x["insertedSheets"] == ["인공지능신문"]


def test_single_site_property_skips_geeknews_and_test_mode_writes_nothing_and_failure_does_not_stop_others(r):
    assert "GeekNews" not in r["geek_only_site"]["byTab"]                                    # AITIMES_SITE로 한 사이트만 돌릴 때는 GeekNews도 건너뜀
    t = r["geek_test_mode"]
    assert t["appended"] == [] and t["insertedSheets"] == [] and t["propSets"] == [] and len(t["posts"]) == 2   # 테스트 모드는 시트·탭·기록을 바꾸지 않음
    f = r["geek_rss_fails"]
    assert "GeekNews" not in f["byTab"] and any("GeekNews RSS 실패" in l for l in f["logs"])
    assert len(f["byTab"]["인공지능신문"]) == 2                                              # 인공지능신문 기록은 그대로


def test_same_article_numbers_in_two_sources_do_not_collide_and_dedupe_is_per_tab(r):
    ex = r["news_both_sites_existing"]                                                       # 인공지능신문 탭에 101만 있다
    kr = {row[2] for row in ex["byTab"]["인공지능신문"]}
    assert "https://www.aitimes.kr/news/articleView.html?idxno=101" not in kr and len(kr) == 2   # 101은 건너뜀(102·103만 새로 기록)
    assert "https://www.aitimes.com/news/articleView.html?idxno=101" in {row[2] for row in ex["byTab"]["전송기록"]}   # 번호가 같아도 AI TIMES 탭의 101은 기록


def test_one_site_failing_does_not_stop_the_other(r):
    x = r["news_kr_down"]
    assert [row[2] for row in x["appended"]] == ["https://www.aitimes.com/news/articleView.html?idxno=102", "https://www.aitimes.com/news/articleView.html?idxno=101"]
    assert any("모든 RSS 경로가 실패" in l for l in x["logs"])


def test_sheet_test_function_writes_only_prefixed_tabs_and_changes_nothing_else(r):
    x = r["news_tab_test"]
    assert set(x["byTab"]) == {"테스트_인공지능신문", "테스트_AI TIMES", "테스트_GeekNews"}      # 운영 탭('전송기록')은 건드리지 않는다
    assert set(x["insertedSheets"]) == set(x["byTab"]) and set(x["headers"]) == set(x["byTab"])
    assert len(x["byTab"]["테스트_인공지능신문"]) == 3                                          # 운영 속성의 중복 방지 기록(kr101)과 무관하게 3건 모두 기록
    assert x["posts"] == [] and x["propSets"] == [] and x["created"] == [] and x["deleted"] == []   # 슬랙·속성·트리거는 그대로
    assert any("시트 테스트" in l for l in x["logs"]) and any("운영 탭은 그대로" in l for l in x["logs"])


def test_sheet_test_function_adds_only_new_articles_when_run_again(r):
    x = r["news_tab_test_again"]
    assert [row[2] for row in x["byTab"]["테스트_인공지능신문"]] == ["https://www.aitimes.kr/news/articleView.html?idxno=104"]   # 탭에 없는 새 기사만
    assert x["posts"] == [] and x["propSets"] == []


def test_contest_saves_detail_columns_and_new_layout(r):
    """새 공고마다 상세 페이지를 읽어 시트 G~M열(대상·시상 규모·혜택·분야·주최 유형·접수 링크·등록일)과 시작일을 채우고,
    메시지는 제목/마감/대상/시상/주최 한 줄씩. 마감이 임박한 공고도 그대로 보낸다(표시만 'D-N 마감 임박')."""
    x = r["contest_detail"]
    assert x["headerRow"]["시트1"][6:] == ["참가 대상", "시상 규모(만원)", "혜택", "분야", "주최 유형", "접수 링크", "등록일"]
    rows = {row[2][-1]: row for row in x["appended"]}
    assert set(rows) == {"4", "6"} and all(len(row) == 13 for row in rows.values())
    assert rows["4"][3:] == ["2026-12-07", "2026-12-21", "인공지능팩토리", "대상 제한 없음", 100, "인턴/정규직채용, 기술 세미나 발표",
                             "과학/공학/기술/IT", "중소기업", "https://aifactory.space/c/1", "2026-12-04 16:28"]
    assert len(x["posts"]) == 2
    soon = next(p["text"] for p in x["posts"] if p["text"].startswith("AI 마감 임박 대회"))
    assert "(D-1 마감 임박)" in soon.splitlines()[0]
    post = next(p for p in x["posts"] if p["text"].startswith("LangChain"))
    t = post["text"]
    assert t.splitlines()[:5] == ["LangChain Agent Hackathon (D-30)", "마감 12/21(월)", "대상 누구나",
                                  "시상 총 100만 원 · 인턴/정규직채용, 기술 세미나 발표", "주최 인공지능팩토리"]
    b = post["blocks"]
    assert b[0]["text"]["text"] == "*LangChain Agent Hackathon*  `D-30`"                       # 제목 옆 디데이
    assert [k["type"] for k in b] == ["section", "image", "section", "section", "actions"]   # 제목 → 포스터(크게) → 정보 두 줄(줄마다 섹션) → 버튼
    assert [[f["text"].split("\n")[0] for f in k["fields"]] for k in b[2:4]] == [["*마감*", "*대상*"], ["*시상*", "*주최*"]]


def test_contest_backfill_fills_existing_rows(r):
    x = r["contest_backfill"]
    assert x["setValues"] == [[2, 4, "2026-12-07"]]                    # 빈 시작일
    assert x["rangeSets"] == [[2, 7, [["대상 제한 없음", 100, "인턴/정규직채용, 기술 세미나 발표", "과학/공학/기술/IT", "중소기업",
                                     "https://aifactory.space/c/1", "2026-12-04 16:28"]]]]   # 지워진 공고(99)는 건너뜀
    assert x["setValues"] == [[2, 4, "2026-12-07"]]                    # 마감일이 이미 있으면 그대로
    y = r["contest_backfill_no_end"]
    assert y["setValues"] == [[2, 4, "2026-12-07"], [2, 5, "2026-12-21"]]   # 빈 마감일도 상세 페이지 값으로


def test_contest_posts_as_bot_when_token_and_channel_set(r):
    """봇 토큰과 채널 ID가 있으면 chat.postMessage로 봇 계정 게시(버튼은 링크 두 개뿐)."""
    x = r["contest_bot"]
    assert {(p["url"], p["channel"], p["auth"], p["unfurl"]) for p in x["posts"]} == {("https://slack.com/api/chat.postMessage", "CPROD", "Bearer xoxb-test", False)}
    post = next(p for p in x["posts"] if p["text"].startswith("LangChain"))
    assert [b["text"]["text"] for b in post["blocks"][-1]["elements"]] == ["상세 내용 보기", "접수 페이지"]
    assert len(x["appended"]) == 2


def test_contest_bot_test_mode_and_fallbacks(r):
    t = r["contest_bot_test"]
    assert {p["channel"] for p in t["posts"]} == {"CTEST"} and t["appended"] == [] and t["propSets"] == []
    assert hooks(r["contest_bot_no_channel"]) == {"https://hooks.test/PROD"}                  # 채널 ID가 없으면 웹훅
    assert any("SLACK_CHANNEL_ID" in l for l in r["contest_bot_no_channel"]["logs"])
    f = r["contest_bot_fail"]                                                               # 봇 게시 실패(ok:false)는 기록하지 않아 다음에 재시도
    assert f["posts"] and f["appended"] == [] and any("not_in_channel" in l for l in f["logs"])


# ---------------------------------------------------------------- 봇 감시(watchdog.gs)
def test_watchdog_accepts_heartbeat_only_with_the_right_token(r):
    ok = r["wd_beat_ok"]
    assert ok["returned"] == {"ok": True}
    assert "lastBeat" in ok["propSets"] and "-problemSince" in ok["propSets"]          # 정상 신호는 이어지던 문제를 지운다
    for k in ("wd_beat_bad_token", "wd_beat_no_token_set"):                           # 토큰이 틀리거나 너무 짧으면 기록하지 않는다
        assert r[k]["returned"]["ok"] is False and r[k]["propSets"] == []
    claim = r["wd_beat_claims_token"]                                                 # 등록된 토큰이 없으면 첫 신호의 토큰을 등록
    assert claim["returned"] == {"ok": True} and claim["propSets"][:2] == ["HEARTBEAT_TOKEN", "lastBeat"]
    down = r["wd_beat_ollama_down"]
    assert "problemSince" in down["propSets"] and "lastBeat" in down["propSets"]


def test_watchdog_mails_when_heartbeat_stops_and_when_it_recovers(r):
    assert r["wd_never_beat"]["mails"] == [] and r["wd_fresh"]["mails"] == []           # 설치 전·정상이면 조용
    stale = r["wd_stale"]
    assert stale["mails"] == ["[슬랙 봇] 봇이 멈췄습니다"] and stale["mailTo"] == "me@test" and "alertedAt" in stale["propSets"]
    assert r["wd_stale_already_alerted"]["mails"] == []                                   # 같은 멈춤은 한 번만
    assert r["wd_stale_remind"]["mails"] == ["[슬랙 봇] (계속) 봇이 멈췄습니다"]            # 오래 이어지면 다시
    rec = r["wd_recovered"]
    assert rec["mails"] == ["[슬랙 봇] 다시 동작합니다"] and "-alertedAt" in rec["propSets"]


def test_watchdog_reported_problem_mails_only_after_it_lasts(r):
    assert r["wd_problem_short"]["mails"] == []                                           # 12시간 안쪽은 넘긴다
    assert r["wd_problem_long"]["mails"] == ["[슬랙 봇] 봇이 멈췄습니다"]
    assert any("Ollama" in l for l in r["wd_problem_long"]["logs"])


def test_watchdog_setup_replaces_only_its_trigger_and_leaves_token_alone(r):
    s = r["wd_setup"]
    assert s["propSets"] == [] and s["deleted"] == ["checkBot/CLOCK"]
    assert [(c["fn"], c["minutes"]) for c in s["created"]] == [("checkBot", 30)]
    assert r["wd_setup_keeps_token"]["propSets"] == []
    assert r["wd_test_mail"]["mails"] == ["[슬랙 봇] 감시 메일 시험"] and r["wd_test_mail"]["mailTo"] == "owner@test"


def test_contest_skips_posting_when_only_below_college_can_join(r):
    y = r["contest_youth_only"]
    assert not any("LangChain" in (p["text"] or "") for p in y["posts"])           # 청소년만: 채널에 보내지 않음
    assert not any("LangChain" in a[1] for a in y["appended"])                     # 시트에도 넣지 않는다
    assert any("대학생 참가 불가" in l for l in y["logs"]) and "sentIdsArray" in y["propSets"]   # ID만 기억(다음에 다시 읽지 않게)
    both = r["contest_youth_and_college"]
    assert any("LangChain" in (p["text"] or "") for p in both["posts"])            # 대학생이 함께 있으면 보냄


def test_other_feeds_each_get_their_own_tab_with_ai_filter(r):
    x = r["news_other_feeds"]
    assert [(row[1], row[2]) for row in x["byTab"]["AI매터스"]] == [("주식 시장 동향", "https://aimatters.co.kr/news-report/64888/")]   # AI 전문지는 모두, 추적 쿼리는 뗀다
    dn = x["byTab"]["데이터넷"]
    assert [(row[1], row[2]) for row in dn] == [("AI 반도체 신제품 출시", "https://www.datanet.co.kr/news/articleView.html?idxno=2")]  # 1번은 이미 있음, 3번은 AI 아님
    assert dn[0][3:] == ["엔비디아가 발표", "2026-12-08 10:00"] and len(dn[0]) == 5                       # 다른 탭과 같은 다섯 칸
    assert "AI매터스" in x["insertedSheets"] and "데이터넷" not in x["insertedSheets"]                    # 없는 탭만 새로 만든다
    assert "테크42" not in x["byTab"] and "테크42" not in x["insertedSheets"]          # 새 기사가 없으면 탭도 만들지 않는다
    assert any("RSS 실패" in l for l in x["logs"])


# ---------------------------------------------------------------- 제어판 스위치(control.gs)
def test_control_sheet_switches_stop_scripts(r):
    off, on, emerg, bad = r["ctl_contest_off"], r["ctl_contest_on"], r["ctl_contest_emergency"], r["ctl_contest_unreadable"]
    assert off["posts"] == [] and off["appended"] == [] and any("contest_send" in l for l in off["logs"])
    assert len(on["posts"]) == 3                                             # 켜져 있으면 평소처럼
    assert emerg["posts"] == [] and any("비상정지" in l for l in emerg["logs"])   # 비상정지가 개별 스위치보다 우선
    assert bad["posts"] == [] and bad["appended"] == []                       # 제어판을 읽지 못하면 이번 실행은 건너뜀
    assert r["ctl_coding_off"]["posts"] == [] and r["ctl_coding_off"]["setValues"] == []
    assert r["ctl_coding_test_ignores_switch"]["posts"]                       # 시험 함수는 스위치와 무관하게 테스트 웹훅으로
    news = r["ctl_news_off"]
    assert news["appended"] == [] and news["posts"] == [] and news["created"] == [] and news["deleted"] == []


def test_deploy_injects_control_sheet_id_only_into_the_copy():
    import subprocess, tempfile, shutil
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "app_script"
    assert 'var CONTROL_SHEET_ID_ = "";' in (root / "control.gs").read_text(encoding="utf-8")      # 저장소 원본에는 ID가 없다
    tmp = Path(tempfile.mkdtemp())
    try:
        shutil.copytree(root, tmp / "app_script", ignore=shutil.ignore_patterns("node_modules"))
        d = tmp / "app_script"
        (d / "control_sheet_id").write_text("abc_DEF-123\n", encoding="utf-8")
        (d / "projects" / "contest").mkdir(parents=True, exist_ok=True)
        (d / "projects" / "contest" / ".clasp.json").write_text("{}", encoding="utf-8")
        subprocess.run(["bash", "deploy.sh", "contest"], cwd=d, env={"PATH": "/usr/bin:/bin", "DRY": "1"}, check=True, capture_output=True)
        assert 'var CONTROL_SHEET_ID_ = "abc_DEF-123";' in (d / "projects" / "contest" / "control.gs").read_text(encoding="utf-8")
        assert 'var CONTROL_SHEET_ID_ = "";' in (d / "control.gs").read_text(encoding="utf-8")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
