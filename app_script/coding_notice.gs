// ============================================================
// 코딩테스트 오늘의 문제 → 슬랙 전송
// 평일(SEND_DAYS)마다 프로그래머스·SWEA·백준 문제를 하나씩, 메시지 하나로 보낸다(셋 중 골라서 풀기).
// 스프레드시트 한 파일의 플랫폼별 탭을 읽는다.
//   'Programmers' 탭: A 문제번호 | B 제목 | C 티어 | D 참여 인원 | E 정답률 | F 완료여부
//   'SWEA' 탭       : A 문제번호 | B 제목 | C 티어(D1~D8) | D 참여 인원 | E 정답률 | F 완료여부 | G 해시코드
//   'Baekjoon' 탭   : A 문제번호 | B 제목 | C 티어 | D 맞힌 사람 | E 평균 시도 | F 완료여부
// 백준은 탭을 채우지 않아도 된다. 완료가 아닌 행이 있으면 그 문제를 먼저 보내고(번호만 적어도 됨),
// 없으면 solved.ac에서 브론즈 5부터 쉬운 순으로 골라(같은 티어 안에서는 맞힌 사람이 많은 순) 탭에 기록한다.
// 레벨 표기: 프로그래머스 "Lv. N" → "레벨 N", SWEA D(N) → "레벨 N-1" (D1 → 레벨 0), 백준은 solved.ac 티어(예: 실버 3)
//
// 스크립트 속성: SLACK_WEBHOOK_URL (코드에 직접 쓰지 않는다)
// 테스트 모드: 스크립트 속성 TEST_MODE=true, SLACK_WEBHOOK_URL_TEST (아래 '테스트 모드' 참고)
// ============================================================

// ===================== 편집기에서 실행하는 함수 =====================
//   startCodingNotices     발송 시작: 매일 9시대 트리거 1개를 만든다(보낼 요일은 함수가 고른다). 처음 한 번만
//   stopCodingNotices      발송 중단: 시간 트리거를 모두 지움
//   sendCodingProblem      오늘이 발송 요일이면 세 플랫폼의 다음 문제를 한 메시지로 보냄(트리거가 부르는 본체)
//   testSendCodingProblems 테스트 웹훅으로 1회(요일 무관, 시트 변경 없음)
//   testBaekjoon           solved.ac에서 다음 백준 문제를 가져올 수 있는지 로그로만 확인(전송·시트 변경 없음)

var SEND_DAYS = [1, 2, 3, 4, 5];        // 0:일 1:월 … 6:토 — 평일
var BOJ_PER_TIER = 5;                   // 백준: 한 티어에서 이만큼 보낸 뒤 다음 티어로(브론즈 5 → 브론즈 4 → …)
var BOJ_MAX_LEVEL = 15;                 // 백준: 이 티어까지만 올라간다(15 = 골드 1). 그 뒤로는 이 티어에서 계속
var BOJ_MIN_SOLVED = 1000;              // 백준: 맞힌 사람이 이보다 적은 문제는 고르지 않는다(검증된 문제 위주)
var SOLVED_AC = "https://solved.ac/api/v3";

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
    tier: function (tier) { return String(tier).trim(); },
    stats: function (p) {
      var s = [];
      if (p.d !== "" && p.d !== null && p.d !== undefined) s.push("맞힌 사람 " + Number(p.d).toLocaleString() + "명");
      if (p.e) s.push("평균 시도 " + Number(p.e).toFixed(2) + "회");
      return s.join(" · ");
    } }
];

