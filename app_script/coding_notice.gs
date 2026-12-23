// ============================================================
// 코딩테스트 문제 목록 ↔ 봇 연결 (웹 앱). 슬랙 게시는 봇이 한다(src/coding/notice.py).
// 이 스크립트는 슬랙에 보내지 않는다. 봇이 웹 앱(doPost)으로
//   - action "list" {tab: "1년"}: 플랫폼별로 그 연차 탭의 행을 위에서부터 모두 받아 가고(보낼 문제는 봇이 고른다),
//   - action "done" {items: [{tab, platform, num, mark}]}: 보낸 문제를 알리면 그 탭 F열에 mark('완료 2027' 등)를 적는다.
// 보낸 문제의 기준 기록은 봇(NAS)에 기수 채널·연도별로 있다. 시트 F열은 사람이 보는 표시이고, '건너뜀'이라고 적은 문제는 봇이 보내지 않는다.
//
// 기수별 채널(#코딩테스트-{n}기): 채널마다 입학 연도에 '1년' 탭(입문), 다음 해 '2년'(초급), 그다음 해 '3년'(중급)을 보내고 멈춘다.
// 한 해에는 채널마다 다른 탭을 쓰므로 F열 표시는 겹치지 않는다(연도를 함께 적는다).
//   'Programmers N년' 탭: A 문제번호 | B 제목 | C 티어 | D 참여 인원 | E 정답률 | F 완료여부
//   'SWEA N년' 탭       : A 문제번호 | B 제목 | C 티어(D1~D8) | D 참여 인원 | E 정답률 | F 완료여부 | G 해시코드
//   'Baekjoon N년' 탭   : A 문제번호 | B 제목 | C 티어(sprout, B5, S3 …) | D 태그 | E 맞힌 사람 | F 완료여부
// '… 원본' 탭은 읽지 않는다.
//
// 설정(한 번만):
//   - 웹 앱으로 배포(실행: 나, 액세스: 모든 사용자)하고 그 주소를 봇 .env의 CODING_HOOK_URL에 넣는다.
//     코드를 고친 뒤에는 같은 배포 ID로 다시 배포해야(clasp deploy -i <ID>) 주소가 바뀌지 않는다.
//   - 토큰: 봇 .env의 CODING_HOOK_TOKEN(32자 이상)을, 아직 등록된 토큰이 없을 때 처음 들어온 요청이 등록한다.
//     바꾸려면 스크립트 속성 CODING_HOOK_TOKEN을 지우고 봇에서 다시 요청한다.
// ============================================================

// ===================== 편집기에서 실행하는 함수 =====================
//   showNextProblems    연차 탭마다 첫 문제를 로그로 확인(시트 변경 없음)
//   stopCodingNotices   남아 있는 시간 트리거를 지움(슬랙 게시는 봇이 하므로 시간 트리거가 필요 없다)

var PLATFORMS = [
  { key: "programmers", label: "프로그래머스", prefix: "Programmers", cols: 6 },
  { key: "swea", label: "SWEA", prefix: "SWEA", cols: 7 },
  { key: "baekjoon", label: "백준", prefix: "Baekjoon", cols: 6 }
];
var YEARS = ["1년", "2년", "3년"];
var DONE_COL = 6;          // F열: 완료여부
var MIN_TOKEN_LEN = 32;

function out_(o) { return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON); }

function doPost(e) {
  var p = PropertiesService.getScriptProperties(), token = p.getProperty("CODING_HOOK_TOKEN"), body = {};
  try { body = JSON.parse((e && e.postData && e.postData.contents) || "{}"); } catch (x) { body = {}; }
  if (!token && typeof body.token === "string" && body.token.length >= MIN_TOKEN_LEN) {   // 처음 들어온 요청의 토큰을 등록
    token = body.token;
    p.setProperty("CODING_HOOK_TOKEN", token);
  }
  if (!token || body.token !== token) return out_({ ok: false, error: "bad token" });
  if (body.action === "list") {
    if (YEARS.indexOf(body.tab) === -1) return out_({ ok: false, error: "bad tab" });
    return out_({ ok: true, platforms: listTab_(body.tab) });
  }
  if (body.action === "done") return out_(markDone_(body.items || []));
  return out_({ ok: false, error: "unknown action" });
}

