"""캘리 확인 3D 데이터 (app/results/calview.py)와 front용 생성 파일 검사."""

import base64
import gzip
import json
import math
import sqlite3
import struct
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

from app.results.bagread import ConversionError
from app.results.calview import _keep, build_calview, parse_xyz

ROOT = Path(__file__).resolve().parents[1]


class Cdr:
    """ROS 2 CDR(리틀엔디언) 최소 인코더 (tests/fakes/rosbin/ros2와 같은 방식)."""

    def __init__(self):
        self.buf = bytearray(b"\x00\x01\x00\x00")

    def _align(self, n):
        while (len(self.buf) - 4) % n:
            self.buf.append(0)

    def u8(self, v):
        self.buf.append(v)

    def u32(self, v):
        self._align(4)
        self.buf += struct.pack("<I", v)

    def string(self, s):
        b = s.encode() + b"\0"
        self.u32(len(b))
        self.buf += b

    def octets(self, b):
        self.u32(len(b))
        self.buf += b


def cloud(pts, fields=((0, "x"), (4, "y"), (8, "z")), datatype=7, step=12) -> bytes:
    c = Cdr()
    c.u32(0); c.u32(0); c.string("base_link")
    c.u32(1); c.u32(len(pts)); c.u32(len(fields))
    for off, name in fields:
        c.string(name); c.u32(off); c.u8(datatype); c.u32(1)
    c.u8(0); c.u32(step); c.u32(step * len(pts))
    c.octets(b"".join(struct.pack("<fff", *p) for p in pts) if datatype == 7 else b"\0" * step * len(pts))
    c.u8(1)
    return bytes(c.buf)


def write_bag(bag: Path, messages):
    """messages: [(topic, type, timestamp_ns, data)] → rosbag2 sqlite3 형식."""
    bag.mkdir()
    conn = sqlite3.connect(bag / "cali_0.db3")
    conn.execute("CREATE TABLE topics(id INTEGER PRIMARY KEY, name TEXT NOT NULL, type TEXT NOT NULL, "
                 "serialization_format TEXT NOT NULL, offered_qos_profiles TEXT NOT NULL)")
    conn.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, topic_id INTEGER NOT NULL, "
                 "timestamp INTEGER NOT NULL, data BLOB NOT NULL)")
    ids = {}
    for topic, msg_type, ts, data in messages:
        if topic not in ids:
            ids[topic] = len(ids) + 1
            conn.execute("INSERT INTO topics VALUES (?, ?, ?, 'cdr', '')", (ids[topic], topic, msg_type))
        conn.execute("INSERT INTO messages(topic_id, timestamp, data) VALUES (?, ?, ?)", (ids[topic], ts, data))
    conn.commit()
    conn.close()


PC2 = "sensor_msgs/msg/PointCloud2"
T0 = 1_700_000_000_000_000_000
TOPICS = ["/combine_ground_msg", "/combine_msg"]


def make_bag(tmp_path: Path, secs=13.0, hz=10, extra=()) -> Path:
    msgs = []
    for i in range(int(secs * hz)):
        ts = T0 + int(i * 1e9 / hz)
        ground = [(gx * 0.25, gy * 0.25, 0.01) for gx in range(-20, 21) for gy in range(-2, 3)]
        wall = [(2.5, y * 0.1, z * 0.1) for y in range(-10, 11) for z in range(0, 10)]
        msgs.append((TOPICS[0], PC2, ts, cloud(ground)))
        msgs.append((TOPICS[1], PC2, ts, cloud(wall)))
        for topic in extra:
            msgs.append((topic, "sensor_msgs/msg/CompressedImage", ts, b"\x00\x01\x00\x00jpeg"))
    bag = tmp_path / "cali"
    write_bag(bag, msgs)
    return bag


def load(path: Path) -> dict:
    return json.loads(gzip.decompress(path.read_bytes()))


