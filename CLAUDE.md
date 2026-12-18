# CLAUDE.md — VD프렌즈용 원격 QC 점검 + RViz 보기 웹툴

> 이 문서는 Claude Code가 이 프로젝트를 만들 때 따르는 지침이다.
> 작성: Gabmin (뉴빌리티 RX팀)
> 참고 자료: 기존 데스크탑 툴 `neubie_tool.py`와 그 개발 지침서(`legacy/OLD_GUIDE.md`). 프로젝트 `legacy/` 폴더에 둔다.
> **"⚠️ 확인 필요" 표시가 있는 항목은 구현 전에 반드시 사용자에게 확인한다.**

---

## 1. 배경과 목적

- 기존 툴(`legacy/neubie_tool.py`)은 필드 엔지니어용 Tkinter 데스크탑 앱이다. bastion을 거쳐 로봇 메인보드에 SSH로 접속하고, 버튼을 하나씩 눌러 QC, 로거 정지, 녹화, 다운로드, 재생, RViz, bag 삭제, 로거 복구를 진행한다.
- 이번에는 협력업체 **VD프렌즈**용 **웹 서비스**로 다시 만든다. 기능은 두 가지다.
  1. **QC 점검**: 로봇의 `qc` 명령 실행 결과 보기
  2. **RViz 보기**: 점검용 토픽(`/combine_ground_msg`, `/combine_msg`)을 브라우저에서 3D로 보기
- **버튼 하나로 전체 흐름이 자동 실행**되게 한다. 기존 툴에 있던 로그 창, 터미널, 로거 정지, bag 삭제 같은 개별 버튼은 모두 없앤다.
- 원칙:
  1. 설치 없이 브라우저로 쓴다. 비개발자 현장 작업자가 설명서 없이 쓸 수 있어야 한다.
  2. **비밀 정보는 코드, 문서, git, 로그, 화면 어디에도 평문으로 두지 않는다.**
- 로봇 환경: ROS 2 **Galactic** (R2 `qc` 출력의 `/opt/ros/galactic`으로 확인. R3는 실제 로봇 테스트 때 확인)

## 2. 이번 버전의 전제: 로그인 없음

- 사용자 계정·로그인은 만들지 않는다. 먼저 동작하는 버전을 만들고, 뉴빌리티 개발팀 보안 검토 뒤에 접근 제어 방식을 정한다.
- 접근 제어(IP 허용 목록, 이메일 인증 게이트, Basic Auth 등)는 **앱 코드 수정 없이 앞단 리버스 프록시에 붙일 수 있게** 구조를 잡는다.
- 로그인이 없더라도 **할 수 있는 일 자체를 최소화**한다(7장).
- 작업자 이름은 받지 않는다(사용자 결정, 2026-12-07). 아무 이름이나 넣을 수 있어 기록으로서 의미가 없기 때문이다.
- 개발팀 검토용 `SECURITY_REVIEW.md`를 함께 작성한다(10장).

## 3. 기종 구분 (R2 / R3)

로봇 기종에 따라 메인보드 SSH 계정이 다르다. 작업자는 기체 시리얼 번호만 입력하고, 기종은 사내 로봇 목록(구글 시트) C열로 서버가 정한다(R1·R2→R2, R3→R3, 비었으면 R3. 사용자 결정, 2026-12-11).

| 기종 | SSH 계정 |
|---|---|
| R2 | `linkxavier` |
| R3 | `linkorinagx` |

- 기종별 설정은 코드에 흩어 두지 말고 **`config/models.yaml` 한 곳**에 모은다: SSH 계정, bag 저장 경로, 녹화 토픽, 데이터 로거 서비스명, QC 명령, sudo/QC 비밀번호 프롬프트 문구.
- 기존 툴은 R2(`linkxavier`) 기준이다. 비밀번호 프롬프트 판별 로직에 계정명 `linkxavier`가 박혀 있다(`_send_password`의 `target == XAVIER_USER`). 기종별 계정을 쓰도록 일반화한다.
- ⚠️ 확인 필요: R3에서 bag 경로(`/media/link`), 토픽, 로거 서비스명(`autonomy-data-logger.service`), `qc` 명령과 프롬프트 문구가 R2와 같은지. 일단 R2와 같다고 두고(사용자 결정) 실제 R3 로봇 테스트 때 확인한다. 기종별 값은 `config/models.yaml`에 따로 두어 다르면 그 파일만 고친다.

## 4. 접속 방식과 비밀번호

### 4.1 접속 경로
```
웹 서버 ──SSH──▶ bastion.neubie.co.kr ──SSH──▶ 로봇 메인보드 (<기종 계정>@<로봇 IP>)
```
- 기존 툴은 `pexpect` + ssh/scp 명령 + ControlMaster 소켓으로 구현되어 있다. 웹 서버에서는 **`asyncssh`** 로 다시 짠다(bastion 터널, 비밀번호 인증, PTY, 파일 다운로드를 모두 Python 안에서 처리할 수 있다). 기존 코드의 멀티플렉싱 우회 로직은 옮길 필요 없다.
- SSH 호스트 키를 검증한다. 기존 툴의 `accept-new` 정책처럼 처음 보는 로봇 키는 기록하고, 이후 바뀌면 경고하고 중단한다. 모르는 키를 무조건 믿는 설정은 금지.

### 4.2 bastion 계정
- 지금은 **Gabmin 개인 계정**을 쓰고, 나중에 **공용 계정으로 바꾼다.**
- 계정명과 인증 정보는 **환경변수로만** 받는다(`BASTION_USER`, `BASTION_PASSWORD`). 공용 계정으로 바꿀 때 `.env`만 고치면 되게 하고, 코드 수정은 필요 없게 한다.
- 기존 코드의 기본값 `"gabmin"`(`or "gabmin"`)처럼 계정명을 코드에 박아 두지 않는다.
- bastion 인증은 **비밀번호 방식으로 확정**(사용자 결정).

