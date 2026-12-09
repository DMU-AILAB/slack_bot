// ============================================================
// 링커리어 공모전 수집 → 슬랙 전송 + 시트 기록
// 시트 열: A 수집시간 | B 공모전 제목 | C 주소 | D 시작일 | E 마감일 | F 주최
//         G 참가 대상 | H 시상 규모(만원) | I 혜택 | J 분야 | K 주최 유형 | L 접수 링크 | M 등록일
// 목록 API에는 마감일·주최·포스터만 있어서, 새 공고마다 상세 페이지(__NEXT_DATA__)를 한 번 읽어 D, G~M열을 채운다.
// 이미 쌓인 행은 backfillDetails()를 편집기에서 실행해 채운다(한 번에 BACKFILL_MAX건).
//
// 설정 (스크립트 속성: 프로젝트 설정 > 스크립트 속성)
//   SLACK_BOT_TOKEN   : (선택) 봇 토큰(xoxb-…). 채널 ID와 함께 있으면 웹훅 대신 봇 계정으로 게시한다
//   SLACK_CHANNEL_ID  : 봇 토큰으로 게시할 채널 ID (공모전 채널)
//   SLACK_CHANNEL_ID_TEST : (테스트 모드용) 봇 토큰으로 게시할 테스트 채널 ID
//   SLACK_WEBHOOK_URL : 봇 토큰이 없을 때 쓰는 슬랙 웹훅 주소 (코드에 직접 쓰지 않는다)
//   TEST_MODE              : (선택) "true"이면 테스트 모드. 아래 '테스트 모드' 참고
//   SLACK_WEBHOOK_URL_TEST : (테스트 모드용) 테스트 채널 웹훅 주소
//   SLACK_WEBHOOK_URL_ALERT: (선택) 수집 실패 알림을 받을 웹훅 주소. 없으면 스크립트 소유자에게 메일
// ============================================================

var SHEET_NAME = "시트1";               // 기록할 탭 이름. 없으면 활성 시트 사용
// 링커리어 카테고리 35(IT·과학·공학)에서 가져온 공고 중 제목에 아래 말이 있는 것만 보낸다.
var KEYWORDS_KO = ["인공지능", "데이터", "해커톤", "머신러닝", "딥러닝", "에이전트", "알고리즘", "코딩", "소프트웨어", "프로그래밍", "생성형", "로봇"]; // 부분 문자열 일치
var KEYWORDS_EN = ["AI", "LLM", "GPT", "ML", "SW", "Agent", "Hackathon", "Data", "Python", "Coding"];                  // 독립된 단어일 때만 일치 (TRAIN, MAIN 제외)
// 참가 대상(상세 페이지)이 모두 이 값들이면 대학생이 참가할 수 없는 공고로 보고 채널에 보내지 않는다(시트에는 기록).
// 대상이 비어 있으면(상세 읽기 실패) 보낸다. '직장인/일반인'은 대학생도 참가할 수 있어 보낸다.
var BELOW_COLLEGE = ["청소년", "어린이", "초등학생", "중학생", "고등학생", "중고등학생"];
var ALERT_AFTER_FAILS = 2;              // 연속 실패가 이 횟수가 되면 알림(이후 7회마다 다시)
var TEST_MAX_SEND = 3;                  // 테스트 모드에서 보내는 최신 공고 수
var SENT_IDS_KEEP = 200;                // 중복 방지용으로 기억할 ID 수
var BACKFILL_MAX = 40;                  // backfillDetails() 한 번에 상세를 읽을 최대 행 수
var HEADERS = ["수집시간", "공모전 제목", "주소", "시작일", "마감일", "주최", "참가 대상", "시상 규모(만원)", "혜택", "분야", "주최 유형", "접수 링크", "등록일"];

var LINKAREER_API_URL = "https://api.linkareer.com/graphql?operationName=ActivityList_Activities&variables=%7B%22filterBy%22%3A%7B%22status%22%3A%22OPEN%22%2C%22activityTypeID%22%3A%223%22%2C%22categoryIDs%22%3A%5B%2235%22%5D%2C%22simpleApplyFilter%22%3Anull%7D%2C%22pageSize%22%3A20%2C%22page%22%3A1%2C%22activityOrder%22%3A%7B%22field%22%3A%22CREATED_AT%22%2C%22direction%22%3A%22DESC%22%7D%7D&extensions=%7B%22persistedQuery%22%3A%7B%22version%22%3A1%2C%22sha256Hash%22%3A%222c08975fee8ab40c8a099c9a78adf8c4a9da63ce605f2cce4e49d4b26c99eba4%22%7D%7D";

