# 보안 검토 자료 — VD프렌즈용 원격 로봇 점검 웹툴

> 대상: 뉴빌리티 개발팀 보안 검토
> 작성: Gabmin (RX팀), 2026-12-07 기준 코드
> 상태: 가짜 bastion·로봇으로 검증한 뒤, 2026-12-09 실제 R2·R3 점검과 기존 툴 비교까지 마쳤다(`docs/OPEN_QUESTIONS.md`).
> 현재 배포: **사내망 시험 배포, 로그인 없음**(`docs/INSTALL.md` 0장). 아래 6장의 위험은 외부 공개 전에 반드시 다룬다.
> 이 문서의 목적: 운영에 올리기 전에 **접근 제어 방식**을 정하고, 아래 "남은 위험"을 받아들일지 판단하는 것.

---

## 1. 한 줄 요약

로그인 없는 웹페이지에서 버튼 하나로, **서버가 들고 있는 bastion 계정과 로봇 공용 비밀번호**로 로봇에 SSH 접속해 정해진 점검 명령(QC, 데이터 로거 정지/재시작, 13초 녹화, 녹화 파일 삭제)을 실행한다.
작업자는 **기체 시리얼 번호만** 입력한다. 접속할 IP와 기종은 서버가 사내 로봇 목록(구글 시트)에서 찾는다. 임의 명령 실행·터미널 기능은 없다.
**가장 큰 위험은 "주소를 아는 누구나 bastion이 닿는 아무 IP에 대해 점검을 시작할 수 있다"는 점**이고, 운영 전에 앞단 접근 제어가 필요하다(6장).

## 2. 구조와 데이터 흐름

```
[작업자 브라우저]
   │ HTTP(S)  ← 운영 시 앞단(리버스 프록시·로드밸런서)에서 HTTPS와 접근 제어
   ▼
[웹 서버: FastAPI, uvicorn]  data/ (bag, 결과, 실행 기록, 호스트 키)
   │ SSH (비밀번호 인증, asyncssh)
   ▼
[bastion.neubie.co.kr] ── direct-tcpip 터널 ──▶ [로봇 메인보드 :22]
                                                 linkxavier(R2) / linkorinagx(R3)
```

점검 한 번의 흐름:

1. 작업자: 기체 시리얼 번호 입력 → `POST /runs` → 서버가 로봇 목록에서 IP·기종을 찾음 (목록은 서버가 구글 Apps Script 웹 앱에서 5분마다 가져옴)
2. 서버: bastion에 SSH 로그인 → bastion을 거쳐 로봇에 SSH 로그인 (로봇 비밀번호 후보: 기본 → **인증 실패일 때만** 예비)
3. 서버가 로봇에서 실행하는 명령 (모두 서버 코드의 고정 템플릿, `app/robot/commands.py`)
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
4. 서버: bag을 MCAP으로 변환해 서버에 보관 (24시간), 결과 화면·결과 PDF·브라우저 뷰어로 보여줌
5. 실행 기록을 `data/audit.db`에 남김 (영구)

## 3. 외부에 열리는 포트와 경로

앱은 uvicorn 한 포트(예: 8000)만 연다. **운영에서는 이 포트를 직접 열지 말고 앞단 프록시만 열 것.**

| 메서드 | 경로 | 하는 일 | 비고 |
|---|---|---|---|
| GET | `/` | 시작 화면 | |
| GET | `/robots/lookup?serial=` | 시리얼 번호로 로봇 IP·기종 조회 (시작 화면 자동 입력) | 시리얼 하나에 IP·기종 하나만 돌려줌. 목록 전체는 보내지 않음. 사내 로봇 IP가 노출될 수 있으므로 외부 공개 전 앞단 인증 필요 |
| POST | `/runs` | 점검 시작 | Origin/Referer 같은 사이트 확인(CSRF), 접속 IP별 속도 제한, 동시 점검 수 제한 |
| GET | `/runs/{id}` | 진행·결과 화면 | `id`는 추측 불가 임의 값(128비트) |
| GET | `/runs/{id}/events` | 진행 상황 (SSE) | 상세 로그는 보내지 않음 |
| POST | `/runs/{id}/stop` | 점검 중지 | CSRF 확인. 중지해도 정리는 실행 |
| GET | `/runs/{id}/report.pdf` | 결과 PDF | |
| GET | `/runs/{id}/calview` | 캘리 확인 3D 화면 (three.js, 캡처 3장을 PDF 뒤에 붙임) | 점검 화면과 같은 엄격한 CSP. three.js·pdf-lib은 서버 파일(`/static/vendor`) |
| GET | `/runs/{id}/calview.json.gz` | 3D 화면용 포인트클라우드 (녹화 앞 10초, mm 정수) | 그 점검이 만든 파일만. 좌표뿐이고 IP·경로 없음 |
| GET | `/runs/{id}/files/{name}` | 뷰어용 MCAP 파일 | 그 점검이 만든 파일 이름만 허용(경로 조작 불가). Range 지원 |
| GET | `/runs/{id}/layouts/vdcheck-{kind}.json` | 뷰어 레이아웃 | |
| GET | `/viewer/...` | 브라우저 뷰어(Lichtblick) 정적 파일 | |
| GET | `/static/...` | 화면 CSS/JS | |
| GET | `/healthz` | 상태 확인 | |