### 4.3 로봇 비밀번호: 후보 순서대로 시도
- 대부분의 로봇은 **기본 비밀번호**를 쓰고, 일부 오래된 기체만 **예비 비밀번호**를 쓴다.
- 실제 값은 이 문서에도 코드에도 쓰지 않는다. `.env`의 `ROBOT_PASSWORD_PRIMARY`, `ROBOT_PASSWORD_FALLBACK`(또는 Secrets Manager)에서만 읽는다. `.env.example`에는 키 이름만 둔다.
- 동작:
  1. 기본 비밀번호로 로봇 SSH 로그인을 시도한다.
  2. **인증 실패일 때만** 예비 비밀번호로 다시 시도한다. 네트워크 오류나 타임아웃은 재시도 대상이 아니다.
  3. 둘 다 실패하면 "로봇 비밀번호 인증 실패, 뉴빌리티 담당자에게 문의"로 끝낸다.
  4. 로그인에 성공한 비밀번호를 그 점검 세션 동안 `sudo` 프롬프트와 `qc` 안의 메인보드 계정 프롬프트에도 쓴다.
  5. `qc` 안의 pi1/pi2/pi3 프롬프트에도 성공한 비밀번호를 먼저 보내고, 틀리면 다른 후보를 한 번 시도한다. 기존 툴은 pi 비밀번호를 따로 받았다(`QC PW`).
- 어느 후보(기본/예비)로 접속됐는지는 로그·화면에 남기지 않는다(사용자 결정).
- 어느 후보가 맞았는지 로봇별로 기억하지 않는다. 후보는 2개뿐이라 매번 기본부터 시도한다(사용자 결정).

### 4.4 기존 자료에 있는 평문 비밀번호
- 기존 지침서(`legacy/OLD_GUIDE.md`)의 접속 정보 표에 로봇 비밀번호가 평문으로 적혀 있다. 새 저장소로 **복사하지 않는다.** `legacy/` 폴더는 `.gitignore`에 넣거나, 비밀번호를 지운 사본만 둔다.
- 기존 툴의 "ID/PW 기억하기"(`~/.neubie_tool.cfg` 평문 저장) 기능은 옮기지 않는다.

## 5. 자동 점검 흐름

### 5.1 화면 흐름
1. **시작 화면**: 기체 시리얼 번호 입력 → **[점검 시작]** 버튼 하나. 서버가 사내 로봇 목록에서 IP와 기종을 찾는다. 목록에 없거나 IP가 비었으면 "등록된 기체가 없습니다." (기종 선택·IP 입력 칸은 없앰, 사용자 결정 2026-12-11)
2. **진행 화면**: 단계 목록과 현재 단계, 진행률, 경과 시간. 기존 툴처럼 원격 출력을 그대로 흘려 보여주지 않고, 단계별로 "진행 중 / 완료 / 실패"만 크게 보여준다. 원격 출력(상세 로그)은 브라우저에 보내지 않고 서버의 `data/runs/<id>/log.txt`에만 남긴다(사용자 결정). 내부 경로·명령이 화면에 드러나지 않게 하기 위함. QC 원본 출력은 점검 결과이므로 결과 화면에 보여준다.
3. **결과 화면**: QC 결과 + **[RViz로 보기]** 버튼 + 결과 다운로드

### 5.2 서버가 실행하는 단계
기존 툴의 함수를 순서대로 묶는다. 함수 이름은 `legacy/neubie_tool.py` 기준이다.

| 순서 | 단계 | 기존 함수 | 비고 |
|---|---|---|---|
| 1 | 로봇 접속 확인 | `do_xavier_connect` | 4.3의 비밀번호 후보 시도 |
| 1-1 | 카메라 영상 클립 녹화 (기본 5초) | 신규 | **QC보다 먼저**(사용자 결정, 2026-12-09). R3 qc가 멈추는 `autonomy-perception-2d`가 카메라 영상 토픽을 만들기 때문. 실패해도 흐름은 계속. 5.5 참고 |
| 2 | QC 점검 | `do_qc` | 7.2의 X11 문제 참고 |
| 3 | 데이터 로거 정지 | `do_logger_stop` | |
| 4 | 토픽 publisher 확인 | `do_check_publishers` | 0개면 녹화하지 않고 정리 단계로 |
| 5 | 13초 녹화 (기존 툴은 30초. 처음 20초였다가 2026-12-18 사용자 결정으로 13초: 녹화 준비 시간 빼고 10초 이상) | `do_record` | `timeout --signal=INT` 유지 (bag이 제대로 닫히게) |
| 6 | 녹화 결과 검증 | `do_record` 후반 | 토픽별 메시지 수. **0개인 토픽이 있으면 점검 실패**(기존 툴은 경고만 했음) |
| 7 | bag을 서버로 다운로드 | `do_download` | 작업자 PC가 아니라 서버에 저장. 캘리 bag과 카메라 bag 둘 다 |
| 8 | 로봇의 bag 삭제 | `do_bag_delete` | |
| 9 | 데이터 로거 재시작 + 상태 확인 | `do_logger_start` | `active (running)`인지 판정 |