// ===================== 메인 =====================
function fetchAndSendContestToSlack() {
  Logger.log("▶ 공모전 수집 시작");
  try {
    var target = getTarget_();
    if (!target) return;
    var testMode = isTestMode_();

    var sheet = getSheet_();
    if (!testMode) ensureHeaders_(sheet);
    var activities = fetchActivities_();
    if (activities === null) { if (!testMode) recordFailure_("링커리어 API 응답 오류(로그 확인)"); return; }
    if (!testMode) recordSuccess_();
    Logger.log("받은 공고 수: " + activities.length);

    // 이미 기록한 공고의 마감일·주최를 최신 값으로 맞춘다(주최 측이 마감을 연장하는 경우)
    if (!testMode) syncExistingRows_(sheet, activities);

    var matching = activities.filter(function (a) { return isMatch_(a.title || ""); });
    Logger.log("키워드 일치 공고 수: " + matching.length);
    if (matching.length === 0) return;

    var props = PropertiesService.getScriptProperties();
    var sentIds = JSON.parse(props.getProperty("sentIdsArray") || "[]");
    var sheetLinks = existingLinks_(sheet); // 속성이 지워져도 시트 기준으로 중복 방지
    var sentCount = 0;

    // 테스트 모드: 최신 N건을 중복 여부와 관계없이 테스트 웹훅으로만 보낸다
    var queue = (testMode ? matching.slice(0, TEST_MAX_SEND) : matching.slice()).reverse(); // 오래된 것부터
    for (var j = 0; j < queue.length; j++) {
      var c = queue[j];
      var link = "https://linkareer.com/activity/" + c.id;
      if (!testMode && (sentIds.indexOf(String(c.id)) !== -1 || sheetLinks[link])) continue;

      var title = c.title || "새로운 AI/데이터 공모전";
      var detail = fetchDetail_(c.id);           // 실패하면 빈 객체: 목록 API 값만으로 보낸다
      Utilities.sleep(1500);
      var dates = extractDates_(c, title);
      if (detail.start) dates.start = detail.start;
      var host = hostOf_(c);
      if (!forCollege_(detail.targets)) {
        Logger.log("⏭ 대학생 참가 불가(대상: " + detail.targets + ")라 전송 생략" + (testMode ? "" : ", 시트에만 기록") + ": " + title);
        if (!testMode) {
          sheet.appendRow([nowStr_(), title, link, dates.start, dates.end, host].concat(detailCols_(detail)));
          sentIds.push(String(c.id));
        }
        continue;
      }
      var ok = postSlack_(target, buildMessage_(c, title, link, dates.end, host, detail, testMode));
      if (!ok) continue; // 전송 실패 시 기록하지 않아 다음 실행에서 다시 시도

      if (!testMode) {
        sheet.appendRow([nowStr_(), title, link, dates.start, dates.end, host].concat(detailCols_(detail)));
        sentIds.push(String(c.id));
      }
      sentCount++;
      Logger.log("✅ 전송·기록: " + title + " | 마감 " + (dates.end || "-") + " | 주최 " + (host || "-"));
      Utilities.sleep(1500);
    }

    if (!testMode && sentIds.length) {
      if (sentIds.length > SENT_IDS_KEEP) sentIds = sentIds.slice(-SENT_IDS_KEEP);
      props.setProperty("sentIdsArray", JSON.stringify(sentIds));
    }
    Logger.log("■ 완료: 새로 보낸 공고 " + sentCount + "건");
  } catch (e) {
    Logger.log("❌ 에러: " + e.toString());
    if (!isTestMode_()) recordFailure_(e.toString());
  }
}