function sendCodingProblem() {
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
      var sheet = book.getSheetByName(pf.sheet);
      if (!sheet) { Logger.log("❌ 시트 '" + pf.sheet + "'를 찾을 수 없습니다."); empty.push(pf.label); return; }
      var next = pf.key === "baekjoon" ? nextBaekjoon_(sheet) : getNextProblem_(sheet, pf.cols);
      if (next) picks.push({ pf: pf, p: next, sheet: sheet });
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
      if (x.p.row) x.sheet.getRange(x.p.row, 6).setValue("완료");
      else x.sheet.appendRow([x.p.probNum, x.p.title, x.p.tier, x.p.d, x.p.e, "완료"]);   // solved.ac에서 새로 고른 백준 문제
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

// ===================== 백준 (solved.ac) =====================
// 1) 탭에 완료가 아닌 행이 있으면 그 문제(빈 칸은 solved.ac로 채워 보냄)
// 2) 없으면 solved.ac에서 지금 티어의 문제 중 탭에 없는 것을 맞힌 사람이 많은 순으로 하나 고른다
function nextBaekjoon_(sheet) {
  var queued = getNextProblem_(sheet, 6);
  if (queued) {
    if (!queued.title) {
      var info = solvedShow_(queued.probNum);
      if (info) {
        var vals = [info.title, info.tier, info.d, info.e];
        queued.title = vals[0]; queued.tier = vals[1]; queued.d = vals[2]; queued.e = vals[3];
        if (!isTestMode_()) sheet.getRange(queued.row, 2, 1, 4).setValues([vals]);
      } else {
        queued.title = "백준 " + queued.probNum + "번";
      }
    }
    return queued;
  }
  var seen = {}, sent = 0;
  if (sheet.getLastRow() >= 2) {
    sheet.getRange(2, 1, sheet.getLastRow() - 1, 6).getValues().forEach(function (r) {
      if (r[0] !== "" && r[0] !== null) seen[String(r[0])] = true;
      if (r[5] === "완료") sent++;
    });
  }
  var level = Math.min(1 + Math.floor(sent / BOJ_PER_TIER), BOJ_MAX_LEVEL);
  for (var lv = level; lv <= BOJ_MAX_LEVEL; lv++) {     // 이 티어에 남은 문제가 없으면 다음 티어
    var p = solvedSearch_(lv, seen);
    if (p === null) return null;                        // solved.ac 응답 오류: 오늘은 백준 없이 보낸다
    if (p) return p;
  }
  return null;
}

function solvedSearch_(level, seen) {
  var q = "*" + tierCode_(level) + " lang:ko s#" + BOJ_MIN_SOLVED + "..";
  for (var page = 1; page <= 3; page++) {
    var res = solvedGet_("/search/problem?query=" + encodeURIComponent(q) + "&sort=solved&direction=desc&page=" + page);
    if (!res) return null;
    var items = res.items || [];
    for (var i = 0; i < items.length; i++) {
      if (!seen[String(items[i].problemId)]) return fromSolved_(items[i]);
    }
    if (items.length < 50) break;
  }
  return false;                                         // 이 티어는 다 보냄
}

function solvedShow_(id) {
  var res = solvedGet_("/problem/show?problemId=" + encodeURIComponent(String(id)));
  return res && res.problemId ? fromSolved_(res) : null;
}

function fromSolved_(it) {
  return { row: null, probNum: it.problemId, title: it.titleKo || ("백준 " + it.problemId + "번"), tier: tierLabel_(it.level),
           d: it.acceptedUserCount, e: it.averageTries ? Math.round(it.averageTries * 100) / 100 : "" };
}

// solved.ac API를 부른다. 200이 아니거나 JSON이 아니면(자동 요청 확인 페이지 등) 로그를 남기고 null.
function solvedGet_(path) {
  try {
    var r = UrlFetchApp.fetch(SOLVED_AC + path, { "headers": { "Accept": "application/json" }, "muteHttpExceptions": true });
    if (r.getResponseCode() !== 200) { Logger.log("❌ solved.ac 응답 오류: HTTP " + r.getResponseCode() + " (" + path.split("?")[0] + ")"); return null; }
    return JSON.parse(r.getContentText());
  } catch (e) {
    Logger.log("❌ solved.ac 요청 실패: " + e.toString());
    return null;
  }
}

// solved.ac 레벨(1~30) ↔ 티어. 1 = 브론즈 5, 5 = 브론즈 1, 6 = 실버 5, … 30 = 루비 1
var TIERS_ = [["b", "브론즈"], ["s", "실버"], ["g", "골드"], ["p", "플래티넘"], ["d", "다이아몬드"], ["r", "루비"]];
function tierCode_(level) { return TIERS_[Math.floor((level - 1) / 5)][0] + (5 - (level - 1) % 5); }
function tierLabel_(level) {
  if (!level) return "티어 없음";
  return TIERS_[Math.floor((level - 1) / 5)][1] + " " + (5 - (level - 1) % 5);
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

// solved.ac 연결 확인: 다음에 보낼 백준 문제를 로그로만 보여 준다(전송·시트 변경 없음).
function testBaekjoon() {
  FORCE_TEST_ = true;
  var sheet = SpreadsheetApp.getActiveSpreadsheet().getSheetByName("Baekjoon");
  if (!sheet) { Logger.log("❌ 'Baekjoon' 탭이 없습니다."); return; }
  var p = nextBaekjoon_(sheet);
  Logger.log(p ? "✅ 다음 백준 문제: " + p.probNum + "번 " + p.title + " [" + p.tier + "] 맞힌 사람 " + p.d + "명"
               : "❌ 백준 문제를 고르지 못했습니다(위 로그 확인). 탭 A열에 문제 번호를 직접 적어 두면 그 문제를 보냅니다.");
}
