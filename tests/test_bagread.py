"""bag 읽기 테스트. 가짜 ros2가 만든 실제 sqlite bag에서 카메라 대표 프레임을 꺼낸다."""

import json
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

from app.results.bagread import ConversionError, extract_thumbnails

FAKE_ROS2 = Path(__file__).resolve().parent / "fakes" / "rosbin" / "ros2"


def record(tmp_path, topics, secs=1.0, msgs_per_sec=None) -> Path:
    (tmp_path / "scenario.json").write_text(json.dumps({
        "publishers": {}, "msgs_per_sec": msgs_per_sec or {}, "default_msgs_per_sec": 10,
    }))
    out = tmp_path / "bag"
    proc = subprocess.Popen(
        [str(FAKE_ROS2), "bag", "record", "-o", str(out), *topics],
        env={**os.environ, "FAKE_ROBOT_DIR": str(tmp_path)},
        stdout=subprocess.DEVNULL,
    )
    time.sleep(secs)
    proc.send_signal(signal.SIGINT)
    assert proc.wait(10) == 0
    return out


def test_extract_thumbnails(tmp_path):
    topics = ["/cam_f/image/reduced/compressed", "/cam_fl/image/reduced/compressed", "/combine_msg"]
    bag = record(tmp_path, topics, msgs_per_sec={"/cam_fl/image/reduced/compressed": 0})
    found = extract_thumbnails(
        bag, {"/cam_f/image/reduced/compressed": "front", "/cam_fl/image/reduced/compressed": "front_l"},
        tmp_path / "thumbs",
    )
    assert found == {"front": "front.jpg"}  # 영상이 없는 카메라는 빠진다
    assert (tmp_path / "thumbs" / "front.jpg").read_bytes()[:2] == b"\xff\xd8"


def test_thumbnails_missing_bag(tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(ConversionError):
        extract_thumbnails(tmp_path / "empty", {"/cam_f/image/reduced/compressed": "front"}, tmp_path / "thumbs")
