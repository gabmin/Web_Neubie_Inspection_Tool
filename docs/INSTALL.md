# 점검 서버(사무실 PC) 설치·운영 방법

> 구조: 작업자 화면은 구글 Apps Script(front), 이 저장소의 `app/`은 사무실 PC에서 도는 **점검 서버**다.
> 서버는 화면도 받는 포트도 없고, 몇 초마다 앞단(worker_api)에 밖으로 물어서 요청을 가져온다.
> Apps Script 쪽 설치는 `apps_script/README.md`.

## 0. 현재 상태 (2026-12-18)

- 점검 서버: Gabmin 노트북의 사용자 서비스 `~/.config/systemd/user/vdcheck.service` (`python -m app.main`). 나중에 사무실 상시 PC로 옮긴다.
  - 상태·재시작: `systemctl --user status vdcheck`, `systemctl --user restart vdcheck`
  - 로그: `journalctl --user -u vdcheck -f` (`service: started`, `robot list refreshed`가 보이면 정상)
  - 앞단에서 연결 확인: 작업 목록 시트 `status` 탭 B1(마지막으로 물은 시각)이 몇 초마다 바뀐다. front 화면의 "점검 서버 연결됨"도 이 값을 본다
- **이 PC에서 상태 보기: 상단바 아이콘**(`scripts/status_tray.py`). 초록 정상 / 파랑 점검 중 / 노랑 앞단 연결 안 됨 / 빨강 꺼짐·응답 없음 / 회색 끄는 중. 누르면 오늘 점검 목록, 서버 로그 보기, 켜기·다시 시작·끄기. 점검 시작·끝(로거 경고), 서버 꺼짐, 앞단 연결 끊김은 알림으로 뜬다
- 한계: 노트북을 끄거나 절전하면 멈춘다(front에 "점검 서버가 꺼져 있습니다"). 깨어나면 저절로 다시 묻는다. 로그아웃 뒤에도 돌게 `loginctl enable-linger`, 전원 연결 중 자동 절전은 끔(2026-12-29, 3장 "절전 막기"). 배터리로 쓰면 절전하니 전원에 꽂아 둔다.
- 예전 사내 웹 화면(`http://172.16.0.47:8000`, 로그인 없음)은 2026-12-18에 코드째 없앴다(사용자 결정). 화면은 front만 쓴다.

## 1. 필요한 것

| 항목 | 내용 |
|---|---|
| OS | Linux (Ubuntu 22.04 이상 권장) |
| Python | **3.11 이상** (Pillow 보안 패치 버전이 3.11 이상만 지원) |
| 네트워크 | 나가는 연결만: `bastion.neubie.co.kr:22`(SSH), `script.google.com`·`script.googleusercontent.com`(HTTPS, worker_api·로봇 목록). **받는 포트는 없다** |
| 디스크 | 점검 1건당 약 25~40MB(캘리 bag 13초 10~15MB, 카메라 bag 5초 15~20MB, 결과). 24시간분 |
| 필요 없는 것 | ROS, Docker, 웹 서버, 별도 폰트 |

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

- `BASTION_USER`, `BASTION_PASSWORD`: bastion 계정. 공용 계정으로 바꿀 때도 이 두 줄만 고친다
- `ROBOT_PASSWORD_PRIMARY`, `ROBOT_PASSWORD_FALLBACK`: 로봇 비밀번호 후보(기본, 예비)
- `FRONT_API_URL`, `FRONT_API_TOKEN`, `JOB_SIGNING_KEY`: 앞단 연동. **셋 다 없으면 서버가 켜지지 않는다** (`apps_script/README.md`)
- `ROBOT_LIST_URL`, `ROBOT_LIST_TOKEN`: 로봇 목록 (아래)
- `DATA_DIR`(선택): bag·결과·실행 기록을 둘 곳. 기본은 `./data`

실제 값은 메신저·문서·git에 남기지 말고 서버의 `.env`에만 둔다.

### 기종 설정

`config/models.yaml`에 기종(R2/R3)별 계정, bag 경로, 토픽, 로거 서비스명이 있다. 로봇 쪽 값이 바뀌면 이 파일만 고친다. 값이 형식에 맞지 않으면(셸 특수문자 등) 서버가 시작되지 않는다.

### 시리얼 번호 → IP·기종 목록

작업자는 front에 기체 시리얼 번호만 넣고, 서버가 이 목록에서 접속할 IP와 기종(R2/R3)을 찾는다. **목록이 없으면 점검을 시작할 수 없다.** 원본은 사내 구글 시트 `ubase_robot_ip`의 `main` 탭이다(A열 시리얼, B열 IP, C열 기체 종류). IP와 기체 종류는 사람이 시트에서 관리하고, 앱은 읽기만 한다. C열이 `R1`·`R2`면 R2, `R3`나 빈 값이면 R3로 본다. 목록에 없거나 IP가 비어 있으면 "등록된 기체가 없습니다."를 보여준다.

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
.venv/bin/python -m app.main
```

- 설정이 잘못됐으면(앞단 연동 값 없음, `config/models.yaml` 형식 오류 등) 바로 오류를 남기고 끝난다.
- 끌 때(Ctrl+C, `systemctl stop`) 새 요청은 더 가져오지 않고, **진행 중인 점검은 정리 단계(bag 삭제, 로거 재시작)까지 끝낸 뒤** 결과를 올리고 끝난다.

### systemd 사용자 서비스

`~/.config/systemd/user/vdcheck.service`:

```ini
[Unit]
Description=Robot remote check worker
After=network-online.target

