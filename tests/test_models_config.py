import pytest
import yaml
from pydantic import ValidationError

from app.core.models_config import ModelsConfig, get_models_config
from app.core.settings import get_settings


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


def test_r3_has_six_cameras_without_depth():
    """실제 R3 확인(2026-12-09): depth 카메라가 없다. 일반 카메라 6대만 본다(사용자 결정)."""
    r3 = get_models_config().models["R3"]
    assert [c.name for c in r3.cameras] == ["front", "front_l", "front_r", "down", "rear_l", "rear_r"]
    assert not any("depth" in t for t in r3.camera_topics())
    assert len(get_models_config().models["R2"].cameras) == 8


def test_camera_layout_rows():
    from app.results.viewer import camera_layout
    models = get_models_config().models
    for code, per_row in (("R2", 4), ("R3", 3)):
        layout = camera_layout(models[code])["layout"]
        assert layout["direction"] == "column"
        first_row = layout["first"]
        # 한 줄의 패널 수
        def count(node):
            return 1 if isinstance(node, str) else count(node["first"]) + count(node["second"])
        assert count(first_row) == per_row
