"""웹 화면 테스트 (7단계): 시작 → 진행 → 결과, 입력 거부, CSRF, 이스케이프."""

import asyncio
import gzip
import json

import httpx
import pytest

from app.inspection.flow import RunStatus
from app.main import create_app
from tests.fakes.scenario import Scenario
from tests.fakes.server import FakeEnv
from tests.test_inspection import BASTION_PW, BASTION_USER, PRIMARY, build_manager

pytestmark = pytest.mark.anyio
BASE = "http://testserver"
SAME_ORIGIN = {"origin": BASE}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def env(tmp_path):
    async with FakeEnv(tmp_path / "fake", BASTION_USER, BASTION_PW) as env:
        yield env


@pytest.fixture
def viewer_dir(tmp_path):
    d = tmp_path / "viewer"
    d.mkdir()
    (d / "index.html").write_text("<html>fake viewer</html>")
    return d


@pytest.fixture
async def client(env, tmp_path, viewer_dir):
    manager = build_manager(env, tmp_path, viewer_dir=viewer_dir)
    app = create_app(manager)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as c:
        c.manager = manager
        yield c


def register(client, ip, model="R2") -> str:
    """시트(로봇 목록)에 기체를 올리고 시리얼을 돌려준다."""
    path = client._transport.app.state.manager.settings.robot_list_path
    serial = "T" + ip.replace(".", "-")
    if not path.exists():
        path.write_text("serial,ip_address,기체 종류\n", encoding="utf-8")
    with path.open("a", encoding="utf-8") as f:
        f.write(f"{serial},{ip},{model}\n")
    return serial


async def start(client, ip="10.0.0.1", model="R2", headers=SAME_ORIGIN, serial=None):
    if serial is None:
        serial = register(client, ip, model)
    return await client.post("/runs", data={"serial": serial}, headers=headers)


async def test_start_page(client):
    register(client, "10.0.0.1")
    r = await client.get("/")
    assert r.status_code == 200
    assert "점검 시작" in r.text and 'name="serial"' in r.text


async def test_full_flow_pages(env, client):
    await env.add_robot("10.0.0.1", "linkxavier", Scenario(password=PRIMARY))
    r = await start(client)
    assert r.status_code == 303
    url = r.headers["location"]
    run_id = url.rsplit("/", 1)[1]

    page = await client.get(url)
    assert page.status_code == 200
    assert "점검 중" in page.text and "점검 중지" in page.text

    await asyncio.wait_for(client.manager.wait(run_id), 60)

    page = await client.get(url)
    assert "점검 완료" in page.text
    assert "모든 항목이 정상입니다" in page.text
    assert "전체 통과" in page.text
    assert "점검 중지" not in page.text
    # QC 원본은 색상 span으로 그려진다
    assert '<span class="c-blue">True</span>' in page.text

    events = await client.get(f"{url}/events")
    assert events.headers["content-type"].startswith("text/event-stream")
    data = json.loads(events.text.split("data: ", 1)[1].split("\n\n", 1)[0])
    assert data["status"] == "done"
    assert "qc_lines" not in data
    # 상세 로그는 브라우저로 보내지 않고 서버 파일에만 남긴다
    assert "log" not in data
    assert "/media/link" not in events.text and "/media/link" not in page.text
    run_dir = client.manager.settings.data_dir / "runs" / run_id
    assert "=== 로봇 연결 ===" in (run_dir / "log.txt").read_text()


async def test_qc_fail_and_no_video_shown(env, client):
    await env.add_robot("10.0.0.1", "linkxavier", Scenario(
        password=PRIMARY, qc_failures=["imu"], msgs_per_sec={"/cam_fl/image/reduced/compressed": 0},
    ))
    r = await start(client)
    run_id = r.headers["location"].rsplit("/", 1)[1]
    await asyncio.wait_for(client.manager.wait(run_id), 60)
    page = (await client.get(r.headers["location"])).text
    assert "QC 불합격 항목 2개" in page  # Sensor Connection의 imu, Sensor Signal의 imu
    assert "영상이 없는 카메라 1대" in page
    assert "영상 없음" in page


