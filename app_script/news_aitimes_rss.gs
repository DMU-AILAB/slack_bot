// ============================================================
// AI 뉴스 수집(인공지능신문 · AI타임스 · GeekNews + 기타 8개 매체) → 스프레드시트 한 파일의 탭에 기록 (+선택: 슬랙 전송)
// 탭: 매체마다 하나('인공지능신문' · 'AI TIMES' · 'GeekNews' · 'AI포스트' · … , 없으면 만든다). 열은 모두 같다:
//   A 수집시간 | B 기사 제목 | C 주소 | D 요약(RSS 설명) | E 발행시각
// 기타 매체(OTHER_FEEDS)는 봇의 RSS 수집(src/sources/feeds.py FEEDS)과 같은 목록이다. AI 전문지가 아닌 곳은 AI 관련 기사만 적는다.
// 새 기사는 모두 시트에 기록한다. 슬랙에는 기본으로 올리지 않는다(MAX_SLACK_POSTS = 0).
// 채널에는 봇이 평일 09:00에 새 기사를 정리해 올린다(src/news/digest.py). 90일 지난 행은 하루 한 번 지운다(pruneOldRows).
// 기사를 수집 즉시 슬랙에 올리려면 MAX_SLACK_POSTS 를 10 정도로 둔다(이때는 봇의 정기 게시를 끄는 편이 낫다).
//
// 스크립트 속성 (프로젝트 설정 > 스크립트 속성)
//   SLACK_WEBHOOK_URL : (슬랙에 올릴 때만 필요) 슬랙 웹훅 주소. 코드에 직접 쓰지 않는다
//   TEST_MODE              : (선택) "true"이면 테스트 모드. 아래 '테스트 모드' 참고
//   SLACK_WEBHOOK_URL_TEST : (테스트 모드용) 테스트 채널 웹훅 주소
//   AITIMES_SITE      : (선택) "kr" 또는 "com"이면 그 사이트만 수집한다(문제 확인용). 없으면 모두 수집
// ============================================================

// ===================== 편집기에서 실행하는 함수 =====================
//   startNewsCollection        수집 시작: 트리거(매시간)를 만들고 첫 수집을 바로 한 번 실행 (처음 켤 때 한 번만)
//   stopNewsCollection         수집 중단: 시간 트리거를 모두 지움
//   collectNews                세 매체를 읽어 시트에 기록 (트리거가 부르는 본체, 수동 실행도 가능)
//   showNewsTriggers           현재 트리거 현황을 로그로 확인
//   testNewsToTestTabs         시트 시험: '테스트_' 탭에만 기록(운영 탭·슬랙·트리거는 그대로)
//   testNewsToSlackTestChannel 슬랙 시험: 테스트 웹훅으로 최신 3건만 보냄(시트·트리거는 그대로)
//   pruneOldRows               90일 지난 행을 바로 정리(평소에는 collectNews가 하루 한 번 한다)
// 아래 두 이름은 옛 트리거 이름으로 불려도 동작하게 둔 것이다(편집기 트리거 목록에 이 이름이 없으면 지워도 된다).
function sendAiTimesNews() { collectNews(); }
function fetchAITimesAndSendToSlack() { collectNews(); }

// 일시정지: deploy.sh 를 PAUSED=1 로 실행하면 이 값이 true 로 바뀐 사본이 올라간다. 정지 중에는 수집도 슬랙 게시도 하지 않고,
// 다음 정기 실행 때 이 프로젝트의 시간 트리거를 모두 지운다(test… 시험 함수는 정지 중에도 동작한다)(편집기에서 stopNewsCollection()을 직접 실행하면 바로 지운다). 다시 켜려면 PAUSED 없이 배포한다.
var PAUSED_ = false;

var TABS = { "kr": "인공지능신문", "com": "AI TIMES", "gn": "GeekNews" };   // 매체별 탭 이름
var TAB_PREFIX_ = "";              // 시험 함수 testNewsToTestTabs()가 '테스트_'로 바꾼다(실행이 끝나면 사라짐). 운영 탭은 건드리지 않는다
var LEGACY_TAB_COM = "전송기록";   // AI TIMES 기사를 적던 옛 탭 이름: 'AI TIMES' 탭이 없으면 이 탭을 쓴다
var MAX_SLACK_POSTS = 0;    // 한 번에 슬랙에 올리는 사이트별 최대 기사 수. 0이면 시트에만 기록(봇이 정리해서 올림)
var MAX_FEED_ITEMS = 100;   // RSS에서 읽는 최대 기사 수(전체 기사 피드는 보통 50건 = 1~3일치)
var SUMMARY_MAX = 200;      // 시트에 적는 요약 길이
var TEST_MAX_SEND = 3;      // 테스트 모드에서 보내는 최신 기사 수
var SENT_IDS_KEEP = 500;
var SHEET_COLS = ["수집시간", "기사 제목", "주소", "요약", "발행시각"];

