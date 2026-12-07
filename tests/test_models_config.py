import pytest
import yaml
from pydantic import ValidationError

from app.models_config import ModelsConfig, get_models_config
from app.settings import get_settings


def test_r2_r3_loaded():
    cfg = get_models_config()
    assert cfg.models["R2"].ssh_user == "linkxavier"
    assert cfg.models["R3"].ssh_user == "linkorinagx"
    # R3는 R2 값을 상속한다
    assert cfg.models["R3"].calib_topics == cfg.models["R2"].calib_topics


def test_camera_topics_fall_back_to_full_when_no_reduced():
    topics = get_models_config().models["R2"].camera_topics()
    assert len(topics) == 8
    assert "/cam_fd/image/compressed" in topics
    assert "/cam_f/image/reduced/compressed" in topics


def test_camera_topics_full_when_reduced_disabled():
    model = get_models_config().models["R2"].model_copy(update={"camera_use_reduced": False})
    assert "/cam_f/image/compressed" in model.camera_topics()


@pytest.mark.parametrize(
    "field, value",
    [
        ("ssh_user", "linkxavier; rm -rf /"),
        ("bag_base", "/media/link && reboot"),
        ("bag_base", "relative/path"),
        ("data_logger_service", "x.service $(id)"),
        ("qc_command", "qc | tee /tmp/x"),
        ("calib_topics", ["/ok", "/bad topic"]),
    ],
)
def test_shell_unsafe_values_rejected(field, value):
    with open(get_settings().models_config_path) as f:
        raw = yaml.safe_load(f)
    raw["models"]["R2"][field] = value
    with pytest.raises(ValidationError):
        ModelsConfig.model_validate(raw)
