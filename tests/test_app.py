from fastapi.testclient import TestClient

from app.main import create_app
from app.core.settings import get_settings


def test_healthz():
    client = TestClient(create_app())
    assert client.get("/healthz").json() == {"status": "ok"}


def test_index_asks_for_serial(tmp_path):
    body = TestClient(create_app()).get("/").text
    assert "로봇 목록을 불러오지 못했습니다" in body  # 목록이 없으면 시작할 수 없다
    (tmp_path / "robots.csv").write_text("serial,ip,model\nN15020S3,10.7.0.245,R2\n", encoding="utf-8")
    body = TestClient(create_app()).get("/").text
    assert 'name="serial"' in body and 'name="robot_ip"' not in body


def test_docs_disabled_in_production(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    get_settings.cache_clear()
    client = TestClient(create_app())
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_secrets_not_in_settings_repr():
    text = repr(get_settings())
    assert "test-bastion-pw" not in text
    assert "test-robot-pw-1" not in text
