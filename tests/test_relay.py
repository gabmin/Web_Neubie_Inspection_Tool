"""앞단 연동 테스트 (app/relay).

- 요청 검사: 서명·유효 시간·재사용·도메인·형식이 하나라도 틀리면 실행하지 않는다.
- 가짜 앞단(FakeFront) + 가짜 bastion·로봇으로: 요청 → 점검 → 진행 상황 → 결과·PDF 올리기, 앞단 [중지], 거절.
"""

import asyncio
import base64
import gzip
import json
import secrets
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fpdf import FPDF
from pydantic import SecretStr

from app.core.audit import AuditLog
from app.inspection.flow import RunStatus
from app.relay.jobs import JobRejected, SeenJobs, sign, verify_job
from app.relay.worker import RelayWorker
from app.results.report import build_report
from app.robot.robot_list import NOT_REGISTERED, RobotDirectory
from tests.fakes.scenario import Scenario
from tests.test_inspection import FAST, IP, PRIMARY, assert_cleaned_up, build_manager  # noqa: F401
from tests.test_inspection import anyio_backend, env  # noqa: F401  (pytest 픽스처)

KEY = SecretStr("k" * 40)
DOMAIN = "neubility.co.kr"
SERIAL = "N0000001"


def make_job(key=KEY, serial=SERIAL, email="worker@neubility.co.kr", role="staff", created=None, **override):
    created = created or datetime.now(timezone.utc)
    created_at = created.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    job = {"id": secrets.token_urlsafe(18), "serial": serial, "email": email, "role": role,
           "created_at": created_at}
    job["sig"] = sign(key, job["id"], serial, email, role, created_at)
    job.update(override)
    return job


@pytest.fixture
def seen(tmp_path):
    return SeenJobs(tmp_path / "seen.json", keep_sec=86400)


def verify(job, seen, **kw):
    return verify_job(job, KEY, DOMAIN, 600, seen, **kw)


# ── 요청 검사 ────────────────────────────────────────────────


def test_valid_job_accepted(seen):
    job = verify(make_job(), seen)
    assert job.serial == SERIAL and job.role == "staff"


@pytest.mark.parametrize("field,value", [
    ("serial", "N0000002"),               # 시트에서 시리얼을 바꿈
    ("email", "other@neubility.co.kr"),   # 요청한 사람을 바꿈
    ("role", "vd"),                       # 역할을 바꿈
    ("created_at", "2099-01-01T00:00:00.000Z"),
])
def test_tampered_field_rejected(seen, field, value):
    job = make_job()
    job[field] = value
    with pytest.raises(JobRejected) as exc:
        verify(job, seen)
    assert exc.value.reason == "bad signature"


def test_wrong_key_rejected(seen):
    with pytest.raises(JobRejected, match="bad signature"):
        verify(make_job(key=SecretStr("x" * 40)), seen)


@pytest.mark.parametrize("sig", ["", "abc", "Z" * 64, "A" * 64])
def test_malformed_signature_rejected(seen, sig):
    with pytest.raises(JobRejected):
        verify(make_job(sig=sig), seen)


def test_replay_rejected(seen):
    job = make_job()
    verify(job, seen)
    with pytest.raises(JobRejected, match="replayed"):
        verify(job, seen)
    # 서버를 다시 켜도 기억한다
    reloaded = SeenJobs(seen.path, keep_sec=86400)
    with pytest.raises(JobRejected, match="replayed"):
        verify(job, reloaded)


def test_expired_and_future_rejected(seen):
    old = make_job(created=datetime.now(timezone.utc) - timedelta(seconds=601))
    with pytest.raises(JobRejected, match="expired"):
        verify(old, seen)
    future = make_job(created=datetime.now(timezone.utc) + timedelta(minutes=5))
    with pytest.raises(JobRejected, match="future"):
        verify(future, seen)


@pytest.mark.parametrize("email", [
    "someone@gmail.com", "a@evilneubility.co.kr", "a@neubility.co.kr.evil.com", "a@sub.neubility.co.kr",
    "A@NEUBILITY.CO.KR", "no-at-sign",
])
def test_email_domain_rejected(seen, email):
    with pytest.raises(JobRejected, match="email"):
        verify(make_job(email=email), seen)


