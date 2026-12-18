"""사전 점검 스크립트가 가짜 로봇에서 끝까지 도는지 (실제 로봇에 쓰기 전 확인용)."""

import pytest

from scripts import robot_probe
from tests.fakes.scenario import Scenario
from tests.fakes.server import FakeEnv
from tests.test_inspection import BASTION_PW, BASTION_USER, PRIMARY

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def test_probe_runs_read_only(tmp_path, monkeypatch, capsys):
    async with FakeEnv(tmp_path / "fake", BASTION_USER, BASTION_PW) as env:
        robot = await env.add_robot("10.0.0.1", "linkxavier", Scenario(password=PRIMARY))
        (robot.media_dir / "old_bag").mkdir()
        for key, value in {
            "BASTION_HOST": "127.0.0.1", "BASTION_PORT": str(env.bastion.port),
            "BASTION_USER": BASTION_USER, "BASTION_PASSWORD": BASTION_PW,
            "ROBOT_PASSWORD_PRIMARY": PRIMARY, "DATA_DIR": str(tmp_path / "data"),
        }.items():
            monkeypatch.setenv(key, value)
        from app.core.settings import get_settings
        get_settings.cache_clear()
        await robot_probe.probe("R2", "10.0.0.1", run_qc=True, bandwidth=False)

    out = capsys.readouterr().out
    assert "[접속] bastion → 로봇 SSH 성공" in out
    assert "SFTP 성공. /media/link 항목 1개" in out
    assert "camera_params.yaml" in out and "끝까지 받음: True" in out
    # 로봇을 바꾸는 명령은 보내지 않는다
    sent = "\n".join(robot.commands)
    for forbidden in ("systemctl stop", "systemctl start", "bag record", "rm -rf"):
        assert forbidden not in sent
    assert robot.logger_state() == "running"
    saved = list((tmp_path / "data" / "probe").glob("R2_10.0.0.1_*.txt"))
    assert saved and PRIMARY not in saved[0].read_text()
