"""가짜 bastion·로봇 환경 자체가 실제 로봇처럼 동작하는지 확인한다 (4단계).

운영용 SSH 계층(5단계)이 아니라 asyncssh를 직접 써서 확인한다.
"""

import asyncio
import re

import asyncssh
import pytest

from tests.fakes.scenario import Scenario
from tests.fakes.server import FakeEnv

pytestmark = pytest.mark.anyio

BASTION_USER, BASTION_PW = "test-bastion-user", "test-bastion-pw"
PRIMARY, FALLBACK = "test-robot-pw-1", "test-robot-pw-2"
IP = "10.0.0.1"
USER = "linkxavier"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def env(tmp_path):
    async with FakeEnv(tmp_path, BASTION_USER, BASTION_PW) as env:
        yield env


async def connect_bastion(env, password=BASTION_PW):
    return await asyncssh.connect(
        "127.0.0.1", env.bastion.port, username=BASTION_USER, password=password,
        known_hosts=None,
    )


async def connect_robot(bastion, ip=IP, user=USER, password=PRIMARY):
    return await asyncssh.connect(
        ip, 22, tunnel=bastion, username=user, password=password, known_hosts=None,
    )


async def read_until(stream, pattern, timeout=5.0) -> str:
    buf = ""
    regex = re.compile(pattern)

    async def _read():
        nonlocal buf
        while not regex.search(buf):
            chunk = await stream.read(4096)
            if not chunk:
                raise EOFError(buf)
            buf += chunk
        return buf

    return await asyncio.wait_for(_read(), timeout)


async def test_echo_through_bastion(env):
    await env.add_robot(IP, USER, Scenario(password=PRIMARY))
    async with await connect_bastion(env) as bastion, await connect_robot(bastion) as robot:
        result = await robot.run("echo __ok__", check=True)
    assert result.stdout.strip() == "__ok__"


async def test_wrong_bastion_password_rejected(env):
    with pytest.raises(asyncssh.PermissionDenied):
        await connect_bastion(env, password="wrong")


async def test_fallback_password_robot(env):
    await env.add_robot(IP, USER, Scenario(password=FALLBACK))
    async with await connect_bastion(env) as bastion:
        with pytest.raises(asyncssh.PermissionDenied):
            await connect_robot(bastion, password=PRIMARY)
        async with await connect_robot(bastion, password=FALLBACK) as robot:
            assert (await robot.run("echo ok")).exit_status == 0


async def test_wrong_account_rejected(env):
    # R3 계정으로 R2 로봇에 붙으면 인증 실패
    await env.add_robot(IP, USER, Scenario(password=PRIMARY))
    async with await connect_bastion(env) as bastion:
        with pytest.raises(asyncssh.PermissionDenied):
            await connect_robot(bastion, user="linkorinagx")


async def test_unknown_robot_ip_refused(env):
    async with await connect_bastion(env) as bastion:
        with pytest.raises(asyncssh.ChannelOpenError):
            await connect_robot(bastion, ip="10.9.9.9")


async def test_ros2_only_visible_with_bashrc(env):
    await env.add_robot(IP, USER, Scenario(password=PRIMARY, publishers={"/combine_msg": 0}))
    async with await connect_bastion(env) as bastion, await connect_robot(bastion) as robot:
        plain = await robot.run("ros2 topic info /combine_msg -v")
        with_rc = await robot.run("bash -ic 'ros2 topic info /combine_msg -v'")
    assert plain.exit_status != 0
    assert "Publisher count: 0" in with_rc.stdout


async def test_sudo_prompt_and_logger_stop_start(env):
    robot_state = await env.add_robot(IP, USER, Scenario(password=PRIMARY))
    async with await connect_bastion(env) as bastion, await connect_robot(bastion) as robot:
        proc = await robot.create_process(
            "sudo systemctl stop autonomy-data-logger.service", term_type="xterm", encoding="utf-8",
        )
        await read_until(proc.stdout, r"\[sudo\] password for linkxavier:")
        proc.stdin.write(PRIMARY + "\n")
        await asyncio.wait_for(proc.wait(), 5)
        assert proc.exit_status == 0
        assert robot_state.logger_state() == "dead"

        status = await robot.run(
            f"echo {PRIMARY} | sudo systemctl status autonomy-data-logger.service"
        )
        assert "Active: inactive (dead)" in status.stdout


async def test_sudo_does_not_echo_password(env):
    await env.add_robot(IP, USER, Scenario(password=PRIMARY))
    async with await connect_bastion(env) as bastion, await connect_robot(bastion) as robot:
        proc = await robot.create_process(
            "sudo systemctl start autonomy-data-logger.service", term_type="xterm", encoding="utf-8",
        )
        await read_until(proc.stdout, r"password for")
        proc.stdin.write(PRIMARY + "\n")
        rest = await asyncio.wait_for(proc.stdout.read(), 5)
    assert PRIMARY not in rest


