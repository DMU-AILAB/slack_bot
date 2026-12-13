// ============================================================
// 코딩테스트 오늘의 문제 → 슬랙 전송
// 평일(SEND_DAYS)마다 프로그래머스·SWEA·백준 문제를 하나씩, 메시지 하나로 보낸다(셋 중 골라서 풀기).
// 스프레드시트 한 파일의 플랫폼별 탭을 읽는다.
//   'Programmers' 탭: A 문제번호 | B 제목 | C 티어 | D 참여 인원 | E 정답률 | F 완료여부
//   'SWEA' 탭       : A 문제번호 | B 제목 | C 티어(D1~D8) | D 참여 인원 | E 정답률 | F 완료여부 | G 해시코드
//   'Baekjoon' 탭   : A 문제번호 | B 제목 | C 티어(sprout, B5, S3 …) | D 태그 | E 맞힌 사람 | F 완료여부
// 세 탭 모두 완료여부가 '완료'가 아닌 첫 행을 보낸다. 백준 탭은 새싹 → 브론즈(B5→B1) → 실버(S5→S1) 순으로 채워 두었다
// (예전 '코딩-테스트 (사용X)'의 새싹·브론즈·실버 탭을 합친 것. solved.ac API는 구글 서버에서 403으로 막혀 있다).
// 레벨 표기: 프로그래머스 "Lv. N" → "레벨 N", SWEA D(N) → "레벨 N-1" (D1 → 레벨 0), 백준 B5 → "브론즈 5", sprout → "새싹
//
// 스크립트 속성: SLACK_WEBHOOK_URL (코드에 직접 쓰지 않는다)
// 테스트 모드: 스크립트 속성 TEST_MODE=true, SLACK_WEBHOOK_URL_TEST (아래 '테스트 모드' 참고)
// ============================================================

// ===================== 편집기에서 실행하는 함수 =====================
//   startCodingNotices     발송 시작: 매일 9시대 트리거 1개를 만든다(보낼 요일은 함수가 고른다). 처음 한 번만
//   stopCodingNotices      발송 중단: 시간 트리거를 모두 지움
//   sendCodingProblem      오늘이 발송 요일이면 세 플랫폼의 다음 문제를 한 메시지로 보냄(트리거가 부르는 본체)
//   testSendCodingProblems 테스트 웹훅으로 1회(요일 무관, 시트 변경 없음)
//   testBaekjoon           다음에 보낼 백준 문제를 로그로만 확인(전송·시트 변경 없음)

// 일시정지: deploy.sh에서 PAUSED=1로 올리면 true가 된다(저장소 원본은 false). 트리거가 불러도 보내지 않고 시간 트리거를 지운다.
var PAUSED_ = false;

var SEND_DAYS = [1, 2, 3, 4, 5];        // 0:일 1:월 … 6:토 — 평일

var PLATFORMS = [
  { key: "programmers", label: "프로그래머스", sheet: "Programmers", cols: 6,
    url: function (p) { return "https://school.programmers.co.kr/learn/courses/30/lessons/" + p.probNum; },
    tier: function (tier) {
      var m = String(tier).trim().match(/\d+/);
      return m ? "레벨 " + m[0] : String(tier).trim();
    },
    stats: function (p) { return "참여 " + Number(p.d).toLocaleString() + "명 · 정답률 " + percent_(p.e); } },
  { key: "swea", label: "SWEA", sheet: "SWEA", cols: 7,
    url: function (p) { return "https://swexpertacademy.com/main/code/problem/problemDetail.do?contestProbId=" + p.hashCode; },
    tier: function (tier) {
      var t = String(tier).trim().toUpperCase();
      var n = t.indexOf("D") === 0 ? parseInt(t.substring(1), 10) - 1 : NaN;
      return isNaN(n) ? t : "레벨 " + n;
    },
    stats: function (p) { return "참여 " + Number(p.d).toLocaleString() + "명 · 정답률 " + percent_(p.e); } },
  { key: "baekjoon", label: "백준", sheet: "Baekjoon", cols: 6,
    url: function (p) { return "https://www.acmicpc.net/problem/" + p.probNum; },
    tier: function (tier) { return bojTier_(tier); },
    stats: function (p) {
      var s = [];
      if (p.d) s.push("분류: " + p.d);
      if (p.e !== "" && p.e !== null && p.e !== undefined) s.push("맞힌 사람 " + Number(p.e).toLocaleString() + "명");
      return s.join(" · ");
    } }
];

function sendCodingProblem() {
  if (PAUSED_ && !FORCE_TEST_) { Logger.log("⏸ 일시정지 상태라 보내지 않고 트리거를 지웁니다."); stopCodingNotices(); return; }
  if (!FORCE_TEST_ && !controlAllows_("coding_send")) return;      // 제어판(control.gs) 스위치
  var day = Number(Utilities.formatDate(new Date(), "GMT+9", "u")) % 7; // u: 1(월)~7(일) → 0(일)~6(토)
  if (!isTestMode_() && SEND_DAYS.indexOf(day) === -1) { Logger.log("오늘은 발송 요일이 아닙니다."); return; }  // 테스트 모드는 요일 무관
  sendAll_();
}

