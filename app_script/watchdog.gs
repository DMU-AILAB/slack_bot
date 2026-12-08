/**
 * 슬랙 봇 감시: 봇이 멈추면 메일로 알린다.
 *
 * 봇이 꺼지거나 NAS 전원·네트워크가 끊기면 봇이 스스로 알릴 수 없으므로, 바깥(구글 서버)에서 지켜본다.
 *  1) 봇이 5분마다 이 스크립트의 웹 앱 주소로 '살아 있음' 신호를 보낸다(doPost). Ollama·슬랙 연결 상태도 함께 보낸다.
 *  2) 30분마다 도는 트리거(checkBot)가 신호가 STALE_HOURS시간 넘게 끊겼거나, 봇이 알린 문제가 그만큼 이어지면 메일을 보낸다.
 *  3) 다시 정상이 되면 '복구' 메일을 한 번 보낸다. 계속 멈춰 있으면 REMIND_HOURS마다 다시 알린다.
 *
 * 설정(한 번만):
 *  - 웹 앱으로 배포(clasp deploy, 실행: 나, 액세스: 모든 사용자)하고 그 주소를 봇 .env의 HEARTBEAT_URL에 넣는다.
 *    코드를 고친 뒤에는 같은 배포 ID로 다시 배포해야(clasp deploy -i <ID>) 주소가 바뀌지 않는다.
 *  - 편집기에서 setupWatchdog()를 한 번 실행 → 권한(메일·트리거)을 승인하고 30분 점검 트리거를 건다.
 *  - 토큰: 봇 .env의 HEARTBEAT_TOKEN(32자 이상)을, 아직 등록된 토큰이 없을 때 처음 들어온 신호가 등록한다.
 *    바꾸려면 스크립트 속성 HEARTBEAT_TOKEN을 지우고 봇을 다시 시작한다.
 *  - 받는 주소: 스크립트 속성 ALERT_EMAIL(없으면 이 스크립트 소유자 메일).
 *  - testWatchdogMail()로 메일이 오는지 확인할 수 있다.
 */
var STALE_HOURS = 12;      // 신호가 이만큼 끊기면 멈춘 것으로 본다(짧은 점검·재시작·네트워크 끊김으로는 메일이 오지 않게)
var REMIND_HOURS = 24;     // 계속 멈춰 있으면 이 간격으로 다시 알린다
var CHECK_EVERY_MIN = 30;  // 점검 트리거 주기
var MIN_TOKEN_LEN = 32;

function props_() { return PropertiesService.getScriptProperties(); }

function out_(o) {
  return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON);
}

/** 봇의 신호를 받는다. 본문: {"token": "...", "ollama": true, "slack": true, "model": "qwen3:1.7b"} */
function doPost(e) {
  var p = props_(), token = p.getProperty('HEARTBEAT_TOKEN'), body = {};
  try { body = JSON.parse((e && e.postData && e.postData.contents) || '{}'); } catch (x) { body = {}; }
  if (!token && typeof body.token === 'string' && body.token.length >= MIN_TOKEN_LEN) {   // 처음 들어온 신호의 토큰을 등록
    token = body.token;
    p.setProperty('HEARTBEAT_TOKEN', token);
  }
  if (!token || body.token !== token) return out_({ ok: false, error: 'bad token' });
  var now = Date.now(), problems = [];
  if (body.ollama === false) problems.push('Ollama(모델 서버)에 연결할 수 없습니다');
  if (body.slack === false) problems.push('슬랙 연결이 끊겨 있습니다');
  p.setProperty('lastBeat', String(now));
  p.setProperty('lastProblem', problems.join(', '));
  if (problems.length === 0) p.deleteProperty('problemSince');
  else if (!p.getProperty('problemSince')) p.setProperty('problemSince', String(now));
  if (body.model) p.setProperty('lastModel', String(body.model).slice(0, 60));
  return out_({ ok: true });
}

function fmt_(ms) { return Utilities.formatDate(new Date(ms), 'Asia/Seoul', 'MM/dd HH:mm'); }

/** 지금 알릴 문제(없으면 ''). 신호를 한 번도 받은 적이 없으면(봇을 아직 설치하지 않음) 알리지 않는다. */
function currentProblem_(p, now) {
  var last = Number(p.getProperty('lastBeat') || 0);
  if (!last) return '';
  if (now - last > STALE_HOURS * 3600e3) return '봇의 신호가 ' + Math.floor((now - last) / 3600e3) + '시간째 없습니다(마지막 신호 ' + fmt_(last) + '). 봇 프로그램이나 NAS가 멈췄을 수 있습니다.';
  var since = Number(p.getProperty('problemSince') || 0);
  if (since && now - since > STALE_HOURS * 3600e3) return (p.getProperty('lastProblem') || '봇이 문제를 알렸습니다') + ' (' + fmt_(since) + '부터)';
  return '';
}

function mailTo_() { return props_().getProperty('ALERT_EMAIL') || Session.getEffectiveUser().getEmail(); }

function sendMail_(subject, body) {
  try { MailApp.sendEmail(mailTo_(), subject, body); return true; }
  catch (x) { Logger.log('메일 전송 실패: ' + x); return false; }
}

/** 10분마다 실행: 멈춤·복구를 메일로 알린다. */
function checkBot() {
  var p = props_(), now = Date.now(), problem = currentProblem_(p, now);
  var alertedAt = Number(p.getProperty('alertedAt') || 0);
  if (problem) {
    if (!alertedAt || now - alertedAt > REMIND_HOURS * 3600e3) {
      var again = alertedAt ? '(계속) ' : '';
      if (sendMail_('[슬랙 봇] ' + again + '봇이 멈췄습니다', problem + '\n\nNAS에서 상태 확인: systemctl status ailab-bot / journalctl -u ailab-bot -n 50'))
        p.setProperty('alertedAt', String(now));
    }
    Logger.log('문제: ' + problem);
  } else if (alertedAt) {
    if (sendMail_('[슬랙 봇] 다시 동작합니다', fmt_(now) + ' 기준으로 봇이 정상 신호를 보내고 있습니다.')) p.deleteProperty('alertedAt');
  } else {
    var last = Number(p.getProperty('lastBeat') || 0);
    Logger.log(last ? '정상(마지막 신호 ' + fmt_(last) + ')' : '아직 봇의 신호를 받은 적이 없습니다');
  }
}

/** 한 번 실행: 권한을 승인하고 점검 트리거를 다시 건다(재실행해도 트리거는 하나). */
function setupWatchdog() {
  var p = props_();
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === 'checkBot') ScriptApp.deleteTrigger(t);
  });
  ScriptApp.newTrigger('checkBot').timeBased().everyMinutes(CHECK_EVERY_MIN).create();
  Logger.log('점검 트리거를 걸었습니다(' + CHECK_EVERY_MIN + '분마다). 토큰 ' + (p.getProperty('HEARTBEAT_TOKEN') ? '등록됨' : '아직 없음(봇의 첫 신호가 등록)'));
  Logger.log('알림 받을 주소: ' + mailTo_());
}

/** 메일이 실제로 오는지 확인. */
function testWatchdogMail() {
  var ok = sendMail_('[슬랙 봇] 감시 메일 시험', '이 메일이 보이면 봇 멈춤 알림을 받을 수 있습니다.');
  Logger.log(ok ? '시험 메일을 보냈습니다: ' + mailTo_() : '시험 메일 전송 실패');
}
