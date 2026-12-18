# 보안 검토 자료 — 로봇 원격 점검

> 대상: 뉴빌리티 개발팀 보안 검토
> 작성: Gabmin (RX팀), 2026-12-18 기준 코드
> 배경: 2026-12-16 보안 검토 의견("상용 수준 로그인 필요, 자체 로그인 금지", "인터넷에 열린 앱이 로봇에 직접 접속하면 안 됨", "EC2 대신 로컬 PC")에 맞춰 구조를 바꿨다.
> 이전 구조(로그인 없는 사내 웹 화면)는 2026-12-18에 코드째 없앴다.

---

## 1. 한 줄 요약

작업자는 **구글 회사 계정으로 로그인한 Apps Script 화면(front)** 에 기체 시리얼만 넣는다. 요청은 서명되어 구글 시트에 적히고,
**사무실 PC가 밖으로만 연결해 요청을 가져가** bastion을 거쳐 로봇에서 정해진 점검 명령(QC, 데이터 로거 정지/재시작, 13초 녹화, 녹화 파일 삭제)을 실행한다.
비밀 정보(bastion 계정, 로봇 공용 비밀번호)는 **사무실 PC에만** 있고, 사무실 PC는 **받는 포트가 없다.** 임의 명령 실행·터미널 기능은 없다.

## 2. 구조와 데이터 흐름

```
[작업자 브라우저]
   │ HTTPS, 구글 로그인 (neubility.co.kr 계정만. VD프렌즈는 회사가 발급한 공용 계정)
   ▼
[front: Apps Script 웹 앱]  액세스 "도메인 사용자", 실행 계정 = 배포자
   │ 요청을 서명(HMAC-SHA256)해 작업 목록 시트에 적음 / 결과 읽기
   ▼
[작업 목록 시트 + 결과 폴더]  배포자(Gabmin) 내 드라이브, 공유 없음
   ▲
   │ 5초마다 HTTPS (사무실 PC → 구글 방향만), 토큰
[worker_api: Apps Script 웹 앱]  액세스 "모든 사용자", 토큰(WORKER_TOKEN)이 맞을 때만 답함
   ▲
   │
[사무실 PC: 점검 서버 python -m app.main]  .env(비밀 정보), data/ (bag, 결과, 실행 기록, 호스트 키)
   │ SSH (비밀번호 인증, asyncssh)
   ▼
[bastion.neubie.co.kr] ── direct-tcpip 터널 ──▶ [로봇 메인보드 :22]
                                                 linkxavier(R2) / linkorinagx(R3)
```

점검 한 번의 흐름:

1. 작업자: front에 로그인 → 시리얼 입력 → front가 매 호출마다 계정 도메인을 다시 확인하고, 요청 `v1|id|serial|email|role|created_at`에 `JOB_SIGNING_KEY`로 서명해 시트에 적음
2. 사무실 PC: worker_api에 "가져갈 요청 있어?"(claim) → 요청을 받으면 **다시 검사**: 서명, 10분 유효 시간, 재사용(`data/relay_seen.json`), 이메일 도메인, 역할, 시리얼 형식, 계정별 횟수(기본 1시간 10번)
3. 사무실 PC가 사내 로봇 목록(구글 시트, 5분마다 가져옴)에서 시리얼 → IP·기종을 찾음. 목록에 없으면 거절
4. bastion에 SSH 로그인 → bastion을 거쳐 로봇에 SSH 로그인 (로봇 비밀번호 후보: 기본 → **인증 실패일 때만** 예비)
5. 로봇에서 실행하는 명령 (모두 서버 코드의 고정 템플릿, `app/robot/commands.py`)
   - `echo __ok__` (연결 확인)
   - 카메라 5초 녹화: `rm -rf <bag 경로> && timeout --signal=INT 5 ros2 bag record -o <bag 경로> <카메라 토픽들>` (QC보다 먼저. R3의 qc가 카메라 영상을 만드는 서비스를 멈추기 때문)
   - `bash -ic qc` (QC 점검, 마지막 항목이 나오면 닫음). 로봇의 `qc`는 별칭이며 실행 시 `sudo systemctl start autonomy-system-monitor.service`도 한다. R2는 sudo에 비밀번호가 필요 없다(NOPASSWD)
   - (R3만) 점검 시작 때와 qc 뒤 `systemctl is-active` / `sudo systemctl start autonomy-perception-2d.service`: 평소 켜져 있어야 하는데 R3 qc가 멈추는 서비스가 꺼져 있으면 켬. 서비스명은 `config/models.yaml`의 고정값
   - `sudo systemctl stop autonomy-data-logger.service`
   - `ros2 topic info <토픽> -v` (publisher 확인)
   - `rm -rf <bag 경로> && timeout --signal=INT 13 ros2 bag record -o <bag 경로> <토픽들>` (캘리 13초)
   - `ros2 bag info <bag 경로>`
   - (SFTP로 bag 다운로드)
   - `rm -rf <bag 경로들>` (정리, **항상 실행**)
   - `sudo systemctl start ... ; sudo systemctl status ...` (정리, **항상 실행**)