- 운영 모드(`APP_ENV=production`)에서 `/docs`, `/openapi.json`은 꺼져 있다.
- 실행 기록, 상세 로그, 서버 내부 경로를 보여주는 경로는 **없다.**
- 서버 → 외부로 나가는 연결: bastion:22 하나뿐이다. 뷰어도 외부 서비스를 부르지 않는다(브라우저 네트워크 기록으로 확인).

## 4. 서버가 보관하는 비밀 정보

| 항목 | 어디에 | 비고 |
|---|---|---|
| `BASTION_USER`, `BASTION_PASSWORD` | `.env` (git 제외) | **지금은 Gabmin 개인 계정.** 공용 계정으로 바꿀 때 `.env`만 고치면 됨 |
| `ROBOT_PASSWORD_PRIMARY`, `ROBOT_PASSWORD_FALLBACK` | `.env` | **전체 로봇 공용 비밀번호.** 서버가 털리면 모든 로봇의 메인보드 계정과 sudo가 노출된다 |
| `ROBOT_LIST_URL`, `ROBOT_LIST_TOKEN` | `.env` | 로봇 목록 웹 앱(구글 Apps Script) 주소와 토큰. 새면 사내 로봇 시리얼·IP·기종 목록을 누구나 받을 수 있다. 시트를 고칠 수는 없다 |
| 호스트 키 기록 | `data/known_hosts.json` | 비밀은 아니지만 위·변조되면 안 됨 |

다루는 방식:

- 코드, 문서, git, 설정 예시(`.env.example`)에 실제 값이 없다. 커밋 시 gitleaks 훅으로 검사한다(`.pre-commit-config.yaml`).
- 코드 안에서도 `SecretStr`로만 들고, SSH 인증과 프롬프트 응답 때만 꺼낸다.
- 원격 출력에서 **비밀번호 프롬프트 줄과 비밀번호가 섞인 줄은 아예 버린다**(가리지 않고 빼버림). 화면·결과 파일·PDF·실행 기록·상세 로그에 비밀번호가 없음을 테스트로 확인한다.
- 어느 후보(기본/예비)로 접속됐는지도 남기지 않는다.
- 기존 데스크탑 툴의 "ID/PW 기억하기"(평문 저장)는 옮기지 않았다. 기존 지침서(평문 비밀번호 포함)는 `legacy/`에 있고 git에서 제외했다.

## 5. 할 수 있는 일을 줄인 장치

| 장치 | 내용 | 코드 |
|---|---|---|
| 입력 최소화 | 작업자 입력은 시리얼 번호뿐. IP·기종은 사내 로봇 목록에서만 온다. 작업자 이름도 받지 않는다 | `app/robot/robot_list.py`, `app/core/validation.py` |
| IP 형식 검증 | IPv4 엄격 검증(전각 숫자·앞자리 0·셸 문자 거부), 루프백·0.0.0.0·멀티캐스트 거부 | `app/core/validation.py` |
| 고정 명령 템플릿 | 명령에 들어가는 값은 기종 설정과 서버가 만든 bag 경로뿐, 모두 `shlex.quote`. 작업자 입력은 명령 문자열에 들어가지 않는다(IP는 SSH 접속 대상으로만 쓰임) | `app/robot/commands.py` |
| 설정값 검증 | `config/models.yaml`의 계정·경로·토픽·서비스명은 셸 안전 문자만 허용, 아니면 서버가 뜨지 않음 | `app/core/models_config.py` |
| `rm -rf` 대상 제한 | `/media/link/` 아래 서버가 만든 이름(`cali_<시각>`, `cam_<시각>`)만 | `app/robot/commands.py` |
| 무조건 정리 | 로거 정지 이후 실패·중지·연결 끊김·브라우저 종료에도 bag 삭제와 로거 재시작 실행(끊기면 재접속) | `app/inspection/flow.py` |
| 같은 로봇 동시 점검 금지 | 로봇 IP별 잠금 | `app/inspection/manager.py` |
| 동시 점검 수 제한 | 서버 전체 기본 5개 | `app/inspection/manager.py` |
| 속도 제한 | 점검 시작: 접속 IP당 10분에 10번(설정 가능) | `app/core/security.py` |
| 실행 기록 | 시간, 접속 IP, 기종, 로봇 IP, 단계별 결과, 로거 최종 상태, QC 요약. 웹에서 보거나 고칠 수 없음 | `app/core/audit.py` |
| 보관 기간 | bag·결과 파일 24시간 뒤 자동 삭제(실행 기록은 유지) | `app/inspection/manager.py` |
| 호스트 키 | 처음 보는 키 기록, 이후 바뀌면 중단(accept-new). bastion과 로봇 모두 | `app/robot/ssh.py` |
| 웹 보안 | CSRF(Origin 확인), CSP, X-Frame-Options, nosniff, Referrer-Policy, HTTPS 요청에 HSTS, 오류 시 스택 트레이스 숨김, 출력 HTML 이스케이프 | `app/core/security.py`, `app/main.py` |