// 두 사이트 모두 '전체 기사' 피드를 읽는다(섹션 피드는 일부 기사만 담는다). 두 사이트는 서로 다른 기사를 싣는다(제목 겹침 0건 확인).
var SITES = {
  "kr":  { "host": "https://www.aitimes.kr",  "rss": ["https://www.aitimes.kr/rss/allArticle.xml"] },
  "com": { "host": "https://www.aitimes.com", "rss": ["https://www.aitimes.com/rss/allArticle.xml", "https://www.aitimes.com/rss/S1N24.xml"] }
};
var SITE_ORDER = ["com", "kr"];

// ===================== 메인 =====================
function collectNews() {
  if (PAUSED_ && !FORCE_TEST_ && !TAB_PREFIX_) { stopNewsCollection(); return; }      // 시험 함수(test…)는 정지 중에도 돌 수 있다: 운영 탭·트리거를 건드리지 않는다
  if (!FORCE_TEST_ && !TAB_PREFIX_ && !controlAllows_("news_collect")) return;       // 제어판(control.gs) 스위치
  var props = PropertiesService.getScriptProperties();
  var tabTest = !!TAB_PREFIX_;                      // 시트 시험: '테스트_' 탭에만 기록. 슬랙·트리거·중복 방지 기록은 건드리지 않는다
  var testMode = isTestMode_() && !tabTest;         // 슬랙 시험(테스트 웹훅으로만 전송, 시트 기록 없음)
  var only = props.getProperty("AITIMES_SITE");
  var keys = only ? [only] : SITE_ORDER.slice();
  if (keys.some(function (k) { return !SITES[k]; })) { Logger.log("❌ AITIMES_SITE 값이 올바르지 않습니다 (kr 또는 com)"); return; }
  if (testMode) keys = keys.slice(0, 1);          // 테스트 모드는 한 사이트만(테스트 채널에 쏟아지지 않게)
  Logger.log("▶ 시작: 사이트=" + keys.join(",") + (testMode ? " (슬랙 테스트)" : tabTest ? " (시트 테스트: '" + TAB_PREFIX_ + "' 탭)" : ""));
  if (!testMode && !tabTest) ensureTriggers_();   // 코드를 새로 올린 뒤 첫 실행에서 트리거를 최신 설정으로 맞춘다

  var webhook = null;
  if (testMode || (MAX_SLACK_POSTS > 0 && !tabTest)) { webhook = getWebhook_(); if (!webhook) return; }   // 시트에만 기록할 때는 웹훅이 필요 없다

  try {
    var ctx = { webhook: webhook, testMode: testMode, sent: tabTest ? [] : JSON.parse(props.getProperty("sentArticleKeys") || "[]"),
                nowStr: Utilities.formatDate(new Date(), "GMT+9", "yyyy-MM-dd HH:mm") };
    var total = 0;
    keys.forEach(function (k) {                 // 한 사이트가 실패해도 다음 사이트를 계속한다
      try { total += collectSite_(k, ctx); } catch (e) { Logger.log("❌ " + k + " 수집 에러: " + e.toString()); }
    });
    if (!testMode && !only) total += collectGeekNews_(ctx);
    if (!testMode && !only) total += collectOtherFeeds_(ctx);
    if (!testMode && !tabTest) {
      if (ctx.sent.length > SENT_IDS_KEEP) ctx.sent = ctx.sent.slice(-SENT_IDS_KEEP);
      props.setProperty("sentArticleKeys", JSON.stringify(ctx.sent));
    }
    if (!testMode && !tabTest && !only) pruneOldRowsDaily_();   // 하루 한 번, 90일 지난 행 정리
    Logger.log("■ 완료: 새 기사 " + total + "건" + (testMode ? "(슬랙 테스트, 시트 기록 없음)" : tabTest ? " '" + TAB_PREFIX_ + "' 탭에 기록(운영 탭은 그대로)" : " 시트에 기록"));
  } catch (e) {
    Logger.log("❌ 에러: " + e.toString());
  }
}