def decode(layer: dict) -> list[tuple[float, float, float]]:
    raw = base64.b64decode(layer["data"])
    vals = struct.unpack(f"<{len(raw) // 2}h", raw)
    return [(vals[i] / 1000, vals[i + 1] / 1000, vals[i + 2] / 1000) for i in range(0, len(vals), 3)]


def test_build_first_ten_seconds(tmp_path):
    bag = make_bag(tmp_path, secs=13.0)
    out = tmp_path / "calview.json.gz"
    frames = build_calview(bag, TOPICS, out)
    doc = load(out)
    assert doc["v"] == 1 and 9.5 <= doc["duration"] <= 10.1
    assert [layer["topic"] for layer in doc["layers"]] == TOPICS
    assert frames == {t: len(layer["counts"]) for t, layer in zip(TOPICS, doc["layers"])}
    assert all(95 <= n <= 101 for n in frames.values())  # 10 Hz × 10초 (13초 중 앞 10초)
    ground, wall = doc["layers"]
    assert ground["color"] == "#ffffff" and wall["color"] == "#ff2020"  # 기존 RViz 색
    assert ground["times"][0] == 0 and ground["times"] == sorted(ground["times"])
    # 좌표가 mm 단위로 보존된다 (가짜 바닥 격자: 0.25 m 간격, z ≈ 0)
    pts = decode(ground)
    assert len(pts) == sum(ground["counts"])
    first = pts[: ground["counts"][0]]
    assert first[0] == (-5.0, -0.5, 0.01)
    assert decode(wall)[0] == (2.5, -1.0, 0.0)


def test_other_topics_and_bad_messages_skipped(tmp_path):
    bag = make_bag(tmp_path, secs=2.0, extra=["/cam_f/image/reduced/compressed"])
    out = tmp_path / "c.json.gz"
    build_calview(bag, TOPICS + ["/cam_f/image/reduced/compressed"], out)
    assert [layer["topic"] for layer in load(out)["layers"]] == TOPICS  # 영상(CompressedImage)은 뺀다


def test_nan_and_far_points_dropped():
    pts = [(1.0, 2.0, 0.5), (math.nan, 0, 0), (50.0, 0, 0), (0, 0, 9.0), (-1.5, 0.25, -0.3)]
    parsed = parse_xyz(cloud(pts))
    assert len(parsed) == 5
    kept = [p for p in parsed if _keep(p)]
    assert [tuple(round(v, 3) for v in p) for p in kept] == [(1.0, 2.0, 0.5), (-1.5, 0.25, -0.3)]


def test_non_float_fields_rejected():
    with pytest.raises(ValueError):
        parse_xyz(cloud([(0, 0, 0)], fields=((0, "x"), (2, "y"), (4, "z")), datatype=4, step=6))
    with pytest.raises(ValueError):
        parse_xyz(cloud([(0, 0, 0)], fields=((0, "x"), (4, "y"))))  # z 없음


def test_empty_bag_raises(tmp_path):
    bag = tmp_path / "empty"
    bag.mkdir()
    conn = sqlite3.connect(bag / "x_0.db3")
    conn.execute("CREATE TABLE topics(id INTEGER PRIMARY KEY, name TEXT, type TEXT, serialization_format TEXT, offered_qos_profiles TEXT)")
    conn.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, topic_id INTEGER, timestamp INTEGER, data BLOB)")
    conn.commit()
    conn.close()
    with pytest.raises(ConversionError):
        build_calview(bag, TOPICS, tmp_path / "o.json.gz")


def test_front_calview_up_to_date():
    """apps_script/front/Calview.html은 scripts/build_front_calview.py로 만든 것과 같아야 한다."""
    builder = SourceFileLoader("build_front_calview", str(ROOT / "scripts/build_front_calview.py")).load_module()
    assert (ROOT / "apps_script/front/Calview.html").read_text(encoding="utf-8") == builder.build(), \
        "calview.js/css를 고쳤으면 .venv/bin/python scripts/build_front_calview.py 를 실행하세요"
