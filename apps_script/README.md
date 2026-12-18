# apps_script — 구글 Apps Script 코드

구글 서버에서 도는 코드입니다. 이 폴더의 파일을 Apps Script 편집기에 붙여 넣어 배포합니다. 점검 서버(`app/`)와는 따로 배포됩니다.

| 폴더 | 무엇 | 액세스 권한 | 상태 |
|---|---|---|---|
| `robot_list/` | 사내 로봇 목록 시트 → 점검 서버로 시리얼·IP·기종 목록 제공 (토큰, 읽기 전용) | 모든 사용자 + 토큰 | 운영 중 |
| `front/` | 작업자 화면: 로그인, 점검 요청, 진행·결과, PDF | **뉴빌리티 도메인만** | 시험 |
| `worker_api/` | 사무실 PC(점검 서버) 전용 창구: 요청 가져가기, 진행 상황·결과 올리기 | 모든 사용자 + 토큰 | 시험 |
| `shared/` | `JobsSheet.gs`: 작업 목록 시트 공통 코드. **front와 worker_api 둘 다에** 붙여 넣는다 | | |

## 작업 주고받기 구조

```
작업자 ──회사 계정──▶ front ──서명한 요청──▶ [작업 목록 시트] ◀──토큰── worker_api ◀── 사무실 PC (몇 초마다 물음)
                                                                                      └─▶ bastion ─▶ 로봇
```

- front와 worker_api는 따로 배포한다. front는 회사 계정만 들어와서 프로그램(사무실 PC)이 부를 수 없기 때문이다.
- 작업 목록 시트와 결과 PDF 폴더는 프로젝트 소유자만 볼 수 있게 두고 **공유하지 않는다.**
- 사무실 PC는 받은 요청을 다시 검사한다(`app/relay/jobs.py`): 서명(JOB_SIGNING_KEY), 10분 유효 시간,
  같은 요청 재사용, 이메일 도메인, 시리얼 형식, 로봇 목록. 시트를 누가 고쳐도 서명 없는 요청은 실행되지 않는다.
- 앞단으로 가는 것: 단계별 진행, QC 요약, 카메라별 영상 유무, 로거 경고, 결과 PDF. 가지 않는 것: 로봇 IP,
  비밀번호, bastion 정보, 상세 로그, 서버 경로. (결과 PDF에는 지금처럼 로봇 IP가 들어 있다)

## front 로그인 시험판 설치·시험

회사 계정(`@neubility.co.kr`)으로 진행합니다. 개인 계정으로 만들면 "도메인 사용자만" 옵션이 나오지 않습니다.

