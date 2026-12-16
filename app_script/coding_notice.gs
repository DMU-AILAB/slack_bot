// ============================================================
// 코딩테스트 문제 목록 ↔ 봇 연결 (웹 앱). 슬랙 게시는 봇이 한다(src/coding/notice.py).
// 이 스크립트는 슬랙에 보내지 않는다. 봇이 웹 앱(doPost)으로
//   - action "list": 플랫폼별로 '완료'가 아닌 앞쪽 행들을 받아 가고(보낼 문제는 봇이 고른다),
//   - action "done": 보낸 문제를 알리면 해당 탭 F열에 '완료'를 적는다.
// 보낸 문제의 기준 기록은 봇(NAS)에 있다. 시트의 '완료'는 사람이 보기 위한 표시이고, 사람이 미리 '완료'를 적으면 그 문제는 건너뛴다.
//
// 스프레드시트 한 파일의 플랫폼별 전송 탭은 학년마다 하나씩이다(1학년 입문 → 2학년 초급 → 3학년 중급, 탭마다 165문제).
// 웹 앱은 '<사이트> 1학년' → '2학년' → '3학년' 탭을 차례로 이어서 읽는다. '… 원본' 탭은 읽지 않는다.
//   'Programmers N학년' 탭: A 문제번호 | B 제목 | C 티어 | D 참여 인원 | E 정답률 | F 완료여부
//   'SWEA N학년' 탭       : A 문제번호 | B 제목 | C 티어(D1~D8) | D 참여 인원 | E 정답률 | F 완료여부 | G 해시코드
//   'Baekjoon N학년' 탭   : A 문제번호 | B 제목 | C 티어(sprout, B5, S3 …) | D 태그 | E 맞힌 사람 | F 완료여부
//
// 설정(한 번만):
//   - 웹 앱으로 배포(실행: 나, 액세스: 모든 사용자)하고 그 주소를 봇 .env의 CODING_HOOK_URL에 넣는다.
//     코드를 고친 뒤에는 같은 배포 ID로 다시 배포해야(clasp deploy -i <ID>) 주소가 바뀌지 않는다.
//   - 토큰: 봇 .env의 CODING_HOOK_TOKEN(32자 이상)을, 아직 등록된 토큰이 없을 때 처음 들어온 요청이 등록한다.
//     바꾸려면 스크립트 속성 CODING_HOOK_TOKEN을 지우고 봇에서 다시 요청한다.
// ============================================================

// ===================== 편집기에서 실행하는 함수 =====================
//   showNextProblems    플랫폼별 다음 문제를 로그로 확인(시트 변경 없음)
//   stopCodingNotices   예전 발송 트리거를 지움(이제 봇이 보내므로 시간 트리거가 필요 없다)

var PLATFORMS = [
  { key: "programmers", label: "프로그래머스", sheet: "Programmers", cols: 6 },
  { key: "swea", label: "SWEA", sheet: "SWEA", cols: 7 },
  { key: "baekjoon", label: "백준", sheet: "Baekjoon", cols: 6 }
];
var YEARS = ["1학년", "2학년", "3학년"];   // 이 순서로 이어서 보낸다

// 플랫폼의 학년 탭들(있는 것만, 순서대로). 하나도 없으면 빈 배열.
function yearSheets_(book, pf) {
  return YEARS.map(function (y) { return book.getSheetByName(pf.sheet + " " + y); }).filter(function (sh) { return sh; });
}
var DONE_COL = 6;          // F열: 완료여부
var MIN_TOKEN_LEN = 32;
var LIST_MAX = 50;

function out_(o) { return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON); }

function doPost(e) {
  var p = PropertiesService.getScriptProperties(), token = p.getProperty("CODING_HOOK_TOKEN"), body = {};
  try { body = JSON.parse((e && e.postData && e.postData.contents) || "{}"); } catch (x) { body = {}; }
  if (!token && typeof body.token === "string" && body.token.length >= MIN_TOKEN_LEN) {   // 처음 들어온 요청의 토큰을 등록
    token = body.token;
    p.setProperty("CODING_HOOK_TOKEN", token);
  }
  if (!token || body.token !== token) return out_({ ok: false, error: "bad token" });
  if (body.action === "list") return out_({ ok: true, platforms: listAll_(Math.min(Number(body.limit) || 20, LIST_MAX)) });
  if (body.action === "done") return out_(markDone_(body.items || []));
  return out_({ ok: false, error: "unknown action" });
}