// 세 플랫폼의 다음 문제를 모아 메시지 하나로 보내고, 전송에 성공하면 각 탭에 완료를 표시한다.
function sendAll_() {
  Logger.log("▶ 코딩 문제 전송 시작");
  try {
    var testMode = isTestMode_();
    var webhook = getWebhook_();
    if (!webhook) return;
    var book = SpreadsheetApp.getActiveSpreadsheet();

    var picks = [], empty = [];
    PLATFORMS.forEach(function (pf) {
      var found = nextFromTab_(book, pf.sheet, pf.cols);
      if (found) picks.push({ pf: pf, p: found.p, sheet: found.sheet });
      else { Logger.log("⚠ " + pf.label + ": 보낼 문제가 없습니다."); empty.push(pf.label); }
    });
    if (!picks.length) {
      var done = "보낼 코딩 문제가 없습니다. 시트(" + empty.join(", ") + ")에 문제를 추가해 주세요.";
      post_(webhook, { "text": "⚠️ [알림] " + done, "blocks": [{ "type": "section", "text": { "type": "mrkdwn", "text": "⚠️ *[알림]*\n" + done } }] });
      return;
    }

    var ok = post_(webhook, buildMessage_(picks, empty, testMode));
    if (!ok) return;                    // 실패하면 완료 표시를 하지 않아 다음 실행에서 같은 문제를 다시 보낸다
    if (testMode) { Logger.log("🧪 테스트 전송 완료(시트 변경 없음)"); return; }
    picks.forEach(function (x) {
      x.sheet.getRange(x.p.row, 6).setValue("완료");
      Logger.log("✅ " + x.pf.label + " 전송 완료: " + x.p.probNum + " " + x.p.title);
    });
  } catch (e) {
    Logger.log("❌ 에러: " + e.toString());
  }
}

// 머리글 → 플랫폼마다 [이름 · 레벨 / 문제 링크 / 통계] 칸과 '풀러 가기' 버튼 → 안내. 보낼 문제가 없는 플랫폼은 안내만.
function buildMessage_(picks, empty, testMode) {
  var header = (testMode ? "🧪 [TEST] " : "") + "오늘의 코딩테스트 문제 · " + todayLabel_();
  var blocks = [{ "type": "header", "text": { "type": "plain_text", "text": header, "emoji": true } },
                { "type": "context", "elements": [{ "type": "mrkdwn", "text": "세 문제 중 하나를 골라 풀어 보세요." }] }];
  var lines = [header];
  picks.forEach(function (x) {
    var p = x.p, url = x.pf.url(p);
    var level = p.tier ? x.pf.tier(p.tier) : "레벨 -";
    var title = p.probNum + "번 : " + p.title;
    var stats = x.pf.stats(p);
    blocks.push({ "type": "divider" });
    blocks.push({ "type": "section",
      "text": { "type": "mrkdwn", "text": "*" + x.pf.label + "*  `" + level + "`\n<" + url + "|" + escape_(title) + ">" + (stats ? "\n" + stats : "") },
      "accessory": { "type": "button", "text": { "type": "plain_text", "text": "풀러 가기" }, "url": url, "action_id": "open_" + x.pf.key } });
    lines.push(x.pf.label + " [" + level + "] " + title + " " + url);
  });
  if (empty.length) {
    var note = empty.join(", ") + ": 오늘은 보낼 문제가 없습니다.";
    blocks.push({ "type": "context", "elements": [{ "type": "mrkdwn", "text": note }] });
    lines.push(note);
  }
  return { "text": lines.join("\n"), "blocks": blocks };   // text는 알림 미리보기용 대체 문구
}

// 완료가 아닌 첫 행을 돌려준다. 표시는 하지 않는다.
function getNextProblem_(sheet, cols) {
  if (sheet.getLastRow() < 2) return null;
  var data = sheet.getRange(2, 1, sheet.getLastRow() - 1, cols).getValues();
  for (var i = 0; i < data.length; i++) {
    if (data[i][5] === "완료" || data[i][0] === "" || data[i][0] === null) continue;
    return { row: i + 2, probNum: data[i][0], title: data[i][1], tier: data[i][2], d: data[i][3], e: data[i][4], hashCode: data[i][6] };
  }
  return null;
}

// 탭 이름으로 다음 문제를 찾는다. 탭이 없으면 로그를 남기고 null.
function nextFromTab_(book, name, cols) {
  var sheet = book.getSheetByName(name);
  if (!sheet) { Logger.log("❌ 시트 '" + name + "'를 찾을 수 없습니다."); return null; }
  var p = getNextProblem_(sheet, cols);
  return p ? { p: p, sheet: sheet } : null;
}