// 사이트 하나의 RSS를 읽어 새 기사를 시트에 기록한다(MAX_SLACK_POSTS가 있으면 최신 몇 건은 슬랙에도 올린다). 새 기사 수를 돌려준다.
function collectSite_(siteKey, ctx) {
  var site = SITES[siteKey];
  var articles = fetchRss_(site);
  if (articles === null) return 0;
  Logger.log("📄 " + siteKey + " RSS 파싱: " + articles.length + "건");
  if (articles.length === 0) return 0;

  // 새 기사(최신순). 테스트 모드: 시트를 건드리지 않고 최신 N건을 중복 여부와 관계없이 테스트 웹훅으로만 보낸다.
  var sheet = ctx.testMode ? null : sheetFor_(siteKey);
  var seen = ctx.testMode ? {} : existingKeys_(sheet);                                       // 이 탭 기준 중복 방지
  ctx.sent.forEach(function (k) { if (k.indexOf(siteKey) === 0) seen[k] = true; });
  var fresh = ctx.testMode ? articles.slice(0, TEST_MAX_SEND) : articles.filter(function (a) { return !seen[siteKey + a.id]; });
  if (fresh.length === 0) { Logger.log("🆕 " + siteKey + " 새 기사 없음"); return 0; }

  var toPost = ctx.testMode ? fresh : (ctx.webhook ? fresh.slice(0, MAX_SLACK_POSTS) : []);
  var sheetOnly = ctx.testMode ? [] : fresh.slice(toPost.length);
  Logger.log("🆕 " + siteKey + " 새 기사 " + fresh.length + "건 (슬랙 " + toPost.length + "건, 시트에만 기록 " + sheetOnly.length + "건)");

  sheetOnly.reverse().forEach(function (a) {          // 오래된 기사부터 기록. 슬랙에 올리지 않아도 중복 방지 목록에는 넣는다
    sheet.appendRow([ctx.nowStr, a.title, a.link, a.summary, a.published]);
    ctx.sent.push(siteKey + a.id);
  });

  toPost.forEach(function (a) { a.imgUrl = fetchOgImage_(a.link); Utilities.sleep(500); });
  toPost.reverse(); // 오래된 기사부터
  var okCount = 0;
  for (var k = 0; k < toPost.length; k++) {
    var a = toPost[k];
    var mrkdwn = "*<" + a.link + "|" + (ctx.testMode ? "🧪 [TEST] " : "") + a.title.replace(/[<>|]/g, " ") + ">*\n\n" + a.summary;
    var section = { "type": "section", "text": { "type": "mrkdwn", "text": mrkdwn } };
    if (a.imgUrl) section.accessory = { "type": "image", "image_url": a.imgUrl, "alt_text": "thumbnail" };

    // text는 conversations.history에서 읽을 수 있도록 넣는 대체 문구 (블록과 같은 내용)
    if (!postSlack_(ctx.webhook, { "text": mrkdwn, "blocks": [section, { "type": "divider" }] })) continue;

    if (!ctx.testMode) {
      sheet.appendRow([ctx.nowStr, a.title, a.link, a.summary, a.published]);
      ctx.sent.push(siteKey + a.id);
    }
    okCount++;
    Utilities.sleep(2000);
  }
  return ctx.testMode ? okCount : sheetOnly.length + okCount;
}

// ===================== GeekNews (RSS → 'GeekNews' 탭) =====================
var GEEKNEWS_RSS = "https://news.hada.io/rss/news";
var GEEKNEWS_SUMMARY_MAX = 200;

// 새 글만 'GeekNews' 탭에 기록한다(슬랙에는 올리지 않음). 실패해도 다른 수집은 계속한다. 새 글 수를 돌려준다.
function collectGeekNews_(ctx) {
  try {
    var res = UrlFetchApp.fetch(GEEKNEWS_RSS, { "muteHttpExceptions": true, "headers": { "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36" } });
    if (res.getResponseCode() !== 200) { Logger.log("⚠ GeekNews RSS 실패: HTTP " + res.getResponseCode()); return 0; }
    var items = parseGeekNews_(res.getContentText("UTF-8"));
    if (items.length === 0) { Logger.log("⚠ GeekNews RSS에서 글을 읽지 못했습니다(형식 변경 확인)"); return 0; }
    var sheet = sheetFor_("gn");
    var seen = existingKeys_(sheet);
    var fresh = items.filter(function (it) { return !seen["gn" + it.id]; });
    fresh.reverse().forEach(function (it) {          // 오래된 글부터
      sheet.appendRow([ctx.nowStr, it.title, it.link, it.summary, it.published]);
    });
    Logger.log("🆕 GeekNews 새 글 " + fresh.length + "건 시트에 기록");
    return fresh.length;
  } catch (e) { Logger.log("⚠ GeekNews 수집 실패: " + e.toString()); return 0; }
}

// Atom 피드(<entry>)에서 id·제목·주소·발행시각·요약(본문 목록을 한 줄로)을 뽑는다.
function parseGeekNews_(xml) {
  var entries = xml.split(/<entry>/);
  var out = [];
  for (var i = 1; i < entries.length && out.length < MAX_FEED_ITEMS; i++) {
    var e = entries[i];
    var title = cdata_(e, "title");
    var idm = e.match(/topic\?id=(\d+)/);
    if (!title || !idm) continue;
    var pub = (e.match(/<published>([^<]+)<\/published>/) || [])[1] || "";
    var cm = e.match(/<content[^>]*>(?:<!\[CDATA\[([\s\S]*?)\]\]>|([\s\S]*?))<\/content>/);
    var html = cm ? (cm[1] !== undefined ? cm[1] : cm[2]) : "";
    var summary = tidyPunct_(decode_(stripInline_(html).replace(/<\/li>/g, " ").replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim()));
    if (summary.length > GEEKNEWS_SUMMARY_MAX) summary = summary.substring(0, GEEKNEWS_SUMMARY_MAX) + "...";
    out.push({ id: idm[1], title: decode_(title.trim()), link: "https://news.hada.io/topic?id=" + idm[1], summary: summary, published: toDateTime_(pub) });
  }
  return out;
}