## 6. 로그인이 없어서 생기는 위험 (중요)

| # | 위험 | 심각도 | 지금의 완화 | 남는 위험 |
|---|---|---|---|---|
| R1 | 주소를 아는 누구나 점검을 시작할 수 있다 → 로봇의 **데이터 로거를 잠시 멈추고** 13초 녹화·삭제를 한다 | 중간 (로거는 기체를 껐다 켜면 자동으로 다시 켜진다) | 정리 단계 무조건 실행, 같은 로봇 잠금, 속도 제한, 실행 기록 | 운영 데이터가 1~2분 비고, 악의적 반복 시 반복적으로 멈춤 |
| R2 | 로봇 IP 허용 대역은 두지 않았다(사용자 결정). 다만 2026-12-11부터 작업자는 IP를 넣지 못하고 시리얼만 넣으며, **사내 로봇 목록에 있는 IP로만 접속한다** | 낮음 (전에는 높음) | 목록 IP만 사용, 형식 검증, 속도 제한, 실행 기록 | 로봇 목록 시트를 고칠 수 있는 사람은 접속 대상을 바꿀 수 있다 |
| R3 | 결과 주소(`/runs/{id}`)를 아는 사람은 그 점검의 QC 결과·녹화 데이터·카메라 영상을 볼 수 있다 | 중간 | 주소는 추측 불가(128비트), 24시간 뒤 삭제 | 주소가 메신저 등으로 퍼지면 볼 수 있다 |
| R4 | bastion 계정이 개인 계정이다 | 중간 | `.env`로만 관리 | 실행 기록상 모든 접속이 개인 계정으로 남는다 → 공용 계정으로 바꿔야 한다 |
| R5 | 서버가 공용 로봇 비밀번호를 들고 있다 | 높음(서버 침해 시) | `.env` 권한 600 권장, 로그·화면에 없음 | 서버 침해 = 전체 로봇 계정 노출 |

**권장: 운영 전에 반드시 앞단 접근 제어를 붙이고(아래), 가능하면 R2용 로봇 IP 허용 대역도 다시 검토.** 앱은 코드 수정 없이 앞단에 붙일 수 있게 되어 있다.

### 접근 제어 방법 비교

| 방법 | 장점 | 단점 | 앱 수정 |
|---|---|---|---|
| IP 허용 목록 (VD프렌즈 사무실·현장 고정 IP) | 가장 단순, 작업자 할 일 없음 | 현장 작업자 IP가 바뀌면(모바일 테더링 등) 막힘 | 없음 (프록시/방화벽) |
| Basic Auth (공용 ID/PW 하나) | 바로 적용, 브라우저 기본 기능 | 공용 비밀번호가 돌아다님, 개인 식별 불가 | 없음 (프록시) |
| 이메일 인증 게이트 (예: Cloudflare Access, oauth2-proxy + 허용 도메인) | 개인 식별, 퇴사자 차단 쉬움, 2단계 인증 가능 | 외부 서비스나 별도 구성 필요 | 없음 (프록시) |
| 앱 자체 계정 기능 | 권한을 세밀하게 나눌 수 있음 | 개발·운영 부담(비밀번호 관리 등) | 필요 |