async def test_logger_warning_banner(env, client):
    await env.add_robot("10.0.0.1", "linkxavier", Scenario(password=PRIMARY, logger_start_fails=True))
    r = await start(client)
    run_id = r.headers["location"].rsplit("/", 1)[1]
    await asyncio.wait_for(client.manager.wait(run_id), 60)
    page = (await client.get(r.headers["location"])).text
    banner = page.split('id="logger-warning"', 1)[1].split(">", 1)[0]
    assert "hidden" not in banner
    assert "점검 실패" in page


async def test_stop_button(env, tmp_path):
    manager = build_manager(env, tmp_path, calib_seconds=20)
    app = create_app(manager)
    robot = await env.add_robot("10.0.0.1", "linkxavier", Scenario(password=PRIMARY))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as c:
        r = await start(c)
        url = r.headers["location"]
        run = manager.get(url.rsplit("/", 1)[1])
        for _ in range(200):
            if run.step("record").status.value == "running":
                break
            await asyncio.sleep(0.05)
        assert (await c.post(f"{url}/stop", headers={})).status_code == 403  # Origin 없으면 거부
        assert (await c.post(f"{url}/stop", headers=SAME_ORIGIN)).status_code == 303
        await asyncio.wait_for(manager.wait(run.id), 30)
        page = (await c.get(url)).text
    assert run.status == RunStatus.CANCELLED
    assert "점검을 중지했습니다" in page
    assert robot.logger_state() == "running"


