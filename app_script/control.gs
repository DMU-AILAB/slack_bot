// ============================================================
// 봇 제어판(구글 시트 'AILAB 봇 제어판'의 '제어' 탭) 스위치 확인. 공모전·코딩·뉴스 프로젝트에 함께 올린다(deploy.sh).
//   제어 탭: A 키 | B 항목 | C 켜짐(체크박스) | D 설명
//   emergency_stop 이 체크되어 있으면 모든 키가 꺼진 것으로 본다.
// 제어판 ID는 deploy.sh가 올릴 때 넣는다(저장소에는 비워 둔다). 스크립트 속성 CONTROL_SHEET_ID가 있으면 그것이 우선.
// ID가 없으면(제어판을 쓰지 않음) 스위치 없이 늘 켜진 것으로 동작한다. ID가 있는데 읽지 못하면 안전하게 '꺼짐'으로 본다(다음 실행 때 다시 확인).
// ============================================================

var CONTROL_SHEET_ID_ = "";
var CONTROL_TAB_ = "제어";

function controlSheetId_() {
  return PropertiesService.getScriptProperties().getProperty("CONTROL_SHEET_ID") || CONTROL_SHEET_ID_;
}

// 키 → true/false 표. 제어판을 쓰지 않으면 null.
function readControl_() {
  var id = controlSheetId_();
  if (!id) return null;
  var rows = SpreadsheetApp.openById(id).getSheetByName(CONTROL_TAB_).getDataRange().getValues();
  var out = {};
  for (var i = 1; i < rows.length; i++) {
    var key = String(rows[i][0]).trim();
    if (key) out[key] = rows[i][2] === true || String(rows[i][2]).toUpperCase() === "TRUE";
  }
  return out;
}

// 이 작업(key)을 해도 되는가. 안 되면 이유를 로그에 남긴다.
function controlAllows_(key) {
  var c;
  try {
    c = readControl_();
  } catch (e) {
    Logger.log("⏸ 제어판을 읽지 못해 이번 실행은 건너뜁니다(다음 실행 때 다시 확인): " + e);
    return false;
  }
  if (c === null) return true;
  if (c.emergency_stop) { Logger.log("⏸ 제어판: 비상정지가 켜져 있어 건너뜁니다."); return false; }
  if (!(key in c)) { Logger.log("⏸ 제어판에 '" + key + "' 행이 없어 건너뜁니다."); return false; }
  if (!c[key]) { Logger.log("⏸ 제어판: '" + key + "'가 꺼져 있어 건너뜁니다."); return false; }
  return true;
}

// 편집기에서 실행: 제어판을 읽어 각 스위치 상태를 로그로 보여 준다(연결 확인용).
function showControl() {
  var id = controlSheetId_();
  if (!id) { Logger.log("제어판 ID가 없습니다(제어판을 쓰지 않는 상태)."); return; }
  var c = readControl_();
  Object.keys(c).forEach(function (k) { Logger.log(k + " = " + (c[k] ? "켜짐" : "꺼짐")); });
}