async def test_logger_start_failure(env):
    robot_state = await env.add_robot(IP, USER, Scenario(password=PRIMARY, logger_start_fails=True))
    async with await connect_bastion(env) as bastion, await connect_robot(bastion) as robot:
        result = await robot.run(f"echo {PRIMARY} | sudo systemctl start autonomy-data-logger.service")
    assert result.exit_status == 1
    assert robot_state.logger_state() == "failed"


async def test_record_with_sigint_then_bag_info(env):
    robot_state = await env.add_robot(
        IP, USER, Scenario(password=PRIMARY, msgs_per_sec={"/combine_msg": 0}),
    )
    path = "/media/link/cali_test"
    async with await connect_bastion(env) as bastion, await connect_robot(bastion) as robot:
        rec = await robot.run(
            f"bash -ic 'timeout --signal=INT 1 ros2 bag record -o {path} "
            f"/combine_ground_msg /combine_msg'",
            term_type="xterm",
        )
        info = await robot.run(f"bash -ic 'ros2 bag info {path}'")
        again = await robot.run(f"bash -ic 'ros2 bag record -o {path} /combine_msg'")
    assert rec.exit_status == 124  # timeout이 SIGINT로 끝낸 경우
    assert (robot_state.media_dir / "cali_test" / "cali_test_0.db3").exists()
    counts = dict(re.findall(r"Topic:\s*(\S+)\s*\|.*?Count:\s*(\d+)", info.stdout))
    assert int(counts["/combine_ground_msg"]) > 0
    assert counts["/combine_msg"] == "0"
    # 같은 폴더가 이미 있으면 실제 ros2처럼 실패
    assert again.exit_status != 0


async def test_qc_prompts_output_and_blocks(env):
    await env.add_robot(
        IP, USER, Scenario(password=PRIMARY, pi_password=FALLBACK, qc_failures=["cam_fl"]),
    )
    async with await connect_bastion(env) as bastion, await connect_robot(bastion) as robot:
        proc = await robot.create_process("bash -ic 'qc'", term_type="xterm", encoding="utf-8")
        out = ""
        for board in ("linkpi2", "linkpi1", "linkpi3", "linkxavier"):
            out += await read_until(proc.stdout, rf"Enter password of {board} :")
            proc.stdin.write((PRIMARY if board == "linkxavier" else FALLBACK) + "\n")
        out += await read_until(proc.stdout, r"camera_params\.yaml : .*True")
        # 실제 qc처럼 출력 뒤에 끝나지 않는다
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(proc.wait(), 1.0)
        proc.close()
    assert "\x1b[31mFalse" in out.split("cam_fl")[1].splitlines()[0]
    assert "[Connection] linkpi1 : \x1b[34mTrue" in out


async def test_qc_wrong_pi_password_retries_then_false(env):
    await env.add_robot(
        IP, USER,
        Scenario(password=PRIMARY, pi_password=FALLBACK, qc_prompt_boards=["linkpi2"],
                 qc_password_retries=2, qc_blocks_after_output=False),
    )
    async with await connect_bastion(env) as bastion, await connect_robot(bastion) as robot:
        proc = await robot.create_process("bash -ic 'qc'", term_type="xterm", encoding="utf-8")
        for _ in range(2):
            await read_until(proc.stdout, r"Enter password of linkpi2 :")
            proc.stdin.write("wrong\n")
        rest = await asyncio.wait_for(proc.stdout.read(), 5)
    assert "[Connection] linkpi2 : \x1b[31mFalse" in rest


async def test_disconnect_during_record(env):
    await env.add_robot(IP, USER, Scenario(password=PRIMARY, disconnect_on="bag record"))
    async with await connect_bastion(env) as bastion:
        robot = await connect_robot(bastion)
        # asyncssh는 연결이 끊겨도 예외 없이 exit_status=None으로 돌려준다.
        # SSH 계층(5단계)은 이것을 "연결 끊김"으로 판정해야 한다.
        result = await asyncio.wait_for(
            robot.run("bash -ic 'timeout --signal=INT 5 ros2 bag record -o /media/link/x /combine_msg'"),
            5,
        )
        assert result.exit_status is None
        with pytest.raises((asyncssh.Error, OSError)):
            await robot.run("echo after")
        robot.close()


async def test_hang_scenario_times_out(env):
    await env.add_robot(IP, USER, Scenario(password=PRIMARY, hang_on="systemctl status"))
    async with await connect_bastion(env) as bastion, await connect_robot(bastion) as robot:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(robot.run("sudo systemctl status x"), 1.0)
