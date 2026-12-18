"""실행 기록, 속도 제한, 동시 점검 제한, 보관 기간, 서버 시작·종료."""

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta

import pytest
from pydantic import SecretStr

from app.core.audit import AuditLog
from app.inspection.flow import RunStatus
from app.inspection.manager import InspectionManager, ServerBusy
from app.core.settings import get_settings
from app.main import ServiceConfigError, build_service, serve
from app.relay.ratelimit import RateLimiter
from tests.fakes.scenario import Scenario
from tests.fakes.server import FakeEnv
from tests.test_inspection import BASTION_PW, BASTION_USER, FALLBACK, PRIMARY, assert_cleaned_up, build_manager

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def env(tmp_path):
    async with FakeEnv(tmp_path / "fake", BASTION_USER, BASTION_PW) as env:
        yield env


# ── 실행 기록 ─────────────────────────────────────────────


async def test_audit_records_run_without_secrets(env, tmp_path):
    await env.add_robot("10.0.0.1", "linkxavier", Scenario(password=FALLBACK, qc_failures=["imu"]))
    manager = build_manager(env, tmp_path)
    run = manager.start("R2", "10.0.0.1", "203.0.113.5")
    rows = manager.audit.recent()
    assert rows[0]["status"] == "running"  # 시작하자마자 남는다
    await asyncio.wait_for(manager.wait(run.id), 60)

    row = manager.audit.recent()[0]
    assert row["id"] == run.id
    assert row["client_ip"] == "203.0.113.5"
    assert row["model"] == "R2" and row["robot_ip"] == "10.0.0.1"
    assert row["status"] == "done"
    assert row["logger_status"] == "running" and row["logger_warning"] == 0
    assert row["qc_ok"] == 0
    assert "imu" in row["qc_failed_items"]
    assert len(json.loads(row["steps"])) == 10
    dump = (tmp_path / "data" / "audit.db").read_bytes()
    for secret in (PRIMARY, FALLBACK, BASTION_PW):
        assert secret.encode() not in dump


