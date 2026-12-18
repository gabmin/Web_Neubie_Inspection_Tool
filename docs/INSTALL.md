# 서버 설치·운영 방법

> 배포 방식(호스팅 위치, HTTPS, 접근 제어)은 아직 정하지 않았다. 이 문서는 **리눅스 서버 한 대에 직접 설치**하는 기준이다.
> 운영 전에 `SECURITY_REVIEW.md` 6장의 접근 제어를 먼저 정할 것.

## 0. 현재 배포 상태 (2026-12-09)

**사내망 시험 배포**: Gabmin 노트북(`gabmin-950XFG`, 사내 IP `172.16.0.47`)에서 `http://172.16.0.47:8000`.

- 로그인 없음, 회사 안에서만 사용 (사용자 결정: 보안은 보안 검토 회의 뒤에 정한다). 외부에 공개하지 않는다.
- HTTP(HTTPS 아님). 뷰어(Lichtblick)는 HTTP 사내 IP에서도 동작 확인. 브라우저 콘솔의 COOP 헤더 무시 안내는 무해하다.
- 사용자 서비스로 실행: `~/.config/systemd/user/vdcheck.service` (uvicorn `0.0.0.0:8000`, 운영 모드)
  - 상태·재시작: `systemctl --user status vdcheck`, `systemctl --user restart vdcheck`
  - 로그: `journalctl --user -u vdcheck -f`
- 한계: 노트북을 끄거나 절전·로그아웃하면 멈춘다(로그아웃 뒤에도 돌리려면 `loginctl enable-linger`). Wi-Fi IP가 바뀌면 주소도 바뀐다. 상시 운영·외부 공개(VD프렌즈) 때는 서버로 옮기고 접근 제어를 붙인다(AWS라면 ALB + Cognito, `SECURITY_REVIEW.md` 6장).

### 다른 사무실에서 접속: Tailscale (2026-12-09 ~ 2026-12-14, 임시 시연, **종료함**)

- **2026-12-14 종료**: Serve 끄고 로그아웃했다. 아래는 기록용.

- 회사 tailnet(`neubility.co.kr`)은 무료 인원이 차서 HTTPS 공유(Serve)를 쓸 수 없었다. **임시로 Gabmin 개인 계정 tailnet**에 노트북을 연결했다(사용자 결정, 시연 뒤 해제).
- 접속 주소: **https://gabmin-950xfg.tailc79fee.ts.net/** (그 tailnet에 들어온 사람만 열림, 정식 인증서)
- 설정: `tailscale serve --bg 8000` → Tailscale이 HTTPS를 받아 `127.0.0.1:8000`으로 넘긴다. 앱은 프록시가 넘긴 접속자 IP(100.x)를 기록한다.
- 보는 사람: Tailscale 설치 → 관리 화면(Users → Invite, 또는 Machines → 이 노트북 Share)으로 초대받아 로그인. 무료 개인 요금제는 3명까지.
- 끝낼 때(순서대로): `tailscale serve --https=443 off`, `sudo tailscale logout`

## 1. 필요한 것

| 항목 | 내용 |
|---|---|
| OS | Linux (Ubuntu 22.04 이상 권장) |
| Python | **3.11 이상** (Pillow 보안 패치 버전이 3.11 이상만 지원) |
| 네트워크 | 서버 → `bastion.neubie.co.kr:22` 로 나가는 SSH가 되어야 한다. 그 밖의 외부 연결은 필요 없다 |
| 디스크 | 점검 1건당 bag + MCAP (실제 크기는 로봇 테스트 후 확인). 24시간분을 둘 공간 |
| 뷰어 빌드용 | git, Node.js(corepack 포함). 빌드 결과만 서버에 있으면 되므로 다른 PC에서 빌드해 복사해도 된다 |
| 서버에 필요 없는 것 | ROS, Docker, 별도 폰트 |

## 2. 설치

```bash
git clone <저장소 주소> vdcheck && cd vdcheck
python3 -m venv .venv            # python3-venv가 없으면: python3 -m virtualenv .venv
.venv/bin/pip install -r requirements.txt
```

### 비밀 정보 (.env)

```bash
cp .env.example .env
chmod 600 .env
```