// ===================== 응답 필드 점검 (처음 한 번 직접 실행) =====================
// 첫 공고의 키와 값을 로그에 남겨 시작일/마감일 필드 이름을 확인한다.
function debugShowFields() {
  var activities = fetchActivities_();
  if (!activities || activities.length === 0) { Logger.log("공고가 없습니다."); return; }
  var node = activities[0];
  Logger.log("키 목록: " + Object.keys(node).join(", "));
  Object.keys(node).forEach(function (k) {
    var v = node[k];
    var s = (v !== null && typeof v === "object") ? JSON.stringify(v) : String(v);
    Logger.log(k + " = " + s.substring(0, 120));
  });
  var d = extractDates_(node, node.title || "");
  Logger.log("추출한 날짜 → 시작: " + (d.start || "(없음)") + " / 마감: " + (d.end || "(없음)") + " / 출처: " + d.source);
}

// ===================== 내부 함수 =====================
function getSheet_() {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  return ss.getSheetByName(SHEET_NAME) || ss.getActiveSheet();
}

function fetchActivities_() {
  var res = UrlFetchApp.fetch(LINKAREER_API_URL, {
    "method": "get",
    "headers": {
      "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
      "Accept": "*/*", "Referer": "https://linkareer.com/", "Origin": "https://linkareer.com"
    },
    "muteHttpExceptions": true
  });
  var code = res.getResponseCode();
  var json;
  try { json = JSON.parse(res.getContentText()); } catch (e) { Logger.log("❌ 응답 JSON 파싱 실패 (HTTP " + code + ")"); return null; }
  if (json.errors) {
    // persisted query 해시가 만료되면 여기로 온다
    Logger.log("❌ API 오류: " + JSON.stringify(json.errors).substring(0, 300));
    return null;
  }
  if (!json.data || !json.data.activities || !json.data.activities.nodes) {
    Logger.log("❌ 응답에 activities.nodes가 없습니다 (HTTP " + code + ")");
    return null;
  }
  return json.data.activities.nodes;
}

function isMatch_(title) {
  var hasKo = KEYWORDS_KO.some(function (k) { return title.indexOf(k) !== -1; });
  if (hasKo) return true;
  return KEYWORDS_EN.some(function (k) {
    return new RegExp("(^|[^A-Za-z])" + k + "([^A-Za-z]|$)", "i").test(title);
  });
}

function existingLinks_(sheet) {
  var map = {};
  var last = sheet.getLastRow();
  if (last < 2) return map;
  sheet.getRange(2, 3, last - 1, 1).getValues().forEach(function (r) { map[String(r[0])] = true; });
  return map;
}

// target: 웹훅 주소(문자열) 또는 {token, channel}(봇 계정으로 chat.postMessage) 또는 {webhook}
function postSlack_(target, payload) {
  try {
    if (target && target.token) {
      var body = JSON.parse(JSON.stringify(payload));
      body.channel = target.channel; body.unfurl_links = false; body.unfurl_media = false;
      var r = UrlFetchApp.fetch("https://slack.com/api/chat.postMessage", { "method": "post", "contentType": "application/json; charset=utf-8",
        "headers": { "Authorization": "Bearer " + target.token }, "payload": JSON.stringify(body), "muteHttpExceptions": true });
      var res = {};
      try { res = JSON.parse(r.getContentText()); } catch (e) { }
      if (r.getResponseCode() !== 200 || !res.ok) { Logger.log("❌ 슬랙 전송 실패(봇): HTTP " + r.getResponseCode() + " " + (res.error || "")); return false; }
      return true;
    }
    var url = typeof target === "string" ? target : target.webhook;
    var w = UrlFetchApp.fetch(url, { "method": "post", "contentType": "application/json", "payload": JSON.stringify(payload), "muteHttpExceptions": true });
    if (w.getResponseCode() !== 200) { Logger.log("❌ 슬랙 전송 실패: HTTP " + w.getResponseCode()); return false; }
    return true;
  } catch (e) { Logger.log("❌ 슬랙 전송 예외: " + e.toString()); return false; }
}

// 시작일/마감일을 API 응답에서 찾고, 없으면 제목의 (~M/D) 표기로 보완한다.
function extractDates_(node, title) {
  var start = "", end = "", source = "none";
  var startRe = /^(recruit)?(start|open)(at|date|time)?$/i;
  var endRe = /^(recruit)?(close|end|deadline)(at|date|time)?$/i;
  Object.keys(node).forEach(function (k) {
    if (!start && startRe.test(k)) start = toDateStr_(node[k]);
    if (!end && endRe.test(k)) end = toDateStr_(node[k]);
  });
  if (start || end) source = "api";
  if (!end) {
    var t = titleDeadline_(title);
    if (t) { end = t; source = "title"; }
  }
  return { start: start, end: end, source: source };
}

