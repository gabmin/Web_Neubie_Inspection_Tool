# `qc` 출력 형식 (R2 정상 샘플 기준)

원본 화면: `docs/samples/qc_normal_1~3.png`, `docs/samples/qc_visualizer.webp` (2026-12-03, 기존 툴로 실행)
불합격 샘플은 아직 없다. 아래 판정 규칙은 정상 샘플에서 추정한 것이다.

## 구조

섹션은 `=====...` 줄 사이에 제목이 오는 형태다. 제목 끝에 ` . .`이 붙는다.

```
================================================
Board Connection Check . .
================================================
[Connection] linkpi2 : True
```

| 섹션 | 줄 형식 | 판정 |
|---|---|---|
| Board Connection Check | `[Connection] <보드> : True/False` | True = 통과 |
| Camera Connecton Check (원문 오타 그대로) | `<보드> : <장치> : True/False` | True = 통과 |
| Internet Connection Check | `<보드> : internet : True/False` | True = 통과 |
| Service Check | `<보드> : <서비스> [정상상태] <상태> [현재상태] <상태>` | **정상상태 == 현재상태** 이면 통과. `inactive`가 빨간색이어도 둘이 같으면 정상이다 |
| Sensor Connection Check | `<센서> : True/False` | True = 통과 |
| Sensor Signal Reception Check | `<신호> : True/False` | True = 통과 |
| SSD Mounting Check | `ssd mounting : True/False` | True = 통과 |
| ROS Interface Board Check | `True` / `False` 한 단어만 | True = 통과 |
| Realsense Library Check | `<보드> <항목> : True/False` | True = 통과 |
| Release Version Check | 자유 텍스트 한 줄 (배포 체크섬, 시각) | 판정 없음, 그대로 표시 |
| Camera Parameter Check | `camera_params.yaml : True/False` | True = 통과 |

- 섹션 사이에 잡음 줄이 섞인다: `found device-manager.yaml`, `[INFO] [...] [service_status_checker] ...`, `DeprecationWarning`, `Gtk-Message`. 요약표에서는 무시하고 상세 로그에만 남긴다.
- 색상: True·active 계열은 파란색, False·inactive는 빨간색.
- 보드 이름은 `linkpi1/2/3`, `linkxavier`. 카메라 배치: linkpi1 = cam_f, cam_fr / linkpi2 = cam_fl, cam_fd / linkpi3 = cam_bl, cam_br.

## 중요: `qc`는 텍스트 점검 뒤 끝나지 않는다

- 마지막 섹션(Camera Parameter Check) 뒤에 X11 창 3개(`Qc_visualizer`: depth/fl, depth/fr, cam_all)를 띄우고 **창이 닫힐 때까지 기다린다.**
- 기존 툴은 이 상태에서 출력이 90초간 없어서 `[오류] SSH 명령 타임아웃`으로 끝났다. 즉 기존 툴의 QC는 매번 타임아웃으로 끝나고 있었다.
- 웹에서는: Camera Parameter Check 섹션 결과까지 받으면 텍스트 점검이 끝난 것으로 보고 `qc` 프로세스를 정리한다. X11 없이 실행했을 때 창을 못 띄워 에러로 끝나는지, 멈추는지는 실제 로봇에서 확인한다 (OPEN_QUESTIONS B7).

## 실제 로봇 확인 (R2, 2026-12-09)

- `qc`는 별칭이다: `sudo systemctl start autonomy-system-monitor.service && ros2 run robot_status_query robot_status_query_executable`
- 시작 직후 `This board is identified as xavier. (product : NEUBI-R2)`를 찍고, `Enter password of linkxavier : ` **뒤에 줄바꿈을 붙여** 출력한 뒤 입력을 기다린다. pi 보드는 묻지 않았다.
- 화면(X11) 없이도 약 29초 만에 마지막 항목(Camera Parameter Check)까지 나온다. 구분선은 `=` 47개.
- 요약 파서가 실제 출력의 11개 섹션을 모두 읽었다(전체 통과 기체).

## 실제 로봇 확인 (R3, 2026-12-09)

- `qc` 별칭은 R2와 같다. 시작하면 `This board is identified as orinagx. (product : NEUBI-R3)` 뒤에 **"Stopping Process"로 `autonomy-perception-2d`, `autonomy-QC-manager`를 `sudo systemctl stop` 한다.** 비밀번호는 묻지 않는다(보드가 하나).
- 섹션은 7개: Board Connection, Camera Connecton, Internet Connection, Service Check, Sensor Connection, Sensor Signal Reception, Camera Parameter. 약 13초.
- 카메라: cam_f, cam_fl, cam_fr, cam_fd, cam_bl, cam_br, **cam_fu, cam_cc** (depth 카메라 없음).
- Service Check 줄 끝에 `[QC 예외]`가 붙을 수 있다(qc가 일부러 멈춘 서비스). 상태가 달라도 통과로 본다.
- QC 예외 서비스의 기준은 Confluence "QC 도구(로봇 상태 점검)와 웹 QC 화면 — 기능 사양서"(AUT 2960162824) 표 8-1이다: R3 perception-2d(qc가 직접 멈춤)·magnetometer-calibration(동작 중 켜졌다 꺼짐)·cpu-checker(부팅 직후에만 실행), R2 magnetometer-calibration·cpu-checker.
- 실제 기체의 qc는 사양서보다 예전 버전이라 R2는 꼬리표를 전혀 안 붙이고, R3도 cpu-checker에는 안 붙였다. 그래서 매번 불합격으로 나왔다(기체 3대). `config/models.yaml`의 `qc_exempt_services`에 표 8-1을 그대로 두고, 상태가 달라도 통과 + "QC 예외"로 표시한다(사용자 결정, 2026-12-11). R2에서 perception-2d가 꺼져 있으면 실제 이상이다.
- **qc를 마지막 항목에서 닫으면 `autonomy-perception-2d`가 꺼진 채 남는다**(사전 점검 때 실제로 그렇게 됨). 사양서 REQ-QC-02상 qc는 SIGINT·SIGTERM·SIGQUIT를 받으면 두 서비스를 다시 켜지만, 채널을 닫는 것(SIGHUP)은 해당하지 않는다. 그래서 평소 켜져 있어야 하는 perception-2d는 앱이 점검 시작 때와 qc 뒤에 꺼져 있으면 켠다(QC-manager는 평소 꺼져 있어야 하므로 두지 않는다).

## 로봇 ROS 버전

`/opt/ros/galactic/bin/ros2` 경로가 찍혀 있다. R2는 **ROS 2 Galactic**이다 (지침서의 Humble은 틀림).
