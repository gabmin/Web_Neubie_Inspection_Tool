/**
 * 작업 목록 시트 공통 코드. front와 worker_api 두 프로젝트에 **같은 내용으로** 붙여 넣는다.
 *
 * 작업 목록 스프레드시트 (스크립트 속성 JOBS_SHEET_ID):
 *  - "jobs" 탭: 요청 한 건이 한 줄. 1행은 제목. 없으면 처음 쓸 때 만든다
 *  - "status" 탭: B1 = 사무실 PC가 마지막으로 물어본 시각 (점검 서버가 켜져 있는지 판단)
 *
 * 상태: queued(대기) → claimed(사무실 PC가 가져감) → running → done / failed / cancelled
 *       rejected(사무실 PC가 거절), expired(아무도 안 가져감)
 *
 * 이 시트는 프로젝트 소유자만 열 수 있게 둔다(공유하지 않는다). 그래도 사무실 PC는 서명을 확인하므로
 * 누가 시트를 고쳐도 서명 없는 요청은 실행되지 않는다.
 */

var JOB_COLUMNS = ['id', 'created_at', 'email', 'role', 'serial', 'sig', 'status', 'updated_at',
  'progress', 'result', 'report_file_id', 'report_name', 'message', 'stop', 'calview_file_id'];
var COL = {};
JOB_COLUMNS.forEach(function (name, i) { COL[name] = i + 1; });

var ACTIVE_STATUSES = ['queued', 'claimed', 'running'];
var FINAL_STATUSES = ['done', 'failed', 'cancelled', 'rejected', 'expired'];
var QUEUE_TIMEOUT_MS = 10 * 60 * 1000;  // 사무실 PC의 JOB_MAX_AGE_SEC(600)와 같게
var CELL_LIMIT = 45000;                 // 시트 칸 하나에 50,000자까지 들어간다
var DAY_TZ = 'Asia/Seoul';              // "오늘" 기준 (사용자 결정 2026-12-18: 결과는 그날만 보이고 다음 날 지운다)

function prop_(name) {
  return (PropertiesService.getScriptProperties().getProperty(name) || '').trim();
}

function jobsBook_() {
  var id = prop_('JOBS_SHEET_ID');
  if (!id) throw new Error('JOBS_SHEET_ID 스크립트 속성이 없습니다.');
  return SpreadsheetApp.openById(id);
}

function jobsSheet_() {
  var book = jobsBook_();
  var sheet = book.getSheetByName('jobs');
  if (!sheet) {
    sheet = book.insertSheet('jobs');
    sheet.setFrozenRows(1);
  }
  // 처음 만들 때, 그리고 칸이 늘어난 새 코드로 바꿨을 때 제목 줄을 맞춘다
  if (sheet.getRange(1, JOB_COLUMNS.length).getValue() !== JOB_COLUMNS[JOB_COLUMNS.length - 1]) {
    sheet.getRange(1, 1, 1, JOB_COLUMNS.length).setValues([JOB_COLUMNS]);
    // 시리얼 등이 숫자·날짜로 바뀌지 않게 모두 글자로 둔다
    sheet.getRange(1, 1, sheet.getMaxRows(), JOB_COLUMNS.length).setNumberFormat('@');
  }
  return sheet;
}

function statusSheet_() {
  var book = jobsBook_();
  return book.getSheetByName('status') || book.insertSheet('status');
}

/** id로 줄 번호를 찾는다. 없으면 0. */
function findJobRow_(sheet, id) {
  if (!id) return 0;
  var found = sheet.getRange('A:A').createTextFinder(String(id)).matchEntireCell(true).findNext();
  return found && found.getRow() > 1 ? found.getRow() : 0;
}

function rowToJob_(values, row) {
  var job = { row: row };
  JOB_COLUMNS.forEach(function (name, i) {
    var v = values[i];
    // 칸 서식이 글자가 아니어서 날짜로 바뀐 경우에도 원래 문자열로 되돌린다
    job[name] = v instanceof Date ? v.toISOString() : (name === 'stop' ? v : String(v));
  });
  job.stop = job.stop === true || String(job.stop).toUpperCase() === 'TRUE';
  return job;
}

/** 한국 시각 기준 날짜 'yyyy-MM-dd'. */
function kstDay_(time) {
  return Utilities.formatDate(new Date(time), DAY_TZ, 'yyyy-MM-dd');
}

/** 오늘 요청했거나 아직 진행 중인 요청만 보인다. 지난 결과는 다음 날 worker_api가 지운다. */
function isVisibleToday_(job, now) {
  var created = Date.parse(job.created_at);
  return ACTIVE_STATUSES.indexOf(job.status) >= 0 || (!isNaN(created) && kstDay_(created) === kstDay_(now));
}

function readJob_(sheet, row) {
  return rowToJob_(sheet.getRange(row, 1, 1, JOB_COLUMNS.length).getValues()[0], row);
}

function readAllJobs_(sheet) {
  var last = sheet.getLastRow();
  if (last < 2) return [];
  var values = sheet.getRange(2, 1, last - 1, JOB_COLUMNS.length).getValues();
  return values.map(function (v, i) { return rowToJob_(v, i + 2); });
}

function setCell_(sheet, row, name, value) {
  sheet.getRange(row, COL[name]).setValue(value);
}

function parseJson_(text) {
  if (!text) return null;
  try { return JSON.parse(text); } catch (e) { return null; }
}

function isQueueExpired_(job, now) {
  var created = Date.parse(job.created_at);
  return job.status === 'queued' && (!created || now - created > QUEUE_TIMEOUT_MS);
}