// ===================== 오래된 행 정리 =====================
// 매체 탭에서 KEEP_DAYS(90일)보다 오래된 행을 지운다. 봇도 90일 지난 기사는 색인하지 않는다(src/config.py NEWS_KEEP_DAYS).
// 기준은 발행시각(E)과 수집시간(A) 중 늦은 쪽이고, 둘 다 읽을 수 없는 행은 남긴다. 머리글(1행)은 건드리지 않는다.
// collectNews가 하루 한 번(PRUNED_DAY) 부른다. 편집기에서 pruneOldRows()를 실행하면 바로 한 번 정리한다.
var KEEP_DAYS = 90;

function pruneOldRowsDaily_() {
  var props = PropertiesService.getScriptProperties();
  var today = Utilities.formatDate(new Date(), "GMT+9", "yyyy-MM-dd");
  if (props.getProperty("PRUNED_DAY") === today) return;
  try {
    pruneOldRows();
    props.setProperty("PRUNED_DAY", today);
  } catch (e) { Logger.log("⚠ 오래된 행 정리 실패(다음 실행 때 다시): " + e.toString()); }
}

function pruneOldRows() {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var cutoff = new Date().getTime() - KEEP_DAYS * 86400000;
  var names = [TABS.kr, TABS.com, TABS.gn, LEGACY_TAB_COM].concat(OTHER_FEEDS.map(function (f) { return f.name; }));
  var total = 0;
  names.forEach(function (name) {
    var sh = ss.getSheetByName(name);
    if (!sh) return;
    var n = pruneSheet_(sh, cutoff);
    if (n) Logger.log("🧹 " + name + ": " + KEEP_DAYS + "일 지난 행 " + n + "개 삭제");
    total += n;
  });
  Logger.log("■ 오래된 행 정리 완료: " + total + "개 삭제");
  return total;
}

// 지울 행을 연속 구간으로 묶어 아래쪽부터 지운다(위에서부터 지우면 아래 행 번호가 바뀐다). 지운 행 수를 돌려준다.
function pruneSheet_(sheet, cutoff) {
  var last = sheet.getLastRow();
  if (last < 2) return 0;
  var vals = sheet.getRange(2, 1, last - 1, 5).getValues();
  var runs = [], start = -1;
  for (var i = 0; i <= vals.length; i++) {
    var old = i < vals.length && isOldRow_(vals[i], cutoff);
    if (old && start < 0) start = i;
    if (!old && start >= 0) { runs.push([start + 2, i - start]); start = -1; }
  }
  var n = 0;
  for (var j = runs.length - 1; j >= 0; j--) { sheet.deleteRows(runs[j][0], runs[j][1]); n += runs[j][1]; }
  return n;
}

function isOldRow_(row, cutoff) {
  var t = Math.max(cellTime_(row[0]), cellTime_(row[4]));
  return t > 0 && t < cutoff;
}

// 시트 칸의 시각(날짜 값 또는 'yyyy-MM-dd HH:mm' 한국 시각 글자) → 밀리초. 읽지 못하면 0.
function cellTime_(v) {
  if (v instanceof Date) return isNaN(v.getTime()) ? 0 : v.getTime();
  var m = String(v || "").trim().match(/^(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T](\d{1,2}):(\d{2}))?/);
  if (!m) return 0;
  return Date.UTC(+m[1], +m[2] - 1, +m[3], (+m[4] || 0) - 9, +m[5] || 0);
}

// ===================== 그 밖의 매체 (RSS → 매체 이름 탭) =====================
// 봇의 RSS 수집과 같은 목록(src/sources/feeds.py). 탭 이름 = 매체 이름. host가 있는 곳(ndsoft CMS)은 주소를 idxno 형식으로 통일한다.
var OTHER_FEEDS = [
  { name: "AI포스트", url: "https://cdn.aipostkorea.com/rss/gn_rss_allArticle.xml", host: "www.aipostkorea.com", aiOnly: true },
  { name: "AI매터스", url: "https://www.aimatters.co.kr/rss", aiOnly: true },
  { name: "디지털투데이", url: "https://www.digitaltoday.co.kr/rss/S1N10.xml", host: "www.digitaltoday.co.kr" },
  { name: "데이터넷", url: "https://www.datanet.co.kr/rss/allArticle.xml", host: "www.datanet.co.kr" },
  { name: "아이티데일리", url: "https://www.itdaily.kr/rss/allArticle.xml", host: "www.itdaily.kr" },
  { name: "IT조선", url: "https://it.chosun.com/rss/S1N11.xml", host: "it.chosun.com" },
  // 바이라인네트워크(byline.network/feed/)는 구글 서버 요청을 403으로 막아 목록에서 뺐다(차단 우회는 하지 않음)
  { name: "테크42", url: "https://www.tech42.co.kr/feed/" }
];
// AI 전문지가 아닌 매체는 제목·요약에 이 말이 있는 기사만 적는다(봇의 AI_KEYWORDS와 같은 규칙, src/rag/indexer.py)
var AI_KEYWORDS_RE = /\bAI\b|인공지능|LLM|GPT|딥러닝|머신러닝|생성형|에이전트|챗봇|오픈AI|OpenAI|Anthropic|Claude|Gemini|제미나이|엔비디아|NVIDIA|딥시크|DeepSeek|앤트로픽|클로드|코파일럿|퍼플렉시티|그록|딥마인드|미스트랄|허깅페이스|RAG|파인튜닝|트랜스포머|모델|학습|추론|GPU|거대 ?언어|자율주행|로봇/i;

