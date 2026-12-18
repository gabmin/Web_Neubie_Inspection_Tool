"""config/models.yaml 로딩과 검증.

이 값들은 원격 셸 명령 템플릿에 그대로 들어가므로, 셸 특수문자가 들어갈 수 없게
형식을 좁게 검증한다 (CLAUDE.md 7.2).
"""

import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator

from app.core.settings import get_settings


def _matches(pattern: str, what: str):
    regex = re.compile(pattern)

    def check(value: str) -> str:
        if not regex.fullmatch(value):
            raise ValueError(f"{what} 형식이 올바르지 않습니다: {value!r}")
        return value

    return AfterValidator(check)


SshUser = Annotated[str, _matches(r"[a-z_][a-z0-9_-]{0,31}", "SSH 계정")]
AbsPath = Annotated[str, _matches(r"(/[A-Za-z0-9._-]+)+", "절대 경로")]
Topic = Annotated[str, _matches(r"(/[A-Za-z0-9_]+)+", "ROS 토픽")]
ServiceName = Annotated[str, _matches(r"[A-Za-z0-9@._-]+\.service", "systemd 서비스명")]
Command = Annotated[str, _matches(r"[A-Za-z0-9_-]+", "명령")]


class Camera(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: Annotated[str, _matches(r"[a-z0-9_]+", "카메라 이름")]
    label: str
    reduced: Topic | None = None
    full: Topic


class Prompts(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    sudo: str
    qc_account: str

    @field_validator("sudo", "qc_account")
    @classmethod
    def _compiles(cls, value: str) -> str:
        re.compile(value)
        return value

    @field_validator("qc_account")
    @classmethod
    def _has_account_group(cls, value: str) -> str:
        if re.compile(value).groups < 1:
            raise ValueError("qc_account 프롬프트에는 계정명 캡처그룹이 필요합니다")
        return value


class RobotModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str
    ssh_user: SshUser
    bag_base: AbsPath
    data_logger_service: ServiceName
    qc_command: Command
    qc_end_pattern: str
    qc_exempt_services: list[ServiceName] = Field(default_factory=list)
    ensure_active_services: list[ServiceName] = Field(default_factory=list)
    calib_topics: list[Topic] = Field(min_length=1)
    calib_record_seconds: int = Field(gt=0, le=300)
    camera_record_seconds: int = Field(gt=0, le=60)
    camera_use_reduced: bool = True
    cameras: list[Camera]
    prompts: Prompts

    @field_validator("qc_end_pattern")
    @classmethod
    def _qc_end_compiles(cls, value: str) -> str:
        re.compile(value)
        return value

    def camera_topics(self) -> list[str]:
        """녹화할 카메라 토픽. reduced 사용 설정이어도 reduced가 없는 카메라는 full."""
        return [
            (cam.reduced if self.camera_use_reduced and cam.reduced else cam.full)
            for cam in self.cameras
        ]


class ModelsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    models: dict[Annotated[str, _matches(r"[A-Za-z0-9]+", "기종 코드")], RobotModel]


def load_models_config(path: Path) -> ModelsConfig:
    with open(path, encoding="utf-8") as f:
        return ModelsConfig.model_validate(yaml.safe_load(f))


@lru_cache
def get_models_config() -> ModelsConfig:
    return load_models_config(get_settings().models_config_path)
