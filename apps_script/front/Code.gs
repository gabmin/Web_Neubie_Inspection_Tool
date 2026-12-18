/**
 * 로봇 원격 점검 앞단 (구글 Apps Script 웹 앱). 작업자가 접속하는 화면이다.
 *
 * 막는 곳이 두 군데다.
 *  1. 구글: 배포 설정 "액세스 권한: 뉴빌리티 도메인 사용자"(appsscript.json의 access: DOMAIN).
 *     회사 워크스페이스 소속이 아닌 계정은 이 코드에 닿기 전에 구글이 막는다.
 *  2. 이 코드: 접속한 사람의 이메일 도메인을 다시 확인한다(배포 설정을 실수로 바꿔도 막히게).
 *     화면을 열 때뿐 아니라 서버 함수를 부를 때마다 확인한다.
 *
 * 점검 요청 흐름: [점검 시작] → requestCheck가 작업 목록 시트에 서명한 요청을 쓴다 → 사무실 PC가 worker_api로
 * 가져가 실행하고 진행 상황·결과를 같은 시트에 쓴다 → 화면이 getJob으로 몇 초마다 읽는다.
 * 이 프로젝트는 로봇에 접속하지 않고, 로봇 비밀번호·bastion 정보도 없다.
 *
 * 역할:
 *  - staff: 회사 계정 누구나. 모든 등록 기체
 *  - vd:    스크립트 속성 VD_ACCOUNTS에 적힌 VD 공용 계정 (담당 기체 제한은 사무실 PC에서 할 예정)
 *
 * 스크립트 속성:
 *  - ALLOWED_DOMAIN:  neubility.co.kr
 *  - VD_ACCOUNTS:     VD 공용 계정 이메일. 여러 개면 쉼표로 구분
 *  - JOBS_SHEET_ID:   작업 목록 스프레드시트 id (worker_api와 같은 값)
 *  - JOB_SIGNING_KEY: 32자 이상 임의 문자열. 사무실 PC .env의 JOB_SIGNING_KEY와 같게 (WORKER_TOKEN과 다른 값)
 *
 * 파일: 이 Code.gs + Index.html + ../shared/JobsSheet.gs
 */

var SERIAL_RE = /^[A-Z0-9][A-Z0-9_-]{0,39}$/;  // 사무실 PC(app/robot/robot_list.py)와 같은 규칙
var JOB_ID_RE = /^[a-f0-9]{32}$/;
var SERVER_ALIVE_MS = 60 * 1000;               // 사무실 PC가 이 시간 안에 물어봤으면 켜져 있다고 본다
var USER_RATE_LIMIT = 10;                      // 계정별 1시간에 점검 요청 횟수
var USER_RATE_WINDOW_MS = 60 * 60 * 1000;

function doGet(e) {
  var template = HtmlService.createTemplateFromFile('Index');
  template.user = checkUser_();
  var job = e && e.parameter && e.parameter.job;
  template.initialJob = job && JOB_ID_RE.test(job) ? job : '';
  return template.evaluate()
    .setTitle('로봇 원격 점검')
    .addMetaTag('viewport', 'width=device-width, initial-scale=1');
}

// ── 화면이 부르는 함수 (모두 requireUser_부터) ─────────────────

function whoAmI() {
  var user = requireUser_();
  return { email: user.email, role: user.role };
}

function serverStatus() {
  requireUser_();
  return { alive: serverAlive_() };
}

