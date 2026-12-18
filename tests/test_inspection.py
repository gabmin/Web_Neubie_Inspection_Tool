"""자동 점검 흐름 테스트 (6단계, CLAUDE.md 9장 시나리오).

핵심: 어느 단계에서 실패하거나 중지해도 bag 삭제와 로거 재시작이 실행되는지.
"""

import asyncio
import json

import pytest

from app.inspection.flow import RunStatus, StepStatus, Timings
from app.inspection.manager import InspectionManager, RobotBusy
from app.core.models_config import ModelsConfig, get_models_config
from app.core.settings import Settings
from app.core.validation import InputError
from tests.fakes.scenario import Scenario
from tests.fakes.server import FakeEnv

pytestmark = pytest.mark.anyio

BASTION_USER, BASTION_PW = "test-bastion-user", "test-bastion-pw"
PRIMARY, FALLBACK = "test-robot-pw-1", "test-robot-pw-2"
IP = "10.0.0.1"
FAST = Timings(
    connect_check_idle=5, qc_idle=5, qc_total=15, logger_idle=5, publishers_idle=5,
    record_margin=5, bag_info_idle=5, delete_idle=5,
    cleanup_reconnect_attempts=2, cleanup_reconnect_delay=0.2, service_start_wait=0.1,
)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def env(tmp_path):
    async with FakeEnv(tmp_path / "fake", BASTION_USER, BASTION_PW) as env:
        yield env


def build_manager(env, tmp_path, calib_seconds=1, viewer_dir=None, **settings_overrides) -> InspectionManager:
    settings = Settings(
        **settings_overrides,
        viewer_dir=viewer_dir or tmp_path / "no-viewer",
        bastion_host="127.0.0.1", bastion_port=env.bastion.port,
        bastion_user=BASTION_USER, bastion_password=BASTION_PW,
        robot_password_primary=PRIMARY, robot_password_fallback=FALLBACK,
        data_dir=tmp_path / "data",
    )
    if "robot_list_path" not in settings_overrides:  # 개발자 PC의 config/robots.csv를 쓰지 않는다
        settings = settings.model_copy(update={"robot_list_path": tmp_path / "robots.csv"})
    # 테스트에서는 녹화 시간을 줄인다
    base = get_models_config()
    models = {
        code: m.model_copy(update={"calib_record_seconds": calib_seconds, "camera_record_seconds": 1})
        for code, m in base.models.items()
    }
    return InspectionManager(settings, ModelsConfig(models=models), timings=FAST)


@pytest.fixture
def manager(env, tmp_path):
    return build_manager(env, tmp_path)


async def run_check(manager, model="R2", ip=IP):
    run = manager.start(model, ip, "203.0.113.5")
    return await asyncio.wait_for(manager.wait(run.id), 60)


def statuses(run) -> dict[str, str]:
    return {s.key: s.status.value for s in run.steps}


def assert_cleaned_up(run, robot):
    """정리 단계가 실행돼서 로봇이 원래 상태로 돌아왔는지."""
    assert run.step("bag_delete").status == StepStatus.DONE
    assert run.step("logger_start").status == StepStatus.DONE
    assert run.logger_status == "running"
    assert not run.logger_warning
    assert robot.logger_state() == "running"
    assert list(robot.media_dir.iterdir()) == []


# ── 정상 흐름 ─────────────────────────────────────────────


async def test_normal_flow(env, manager, tmp_path):
    robot = await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY))
    run = await run_check(manager)

    assert run.status == RunStatus.DONE, run.error
    assert all(v == "done" for v in statuses(run).values()), statuses(run)
    assert run.qc_summary["ok"] is True
    assert all(c > 0 for c in run.calib_counts.values())
    assert len(run.camera_counts) == 8 and all(c > 0 for c in run.camera_counts.values())
    assert_cleaned_up(run, robot)

    # 서버에 bag 두 개와 결과 파일이 저장된다
    run_dir = tmp_path / "data" / "runs" / run.id
    stamp = run.stamp
    assert (run_dir / f"cali_10-0-0-1_{stamp}" / f"cali_{stamp}_0.db3").exists()
    assert (run_dir / f"cam_10-0-0-1_{stamp}" / f"cam_{stamp}_0.db3").exists()
    # 브라우저 뷰어용 MCAP도 만들어진다
    assert set(run.viewer_files) == {"calib", "camera"}
    assert (run_dir / run.viewer_files["calib"]["file"]).exists()
    assert run.viewer_files["calib"]["end"].endswith("Z")
    saved = json.loads((run_dir / "result.json").read_text())
    assert saved["status"] == "done"
    assert "worker_name" not in saved

    # QC는 마지막 섹션에서 바로 닫혔다 (끝나지 않는 qc를 기다리지 않음)
    assert run.step("qc").message == "QC 통과"


