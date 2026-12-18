"""SSH 계층 테스트 (5단계). 가짜 bastion·로봇(tests/fakes)으로 실제 SSH 통신을 한다."""

import asyncio
import re

import pytest

from app.robot import ssh
from app.core.models_config import get_models_config
from app.core.settings import Settings
from app.robot.ssh import (
    BastionAuthError,
    CommandTimeout,
    ConnectionLostError,
    HostKeyChanged,
    PromptError,
    RobotAuthError,
    RobotSession,
    RobotUnreachable,
)
from tests.fakes.scenario import Scenario
from tests.fakes.server import FakeEnv

pytestmark = pytest.mark.anyio

BASTION_USER, BASTION_PW = "test-bastion-user", "test-bastion-pw"
PRIMARY, FALLBACK = "test-robot-pw-1", "test-robot-pw-2"
IP = "10.0.0.1"
QC_DONE = re.compile(r"camera_params\.yaml\s*:")


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def env(tmp_path):
    async with FakeEnv(tmp_path / "fake", BASTION_USER, BASTION_PW) as env:
        yield env


@pytest.fixture
def r2():
    return get_models_config().models["R2"]


def make_settings(env, tmp_path, **overrides) -> Settings:
    values = dict(
        bastion_host="127.0.0.1", bastion_port=env.bastion.port,
        bastion_user=BASTION_USER, bastion_password=BASTION_PW,
        robot_password_primary=PRIMARY, robot_password_fallback=FALLBACK,
        data_dir=tmp_path / "data",
    )
    values.update(overrides)
    return Settings(**values)


# ── 접속과 비밀번호 후보 ─────────────────────────────────────


async def test_primary_password(env, tmp_path, r2):
    robot = await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY))
    async with await RobotSession.open(make_settings(env, tmp_path), r2, IP) as s:
        result = await s.run("echo __ok__")
    assert result.exit_status == 0
    assert "__ok__" in result.output
    assert robot.auth_attempts == [True]


async def test_fallback_password_only_after_auth_failure(env, tmp_path, r2):
    robot = await env.add_robot(IP, "linkxavier", Scenario(password=FALLBACK))
    async with await RobotSession.open(make_settings(env, tmp_path), r2, IP) as s:
        assert "__ok__" in (await s.run("echo __ok__")).output
    assert robot.auth_attempts == [False, True]


async def test_all_candidates_fail(env, tmp_path, r2):
    robot = await env.add_robot(IP, "linkxavier", Scenario(password="something-else"))
    with pytest.raises(RobotAuthError):
        await RobotSession.open(make_settings(env, tmp_path), r2, IP)
    assert robot.auth_attempts == [False, False]


async def test_r3_uses_its_own_account(env, tmp_path):
    r3 = get_models_config().models["R3"]
    await env.add_robot(IP, "linkorinagx", Scenario(password=PRIMARY))
    async with await RobotSession.open(make_settings(env, tmp_path), r3, IP) as s:
        assert "__ok__" in (await s.run("echo __ok__")).output


async def test_unreachable_robot_not_retried(env, tmp_path, r2):
    with pytest.raises(RobotUnreachable):
        await RobotSession.open(make_settings(env, tmp_path), r2, "10.9.9.9")
    assert env.bastion.tunnel_requests == ["10.9.9.9"]


async def test_timeout_not_retried(env, tmp_path, r2, monkeypatch):
    monkeypatch.setattr(ssh, "CONNECT_TIMEOUT", 1)
    env.bastion.blackholes.add("10.0.0.9")
    with pytest.raises(RobotUnreachable):
        await RobotSession.open(make_settings(env, tmp_path), r2, "10.0.0.9")
    assert env.bastion.tunnel_requests == ["10.0.0.9"]


async def test_wrong_bastion_password(env, tmp_path, r2):
    await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY))
    with pytest.raises(BastionAuthError):
        await RobotSession.open(make_settings(env, tmp_path, bastion_password="nope"), r2, IP)


# ── 호스트 키 ─────────────────────────────────────────────


async def test_host_key_recorded_then_change_rejected(tmp_path, r2):
    data_dir = tmp_path / "data"
    async with FakeEnv(tmp_path / "a", BASTION_USER, BASTION_PW) as env:
        await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY))
        settings = make_settings(env, tmp_path, data_dir=data_dir)
        async with await RobotSession.open(settings, r2, IP):
            pass
        # 같은 키로 다시 붙으면 문제없다
        async with await RobotSession.open(settings, r2, IP):
            pass
    assert f"{IP}:22" in (data_dir / "known_hosts.json").read_text()

    # 같은 IP에 키가 다른 로봇 (재설치 또는 중간자)
    async with FakeEnv(tmp_path / "b", BASTION_USER, BASTION_PW) as env2:
        await env2.add_robot(IP, "linkxavier", Scenario(password=PRIMARY))
        with pytest.raises(HostKeyChanged):
            await RobotSession.open(make_settings(env2, tmp_path, data_dir=data_dir), r2, IP)


# ── 명령 실행과 프롬프트 ─────────────────────────────────────