1. [script.google.com](https://script.google.com) → 새 프로젝트 → 이름 `로봇 원격 점검 앞단 (시험판)`
2. 프로젝트 설정(톱니바퀴) → **"appsscript.json 매니페스트 파일을 편집기에 표시"** 켜기
3. 편집기에서 파일 3개를 이 폴더 내용으로 채우기
   - `appsscript.json` ← `front/appsscript.json`
   - `Code.gs` ← `front/Code.gs`
   - HTML 파일 `Index` 새로 만들기 ← `front/Index.html`
4. 프로젝트 설정 → 스크립트 속성
   - `ALLOWED_DOMAIN` = `neubility.co.kr`
   - `VD_ACCOUNTS` = VD 공용 계정 이메일 (아직 없으면 시험용으로 본인 이메일을 넣어 "VD 역할" 화면도 확인)
5. 배포 → 새 배포 → 유형 **웹 앱** → 실행 사용자 **나** → 액세스 권한 **뉴빌리티 내 모든 사용자** → 배포
6. 처음 배포할 때 권한 승인 창이 뜨면 본인이 승인 (요청 권한: 이메일 주소 보기)

### 확인할 것

| 시험 | 기대 결과 |
|---|---|
| 회사 계정으로 웹 앱 주소 열기 | "접속이 허용되었습니다", 역할 "뉴빌리티 직원" |
| [서버에서 다시 확인] 클릭 | "서버 확인 통과: <이메일> (staff)" |
| `VD_ACCOUNTS`에 넣은 계정으로 열기 | 역할 "VD 공용 계정" |
| 시크릿 창에서 **개인 gmail**로 열기 | 구글이 막음 (권한 없음 안내, 우리 화면이 안 뜸) |
| 로그인 안 한 시크릿 창으로 열기 | 구글 로그인 화면으로 이동 |
| 실행 기록 (편집기 왼쪽 "실행") | 접속마다 `access` 기록 (허용·거절, 이메일) |

### 회사 계정인데 "접근 권한이 없습니다"가 뜰 때

화면 아래 확인 코드를 봅니다. 실행 기록의 `access` 줄 `reason`과 같습니다.

| 확인 코드 | 원인 | 조치 |
|---|---|---|
| `NOT_CONFIGURED` | 스크립트 속성 `ALLOWED_DOMAIN`이 없거나 형식이 틀림 (설정이 빠지면 열리지 않고 닫히게 해 둠) | 값을 `neubility.co.kr`로 넣고 새로고침 (재배포 필요 없음) |
| `NO_EMAIL` | 이메일 권한 없음 (`appsscript.json` 미반영) | 매니페스트를 붙여 넣고 새 버전으로 재배포, 권한 승인 |
| `DOMAIN` | 이메일 도메인이 설정값과 다름 | `ALLOWED_DOMAIN` 철자 확인 |

코드(`Code.gs`, `Index.html`)를 고쳤을 때는 배포 → 배포 관리 → 수정 → 버전 "새 버전"으로 다시 배포해야 반영됩니다(주소는 그대로). 스크립트 속성만 바꿨을 때는 새로고침이면 됩니다.

### 지켜야 할 것

- 액세스 권한을 **"모든 사용자"로 바꾸지 않습니다.** 바꿔도 코드가 도메인을 다시 확인해서 막지만, 구글 쪽 첫 번째 잠금이 풀립니다.
- 프로젝트 소유자는 회사 계정이어야 합니다. 담당자가 바뀌면 소유권을 넘깁니다.

## 작업 주고받기 설치

비밀 값 두 개를 새로 만든다. 서로 다른 값으로, 각각 32자 이상 임의 문자열 (예: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`).
값은 화면이나 채팅에 붙여 넣지 말고 스크립트 속성과 `.env`에만 넣는다.

| 이름 | 넣는 곳 |
|---|---|
| 서명 키 | front 스크립트 속성 `JOB_SIGNING_KEY`, 사무실 PC `.env`의 `JOB_SIGNING_KEY` |
| 창구 토큰 | worker_api 스크립트 속성 `WORKER_TOKEN`, 사무실 PC `.env`의 `FRONT_API_TOKEN` |

1. **작업 목록 시트:** 회사 드라이브에 빈 스프레드시트 `로봇 원격 점검 작업 목록`을 만든다(공유하지 않음).
   주소의 `/d/`와 `/edit` 사이가 id다. 탭은 처음 쓸 때 코드가 만든다.
2. **결과 폴더:** 드라이브에 폴더 `로봇 원격 점검 결과`를 만든다(공유하지 않음). 주소 끝부분이 id다.
3. **front 갱신:** 편집기에 `JobsSheet.gs` 파일을 추가해 `shared/JobsSheet.gs`를 붙이고, `Code.gs`·`Index.html`·`appsscript.json`을
   새 내용으로 바꾼다. 스크립트 속성에 `JOBS_SHEET_ID`, `JOB_SIGNING_KEY` 추가.
   배포 → 배포 관리 → 수정 → 새 버전. 권한이 늘었으므로(시트, 드라이브 읽기) 승인 창이 뜬다.
4. **worker_api 새 프로젝트:** 회사 계정으로 새 프로젝트 `로봇 원격 점검 창구`. 매니페스트 표시 켜고
   `worker_api/appsscript.json`, `worker_api/Code.gs`, `shared/JobsSheet.gs`(파일 이름 `JobsSheet`)를 붙인다.
   스크립트 속성 `WORKER_TOKEN`, `JOBS_SHEET_ID`, `RESULTS_FOLDER_ID`.
   배포 → 새 배포 → 웹 앱, 실행 사용자 **나**, 액세스 권한 **모든 사용자** → 승인 → 웹 앱 URL 복사.
5. **사무실 PC `.env`:** `FRONT_API_URL`(4의 URL), `FRONT_API_TOKEN`, `JOB_SIGNING_KEY`를 넣고 서버를 다시 켠다
   (`systemctl --user restart vdcheck`). 로그에 `relay:` 오류가 없으면 연결된 것이다.
6. **확인:** front 화면에 "점검 서버 연결됨"이 보이면 된다. 시리얼을 넣고 [점검 시작] → 진행 단계 → 결과·PDF.

### 캘리 확인 3D 화면 추가 (2026-12-18)

점검 결과에 [캘리 확인 (3D 캡처 → PDF)] 버튼이 생긴다. 사무실 PC가 점구름(gzip, 2~3MB)을 결과 폴더에 같이 올리고,
front가 three.js로 보여 준다. 캡처 3장을 결과 PDF 뒤에 붙이는 일은 작업자 브라우저 안에서 한다(내려받기만, 드라이브에 다시 올리지 않음).

1. **worker_api:** `Code.gs`, `JobsSheet`(← `shared/JobsSheet.gs`)를 새 내용으로 바꾸고 새 버전으로 배포.
   작업 목록 시트에 `calview_file_id` 칸이 생긴다(제목 줄은 코드가 맞춘다).
2. **front:** `Code.gs`, `Index`, `JobsSheet`를 새 내용으로 바꾸고, HTML 파일 **`Calview`** 를 새로 만들어
   `front/Calview.html`을 붙인다. 새 버전으로 배포(권한은 그대로).
   - `Calview.html`은 자동 생성 파일이다. 화면을 고칠 때는 `apps_script/front/src/calview.js`·`calview.css`를 고치고
     `.venv/bin/python scripts/build_front_calview.py`로 다시 만든다.
   - three.js·pdf-lib은 jsDelivr에서 받는다(무결성 해시로 검사). 회사 망에서 jsDelivr가 막혀 있으면 3D 화면이 뜨지 않는다.
3. 새 점검부터 버튼이 보인다(이전 점검에는 3D 데이터가 없다).

### 결과 보관: 오늘 것만 (2026-12-18)

- front는 본인 요청 중 **오늘(한국 시각) 요청한 것**만 목록에 보여 주고 열 수 있다. 진행 중인 요청은 날짜가 바뀌어도 보인다.
- worker_api가 하루 한 번(그날 첫 요청 확인 때) 지난 날짜의 끝난 요청을 시트에서 지우고, 결과 PDF·3D 데이터를
  드라이브 휴지통으로 옮긴다(30일 뒤 드라이브가 완전히 지움). 마지막 정리 날짜는 `status` 탭 B2.
- 누가 언제 어떤 기체를 점검했는지는 사무실 PC 실행 기록(`.venv/bin/python -m app.core.audit`)에 남는다.
- 적용: `shared/JobsSheet.gs`를 **두 프로젝트 모두**, 그리고 `front/Code.gs`, `worker_api/Code.gs`를 바꾸고 각각 새 버전으로 배포.

### 문제가 생기면

| 증상 | 확인할 것 |
|---|---|
| "점검 서버가 꺼져 있습니다" | 사무실 PC 서버가 켜져 있는지, `.env`의 세 값, 서버 로그의 `relay:` 줄 (`journalctl --user -u vdcheck`) |
| 서버 로그 `relay: claim: not json` | worker_api 액세스 권한이 "모든 사용자"인지, URL이 `/exec`로 끝나는지 |
| 서버 로그 `relay: claim: unauthorized` | `WORKER_TOKEN`과 `FRONT_API_TOKEN`이 같은지 |
| "요청을 확인할 수 없습니다" (거절) | 서버 로그 `rejected job ... bad signature`면 두 `JOB_SIGNING_KEY`가 같은지 |
| 계속 "기다리는 중"이다가 "처리되지 않았습니다" | 10분 안에 사무실 PC가 가져가지 못함. 서버 상태·인터넷 확인 |

코드를 고치면 각 프로젝트에서 새 버전으로 다시 배포해야 한다. `shared/JobsSheet.gs`를 고쳤으면 **두 프로젝트 모두**.
