"""실제 로봇 사전 점검 (읽기 전용). docs/OPEN_QUESTIONS.md B항목에 답하기 위한 도구.

로봇을 바꾸는 명령(로거 정지, 녹화, 삭제, sudo)은 실행하지 않는다. 웹 서버와 같은 SSH 계층
(app/robot/ssh.py)과 .env를 쓰므로, 이 스크립트가 되면 웹 점검의 접속 부분도 된다.

    .venv/bin/python -m scripts.robot_probe --model R2 --ip 10.x.x.x
    .venv/bin/python -m scripts.robot_probe --model R3 --ip 10.x.x.x --no-qc --no-bandwidth

결과는 화면과 data/probe/<기종>_<IP>_<시각>.txt 에 남긴다. 비밀번호가 섞인 줄은 SSH 계층이 버린다.
"""

import argparse
import asyncio
import re
import shlex
import sys
import time
from datetime import datetime

from app.core.models_config import get_models_config
from app.core.settings import get_settings
from app.robot.ssh import RobotSession, SSHLayerError
from app.core.validation import validate_robot_ip


def q(value: str) -> str:
    return shlex.quote(value)


def ic(inner: str) -> str:
    return f"bash -ic {q(inner)}"


class _Skip(Exception):
    pass


# bashrc·ros2가 매번 찍는 잡음 줄
_NOISE = re.compile(r"no job control|cannot set terminal|local_setup\.bash|DeprecationWarning|from pkg_resources")


async def probe(model_code: str, ip: str, run_qc: bool, bandwidth: bool, only: str | None = None) -> int:
    settings = get_settings()
    model = get_models_config().models[model_code]
    ip = validate_robot_ip(ip)
    out_dir = settings.data_dir / "probe"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{model_code}_{ip}_{datetime.now().strftime('%Y%m%d-%H%M%S')}.txt"
    lines: list[str] = []

    def log(text: str = "") -> None:
        print(text, flush=True)
        lines.append(text)

    log(f"# 사전 점검: {model_code} ({model.ssh_user}) @ {ip}  {datetime.now().isoformat(timespec='seconds')}")
    try:
        session = await RobotSession.open(settings, model, ip)
    except SSHLayerError as exc:
        log(f"[접속 실패] {type(exc).__name__}: {exc.user_message}")
        out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return 1
    log("[접속] bastion → 로봇 SSH 성공")

    checks: list[tuple[str, str, float]] = [
        ("B4 qc 명령 정체", ic(f"type {q(model.qc_command)}"), 30),
        ("B12 ROS 배포판", ic("echo ROS_DISTRO=$ROS_DISTRO"), 30),
        ("B2 bag 경로", f"ls -ld {q(model.bag_base)}; df -h {q(model.bag_base)}", 30),
        ("B3 로거 서비스", f"systemctl list-units --all --no-pager | grep -i logger; "
                         f"systemctl is-active {q(model.data_logger_service)}", 30),
        ("B11 MCAP 플러그인", ic("ros2 pkg list | grep -i mcap || echo '(없음)'"), 60),
        ("B13 SFTP 서버", "ls -l /usr/lib/openssh/sftp-server 2>&1; grep -i '^ *subsystem' /etc/ssh/sshd_config", 30),
        ("B9 카메라·depth 토픽", ic("ros2 topic list | grep -E 'cam_|depth|combine'"), 60),
        ("sudo 비밀번호 필요 여부 (실행하지 않고 확인만)", "sudo -n true 2>&1 && echo NOPASSWD || echo 비밀번호_필요", 30),
    ]
    for topic in model.calib_topics:
        checks.append((f"B8 {topic} 타입·publisher", ic(f"ros2 topic info {q(topic)} -v | head -12"), 60))
    if bandwidth:
        # 파이프로 받으면 ros2(파이썬)가 출력을 버퍼에 쥐고 있다가 끝날 때 깨진다 → PTY로 바로 받는다
        bw_topics = [(f"{cam.label} {t}", t) for cam, t in zip(model.cameras, model.camera_topics())]
        bw_topics += [(t, t) for t in model.calib_topics]
        for label, topic in bw_topics:
            checks.append((f"B10 대역폭 {label}",
                           ic(f"PYTHONUNBUFFERED=1 timeout -s INT 8 ros2 topic bw {q(topic)}"), 30))

    if only == "qc":
        checks = []
    elif only == "bandwidth":
        checks = [c for c in checks if c[0].startswith("B10")]

    failures = 0
    for title, command, idle in checks:
        log()
        log(f"## {title}")
        try:
            result = await session.run(command, idle_timeout=idle, total_timeout=idle + 30)
            shown = [l for l in result.lines if l.strip() and not _NOISE.search(l)]
            if title.startswith("B10"):  # 대역폭은 마지막 측정값만
                shown = [l for l in shown if "B/s" in l or "Mean" in l or "mean" in l][-2:] or shown[-3:]
            for line in shown:
                log(f"    {line}")
            log(f"    (종료코드 {result.exit_status})")
        except SSHLayerError as exc:
            failures += 1
            log(f"    [실패] {type(exc).__name__}: {exc.user_message}")

    log()
    log("## B13 SFTP 실제 접속")
    try:
        if only:
            raise _Skip
        async with session._robot.start_sftp_client() as sftp:  # noqa: SLF001 (진단용)
            names = [n for n in await sftp.listdir(model.bag_base) if n not in (".", "..")]
            log(f"    SFTP 성공. {model.bag_base} 항목 {len(names)}개")
    except _Skip:
        log("    (건너뜀)")
    except Exception as exc:  # 진단 도구라 무엇이든 기록
        failures += 1
        log(f"    [실패] {type(exc).__name__}: {exc}")

    if run_qc and only in (None, "qc"):
        log()
        log("## B6·B7 qc (화면 없이, 마지막 항목에서 닫음, 최대 3분). 주의: qc 별칭은 system-monitor 서비스를 시작한다")
        started = time.monotonic()

        def qc_line(line: str) -> None:
            log(f"    [{time.monotonic() - started:5.1f}s] {line}")

        try:
            result = await session.run(
                ic(model.qc_command), on_line=qc_line, idle_timeout=90, total_timeout=180,
                stop_when=re.compile(model.qc_end_pattern),
            )
            log(f"    (끝까지 받음: {result.stopped_early}, 종료코드 {result.exit_status})")
        except SSHLayerError as exc:
            failures += 1
            log(f"    [실패] {type(exc).__name__}: {exc.user_message} (위 줄들은 실패 전까지 받은 출력)")

    await session.close()
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n결과 저장: {out_path}")
    return 1 if failures else 0


def main() -> None:
    parser = argparse.ArgumentParser(description="실제 로봇 읽기 전용 사전 점검")
    parser.add_argument("--model", required=True, choices=list(get_models_config().models))
    parser.add_argument("--ip", required=True)
    parser.add_argument("--no-qc", action="store_true", help="qc 실행을 건너뛴다")
    parser.add_argument("--no-bandwidth", action="store_true", help="토픽 대역폭 측정을 건너뛴다")
    parser.add_argument("--only", choices=["qc", "bandwidth"], help="이 항목만 다시 잰다")
    args = parser.parse_args()
    sys.exit(asyncio.run(probe(args.model, args.ip, not args.no_qc, not args.no_bandwidth, args.only)))


if __name__ == "__main__":
    main()
