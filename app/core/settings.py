"""환경변수 설정. 비밀 정보는 여기(환경변수)에서만 읽는다 (CLAUDE.md 7.1)."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: Literal["development", "production"] = "production"

    bastion_host: str = "bastion.neubie.co.kr"
    bastion_port: int = 22
    bastion_user: str
    bastion_password: SecretStr

    robot_password_primary: SecretStr
    robot_password_fallback: SecretStr | None = None

    retention_hours: int = Field(default=24, ge=1)

    # 남용 방지 (CLAUDE.md 7.3)
    max_concurrent_runs: int = Field(default=5, ge=1)
    start_rate_limit: int = Field(default=10, ge=1)  # 접속 IP별로 start_rate_window_sec 안에 점검 시작 횟수
    start_rate_window_sec: int = Field(default=600, ge=1)

    models_config_path: Path = BASE_DIR / "config" / "models.yaml"
    # 시리얼 번호 → IP·기종 목록 (app/robot/robot_list.py). URL이 있으면 구글 Apps Script에서 주기적으로 가져오고,
    # 없으면 robot_list_path의 CSV를 쓴다. 둘 다 없으면 시리얼 칸을 숨기고 IP만 입력한다
    robot_list_url: str | None = None
    robot_list_token: SecretStr | None = None
    robot_list_refresh_sec: int = Field(default=300, ge=30)
    robot_list_path: Path = BASE_DIR / "config" / "robots.csv"
    # bag, DB, known_hosts를 두는 곳. 컨테이너에서는 볼륨(/data)
    data_dir: Path = BASE_DIR / "data"
    # 브라우저 뷰어(Lichtblick) 빌드 결과. scripts/build_viewer.sh로 만든다. 없으면 보기 버튼을 끈다
    viewer_dir: Path = BASE_DIR / "vendor" / "lichtblick-web"

    # 앞단(구글 Apps Script) 연동 (app/relay). 셋 다 있으면 켜진다. 이 서버가 앞단에 묻는 방향만 쓴다(pull)
    front_api_url: str | None = None  # apps_script/worker_api 웹 앱 주소
    front_api_token: SecretStr | None = None  # worker_api 스크립트 속성 WORKER_TOKEN과 같은 값
    job_signing_key: SecretStr | None = None  # front 스크립트 속성 JOB_SIGNING_KEY와 같은 값. 요청 서명 확인용
    front_poll_sec: float = Field(default=5, ge=1)
    job_max_age_sec: int = Field(default=600, ge=60)  # 이보다 오래된 요청은 거절 (재사용 방지)
    allowed_email_domain: str = Field(default="neubility.co.kr", pattern=r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")
    front_rate_limit: int = Field(default=10, ge=1)  # 요청한 계정별로 front_rate_window_sec 안에 점검 횟수
    front_rate_window_sec: int = Field(default=3600, ge=60)

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def relay_enabled(self) -> bool:
        return bool(self.front_api_url and self.front_api_token and self.job_signing_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()