function toDateStr_(v) {
  if (v === null || v === undefined || v === "") return "";
  var d;
  if (Object.prototype.toString.call(v) === "[object Date]") d = v;
  else if (typeof v === "number") d = new Date(v < 1e12 ? v * 1000 : v);
  else d = new Date(String(v));
  if (isNaN(d.getTime())) return "";
  return Utilities.formatDate(d, "GMT+9", "yyyy-MM-dd");
}

// "(~11/20)" 형식. 수집 시점보다 이전 월이면 다음 해로 본다.
function titleDeadline_(title) {
  var m = String(title).match(/\(~\s*(\d{1,2})\/(\d{1,2})\)/);
  if (!m) return "";
  var now = new Date();
  var year = Number(Utilities.formatDate(now, "GMT+9", "yyyy"));
  var curMonth = Number(Utilities.formatDate(now, "GMT+9", "M"));
  var month = Number(m[1]), day = Number(m[2]);
  if (month < curMonth) year += 1;
  return year + "-" + ("0" + month).slice(-2) + "-" + ("0" + day).slice(-2);
}

// ===================== 마감일·주최 동기화 / 실패 알림 =====================
function hostOf_(node) {
  return String(node.organizationName || "").replace(/\s+/g, " ").trim();
}

// 시트에 있는 공고 중 API(최신 20건)에 다시 나타난 것의 마감일·주최를 갱신한다.
// 제목의 (~M/D) 추정값으로는 덮어쓰지 않고, API가 준 마감일(recruitCloseAt)만 쓴다.
function syncExistingRows_(sheet, activities) {
  var last = sheet.getLastRow();
  if (last < 2) return;
  if (!sheet.getRange(1, 6).getValue()) sheet.getRange(1, 6).setValue("주최");
  var rows = sheet.getRange(2, 1, last - 1, 6).getValues();
  var byLink = {};
  rows.forEach(function (r, i) { byLink[String(r[2])] = { row: i + 2, end: toDateStr_(r[4]), host: String(r[5] || "") }; });
  var changed = 0;
  activities.forEach(function (a) {
    var cur = byLink["https://linkareer.com/activity/" + a.id];
    if (!cur) return;
    var d = extractDates_(a, a.title || "");
    if (d.source === "api" && d.end && d.end !== cur.end) {
      sheet.getRange(cur.row, 5).setValue(d.end);
      Logger.log("🔁 마감일 갱신: " + a.title + " " + (cur.end || "-") + " → " + d.end);
      changed++;
    }
    var h = hostOf_(a);
    if (h && !cur.host) { sheet.getRange(cur.row, 6).setValue(h); changed++; }
  });
  if (changed) Logger.log("시트 갱신 " + changed + "건");
}

// 참가 대상 문자열("청소년, 대학생")에 대학생이 참가할 수 있는 값이 하나라도 있으면 true. 비어 있으면 true.
function forCollege_(targets) {
  var list = String(targets || "").split(",").map(function (x) { return x.trim(); }).filter(function (x) { return x; });
  if (!list.length) return true;
  return list.some(function (x) { return BELOW_COLLEGE.indexOf(x) === -1; });
}

