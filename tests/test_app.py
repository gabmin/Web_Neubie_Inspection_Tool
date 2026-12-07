from fastapi.testclient import TestClient

from app.main import create_app
from app.settings import get_settings


def test_healthz():
    client = TestClient(create_app())
    assert client.get("/healthz").json() == {"status": "ok"}


def test_index_lists_models():
    body = TestClient(create_app()).get("/").text
    assert "R2" in body and "R3" in body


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
