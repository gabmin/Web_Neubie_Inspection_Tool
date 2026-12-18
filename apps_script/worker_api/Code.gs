/**
 * 사무실 PC(점검 서버) 전용 창구 (구글 Apps Script 웹 앱).
 *
 * 사무실 PC가 몇 초마다 POST {"token", "action", ...}으로 부른다. 회사 계정 로그인이 없는 프로그램이 불러야 해서
 * 액세스 권한을 "모든 사용자"로 배포하고, 대신 토큰(WORKER_TOKEN)이 맞을 때만 답한다.
 * 화면은 없다. 작업자 화면은 front 프로젝트다.
 *
 * action:
 *  claim                 대기 중인 요청 하나를 가져간다 → {"job": {id, serial, email, role, created_at, sig} | null}
 *  update  job_id, progress           진행 상황 → {"stop": bool}
 *  finish  job_id, status, message, result, pdf_base64, pdf_name   끝 → {}
 *
 * 스크립트 속성:
 *  - WORKER_TOKEN:      32자 이상 임의 문자열. 사무실 PC .env의 FRONT_API_TOKEN과 같게
 *  - JOBS_SHEET_ID:     작업 목록 스프레드시트 id (front와 같은 값)
 *  - RESULTS_FOLDER_ID: 결과 PDF를 둘 드라이브 폴더 id (공유하지 않는 폴더)
 *
 * 파일: 이 Code.gs + ../shared/JobsSheet.gs
 */

var WORKER_FINAL = ['done', 'failed', 'cancelled', 'rejected'];
var MAX_PDF_BYTES = 20 * 1024 * 1024;
var MAX_CALVIEW_BYTES = 10 * 1024 * 1024;  // 캘리 확인 3D 데이터 (gzip JSON, 보통 2~3MB)

function doPost(e) {
  var body;
  try {
    body = JSON.parse(e.postData.contents);
  } catch (err) {
    return json_({ error: 'bad request' });
  }
  var expected = prop_('WORKER_TOKEN');
  if (!expected || expected.length < 32 || !safeEqual_(String(body.token || ''), expected)) {
    return json_({ error: 'unauthorized' });
  }
  var lock = LockService.getScriptLock();
  if (!lock.tryLock(20000)) return json_({ error: 'busy' });
  try {
    if (body.action === 'claim') return json_(claim_());
    if (body.action === 'update') return json_(update_(body));
    if (body.action === 'finish') return json_(finish_(body));
    return json_({ error: 'unknown action' });
  } catch (err) {
    console.error(err);
    return json_({ error: 'server error' });
  } finally {
    lock.releaseLock();
  }
}

function claim_() {
  var now = Date.now();
  var status = statusSheet_();
  status.getRange('A1:B1').setValues([['last_poll', new Date(now).toISOString()]]);
  var sheet = jobsSheet_();
  // 하루에 한 번: 지난 날짜의 끝난 요청과 그 결과 파일(PDF, 3D 데이터)을 지운다
  if (String(status.getRange('B2').getDisplayValue()) !== kstDay_(now)) {
    cleanupOldJobs_(sheet, now);
    status.getRange('A2:B2').setNumberFormat('@').setValues([['last_cleanup', kstDay_(now)]]);
  }
  var jobs = readAllJobs_(sheet);
  for (var i = 0; i < jobs.length; i++) {
    var job = jobs[i];
    if (job.status !== 'queued') continue;
    if (job.stop) {  // 가져가기 전에 작업자가 취소함
      setCell_(sheet, job.row, 'status', 'cancelled');
      continue;
    }
    if (isQueueExpired_(job, now)) {
      setCell_(sheet, job.row, 'status', 'expired');
      setCell_(sheet, job.row, 'message', '점검 서버가 요청을 받지 못했습니다. 다시 요청하세요.');
      continue;
    }
    setCell_(sheet, job.row, 'status', 'claimed');
    setCell_(sheet, job.row, 'updated_at', new Date(now).toISOString());
    return { job: { id: job.id, serial: job.serial, email: job.email, role: job.role,
                    created_at: job.created_at, sig: job.sig } };
  }
  return { job: null };
}