// ===================== 상세 페이지 =====================
// 링커리어 공고 페이지의 __NEXT_DATA__(Apollo 상태)에서 목록 API에 없는 값을 꺼낸다. 실패하면 빈 객체.
function fetchDetail_(id) {
  try {
    var res = UrlFetchApp.fetch("https://linkareer.com/activity/" + id, {
      "headers": { "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36", "Referer": "https://linkareer.com/" },
      "muteHttpExceptions": true
    });
    if (res.getResponseCode() !== 200) { Logger.log("상세 페이지 HTTP " + res.getResponseCode() + ": " + id); return {}; }
    var m = res.getContentText().match(/<script id="__NEXT_DATA__"[^>]*>([\s\S]*?)<\/script>/);
    if (!m) { Logger.log("상세 페이지에 __NEXT_DATA__ 없음: " + id); return {}; }
    var state = JSON.parse(m[1]).props.pageProps.__APOLLO_STATE__;
    var a = state["Activity:" + id];
    if (!a) { Logger.log("상세 페이지에 공고 데이터 없음: " + id); return {}; }
    var names = function (refs) {
      return (refs || []).map(function (r) { var o = r && r.__ref ? state[r.__ref] : null; return o && o.name ? o.name : ""; })
                         .filter(function (x) { return x; });
    };
    var prize = "";
    (a.integers || []).forEach(function (r) {
      var o = r && r.__ref ? state[r.__ref] : null;
      var t = o && o.type && o.type.__ref ? state[o.type.__ref] : null;
      if (o && t && t.name === "시상 규모" && Number(o.integer) > 0) prize = Number(o.integer);
    });
    var benefits = names(a.benefits).filter(function (x) { return x !== "기타"; });
    if (a.additionalBenefit) benefits.push(String(a.additionalBenefit).replace(/\s+/g, " ").trim());
    var apply = String(a.applyDetail || "");
    return {
      start: toDateStr_(a.recruitStartAt),
      end: toDateStr_(a.recruitCloseAt),
      targets: names(a.targets).join(", "),
      prize: prize,
      benefits: benefits.join(", "),
      interests: names(a.interests).join(", "),
      orgType: String(a.organizationType || ""),
      applyUrl: /^https?:\/\//.test(apply) ? apply : String(a.homepageURL || ""),
      createdAt: a.createdAt ? Utilities.formatDate(new Date(Number(a.createdAt)), "GMT+9", "yyyy-MM-dd HH:mm") : ""
    };
  } catch (e) {
    Logger.log("상세 페이지 읽기 실패(" + id + "): " + e.toString());
    return {};
  }
}

// 이미 쌓인 행 중 G열(참가 대상)이 빈 행을 최근 것부터 BACKFILL_MAX건 채운다(비어 있으면 시작일·마감일도). 편집기에서 직접 실행. 남으면 다시 실행.
function backfillDetails() {
  var sheet = getSheet_();
  ensureHeaders_(sheet);
  var last = sheet.getLastRow();
  if (last < 2) return;
  var rows = sheet.getRange(2, 1, last - 1, HEADERS.length).getValues();
  var done = 0, left = 0;
  for (var i = rows.length - 1; i >= 0; i--) {
    var r = rows[i];
    var m = String(r[2]).match(/\/activity\/(\d+)/);
    if (!m || r[6]) continue;                  // 이미 채운 행
    if (done >= BACKFILL_MAX) { left++; continue; }
    var d = fetchDetail_(m[1]);
    Utilities.sleep(1500);
    if (!d.targets && !d.start) continue;      // 지워진 공고 등: 건너뜀
    var rowNo = i + 2;
    if (!r[3] && d.start) sheet.getRange(rowNo, 4).setValue(d.start);
    if (!r[4] && d.end) sheet.getRange(rowNo, 5).setValue(d.end);       // 목록 API에 마감일이 없던 예전 행
    sheet.getRange(rowNo, 7, 1, HEADERS.length - 6).setValues([detailCols_(d)]);
    done++;
  }
  Logger.log("■ 상세 보완 " + done + "건" + (left ? ", 남은 행 " + left + "건(다시 실행)" : ""));
}

// 1행 머리글 중 빈 칸만 채운다(기존 A~F 이름은 그대로). 모두 있으면 쓰지 않는다.
// 상세 값 → 시트 G~M열(HEADERS 순서). 새 공고 기록과 기존 행 채우기가 함께 쓴다
function detailCols_(d) {
  return [d.targets || "", d.prize || "", d.benefits || "", d.interests || "", d.orgType || "", d.applyUrl || "", d.createdAt || ""];
}

function ensureHeaders_(sheet) {
  var cur = (sheet.getRange(1, 1, 1, HEADERS.length).getValues()[0]) || [];
  var missing = HEADERS.some(function (h, i) { return !cur[i]; });
  if (!missing) return;
  sheet.getRange(1, 1, 1, HEADERS.length).setValues([HEADERS.map(function (h, i) { return cur[i] || h; })]);
}

function nowStr_() { return Utilities.formatDate(new Date(), "GMT+9", "yyyy-MM-dd HH:mm"); }

