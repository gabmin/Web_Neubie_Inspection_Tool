"""가짜 로봇의 상황 설정. 테스트마다 바꿔서 실패 상황을 만든다 (CLAUDE.md 9장)."""

from dataclasses import asdict, dataclass, field


@dataclass
class Scenario:
    # 이 로봇의 메인보드 로그인·sudo 비밀번호 (테스트용 가짜 값)
    password: str
    # sudo 비밀번호. None이면 password와 같다 (다른 경우는 실제로는 없지만 거부 처리 테스트용)
    sudo_password: str | None = None
    # qc 안의 pi1/2/3 비밀번호. None이면 password와 같다
    pi_password: str | None = None
    # 토픽별 publisher 수. 없는 토픽은 1
    publishers: dict[str, int] = field(default_factory=dict)
    # 녹화 1초당 토픽별 메시지 수. 0으로 두면 그 토픽은 녹화 결과 0개
    msgs_per_sec: dict[str, int] = field(default_factory=dict)
    default_msgs_per_sec: int = 10
    # 로거 재시작(systemctl start)이 실패하는지
    logger_start_fails: bool = False
    # qc 비밀번호 프롬프트를 띄울 보드 (실제 동작은 미확인, OPEN_QUESTIONS B6)
    qc_prompt_boards: list[str] = field(
        default_factory=lambda: ["linkxavier", "linkpi1", "linkpi2", "linkpi3"]
    )
    # 실제 R2의 qc는 "Enter password of <보드> :" 뒤에 줄바꿈을 붙여 출력한다 (2026-12-09 실제 로봇 확인)
    qc_prompt_newline: bool = True
    # qc가 같은 보드 비밀번호를 몇 번까지 묻는지 (미확인, 가정값)
    qc_password_retries: int = 3
    # qc에서 False로 찍을 항목 (예: "cam_fl", "imu"). 서비스명이면 현재상태가 달라진다
    qc_failures: list[str] = field(default_factory=list)
    # qc가 실행된 뒤 사라지는 토픽 (실제 R3: qc가 autonomy-perception-2d를 멈추면 축소본 카메라 영상이 사라진다)
    qc_removes_topics: list[str] = field(default_factory=list)
    # True면 실제 qc처럼 출력 뒤에 끝나지 않고 기다린다 (Qc_visualizer 창). False면 바로 종료
    qc_blocks_after_output: bool = True
    # 명령에 이 문자열이 들어 있으면 disconnect_after_sec 뒤 SSH 연결을 끊는다
    disconnect_on: str | None = None
    disconnect_after_sec: float = 0.5
    # 명령에 이 문자열이 들어 있으면 아무 출력 없이 멈춘다 (타임아웃 상황)
    hang_on: str | None = None

    def to_json_dict(self) -> dict:
        return asdict(self)
