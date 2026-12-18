import subprocess

import pytest

from app.robot import commands
from app.core.models_config import get_models_config
from app.core.validation import InputError, validate_robot_ip


@pytest.fixture
def r2():
    return get_models_config().models["R2"]


@pytest.mark.parametrize("ip", ["192.168.0.10", "10.0.0.1", " 172.16.5.4 "])
def test_valid_ip(ip):
    assert validate_robot_ip(ip) == ip.strip()


@pytest.mark.parametrize("ip", [
    "", "1.2.3", "1.2.3.4.5", "256.1.1.1", "01.2.3.4", "1.2.3.4; rm -rf /", "$(id)", "a.b.c.d",
    "127.0.0.1", "0.0.0.0", "1.2.3.4\n5", "１.２.３.４",
])
def test_invalid_ip(ip):
    with pytest.raises(InputError):
        validate_robot_ip(ip)


def test_bag_path_must_be_under_bag_base(r2):
    assert commands.remote_bag_path(r2, "cali_20261207-101500") == "/media/link/cali_20261207-101500"
    for bad in ["../etc", "a b", "x;y", "", "a/b"]:
        with pytest.raises(ValueError):
            commands.remote_bag_path(r2, bad)
    with pytest.raises(ValueError):
        commands.delete_bags(r2, ["/media/link"])
    with pytest.raises(ValueError):
        commands.delete_bags(r2, ["/etc/passwd"])


def test_record_command_parses_in_bash(r2):
    cmd = commands.record(r2, "/media/link/cali_x", r2.calib_topics, 30)
    # bash 문법 검사만 (실행하지 않음)
    assert subprocess.run(["bash", "-n", "-c", cmd]).returncode == 0
    assert cmd.startswith("bash -ic ")
    assert "--signal=INT 30" in cmd