6. 사무실 PC: 진행 상황과 결과를 worker_api로 올림. **보내는 것은 작업자가 볼 내용뿐**(단계별 상태, QC 요약, 녹화 메시지 수, 카메라별 영상 유무, 로거 상태)이고,
   로봇 IP·상세 로그·서버 경로·QC 원본은 보내지 않는다(`app/relay/worker.py`의 `front_result`). 결과 PDF(로봇 IP 없음, 파일 이름은 시리얼)와
   캘리 확인 3D 데이터(포인트 좌표만)는 결과 폴더에 저장된다
7. 실행 기록을 사무실 PC `data/audit.db`에 남김 (영구, 접속 칸은 `front:<요청한 이메일>`)
8. front의 결과는 **본인 요청, 오늘(한국 시각) 것만** 보인다. worker_api가 하루 한 번 지난 날짜의 요청 줄을 지우고 결과 파일을 휴지통으로 옮긴다

## 3. 열린 곳

| 어디 | 누가 닿을 수 있나 | 보호 |
|---|---|---|
| **사무실 PC** | 없음. **받는 포트를 열지 않는다**(웹 서버 없음). 나가는 연결만: bastion:22, `script.google.com`(HTTPS) | — |
| front (Apps Script 웹 앱) | `neubility.co.kr` 구글 계정 (구글이 로그인 처리, 2단계 인증 등 회사 Workspace 정책 적용) | 서버 함수마다 계정 도메인 재확인(`requireUser_`). 결과는 본인 요청만 |
| worker_api (Apps Script 웹 앱) | 주소를 아는 누구나 요청은 보낼 수 있음 | 32자 이상 토큰이 맞지 않으면 `unauthorized`만 돌려줌(길이 고정 비교). 시리얼·서명을 만들 수는 없어서, 토큰이 새도 **가짜 점검 요청을 만들 수는 없다**(서명 키는 front에만) |
| 로봇 목록 웹 앱 (`apps_script/robot_list`) | 주소를 아는 누구나 | 토큰. 읽기 전용(시리얼·IP·기종) |
| 작업 목록 시트, 결과 폴더 | 배포자(Gabmin)만 | 공유하지 않음. 공유 드라이브에 두지 않음(공유 드라이브 구성원이 서명된 요청 줄을 볼 수 있으므로) |

## 4. 비밀 정보

| 항목 | 어디에 | 비고 |
|---|---|---|
| `BASTION_USER`, `BASTION_PASSWORD` | 사무실 PC `.env` (git 제외, 권한 600) | **지금은 Gabmin 개인 계정.** 공용 계정으로 바꿀 때 `.env`만 고치면 됨 |
| `ROBOT_PASSWORD_PRIMARY`, `ROBOT_PASSWORD_FALLBACK` | 사무실 PC `.env` | **전체 로봇 공용 비밀번호.** 사무실 PC가 털리면 모든 로봇의 메인보드 계정과 sudo가 노출된다 |
| `JOB_SIGNING_KEY` | 사무실 PC `.env`, front 스크립트 속성 | 요청 서명 키. front 프로젝트 편집 권한이 있는 사람은 볼 수 있다(지금은 Gabmin만) |
| `FRONT_API_TOKEN` = `WORKER_TOKEN` | 사무실 PC `.env`, worker_api 스크립트 속성 | 새면: 요청 가로채기·가짜 결과 올리기 가능, 가짜 요청 만들기는 불가 |
| `ROBOT_LIST_URL`, `ROBOT_LIST_TOKEN` | 사무실 PC `.env`, robot_list 스크립트 속성 | 새면 사내 로봇 시리얼·IP·기종 목록을 받을 수 있다. 시트를 고칠 수는 없다 |
| 호스트 키 기록 | 사무실 PC `data/known_hosts.json` | 비밀은 아니지만 위·변조되면 안 됨 |

