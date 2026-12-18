"""db3 → MCAP 변환 테스트. 가짜 ros2가 만든 실제 sqlite bag을 변환하고, ROS 2 디코더로 다시 읽는다."""

import json
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest
from mcap.reader import make_reader
from mcap_ros2.decoder import DecoderFactory

from app.results.bagconv import ConversionError, convert_db3_dir, extract_thumbnails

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


def read_all(path: Path):
    with open(path, "rb") as f:
        reader = make_reader(f, decoder_factories=[DecoderFactory()])
        return [(ch.topic, schema.name, msg) for schema, ch, _, msg in reader.iter_decoded_messages()]


def test_pointcloud_and_image_roundtrip(tmp_path):
    topics = ["/combine_ground_msg", "/cam_f/image/reduced/compressed"]
    bag = record(tmp_path, topics)
    result = convert_db3_dir(bag, tmp_path / "out.mcap")

    assert result.path.exists()
    assert set(result.counts) == set(topics)
    assert all(c > 0 for c in result.counts.values())
    assert result.end_ns > result.start_ns
    assert not result.skipped_topics

    msgs = read_all(result.path)
    cloud = next(m for t, _, m in msgs if t == "/combine_ground_msg")
    assert [f.name for f in cloud.fields] == ["x", "y", "z"]
    assert cloud.point_step == 12 and len(cloud.data) == cloud.width * 12
    assert cloud.header.frame_id == "base_link"
    image = next(m for t, _, m in msgs if t.startswith("/cam_f/"))
    assert image.format == "jpeg"
    assert bytes(image.data[:2]) == b"\xff\xd8"  # JPEG 시작 표시


def test_unknown_type_is_skipped(tmp_path):
    bag = record(tmp_path, ["/combine_msg"])
    import sqlite3
    db = next(bag.glob("*.db3"))
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO topics VALUES (99, '/weird', 'pkg/msg/Weird', 'cdr', '')")
    conn.execute("INSERT INTO messages(topic_id, timestamp, data) VALUES (99, 1, x'00')")
    conn.commit()
    conn.close()
    result = convert_db3_dir(bag, tmp_path / "out.mcap")
    assert result.skipped_topics == {"/weird": "pkg/msg/Weird"}
    assert "/weird" not in {t for t, _, _ in read_all(result.path)}


def test_empty_or_missing_bag(tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(ConversionError):
        convert_db3_dir(tmp_path / "empty", tmp_path / "out.mcap")
    bag = record(tmp_path, ["/combine_msg"], msgs_per_sec={"/combine_msg": 0})
    with pytest.raises(ConversionError):
        convert_db3_dir(bag, tmp_path / "out2.mcap")
    assert not (tmp_path / "out2.mcap").exists()


def test_extract_thumbnails(tmp_path):
    topics = ["/cam_f/image/reduced/compressed", "/cam_fl/image/reduced/compressed", "/combine_msg"]
    bag = record(tmp_path, topics, msgs_per_sec={"/cam_fl/image/reduced/compressed": 0})
    found = extract_thumbnails(
        bag, {"/cam_f/image/reduced/compressed": "front", "/cam_fl/image/reduced/compressed": "front_l"},
        tmp_path / "thumbs",
    )
    assert found == {"front": "front.jpg"}  # 영상이 없는 카메라는 빠진다
    assert (tmp_path / "thumbs" / "front.jpg").read_bytes()[:2] == b"\xff\xd8"