// ===================== 백준 =====================
// sprout → 새싹, B5 → 브론즈 5, S3 → 실버 3, G1 → 골드 1. 그 밖의 값은 그대로.
function bojTier_(tier) {
  var t = String(tier).trim();
  if (t.toLowerCase() === "sprout") return "새싹";
  var m = t.match(/^([BSGPDR])\s*(\d)$/i);
  var names = { B: "브론즈", S: "실버", G: "골드", P: "플래티넘", D: "다이아몬드", R: "루비" };
  return m ? names[m[1].toUpperCase()] + " " + m[2] : t;
}

// ===================== 표시 도우미 =====================
function percent_(v) {
  var s = String(v);
  return s.indexOf("%") !== -1 ? s : (parseFloat(s) * 100).toFixed(2) + "%";
}

function todayLabel_() {
  var d = new Date();
  var wd = ["일", "월", "화", "수", "목", "금", "토"][Number(Utilities.formatDate(d, "GMT+9", "u")) % 7];
  return Utilities.formatDate(d, "GMT+9", "MM/dd") + "(" + wd + ")";
}

function escape_(s) { return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/\|/g, "｜"); }

// ===================== 트리거 =====================
// 예전 스크립트의 트리거가 부르던 이름(sendDailyProgrammers)도 함께 지운다. 남겨 두면 같은 문제가 두 번 갈 수 있다.
var TRIGGER_FNS_ = ["sendCodingProblem", "sendDailyProgrammers", "sendDailySWEA"];

function startCodingNotices() {
  if (PAUSED_) { Logger.log("⏸ 일시정지 상태로 배포되어 있어 시작하지 않습니다. PAUSED 없이 다시 배포하세요."); return; }
  deleteClockTriggers_();
  ScriptApp.newTrigger("sendCodingProblem").timeBased().everyDays(1).atHour(9).create();
  Logger.log("▶ 매일 9시대 트리거 1개 생성(발송은 SEND_DAYS 요일만)");
}

function stopCodingNotices() {
  Logger.log("⏸ 시간 트리거 " + deleteClockTriggers_() + "개를 지웠습니다.");
}

function deleteClockTriggers_() {
  var n = 0;
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getEventType() === ScriptApp.EventType.CLOCK && TRIGGER_FNS_.indexOf(t.getHandlerFunction()) !== -1) { ScriptApp.deleteTrigger(t); n++; }
  });
  return n;
}

// startCodingNotices()를 실행하기 전에 남아 있는 예전 트리거가 불러도 동작하게 둔다.
function sendDailyProgrammers() { sendCodingProblem(); }

function post_(webhook, payload) {
  try {
    var r = UrlFetchApp.fetch(webhook, { "method": "post", "contentType": "application/json", "payload": JSON.stringify(payload), "muteHttpExceptions": true });
    if (r.getResponseCode() !== 200) { Logger.log("❌ 슬랙 전송 실패: HTTP " + r.getResponseCode()); return false; }
    return true;
  } catch (e) { Logger.log("❌ 슬랙 전송 예외: " + e.toString()); return false; }
}

// ===================== 테스트 모드 =====================
// 편집기에서 testSendCodingProblems()를 실행하면 속성을 바꾸지 않고도 테스트 모드로 1회 실행된다.
// (또는 스크립트 속성 TEST_MODE=true) SLACK_WEBHOOK_URL_TEST(테스트 채널 웹훅)로만 보내고,
// 시트 기록과 '완료' 표시를 하지 않는다. 운영 데이터가 바뀌지 않는다.
var FORCE_TEST_ = false;   // test… 함수가 true로 켠다(실행이 끝나면 사라지므로 운영 실행에는 영향 없음)
function isTestMode_() {
  return FORCE_TEST_ || PropertiesService.getScriptProperties().getProperty("TEST_MODE") === "true";
}

function getWebhook_() {
  var key = isTestMode_() ? "SLACK_WEBHOOK_URL_TEST" : "SLACK_WEBHOOK_URL";
  var url = PropertiesService.getScriptProperties().getProperty(key);
  if (!url) { Logger.log("❌ 스크립트 속성 " + key + "이(가) 설정되지 않았습니다."); return null; }
  if (isTestMode_()) Logger.log("🧪 TEST_MODE: 테스트 웹훅으로만 전송하고 시트·완료 표시는 변경하지 않습니다.");
  return url;
}

// 사전 조건: 스크립트 속성 SLACK_WEBHOOK_URL_TEST
function testSendCodingProblems() {
  FORCE_TEST_ = true;
  sendAll_();
}

// 다음에 보낼 백준 문제를 로그로만 보여 준다(전송·시트 변경 없음).
function testBaekjoon() {
  FORCE_TEST_ = true;
  var found = nextFromTab_(SpreadsheetApp.getActiveSpreadsheet(), "Baekjoon", 6);
  Logger.log(found ? "✅ 다음 백준 문제: " + found.p.probNum + "번 " + found.p.title + " [" + bojTier_(found.p.tier) + "] (" + found.p.row + "행)"
                   : "❌ 보낼 백준 문제가 없습니다. 'Baekjoon' 탭을 확인하세요.");
}
