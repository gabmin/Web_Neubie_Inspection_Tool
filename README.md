# VD프렌즈용 원격 로봇 점검 웹툴

VD프렌즈 현장 작업자가 브라우저에서 **[점검 시작]** 한 번으로 뉴빌리티 로봇(R2/R3)의 QC 점검, 센서 데이터 녹화, 정리까지 끝내고 결과(QC 요약, 3D 보기, 카메라 영상, 결과 PDF)를 보는 웹 서비스입니다.

| 문서 | 대상 |
|---|---|
| [docs/작업자_안내.md](docs/작업자_안내.md) | 현장 작업자 1페이지 사용 안내 |
| [SECURITY_REVIEW.md](SECURITY_REVIEW.md) | 개발팀 보안 검토 (구조, 열린 경로, 비밀 정보, 남은 위험, 접근 제어 비교) |
| [docs/INSTALL.md](docs/INSTALL.md) | 서버 설치·운영 |
| [docs/OPEN_QUESTIONS.md](docs/OPEN_QUESTIONS.md) | 아직 확인하지 않은 항목 |
| [CLAUDE.md](CLAUDE.md) | 개발 지침 (요구사항 원문, 결정 사항, 개발 명령) |

빠르게 써 보기 (실제 로봇 없이, 가짜 bastion·로봇 위에서):

```bash
python3 -m virtualenv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
.venv/bin/python -m tests.fakes.dev_server     # http://127.0.0.1:8000 , IP 10.0.0.1 = 정상 로봇
```

상태: 가짜 환경에서만 검증했고, 실제 로봇(R2·R3) 테스트와 배포 방식 결정이 남아 있습니다.