`.env`를 열어 값을 채운다. 키 설명은 `.env.example`에 있다.

- `APP_ENV=production`
- `BASTION_USER`, `BASTION_PASSWORD`: bastion 계정. 공용 계정으로 바꿀 때도 이 두 줄만 고친다
- `ROBOT_PASSWORD_PRIMARY`, `ROBOT_PASSWORD_FALLBACK`: 로봇 비밀번호 후보(기본, 예비)
- `DATA_DIR`(선택): bag·결과·실행 기록을 둘 곳. 기본은 `./data`

실제 값은 메신저·문서·git에 남기지 말고 서버의 `.env`에만 둔다.

### 브라우저 뷰어 (Lichtblick)

```bash
scripts/build_viewer.sh          # 10~20분, 내려받는 패키지 약 2GB → vendor/lichtblick-web (약 42MB)
```

다른 PC에서 빌드했다면 `vendor/lichtblick-web` 폴더만 서버의 같은 위치로 복사한다. 이 폴더가 없으면 앱은 정상 동작하고, 결과 화면의 [RViz로 보기]·[카메라 영상 보기] 버튼만 "보기 프로그램 미설치"로 꺼진다.

### 기종 설정

`config/models.yaml`에 기종(R2/R3)별 계정, bag 경로, 토픽, 로거 서비스명이 있다. 로봇 쪽 값이 바뀌면 이 파일만 고친다. 값이 형식에 맞지 않으면(셸 특수문자 등) 서버가 시작되지 않는다.

### 시리얼 번호 → IP·기종 목록

작업자는 시작 화면에 기체 시리얼 번호만 넣고, 서버가 이 목록에서 접속할 IP와 기종(R2/R3)을 찾는다. **목록이 없으면 점검을 시작할 수 없다.** 원본은 사내 구글 시트 `ubase_robot_ip`의 `main` 탭이다(A열 시리얼, B열 IP, C열 기체 종류). IP와 기체 종류는 사람이 시트에서 관리하고, 앱은 읽기만 한다. C열이 `R1`·`R2`면 R2, `R3`나 빈 값이면 R3로 본다. 목록에 없거나 IP가 비어 있으면 "등록된 기체가 없습니다."를 보여준다.

**권장: 구글 Apps Script 웹 앱에서 자동으로 가져오기.** 서버가 사내망 안에 있어서 구글이 서버로 보내는 방식은 안 되고, 서버가 5분마다(그리고 목록에 없는 시리얼을 물을 때 바로) 가져간다. 시트에 기체를 추가하면 따로 할 일이 없다.

