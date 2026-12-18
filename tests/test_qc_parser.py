import json
import os
import subprocess
from pathlib import Path

from app.inspection.qc_parser import parse_qc_output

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


def test_r3_service_exemption():
    """실제 R3 출력(2026-12-09): qc가 일부러 멈춘 서비스는 [QC 예외]로 표시되고 통과로 본다."""
    bar = "=" * 47
    lines = [
        bar, "Service Check", bar,
        "linkorinagx : autonomy-sensor-fusion-navigation-cpu-checker.service  [정상상태] \x1b[34mactive\x1b[0m  [현재상태] \x1b[31minactive\x1b[0m",
        "linkorinagx : autonomy-perception-2d.service  [정상상태] active  [현재상태] inactive  [QC 예외]",
        "linkorinagx : autonomy-tof-driver.service  [정상상태] active  [현재상태] active",
    ]
    sec = parse_qc_output(lines).sections[0]
    assert [i.ok for i in sec.items] == [False, True, True]
    assert sec.items[1].detail.endswith("[QC 예외]")


def test_configured_exemption_for_r2():
    """R2 qc는 [QC 예외]를 붙이지 않는다 → config/models.yaml의 qc_exempt_services로 같은 판정을 한다."""
    from app.core.models_config import get_models_config

    bar = "=" * 47
    lines = [
        bar, "Service Check", bar,
        "linkxavier : autonomy-sensor-fusion-navigation-magnetometer-calibration.service  [정상상태] inactive  [현재상태] active",
        "linkxavier : autonomy-sensor-fusion-navigation-cpu-checker.service  [정상상태] active  [현재상태] inactive",
        "linkxavier : autonomy-perception-2d.service  [정상상태] active  [현재상태] inactive",
    ]
    r2 = get_models_config().models["R2"]
    sec = parse_qc_output(lines, r2.qc_exempt_services).sections[0]
    assert [i.ok for i in sec.items] == [True, True, False]  # R2에서 perception-2d가 꺼진 건 실제 이상
    assert sec.items[0].detail.endswith("[QC 예외]") and sec.items[1].detail.endswith("[QC 예외]")
    r3 = get_models_config().models["R3"]
    assert "autonomy-perception-2d.service" in r3.qc_exempt_services
    assert [i.ok for i in parse_qc_output(lines).sections[0].items] == [False, False, False]


def test_empty_section_is_failure():
    """실제 R3(2026-12-11): 머리글만 있고 결과가 없는 절이 통과로 판정됐다."""
    bar = "=" * 47
    lines = [
        bar, "Board Connection Check . .", bar,
        bar, "Sensor Connection Check . .", bar,
        "imu : True",
    ]
    summary = parse_qc_output(lines)
    assert not summary.ok
    assert [(t, i.label) for t, i in summary.failed_items] == [("Board Connection Check", "결과 없음")]
