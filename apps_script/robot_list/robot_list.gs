/**
 * VD 점검 웹툴용 로봇 목록 웹 앱 (구글 Apps Script).
 *
 * 점검 서버가 몇 분마다 이 웹 앱을 불러 시리얼 번호 → IP·기체 종류 목록을 받아 간다.
 * 서버가 사내망 안에 있어서 구글이 서버로 보내는(push) 방식은 쓸 수 없고, 서버가 가져간다(pull).
 *
 * 설치 (docs/INSTALL.md "시리얼 번호 → IP·기종 목록"):
 *  1. ubase_robot_ip 시트 → 확장 프로그램 → Apps Script → 이 파일 내용을 붙여 넣고 저장
 *  2. 프로젝트 설정 → 스크립트 속성 → TOKEN 추가 (긴 임의 문자열. 서버 .env의 ROBOT_LIST_TOKEN과 같게)
 *  3. 배포 → 새 배포 → 유형: 웹 앱 / 실행 사용자: 나 / 액세스 권한: 모든 사용자 → 배포
 *  4. 나온 웹 앱 URL을 서버 .env의 ROBOT_LIST_URL에 넣고 서버를 다시 켠다
 *
 * 토큰이 맞을 때만 목록을 돌려준다. 시트를 고치는 기능은 없다(읽기 전용).
 * 돌려주는 값: A열 시리얼, B열 IP, C열 기체 종류. D열(비고) 등 나머지는 보내지 않는다.
 */

var SHEET_NAME = 'main';

function doPost(e) {
  var expected = PropertiesService.getScriptProperties().getProperty('TOKEN');
  var given = '';
  try {
    given = JSON.parse(e.postData.contents).token || '';
  } catch (err) {
    given = '';
  }
  if (!expected || expected.length < 20 || !safeEqual_(given, expected)) {
    return json_({ error: 'unauthorized' });
  }

  var sheet = SpreadsheetApp.getActiveSpreadsheet().getSheetByName(SHEET_NAME);
  var last = sheet.getLastRow();
  var rows = last < 2 ? [] : sheet.getRange(2, 1, last - 1, 3).getDisplayValues();
  rows = rows.filter(function (r) { return String(r[0]).trim() !== ''; });
  return json_({ rows: rows });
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