/**
 * 오늘이 아닌 날 요청된 끝난 작업: 결과 파일을 휴지통으로 옮기고(드라이브가 30일 뒤 완전히 지움) 줄을 지운다.
 * 누가 언제 무엇을 점검했는지는 사무실 PC의 실행 기록(data/audit.db)에 남아 있다.
 */
function cleanupOldJobs_(sheet, now) {
  var jobs = readAllJobs_(sheet);
  for (var i = jobs.length - 1; i >= 0; i--) {  // 아래 줄부터 지워야 줄 번호가 안 밀린다
    var job = jobs[i];
    if (isVisibleToday_(job, now)) continue;
    ['report_file_id', 'calview_file_id'].forEach(function (col) {
      if (!job[col]) return;
      try { DriveApp.getFileById(job[col]).setTrashed(true); } catch (err) { console.warn('cleanup ' + col, err); }
    });
    sheet.deleteRow(job.row);
  }
}

function update_(body) {
  var sheet = jobsSheet_();
  var row = findJobRow_(sheet, body.job_id);
  if (!row) return { error: 'not found' };
  var job = readJob_(sheet, row);
  if (job.status === 'claimed' || job.status === 'running') {
    var progress = JSON.stringify(body.progress || {});
    if (progress.length <= CELL_LIMIT) setCell_(sheet, row, 'progress', progress);
    setCell_(sheet, row, 'status', 'running');
    setCell_(sheet, row, 'updated_at', new Date().toISOString());
  }
  return { stop: job.stop || job.status === 'cancelled' };
}

function finish_(body) {
  var status = String(body.status || '');
  if (WORKER_FINAL.indexOf(status) < 0) return { error: 'bad status' };
  var sheet = jobsSheet_();
  var row = findJobRow_(sheet, body.job_id);
  if (!row) return { error: 'not found' };
  var job = readJob_(sheet, row);
  if (FINAL_STATUSES.indexOf(job.status) >= 0 && job.status !== 'cancelled') return {};  // 이미 끝남 (재시도)

  if (body.pdf_base64) {
    var bytes = Utilities.base64Decode(String(body.pdf_base64));
    if (bytes.length <= MAX_PDF_BYTES) {
      var name = String(body.pdf_name || 'report.pdf').replace(/[^\w.\-가-힣]/g, '_').slice(0, 120);
      var blob = Utilities.newBlob(bytes, 'application/pdf', job.id + '_' + name);
      var file = DriveApp.getFolderById(prop_('RESULTS_FOLDER_ID')).createFile(blob);
      setCell_(sheet, row, 'report_file_id', file.getId());
      setCell_(sheet, row, 'report_name', name);
    }
  }
  if (body.calview_base64) {
    var cv = Utilities.base64Decode(String(body.calview_base64));
    if (cv.length <= MAX_CALVIEW_BYTES) {
      var cvFile = DriveApp.getFolderById(prop_('RESULTS_FOLDER_ID'))
        .createFile(Utilities.newBlob(cv, 'application/gzip', job.id + '_calview.json.gz'));
      setCell_(sheet, row, 'calview_file_id', cvFile.getId());
    }
  }
  if (body.result) {
    var result = JSON.stringify(body.result);
    if (result.length > CELL_LIMIT) {
      // 칸에 안 들어가면 QC 항목별 결과를 빼고 넣는다 (전체는 PDF에 있다)
      var slim = JSON.parse(result);
      if (slim.qc_summary) slim.qc_summary = { ok: slim.qc_summary.ok, truncated: true };
      result = JSON.stringify(slim);
    }
    setCell_(sheet, row, 'result', result);
  }
  setCell_(sheet, row, 'message', String(body.message || '').slice(0, 500));
  setCell_(sheet, row, 'status', status);
  setCell_(sheet, row, 'updated_at', new Date().toISOString());
  return {};
}

// 토큰 비교 시간이 값에 따라 달라지지 않게 한다
function safeEqual_(a, b) {
  a = String(a);
  b = String(b);
  if (a.length !== b.length) return false;
  var diff = 0;
  for (var i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