async def test_csrf_rejected(client):
    r = await start(client, headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    r = await start(client, headers={})
    assert r.status_code == 403
    assert not client.manager.runs


@pytest.mark.parametrize("serial, message", [
    ("1.2.3", "시리얼 번호 형식이 올바르지 않습니다"),
    ("N1; reboot", "시리얼 번호 형식이 올바르지 않습니다"),
    ("<script>alert(1)</script>", "시리얼 번호 형식이 올바르지 않습니다"),
    ("N99999Z9", "등록된 기체가 없습니다"),
    ("TNOIP", "등록된 기체가 없습니다"),  # 시트에 IP가 비어 있음
])
async def test_bad_input_shows_message(client, serial, message):
    register(client, "10.0.0.1")
    path = client.manager.settings.robot_list_path
    path.write_text(path.read_text() + "TNOIP,,R2\n", encoding="utf-8")
    r = await start(client, serial=serial)
    assert r.status_code == 400
    assert message in r.text
    assert "<script>alert(1)</script>" not in r.text  # 다시 채워진 값도 이스케이프된다
    assert not client.manager.runs


async def test_busy_robot_message(env, client):
    await env.add_robot("10.0.0.1", "linkxavier", Scenario(password=PRIMARY))
    first = await start(client)
    second = await start(client)
    assert second.status_code == 400
    assert "이미 점검 중입니다" in second.text
    await client.manager.wait(first.headers["location"].rsplit("/", 1)[1])


async def test_unknown_run(client):
    r = await client.get("/runs/does-not-exist")
    assert r.status_code == 404
    assert "찾을 수 없습니다" in r.text


async def test_qc_output_is_escaped(env, client):
    await env.add_robot("10.0.0.1", "linkxavier", Scenario(password=PRIMARY))
    r = await start(client)
    run_id = r.headers["location"].rsplit("/", 1)[1]
    run = await asyncio.wait_for(client.manager.wait(run_id), 60)
    run.qc_lines.append("<img src=x onerror=alert(1)> \x1b[31mFalse\x1b[0m")
    page = (await client.get(r.headers["location"])).text
    assert "<img src=x" not in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page


# ── 8단계: 브라우저 뷰어 ─────────────────────────────────────


async def finished_run(env, client):
    await env.add_robot("10.0.0.1", "linkxavier", Scenario(password=PRIMARY))
    r = await start(client)
    run_id = r.headers["location"].rsplit("/", 1)[1]
    return await asyncio.wait_for(client.manager.wait(run_id), 60)


async def test_viewer_links_and_files(env, client):
    run = await finished_run(env, client)
    page = (await client.get(f"/runs/{run.id}")).text
    assert "RViz로 보기" in page and "카메라 영상 보기" in page
    assert "/viewer/?openIn=web&amp;ds=remote-file" in page

    # 뷰어 정적 파일
    assert "fake viewer" in (await client.get("/viewer/")).text

    # MCAP 파일: 전체, 그리고 뷰어가 쓰는 범위 요청
    name = run.viewer_files["calib"]["file"]
    full = await client.get(f"/runs/{run.id}/files/{name}")
    assert full.status_code == 200 and full.content[:5] == b"\x89MCAP"
    part = await client.get(f"/runs/{run.id}/files/{name}", headers={"range": "bytes=0-9"})
    assert part.status_code == 206 and len(part.content) == 10

    # 레이아웃
    calib = (await client.get(f"/runs/{run.id}/layouts/vdcheck-calib.json")).json()
    assert set(calib["configById"]["3D!calib"]["topics"]) == {"/combine_ground_msg", "/combine_msg"}
    camera = (await client.get(f"/runs/{run.id}/layouts/vdcheck-camera.json")).json()
    assert len(camera["configById"]) == 8
    assert camera["configById"]["Image!down"]["imageMode"]["imageTopic"] == "/cam_fd/image/compressed"


@pytest.mark.parametrize("name", [
    "result.json", "log.txt", "../result.json", "..%2Fresult.json", "cali_x.mcap",
])
async def test_only_run_mcap_files_served(env, client, name):
    run = await finished_run(env, client)
    r = await client.get(f"/runs/{run.id}/files/{name}")
    assert r.status_code == 404


async def test_calview_page_and_data(env, client):
    run = await finished_run(env, client)
    assert run.calview
    page = (await client.get(f"/runs/{run.id}")).text
    assert f"/runs/{run.id}/calview" in page
    view = await client.get(f"/runs/{run.id}/calview")
    assert view.status_code == 200
    assert "calview_page.js" in view.text and "vendor/pdf-lib/pdf-lib.min.js" in view.text
    assert "10.0.0.1" not in view.text.split('data-label="', 1)[1].split('"', 1)[0]
    assert "_캘리포함.pdf" in view.text
    data = await client.get(f"/runs/{run.id}/calview.json.gz")
    assert data.status_code == 200 and data.headers["content-type"] == "application/gzip"
    assert "content-encoding" not in data.headers  # 화면 JS가 직접 압축을 푼다
    doc = json.loads(gzip.decompress(data.content))
    assert doc["v"] == 1 and len(doc["layers"]) == 2
    # 정적 파일 (서버에 둔 three.js·pdf-lib)
    for path in ("calview.js", "calview_page.js", "calview.css", "vendor/three/three.module.min.js",
                 "vendor/three/OrbitControls.js", "vendor/pdf-lib/pdf-lib.min.js"):
        assert (await client.get(f"/static/{path}")).status_code == 200, path
    # 엄격한 CSP 그대로 (외부 스크립트·연결 없음)
    assert "script-src 'self'" in view.headers["content-security-policy"]


async def test_calview_missing(env, client):
    run = await finished_run(env, client)
    run.calview = ""
    r = await client.get(f"/runs/{run.id}/calview")
    assert r.status_code == 303 and r.headers["location"] == f"/runs/{run.id}"
    assert (await client.get(f"/runs/{run.id}/calview.json.gz")).status_code == 404
    assert "캘리 확인 (3D" not in (await client.get(f"/runs/{run.id}")).text
    assert (await client.get("/runs/nope/calview.json.gz")).status_code == 404


async def test_unknown_layout_or_run(client):
    assert (await client.get("/runs/nope/layouts/vdcheck-calib.json")).status_code == 404
    assert (await client.get("/runs/nope/files/x.mcap")).status_code == 404


async def test_no_viewer_installed(env, tmp_path):
    manager = build_manager(env, tmp_path)  # viewer_dir 없음
    app = create_app(manager)
    await env.add_robot("10.0.0.1", "linkxavier", Scenario(password=PRIMARY))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as c:
        r = await start(c)
        await asyncio.wait_for(manager.wait(r.headers["location"].rsplit("/", 1)[1]), 60)
        page = (await c.get(r.headers["location"])).text
        assert (await c.get("/viewer/")).status_code == 404
    assert "/viewer/?" not in page
    assert "RViz로 보기 (보기 프로그램 미설치)" in page


# ── 결과 PDF ─────────────────────────────────────────────


async def test_report_pdf(env, client):
    await env.add_robot("10.0.0.1", "linkxavier", Scenario(
        password=PRIMARY, qc_failures=["imu"], msgs_per_sec={"/cam_fl/image/reduced/compressed": 0},
    ))
    r = await start(client)
    run_id = r.headers["location"].rsplit("/", 1)[1]
    run = await asyncio.wait_for(client.manager.wait(run_id), 60)
    assert set(run.thumbnails) == {"front", "front_r", "down", "rear_l", "rear_r", "depth_l", "depth_r"}

    page = (await client.get(r.headers["location"])).text
    assert f"/runs/{run_id}/report.pdf" in page

    pdf = await client.get(f"/runs/{run_id}/report.pdf")
    assert pdf.status_code == 200
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.content[:5] == b"%PDF-"
    disposition = pdf.headers["content-disposition"]
    # QC결과_R2_10.0.0.1_<날짜-시각>.pdf (한글은 RFC 5987로 인코딩)
    assert "filename*=UTF-8''QC%EA%B2%B0%EA%B3%BC_R2_10.0.0.1_" in disposition


async def test_report_pdf_for_failed_run(client):
    # 로봇에 연결조차 못 한 점검도 PDF는 만들어진다 (QC·녹화·카메라 없음)
    r = await start(client, ip="10.9.9.9")
    run_id = r.headers["location"].rsplit("/", 1)[1]
    await asyncio.wait_for(client.manager.wait(run_id), 60)
    pdf = await client.get(f"/runs/{run_id}/report.pdf")
    assert pdf.status_code == 200 and pdf.content[:5] == b"%PDF-"


async def test_report_not_available_while_running(env, tmp_path):
    manager = build_manager(env, tmp_path, calib_seconds=20)
    app = create_app(manager)
    await env.add_robot("10.0.0.1", "linkxavier", Scenario(password=PRIMARY))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as c:
        r = await start(c)
        url = r.headers["location"]
        assert (await c.get(f"{url}/report.pdf")).status_code == 404
        manager.stop(url.rsplit("/", 1)[1])
        await asyncio.wait_for(manager.wait(url.rsplit("/", 1)[1]), 30)


async def test_no_password_in_pages_or_responses(env, client):
    """CLAUDE.md 9장: 화면·응답에 비밀번호가 남지 않는지 (예비 비밀번호 기체, pi도 다른 비밀번호)."""
    from tests.test_inspection import BASTION_PW, FALLBACK
    await env.add_robot("10.0.0.1", "linkxavier", Scenario(password=FALLBACK, pi_password=PRIMARY))
    r = await start(client)
    url = r.headers["location"]
    running_page = (await client.get(url)).text
    await asyncio.wait_for(client.manager.wait(url.rsplit("/", 1)[1]), 60)
    bodies = [running_page]
    for path in ("", "/events", "/layouts/vdcheck-calib.json", "/layouts/vdcheck-camera.json"):
        bodies.append((await client.get(url + path)).text)
    bodies.append((await client.get(f"{url}/report.pdf")).content.decode("latin-1"))
    for body in bodies:
        for secret in (PRIMARY, FALLBACK, BASTION_PW):
            assert secret not in body


async def test_r3_six_cameras_end_to_end(env, client):
    await env.add_robot("10.0.0.1", "linkorinagx", Scenario(password=PRIMARY))
    r = await start(client, model="R3")
    run_id = r.headers["location"].rsplit("/", 1)[1]
    run = await asyncio.wait_for(client.manager.wait(run_id), 60)
    assert run.status.value == "done", run.error
    assert len(run.camera_counts) == 6
    assert run.step("camera").message == "카메라 6대 영상 확인"
    page = (await client.get(r.headers["location"])).text
    assert "Depth L" not in page
    camera = (await client.get(f"/runs/{run_id}/layouts/vdcheck-camera.json")).json()
    assert len(camera["configById"]) == 6
    pdf = await client.get(f"/runs/{run_id}/report.pdf")
    assert pdf.status_code == 200 and pdf.content[:5] == b"%PDF-"


async def test_serial_lookup(client):
    path = client.manager.settings.robot_list_path
    r = await client.get("/")
    assert 'name="serial"' not in r.text and "로봇 목록을 불러오지 못했습니다" in r.text

    path.write_text(
        ",ip_address,기체 종류,비고\n"
        "N15020S3,10.7.0.245,R2\n"
        "NAAAKA1-1221226044,10.7.0.100,R1\n"
        "N15032U5,10.7.0.140,R3\n"
        "N15040U3,,R2,대시보드에서 IP 미확인\n"
        "N15099X1,10.7.1.200,\n"
        "N15020S3,10.7.0.246,R2\n",  # 같은 시리얼은 아래쪽 값
        encoding="utf-8",
    )
    r = await client.get("/")
    assert 'name="serial"' in r.text
    assert 'name="model"' not in r.text and 'name="robot_ip"' not in r.text  # 기종·IP 입력은 없앴다

    async def lookup(serial):
        return await client.get("/robots/lookup", params={"serial": serial})

    r = await lookup(" n15020s3 ")
    assert r.status_code == 200 and r.json() == {"ip": "10.7.0.246", "model": "R2"}
    assert (await lookup("NAAAKA1-1221226044")).json() == {"ip": "10.7.0.100", "model": "R2"}  # R1 → R2
    assert (await lookup("N15032U5")).json() == {"ip": "10.7.0.140", "model": "R3"}
    assert (await lookup("N15099X1")).json() == {"ip": "10.7.1.200", "model": "R3"}  # 종류 비면 R3
    for missing in ("N15040U3", "N00000Z0"):  # IP 없음, 목록에 없음
        r = await lookup(missing)
        assert r.status_code == 404 and r.json()["error"] == "등록된 기체가 없습니다."
    assert (await lookup("N1;rm -rf")).status_code == 400


async def test_start_by_serial(env, client):
    await env.add_robot("10.0.0.7", "linkorinagx", Scenario(password=PRIMARY))
    client.manager.settings.robot_list_path.write_text(
        "serial,ip_address,기체 종류\nn15032u5,10.0.0.7,\n", encoding="utf-8")  # 종류가 비면 R3
    r = await start(client, serial="N15032U5")
    assert r.status_code == 303
    run_id = r.headers["location"].rsplit("/", 1)[1]
    run = client.manager.get(run_id)
    assert (run.serial, run.model_code, run.robot_ip) == ("N15032U5", "R3", "10.0.0.7")
    await asyncio.wait_for(client.manager.wait(run_id), 60)
    page = (await client.get(r.headers["location"])).text
    assert "N15032U5" in page
    assert client.manager.audit.recent()[0]["serial"] == "N15032U5"