async def test_fallback_password_robot_and_r3(env, manager):
    robot = await env.add_robot(IP, "linkorinagx", Scenario(password=FALLBACK))
    run = await run_check(manager, model="R3")
    assert run.status == RunStatus.DONE, run.error
    assert_cleaned_up(run, robot)


async def test_qc_fail_is_not_flow_failure(env, manager):
    robot = await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY, qc_failures=["imu"]))
    run = await run_check(manager)
    assert run.status == RunStatus.DONE
    assert run.qc_summary["ok"] is False
    assert "불합격" in run.step("qc").message
    assert_cleaned_up(run, robot)


# ── 실패 시나리오: 모두 정리가 실행돼야 한다 ──────────────────


async def test_publisher_zero_skips_record_and_cleans_up(env, manager):
    robot = await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY, publishers={"/combine_msg": 0}))
    run = await run_check(manager)
    assert run.status == RunStatus.FAILED
    assert "토픽 데이터가 나오지 않습니다" in run.error
    assert run.step("publishers").status == StepStatus.FAILED
    assert run.step("record").status == StepStatus.SKIPPED
    assert not any("bag record" in c and "cali_" in c for c in robot.commands)
    assert_cleaned_up(run, robot)


async def test_zero_messages_is_failure(env, manager):
    robot = await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY, msgs_per_sec={"/combine_msg": 0}))
    run = await run_check(manager)
    assert run.status == RunStatus.FAILED
    assert run.step("verify").status == StepStatus.FAILED
    assert run.calib_counts["/combine_msg"] == 0
    assert run.step("download").status == StepStatus.SKIPPED
    assert_cleaned_up(run, robot)


async def test_camera_without_video_is_flagged_not_failed(env, manager):
    robot = await env.add_robot(
        IP, "linkxavier", Scenario(password=PRIMARY, msgs_per_sec={"/cam_fl/image/reduced/compressed": 0}),
    )
    run = await run_check(manager)
    assert run.status == RunStatus.DONE
    assert run.camera_counts["front_l"] == 0
    assert "영상 없음: 전방 좌 (FL)" in run.step("camera").message
    assert_cleaned_up(run, robot)


async def test_disconnect_during_record_reconnects_for_cleanup(env, manager):
    robot = await env.add_robot(
        IP, "linkxavier", Scenario(password=PRIMARY, disconnect_on="cali_", disconnect_after_sec=0.3),
    )
    run = await run_check(manager)
    assert run.status == RunStatus.FAILED
    assert run.step("record").status == StepStatus.FAILED
    assert "연결이 끊겼습니다" in run.error
    assert_cleaned_up(run, robot)


async def test_logger_restart_failure_warns(env, manager):
    robot = await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY, logger_start_fails=True))
    run = await run_check(manager)
    assert run.status == RunStatus.FAILED
    assert run.logger_status == "failed"
    assert run.logger_warning
    assert run.step("logger_start").status == StepStatus.FAILED
    assert "데이터 로거가 다시 켜지지 않았습니다" in run.error
    # bag 삭제는 됐다
    assert run.step("bag_delete").status == StepStatus.DONE


async def test_logger_stop_failure_still_restarts(env, manager):
    # sudo가 비밀번호를 거부 → 로거 정지 실패. 그래도 정리(재시작 시도)는 한다
    robot = await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY, sudo_password="other"))
    run = await run_check(manager)
    assert run.status == RunStatus.FAILED
    assert run.step("logger_stop").status == StepStatus.FAILED
    assert run.step("bag_delete").status == StepStatus.DONE
    assert run.step("logger_start").status != StepStatus.PENDING
    assert run.logger_warning  # 재시작도 sudo 때문에 확인 못 함 → 경고


async def test_qc_timeout_continues_to_record(env, manager):
    robot = await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY, hang_on="bash -ic qc"))
    run = await run_check(manager)
    assert run.step("qc").status == StepStatus.FAILED
    assert run.step("record").status == StepStatus.DONE
    assert run.status == RunStatus.DONE
    assert_cleaned_up(run, robot)


async def test_unreachable_robot_needs_no_cleanup(env, manager):
    run = await run_check(manager, ip="10.9.9.9")
    assert run.status == RunStatus.FAILED
    assert "로봇에 연결할 수 없습니다" in run.error
    assert run.step("bag_delete").status == StepStatus.SKIPPED
    assert run.step("logger_start").status == StepStatus.SKIPPED
    assert not run.logger_warning


async def test_wrong_passwords(env, manager):
    await env.add_robot(IP, "linkxavier", Scenario(password="something-else"))
    run = await run_check(manager)
    assert run.status == RunStatus.FAILED
    assert "로봇 비밀번호 인증에 실패" in run.error