- **로거 복구는 무조건 실행한다.** 1-1단계(카메라 녹화, 로봇에 bag을 만듦) 이후 어느 단계에서 실패하거나 취소돼도 8·9단계(bag 삭제, 로거 재시작)는 `finally`로 반드시 실행한다. 로거가 꺼진 채 남으면 운영 데이터가 쌓이지 않는다. 기존 툴은 이를 사람이 버튼으로 하거나 앱 종료 때 처리했다.
- 9단계에서 로거가 `active (running)`이 아니면 결과 화면 맨 위에 빨간 경고를 띄운다.
- **점검은 서버 작업으로 돈다.** 브라우저를 닫거나 네트워크가 끊겨도 서버는 정리 단계까지 끝낸다. 다시 접속하면 진행 상황이나 결과를 볼 수 있다.
- 같은 로봇 IP로 동시에 두 점검이 돌지 않게 잠근다.
- 진행 중 **[중지]** 버튼을 둔다. 중지해도 정리 단계(8·9)는 실행한다.
- 모든 원격 명령은 서버 코드에 고정된 템플릿만 쓴다. 템플릿에 들어가는 값은 기종 설정과 검증된 IP뿐이다.
- 기존 툴의 bag 폴더명은 날짜만 쓴다(`cali_YYMMDD`). 서버에서는 여러 로봇의 bag이 섞이지 않게 `cali_<IP>_<YYYYMMDD-HHMMSS>`로 저장한다. 로봇 쪽 경로는 기존 규칙을 유지해도 된다.

### 5.3 QC 결과 표시
- 기존 툴은 `qc` 출력을 ANSI 색상째 보여주고(true는 파란색, false는 빨간색), 작업자가 스크린샷을 찍었다.
- 웹에서는:
  - 원본 출력을 색상 유지한 채 보여준다(ANSI → HTML 변환, HTML 이스케이프 필수).
  - 출력에서 항목별 결과를 파싱해 **통과/불합격 요약 표**를 맨 위에 보여준다. 출력 형식과 판정 규칙은 `docs/QC_OUTPUT.md`를 따른다(정상 샘플 기준, 불합격 샘플은 없음).
  - 스크린샷 대신 결과를 PDF로 내려받게 한다. 파일 이름은 `QC결과_<기종>_<IP>_<YYYYMMDD-HHMM>.pdf`. (구현: `app/results/report.py`, `GET /runs/{id}/report.pdf`. fpdf2 + `app/results/fonts`의 Noto Sans KR 한글 부분집합(OFL, 라이선스 `app/results/fonts/OFL.txt`). 판정 요약·단계·QC 불합격 항목·녹화·카메라 대표 프레임을 앞에, QC 항목별 결과와 색상 유지 원본을 뒤에 둔다)

### 5.4 RViz 보기
- 기존 툴은 녹화한 bag을 작업자 노트북으로 받아 로컬에서 `ros2 bag play --loop` + `rviz2`로 봤다.
- 웹에서는 **서버에 저장된 bag을 브라우저 뷰어로 연다.**
  - 뷰어: **Lichtblick** (Foxglove Studio의 오픈소스 포크)를 서버에서 자체 호스팅한다. 외부 SaaS로 로봇 데이터를 보내지 않는다.
  - bag 형식: 로봇은 기본 형식(`.db3`, sqlite3)으로 녹화하고, 서버가 다운로드 뒤 ROS 없이 **MCAP으로 변환**한다(`app/results/bagconv.py`). `.db3`에는 메시지 정의가 없으므로 `app/results/msgdefs.py`의 표준 타입 정의(PointCloud2, CompressedImage)를 붙인다. 정의가 없는 타입의 토픽은 빼고 로그에 남긴다. 로봇에서 `-s mcap` 녹화가 되면 변환을 건너뛸 수 있다(미확인, OPEN_QUESTIONS B11).
  - Lichtblick 여는 방법(확인 완료): `/viewer/?openIn=web&ds=remote-file&ds.url=<MCAP 주소>&layoutUrl=<레이아웃 주소>&time=<녹화 끝 시각>`. `layoutUrl`의 파일 이름이 레이아웃 이름이 되고 같은 이름은 새것으로 바뀐다. 자동 재생 기능은 없어서, 화면 JS가 Lichtblick 저장소(`localStorage['fox.workspace']`)에 반복 재생을 켜 두고 `time`을 끝 시각으로 주면 처음으로 돌아가 재생을 시작한다(RepeatAdapter 동작). Lichtblick 소스는 고치지 않는다.
  - **기본 레이아웃을 새로 만들어** 두고(기존 `.rviz` 파일은 없음, `app/results/viewer.py`. 3D 패널에 녹화 토픽을 토픽별 단색으로 겹쳐 보인다), [RViz로 보기]를 누르면 해당 bag이 반복 재생되는 상태로 바로 열리게 한다. 작업자가 토픽이나 패널을 설정할 필요가 없어야 한다.
  - bag 파일 URL은 추측할 수 없는 임의 토큰으로 만들고, 보관 기간(**1일**)이 지나면 bag과 결과를 지운다.
- **캘리 확인 3D 화면**(사용자 결정, 2026-12-18): 사람이 각도를 맞춰 벽·바닥이 일직선인지 보는 게 맞다고 보고, Lichtblick과 별도로 three.js 화면을 둔다. 녹화 앞 10초의 포인트클라우드를 RViz처럼 한 장씩 반복 재생(겹쳐 보기 1초도 가능)하고, 작업자가 ① 벽(위에서) ② 바닥(옆에서) ③ 전체 화면을 캡처하면 브라우저에서 pdf-lib로 결과 PDF 맨 뒤에 붙여 `…_캘리포함.pdf`로 내려받는다(서버·드라이브에 다시 올리지 않음). 자동 판정·수치는 넣지 않는다(기준이 없음, 애매하면 오토노미팀). 데이터: `app/results/calview.py`(점검의 다운로드 단계에서 `data/runs/<id>/calview.json.gz`, gzip JSON, int16 mm, 실패해도 흐름 계속). 화면: `app/web/static/calview.js`(공용)·`calview_page.js`(사내 웹 `/runs/{id}/calview`), three.js·pdf-lib은 `app/web/static/vendor`. front는 `scripts/build_front_calview.py`가 만든 `apps_script/front/Calview.html`(jsDelivr + SRI).
- 이 방식은 **로봇에 아무것도 설치하지 않아도 된다**는 장점이 있다. 실시간 보기는 너무 느려서 쓰지 않는다(사용자 확정). **녹화본으로만 본다.**