// 플랫폼별로 '완료'가 아닌 앞쪽 행을 limit개까지(1학년 탭부터 이어서). 학년 탭이 하나도 없으면 null.
function listAll_(limit) {
  var book = SpreadsheetApp.getActiveSpreadsheet(), res = {};
  PLATFORMS.forEach(function (pf) {
    var sheets = yearSheets_(book, pf);
    if (!sheets.length) { Logger.log("❌ '" + pf.sheet + " 1학년' 같은 학년 탭을 찾을 수 없습니다."); res[pf.key] = null; return; }
    var rows = [];
    sheets.forEach(function (sheet) {
      if (rows.length >= limit || sheet.getLastRow() < 2) return;
      var data = sheet.getRange(2, 1, sheet.getLastRow() - 1, pf.cols).getValues();
      for (var i = 0; i < data.length && rows.length < limit; i++) {
        var r = data[i];
        if (r[0] === "" || r[0] === null || String(r[DONE_COL - 1]).trim() === "완료") continue;
        rows.push({ sheet: sheet.getName(), row: i + 2, num: String(r[0]).trim(), title: String(r[1]), tier: String(r[2]), d: r[3], e: r[4], hash: pf.cols >= 7 ? String(r[6] || "") : "" });
      }
    });
    res[pf.key] = rows;
  });
  return res;
}

// [{platform, num}] → 그 플랫폼의 학년 탭(1학년부터)에서 그 번호의 첫 행 F열에 '완료'. 찾지 못한 것은 notfound로 돌려준다.
function markDone_(items) {
  var book = SpreadsheetApp.getActiveSpreadsheet(), marked = [], notfound = [], cache = {};
  items.forEach(function (it) {
    var pf = PLATFORMS.filter(function (x) { return x.key === it.platform; })[0];
    if (!pf) { notfound.push(it); return; }
    if (!cache[pf.key]) cache[pf.key] = yearSheets_(book, pf).filter(function (sh) { return sh.getLastRow() >= 2; })
      .map(function (sh) { return { sheet: sh, nums: sh.getRange(2, 1, sh.getLastRow() - 1, 1).getValues() }; });
    var num = String(it.num).trim();
    for (var k = 0; k < cache[pf.key].length; k++) {
      var t = cache[pf.key][k];
      for (var i = 0; i < t.nums.length; i++) {
        if (String(t.nums[i][0]).trim() === num) {
          t.sheet.getRange(i + 2, DONE_COL).setValue("완료");
          marked.push(it);
          Logger.log("✅ " + pf.label + " " + num + " 완료 표시(" + t.sheet.getName() + " " + (i + 2) + "행)");
          return;
        }
      }
    }
    notfound.push(it);
  });
  return { ok: true, marked: marked, notfound: notfound };
}

function showNextProblems() {
  var res = listAll_(1);
  PLATFORMS.forEach(function (pf) {
    var r = res[pf.key];
    Logger.log(r === null ? "❌ " + pf.label + ": 탭 없음" : r.length ? "▶ " + pf.label + " 다음: " + r[0].num + "번 " + r[0].title + " [" + r[0].tier + "] (" + r[0].sheet + " " + r[0].row + "행)" : "⚠ " + pf.label + ": 남은 문제 없음");
  });
}

// ===================== 예전 발송 트리거 정리 =====================
// 예전에는 이 스크립트가 매일 9시대에 슬랙으로 보냈다. 남아 있는 트리거가 불러도 보내지 않고 트리거를 지운다.
var TRIGGER_FNS_ = ["sendCodingProblem", "sendDailyProgrammers", "sendDailySWEA"];

function sendCodingProblem() {
  Logger.log("ℹ 코딩 문제는 이제 봇이 보냅니다. 남은 시간 트리거를 지웁니다.");
  stopCodingNotices();
}
function sendDailyProgrammers() { sendCodingProblem(); }

function stopCodingNotices() {
  var n = 0;
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getEventType() === ScriptApp.EventType.CLOCK && TRIGGER_FNS_.indexOf(t.getHandlerFunction()) !== -1) { ScriptApp.deleteTrigger(t); n++; }
  });
  Logger.log("⏸ 시간 트리거 " + n + "개를 지웠습니다.");
  return n;
}