# ── 중지 ─────────────────────────────────────────────────


@pytest.mark.parametrize("stop_in", ["record", "qc"])
async def test_stop_cleans_up(env, tmp_path, stop_in):
    # 녹화를 길게 해서 그 사이에 중지한다
    manager = build_manager(env, tmp_path, calib_seconds=20)
    scenario = Scenario(password=PRIMARY, qc_blocks_after_output=True)
    if stop_in == "qc":
        scenario.hang_on = "bash -ic qc"
    robot = await env.add_robot(IP, "linkxavier", scenario)
    run = manager.start("R2", IP, "203.0.113.5")
    for _ in range(200):
        if run.step(stop_in).status == StepStatus.RUNNING:
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.3)
    assert manager.stop(run.id)
    run = await asyncio.wait_for(manager.wait(run.id), 30)

    assert run.status == RunStatus.CANCELLED
    assert run.step(stop_in).status == StepStatus.FAILED
    if stop_in == "record":
        assert_cleaned_up(run, robot)
    else:
        # 로거를 건드리기 전이라 정리할 것이 없다
        assert run.step("logger_stop").status == StepStatus.SKIPPED
        assert robot.logger_state() == "running"


# ── 동시 실행·입력 ───────────────────────────────────────────


async def test_same_ip_locked(env, manager):
    await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY))
    run = manager.start("R2", IP, "203.0.113.5")
    with pytest.raises(RobotBusy):
        manager.start("R2", IP, "203.0.113.6")
    await manager.wait(run.id)
    # 끝나면 다시 시작할 수 있다
    run2 = manager.start("R2", IP, "203.0.113.6")
    await manager.wait(run2.id)


@pytest.mark.parametrize("model, ip", [("R9", IP), ("R2", "10.0.0.1; reboot"), ("R2", "$(reboot)")])
async def test_bad_input_rejected(manager, model, ip):
    with pytest.raises(InputError):
        manager.start(model, ip, "203.0.113.5")


# ── 비밀번호가 어디에도 남지 않는지 ─────────────────────────


async def test_no_password_anywhere(env, manager, tmp_path):
    await env.add_robot(IP, "linkxavier", Scenario(password=FALLBACK, pi_password=PRIMARY))
    run = await run_check(manager)
    dumped = json.dumps(run.to_dict(), ensure_ascii=False)
    files = "".join(
        p.read_text(errors="ignore") for p in (tmp_path / "data").rglob("*") if p.is_file()
    )
    for secret in (PRIMARY, FALLBACK, BASTION_PW):
        assert secret not in dumped
        assert secret not in files
    log = "\n".join(run.log)
    assert "[sudo] password" not in log and "Enter password" not in log
    assert "기본" not in dumped and "예비" not in dumped


async def test_status_stays_running_until_cleanup_done(env, manager):
    """실제 R2에서 발견: 정리(bag 삭제·로거 재시작) 도중에 화면이 '점검 완료'로 넘어가면 안 된다."""
    robot = await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY))
    run = manager.start("R2", IP, "203.0.113.5")
    seen_during_cleanup = []
    while run.status == RunStatus.RUNNING:
        if run.step("bag_delete").status != StepStatus.PENDING or run.step("logger_start").status != StepStatus.PENDING:
            seen_during_cleanup.append((run.step("logger_start").status, run.status))
        await asyncio.sleep(0.005)
    await manager.wait(run.id)
    # 정리 중에 본 상태는 모두 '진행 중'이었다
    assert seen_during_cleanup and all(status == RunStatus.RUNNING for _, status in seen_during_cleanup)
    assert run.status == RunStatus.DONE
    assert run.step("logger_start").status == StepStatus.DONE
    assert robot.logger_state() == "running"


async def test_camera_recorded_before_qc(env, manager):
    """실제 R3: qc가 autonomy-perception-2d를 멈추면 축소본 카메라 토픽이 사라진다 → 카메라를 qc보다 먼저 찍는다."""
    reduced = [t for t in manager.models_config.models["R3"].camera_topics() if "reduced" in t]
    robot = await env.add_robot(IP, "linkorinagx", Scenario(password=PRIMARY, qc_removes_topics=reduced))
    run = await run_check(manager, model="R3")
    assert run.status == RunStatus.DONE, run.error
    assert all(c > 0 for c in run.camera_counts.values()), run.camera_counts
    keys = [s.key for s in run.steps]
    assert keys.index("camera") < keys.index("qc") < keys.index("logger_stop")
    sent = "\n".join(robot.commands)
    assert sent.index("cam_") < sent.index("bash -ic qc")
    assert_cleaned_up(run, robot)


