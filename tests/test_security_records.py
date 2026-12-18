"""9단계: 실행 기록, 속도 제한, 동시 점검 제한, 보안 헤더, 보관 기간."""

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta

import httpx
import pytest

from app.core.audit import AuditLog
from app.inspection.flow import RunStatus
from app.inspection.manager import InspectionManager, ServerBusy
from app.main import create_app
from app.core.security import RateLimiter
from tests.fakes.scenario import Scenario
from tests.fakes.server import FakeEnv
from tests.test_inspection import BASTION_PW, BASTION_USER, FALLBACK, PRIMARY, build_manager

pytestmark = pytest.mark.anyio
SAME_ORIGIN = {"origin": "http://testserver"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def env(tmp_path):
    async with FakeEnv(tmp_path / "fake", BASTION_USER, BASTION_PW) as env:
        yield env


def client_for(app, base="http://testserver"):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base)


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


async def test_audit_not_exposed_on_web(env, tmp_path):
    app = create_app(build_manager(env, tmp_path))
    async with client_for(app) as c:
        for path in ("/audit", "/audit.db", "/data/audit.db", "/static/../../data/audit.db"):
            assert (await c.get(path)).status_code == 404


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
    assert limiter.allow("b")  # IP별로 따로 센다
    now[0] = 61
    assert limiter.allow("a")


async def test_start_rate_limited(env, tmp_path):
    manager = build_manager(env, tmp_path, start_rate_limit=2)
    manager.settings.robot_list_path.write_text("serial,ip,model\nT10-9-9-9,10.9.9.9,R2\n", encoding="utf-8")
    app = create_app(manager)
    async with client_for(app) as c:
        codes = []
        for _ in range(3):
            r = await c.post("/runs", data={"serial": "T10-9-9-9"}, headers=SAME_ORIGIN)
            codes.append(r.status_code)
            if r.status_code == 303:
                await manager.wait(r.headers["location"].rsplit("/", 1)[1])
        assert codes == [303, 303, 429]
        assert "요청이 너무 많습니다" in r.text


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


# ── 보안 헤더·오류 화면 ─────────────────────────────────────


async def test_security_headers(env, tmp_path):
    viewer = tmp_path / "viewer"
    viewer.mkdir()
    (viewer / "index.html").write_text("<html></html>")
    app = create_app(build_manager(env, tmp_path, viewer_dir=viewer))
    async with client_for(app) as c:
        page = await c.get("/")
        csp = page.headers["content-security-policy"]
        assert "script-src 'self';" in csp and "unsafe" not in csp
        assert "frame-ancestors 'none'" in csp
        assert page.headers["x-frame-options"] == "DENY"
        assert page.headers["x-content-type-options"] == "nosniff"
        assert page.headers["referrer-policy"] == "same-origin"
        assert "strict-transport-security" not in page.headers  # HTTP에는 붙이지 않는다

        v = await c.get("/viewer/")
        assert "'unsafe-eval'" in v.headers["content-security-policy"]
        assert "connect-src 'self' blob: data:" in v.headers["content-security-policy"]
    async with client_for(app, "https://testserver") as c:
        assert "max-age=" in (await c.get("/")).headers["strict-transport-security"]


async def test_unexpected_error_hides_details(env, tmp_path):
    manager = build_manager(env, tmp_path)
    app = create_app(manager)

    def boom(run_id):
        raise RuntimeError("secret internal detail /srv/app")

    manager.get = boom
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://testserver",
    ) as c:
        r = await c.get("/runs/x")
    assert r.status_code == 500
    assert "secret internal detail" not in r.text and "Traceback" not in r.text
    assert "뉴빌리티 담당자" in r.text


async def test_docs_off_in_production(env, tmp_path):
    app = create_app(build_manager(env, tmp_path, app_env="production"))
    async with client_for(app) as c:
        assert (await c.get("/docs")).status_code == 404
        assert (await c.get("/openapi.json")).status_code == 404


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
    assert again.viewer_files == run.viewer_files and again.thumbnails == run.thumbnails
    app = create_app(restarted)
    async with client_for(app) as c:
        assert "점검 완료" in (await c.get(f"/runs/{run.id}")).text
        assert (await c.get(f"/runs/{run.id}/report.pdf")).status_code == 200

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