// 매체마다 새 기사를 그 매체 탭에 기록한다(슬랙에는 올리지 않음). 한 매체가 실패해도 다음 매체를 계속한다. 새 기사 수를 돌려준다.
function collectOtherFeeds_(ctx) {
  var total = 0;
  OTHER_FEEDS.forEach(function (f) {
    try {
      var res = UrlFetchApp.fetch(f.url, { "muteHttpExceptions": true, "headers": { "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36" } });
      var xml = res.getContentText("UTF-8");
      if (res.getResponseCode() !== 200 || xml.indexOf("<item") === -1) { Logger.log("⚠ " + f.name + " RSS 실패: HTTP " + res.getResponseCode()); return; }
      var sheet = SpreadsheetApp.getActiveSpreadsheet().getSheetByName(TAB_PREFIX_ + f.name);   // 새 기사가 있을 때만 만든다
      var seen = {};
      if (sheet && sheet.getLastRow() >= 2) sheet.getRange(2, 3, sheet.getLastRow() - 1, 1).getValues().forEach(function (r) { seen[String(r[0])] = true; });
      var fresh = parseOtherItems_(xml, f).filter(function (a) {
        return !seen[a.link] && (f.aiOnly || AI_KEYWORDS_RE.test(a.title + " " + a.summary));
      });
      if (fresh.length && !sheet) sheet = feedSheet_(f.name);
      fresh.reverse().forEach(function (a) {          // 오래된 기사부터
        sheet.appendRow([ctx.nowStr, a.title, a.link, a.summary, a.published]);
      });
      if (fresh.length) Logger.log("🆕 " + f.name + " 새 기사 " + fresh.length + "건 시트에 기록");
      total += fresh.length;
      Utilities.sleep(500);
    } catch (e) { Logger.log("⚠ " + f.name + " 수집 실패: " + e.toString()); }
  });
  return total;
}

function parseOtherItems_(xml, f) {
  var items = xml.split(/<item[\s>]/);
  var out = [];
  for (var i = 1; i < items.length && out.length < MAX_FEED_ITEMS; i++) {
    var it = items[i];
    var title = cdata_(it, "title"), link = otherUrl_(cdata_(it, "link"), f), desc = cdata_(it, "description");
    if (!title || !link) continue;
    var summary = tidyPunct_(decode_(stripInline_(desc).replace(/<\/(li|p|div)>|<br\s*\/?>/gi, " ").replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim()));
    if (summary.length > SUMMARY_MAX) summary = summary.substring(0, SUMMARY_MAX) + "...";
    out.push({ title: decode_(title.trim()).replace(/\s+/g, " "), link: link, summary: summary, published: toDateTime_(cdata_(it, "pubDate")) });
  }
  return out;
}