### 5.5 카메라 영상 클립
- 기존 툴은 `qc`의 X11 창으로 카메라 8개를 봤다. 웹에서는 **짧은 녹화 클립**으로 대신한다.
- 카메라는 pi1/2/3에 나뉘어 붙어 있지만, 토픽은 메인보드의 ROS 2 그래프에 보인다. 그래서 메인보드에서 `ros2 bag record`로 한 번에 녹화한다.
- 녹화 토픽 (R2 토픽 목록 기준, `config/models.yaml`에 기종별로 둔다):

| 화면 이름 | 토픽 | 비고 |
|---|---|---|
| 전방 (Front) | `/cam_f/image/reduced/compressed` | |
| 전방 좌 (FL) | `/cam_fl/image/reduced/compressed` | |
| 전방 우 (FR) | `/cam_fr/image/reduced/compressed` | |
| 하방 (Down) | `/cam_fd/image/compressed` | reduced 토픽이 없어 원본 압축 사용 |
| 후방 좌 (Rear L) | `/cam_bl/image/reduced/compressed` | |
| 후방 우 (Rear R) | `/cam_br/image/reduced/compressed` | |
| Depth L | `/depth/fl/depth/image_rect_raw/compressed` | depth 영상. 적외선(`infra1`)은 실제 R2에서 발행되지 않아 바꿈(2026-12-09) |
| Depth R | `/depth/fr/depth/image_rect_raw/compressed` | 위와 같음 |

- **R3는 depth 카메라가 없다**(라이다로 바뀜). R3는 위 표에서 Depth L·R을 뺀 6대만 녹화한다(사용자 결정, 2026-12-09). 화면·PDF의 카메라 칸은 대수에 맞춰 2줄로 놓는다(8대 2×4, 6대 2×3).
- R3 `qc`는 시작할 때 `autonomy-perception-2d`·`autonomy-QC-manager`를 멈추고, 원래는 종료 신호를 받으면 스스로 다시 켜지만(QC 사양서 REQ-QC-02) 이 앱은 마지막 항목에서 채널을 닫아 qc가 다시 켜지 못한다. 그래서 **평소 켜져 있어야 하는 perception-2d는 앱이 켠다**: 점검 시작 때(카메라 녹화 전, 켰으면 15초 기다림)와 qc 뒤(중지·끊김이면 정리 단계)에 꺼져 있으면 `sudo systemctl start`(사용자 결정, 2026-12-11. 앞서 다른 qc가 꺼 둔 채 남아 카메라 5대가 영상 없음으로 나온 일이 있었다). QC-manager는 평소 꺼져 있어야 하므로 건드리지 않는다. 대상은 `config/models.yaml`의 `ensure_active_services`. 실패해도 흐름은 계속하고 상세 로그에만 남긴다.
- 용량을 줄이려고 **축소본(`reduced`) 압축 토픽**을 기본으로 쓴다. 원본 압축(`/image/compressed`)으로 바꾸는 건 설정값 하나로 할 수 있게 한다.
- 녹화 시간 기본 5초, 설정으로 조절할 수 있게 한다. 캘리 녹화(13초)와 **별도 bag**으로 저장해서 캘리 bag 크기를 키우지 않는다.
- 녹화 후 `ros2 bag info`로 토픽별 메시지 수를 검증한다. 0개인 카메라는 결과 화면에 "영상 없음"으로 빨갛게 표시한다. 그 자체로 카메라 이상 신호다.
- 보기: 결과 화면의 **[카메라 영상 보기]** 버튼으로 Lichtblick을 연다. Image 패널 8개를 2×4 격자로 배치한 레이아웃을 미리 만들어 두고, 반복 재생한다.
  - depth 포인트클라우드는 레이아웃에 넣지 않는다(사용자 결정).
- 결과 PDF에는 카메라별 대표 프레임 1장씩을 썸네일로 넣는다. bag에서 JPEG를 그대로 꺼내면 된다(압축 이미지라 디코딩이 필요 없다). (구현: `app/results/bagconv.py`의 `extract_thumbnails`가 녹화 중간쯤 프레임을 `data/runs/<id>/thumbs/`에 꺼낸다)
- 구현 전에 실제 용량을 잰다. 로봇에서 `ros2 topic bw <토픽>`과 `ros2 topic hz <토픽>`을 실행해 카메라별 대역폭을 확인하고, 5초 클립 예상 크기와 다운로드 시간을 사용자에게 보고한다.
- 사내 NCC가 쓰는 Amazon Kinesis Video Streams는 depth 카메라를 볼 수 없어서 쓰지 않는다(사용자 확정). 카메라 확인은 **bag 녹화 방식만** 쓴다.

## 6. 권장 아키텍처

```
[VD 작업자 브라우저]
      │ (배포 단계에서 HTTPS·접근 제어용 앞단을 둔다)
      ▼
[웹 서버 (FastAPI)]
  ├─ 점검 작업 실행기 (asyncssh, 백그라운드 작업)
  ├─ 진행 상황 스트리밍 (SSE)
  ├─ Lichtblick 정적 파일 + bag 파일 제공
  └─ DB (SQLite): 점검 기록, 결과
      │
      ▼ SSH
[bastion] ──▶ [로봇]
```

