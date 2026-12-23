# 로봇 원격 점검 (VD프렌즈·뉴빌리티 직원용)

작업자가 브라우저에서 기체 시리얼을 넣고 **[점검 시작]** 한 번으로 뉴빌리티 로봇(R2/R3)의 QC 점검, 센서 데이터 녹화, 정리까지 끝내고 결과(QC 요약, 결과 PDF, 캘리 확인 3D 캡처)를 받는 도구입니다.

```
작업자 브라우저 ──구글 로그인──▶ front (Apps Script, 회사 도메인만)
                                   │  요청을 작업 목록 시트에 적음 (HMAC 서명)
사무실 PC (이 저장소의 app/) ──5초마다 밖으로──▶ worker_api (Apps Script) ── 요청 가져가기 · 진행 상황 · 결과 올리기
   │  비밀 정보(bastion·로봇 비밀번호)는 여기에만. 받는 포트 없음
   └──SSH──▶ bastion ──▶ 로봇
```

| 문서 | 대상 |
|---|---|
| [docs/작업자_안내.md](docs/작업자_안내.md) | 현장 작업자 1페이지 사용 안내 |
| [SECURITY_REVIEW.md](SECURITY_REVIEW.md) | 개발팀 보안 검토 (구조, 열린 경로, 비밀 정보, 남은 위험, 접근 제어 비교) |
| [docs/INSTALL.md](docs/INSTALL.md) | 서버 설치·운영 |
| [docs/OPEN_QUESTIONS.md](docs/OPEN_QUESTIONS.md) | 아직 확인하지 않은 항목 |
| [CLAUDE.md](CLAUDE.md) | 개발 지침 (요구사항 원문, 결정 사항, 개발 명령) |

## 폴더 구조

```
app/                    점검 서버 (사무실 PC, Python). 실행: python -m app.main  (화면·열린 포트 없음)
├─ main.py              진입점: 설정 검사, 앞단 요청 가져오기·보관 기간 정리·로봇 목록 갱신, 끌 때 정리까지 기다림
├─ core/                공통 기반: 설정·비밀 정보, 기종 설정, 입력 검증, 실행 기록
├─ robot/               로봇 접속: bastion 경유 SSH, 로봇에 보내는 고정 명령, 시리얼 → IP·기종 목록
├─ inspection/          점검 흐름: 단계 실행과 무조건 정리, 백그라운드 실행·잠금, 원격 출력 파싱
├─ results/             결과물: bag 읽기(카메라 대표 사진), 결과 PDF(폰트 포함), 캘리 3D 데이터(calview)
└─ relay/               앞단(Apps Script) 연동: 요청 가져오기, 서명·유효 시간·계정별 횟수 검사, 진행 상황·결과 올리기
apps_script/            구글 Apps Script (로봇 목록 제공, 작업자 화면 front, 사무실 PC 창구 worker_api) → apps_script/README.md
└─ front/src/           캘리 확인 3D 화면 원본(calview.js·css)과 three.js·pdf-lib 원본(vendor, 무결성 해시 계산용)
config/                 기종별 설정(models.yaml), 로봇 목록 예시
docs/                   설치·운영, 작업자 안내, 미확인 항목, qc 출력 형식
scripts/                이 PC 상단바 상태 아이콘(status_tray.py), front용 캘리 3D 화면 만들기(build_front_calview.py), 로봇 읽기 전용 조사 도구
tests/                  테스트와 가짜 bastion·로봇(tests/fakes)
```

실행 중 생기는 파일은 `data/`(점검 결과, 실행 기록, 호스트 키)에 있고 git에 넣지 않습니다.

## 서버 켜고 끄기

점검 서버가 도는 PC(Linux)에서 실행합니다. 서버는 systemd 사용자 서비스 `vdcheck`로 등록되어 있어야 합니다(처음 등록: [docs/INSTALL.md](docs/INSTALL.md) 3장). `sudo`는 붙이지 않습니다.

| 할 일 | 명령어 |
|---|---|
| 켜기 | `systemctl --user start vdcheck` |
| 끄기 | `systemctl --user stop vdcheck` |
| 다시 시작 (`.env`·코드를 바꾼 뒤) | `systemctl --user restart vdcheck` |
| 상태 보기 | `systemctl --user status vdcheck` |
| 로그 실시간 보기 (나가기: Ctrl+C) | `journalctl --user -u vdcheck -f` |
| 자동 시작 켜기 / 끄기 | `systemctl --user enable vdcheck` / `systemctl --user disable vdcheck` |

- 점검 중에 끄거나 다시 시작하면 진행 중인 점검을 정리 단계(bag 삭제, 로거 재시작)까지 끝낸 뒤 꺼집니다. 몇 분 걸릴 수 있으니 강제로 끄지(`kill -9`, PC 전원 끄기) 마세요. 로봇의 데이터 로거가 꺼진 채 남을 수 있습니다.
- 로그에 `service: started`가 보이고 front 화면에 "점검 서버 연결됨"이 나오면 정상입니다.
- 상단바 상태 아이콘 메뉴에서도 켜기·다시 시작·끄기를 할 수 있습니다.

## 개발 명령

```bash
python3 -m virtualenv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q          # 가짜 bastion·로봇·앞단으로 전체 흐름 테스트
.venv/bin/python -m app.main           # 실제 실행 (.env 필요, docs/INSTALL.md)
```

상태(2026-12-18): 실제 R2·R3로 front → 사무실 PC → 로봇 점검까지 확인. 사무실 PC는 아직 갑민 노트북.
