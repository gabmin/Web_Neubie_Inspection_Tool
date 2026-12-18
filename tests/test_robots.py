"""시리얼 → IP·기종 목록을 Apps Script 웹 앱에서 가져오는 부분 (app/robot/robot_list.py)."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from pydantic import SecretStr

from app.robot.robot_list import RobotDirectory

pytestmark = pytest.mark.anyio
TOKEN = "t" * 32


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def fake_script():
    """Apps Script처럼 POST에 302로 답하고, 리다이렉트된 GET에서 결과를 준다."""
    state = {"rows": [["N15020S3", "10.7.0.245", "R2"]], "posts": 0, "fail": False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            state["posts"] += 1
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["authorized"] = body.get("token") == TOKEN
            self.send_response(302)
            self.send_header("Location", "/echo")
            self.end_headers()

        def do_GET(self):
            if state["fail"]:
                self.send_response(500)
                self.end_headers()
                return
            data = {"rows": state["rows"]} if state["authorized"] else {"error": "unauthorized"}
            out = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{server.server_port}/exec"
    yield state
    server.shutdown()


def make(tmp_path, url, token=TOKEN):
    return RobotDirectory(tmp_path / "none.csv", tmp_path / "robots.json", url, SecretStr(token))


async def test_fetch_cache_and_miss_refresh(tmp_path, fake_script, monkeypatch):
    d = make(tmp_path, fake_script["url"])
    assert await d.refresh()
    assert (await d.lookup("N15020S3")).ip == "10.7.0.245"

    # 시트에 새 기체가 추가되면, 목록에 없는 시리얼을 물을 때 바로 다시 가져온다
    fake_script["rows"].append(["N15099X1", "10.7.1.200", "R3"])
    monkeypatch.setattr("app.robot.robot_list.MISS_REFRESH_MIN_SEC", 0)
    entry = await d.lookup("N15099X1")
    assert entry.ip == "10.7.1.200" and entry.model == "R3"

    # 서버를 다시 켜면 구글에 닿지 않아도 저장해 둔 목록을 쓴다
    fake_script["fail"] = True
    d2 = make(tmp_path, fake_script["url"])
    assert not await d2.refresh()
    assert (await d2.lookup("N15099X1")).ip == "10.7.1.200"


async def test_wrong_token_keeps_old_list(tmp_path, fake_script, caplog):
    d = make(tmp_path, fake_script["url"], token="wrong-token-wrong-token")
    assert not await d.refresh()
    assert await d.lookup("N15020S3") is None
    assert "wrong-token" not in caplog.text


async def test_falls_back_to_csv_until_sheet_loads(tmp_path, fake_script):
    (tmp_path / "none.csv").write_text("serial,ip,model\nN15032U5,10.7.0.140,R3\n", encoding="utf-8")
    fake_script["fail"] = True
    d = make(tmp_path, fake_script["url"])
    assert not await d.refresh()
    assert d.available and (await d.lookup("N15032U5")).ip == "10.7.0.140"  # 시트를 못 받으면 CSV
    fake_script["fail"] = False
    assert await d.refresh()
    assert (await d.lookup("N15020S3")).ip == "10.7.0.245"  # 받은 뒤에는 시트만 쓴다
    assert await d.lookup("N15032U5") is None