- 백엔드: Python + FastAPI. 기존 툴의 파싱 로직(`_parse_publisher_count`, `_parse_bag_topic_counts`, `_log_logger_status`, `ansi_segments`)은 재사용한다.
- 프론트엔드: 단순하게. FastAPI + Jinja2 + HTMX, 또는 Vue3 중 더 단순한 쪽.
- **배포 방식은 아직 정하지 않는다(사용자 결정, 2026-12-07).** 먼저 코드를 테스트하고 다른 팀과 진행 방식을 논의한 뒤 정한다. 그때까지 Docker·리버스 프록시(Caddy 등)는 만들지 않고, 앱은 `uvicorn`으로 바로 실행한다. 특정 배포 방식에 묶이는 코드를 넣지 않는다.
- **현재(2026-12-09): 사내망 시험 배포**. Gabmin 노트북 `http://172.16.0.47:8000`, 로그인 없음, 회사 안에서만 사용(사용자 결정). 자세한 내용은 `docs/INSTALL.md` 0장. 외부 공개 시 AWS라면 ALB + Cognito(사람별 계정)로 앞단 인증을 붙이고, 앱은 앞단이 넘긴 로그인 사용자 이름을 실행 기록에 남기도록 헤더 이름을 설정으로 빼는 방향(논의 결과).
- 서버에는 ROS 2 설치가 필요 없게 하는 것을 목표로 한다. bag 변환 때문에 필요하면 별도 프로세스로 분리한다.

## 7. 보안 요구사항

### 7.1 비밀 정보
- bastion 계정, bastion 인증 정보, 로봇 비밀번호 후보는 모두 환경변수나 Secrets Manager에서만 읽는다.
- `.env`는 `.gitignore`에 넣는다. `gitleaks` pre-commit을 걸어 둔다.
- 비밀번호를 PTY로 보낼 때 로그에 기록되지 않게 한다. 비밀번호 프롬프트 줄과 비밀번호가 섞인 원격 출력 줄은 가리는(`****`) 대신 **아예 보여주지 않는다**(사용자 결정). 비밀번호는 코드 안에서도 `SecretStr`로만 들고, 보낼 때와 비교할 때만 꺼낸다. 기존 지침의 "`child.logfile`에 비밀번호가 남지 않게" 원칙을 그대로 지킨다.
- 브라우저로 bastion 정보, 비밀번호, 서버 내부 경로를 보내지 않는다.

### 7.2 할 수 있는 일 최소화
- 작업자 입력은 **기체 시리얼 번호**뿐이다(2026-12-11부터. 그 전에는 기종·로봇 IP). 형식(`[A-Z0-9][A-Z0-9_-]{0,39}`)을 검증하고, 접속 IP와 기종은 사내 로봇 목록에서만 가져온다. 그래서 목록에 없는 IP로는 접속하지 않는다.
  - 목록의 IP도 IPv4 형식으로 엄격히 검증한다. 허용 대역(CIDR) 제한은 두지 않는다(사용자 결정).
- 원격 명령은 고정 템플릿만 쓴다. 작업자 입력이 셸 문자열에 들어가지 않게 한다. 들어가야 하면 검증을 마친 값만 `shlex.quote`로 넣는다.
- 터미널, 임의 명령, 로거 단독 정지 같은 기능은 노출하지 않는다.
- **X11 문제**: 기존 툴은 `qc`를 `ssh -Y`(X11 포워딩)로 실행해 depth·카메라 창을 노트북에 띄웠다. 웹 서버에는 화면이 없으므로 카메라 확인은 5.5의 영상 클립으로 대신한다.
  - `qc`는 텍스트 점검이 끝난 뒤 X11 창(`Qc_visualizer`)을 띄우고 창이 닫힐 때까지 끝나지 않는다. 기존 툴은 매번 90초 타임아웃으로 끝났다(`docs/QC_OUTPUT.md`). 마지막 섹션(Camera Parameter Check)까지 받으면 `qc`를 정리한다.
  - X11 없이 `qc`를 실행하면 어떻게 되는지(멈춤, 에러, 정상 진행) 먼저 확인한다. 창을 못 열어서 멈추면, 창 띄우기를 건너뛰는 옵션이 `qc`에 있는지 보거나 서버에 가상 화면(Xvfb)을 두고 그 창은 무시한다.

### 7.3 남용 방지
- IP 기준 요청 속도 제한, 특히 점검 시작 API에. (구현: `app/core/security.py`의 `RateLimiter`, 기본 접속 IP당 10분에 10번. 서버 전체 동시 점검은 기본 5개. `.env`의 `START_RATE_LIMIT`, `START_RATE_WINDOW_SEC`, `MAX_CONCURRENT_RUNS`. 프록시 뒤에 두면 uvicorn `--proxy-headers --forwarded-allow-ips <프록시 IP>`로 실제 접속 IP를 받는다)
- 실행 기록: 시간, 접속 IP, 기종, 로봇 IP, 단계별 결과, 로거 최종 상태. 웹에서 수정·삭제할 수 없게 한다. (구현: `app/core/audit.py`, `data/audit.db`(SQLite). 웹 경로 없음. 보기: `.venv/bin/python -m app.core.audit`. 보관 기간이 지나도 지우지 않는다)
- 보관 기간(기본 24시간)이 지난 bag·MCAP·결과 파일은 10분마다 지운다(`InspectionManager.cleanup_expired`). 서버를 다시 켜면 보관 기간 안의 `result.json`을 다시 읽어 결과 화면을 살린다.