// 그 연차 탭('1년' …)의 행 전부를 플랫폼별로(위에서부터). 탭이 없는 플랫폼은 null.
function listTab_(tab) {
  var book = SpreadsheetApp.getActiveSpreadsheet(), res = {};
  PLATFORMS.forEach(function (pf) {
    var sheet = book.getSheetByName(pf.prefix + " " + tab);
    if (!sheet) { Logger.log("❌ 시트 '" + pf.prefix + " " + tab + "'를 찾을 수 없습니다."); res[pf.key] = null; return; }
    var rows = [];
    if (sheet.getLastRow() >= 2) {
      var data = sheet.getRange(2, 1, sheet.getLastRow() - 1, pf.cols).getValues();
      for (var i = 0; i < data.length; i++) {
        var r = data[i];
        if (r[0] === "" || r[0] === null) continue;
        rows.push({ row: i + 2, num: String(r[0]).trim(), title: String(r[1]), tier: String(r[2]), d: r[3], e: r[4],
                    f: String(r[DONE_COL - 1] || ""), hash: pf.cols >= 7 ? String(r[6] || "") : "" });
      }
    }
    res[pf.key] = rows;
  });
  return res;
}

// [{tab, platform, num, mark}] → '<사이트> <tab>' 탭에서 그 번호의 행 F열에 mark(없으면 '완료'). 찾지 못한 것은 notfound로 돌려준다.
function markDone_(items) {
  var book = SpreadsheetApp.getActiveSpreadsheet(), marked = [], notfound = [], cache = {};
  items.forEach(function (it) {
    var pf = PLATFORMS.filter(function (x) { return x.key === it.platform; })[0];
    var name = pf && YEARS.indexOf(it.tab) !== -1 ? pf.prefix + " " + it.tab : null;
    var sheet = name && book.getSheetByName(name);
    if (!sheet || sheet.getLastRow() < 2) { notfound.push(it); return; }
    if (!cache[name]) cache[name] = sheet.getRange(2, 1, sheet.getLastRow() - 1, 1).getValues();
    var nums = cache[name], num = String(it.num).trim();
    for (var i = 0; i < nums.length; i++) {
      if (String(nums[i][0]).trim() === num) {
        sheet.getRange(i + 2, DONE_COL).setValue(String(it.mark || "완료"));
        marked.push(it);
        Logger.log("✅ " + name + " " + num + " " + (it.mark || "완료") + "(" + (i + 2) + "행)");
        return;
      }
    }
    notfound.push(it);
  });
  return { ok: true, marked: marked, notfound: notfound };
}

function showNextProblems() {
  YEARS.forEach(function (tab) {
    var res = listTab_(tab);
    PLATFORMS.forEach(function (pf) {
      var r = res[pf.key];
      Logger.log(r === null ? "❌ " + pf.prefix + " " + tab + ": 탭 없음" : r.length ? "▶ " + pf.prefix + " " + tab + " 첫 문제: " + r[0].num + "번 " + r[0].title + " [" + r[0].tier + "]" : "⚠ " + pf.prefix + " " + tab + ": 비어 있음");
    });
  });
}

// ===================== 남은 시간 트리거 정리 =====================
// 아래 이름을 부르는 시간 트리거가 남아 있으면 슬랙에 보내지 않고 트리거를 지운다(게시는 봇이 한다).
var TRIGGER_FNS_ = ["sendCodingProblem", "sendDailyProgrammers", "sendDailySWEA"];

function sendCodingProblem() {
  Logger.log("ℹ 코딩 문제는 이제 봇이 보냅니다. 남은 시간 트리거를 지웁니다.");
  stopCodingNotices();
}
function sendDailyProgrammers() { sendCodingProblem(); }
function sendDailySWEA() { sendCodingProblem(); }

function stopCodingNotices() {
  var n = 0;
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getEventType() === ScriptApp.EventType.CLOCK && TRIGGER_FNS_.indexOf(t.getHandlerFunction()) !== -1) { ScriptApp.deleteTrigger(t); n++; }
  });
  Logger.log("⏸ 시간 트리거 " + n + "개를 지웠습니다.");
  return n;
}