async def test_sudo_prompt_uses_session_password(env, tmp_path, r2):
    robot = await env.add_robot(IP, "linkxavier", Scenario(password=FALLBACK))
    lines = []
    async with await RobotSession.open(make_settings(env, tmp_path), r2, IP) as s:
        result = await s.run("sudo systemctl stop autonomy-data-logger.service", on_line=lines.append)
    assert result.exit_status == 0
    assert robot.logger_state() == "dead"
    # 비밀번호 프롬프트 줄은 보여주지 않는다
    assert not any("password" in line for line in lines + result.lines)


async def test_sudo_rejected_raises(env, tmp_path, r2):
    await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY, sudo_password="other"))
    async with await RobotSession.open(make_settings(env, tmp_path), r2, IP) as s:
        with pytest.raises(PromptError):
            await s.run("sudo systemctl stop autonomy-data-logger.service", idle_timeout=5)


async def test_nonzero_exit_is_returned_not_raised(env, tmp_path, r2):
    await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY))
    async with await RobotSession.open(make_settings(env, tmp_path), r2, IP) as s:
        result = await s.run("echo boom; exit 3")
    assert result.exit_status == 3
    assert "boom" in result.output


@pytest.mark.parametrize("prompt_newline", [True, False])
async def test_qc_pi_password_falls_back_and_stops_at_last_section(env, tmp_path, r2, prompt_newline):
    # 메인보드는 기본 비밀번호, pi는 예비 비밀번호인 기체.
    # 실제 R2 qc는 프롬프트 뒤에 줄바꿈을 붙인다(True). 줄바꿈 없는 프롬프트도 계속 지원한다(False)
    await env.add_robot(IP, "linkxavier", Scenario(
        password=PRIMARY, pi_password=FALLBACK, qc_prompt_newline=prompt_newline))
    async with await RobotSession.open(make_settings(env, tmp_path), r2, IP) as s:
        result = await s.run("bash -ic 'qc'", stop_when=QC_DONE, idle_timeout=10)
        assert not any("Enter password" in line for line in result.lines)
        # 세션은 계속 쓸 수 있다
        assert "__ok__" in (await s.run("echo __ok__")).output
    assert result.stopped_early
    connections = [line for line in result.lines if line.startswith("[Connection]")]
    assert len(connections) == 4
    assert all("True" in line for line in connections)


async def test_qc_pi_password_all_wrong_marks_false(env, tmp_path, r2):
    await env.add_robot(
        IP, "linkxavier",
        Scenario(password=PRIMARY, pi_password="unknown", qc_prompt_boards=["linkpi1"]),
    )
    async with await RobotSession.open(make_settings(env, tmp_path), r2, IP) as s:
        result = await s.run("bash -ic 'qc'", stop_when=QC_DONE, idle_timeout=10)
    line = next(l for l in result.lines if l.startswith("[Connection] linkpi1"))
    assert "False" in line


async def test_lines_with_passwords_not_shown(env, tmp_path, r2):
    await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY))
    lines = []
    async with await RobotSession.open(make_settings(env, tmp_path), r2, IP) as s:
        result = await s.run(
            f"echo before; echo a{PRIMARY}b; echo {FALLBACK}; echo {BASTION_PW}; echo after",
            on_line=lines.append,
        )
    assert result.lines == ["before", "after"]
    assert lines == ["before", "after"]


async def test_idle_timeout(env, tmp_path, r2):
    await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY, hang_on="sleepy"))
    async with await RobotSession.open(make_settings(env, tmp_path), r2, IP) as s:
        with pytest.raises(CommandTimeout):
            await s.run("echo sleepy", idle_timeout=1)


async def test_total_timeout(env, tmp_path, r2):
    await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY))
    async with await RobotSession.open(make_settings(env, tmp_path), r2, IP) as s:
        with pytest.raises(CommandTimeout):
            await s.run("while true; do echo tick; sleep 0.2; done", total_timeout=1)


async def test_connection_lost(env, tmp_path, r2):
    await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY, disconnect_on="bag record"))
    async with await RobotSession.open(make_settings(env, tmp_path), r2, IP) as s:
        with pytest.raises(ConnectionLostError):
            await s.run("bash -ic 'timeout --signal=INT 5 ros2 bag record -o /media/link/x /combine_msg'")


async def test_cancel_closes_command(env, tmp_path, r2):
    await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY))
    async with await RobotSession.open(make_settings(env, tmp_path), r2, IP) as s:
        task = asyncio.create_task(s.run("sleep 30"))
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # 취소 뒤에도 같은 세션으로 정리 명령을 보낼 수 있어야 한다 (CLAUDE.md 5.2 정리 단계)
        assert "__ok__" in (await s.run("echo __ok__")).output


async def test_download_bag(env, tmp_path, r2):
    await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY))
    async with await RobotSession.open(make_settings(env, tmp_path), r2, IP) as s:
        await s.run(
            "bash -ic 'timeout --signal=INT 1 ros2 bag record -o /media/link/cali_x /combine_msg'"
        )
        dest = tmp_path / "downloads" / "cali_x"
        await s.download("/media/link/cali_x", dest)
    assert (dest / "cali_x_0.db3").exists()
    assert (dest / "fake_metadata.json").exists()