async def test_camera_failure_does_not_stop_check(env, manager):
    robot = await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY, hang_on="image/reduced"))
    run = await run_check(manager)
    assert run.step("camera").status == StepStatus.FAILED
    assert run.step("qc").status == StepStatus.DONE
    assert run.step("record").status == StepStatus.DONE
    assert "camera" not in run.viewer_files
    assert_cleaned_up(run, robot)


async def test_disconnect_during_camera_stops_and_cleans_up(env, manager):
    robot = await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY, disconnect_on="image/reduced", disconnect_after_sec=0.3))
    run = await run_check(manager)
    assert run.status == RunStatus.FAILED
    assert run.step("camera").status == StepStatus.FAILED
    assert run.step("qc").status == StepStatus.SKIPPED
    assert run.step("bag_delete").status == StepStatus.DONE
    assert list(robot.media_dir.iterdir()) == []


async def test_r3_perception_2d_started_after_qc(env, manager):
    """R3 qc는 perception-2d·QC-manager를 멈춘다. 평소 켜져 있어야 하는 perception-2d만 qc 뒤에 켠다
    (QC-manager는 평소 꺼져 있어야 하므로 그대로 둔다. 사용자 결정 2026-12-11)."""
    reduced = [t for t in manager.models_config.models["R3"].camera_topics() if "reduced" in t]
    robot = await env.add_robot(IP, "linkorinagx", Scenario(password=PRIMARY, qc_removes_topics=reduced))
    run = await run_check(manager, model="R3")
    assert run.status == RunStatus.DONE, run.error
    assert robot.service_state("autonomy-perception-2d.service") == "active"
    assert robot.service_state("autonomy-QC-manager.service") == "inactive"
    cmds = robot.commands
    qc_i = next(i for i, c in enumerate(cmds) if c.startswith("bash -ic qc"))
    starts = [i for i, c in enumerate(cmds) if c.startswith("sudo systemctl start autonomy-perception-2d")]
    stop_i = next(i for i, c in enumerate(cmds) if "systemctl stop" in c)
    assert len(starts) == 1 and qc_i < starts[0] < stop_i  # 시작 때는 켜져 있었으므로 qc 뒤에만 켠다
    assert not any("QC-manager" in c for c in cmds if c.startswith("sudo systemctl start"))
    assert_cleaned_up(run, robot)


async def test_r3_perception_2d_off_before_check_is_started_before_camera(env, manager):
    """실제 R3(2026-12-11): 앞서 터미널에서 돌린 qc가 perception-2d를 꺼 둔 채 남겨 카메라 5대가 '영상 없음'."""
    reduced = [t for t in manager.models_config.models["R3"].camera_topics() if "reduced" in t]
    robot = await env.add_robot(IP, "linkorinagx", Scenario(password=PRIMARY, qc_removes_topics=reduced))
    (robot.root / "services.json").write_text('{"autonomy-perception-2d.service": "inactive"}')
    run = await run_check(manager, model="R3")
    assert run.status == RunStatus.DONE, run.error
    assert all(c > 0 for c in run.camera_counts.values()), run.camera_counts
    cmds = robot.commands
    first_start = next(i for i, c in enumerate(cmds) if c.startswith("sudo systemctl start autonomy-perception-2d"))
    cam_i = next(i for i, c in enumerate(cmds) if "cam_" in c and "record" in c)
    assert first_start < cam_i
    assert robot.service_state("autonomy-perception-2d.service") == "active"
    assert_cleaned_up(run, robot)


async def test_r3_services_restored_when_stopped_during_qc(env, manager):
    reduced = [t for t in manager.models_config.models["R3"].camera_topics() if "reduced" in t]
    robot = await env.add_robot(IP, "linkorinagx", Scenario(
        password=PRIMARY, qc_removes_topics=reduced, hang_on="bash -ic qc"))
    run = manager.start("R3", IP, "203.0.113.5")
    for _ in range(400):
        if run.step("qc").status == StepStatus.RUNNING:
            break
        await asyncio.sleep(0.05)
    # 멈춘 qc가 이미 perception-2d를 꺼 둔 상태를 만든다
    (robot.root / "services.json").write_text('{"autonomy-perception-2d.service": "inactive"}')
    manager.stop(run.id)
    await asyncio.wait_for(manager.wait(run.id), 60)
    assert run.status == RunStatus.CANCELLED
    assert robot.service_state("autonomy-perception-2d.service") == "active"
    assert_cleaned_up(run, robot)


async def test_r2_does_not_touch_qc_services(env, manager):
    robot = await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY))
    run = await run_check(manager)
    assert run.status == RunStatus.DONE, run.error
    assert "autonomy-perception-2d" not in "\n".join(robot.commands)