// 봇(src/sources/feeds.py _item_url)과 같은 규칙: host가 있으면 idxno 형식, 아니면 쿼리·조각을 뗀 주소. 읽을 수 없으면 "".
function otherUrl_(link, f) {
  var u = decode_(String(link || "").trim());
  if (f.host) {
    var m = u.match(/idxno=(\d+)/);
    return m ? "https://" + f.host + "/news/articleView.html?idxno=" + m[1] : "";
  }
  var p = u.match(/^https?:\/\/([^\/?#]+)([^?#]*)/i);
  return p && p[2] && p[2] !== "/" ? "https://" + p[1] + p[2] : "";
}

function feedSheet_(name) {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var full = TAB_PREFIX_ + name;
  var sh = ss.getSheetByName(full);
  if (!sh) {
    sh = ss.insertSheet(full);
    sh.appendRow(SHEET_COLS);
    Logger.log("🆕 '" + full + "' 탭을 만들었습니다. 봇 .env의 SHEET_CSV_NEWS_EXTRA에 이 탭의 CSV 주소(gid 포함)를 더하세요");
  } else if (sh.getLastRow() === 0) {
    sh.appendRow(SHEET_COLS);
  }
  return sh;
}

// 발행시각 문자열(ISO 또는 RFC 822) → 'yyyy-MM-dd HH:mm'(한국 시각). 읽지 못하면 빈 값(봇이 수집시간을 대신 쓴다).
function toDateTime_(s) {
  if (!s) return "";
  var d = new Date(String(s).trim());
  if (isNaN(d.getTime())) return "";
  return Utilities.formatDate(d, "GMT+9", "yyyy-MM-dd HH:mm");
}

// 헤더 칸이 비어 있으면 이름을 적는다(기존 3열 시트에 요약·발행시각 열을 추가할 때).
function ensureHeader_(sheet, col, name) {
  try {
    var cell = sheet.getRange(1, col);
    if (!String(cell.getValue() || "").trim()) cell.setValue(name);
  } catch (e) { Logger.log("⚠ 헤더 확인 실패: " + e.toString()); }
}

// ===================== RSS =====================
function fetchRss_(site) {
  for (var i = 0; i < site.rss.length; i++) {
    var url = site.rss[i];
    var res = UrlFetchApp.fetch(url, { "muteHttpExceptions": true, "headers": { "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36" } });
    var code = res.getResponseCode();
    var xml = res.getContentText("UTF-8");
    if (code === 200 && xml.indexOf("<item>") !== -1) {
      Logger.log("RSS 성공: " + url);
      return parseItems_(xml, site);
    }
    Logger.log("RSS 실패: " + url + " (HTTP " + code + ", item 없음=" + (xml.indexOf("<item>") === -1) + ")");
  }
  Logger.log("❌ 모든 RSS 경로가 실패했습니다. 사이트가 RSS 경로를 바꿨는지 확인하세요.");
  return null;
}

function parseItems_(xml, site) {
  var items = xml.split(/<item>/);
  var out = [];
  for (var i = 1; i < items.length && out.length < MAX_FEED_ITEMS; i++) {
    var it = items[i];
    var title = cdata_(it, "title"), link = cdata_(it, "link"), desc = cdata_(it, "description");
    if (!title || !link) continue;
    var m = link.match(/idxno=(\d+)/);
    if (!m) continue; // 기사 번호가 없으면 중복 판별이 어려워 건너뜀
    var summary = tidyPunct_(decode_(stripInline_(desc).replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim()));
    if (summary.length > SUMMARY_MAX) summary = summary.substring(0, SUMMARY_MAX) + "...";
    out.push({
      id: m[1],
      title: decode_(title.trim()),
      link: site.host + "/news/articleView.html?idxno=" + m[1], // 항상 같은 형식으로 통일
      summary: summary,
      published: toDateTime_(cdata_(it, "pubDate")),
      imgUrl: ""
    });
  }
  return out;
}

function cdata_(item, tag) {
  var re = new RegExp("<" + tag + ">(?:<!\\[CDATA\\[([\\s\\S]*?)\\]\\]>|([\\s\\S]*?))</" + tag + ">");
  var m = item.match(re);
  return m ? (m[1] !== undefined ? m[1] : m[2]) : "";
}

function fetchOgImage_(url) {
  try {
    var r = UrlFetchApp.fetch(url, { "muteHttpExceptions": true, "followRedirects": true, "headers": { "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36" } });
    if (r.getResponseCode() !== 200) return "";
    var html = r.getContentText("UTF-8");
    var m = html.match(/<meta[^>]*property=["']og:image["'][^>]*content=["']([^"']+)["']/i)
         || html.match(/<meta[^>]*content=["']([^"']+)["'][^>]*property=["']og:image["']/i)
         || html.match(/<meta[^>]*name=["']twitter:image["'][^>]*content=["']([^"']+)["']/i);
    return m ? m[1] : "";
  } catch (e) { return ""; }
}

// ===================== 시트·슬랙·유틸 =====================
// 매체별 탭. 없으면 만들고 헤더를 적는다. 기존 탭은 요약·발행시각 열 헤더가 비어 있으면 채운다(3열 시트에서 올라올 때).
function sheetFor_(tag) {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var name = TAB_PREFIX_ + TABS[tag];
  var sh = ss.getSheetByName(name) || (tag === "com" && !TAB_PREFIX_ ? ss.getSheetByName(LEGACY_TAB_COM) : null);
  if (!sh) {
    sh = ss.insertSheet(name);
    sh.appendRow(SHEET_COLS);
    Logger.log("🆕 '" + name + "' 탭을 만들었습니다. 봇 .env에 이 탭의 CSV 주소(gid 포함)를 넣으세요");
    return sh;
  }
  if (sh.getLastRow() === 0) {                         // 사람이 미리 만들어 둔 빈 탭: 헤더가 없으면 봇이 첫 기사를 헤더로 읽어 버린다
    sh.appendRow(SHEET_COLS);
    Logger.log("🧾 빈 '" + name + "' 탭에 헤더를 적었습니다");
    return sh;
  }
  ensureHeader_(sh, 4, SHEET_COLS[3]); ensureHeader_(sh, 5, SHEET_COLS[4]);
  return sh;
}

// 기사 하나를 매체+번호로 구분하는 키: 'kr43012', 'com218130', 'gn38384'. 두 사이트의 기사 번호는 서로 겹칠 수 있어 매체를 붙인다.
function articleKey_(url) {
  var u = String(url);
  var m = u.match(/aitimes\.kr\/.*idxno=(\d+)/);
  if (m) return "kr" + m[1];
  m = u.match(/aitimes\.com\/.*idxno=(\d+)/);
  if (m) return "com" + m[1];
  m = u.match(/news\.hada\.io\/topic\?id=(\d+)/);
  return m ? "gn" + m[1] : "";
}

function existingKeys_(sheet) {
  var map = {};
  var last = sheet.getLastRow();
  if (last < 2) return map;
  sheet.getRange(2, 3, last - 1, 1).getValues().forEach(function (r) {
    var k = articleKey_(r[0]);
    if (k) map[k] = true;
  });
  return map;
}

function postSlack_(webhook, payload) {
  try {
    var r = UrlFetchApp.fetch(webhook, { "method": "post", "contentType": "application/json", "payload": JSON.stringify(payload), "muteHttpExceptions": true });
    if (r.getResponseCode() !== 200) { Logger.log("❌ 슬랙 전송 실패: HTTP " + r.getResponseCode()); return false; }
    return true;
  } catch (e) { Logger.log("❌ 슬랙 전송 예외: " + e.toString()); return false; }
}

// 강조·링크 같은 인라인 태그는 공백 없이 지운다('<strong>제안</strong>을' → '제안을'). 블록 태그는 뒤에서 공백으로 바뀐다.
function stripInline_(h) {
  return String(h || "").replace(/<\/?(strong|b|em|i|u|a|code|span|mark|sup|sub|small)(\s[^>]*)?>/gi, "");
}

// 태그를 공백으로 바꾸며 생긴 문장부호 앞 공백('공개함 .')을 없앤다.
function tidyPunct_(s) {
  return String(s || "").replace(/(\S)\s+([.,!?;:)\]])(?=\s|$)/g, "$1$2");
}

function decode_(t) {
  return t.replace(/&#x([0-9a-f]+);/gi, function (_, h) { return String.fromCharCode(parseInt(h, 16)); })      // &#x2018; 같은 숫자형 문자
          .replace(/&#(\d+);/g, function (_, d) { return String.fromCharCode(parseInt(d, 10)); })              // &#8216; (워드프레스 피드)
          .replace(/&quot;/g, '"').replace(/&apos;/g, "'").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&");
}



// ===================== 테스트 모드 =====================
// 편집기에서 testNewsToSlackTestChannel() 를 실행하면 속성을 바꾸지 않고도 테스트 모드로 1회 실행된다.
// (또는 스크립트 속성 TEST_MODE=true) SLACK_WEBHOOK_URL_TEST(테스트 채널 웹훅)로만 보내고,
// 시트 기록, 중복 방지 기록, '완료' 표시를 하지 않는다. 운영 데이터가 바뀌지 않는다.
var FORCE_TEST_ = false;   // test… 함수가 true로 켠다(실행이 끝나면 사라지므로 운영 실행에는 영향 없음)
function isTestMode_() {
  return FORCE_TEST_ || PropertiesService.getScriptProperties().getProperty("TEST_MODE") === "true";
}

function getWebhook_() {
  var key = isTestMode_() ? "SLACK_WEBHOOK_URL_TEST" : "SLACK_WEBHOOK_URL";
  var url = PropertiesService.getScriptProperties().getProperty(key);
  if (!url) { Logger.log("❌ 스크립트 속성 " + key + "이(가) 설정되지 않았습니다."); return null; }
  if (isTestMode_()) Logger.log("🧪 TEST_MODE: 테스트 웹훅으로만 전송하고 시트·기록·완료 표시는 변경하지 않습니다.");
  return url;
}

// 시트 시험 진입점: 같은 스프레드시트에 '테스트_인공지능신문'·'테스트_AI TIMES'·'테스트_GeekNews' 탭을 만들어 새 코드로 수집해 본다.
// 운영 탭, 슬랙, 트리거, 중복 방지 기록은 건드리지 않는다(다시 실행하면 탭에 없는 새 기사만 더한다). 봇은 `python app.py --test`가
// .env의 TEST_SHEET_CSV_NEWS_* (이 탭들의 CSV 주소)를 읽어 #봇-테스트에서 답한다. 다 끝나면 '테스트_' 탭을 지우면 된다.
function testNewsToTestTabs() {
  TAB_PREFIX_ = "테스트_";
  collectNews();
}

// 편집기 함수 목록에서 골라 실행하는 테스트 진입점: 테스트 웹훅으로만 보내고 시트·기록·완료 표시를 바꾸지 않는다.
// 사전 조건: 스크립트 속성 SLACK_WEBHOOK_URL_TEST
function testNewsToSlackTestChannel() {
  FORCE_TEST_ = true;
  collectNews();
}

// ===================== 트리거 설정 =====================
// 편집기에서 startNewsCollection() 을 한 번 실행하면 아래 일정으로 시간 트리거를 만들고 첫 수집을 한다.
// 기존에 이 스크립트를 실행하던 시간 트리거(sendAiTimesNews, fetchAITimesAndSendToSlack)는 먼저 지운다.
// 다시 실행해도 중복되지 않는다. 처음 실행하면 "트리거 관리" 권한 승인을 한 번 묻는다.
// 실행 시각은 프로젝트 시간대(Asia/Seoul)이고, nearMinute(0)으로 정시 전후 약 15분 안에서 실행한다.
// 봇이 이 시트를 읽어 평일 09:00에 정리해 올린다(그때까지 수집된 기사가 들어간다. 수집은 주말에도 한다).
// 매시간 수집한다(주말 포함). 봇은 이 시트만 읽으므로 시트가 늦으면 봇의 답도 늦다. 피드에 10건만 담는 매체(AI매터스 등)도
// 한 시간이면 빠지지 않는다. 트리거는 1개(Apps Script 한도: 스크립트당 20개).
var TRIGGER_EVERY_HOURS = 1;
var TRIGGER_MAX = 20;
var TRIGGER_HANDLER = "collectNews";
var TRIGGER_OLD_HANDLERS = ["collectNews", "sendAiTimesNews", "fetchAITimesAndSendToSlack"];       // 이 이름을 부르는 시간 트리거는 새로 만들 때 모두 교체한다

function installNewsTriggers_() {
  var removed = 0, created = 0;
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getEventType() === ScriptApp.EventType.CLOCK && TRIGGER_OLD_HANDLERS.indexOf(t.getHandlerFunction()) !== -1) {
      ScriptApp.deleteTrigger(t);
      removed++;
    }
  });
  ScriptApp.newTrigger(TRIGGER_HANDLER).timeBased().everyHours(TRIGGER_EVERY_HOURS).create();
  created++;
  var total = ScriptApp.getProjectTriggers().length;
  Logger.log("✅ 트리거 설정 완료: 기존 " + removed + "개 삭제, 새로 " + created + "개 생성 (" + TRIGGER_EVERY_HOURS + "시간마다). 이 프로젝트의 트리거는 모두 " + total + "개(최대 " + TRIGGER_MAX + "개)");
}

// 트리거 설정(시각·방식)이 바뀌면 다음 실행 때 스스로 installNewsTriggers_()를 다시 실행한다.
// 그래서 코드를 올린 뒤에도(트리거가 남아 있다면) 편집기에서 따로 실행하지 않아도 된다.
// 방식(예: nearMinute 추가)을 바꾸면 TRIGGER_STYLE 값을 바꿔 두면 된다. 실패해도 수집은 계속하고 다음 실행에서 다시 시도한다.
var TRIGGER_STYLE = "hourly-v5";
function triggersVersion_() { return TRIGGER_STYLE + "|" + TRIGGER_HANDLER + "|" + TRIGGER_EVERY_HOURS; }
function ensureTriggers_() {
  var want = triggersVersion_();
  var props = PropertiesService.getScriptProperties();
  if (props.getProperty("TRIGGERS_VERSION") === want) return;
  try {
    installNewsTriggers_();
    props.setProperty("TRIGGERS_VERSION", want);
    Logger.log("🔁 트리거를 최신 설정으로 자동 갱신했습니다");
  } catch (e) {
    Logger.log("⚠ 트리거 자동 갱신 실패(편집기에서 startNewsCollection()을 한 번 실행하세요): " + e.toString());
  }
}

// 수집 시작: 트리거를 만들고 첫 수집을 바로 한 번 한다. 처음 켤 때 편집기에서 한 번만 실행하면 된다(이때 권한 승인 창이 뜰 수 있다).
function startNewsCollection() {
  if (PAUSED_) { Logger.log("⏸ 일시정지 상태로 배포되어 있어 시작하지 않습니다. PAUSED 없이 다시 배포하세요."); return; }
  installNewsTriggers_();
  PropertiesService.getScriptProperties().setProperty("TRIGGERS_VERSION", triggersVersion_());
  collectNews();
}

// 시간 트리거를 모두 지운다(수집을 멈춤). 지운 개수를 로그에 남긴다.
function stopNewsCollection() {
  var n = 0;
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getEventType() === ScriptApp.EventType.CLOCK) { ScriptApp.deleteTrigger(t); n++; }
  });
  Logger.log("⏸ 일시정지: 수집·게시를 하지 않고 시간 트리거 " + n + "개를 지웠습니다. 다시 켜려면 PAUSED 없이 배포하세요.");
  return n;
}

// 현재 트리거 목록을 로그로 확인한다(어떤 함수가 몇 개 걸려 있는지).
function showNewsTriggers() {
  var by = {};
  ScriptApp.getProjectTriggers().forEach(function (t) {
    var k = t.getHandlerFunction() + " [" + t.getEventType() + "]";
    by[k] = (by[k] || 0) + 1;
  });
  Logger.log("트리거 현황: " + JSON.stringify(by));
}