@pytest.mark.parametrize("role", ["admin", "", "STAFF"])
def test_unknown_role_rejected(seen, role):
    with pytest.raises(JobRejected):
        verify(make_job(role=role), seen)


@pytest.mark.parametrize("serial", ["n0000001", "N000;rm -rf", "N 0001", "$(id)"])
def test_bad_serial_rejected(seen, serial):
    with pytest.raises(JobRejected):
        verify(make_job(serial=serial), seen)


@pytest.mark.parametrize("raw", [None, [], "job", {}, {"id": "x" * 20}])
def test_garbage_rejected(seen, raw):
    with pytest.raises(JobRejected):
        verify(raw, seen)


# ── 가짜 앞단 + 가짜 로봇 ────────────────────────────────────


class FakeFront:
    """worker_api 흉내. 대기열, 받은 진행 상황, 끝 보고를 기록한다."""

    def __init__(self):
        self.queue: list[dict] = []
        self.updates: list[tuple[str, dict]] = []
        self.finished: dict[str, dict] = {}
        self.stop_ids: set[str] = set()
        self.claims = 0

    async def call(self, action, **payload):
        if action == "claim":
            self.claims += 1
            return {"job": self.queue.pop(0) if self.queue else None}
        if action == "update":
            self.updates.append((payload["job_id"], payload["progress"]))
            return {"stop": payload["job_id"] in self.stop_ids}
        if action == "finish":
            self.finished[payload["job_id"]] = payload
            return {}
        raise AssertionError(action)


def build_worker(env, tmp_path, front, calib_seconds=1, max_concurrent_runs=5):
    manager = build_manager(env, tmp_path, calib_seconds=calib_seconds, max_concurrent_runs=max_concurrent_runs)
    settings = manager.settings.model_copy(update={
        "front_api_url": "https://example.invalid/exec", "front_api_token": SecretStr("t" * 40),
        "job_signing_key": KEY,
    })
    (tmp_path / "robots.csv").write_text(f"serial,ip,model\n{SERIAL},{IP},R2\n", encoding="utf-8")
    robots = RobotDirectory(tmp_path / "robots.csv", tmp_path / "data" / "robots.json")
    worker = RelayWorker(settings, manager, robots, manager.models_config, client=front,
                         progress_interval=0.05, finish_retry_delay=0.05)
    return worker, manager


async def run_job(worker, front, job, timeout=60):
    front.queue.append(job)
    assert await worker.poll_once()
    await asyncio.wait_for(asyncio.gather(*worker._handlers), timeout)
    return front.finished[job["id"]]




@pytest.mark.anyio
async def test_job_runs_and_reports(env, tmp_path):
    front = FakeFront()
    worker, manager = build_worker(env, tmp_path, front)
    robot = await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY))
    job = make_job()

    done = await run_job(worker, front, job)

    assert done["status"] == "done"
    result = done["result"]
    assert result["serial"] == SERIAL and result["qc_summary"]["ok"] is True
    # 앞단에는 작업자가 볼 내용만 간다
    for hidden in ("robot_ip", "client_ip", "qc_lines", "log", "viewer_files", "thumbnails", "camera_counts"):
        assert hidden not in result
    assert IP not in str(result)
    assert len(result["cameras"]) == 8 and all(c["count"] > 0 for c in result["cameras"])
    pdf = base64.b64decode(done["pdf_base64"])
    assert pdf.startswith(b"%PDF") and done["pdf_name"].endswith(".pdf")
    # 앞단용 PDF에는 로봇 IP가 없다: 파일 이름은 시리얼, 본문 글자에도 IP 없음
    assert IP not in done["pdf_name"] and SERIAL in done["pdf_name"]
    run = next(iter(manager.runs.values()))
    written = []
    real_cell, real_multi = FPDF.cell, FPDF.multi_cell
    def spy_cell(self, *a, **k):
        written.append(str(k.get("text", a[2] if len(a) > 2 else "")))
        return real_cell(self, *a, **k)
    def spy_multi(self, *a, **k):
        written.append(str(k.get("text", a[2] if len(a) > 2 else "")))
        return real_multi(self, *a, **k)
    with patch.object(FPDF, "cell", spy_cell), patch.object(FPDF, "multi_cell", spy_multi):
        build_report(run, manager.models_config.models[run.model_code], manager.runs_dir / run.id, False)
        no_ip = "\n".join(written)
        written.clear()
        build_report(run, manager.models_config.models[run.model_code], manager.runs_dir / run.id)
        with_ip = "\n".join(written)
    assert SERIAL in no_ip and IP not in no_ip
    assert IP in with_ip  # 사내 웹 PDF는 그대로
    # 캘리 확인 3D 데이터: gzip JSON, 로봇 IP·경로 없음
    calview = gzip.decompress(base64.b64decode(done["calview_base64"]))
    doc = json.loads(calview)
    assert [layer["topic"] for layer in doc["layers"]] == ["/combine_ground_msg", "/combine_msg"]
    assert IP.encode() not in calview and b"/media" not in calview
    assert result["calview_label"].startswith(SERIAL) and IP not in result["calview_label"]
    # 진행 상황이 올라갔고, 로봇은 원래대로 정리됐다
    assert front.updates and all(job_id == job["id"] for job_id, _ in front.updates)
    run = next(iter(manager.runs.values()))
    assert_cleaned_up(run, robot)
    # 실행 기록에 요청한 계정이 남는다
    record = AuditLog(manager.settings.data_dir / "audit.db").recent(1)[0]
    assert record["client_ip"] == "front:worker@neubility.co.kr"