### 7.4 기본 웹 보안
- HTTPS 전용, HSTS, 보안 헤더(CSP, X-Content-Type-Options, X-Frame-Options 등).
- 점검 시작은 POST로만 받고, Origin 확인 등 CSRF 방어를 넣는다.
- 운영 환경에서는 디버그 모드와 `/docs`를 끈다. 사용자에게는 스택 트레이스를 보여주지 않는다.
- 의존성 버전 고정, `pip-audit`. (구현: 보안 헤더는 `app/core/security.py`의 `SecurityHeadersMiddleware`. 점검 화면은 인라인 스크립트 없는 엄격한 CSP, `/viewer`만 Lichtblick이 요구하는 `'unsafe-inline'`·`'unsafe-eval'`·`wasm-unsafe-eval`을 허용하되 `connect-src 'self'`로 외부 전송을 막는다. HSTS는 HTTPS 요청에만. Referrer-Policy는 `same-origin`(`no-referrer`면 같은 사이트 POST의 Origin이 null이 되어 CSRF 검사에 걸린다). 예상 못 한 오류는 한국어 안내만 보여준다. 감사: `.venv/bin/pip-audit -r requirements.txt --no-deps --disable-pip`. Pillow 13.0.0이 Python 3.11 이상만 지원해서 운영 서버는 Python 3.11 이상을 쓴다)

## 8. 사용성 요구사항

- UI는 한국어로, 현장 작업자 기준의 쉬운 말로 쓴다. 예: "로봇 연결 중", "QC 점검 중", "데이터 녹화 중 (13초)", "정리 중", "점검 완료".
- 실패 메시지는 원인과 다음 행동을 같이 안내한다. 예: "로봇에 연결할 수 없습니다. IP와 로봇 전원을 확인하세요." / "토픽 데이터가 나오지 않습니다. 로봇이 정상 부팅됐는지 확인하세요."
- 최근 점검 주소는 브라우저에 기억한다(localStorage, 비밀 정보 아님).
- 노트북·태블릿 브라우저에서 깨지지 않게 반응형으로 만든다.

## 9. 개발·테스트

- **가짜 bastion + 가짜 로봇**은 Docker 없이 asyncssh 서버로 테스트 안에서 띄운다.
  - 가짜 로봇: R2/R3 계정, 기본 비밀번호용·예비 비밀번호용 두 종류, 가짜 `qc`(pi 프롬프트 포함), `sudo systemctl` 흉내, 샘플 bag을 만드는 가짜 `ros2 bag record`
  - 시나리오: 정상, 예비 비밀번호 기체, 비밀번호 모두 실패, publisher 0개, 녹화 중 연결 끊김, 로거 재시작 실패, 타임아웃
- 테스트(pytest):
  - 비밀번호 후보 시도: 인증 실패일 때만 예비로 넘어가는지, 타임아웃에는 넘어가지 않는지
  - **어느 단계에서 실패하거나 중지해도 bag 삭제와 로거 재시작이 실행되는지**
  - 기존 파싱 함수와 같은 입력에서 같은 결과가 나오는지
  - 잘못된 IP, 허용 대역 밖 IP, 셸 특수문자 입력이 거부되는지
  - 로그, 응답, 화면, DB에 비밀번호가 남지 않는지
- 실제 로봇 테스트는 점검용 로봇에서 R2 1대, R3 1대로 먼저 하고, 기존 툴 결과와 비교한다.

## 10. 개발팀 보안 검토용 문서 (`SECURITY_REVIEW.md`)
- 전체 구조도와 데이터 흐름
- 외부에 열리는 포트와 경로
- 서버가 보관하는 비밀 정보 목록과 보관 방식. 특히 **로봇 공용 비밀번호와 bastion 계정을 서버가 들고 있다**는 점
- 로그인이 없어서 생기는 위험과 그 위험을 줄이려고 넣은 장치
- 접근 제어 방법별 비교: IP 허용 목록 / 이메일 인증 게이트 / Basic Auth / 계정 기능
- 장기 개선 제안: 로봇별 비밀번호 대신 서버 전용 SSH 키 배포, bastion 공용 계정의 권한 최소화

## 11. 작업 순서

각 단계가 끝나면 사용자에게 보여주고 다음 단계로 넘어간다.

1. `legacy/` 코드 분석 보고: 5.2 단계표가 실제 코드와 맞는지, R2 전용으로 박힌 부분, 평문 비밀번호 위치 → 사용자 승인
2. 확인 필요 항목 정리 (12장)
3. 프로젝트 뼈대: FastAPI, `.env.example`, `config/models.yaml`, pre-commit
4. 가짜 bastion·로봇 환경
5. SSH 계층: bastion 터널, 비밀번호 후보 시도, PTY 프롬프트 처리
6. 자동 점검 흐름 (5.2) + 무조건 정리 로직
7. 화면: 시작, 진행, 결과
8. RViz 보기 (bag 형식 확인, Lichtblick 자체 호스팅, 기본 레이아웃)
9. 실행 기록, 속도 제한, 보안 헤더
10. 테스트
11. 문서: `SECURITY_REVIEW.md`, 서버 설치 방법, VD프렌즈 작업자용 1페이지 사용 안내서

## 12. ⚠️ 확인 필요 항목

목록과 답은 `docs/OPEN_QUESTIONS.md`에서 관리한다. 2026-12-07 기준으로 남은 것:

1. R3 값(bag 경로, 토픽, 로거 서비스명, `qc` 명령·프롬프트, ROS 배포판): R2와 같다고 두고 실제 로봇 테스트 때 확인
2. X11 없이 `qc`가 도는지, `qc` 비밀번호 재질문 횟수
3. 카메라별 실제 대역폭(`ros2 topic bw`)
4. 로봇에 MCAP 플러그인이 있는지, Lichtblick 동작 확인 (8단계)
5. 호스팅 위치 (배포 때)
6. `qc` 불합격 샘플 (있으면 판정 규칙 보강)

## 13. 완료 기준

