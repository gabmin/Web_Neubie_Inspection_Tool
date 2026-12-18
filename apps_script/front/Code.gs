/**
 * 로봇 원격 점검 앞단 — 로그인 시험판 (구글 Apps Script 웹 앱).
 *
 * 확인하려는 것: 회사 구글 계정(@neubility.co.kr)만 들어오고, 그 밖의 계정은 막히는지.
 * 점검 기능은 아직 없다. 설치·시험 방법은 apps_script/front/README.md.
 *
 * 막는 곳이 두 군데다.
 *  1. 구글: 배포 설정 "액세스 권한: 뉴빌리티 도메인 사용자"(appsscript.json의 access: DOMAIN).
 *     회사 워크스페이스 소속이 아닌 계정은 이 코드에 닿기 전에 구글이 막는다.
 *  2. 이 코드: 접속한 사람의 이메일 도메인을 다시 확인한다(배포 설정을 실수로 바꿔도 막히게).
 *     화면을 열 때뿐 아니라 서버 함수를 부를 때마다 확인한다. 나중에 [점검 시작]도 같은 검사를 거친다.
 *
 * 역할:
 *  - staff: 회사 계정 누구나. 모든 등록 기체 점검 가능(점검 기능을 붙일 때 적용)
 *  - vd:    스크립트 속성 VD_ACCOUNTS에 적힌 VD 공용 계정. VD 담당 기체만(점검 기능을 붙일 때 적용)
 *
 * 스크립트 속성 (프로젝트 설정 → 스크립트 속성):
 *  - ALLOWED_DOMAIN: neubility.co.kr
 *  - VD_ACCOUNTS:    VD 공용 계정 이메일. 여러 개면 쉼표로 구분 (없으면 비워 둠)
 */

function doGet() {
  var template = HtmlService.createTemplateFromFile('Index');
  template.user = checkUser_();
  return template.evaluate()
    .setTitle('로봇 원격 점검 (로그인 시험판)')
    .addMetaTag('viewport', 'width=device-width, initial-scale=1');
}

/** 화면의 [서버에서 다시 확인] 버튼이 부른다. 나중에 점검 요청 함수도 맨 앞에서 requireUser_()를 부른다. */
function whoAmI() {
  var user = requireUser_();
  return { email: user.email, role: user.role, checkedAt: new Date().toISOString() };
}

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
  // 접속 기록 (Apps Script 실행 기록에 남는다). 거절도 남긴다
  console.log(JSON.stringify({ event: 'access', ok: result.ok, email: result.email, role: result.role || '', reason: result.reason || '' }));
  return result;
}

function allowedDomain_() {
  var value = PropertiesService.getScriptProperties().getProperty('ALLOWED_DOMAIN') || '';
  value = value.trim().toLowerCase();
  // 도메인 형식만 허용 (빈 값이나 '*' 같은 값으로 전체가 열리지 않게)
  return /^[a-z0-9-]+(\.[a-z0-9-]+)+$/.test(value) ? value : '';
}

function vdAccounts_() {
  var value = PropertiesService.getScriptProperties().getProperty('VD_ACCOUNTS') || '';
  return value.split(',')
    .map(function (s) { return s.trim().toLowerCase(); })
    .filter(function (s) { return s; });
}