1. 시트 → 확장 프로그램 → Apps Script → `apps_script/robot_list/robot_list.gs` 내용을 붙여 넣고 저장
2. 프로젝트 설정(톱니바퀴) → 스크립트 속성 → 속성 `TOKEN`, 값은 긴 임의 문자열(예: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`)
3. 배포 → 새 배포 → 유형 "웹 앱", 실행 사용자 "나", 액세스 권한 "모든 사용자" → 배포 (처음에 권한 승인 화면이 뜬다)
4. 서버 `.env`에 `ROBOT_LIST_URL=<웹 앱 URL>`, `ROBOT_LIST_TOKEN=<2의 값>`을 넣고 서버를 다시 켠다
5. 확인: `journalctl --user -u vdcheck | grep "robot list"`에 `robot list refreshed: N robots`가 보이면 된다

받은 목록은 `data/robots.json`에 저장되어, 서버를 다시 켤 때 구글에 닿지 않아도 마지막 목록을 쓴다. 스크립트를 고치면 배포 → 배포 관리 → 수정 → 새 버전으로 다시 배포해야 반영된다(URL은 그대로).

액세스 권한에 "모든 사용자"가 없으면(회사 Workspace 정책) 이 방법은 쓸 수 없다. 그때는 구글 서비스 계정으로 시트를 읽는 방식으로 바꿔야 한다.

**대신: CSV 파일.** `ROBOT_LIST_URL`을 비워 두면 `config/robots.csv`(시트를 CSV로 내려받은 것, 첫 줄은 제목 줄)를 쓴다. 파일이 바뀌면 다음 조회부터 다시 읽는다. 사내 정보라 git에 넣지 않는다.

## 3. 실행

```bash
.venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 \
  --proxy-headers --forwarded-allow-ips 127.0.0.1
```

- 앱 포트(8000)는 외부에 열지 말고, 앞단 프록시만 연다.
- `--forwarded-allow-ips`에는 앞단 프록시의 IP를 적는다. 그래야 속도 제한과 실행 기록에 실제 접속 IP가 남는다.

### systemd 서비스 예시

`/etc/systemd/system/vdcheck.service`:

```ini
[Unit]
Description=VD friends robot check web
After=network-online.target

[Service]
User=vdcheck
WorkingDirectory=/srv/vdcheck
ExecStart=/srv/vdcheck/.venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --proxy-headers --forwarded-allow-ips 127.0.0.1
Restart=on-failure
# 진행 중인 점검은 서버를 끌 때도 정리 단계(bag 삭제, 로거 재시작)까지 끝낸다. 그 시간을 준다
TimeoutStopSec=180

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now vdcheck
```

### 앞단 프록시 설정 시 주의

- HTTPS는 앞단에서 처리한다. HTTPS 요청에는 앱이 HSTS 헤더를 붙인다.
- 진행 상황은 SSE(`/runs/<id>/events`)다. **응답 버퍼링을 끈다.** 예: nginx `proxy_buffering off;`, Caddy `flush_interval -1`.
- 뷰어는 큰 MCAP 파일을 HTTP Range로 나눠 읽는다. Range 요청을 그대로 넘긴다.
- 접근 제어(IP 허용 목록, Basic Auth, 이메일 인증 게이트)는 앞단에 붙인다. 앱 수정은 필요 없다.

## 4. 처음 실행할 때

- 처음 접속하는 bastion과 로봇의 SSH 호스트 키는 `data/known_hosts.json`에 자동으로 기록된다.
- 이후 키가 바뀌면 점검이 "SSH 키가 예전과 다릅니다"로 중단된다. 로봇을 다시 설치한 경우처럼 **정상적인 변경임을 확인한 뒤에만** 그 항목(`"<IP>:22"`)을 지운다.

## 5. 운영

| 할 일 | 방법 |
|---|---|
| 실행 기록 보기 | `.venv/bin/python -m app.core.audit` (최근 30건), `--limit 100` |
| 점검 상세 로그 | `data/runs/<점검 id>/log.txt` (24시간 보관, 브라우저에는 보내지 않음) |
| 보관 기간 | bag·결과는 24시간 뒤 자동 삭제(`RETENTION_HOURS`). 실행 기록(`data/audit.db`)은 지우지 않는다 |
| 남용 방지 설정 | `.env`의 `MAX_CONCURRENT_RUNS`, `START_RATE_LIMIT`, `START_RATE_WINDOW_SEC` |
| 백업 | `data/audit.db`, `data/known_hosts.json` |
| 의존성 보안 점검 | `.venv/bin/pip install pip-audit && .venv/bin/pip-audit -r requirements.txt --no-deps --disable-pip` |
| 서버 재시작 | 24시간 안의 점검 결과는 다시 켜도 화면·PDF로 볼 수 있다 |

## 6. 문제 해결

| 증상 | 확인할 것 |
|---|---|
| 서버가 시작되지 않음 | `.env` 필수 값(`BASTION_USER`, `BASTION_PASSWORD`, `ROBOT_PASSWORD_PRIMARY`) 확인, `config/models.yaml` 형식 오류 메시지 확인 |
| 모든 점검이 "중계 서버에 연결할 수 없습니다" | 서버에서 `ssh <bastion 계정>@bastion.neubie.co.kr` 가 되는지 |
| "중계 서버 인증에 실패했습니다" | `BASTION_USER`, `BASTION_PASSWORD` |
| "로봇 비밀번호 인증에 실패했습니다" | 그 로봇이 기본·예비 비밀번호 어느 쪽도 아님 → 로봇 쪽 확인 |
| 결과 화면에 빨간 "데이터 로거가 꺼져 있을 수 있습니다" | 해당 로봇에서 `systemctl status autonomy-data-logger.service` 확인 후 직접 시작 |
| 진행 화면이 갱신되지 않음 | 앞단 프록시의 SSE 버퍼링 |