function requestCheck(serial) {
  var user = requireUser_();
  serial = String(serial || '').trim().toUpperCase();
  if (!SERIAL_RE.test(serial)) throw new Error('시리얼 번호 형식이 올바르지 않습니다.');
  var key = prop_('JOB_SIGNING_KEY');
  if (key.length < 32) throw new Error('점검 기능 설정이 끝나지 않았습니다. 뉴빌리티 담당자에게 문의하세요.');
  if (!serverAlive_()) throw new Error('점검 서버가 꺼져 있습니다. 뉴빌리티 담당자에게 문의하세요.');

  var lock = LockService.getScriptLock();
  if (!lock.tryLock(10000)) throw new Error('잠시 뒤 다시 시도하세요.');
  try {
    var sheet = jobsSheet_();
    var now = Date.now();
    var mine = readAllJobs_(sheet).filter(function (j) { return j.email === user.email; });
    var active = mine.filter(function (j) {
      return ACTIVE_STATUSES.indexOf(j.status) >= 0 && !isQueueExpired_(j, now) && !j.stop;
    });
    if (active.length) throw new Error('진행 중인 점검이 있습니다. 끝난 뒤 다시 요청하세요.');
    var recent = mine.filter(function (j) { return now - Date.parse(j.created_at) < USER_RATE_WINDOW_MS; });
    if (recent.length >= USER_RATE_LIMIT) throw new Error('점검 요청이 너무 많습니다. 잠시 뒤 다시 시도하세요.');

    var id = Utilities.getUuid().replace(/-/g, '');
    var createdAt = new Date(now).toISOString();
    var sig = hmacHex_(['v1', id, serial, user.email, user.role, createdAt].join('|'), key);
    var row = {};
    JOB_COLUMNS.forEach(function (name) { row[name] = ''; });
    row.id = id; row.created_at = createdAt; row.email = user.email; row.role = user.role;
    row.serial = serial; row.sig = sig; row.status = 'queued'; row.updated_at = createdAt; row.stop = 'FALSE';
    sheet.appendRow(JOB_COLUMNS.map(function (name) { return row[name]; }));
    console.log(JSON.stringify({ event: 'request', id: id, email: user.email, role: user.role, serial: serial }));
    return { id: id };
  } finally {
    lock.releaseLock();
  }
}

function getJob(id) {
  var user = requireUser_();
  return jobView_(findOwnJob_(user, id), Date.now());
}

function stopJob(id) {
  var user = requireUser_();
  var job = findOwnJob_(user, id);
  var sheet = jobsSheet_();
  if (job.status === 'queued') {
    setCell_(sheet, job.row, 'status', 'cancelled');
    job.status = 'cancelled';
  }
  if (ACTIVE_STATUSES.indexOf(job.status) >= 0 || job.status === 'cancelled') {
    setCell_(sheet, job.row, 'stop', 'TRUE');
    job.stop = true;
  }
  console.log(JSON.stringify({ event: 'stop', id: job.id, email: user.email }));
  return jobView_(job, Date.now());
}

function myJobs() {
  var user = requireUser_();
  var now = Date.now();
  return readAllJobs_(jobsSheet_())
    .filter(function (j) { return j.email === user.email && isVisibleToday_(j, now); })
    .slice(-10).reverse()
    .map(function (j) {
      return { id: j.id, serial: j.serial, created_at: j.created_at, status: displayStatus_(j, now) };
    });
}

function getReport(id) {
  var user = requireUser_();
  var job = findOwnJob_(user, id);
  if (!job.report_file_id) throw new Error('결과 PDF가 없습니다.');
  var file = DriveApp.getFileById(job.report_file_id);
  return { name: job.report_name || 'QC결과.pdf', base64: Utilities.base64Encode(file.getBlob().getBytes()) };
}

/** 캘리 확인 3D 데이터 (gzip JSON을 base64로). 화면이 직접 압축을 푼다 (Calview.html). */
function getCalview(id) {
  var user = requireUser_();
  var job = findOwnJob_(user, id);
  if (!job.calview_file_id) throw new Error('캘리 3D 데이터가 없습니다.');
  return Utilities.base64Encode(DriveApp.getFileById(job.calview_file_id).getBlob().getBytes());
}

/** Index.html이 다른 HTML 파일(Calview.html)을 그대로 넣을 때 쓴다. */
function include_(name) {
  return HtmlService.createHtmlOutputFromFile(name).getContent();
}

