import pytest

from app.core.models_config import get_models_config
from app.core.settings import get_settings

# 테스트용 가짜 값. 실제 비밀번호가 아니다.
TEST_ENV = {
    "APP_ENV": "development",
    "BASTION_USER": "test-bastion-user",
    "BASTION_PASSWORD": "test-bastion-pw",
    "ROBOT_PASSWORD_PRIMARY": "test-robot-pw-1",
    "ROBOT_PASSWORD_FALLBACK": "test-robot-pw-2",
}


@pytest.fixture(autouse=True)
def test_env(monkeypatch, tmp_path):
    # 개발자 PC의 .env가 테스트에 섞이지 않게 막는다
    monkeypatch.chdir(tmp_path)
    for key, value in TEST_ENV.items():
        monkeypatch.setenv(key, value)
    # 개발자 PC의 로봇 목록(config/robots.csv)·Apps Script 주소도 쓰지 않는다
    monkeypatch.setenv("ROBOT_LIST_PATH", str(tmp_path / "robots.csv"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    for key in ("ROBOT_LIST_URL", "ROBOT_LIST_TOKEN", "FRONT_API_URL", "FRONT_API_TOKEN", "JOB_SIGNING_KEY"):
        monkeypatch.delenv(key, raising=False)
    get_settings.cache_clear()
    get_models_config.cache_clear()
    yield
    get_settings.cache_clear()
    get_models_config.cache_clear()