의견: **이메일 인증 게이트**가 개인 식별(R1·R2 추적)과 운영 부담 사이 균형이 가장 좋다. 당장은 IP 허용 목록 + Basic Auth 조합도 가능.
앞단에 붙일 때 주의: 진행 상황은 SSE(`/runs/{id}/events`)라 **응답 버퍼링을 끄고**, 실제 접속 IP를 앱에 넘기도록 uvicorn을 `--proxy-headers --forwarded-allow-ips <프록시 IP>`로 띄운다(속도 제한·실행 기록용).

## 7. 제3자 구성요소

| 구성요소 | 용도 | 라이선스 | 검토 포인트 |
|---|---|---|---|
| Lichtblick v1.30.0 (Foxglove Studio 오픈소스 포크) | 브라우저 뷰어. 소스에서 빌드해 서버가 직접 제공(외부 SaaS 아님), 소스 수정 없음 | MPL-2.0 | `/viewer` 경로에만 CSP를 완화: `'unsafe-inline'`, **`'unsafe-eval'`**(메시지 해석 코드를 실행 중에 만들기 때문에 필요), `wasm-unsafe-eval`. 대신 `connect-src 'self'`로 외부 전송을 막는다. 점검 화면 자체에는 이 완화가 없다 |
| three.js r170, pdf-lib 1.17.1 | 캘리 확인 3D 화면, 캡처를 결과 PDF에 붙이기 (브라우저 안에서) | MIT (`app/web/static/vendor/*/LICENSE*`) | 사내 웹은 서버에 둔 파일(npm 원본 그대로, OrbitControls는 불러오는 경로 한 줄만 바꿈). Apps Script front는 정적 파일을 둘 수 없어 jsDelivr에서 같은 버전을 받고 **무결성 해시(SRI)** 로 내용이 바뀌면 거부한다(`scripts/build_front_calview.py`) |
| Noto Sans CJK KR (부분집합) | 결과 PDF 한글 | SIL OFL 1.1 (`app/results/fonts/OFL.txt`) | |
| Python 패키지 | FastAPI, asyncssh, mcap, fpdf2 등 | 각자 | `requirements.txt`에 버전 전부 고정. `pip-audit` 결과: Pillow 12.3.0에 알려진 취약점 → 13.0.0에서 해결. 13.0.0은 Python 3.11 이상만 지원하므로 **운영 서버는 Python 3.11 이상** |

## 8. 장기 개선 제안

1. **로봇에 서버 전용 SSH 키 배포** → 공용 비밀번호를 서버에서 없앤다(R5). 키는 로봇별로 폐기 가능.
2. **로봇 sudoers에 필요한 명령만 비밀번호 없이 허용**: `systemctl stop/start/status autonomy-data-logger.service`. 서버가 sudo 비밀번호를 보낼 필요가 없어진다.
3. **bastion 공용 계정 권한 최소화**: 셸 없이 포워딩만(`authorized_keys`의 `restrict,port-forwarding` 또는 `ForceCommand`/`PermitOpen <로봇 대역>:22`). R2도 bastion 쪽에서 막을 수 있다.
4. **로봇 IP 허용 대역** 재검토(R2).
5. 결과 주소 공유 범위 축소(R3): 앞단 인증이 붙으면 자연히 해결.

## 9. 아직 확인하지 않은 것

- 실제 bastion이 비밀번호 인증을 일반 방식으로 받는지(keyboard-interactive도 대응은 해 둠, 가짜 환경으로는 미검증)
- 실제 로봇에서 SFTP 사용 가능 여부(기존 툴은 scp)
- 실제 로봇의 `qc` 비밀번호 프롬프트 동작, 화면(X11) 없이 `qc`가 도는지
- 실제 bag 크기, 다운로드 시간, 서버 디스크 사용량(24시간분)
- R3 로봇의 ROS 배포판과 각종 경로가 R2와 같은지

자세한 목록: `docs/OPEN_QUESTIONS.md`

## 10. 검토자가 직접 확인하는 방법

```bash
python3 -m virtualenv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q                       # 테스트 전체 (가짜 bastion·로봇과 실제 SSH 통신)
.venv/bin/pip-audit -r requirements.txt --no-deps --disable-pip
.venv/bin/python -m tests.fakes.dev_server          # 가짜 로봇 위에서 화면 직접 사용 (http://127.0.0.1:8000)
```

관련 테스트: `tests/test_ssh.py`(비밀번호 후보·호스트 키·프롬프트), `tests/test_inspection.py`(무조건 정리·비밀번호 미노출), `tests/test_web.py`(CSRF·이스케이프·파일 접근 제한), `tests/test_security_records.py`(헤더·속도 제한·실행 기록·보관 기간), `tests/test_commands_validation.py`(입력·명령 템플릿).