// ===================== 슬랙 메시지 =====================
// 제목 → 포스터(크게) → 마감·대상 / 시상·주최(이름표를 굵게 한 2열 칸, 줄마다 섹션) → 버튼. 값이 없는 칸은 뺀다.
// test: 제목 앞에 테스트 표시
function buildMessage_(c, title, link, end, host, d, test) {
  var t = (test ? "🧪 [TEST] " : "") + displayTitle_(title);
  var left = daysLeft_(end);
  var info = [];   // [이름, 값]
  var dday = left === null ? "" : left > 3 ? "D-" + left : left > 0 ? "D-" + left + " 마감 임박" : left === 0 ? "오늘 마감" : "마감됨";
  if (end) info.push(["마감", dayLabel_(end)]);
  var who = targetLabel_(d.targets);
  if (who) info.push(["대상", who]);
  var prize = [d.prize ? "총 " + wonLabel_(d.prize) : "", d.benefits || ""].filter(function (x) { return x; }).join(" · ");
  if (prize) info.push(["시상", prize]);
  if (host) info.push(["주최", host]);

  var blocks = [{ "type": "section", "text": { "type": "mrkdwn", "text": "*" + t + "*" + (dday ? "  `" + dday + "`" : "") } }];   // 디데이는 제목 옆에
  if (c.thumbnailImage && c.thumbnailImage.url) blocks.push({ "type": "image", "image_url": c.thumbnailImage.url, "alt_text": "공모전 포스터" });
  // 두 칸씩 따로 섹션으로: 한 섹션의 fields 줄 사이는 간격이 없어 붙어 보이고, 섹션 사이에는 슬랙이 간격을 둔다
  for (var i = 0; i < info.length; i += 2) {
    blocks.push({ "type": "section", "fields": info.slice(i, i + 2).map(function (x) { return { "type": "mrkdwn", "text": "*" + x[0] + "*\n" + x[1] }; }) });
  }
  var buttons = [{ "type": "button", "text": { "type": "plain_text", "text": "상세 내용 보기" }, "url": link, "action_id": "open_detail" }];
  if (d.applyUrl && d.applyUrl !== link) buttons.push({ "type": "button", "text": { "type": "plain_text", "text": "접수 페이지" }, "url": d.applyUrl, "action_id": "open_apply" });
  blocks.push({ "type": "actions", "elements": buttons });
  return {
    // text는 알림 미리보기와 conversations.history에서 읽는 대체 문구 (봇 수집용)
    "text": [t + (dday ? " (" + dday + ")" : "")].concat(info.map(function (x) { return x[0] + " " + x[1].replace(/\*/g, ""); })).join("\n") + "\n" + link,
    "blocks": blocks
  };
}

// 표시용 제목: 끝의 (~M/D)와 『』「」 괄호, 맨 앞 [주최] 꼬리표를 뗀다. 시트에는 원래 제목을 그대로 기록한다.
function displayTitle_(t) {
  var s = String(t).replace(/\s*\(~\s*\d{1,2}\/\d{1,2}\)\s*$/, "").replace(/[『』「」]/g, "");
  var body = s.replace(/^\s*(\[[^\]]{1,30}\]\s*)+/, "");
  return (body.length >= 6 ? body : s).replace(/\s+/g, " ").trim();
}

function targetLabel_(t) {
  return String(t || "").replace(/대상\s*제한\s*없음/, "누구나");
}

function wonLabel_(man) {
  var n = Number(man);
  var eok = Math.floor(n / 10000), rest = n % 10000;
  var parts = [];
  if (eok) parts.push(eok.toLocaleString() + "억");
  if (rest) parts.push(rest.toLocaleString() + "만");
  return parts.join(" ") + " 원";
}

function daysLeft_(end) {
  var m = String(end || "").match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!m) return null;
  var t = Utilities.formatDate(new Date(), "GMT+9", "yyyy-MM-dd").split("-");
  return Math.round((Date.UTC(+m[1], +m[2] - 1, +m[3]) - Date.UTC(+t[0], +t[1] - 1, +t[2])) / 86400000);
}

function dayLabel_(end) {
  var m = String(end).match(/^(\d{4})-(\d{2})-(\d{2})$/);
  var wd = ["일", "월", "화", "수", "목", "금", "토"][new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])).getUTCDay()];
  var thisYear = Utilities.formatDate(new Date(), "GMT+9", "yyyy");
  return (m[1] !== thisYear ? m[1] + "/" : "") + m[2] + "/" + m[3] + "(" + wd + ")";
}