**구글 쪽(front, worker_api, 시트, 드라이브)에는 bastion 정보와 로봇 비밀번호가 없다.**

다루는 방식:

- 코드, 문서, git, 설정 예시(`.env.example`)에 실제 값이 없다. 커밋 시 gitleaks 훅으로 검사한다(`.pre-commit-config.yaml`).
- 코드 안에서도 `SecretStr`로만 들고, SSH 인증과 프롬프트 응답 때만 꺼낸다.
- 원격 출력에서 **비밀번호 프롬프트 줄과 비밀번호가 섞인 줄은 아예 버린다**(가리지 않고 빼버림). 앞단으로 보내는 내용·결과 파일·PDF·실행 기록·상세 로그에 비밀번호가 없음을 테스트로 확인한다.
- 어느 후보(기본/예비)로 접속됐는지도 남기지 않는다.
- 기존 데스크탑 툴의 "ID/PW 기억하기"(평문 저장)는 옮기지 않았다. 기존 지침서(평문 비밀번호 포함)는 `legacy/`에 있고 git에서 제외했다.

## 5. 할 수 있는 일을 줄인 장치

| 장치 | 내용 | 코드 |
|---|---|---|
| 로그인 | 구글 회사 계정만(자체 로그인 없음). VD 공용 계정은 `VD_ACCOUNTS`로 역할 구분 | `apps_script/front/Code.gs` |
| 요청 서명 | front가 서명, 사무실 PC가 서명·10분 유효·재사용·도메인·역할·시리얼을 다시 검사 | `app/relay/jobs.py` |
| 입력 최소화 | 작업자 입력은 시리얼 번호뿐. IP·기종은 사내 로봇 목록에서만 온다 | `app/robot/robot_list.py`, `app/core/validation.py` |
| IP 형식 검증 | IPv4 엄격 검증(전각 숫자·앞자리 0·셸 문자 거부), 루프백·0.0.0.0·멀티캐스트 거부 | `app/core/validation.py` |
| 고정 명령 템플릿 | 명령에 들어가는 값은 기종 설정과 서버가 만든 bag 경로뿐, 모두 `shlex.quote`. 작업자 입력은 명령 문자열에 들어가지 않는다 | `app/robot/commands.py` |
| 설정값 검증 | `config/models.yaml`의 계정·경로·토픽·서비스명은 셸 안전 문자만 허용, 아니면 서버가 뜨지 않음 | `app/core/models_config.py` |
| `rm -rf` 대상 제한 | `/media/link/` 아래 서버가 만든 이름(`cali_<시각>`, `cam_<시각>`)만 | `app/robot/commands.py` |
| 무조건 정리 | 카메라 녹화 이후 실패·중지·연결 끊김·서버 종료에도 bag 삭제와 로거 재시작 실행(끊기면 재접속) | `app/inspection/flow.py`, `app/main.py` |
| 같은 로봇 동시 점검 금지 | 로봇 IP별 잠금 | `app/inspection/manager.py` |
| 동시 점검 수·횟수 제한 | 서버 전체 동시 5개, 계정별 1시간 10번(설정 가능) | `app/inspection/manager.py`, `app/relay/ratelimit.py` |
| 앞단에 보내는 내용 제한 | 로봇 IP·로그·경로·QC 원본 제외, PDF도 IP 제외 | `app/relay/worker.py`, `app/results/report.py` |
| 실행 기록 | 시간, 요청 계정, 기종, 로봇 IP, 단계별 결과, 로거 최종 상태, QC 요약. 사무실 PC에만, 고치는 경로 없음 | `app/core/audit.py` |
| 보관 기간 | 사무실 PC의 bag·결과 24시간, 앞단 결과는 그날만(다음 날 휴지통). 실행 기록은 유지 | `app/inspection/manager.py`, `apps_script/worker_api/Code.gs` |
| 호스트 키 | 처음 보는 키 기록, 이후 바뀌면 중단(accept-new). bastion과 로봇 모두 | `app/robot/ssh.py` |

## 6. 남은 위험