@pytest.mark.anyio
async def test_forged_job_not_run(env, tmp_path):
    front = FakeFront()
    worker, manager = build_worker(env, tmp_path, front)
    job = make_job(key=SecretStr("forged" * 8))

    done = await run_job(worker, front, job)

    assert done["status"] == "rejected"
    assert not manager.runs  # 로봇에 접속하지 않았다
    assert "result" not in done


@pytest.mark.anyio
async def test_unregistered_serial_rejected(env, tmp_path):
    front = FakeFront()
    worker, manager = build_worker(env, tmp_path, front)

    done = await run_job(worker, front, make_job(serial="N9999999"))

    assert done["status"] == "rejected" and done["message"] == NOT_REGISTERED
    assert not manager.runs


@pytest.mark.anyio
async def test_stop_from_front_cleans_up(env, tmp_path):
    front = FakeFront()
    worker, manager = build_worker(env, tmp_path, front, calib_seconds=20)
    robot = await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY))
    job = make_job()
    front.queue.append(job)
    assert await worker.poll_once()
    # 녹화가 시작되면 작업자가 [중지]를 누른다
    # 전체 테스트를 함께 돌리면 느려지므로 넉넉히 기다린다 (녹화 전에 중지하면 정리할 것이 달라진다)
    for _ in range(1200):
        run = next(iter(manager.runs.values()), None)
        if run and run.step("record").status.value == "running":
            break
        await asyncio.sleep(0.05)
    assert run.step("record").status.value == "running"
    front.stop_ids.add(job["id"])
    await asyncio.wait_for(asyncio.gather(*worker._handlers), 60)

    done = front.finished[job["id"]]
    assert done["status"] == RunStatus.CANCELLED.value
    assert_cleaned_up(run, robot)


@pytest.mark.anyio
async def test_no_claim_when_full(env, tmp_path):
    front = FakeFront()
    worker, manager = build_worker(env, tmp_path, front, calib_seconds=20, max_concurrent_runs=1)
    await env.add_robot(IP, "linkxavier", Scenario(password=PRIMARY))
    front.queue.append(make_job())
    assert await worker.poll_once()
    front.queue.append(make_job())
    # 점검 칸이 다 찼으면 가져가지 않는다 (앞단에서 대기로 남음)
    assert not await worker.poll_once()
    assert front.claims == 1 and len(front.queue) == 1
    for run in manager.runs.values():
        manager.stop(run.id)
    await asyncio.wait_for(asyncio.gather(*worker._handlers), 60)


def test_worker_requires_long_key(tmp_path):
    from app.core.settings import Settings
    settings = Settings(front_api_url="https://example.invalid/exec", front_api_token=SecretStr("t" * 40),
                        job_signing_key=SecretStr("short"), data_dir=tmp_path)
    with pytest.raises(ValueError, match="32"):
        RelayWorker(settings, manager=None, robots=None, models_config=None, client=FakeFront())