상태: 2026-12-09 기준.

- [x] 코드, 문서, git 이력, 로그 어디에도 평문 비밀번호가 없다 (gitleaks 통과, git 이력 전체 검사)
- [x] bastion 계정을 `.env` 수정만으로 공용 계정으로 바꿀 수 있다
- [x] R2/R3를 골라 점검할 수 있고, 기종별 값은 `config/models.yaml`에만 있다 (실제 R2·R3 점검 완료)
- [x] 기본 비밀번호가 틀린 기체는 자동으로 예비 비밀번호로 접속된다 (가짜 환경으로 검증. 실제 시험 기체 2대는 모두 기본 비밀번호)
- [x] 작업자는 [점검 시작] 한 번으로 QC → 녹화 → 정리까지 끝내고, 결과와 RViz 화면을 본다 (실제 R2·R3)
- [x] 카메라 영상 클립을 한 화면에서 볼 수 있고(R2 8대, R3 6대), 영상이 안 나온 카메라는 빨갛게 표시된다
- [x] 어떤 단계에서 실패·중지·브라우저 종료가 일어나도 bag 삭제와 로거 재시작이 실행된다 (실패·중지는 가짜 환경, 정상 흐름은 실제 로봇)
- [x] 같은 로봇·같은 상태에서 기존 툴과 판정이 같다 (R2, `docs/OPEN_QUESTIONS.md` "기존 툴과 비교")
- [ ] 앱 코드 수정 없이 앞단에 접근 제어를 붙일 수 있다 (구조는 준비됨. 실제로 붙이는 것은 배포 때)
- [x] 명령 한 줄(`uvicorn`)로 서버가 뜬다
- [x] `SECURITY_REVIEW.md`가 작성되어 있다

## 14. 개발 명령

문서: `README.md`(입구), `SECURITY_REVIEW.md`(보안 검토), `docs/INSTALL.md`(설치·운영), `docs/작업자_안내.md`(작업자 1페이지), `docs/OPEN_QUESTIONS.md`(미확인 항목), `docs/QC_OUTPUT.md`(qc 출력 형식). 동작을 바꾸면 이 문서들의 해당 부분도 같이 고친다(특히 열린 경로, 비밀 정보, 화면 문구).

```bash
python3 -m virtualenv .venv && .venv/bin/pip install -r requirements-dev.txt   # 이 PC에는 python3-venv가 없어 virtualenv 사용
.venv/bin/python -m pytest -q                                  # 전체 테스트
.venv/bin/python -m pytest tests/test_app.py::test_healthz     # 테스트 하나
APP_ENV=development .venv/bin/uvicorn app.main:create_app --factory --reload   # 로컬 실행 (.env 필요)
pre-commit install                                             # gitleaks 훅
.venv/bin/python -m tests.fakes.dev_server --port 8010         # 가짜 로봇 위에서 화면 확인 (IP별 시나리오는 파일 맨 위 설명)
scripts/build_viewer.sh                                        # Lichtblick 빌드 → vendor/lichtblick-web (10~20분, 없으면 보기 버튼이 꺼진다)
```

