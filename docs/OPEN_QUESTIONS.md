# 확인 필요 항목 (CLAUDE.md 12장)

답이 정해지면 "답" 칸을 채우고, 해당 값은 `config/models.yaml`이나 `.env.example`에 반영한다.
**비밀번호 값은 이 문서에 적지 않는다.**

---

## A. 정책

| # | 항목 | 답 (2026-12-07) |
|---|---|---|
| A1 | 로봇 IP 허용 대역 | **대역 제한 없음.** IPv4 형식 검증만 한다 (셸 인젝션 방지용이라 형식 검증은 유지) |
| A2 | 호스팅 위치, bastion 접속 가능 여부 | 미정. 배포할 때 정한다 |
| A3 | bastion 인증 | **비밀번호** (`BASTION_PASSWORD`) |
| A4 | bag·결과 보관 기간 | **1일** 뒤 자동 삭제 |
| A5 | 알림 | **필요 없음** |
| A6 | RViz에 depth 포인트클라우드 | **넣지 않음** |
| A7 | 녹화 검증에서 메시지 0개 | **점검 실패.** 정리 단계(bag 삭제, 로거 재시작)는 그대로 실행 |

## B. 로봇에서 확인할 것

R3 값은 R2와 같다고 두고 실제 로봇 테스트 때 확인한다.
R2 실제 확인: 2026-12-09, 10.7.0.245 / R3 실제 확인: 2026-12-09, 10.7.0.140. `scripts/robot_probe.py` (결과 `data/probe/`).

**R3 결정 사항 (2026-12-09, 사용자):**
- R3는 depth 카메라가 없다(라이다로 바뀜). 카메라 영상은 R2와 같은 일반 카메라 6대만 본다. R3에만 있는 `cam_fu`, `cam_cc`는 보지 않는다.
- R3 `qc`는 시작할 때 `autonomy-perception-2d`를 멈춘다. 2026-12-11부터 점검 시작 때와 qc 뒤에 꺼져 있으면 앱이 켠다(CLAUDE.md 5.5).

| # | 항목 | 확인 명령 | R2 | R3 |
|---|---|---|---|---|
| B1 | SSH 계정 | — | `linkxavier` | `linkorinagx` |
| B2 | bag 저장 경로 | `ls -ld /media/link` | **확인**: `/media/link` (권한 777, 남은 공간 171G/916G) | R2와 같다고 가정 |
| B3 | 데이터 로거 서비스명 | `systemctl list-units --all \| grep -i logger` | **확인**: `autonomy-data-logger.service` active. 기체를 껐다 켜면 자동으로 다시 켜진다(사용자) | R2와 같다고 가정 |
| B4 | `qc` 명령이 무엇인지 | `type qc` | **확인**: 별칭 `sudo systemctl start autonomy-system-monitor.service && ros2 run robot_status_query robot_status_query_executable` | |
| B5 | sudo 프롬프트 문구 | `sudo -n true` | **확인**: sudo 비밀번호 필요 없음(NOPASSWD) | |
| B6 | `qc` 비밀번호 프롬프트, 틀리면 몇 번 다시 묻는지 | `qc` 실행 중 확인 | **확인**: `Enter password of linkxavier : ` **뒤에 줄바꿈**을 붙여 출력. 메인보드만 묻고 pi는 묻지 않음. 재질문 횟수는 미확인 | |
| B7 | X11 없이 `qc`가 도는지 | `env -u DISPLAY qc` | **확인**: 화면 없이 약 29초 만에 마지막 항목까지 정상 출력. 요약 파서가 11개 섹션 모두 읽음 | |
| B8 | 녹화 토픽 메시지 타입 | `ros2 topic info -v /combine_ground_msg` | **`sensor_msgs/msg/PointCloud2`** (표준 타입, publisher 1) | **`sensor_msgs/msg/PointCloud2`** (같음) |
| B9 | 카메라·depth 토픽 이름 | `ros2 topic list \| grep -E 'cam_\|depth'` | **확인**: 카메라 6개는 설정과 같음. **depth `infra1` 토픽은 발행되지 않음.** 있는 것: `/depth/f{l,r}/depth/image_rect_raw/compressed` 등 | |
| B10 | 카메라별 대역폭 | `ros2 topic bw <토픽>` | **확인** (약 15Hz): 카메라 6개 합 약 3.9MB/s(대당 37~55KB/장), depth 후보 0.18·0.34MB/s, `/combine_ground_msg` 77KB/s, `/combine_msg` 420KB/s. 점검 1회 bag 약 32MB(캘리 20초 약 10MB + 카메라 5초 약 22MB) | |
| B11 | MCAP 녹화 가능 여부 | `ros2 pkg list \| grep rosbag2_storage_mcap` | **확인**: 없음 → 서버 변환 방식 유지 | |
| B12 | **(신규)** ROS 2 배포판 | `echo $ROS_DISTRO` | **확인**: galactic | Galactic이 아닐 가능성 높음 (`topic info` QoS 출력 형식이 Humble 이후 형식이고 Galactic 경고가 없음). 확인 필요 |
| B13 | **(신규)** SFTP로 bag을 받을 수 있는지 (기존 툴은 scp) | `ls /usr/lib/openssh/sftp-server` 또는 `grep -i subsystem /etc/ssh/sshd_config` | **확인**: SFTP 서버 있음, bastion 경유 SFTP 접속 성공 | |

