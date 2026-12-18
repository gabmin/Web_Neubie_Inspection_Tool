# VD프렌즈용 원격 로봇 점검 웹툴

VD프렌즈 현장 작업자가 브라우저에서 **[점검 시작]** 한 번으로 뉴빌리티 로봇(R2/R3)의 QC 점검, 센서 데이터 녹화, 정리까지 끝내고 결과(QC 요약, 3D 보기, 카메라 영상, 결과 PDF)를 보는 웹 서비스입니다.

| 문서 | 대상 |
|---|---|
| [docs/작업자_안내.md](docs/작업자_안내.md) | 현장 작업자 1페이지 사용 안내 |
| [SECURITY_REVIEW.md](SECURITY_REVIEW.md) | 개발팀 보안 검토 (구조, 열린 경로, 비밀 정보, 남은 위험, 접근 제어 비교) |
| [docs/INSTALL.md](docs/INSTALL.md) | 서버 설치·운영 |
| [docs/OPEN_QUESTIONS.md](docs/OPEN_QUESTIONS.md) | 아직 확인하지 않은 항목 |
| [CLAUDE.md](CLAUDE.md) | 개발 지침 (요구사항 원문, 결정 사항, 개발 명령) |

## 폴더 구조

```
app/                    점검 서버 (Python, FastAPI). 실행: uvicorn app.main:create_app --factory
├─ main.py              웹 주소(화면, 점검 시작·중지, 결과·PDF·뷰어 파일) 진입점
├─ core/                공통 기반: 설정·비밀 정보, 기종 설정, 입력 검증, 보안 헤더·속도 제한, 실행 기록
├─ robot/               로봇 접속: bastion 경유 SSH, 로봇에 보내는 고정 명령, 시리얼 → IP·기종 목록
├─ inspection/          점검 흐름: 단계 실행과 무조건 정리, 백그라운드 실행·잠금, 원격 출력 파싱
├─ results/             결과물: bag → MCAP 변환, 결과 PDF(폰트 포함), Lichtblick 레이아웃, 캘리 3D 데이터(calview)
├─ relay/               앞단(Apps Script) 연동: 요청 가져오기, 서명·유효 시간 검사, 진행 상황·결과 올리기
└─ web/                 화면: templates(HTML), static(CSS·JS, 캘리 3D 화면 calview.js, vendor/ three.js·pdf-lib)
apps_script/            구글 Apps Script (로봇 목록 제공, 작업자 화면 front, 사무실 PC 창구 worker_api) → apps_script/README.md
config/                 기종별 설정(models.yaml), 로봇 목록 예시
docs/                   설치·운영, 작업자 안내, 미확인 항목, qc 출력 형식
scripts/                Lichtblick 빌드, front용 캘리 3D 화면 만들기(build_front_calview.py), 로봇 읽기 전용 조사 도구
tests/                  테스트와 가짜 bastion·로봇(tests/fakes)
```

실행 중 생기는 파일은 `data/`(점검 결과, 실행 기록, 호스트 키), 빌드한 뷰어는 `vendor/`에 있고 둘 다 git에 넣지 않습니다.

빠르게 써 보기 (실제 로봇 없이, 가짜 bastion·로봇 위에서):

```bash
python3 -m virtualenv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
.venv/bin/python -m tests.fakes.dev_server     # http://127.0.0.1:8000 , IP 10.0.0.1 = 정상 로봇
```

상태: 가짜 환경에서만 검증했고, 실제 로봇(R2·R3) 테스트와 배포 방식 결정이 남아 있습니다.
