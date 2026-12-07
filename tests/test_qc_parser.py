import json
import os
import subprocess
from pathlib import Path

from app.qc_parser import parse_qc_output

FAKE_QC = Path(__file__).resolve().parent / "fakes" / "rosbin" / "qc"


def run_fake_qc(tmp_path, **scenario) -> list[str]:
    sc = {
        "password": "x", "pi_password": None, "qc_prompt_boards": [], "qc_password_retries": 3,
        "qc_failures": [], "qc_blocks_after_output": False,
    }
    sc.update(scenario)
    (tmp_path / "scenario.json").write_text(json.dumps(sc))
    out = subprocess.run(
        [str(FAKE_QC)], capture_output=True, text=True, timeout=10,
        env={**os.environ, "FAKE_ROBOT_DIR": str(tmp_path)},
    )
    return out.stdout.splitlines()


def test_normal_output_passes(tmp_path):
    summary = parse_qc_output(run_fake_qc(tmp_path))
    titles = [s.title for s in summary.sections]
    assert titles[0] == "Board Connection Check"
    assert "Service Check" in titles
    assert titles[-1] == "Camera Parameter Check"
    assert len(titles) == 11
    assert summary.ok
    # 정상상태와 현재상태가 둘 다 inactive면 통과
    svc = next(s for s in summary.sections if s.title == "Service Check")
    assert any("inactive / 현재상태 inactive" in i.detail and i.ok for i in svc.items)
    # 잡음 줄은 항목이 아니다
    assert not any("found device-manager" in i.label for i in svc.items)
    # 릴리즈 버전은 판정 없음
    rel = next(s for s in summary.sections if s.title == "Release Version Check")
    assert rel.items[0].ok is None


def test_failures_detected(tmp_path):
    summary = parse_qc_output(run_fake_qc(
        tmp_path, qc_failures=["cam_fl", "autonomy-planning-devel.service", "ros_interface_board"],
    ))
    assert not summary.ok
    failed = {(title, item.label) for title, item in summary.failed_items}
    assert ("Camera Connecton Check", "linkpi2 : cam_fl") in failed
    assert ("Service Check", "linkxavier : autonomy-planning-devel.service") in failed
    assert ("ROS Interface Board Check", "ROS Interface Board Check") in failed
    assert len(failed) == 3


def test_empty_output_is_not_ok():
    assert not parse_qc_output([]).ok