function recordSuccess_() {
  var props = PropertiesService.getScriptProperties();
  if (props.getProperty("failCount")) props.deleteProperty("failCount");
}

// 링커리어가 쿼리 해시를 만료시키거나 응답 형식이 바뀌면 조용히 멈추기 쉬워서, 연속 실패 시 알려 준다.
function recordFailure_(reason) {
  var props = PropertiesService.getScriptProperties();
  var n = Number(props.getProperty("failCount") || "0") + 1;
  props.setProperty("failCount", String(n));
  Logger.log("⚠ 연속 실패 " + n + "회: " + reason);
  if (n !== ALERT_AFTER_FAILS && !(n > ALERT_AFTER_FAILS && (n - ALERT_AFTER_FAILS) % 7 === 0)) return;
  var msg = "⚠ 공모전 수집이 " + n + "회 연속 실패했습니다. 원인: " + String(reason).substring(0, 200) +
            "\n링커리어 API 쿼리 해시(persistedQuery) 만료나 응답 형식 변경일 수 있습니다. Apps Script 실행 로그를 확인해 주세요.";
  var alertHook = props.getProperty("SLACK_WEBHOOK_URL_ALERT");
  if (alertHook) { postSlack_(alertHook, { "text": msg }); return; }
  try { MailApp.sendEmail(Session.getEffectiveUser().getEmail(), "[공모전 수집] 연속 실패", msg); }
  catch (e) { Logger.log("알림 메일 전송 실패: " + e.toString()); }
}

// ===================== 테스트 모드 =====================
// 편집기에서 testFetchAndSendContestToSlack() 를 실행하면 속성을 바꾸지 않고도 테스트 모드로 1회 실행된다.
// (또는 스크립트 속성 TEST_MODE=true) SLACK_WEBHOOK_URL_TEST(테스트 채널 웹훅)로만 보내고,
// 시트 기록, 중복 방지 기록, '완료' 표시를 하지 않는다. 운영 데이터가 바뀌지 않는다.
var FORCE_TEST_ = false;   // test… 함수가 true로 켠다(실행이 끝나면 사라지므로 운영 실행에는 영향 없음)
function isTestMode_() {
  return FORCE_TEST_ || PropertiesService.getScriptProperties().getProperty("TEST_MODE") === "true";
}

// 보낼 곳: 봇 토큰과 채널 ID가 있으면 봇 계정({token, channel}), 없으면 웹훅({webhook}). 테스트 모드는 테스트 채널로만.
function getTarget_() {
  var props = PropertiesService.getScriptProperties();
  var test = isTestMode_();
  var token = props.getProperty("SLACK_BOT_TOKEN");
  var chKey = test ? "SLACK_CHANNEL_ID_TEST" : "SLACK_CHANNEL_ID";
  var channel = props.getProperty(chKey);
  if (token && channel) {
    if (test) Logger.log("🧪 TEST_MODE: 테스트 채널로만 전송하고 시트·기록·완료 표시는 변경하지 않습니다.");
    return { token: token, channel: channel };
  }
  if (token) Logger.log("⚠ SLACK_BOT_TOKEN은 있지만 " + chKey + "이(가) 없어 웹훅으로 보냅니다.");
  var key = test ? "SLACK_WEBHOOK_URL_TEST" : "SLACK_WEBHOOK_URL";
  var url = props.getProperty(key);
  if (!url) { Logger.log("❌ 스크립트 속성 " + key + "이(가) 설정되지 않았습니다."); return null; }
  if (test) Logger.log("🧪 TEST_MODE: 테스트 웹훅으로만 전송하고 시트·기록·완료 표시는 변경하지 않습니다.");
  return { webhook: url };
}

// 편집기 함수 목록에서 골라 실행하는 테스트 진입점: 테스트 웹훅으로만 보내고 시트·기록·완료 표시를 바꾸지 않는다.
// 사전 조건: 스크립트 속성 SLACK_CHANNEL_ID_TEST(+SLACK_BOT_TOKEN) 또는 SLACK_WEBHOOK_URL_TEST
function testFetchAndSendContestToSlack() {
  FORCE_TEST_ = true;
  fetchAndSendContestToSlack();
}