## 실제 전체 점검 결과 (2026-12-09, 웹 화면에서 [점검 시작])

| 기종 | 소요 | 결과 |
|---|---|---|
| R2 10.7.0.245 | 1분 35초 | QC 통과, 캘리 264/264개, 카메라 8대 영상, 정리·로거 재시작 정상. 서버 저장(다운로드+변환) 16초, bag 약 22MB |
| R3 10.7.0.140 | 1분 19초 | QC 불합격 2개(실제 서비스 상태 불일치), 캘리 193/193개, 카메라 6대 영상(카메라를 QC보다 먼저 찍은 뒤), 정리·로거 재시작 정상 |

- RViz 보기(두 포인트클라우드가 같은 좌표에 겹쳐 보임), 카메라 보기, 결과 PDF 모두 실제 데이터로 확인.
- R2 depth 영상(`/depth/f*/depth/image_rect_raw/compressed`)은 대부분 흰색으로 날아간 흑백 이미지다. 영상이 나오는지만 확인하면 되므로 그대로 쓴다(사용자 결정, 2026-12-09).
- R3는 점검 뒤 `autonomy-perception-2d`가 꺼진 채 남았다(2026-12-09). 2026-12-11부터 앱이 다시 켠다. 실제 R3에서 확인 필요.

## 기존 툴과 비교 (R2 10.7.0.245, 2026-12-09)

기존 툴(12:16)과 웹(12:19)을 같은 로봇에 연달아 실행.

| 항목 | 기존 툴 | 웹 | |
|---|---|---|---|
| QC 11개 섹션 | 모두 True, Service 50줄 정상상태=현재상태 | 모두 통과, Service 50개(보드별 개수 동일) | 같음 |
| 녹화 | 407개 / 27.1초 = 초당 15.0개 | 263개 / 17.5초 = 초당 15.1개 | 같음 (녹화 시간 30→20초는 결정 사항) |
| 로거 복구 | active (running) | active (running) | 같음 |
| bag 호환 | 기존 툴 bag(`~/cali_261209`)을 웹 변환기로 변환: 407/407개, 포인트클라우드 디코딩 정상 | | 호환 |

두 도구 모두 녹화기가 토픽을 찾는 데 1~2초 걸려 실제 녹화 길이가 지정 시간보다 짧다(기존 툴과 같은 동작).

## C. 파일

| # | 항목 | 상태 |
|---|---|---|
| C1 | `qc` 출력 샘플 | 정상 샘플 받음 → `docs/QC_OUTPUT.md`, `docs/samples/`. 불합격 샘플은 없음 (False·상태 불일치를 불합격으로 추정) |
| C2 | 기존 `.rviz` 설정 파일 | 없음. 레이아웃을 새로 만든다 |

## D. Claude Code가 직접 확인할 것 (8단계)

> 2026-12-18: Lichtblick 보기와 MCAP 변환은 화면을 front로 옮기면서 없앴다. 아래는 기록.

| # | 항목 | 현재 파악한 내용 (검증 전) |
|---|---|---|
| D1 | Galactic에서 MCAP 녹화 | 미확인(B11). 지금은 `.db3`로 녹화하고 서버에서 변환하므로 막히지 않는다 |
| D2 | MCAP이 안 될 때 서버 변환 | **완료.** `app/results/bagconv.py`. 표준 타입 정의를 서버에 둔다 |
| D3 | Lichtblick이 서버 URL의 파일을 바로 여는 방법 | **확인 완료** (v1.30.0 빌드, CLAUDE.md 5.4). 외부로 나가는 요청 없음 |
| D4 | Lichtblick 3D 패널에 녹화 토픽이 그려지는지 | `/combine_ground_msg`가 PointCloud2(표준)라 그대로 그릴 수 있다. `/combine_msg`도 같은 타입인지 확인하면 좋다 |