| # | 위험 | 심각도 | 지금의 완화 | 남는 위험 |
|---|---|---|---|---|
| R1 | 회사 계정이 있는 사람(또는 VD 공용 계정을 아는 사람)은 목록의 **모든 기체**를 점검할 수 있다 → 로봇의 데이터 로거를 1~2분 멈춘다 | 중간 (로거는 정리 단계에서 다시 켜고, 실패하면 화면에 경고) | 구글 로그인, 계정별 횟수 제한, 같은 로봇 잠금, 실행 기록에 계정이 남음 | VD 공용 계정은 여러 명이 같이 써서 사람 단위로는 구분되지 않는다 |
| R2 | 로봇 목록 시트를 고칠 수 있는 사람은 접속 대상 IP를 바꿀 수 있다 | 낮음 | 목록 IP만 사용, 형식 검증 | 시트 편집 권한 관리에 달려 있다 |
| R3 | bastion 계정이 개인 계정이다 | 중간 | `.env`로만 관리 | 모든 접속이 개인 계정으로 남는다 → 공용 계정으로 바꿔야 한다 |
| R4 | 사무실 PC가 공용 로봇 비밀번호를 들고 있다 | 높음(PC 침해 시) | 받는 포트 없음, `.env` 권한 600, 로그·앞단에 없음 | PC 침해 = 전체 로봇 계정 노출 |
| R5 | front·worker_api 프로젝트와 시트가 Gabmin 개인 드라이브에 있다 | 중간 | 공유 없음 | 담당자가 바뀌면 옮겨야 한다. 회사 SSO(2027-02 예정)가 생기면 앞단을 그쪽으로 옮기는 것을 검토 |
| R6 | front가 three.js·pdf-lib을 jsDelivr(CDN)에서 받는다 | 낮음 | 버전 고정 + 무결성 해시(SRI): 내용이 바뀌면 브라우저가 실행하지 않음 | CDN이 막히면 캘리 확인 화면만 안 뜬다 |

## 7. 제3자 구성요소

| 구성요소 | 용도 | 라이선스 | 검토 포인트 |
|---|---|---|---|
| Google Apps Script, 시트, 드라이브 | 로그인·작업자 화면·요청/결과 전달 | 회사 Workspace | 비밀 정보는 두지 않음(서명 키·토큰 제외, 4장) |
| three.js r170, pdf-lib 1.17.1 | front의 캘리 확인 3D 화면, 캡처를 결과 PDF에 붙이기(작업자 브라우저 안에서) | MIT (`apps_script/front/src/vendor/*/LICENSE*`) | jsDelivr에서 받고 SRI로 검사. 저장소의 npm 원본으로 해시를 계산한다(`scripts/build_front_calview.py`) |
| Noto Sans CJK KR (부분집합) | 결과 PDF 한글 | SIL OFL 1.1 (`app/results/fonts/OFL.txt`) | |
| Python 패키지 | asyncssh, fpdf2, pydantic 등 (웹 프레임워크 없음) | 각자 | `requirements.txt`에 버전 전부 고정. `pip-audit` 결과: Pillow 12.3.0에 알려진 취약점 → 13.0.0에서 해결. 13.0.0은 Python 3.11 이상만 지원하므로 **운영 PC는 Python 3.11 이상** |

## 8. 장기 개선 제안

1. **로봇에 서버 전용 SSH 키 배포** → 공용 비밀번호를 사무실 PC에서 없앤다(R4). 키는 로봇별로 폐기 가능.
2. **로봇 sudoers에 필요한 명령만 비밀번호 없이 허용**: `systemctl stop/start/status autonomy-data-logger.service`.
3. **bastion 공용 계정 권한 최소화**: 셸 없이 포워딩만(`authorized_keys`의 `restrict,port-forwarding` 또는 `PermitOpen <로봇 대역>:22`).
4. **VD 공용 계정을 사람별 계정으로**(R1), 회사 SSO 도입 시 앞단 이전(R5).

## 9. 검토자가 직접 확인하는 방법

```bash
python3 -m virtualenv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q                       # 테스트 전체 (가짜 bastion·로봇·앞단과 실제 SSH 통신)
.venv/bin/pip-audit -r requirements.txt --no-deps --disable-pip
ss -ltnp | grep python                              # 사무실 PC: 점검 서버가 받는 포트가 없음을 확인
```

관련 테스트: `tests/test_relay.py`(서명·유효 시간·재사용·도메인 검사, 앞단에 IP·로그가 안 가는지, PDF에 IP 없음), `tests/test_ssh.py`(비밀번호 후보·호스트 키·프롬프트), `tests/test_inspection.py`(무조건 정리·비밀번호 미노출), `tests/test_security_records.py`(실행 기록·횟수 제한·보관 기간·서버 종료 시 정리), `tests/test_commands_validation.py`(입력·명령 템플릿).