- 폴더: `app/`는 점검 서버. `core/`(설정·검증·보안·실행 기록), `robot/`(SSH·명령 템플릿·로봇 목록), `inspection/`(점검 흐름·실행기·파싱), `results/`(MCAP·PDF·뷰어), `web/`(템플릿·정적 파일), `relay/`(앞단 연동: 요청 가져오기·검사·결과 올리기). `apps_script/`는 구글 Apps Script(`robot_list/` 운영 중, `front/` 작업자 화면: 회사 도메인 계정만·VD 공용 계정은 `VD_ACCOUNTS`, `worker_api/` 사무실 PC 전용 창구, `shared/JobsSheet.gs` 두 프로젝트 공통). 전체 지도는 `README.md` "폴더 구조".
- 앞단 연동(보안팀 검토 뒤 방향, 2026-12-18): 앞단은 Apps Script, 비밀 정보는 사무실 PC에만. 사무실 PC가 `FRONT_POLL_SEC`마다 worker_api에 묻는다(밖으로만 연결). 요청은 front가 `JOB_SIGNING_KEY`로 HMAC 서명(`v1|id|serial|email|role|created_at`)하고, 사무실 PC가 `app/relay/jobs.py`에서 서명·10분 유효 시간·재사용(`data/relay_seen.json`)·도메인·시리얼을 다시 검사한다. 앞단으로는 `front_result`의 내용만 보낸다(로봇 IP·로그·경로 제외). 앞단용 결과 PDF도 IP를 빼고 파일 이름에 시리얼을 쓴다(`build_report(..., include_ip=False)`, 사용자 결정 2026-12-18). VD 공용 계정도 목록의 모든 기체를 점검할 수 있다(같은 날 결정). front의 결과는 본인 요청, **오늘(한국 시각) 것만** 보이고, worker_api가 하루 한 번(첫 claim 때) 지난 날짜의 끝난 요청 줄을 지우고 결과 파일(PDF·3D 데이터)을 휴지통으로 옮긴다(같은 날 결정). 점검 기록은 사무실 PC `data/audit.db`에 남는다. 실행 기록의 접속 칸은 `front:<이메일>`. `.env`의 `FRONT_API_URL`·`FRONT_API_TOKEN`·`JOB_SIGNING_KEY`가 모두 있어야 켜진다. 설치는 `apps_script/README.md`.
- 구조: `app/core/settings.py`(환경변수·비밀 정보), `app/core/models_config.py`(`config/models.yaml` 로딩과 셸 안전 형식 검증), `app/robot/ssh.py`(`RobotSession`: bastion 경유 접속, 비밀번호 후보, PTY 프롬프트 응답, 비밀번호 섞인 줄 숨김, accept-new 호스트 키, SFTP 다운로드), `app/main.py`(`create_app` 팩토리).
- 점검 흐름: `app/inspection/flow.py`(`Inspection`: 5.2 단계 실행, 카메라 녹화 이후 무조건 정리, 연결 끊기면 재접속해서 정리, `Run`: 진행 상태·결과), `app/inspection/manager.py`(`InspectionManager`: 백그라운드 실행, 로봇 IP 잠금, 중지), `app/robot/commands.py`(원격 명령 템플릿. 로봇에 보내는 명령은 여기서만 만든다), `app/inspection/parsers.py`(기존 툴 파싱 함수 이식), `app/inspection/qc_parser.py`(QC 요약), `app/core/validation.py`(작업자 입력 검증).
- 시리얼 번호 → IP·기종: `app/robot/robot_list.py`. 원본은 구글 시트 `ubase_robot_ip` main 탭(A 시리얼, B IP, C 기체 종류. R1·R2→R2, R3→R3). IP·종류는 사람이 시트에서 관리. 종류가 비면 R3. 서버가 Apps Script 웹 앱(`apps_script/robot_list/robot_list.gs`, `.env`의 `ROBOT_LIST_URL`·`ROBOT_LIST_TOKEN`)에서 주기적으로 가져와 `data/robots.json`에 저장(서버가 사내망이라 push 불가, pull). URL이 없으면 `config/robots.csv`(git 제외). `GET /robots/lookup?serial=`. `POST /runs`는 `serial`만 받고 서버가 목록에서 IP·기종을 찾는다. `/robots/lookup`은 시작 화면이 "R2 · IP"를 미리 보여주는 데 쓴다. 시리얼은 `Run.serial`, 결과 화면, PDF, 실행 기록에 남는다.
- 화면: `app/main.py`(시작 `/`, 점검 시작 `POST /runs`, 진행·결과 `/runs/{id}`, 진행 상황 SSE `/runs/{id}/events`, 중지 `POST /runs/{id}/stop`), `app/web/templates/`, `app/web/static/`(인라인 스크립트 없이 파일로만. CSP를 붙이기 위함). POST는 Origin/Referer가 같은 사이트일 때만 받는다. 결과 PDF `GET /runs/{id}/report.pdf`. 점검 상태는 메모리에 두고 끝나면 `data/runs/<id>/result.json`에 저장하며, 서버를 다시 켜면 보관 기간 안의 결과를 다시 읽는다. 보안 헤더·속도 제한은 `app/core/security.py`, 실행 기록은 `app/core/audit.py`.
- 캘리 3D: `GET /runs/{id}/calview`(화면), `GET /runs/{id}/calview.json.gz`(데이터, 화면 JS가 DecompressionStream으로 직접 푼다). `calview.js`를 고치면 `scripts/build_front_calview.py`를 다시 실행한다(`tests/test_calview.py`가 최신인지 검사).
- 뷰어: `app/results/viewer.py`(레이아웃·뷰어 주소), `GET /runs/{id}/files/<mcap>`(그 점검이 만든 MCAP 이름만 허용, Range 지원), `GET /runs/{id}/layouts/vdcheck-{calib|camera}.json`, `/viewer/`(Lichtblick 정적 파일). 가짜 로봇의 `ros2 bag record`는 실제 sqlite 형식과 CDR 메시지로 bag을 만든다(`tests/fakes/assets`의 JPEG 사용).
- QC 예외: R3 qc가 `[QC 예외]`를 붙인 서비스와 `config/models.yaml`의 `qc_exempt_services`(Confluence QC 기능 사양서 표 8-1 그대로: R2 magnetometer-calibration·cpu-checker, R3는 여기에 perception-2d)는 상태가 달라도 통과, 화면·PDF에 "QC 예외"로 표시(사용자 결정, 2026-12-11).
- 흐름 판정 규칙: QC 명령이 타임아웃 등으로 실패해도 녹화는 계속한다. QC 불합격과 카메라 영상 없음은 흐름 실패가 아니라 결과로 표시한다. 캘리 토픽 publisher 0개·메시지 0개는 흐름 실패다. 로거가 다시 켜진 것을 확인하지 못하면 흐름 전체를 실패로 본다.
- `RobotSession.run`은 원격 종료코드가 0이 아니어도 예외를 내지 않고 `exit_status`로 돌려준다. 예외는 연결·인증·타임아웃·프롬프트 문제일 때만 나고, 모두 `user_message`(작업자용 문장)를 가진다.
- `config/models.yaml`의 값은 원격 셸 명령에 들어간다. 새 필드를 추가하면 `models_config.py`에 형식 검증도 같이 넣는다.
- 가짜 bastion·로봇: `tests/fakes/server.py`의 `FakeEnv`. 로봇은 받은 명령을 이 PC의 bash로 실제 실행하되 `sudo`·`systemctl`은 `tests/fakes/bin`, `ros2`·`qc`는 `tests/fakes/rosbin`(`.bashrc`로만 보임)의 가짜를 쓰고, `/media/link`는 로봇별 임시 폴더로 바꾼다. 실패 상황은 `tests/fakes/scenario.py`의 `Scenario`로 만든다.
- asyncssh는 실행 중 연결이 끊기면 예외 없이 `exit_status=None`을 돌려준다. 연결 끊김 판정에 주의한다.
- `bash -ic`를 PTY 없이 실행하면 stderr에 `no job control in this shell` 경고가 찍힌다. 출력 파싱에서 무시한다.
- 테스트는 `tests/conftest.py`가 가짜 환경변수를 넣고 작업 폴더를 임시 폴더로 바꾼다. 개발자 PC의 `.env`는 테스트에 쓰이지 않는다.