def test_audit_cli_output(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    from app.core.settings import get_settings
    get_settings.cache_clear()
    log = AuditLog(tmp_path / "audit.db")
    with sqlite3.connect(tmp_path / "audit.db") as conn:
        conn.execute(
            "INSERT INTO runs (id, created_at, client_ip, model, robot_ip, status, logger_warning) "
            "VALUES ('x', '2026-12-07T10:00:00+09:00', '1.2.3.4', 'R2', '10.0.0.1', 'failed', 1)"
        )
    assert log.recent()[0]["id"] == "x"
    import sys
    monkeypatch.setattr(sys, "argv", ["audit"])
    from app.core.audit import _main
    _main()
    assert "[로거 경고]" in capsys.readouterr().out


# ── 속도 제한·동시 점검 제한 ─────────────────────────────────


def test_rate_limiter_window():
    now = [0.0]
    limiter = RateLimiter(2, 60, clock=lambda: now[0])
    assert limiter.allow("a") and limiter.allow("a")
    assert not limiter.allow("a")
    assert limiter.allow("b")  # 계정별로 따로 센다
    now[0] = 61
    assert limiter.allow("a")


async def test_max_concurrent_runs(env, tmp_path):
    await env.add_robot("10.0.0.1", "linkxavier", Scenario(password=PRIMARY))
    await env.add_robot("10.0.0.2", "linkxavier", Scenario(password=PRIMARY))
    manager = build_manager(env, tmp_path, calib_seconds=5, max_concurrent_runs=1)
    first = manager.start("R2", "10.0.0.1", "203.0.113.5")
    with pytest.raises(ServerBusy):
        manager.start("R2", "10.0.0.2", "203.0.113.5")
    manager.stop(first.id)
    await asyncio.wait_for(manager.wait(first.id), 30)
    second = manager.start("R2", "10.0.0.2", "203.0.113.5")
    await asyncio.wait_for(manager.wait(second.id), 60)


# ── 보관 기간·재시작 ─────────────────────────────────────────


async def test_retention_and_restart(env, tmp_path):
    await env.add_robot("10.0.0.1", "linkxavier", Scenario(password=PRIMARY))
    manager = build_manager(env, tmp_path, retention_hours=24)
    run = await asyncio.wait_for(manager.wait(manager.start("R2", "10.0.0.1", "1.2.3.4").id), 60)
    run_dir = tmp_path / "data" / "runs" / run.id

    # 서버를 다시 켜도 보관 기간 안의 결과는 다시 보인다
    restarted = InspectionManager(manager.settings, manager.models_config)
    again = restarted.get(run.id)
    assert again is not None
    assert again.status == RunStatus.DONE and again.qc_summary == run.qc_summary
    assert again.thumbnails == run.thumbnails and again.calview == run.calview

    # 보관 기간 전에는 지우지 않는다
    assert restarted.cleanup_expired(datetime.now().astimezone() + timedelta(hours=23)) == []
    assert run_dir.exists()
    # 지나면 파일과 화면에서 지운다. 실행 기록은 남는다
    assert restarted.cleanup_expired(datetime.now().astimezone() + timedelta(hours=25)) == [run.id]
    assert not run_dir.exists()
    assert restarted.get(run.id) is None
    assert restarted.audit.recent()[0]["id"] == run.id


async def test_running_run_never_expires(env, tmp_path):
    await env.add_robot("10.0.0.1", "linkxavier", Scenario(password=PRIMARY))
    manager = build_manager(env, tmp_path, calib_seconds=5)
    run = manager.start("R2", "10.0.0.1", "1.2.3.4")
    await asyncio.sleep(0.5)
    assert manager.cleanup_expired(datetime.now().astimezone() + timedelta(days=30)) == []
    manager.stop(run.id)
    await asyncio.wait_for(manager.wait(run.id), 30)


# ── 서버 시작·종료 (app/main.py) ─────────────────────────────


def test_secrets_not_in_settings_repr():
    text = repr(get_settings())
    assert "test-bastion-pw" not in text


async def test_service_needs_front_settings(env, tmp_path):
    manager = build_manager(env, tmp_path)  # 앞단 연동 설정 없음
    with pytest.raises(ServiceConfigError, match="FRONT_API_URL"):
        build_service(manager.settings, manager.models_config, manager)


async def test_service_stop_finishes_running_inspection(env, tmp_path):
    """끌 때 새 요청은 더 가져오지 않고, 진행 중인 점검은 정리 단계까지 끝낸다."""
    robot = await env.add_robot("10.0.0.1", "linkxavier", Scenario(password=PRIMARY))
    manager = build_manager(
        env, tmp_path, calib_seconds=5, front_api_url="https://front.invalid/exec",
        front_api_token=SecretStr("t" * 40), job_signing_key=SecretStr("k" * 40), front_poll_sec=3600,
    )
    manager, robots, relay = build_service(manager.settings, manager.models_config, manager)
    polls = []

    async def fake_poll():
        polls.append(1)
        return False
    relay.poll_once = fake_poll
    stop = asyncio.Event()
    service = asyncio.create_task(serve(manager, robots, relay, stop, status_interval=0.1))
    await asyncio.sleep(0.2)
    run = manager.start("R2", "10.0.0.1", "front:a@neubility.co.kr")
    for _ in range(200):  # 녹화 단계까지 기다린 뒤 끈다
        if run.step("record").status.value == "running":
            break
        await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(service, 60)
    assert polls  # 켜져 있는 동안은 앞단에 물었다
    assert run.status != RunStatus.RUNNING
    assert_cleaned_up(run, robot)
    # 이 PC의 상태 아이콘이 읽는 파일: 정상 종료 표시, 오늘 점검, 비밀 정보·로봇 IP 없음
    text = (manager.settings.data_dir / "status.json").read_text(encoding="utf-8")
    data = json.loads(text)
    assert data["stopped_at"] and data["runs"][0]["requested_by"] == "a@neubility.co.kr"
    assert data["robot_list"]["count"] == 0
    for secret in ("10.0.0.1", PRIMARY, FALLBACK, BASTION_PW, "t" * 40, "k" * 40):
        assert secret not in text
