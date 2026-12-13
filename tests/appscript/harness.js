// Apps Script 전역(UrlFetchApp 등)을 모의해 .gs 파일의 TEST_MODE 동작을 Node에서 검증한다.
// 사용: node harness.js  → 시나리오별 결과를 JSON으로 출력
const fs = require("fs"), path = require("path"), vm = require("vm");
const SRC = path.resolve(__dirname, "../../app_script");
const RealDate = Date;

function fmt(date, f) {
  const d = new RealDate(date.getTime() + 9 * 3600e3), p = (n, w = 2) => String(n).padStart(w, "0");
  const dow = d.getUTCDay() === 0 ? 7 : d.getUTCDay();
  return f.replace(/yyyy/g, d.getUTCFullYear()).replace(/yy/g, p(d.getUTCFullYear() % 100)).replace(/MM/g, p(d.getUTCMonth() + 1))
    .replace(/dd/g, p(d.getUTCDate())).replace(/HH/g, p(d.getUTCHours())).replace(/mm/g, p(d.getUTCMinutes()))
    .replace(/\bM\b/g, d.getUTCMonth() + 1).replace(/\bu\b/g, dow);
}

const mkRss = (n, base = 100, pre = "기사", host = "www.aitimes.kr") => `<rss><channel>${Array.from({ length: n }, (_, k) => k + 1).map(i => `<item><title><![CDATA[${pre} ${i}]]></title><link>https://${host}/news/articleView.html?idxno=${base + i}</link><description><![CDATA[요약 ${i}]]></description><pubDate>Sat, 21 Nov 2026 12:00:00 +0900</pubDate></item>`).join("")}</channel></rss>`;
const RSS = mkRss(5);
// GeekNews Atom 피드(실제 피드와 같은 구조: CDATA 제목, utm이 붙은 링크, published, 속성이 있는 content)
const mkAtom = ids => `<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">${ids.map(i => `<entry>
 <title><![CDATA[GeekNews 글 ${i} &amp; 테스트]]></title>
 <link rel='alternate' type='text/html' href='https://news.hada.io/topic?id=${i}&amp;utm_source=geeknews&amp;utm_medium=rss' />
 <id>https://news.hada.io/topic?id=${i}</id>
 <updated>2026-12-01T15:32:50+09:00</updated><published>2026-12-01T15:3${i % 10}:50+09:00</published>
 <author><name>neo</name></author>
 <content type='html' xml:lang='ko'><![CDATA[<div><ul><li><strong>AI 에이전트</strong>로 일하는 방식이 바뀜</li><li>두 번째 항목 ${i}</li></ul></div>]]></content>
</entry>`).join("")}</feed>`;
const LK = JSON.stringify({ data: { activities: { nodes: [
  { id: "1", title: "의료 AI 해커톤", recruitCloseAt: 1796050799999, organizationName: "서울대병원", thumbnailImage: { url: "http://p/1.png" } },
  { id: "2", title: "데이터 경진대회 (~12/31)" },
  { id: "3", title: "TRAIN 철도 대회" },
  { id: "4", title: "LangChain Personal Agent Hackathon", recruitCloseAt: 1797865199999, organizationName: "인공지능팩토리" },
  { id: "5", title: "그림책 공모전", recruitCloseAt: 1797865199999 } ] } } });