// ── 내부 ─────────────────────────────────────────────────────

/** 본인 요청만 (직원 계정은 다른 사람 요청도 볼 수 있다). 없거나 남의 것이면 같은 오류. */
function findOwnJob_(user, id) {
  if (!JOB_ID_RE.test(String(id || ''))) throw new Error('점검을 찾을 수 없습니다.');
  var sheet = jobsSheet_();
  var row = findJobRow_(sheet, id);
  if (!row) throw new Error('점검을 찾을 수 없습니다.');
  var job = readJob_(sheet, row);
  if (job.email !== user.email && user.role !== 'staff') throw new Error('점검을 찾을 수 없습니다.');
  // 결과는 그날만 볼 수 있다 (지난 결과의 파일은 다음 날 지워진다)
  if (!isVisibleToday_(job, Date.now())) throw new Error('오늘 요청한 점검만 볼 수 있습니다. 지난 결과는 내려받아 둔 PDF를 확인하세요.');
  return job;
}

function displayStatus_(job, now) {
  return isQueueExpired_(job, now) ? 'expired' : job.status;
}

function jobView_(job, now) {
  var status = displayStatus_(job, now);
  var message = job.message;
  if (status === 'expired' && !message) message = '점검 서버가 요청을 받지 못했습니다. 다시 요청하세요.';
  return {
    id: job.id,
    serial: job.serial,
    created_at: job.created_at,
    status: status,
    message: message,
    stop: job.stop,
    progress: parseJson_(job.progress),
    result: parseJson_(job.result),
    has_report: !!job.report_file_id,
    has_calview: !!job.calview_file_id,
  };
}

function serverAlive_() {
  var last = statusSheet_().getRange('B1').getValue();
  var t = last instanceof Date ? last.getTime() : Date.parse(last);
  return !!t && Date.now() - t < SERVER_ALIVE_MS;
}

function hmacHex_(value, key) {
  var bytes = Utilities.computeHmacSha256Signature(value, key, Utilities.Charset.UTF_8);
  return bytes.map(function (b) { return ('0' + (b & 0xff).toString(16)).slice(-2); }).join('');
}

// ── 로그인 확인 ──────────────────────────────────────────────

/** 허용된 사용자가 아니면 예외를 던진다. 서버 함수는 모두 이것부터 부른다. */
function requireUser_() {
  var user = checkUser_();
  if (!user.ok) {
    throw new Error('접근 권한이 없습니다.');
  }
  return user;
}

function checkUser_() {
  var email = (Session.getActiveUser().getEmail() || '').trim().toLowerCase();
  var domain = allowedDomain_();
  var result;
  if (!domain) {
    result = { ok: false, email: email, reason: 'NOT_CONFIGURED' };
  } else if (!email) {
    // 같은 도메인이 아니면 구글이 이메일을 알려 주지 않는다
    result = { ok: false, email: '', reason: 'NO_EMAIL' };
  } else if (email.slice(-(domain.length + 1)) !== '@' + domain) {
    result = { ok: false, email: email, reason: 'DOMAIN' };
  } else {
    result = { ok: true, email: email, role: vdAccounts_().indexOf(email) >= 0 ? 'vd' : 'staff' };
  }
  if (!result.ok) {
    console.log(JSON.stringify({ event: 'denied', email: result.email, reason: result.reason }));
  }
  return result;
}

function allowedDomain_() {
  var value = prop_('ALLOWED_DOMAIN').toLowerCase();
  // 도메인 형식만 허용 (빈 값이나 '*' 같은 값으로 전체가 열리지 않게)
  return /^[a-z0-9-]+(\.[a-z0-9-]+)+$/.test(value) ? value : '';
}

function vdAccounts_() {
  return prop_('VD_ACCOUNTS').split(',')
    .map(function (s) { return s.trim().toLowerCase(); })
    .filter(function (s) { return s; });
}