[Service]
WorkingDirectory=/home/<사용자>/vdcheck
ExecStart=/home/<사용자>/vdcheck/.venv/bin/python -m app.main
Restart=on-failure
RestartSec=5
# 진행 중인 점검은 끌 때도 정리 단계까지 끝낸다. 그 시간을 준다
TimeoutStopSec=180
Environment=PYTHONWARNINGS=ignore

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload && systemctl --user enable --now vdcheck
loginctl enable-linger $USER      # 로그아웃해도 계속 돌게
```

### 절전 막기 (전원 연결 중에만)

절전하면 서버가 멈춰 front에서 점검할 수 없다. 서버로 쓰는 PC는 아래 두 가지를 해 둔다. 배터리일 때는 그대로 절전한다.

```bash
# 1) 전원 연결 중 자동 절전 끄기 (설정 → 전원 → 자동 절전과 같음, 화면만 꺼짐)
gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type 'nothing'
# 2) 전원 연결 중 덮개를 닫아도 절전하지 않기 (재부팅 뒤 적용)
sudo mkdir -p /etc/systemd/logind.conf.d && printf '[Login]\nHandleLidSwitchExternalPower=ignore\nHandleLidSwitchDocked=ignore\n' | sudo tee /etc/systemd/logind.conf.d/vdcheck-lid.conf
```

확인: `gsettings get org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type`가 `'nothing'`, `journalctl -b -g "suspend entry"`에 새 줄이 없으면 된다.

## 4. 처음 실행할 때

- 처음 접속하는 bastion과 로봇의 SSH 호스트 키는 `data/known_hosts.json`에 자동으로 기록된다.
- 이후 키가 바뀌면 점검이 "SSH 키가 예전과 다릅니다"로 중단된다. 로봇을 다시 설치한 경우처럼 **정상적인 변경임을 확인한 뒤에만** 그 항목(`"<IP>:22"`)을 지운다.

### 상단바 상태 아이콘 (선택)

서버가 몇 초마다 `data/status.json`(비밀 정보·로봇 IP 없음)을 쓰고, 아이콘이 그 파일과 `systemctl --user is-active vdcheck`만 읽는다. 포트를 쓰지 않는다.

```bash
sudo apt install gir1.2-ayatanaappindicator3-0.1          # 한 번만 (Ubuntu GNOME)
/usr/bin/python3 scripts/status_tray.py --install-autostart # 로그인하면 자동으로 켜지게
/usr/bin/python3 scripts/status_tray.py &                   # 지금 켜기
```

`.venv`가 아니라 시스템 파이썬으로 실행한다(GTK가 시스템에 있음). `DATA_DIR`을 바꿨다면 `--data-dir`로 알려 준다.

## 5. 운영

| 할 일 | 방법 |
|---|---|
| 실행 기록 보기 | `.venv/bin/python -m app.core.audit` (최근 30건), `--limit 100`. 접속 칸은 `front:<요청한 이메일>` |
| 점검 상세 로그 | `data/runs/<점검 id>/log.txt` (24시간 보관, 앞단에는 보내지 않음) |
| 보관 기간 | 서버의 bag·결과는 24시간 뒤 자동 삭제(`RETENTION_HOURS`). 실행 기록(`data/audit.db`)은 지우지 않는다. 앞단(시트·드라이브)의 결과는 다음 날 worker_api가 지운다 |
| 남용 방지 설정 | `.env`의 `MAX_CONCURRENT_RUNS`(동시 점검), `FRONT_RATE_LIMIT`·`FRONT_RATE_WINDOW_SEC`(계정별 횟수) |
| 백업 | `data/audit.db`, `data/known_hosts.json` |
| 의존성 보안 점검 | `.venv/bin/pip install pip-audit && .venv/bin/pip-audit -r requirements.txt --no-deps --disable-pip` |

## 6. 문제 해결

| 증상 | 확인할 것 |
|---|---|
| 서버가 시작되지 않음 | `journalctl --user -u vdcheck`의 오류. `.env` 필수 값(`BASTION_USER`, `BASTION_PASSWORD`, `ROBOT_PASSWORD_PRIMARY`, 앞단 연동 세 값), `config/models.yaml` 형식 |
| front에 "점검 서버가 꺼져 있습니다" | 서비스 상태, 인터넷 연결, 로그의 `relay:` 경고(토큰이 worker_api의 `WORKER_TOKEN`과 다르면 unauthorized) |
| 요청이 "거절"로 끝남 | 로그의 거절 이유: 서명 불일치(`JOB_SIGNING_KEY`가 front와 다름), 오래된 요청(PC 시계), 계정 도메인 |
| 모든 점검이 "중계 서버에 연결할 수 없습니다" | 서버에서 `ssh <bastion 계정>@bastion.neubie.co.kr` 가 되는지 |
| "중계 서버 인증에 실패했습니다" | `BASTION_USER`, `BASTION_PASSWORD` |
| "로봇 비밀번호 인증에 실패했습니다" | 그 로봇이 기본·예비 비밀번호 어느 쪽도 아님 → 로봇 쪽 확인 |
| 결과에 빨간 "데이터 로거가 다시 켜지지 않았습니다" | 해당 로봇에서 `systemctl status autonomy-data-logger.service` 확인 후 직접 시작 |