function run({ emptyTabs, file, extra = "", fn, props = {}, now = "2026-11-21T03:00:00Z", rows = [], tabRows = {}, sheetName, triggers = [], rssCount = 5, comCount = 0, comBase = 100, geekIds = [38001, 38002, 38003], geekStatus = 200, lk = LK, mail = [], details = {}, botOk = true, other = () => null, control = null }) {
  const out = { posts: [], appended: [], byTab: {}, headers: [], setValues: [], propSets: [], logs: [], deleted: [], created: [], insertedSheets: [], mails: [], headerRow: {}, rangeSets: [] };
  const store = { ...props };
  // 스프레드시트의 탭들: sheetName(있으면)에 rows가 들어 있고, tabRows로 다른 기존 탭을 줄 수 있다. 없는 탭은 insertSheet로 만들어진다.
  const tabsData = { ...(sheetName ? { [sheetName]: rows } : {}), ...tabRows };
  const sheets = {};
  const mkSheet = name => (sheets[name] = sheets[name] || (() => { const data = (tabsData[name] = tabsData[name] || []); return {
    appendRow: r => { if (r[0] === "수집시간") out.headers.push(name); else { out.appended.push(r); (out.byTab[name] = out.byTab[name] || []).push(r); data.push(r); } },
    getLastRow: () => (data.length === 0 && (emptyTabs || []).includes(name) ? 0 : data.length + 1),
    // 1행은 머리글(헤더 행은 data에 넣지 않고 따로 둔다), 2행부터 data
    getRange: (r, c, nr, nc) => ({
      getValues: () => (r === 1 ? [(out.headerRow[name] || []).slice(c - 1, c - 1 + (nc || 99))] : data.map(x => x.slice(c - 1, c - 1 + (nc || x.length)))),
      setValues: vs => { if (r === 1) out.headerRow[name] = vs[0]; else out.rangeSets.push([r, c, vs]); },
      getValue: () => "", setValue: v => out.setValues.push([r, c, v]) }) }; })());
  const defaultSheet = mkSheet(sheetName || "default");
  const FakeDate = class extends RealDate { constructor(...a) { a.length ? super(...a) : super(now); } static now() { return new RealDate(now).getTime(); } };
  const ctx = vm.createContext({
    Date: FakeDate, JSON, Math, console, Array, Object, String, Number, RegExp, parseInt, parseFloat, isNaN, encodeURIComponent,
    Logger: { log: m => out.logs.push(String(m)) },
    Utilities: { sleep() {}, formatDate: (d, tz, f) => fmt(d, f), getUuid: () => "uuid-1" },
    ContentService: { MimeType: { JSON: "json" }, createTextOutput: s => ({ text: s, setMimeType() { return this; } }) },
    ScriptApp: {
      EventType: { CLOCK: "CLOCK", ON_OPEN: "ON_OPEN" },
      WeekDay: { MONDAY: "MON", TUESDAY: "TUE", WEDNESDAY: "WED", THURSDAY: "THU", FRIDAY: "FRI", SATURDAY: "SAT", SUNDAY: "SUN" },
      getProjectTriggers: () => triggers.map(t => ({ getHandlerFunction: () => t.fn, getEventType: () => t.type, _t: t })),
      deleteTrigger: t => out.deleted.push(t._t.fn + "/" + t._t.type),
      newTrigger: fn => { const rec = { fn }; const b = {
        timeBased: () => b, everyHours: n => { rec.hours = n; return b; }, everyDays: n => { rec.every = n; return b; }, everyMinutes: n => { rec.minutes = n; return b; }, onWeekDay: d => { rec.day = d; return b; }, atHour: h => { rec.hour = h; return b; }, nearMinute: m => { rec.near = m; return b; },
        create: () => {
          // 실제 Apps Script 한도: 사용자·스크립트당 트리거 20개. 넘으면 예외(운영에서 '스크립트에 트리거가 너무 많습니다'로 실패한 적 있음)
          if (triggers.length - out.deleted.length + out.created.length >= 20) throw new Error("스크립트에 트리거가 너무 많습니다.");
          out.created.push(rec); return {}; } }; return b; } },
    PropertiesService: { getScriptProperties: () => ({
      getProperty: k => (k in store ? store[k] : null), setProperty: (k, v) => { store[k] = v; out.propSets.push(k); }, deleteProperty: k => { delete store[k]; out.propSets.push("-" + k); } }) },
    MailApp: { sendEmail: (to, subj, body) => { out.mails.push(subj); out.mailTo = to; } }, Session: { getEffectiveUser: () => ({ getEmail: () => "owner@test" }) },
    // 제어판(control.gs): control이 'throw'면 열기 실패, 행 배열이면 '제어' 탭 내용(머리글 포함)
    SpreadsheetApp: { openById: id => { if (control === "throw") throw new Error("권한 없음");
        return { getSheetByName: n => (n === "제어" ? { getDataRange: () => ({ getValues: () => control }) } : null) }; },
      getActiveSpreadsheet: () => ({
      getSheetByName: n => (n in tabsData ? mkSheet(n) : (!sheetName ? defaultSheet : null)),
      insertSheet: n => { out.insertedSheets.push(n); return mkSheet(n); }, getActiveSheet: () => defaultSheet }) },
    UrlFetchApp: { fetch: (url, o) => {
      if (/^https:\/\/hooks\.test\//.test(url)) { out.posts.push({ url, text: JSON.parse(o.payload).text, blocks: JSON.parse(o.payload).blocks }); return { getResponseCode: () => 200 }; }
      if (url === "https://slack.com/api/chat.postMessage") { const b = JSON.parse(o.payload);
        out.posts.push({ url, channel: b.channel, auth: o.headers.Authorization, text: b.text, blocks: b.blocks, unfurl: b.unfurl_links });
        return { getResponseCode: () => 200, getContentText: () => JSON.stringify(botOk ? { ok: true } : { ok: false, error: "not_in_channel" }) }; }
      if (/api\.linkareer\.com/.test(url)) return { getResponseCode: () => 200, getContentText: () => lk };
      if (/aipostkorea|aimatters|digitaltoday|datanet|itdaily|it\.chosun|byline\.network|tech42/.test(url)) {
        const x = other(url); return { getResponseCode: () => (x ? 200 : 404), getContentText: () => x || "" }; }
      if (/news\.hada\.io\/rss/.test(url)) return { getResponseCode: () => geekStatus, getContentText: () => mkAtom(geekIds) };
      if (/aitimes\.com\/rss\//.test(url)) return { getResponseCode: () => 200, getContentText: () => mkRss(comCount, comBase, "AT기사", "www.aitimes.com") };
      if (/aitimes\.kr\/rss\//.test(url)) return { getResponseCode: () => 200, getContentText: () => (rssCount === 5 ? RSS : mkRss(rssCount)) };
      const act = (url.match(/linkareer\.com\/activity\/(\d+)$/) || [])[1];
      if (act && details[act]) return { getResponseCode: () => 200, getContentText: () => details[act] };
      return { getResponseCode: () => 200, getContentText: () => '<meta property="og:image" content="http://img/x.jpg">' };
    } } });
  if (file !== "watchdog.gs") vm.runInContext(fs.readFileSync(path.join(SRC, "control.gs"), "utf8"), ctx);   // deploy.sh가 함께 올리는 제어판 스위치
  vm.runInContext(fs.readFileSync(path.join(SRC, file), "utf8") + "\n" + extra, ctx);
  try { const ret = vm.runInContext(fn + "()", ctx); if (ret && ret.text) out.returned = JSON.parse(ret.text); } catch (e) { out.logs.push("THROW " + e.message); }
  return out;
}

// 링커리어 상세 페이지(__NEXT_DATA__의 Apollo 상태): 대상·시상 규모(만원)·혜택·분야·주최 유형·접수 링크·등록 시각
const detailHtml = (id, a) => `<html><script id="__NEXT_DATA__" type="application/json">${JSON.stringify({ props: { pageProps: { __APOLLO_STATE__: {
  [`Activity:${id}`]: { id, recruitStartAt: 1796569200000, createdAt: 1796369291000, organizationType: "중소기업", applyDetail: "https://aifactory.space/c/1",
    targets: [{ __ref: "ActivityTarget:4" }], benefits: [{ __ref: "Benefit:17" }, { __ref: "Benefit:13" }], interests: [{ __ref: "Interest:13" }],
    integers: [{ __ref: "ActivityInteger:9" }], additionalBenefit: "기술 세미나 발표", ...a },
  "ActivityTarget:4": { name: "대상 제한 없음" }, "ActivityTarget:1": { name: "청소년" }, "ActivityTarget:2": { name: "대학생" }, "Benefit:17": { name: "기타" }, "Benefit:13": { name: "인턴/정규직채용" }, "Interest:13": { name: "과학/공학/기술/IT" },
  "ActivityInteger:9": { integer: "100", type: { __ref: "ActivityIntegerType:1" } }, "ActivityIntegerType:1": { name: "시상 규모", unit: "만원" } } } } })}</script></html>`;
const LK_DETAIL = JSON.stringify({ data: { activities: { nodes: [
  { id: "4", title: "[인공지능팩토리] LangChain Agent Hackathon (~12/21)", recruitCloseAt: 1797865199999, organizationName: "인공지능팩토리", thumbnailImage: { url: "http://p/4.png" } },
  { id: "6", title: "AI 마감 임박 대회", recruitCloseAt: RealDate.UTC(2026, 10, 22, 14, 59, 59, 999), organizationName: "어딘가" } ] } } });

const PROD = { SLACK_WEBHOOK_URL: "https://hooks.test/PROD" }, TEST = { TEST_MODE: "true", SLACK_WEBHOOK_URL_TEST: "https://hooks.test/TEST" };
const PRG = [["181936", "공배수", "Lv. 0", 55278, "89.00%", "완료"], ["181937", "다음 문제", "Lv. 1", 1000, 0.5, ""]];
const SW = [["6329", "연습", "D2", 1204, "70.21%", "완료", "AV5abc"], ["6330", "다음", "D3", 500, 0.4, "", "AV5def"]];
const SAT = "2026-11-21T03:00:00Z", TUE = "2026-11-17T03:00:00Z", MON = "2026-11-16T03:00:00Z";
// 백준 탭: 새싹 → 브론즈 → 실버 순으로 채워 둔 목록(A 번호 | B 제목 | C 티어 | D 태그 | E 맞힌 사람 | F 완료여부)
const BOJ = [["1000", "A+B", "sprout", "구현, 사칙연산, 수학", "370459", "완료"], ["2438", "별 찍기 - 1", "sprout", "구현", "214946", ""],
             ["1271", "엄청난 부자2", "B5", "수학, 사칙연산", "28018", ""]];
const BOJ_DONE = BOJ.map(r => r.slice(0, 5).concat("완료"));

function watchdogScenarios() {
  const NOW = "2026-11-21T03:00:00Z", T = new RealDate(NOW).getTime(), min = m => String(T - m * 60e3);
  const W = { file: "watchdog.gs", now: NOW };
  const post = body => `function ping_() { return doPost({ postData: { contents: ${JSON.stringify(JSON.stringify(body))} } }); }`;
  const TK = "t".repeat(32), TOK = { HEARTBEAT_TOKEN: TK }, H = h => String(T - h * 3600e3);
  return {
    wd_beat_ok: run({ ...W, props: { ...TOK, problemSince: min(30) }, extra: post({ token: TK, ollama: true, slack: true, model: "qwen3:1.7b" }), fn: "ping_" }),
    wd_beat_bad_token: run({ ...W, props: TOK, extra: post({ token: "wrong" }), fn: "ping_" }),
    wd_beat_no_token_set: run({ ...W, props: {}, extra: post({ token: "short" }), fn: "ping_" }),
    wd_beat_claims_token: run({ ...W, props: {}, extra: post({ token: TK, ollama: true, slack: true }), fn: "ping_" }),
    wd_beat_ollama_down: run({ ...W, props: TOK, extra: post({ token: TK, ollama: false, slack: true }), fn: "ping_" }),
    wd_never_beat: run({ ...W, props: TOK, fn: "checkBot" }),
    wd_fresh: run({ ...W, props: { ...TOK, lastBeat: H(11) }, fn: "checkBot" }),
    wd_stale: run({ ...W, props: { ...TOK, lastBeat: H(13), ALERT_EMAIL: "me@test" }, fn: "checkBot" }),
    wd_stale_already_alerted: run({ ...W, props: { ...TOK, lastBeat: H(20), alertedAt: H(7) }, fn: "checkBot" }),
    wd_stale_remind: run({ ...W, props: { ...TOK, lastBeat: H(40), alertedAt: H(25) }, fn: "checkBot" }),
    wd_problem_short: run({ ...W, props: { ...TOK, lastBeat: min(2), problemSince: H(3), lastProblem: "Ollama(모델 서버)에 연결할 수 없습니다" }, fn: "checkBot" }),
    wd_problem_long: run({ ...W, props: { ...TOK, lastBeat: min(2), problemSince: H(13), lastProblem: "Ollama(모델 서버)에 연결할 수 없습니다" }, fn: "checkBot" }),
    wd_recovered: run({ ...W, props: { ...TOK, lastBeat: min(3), alertedAt: min(40) }, fn: "checkBot" }),
    wd_setup: run({ ...W, props: {}, fn: "setupWatchdog", triggers: [{ fn: "checkBot", type: "CLOCK" }, { fn: "other", type: "CLOCK" }] }),
    wd_setup_keeps_token: run({ ...W, props: TOK, fn: "setupWatchdog" }),
    wd_test_mail: run({ ...W, props: {}, fn: "testWatchdogMail" }),
  };
}

const res = {
  ctl_contest_off: run({ file: "contest_linkareer.gs", fn: "fetchAndSendContestToSlack", props: { ...PROD, CONTROL_SHEET_ID: "ctl" }, sheetName: "시트1",
    control: [["키", "항목", "켜짐"], ["emergency_stop", "비상정지", false], ["contest_send", "공모전", false]] }),
  ctl_contest_on: run({ file: "contest_linkareer.gs", fn: "fetchAndSendContestToSlack", props: { ...PROD, CONTROL_SHEET_ID: "ctl" }, sheetName: "시트1",
    control: [["키", "항목", "켜짐"], ["emergency_stop", "비상정지", false], ["contest_send", "공모전", true]] }),
  ctl_contest_emergency: run({ file: "contest_linkareer.gs", fn: "fetchAndSendContestToSlack", props: { ...PROD, CONTROL_SHEET_ID: "ctl" }, sheetName: "시트1",
    control: [["키", "항목", "켜짐"], ["emergency_stop", "비상정지", true], ["contest_send", "공모전", true]] }),
  ctl_contest_unreadable: run({ file: "contest_linkareer.gs", fn: "fetchAndSendContestToSlack", props: { ...PROD, CONTROL_SHEET_ID: "ctl" }, sheetName: "시트1", control: "throw" }),
  ctl_coding_off: run({ file: "coding_notice.gs", fn: "sendCodingProblem", props: { ...PROD, CONTROL_SHEET_ID: "ctl" }, now: TUE, sheetName: "Programmers", rows: PRG, tabRows: { SWEA: SW, Baekjoon: BOJ },
    control: [["키", "항목", "켜짐"], ["emergency_stop", "비상정지", false], ["coding_send", "코딩", false]] }),
  ctl_coding_test_ignores_switch: run({ file: "coding_notice.gs", fn: "testSendCodingProblems", props: { ...PROD, ...TEST, CONTROL_SHEET_ID: "ctl" }, now: TUE, sheetName: "Programmers", rows: PRG, tabRows: { SWEA: SW, Baekjoon: BOJ },
    control: [["키", "항목", "켜짐"], ["emergency_stop", "비상정지", false], ["coding_send", "코딩", false]] }),
  ctl_news_off: run({ file: "news_aitimes_rss.gs", geekIds: [], fn: "collectNews", props: { ...PROD, CONTROL_SHEET_ID: "ctl" }, sheetName: "전송기록",
    control: [["키", "항목", "켜짐"], ["emergency_stop", "비상정지", false], ["news_collect", "뉴스", false]] }),
  contest_normal: run({ file: "contest_linkareer.gs", fn: "fetchAndSendContestToSlack", props: PROD, sheetName: "시트1" }),
  contest_test: run({ file: "contest_linkareer.gs", fn: "fetchAndSendContestToSlack", props: { ...PROD, ...TEST, sentIdsArray: '["1","2"]' }, sheetName: "시트1" }),
  contest_test_no_webhook: run({ file: "contest_linkareer.gs", fn: "fetchAndSendContestToSlack", props: { TEST_MODE: "true", ...PROD }, sheetName: "시트1" }),
  // 이미 기록된 공고의 마감 연장·주최 보충(재전송은 하지 않음), 연속 실패 알림
  contest_sync: run({ file: "contest_linkareer.gs", fn: "fetchAndSendContestToSlack", props: PROD, sheetName: "시트1",
    rows: [["2026-11-20 12:40", "의료 AI 해커톤", "https://linkareer.com/activity/1", "", "2026-11-25", ""]] }),
  contest_fail_first: run({ file: "contest_linkareer.gs", fn: "fetchAndSendContestToSlack", props: PROD, sheetName: "시트1", lk: JSON.stringify({ errors: [{ message: "PersistedQueryNotFound" }] }) }),
  contest_fail_second: run({ file: "contest_linkareer.gs", fn: "fetchAndSendContestToSlack", props: { ...PROD, failCount: "1" }, sheetName: "시트1", lk: JSON.stringify({ errors: [{ message: "x" }] }) }),
  contest_fail_slack_alert: run({ file: "contest_linkareer.gs", fn: "fetchAndSendContestToSlack", props: { ...PROD, failCount: "1", SLACK_WEBHOOK_URL_ALERT: "https://hooks.test/ALERT" }, sheetName: "시트1", lk: JSON.stringify({ errors: [{ message: "x" }] }) }),
  contest_fail_then_ok: run({ file: "contest_linkareer.gs", fn: "fetchAndSendContestToSlack", props: { ...PROD, failCount: "3" }, sheetName: "시트1" }),
  contest_test_fail: run({ file: "contest_linkareer.gs", fn: "fetchAndSendContestToSlack", props: { ...PROD, ...TEST, failCount: "1" }, sheetName: "시트1", lk: JSON.stringify({ errors: [{ message: "x" }] }) }),
  news_normal: run({ file: "news_aitimes_rss.gs", geekIds: [], extra: 'var MAX_SLACK_POSTS=10;', fn: "collectNews", props: PROD, sheetName: "전송기록" }),
  news_test: run({ file: "news_aitimes_rss.gs", fn: "collectNews", props: { ...PROD, ...TEST, sentArticleKeys: '["com101","com102","com103","com104","com105"]' }, sheetName: "전송기록", comCount: 5 }),
  coding_sat_normal: run({ file: "coding_notice.gs", fn: "sendCodingProblem", props: PROD, now: SAT, sheetName: "Programmers", rows: PRG, tabRows: { SWEA: SW, Baekjoon: BOJ } }),
  coding_tue_normal: run({ file: "coding_notice.gs", fn: "sendCodingProblem", props: PROD, now: TUE, sheetName: "Programmers", rows: PRG, tabRows: { SWEA: SW, Baekjoon: BOJ } }),
  coding_old_trigger_name: run({ file: "coding_notice.gs", fn: "sendDailyProgrammers", props: PROD, now: MON, sheetName: "Programmers", rows: PRG, tabRows: { SWEA: SW, Baekjoon: BOJ } }),
  // 백준: 탭에 번호만 적힌 행이 있으면 그 문제(빈 칸은 solved.ac로 채움) / 이미 보낸 문제는 건너뜀 / 5문제를 보냈으면 다음 티어(브론즈 4)
  coding_boj_bronze: run({ file: "coding_notice.gs", fn: "sendCodingProblem", props: PROD, now: TUE, sheetName: "Programmers", rows: PRG, tabRows: { SWEA: SW, Baekjoon: BOJ.map((r, i) => (i < 2 ? r.slice(0, 5).concat("완료") : r)) } }),
  // solved.ac가 막혀도(403) 나머지 두 문제는 보낸다
  coding_boj_done: run({ file: "coding_notice.gs", fn: "sendCodingProblem", props: PROD, now: TUE, sheetName: "Programmers", rows: PRG, tabRows: { SWEA: SW, Baekjoon: BOJ_DONE } }),
  coding_all_empty: run({ file: "coding_notice.gs", fn: "sendCodingProblem", props: PROD, now: TUE, sheetName: "Programmers", rows: [PRG[0]], tabRows: { SWEA: [SW[0]], Baekjoon: BOJ_DONE } }),
  coding_test_mode: run({ file: "coding_notice.gs", fn: "sendCodingProblem", props: { ...PROD, ...TEST }, now: SAT, sheetName: "Programmers", rows: PRG, tabRows: { SWEA: SW, Baekjoon: BOJ } }),
  coding_boj_probe: run({ file: "coding_notice.gs", fn: "testBaekjoon", props: PROD, now: TUE, sheetName: "Programmers", rows: PRG, tabRows: { SWEA: SW, Baekjoon: BOJ } }),
  coding_start: run({ file: "coding_notice.gs", fn: "startCodingNotices", sheetName: "Programmers", rows: PRG, tabRows: { SWEA: SW },
    triggers: [{ fn: "sendDailyProgrammers", type: "CLOCK" }, { fn: "sendDailyOther", type: "CLOCK" }] }),
  // 속성 TEST_MODE 없이 test… 함수만으로 테스트 모드가 켜지는지(운영 속성: 테스트 웹훅만 있음)
  // 참가 대상이 청소년뿐이면 채널에 보내지 않고 시트에만 기록, 대학생이 함께 있으면 보낸다
  contest_youth_only: run({ file: "contest_linkareer.gs", fn: "fetchAndSendContestToSlack", props: PROD, sheetName: "시트1", lk: LK_DETAIL,
    details: { "4": detailHtml("4", { targets: [{ __ref: "ActivityTarget:1" }] }) } }),
  contest_youth_and_college: run({ file: "contest_linkareer.gs", fn: "fetchAndSendContestToSlack", props: PROD, sheetName: "시트1", lk: LK_DETAIL,
    details: { "4": detailHtml("4", { targets: [{ __ref: "ActivityTarget:1" }, { __ref: "ActivityTarget:2" }] }) } }),
  contest_detail: run({ file: "contest_linkareer.gs", fn: "fetchAndSendContestToSlack", props: PROD, sheetName: "시트1", lk: LK_DETAIL, details: { "4": detailHtml("4") } }),
  contest_bot: run({ file: "contest_linkareer.gs", fn: "fetchAndSendContestToSlack", props: { ...PROD, SLACK_BOT_TOKEN: "xoxb-test", SLACK_CHANNEL_ID: "CPROD" }, sheetName: "시트1", lk: LK_DETAIL, details: { "4": detailHtml("4") } }),
  contest_bot_test: run({ file: "contest_linkareer.gs", fn: "testFetchAndSendContestToSlack", props: { ...PROD, SLACK_BOT_TOKEN: "xoxb-test", SLACK_CHANNEL_ID: "CPROD", SLACK_CHANNEL_ID_TEST: "CTEST" }, sheetName: "시트1", lk: LK_DETAIL, details: { "4": detailHtml("4") } }),
  contest_bot_no_channel: run({ file: "contest_linkareer.gs", fn: "fetchAndSendContestToSlack", props: { ...PROD, SLACK_BOT_TOKEN: "xoxb-test" }, sheetName: "시트1", lk: LK_DETAIL, details: { "4": detailHtml("4") } }),
  contest_bot_fail: run({ file: "contest_linkareer.gs", fn: "fetchAndSendContestToSlack", props: { ...PROD, SLACK_BOT_TOKEN: "xoxb-test", SLACK_CHANNEL_ID: "CPROD" }, sheetName: "시트1", lk: LK_DETAIL, details: { "4": detailHtml("4") }, botOk: false }),
  contest_backfill: run({ file: "contest_linkareer.gs", fn: "backfillDetails", props: PROD, sheetName: "시트1", details: { "4": detailHtml("4") },
    rows: [["2026-12-05 12:40", "LangChain", "https://linkareer.com/activity/4", "", "2026-12-21", "인공지능팩토리"],
           ["2026-12-05 12:40", "지워진 공고", "https://linkareer.com/activity/99", "", "", ""]] }),
  // 마감일이 빈 예전 행: 상세 페이지의 마감일로 E열도 채운다
  contest_backfill_no_end: run({ file: "contest_linkareer.gs", fn: "backfillDetails", props: PROD, sheetName: "시트1", details: { "4": detailHtml("4", { recruitCloseAt: 1797865199999 }) },
    rows: [["2026-11-01 12:40", "LangChain", "https://linkareer.com/activity/4", "", "", "인공지능팩토리"]] }),
  contest_wrapper: run({ file: "contest_linkareer.gs", fn: "testFetchAndSendContestToSlack", props: { SLACK_WEBHOOK_URL: "https://hooks.test/PROD", SLACK_WEBHOOK_URL_TEST: "https://hooks.test/TEST" }, sheetName: "시트1" }),
  news_wrapper: run({ file: "news_aitimes_rss.gs", fn: "testNewsToSlackTestChannel", props: { SLACK_WEBHOOK_URL: "https://hooks.test/PROD", SLACK_WEBHOOK_URL_TEST: "https://hooks.test/TEST" }, sheetName: "전송기록", comCount: 5 }),
  coding_wrapper_sat: run({ file: "coding_notice.gs", fn: "testSendCodingProblems", props: { SLACK_WEBHOOK_URL: "https://hooks.test/PROD", SLACK_WEBHOOK_URL_TEST: "https://hooks.test/TEST" }, now: SAT, sheetName: "Programmers", rows: PRG, tabRows: { SWEA: SW, Baekjoon: BOJ } }),
  coding_after_wrapper_tue_normal: run({ file: "coding_notice.gs", fn: "testSendCodingProblems", extra: "FORCE_TEST_ = false;", props: PROD, now: TUE, sheetName: "Programmers", rows: PRG, tabRows: { SWEA: SW, Baekjoon: BOJ } }),
  news_setup_triggers: run({ file: "news_aitimes_rss.gs", fn: "startNewsCollection", sheetName: "전송기록",
    triggers: [{ fn: "fetchAITimesAndSendToSlack", type: "CLOCK" }, { fn: "sendAiTimesNews", type: "CLOCK" }, { fn: "sendDailyOther", type: "CLOCK" }, { fn: "sendAiTimesNews", type: "ON_OPEN" }] }),
  // 코드를 올린 뒤 첫 실행: 트리거를 스스로 갱신하고(1회), 이미 갱신했다면 다시 하지 않는다
  news_auto_triggers_first: run({ file: "news_aitimes_rss.gs", geekIds: [], fn: "collectNews", props: PROD, sheetName: "전송기록", rssCount: 3,
    triggers: [{ fn: "sendAiTimesNews", type: "CLOCK" }, { fn: "sendDailyOther", type: "CLOCK" }] }),
  news_auto_triggers_again: run({ file: "news_aitimes_rss.gs", geekIds: [], fn: "collectNews", sheetName: "전송기록", rssCount: 3,
    props: { ...PROD, TRIGGERS_VERSION: "hourly-v5|collectNews|1" },
    triggers: [{ fn: "sendAiTimesNews", type: "CLOCK" }] }),
  // 일시정지 배포: 수집·게시 없이 시간 트리거만 모두 지운다(다른 종류 트리거는 건드리지 않음)
  news_paused: run({ file: "news_aitimes_rss.gs", extra: "PAUSED_ = true;", fn: "collectNews", props: PROD, sheetName: "전송기록", rssCount: 3,
    triggers: [{ fn: "sendAiTimesNews", type: "CLOCK" }, { fn: "fetchAITimesAndSendToSlack", type: "CLOCK" }, { fn: "sendAiTimesNews", type: "ON_OPEN" }] }),
  // 일시정지 중에도 시험 함수는 동작한다: 슬랙 시험은 테스트 웹훅으로만, 시트 시험은 '테스트_' 탭에만. 어느 쪽도 트리거를 건드리지 않는다
  news_paused_slack_test: run({ file: "news_aitimes_rss.gs", extra: "PAUSED_ = true;", fn: "testNewsToSlackTestChannel", props: { ...PROD, ...TEST }, sheetName: "AI TIMES", comCount: 3,
    triggers: [{ fn: "sendAiTimesNews", type: "CLOCK" }] }),
  news_paused_sheet_test: run({ file: "news_aitimes_rss.gs", extra: "PAUSED_ = true;", fn: "testNewsToTestTabs", props: {}, sheetName: "AI TIMES", rssCount: 2, comCount: 2, comBase: 100, geekIds: [11],
    triggers: [{ fn: "sendAiTimesNews", type: "CLOCK" }] }),
  // 수집 시작: 트리거를 만들고 곧바로 첫 수집을 한다 / 일시정지로 배포된 사본에서는 시작하지 않는다
  news_start: run({ file: "news_aitimes_rss.gs", fn: "startNewsCollection", props: {}, sheetName: "AI TIMES", rssCount: 2, comCount: 2, comBase: 100, geekIds: [11],
    triggers: [{ fn: "sendAiTimesNews", type: "CLOCK" }] }),
  news_start_while_paused: run({ file: "news_aitimes_rss.gs", extra: "PAUSED_ = true;", fn: "startNewsCollection", props: {}, sheetName: "AI TIMES", rssCount: 2, comCount: 2, comBase: 100,
    triggers: [{ fn: "sendAiTimesNews", type: "CLOCK" }] }),
  news_auto_triggers_test_mode: run({ file: "news_aitimes_rss.gs", fn: "testNewsToSlackTestChannel", props: { ...PROD, ...TEST }, sheetName: "전송기록", comCount: 3,
    triggers: [{ fn: "sendAiTimesNews", type: "CLOCK" }] }),
  // GeekNews는 같은 시트에 기록한다: 처음 실행 / 이미 있는 글은 건너뜀 / 한 사이트만 지정하면 건너뜀 / 테스트 모드는 쓰지 않음 / RSS 실패해도 AI타임스 수집은 계속
  geek_first: run({ file: "news_aitimes_rss.gs", fn: "collectNews", props: PROD, sheetName: "전송기록", rssCount: 2 }),
  geek_existing: run({ file: "news_aitimes_rss.gs", fn: "collectNews", props: PROD, sheetName: "전송기록", rssCount: 2,
    tabRows: { GeekNews: [38001, 38002].map(i => ["2026-11-20 09:00", "t", `https://news.hada.io/topic?id=${i}`, "s", ""]) } }),
  geek_only_site: run({ file: "news_aitimes_rss.gs", fn: "collectNews", props: { ...PROD, AITIMES_SITE: "kr" }, sheetName: "전송기록", rssCount: 2 }),
  geek_test_mode: run({ file: "news_aitimes_rss.gs", fn: "collectNews", props: { ...PROD, ...TEST }, sheetName: "전송기록", rssCount: 2, comCount: 2 }),
  geek_rss_fails: run({ file: "news_aitimes_rss.gs", fn: "collectNews", props: PROD, sheetName: "전송기록", rssCount: 2, geekStatus: 503 }),
  // 시트 시험 함수: '테스트_' 탭에만 기록(운영 탭·슬랙·트리거·중복 방지 기록은 그대로), 다시 실행하면 탭에 없는 기사만 더한다
  news_tab_test: run({ file: "news_aitimes_rss.gs", fn: "testNewsToTestTabs", props: { ...PROD, sentArticleKeys: '["kr101"]' }, sheetName: "전송기록",
    rows: [["2026-11-20 09:00", "운영 행", "https://www.aitimes.com/news/articleView.html?idxno=999", "", ""]], rssCount: 3, comCount: 3,
    triggers: [{ fn: "sendAiTimesNews", type: "CLOCK" }] }),
  news_tab_test_again: run({ file: "news_aitimes_rss.gs", fn: "testNewsToTestTabs", props: PROD, sheetName: "전송기록", rssCount: 4, comCount: 3,
    tabRows: { "테스트_인공지능신문": [101, 102, 103].map(i => ["x", "t", `https://www.aitimes.kr/news/articleView.html?idxno=${i}`, "", ""]) } }),
  // 한 스프레드시트의 매체별 탭(인공지능신문·AI TIMES·GeekNews)에: 같은 기사 번호(101~103)가 두 사이트에 있어도 서로 가리지 않는다
  news_both_sites: run({ file: "news_aitimes_rss.gs", fn: "collectNews", props: {}, sheetName: "전송기록", rssCount: 3, comCount: 3, comBase: 100 }),
  // 인공지능신문 탭에 101번이 이미 있으면 그 탭에서만 건너뛰고, AI TIMES 탭의 101번은 기록한다. 웹훅 속성이 없어도 시트 기록은 된다
  // 사람이 헤더 없이 미리 만들어 둔 빈 GeekNews 탭: 첫 실행에서 헤더 5칸을 적고 그 아래에 기사를 쌓는다
  news_empty_geek_tab: run({ file: "news_aitimes_rss.gs", fn: "collectNews", props: {}, sheetName: "AI TIMES", rssCount: 2, comCount: 2, comBase: 100, geekIds: [11, 12],
    emptyTabs: ["GeekNews"], tabRows: { "GeekNews": [], "인공지능신문": [] } }),
  news_both_sites_existing: run({ file: "news_aitimes_rss.gs", fn: "collectNews", props: {}, sheetName: "전송기록", rssCount: 3, comCount: 3, comBase: 100, geekIds: [],
    tabRows: { "인공지능신문": [["2026-11-20 09:00", "기존", "https://www.aitimes.kr/news/articleView.html?idxno=101", "", ""]] } }),
  // 한 사이트의 RSS가 실패해도 다른 사이트는 기록한다
  news_kr_down: run({ file: "news_aitimes_rss.gs", fn: "collectNews", props: {}, sheetName: "전송기록", rssCount: 0, comCount: 2, geekIds: [] }),
  // 새 기사 14건: 슬랙에는 최신 10건만, 나머지 4건은 시트에만
  news_default: run({ file: "news_aitimes_rss.gs", geekIds: [], fn: "collectNews", props: PROD, sheetName: "전송기록", rssCount: 14 }),
  news_overflow: run({ file: "news_aitimes_rss.gs", geekIds: [], extra: 'var MAX_SLACK_POSTS=10;', fn: "collectNews", props: PROD, sheetName: "전송기록", rssCount: 14 }),
  news_overflow_second_run: run({ file: "news_aitimes_rss.gs", geekIds: [], extra: 'var MAX_SLACK_POSTS=10;', fn: "collectNews", props: { ...PROD, sentArticleKeys: JSON.stringify(Array.from({ length: 14 }, (_, k) => "kr" + (101 + k))) }, sheetName: "전송기록", rssCount: 14 }),
  // 그 밖의 매체(매체마다 탭): 전문지가 아닌 곳은 AI 기사만, 주소는 idxno·쿼리 제거 형식으로 통일, 이미 있는 주소는 건너뜀
  news_other_feeds: run({ file: "news_aitimes_rss.gs", fn: "collectNews", props: {}, sheetName: "AI TIMES", rssCount: 0, comCount: 0, geekIds: [],
    tabRows: { "데이터넷": [["2026-12-08 09:00", "예전 기사", "https://www.datanet.co.kr/news/articleView.html?idxno=1", "", ""]] },
    other: url => (/datanet/.test(url) ? `<rss><channel>
      <item><title>예전 기사</title><link>https://www.datanet.co.kr/news/articleView.html?idxno=1&amp;x=1</link><description>AI</description></item>
      <item><title><![CDATA[AI 반도체 신제품 출시]]></title><link>https://www.datanet.co.kr/news/articleView.html?idxno=2&amp;sc=1</link><description><![CDATA[<p><strong>엔비디아</strong>가 발표</p>]]></description><pubDate>Tue, 08 Dec 2026 10:00:00 +0900</pubDate></item>
      <item><title>주식 시장 동향</title><link>https://www.datanet.co.kr/news/articleView.html?idxno=3</link><description>코스피 상승</description></item>
    </channel></rss>` : /tech42/.test(url) ? `<rss><channel><item><title>테크42 기사</title><link>https://www.tech42.co.kr/2026/12/8-557/?utm_source=rss</link><description>증권 소식</description></item></channel></rss>`
      : /aimatters/.test(url) ? `<rss><channel><item><title>주식 시장 동향</title><link>https://aimatters.co.kr/news-report/64888/?utm_source=rss</link><description>AI 전문지라 그대로</description></item></channel></rss>` : null) }),
  // 봇 감시(watchdog.gs): 신호 받기 · 멈춤/문제/복구 메일 · 트리거 설정
  ...watchdogScenarios(),
};
console.log(JSON.stringify(res));
