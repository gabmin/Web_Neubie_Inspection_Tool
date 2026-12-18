"""캘리 확인 3D 화면용 데이터: 캘리 bag(.db3)의 포인트클라우드를 작게 줄여 한 파일로 만든다.

작업자 화면(사내 웹 /runs/{id}/calview, Apps Script front)이 three.js로 RViz처럼 한 장씩 반복 재생하고,
작업자가 각도를 맞춰 캡처한 3장을 결과 PDF 뒤에 붙인다 (사용자 결정, 2026-12-18).

형식: gzip으로 압축한 JSON
    {"v": 1, "duration": 초,
     "layers": [{"topic": "/combine_ground_msg", "color": "#ffffff",
                 "data": base64(int16 리틀엔디언 x,y,z mm), "counts": [프레임별 점 수], "times": [프레임 시각(초)]}, ...]}
- 좌표는 mm 정수(int16, ±32 m)로 줄인다. 1 mm 단위라 캘리 확인에는 충분하다.
- 로봇 둘레 MAX_RANGE_M 밖, 높이 범위 밖 점과 NaN은 뺀다.
- 서버에 ROS를 설치하지 않고 PointCloud2 CDR을 직접 읽는다 (x, y, z가 float32인 경우만).
"""

import base64
import gzip
import json
import math
import sqlite3
import struct
import sys
from array import array
from pathlib import Path

from app.results.bagread import ConversionError, _db3_files

# 토픽 순서대로: /combine_ground_msg 흰색(바닥), /combine_msg 빨간색(벽). RViz 점검 화면과 같은 색
CALIB_COLORS = ["#ffffff", "#ff2020", "#29b6f6", "#66bb6a"]
FORMAT_VERSION = 1
CALVIEW_FILE = "calview.json.gz"  # run 폴더 안 파일명
MAX_SECONDS = 10.0  # 화면에서 반복 재생할 길이 (녹화 앞쪽부터)
MAX_RANGE_M = 8.0
Z_RANGE_M = (-3.0, 5.0)
POINTCLOUD2 = "sensor_msgs/msg/PointCloud2"
FLOAT32 = 7


class _Cdr:
    """ROS 2 CDR(리틀엔디언) 읽기. 정렬은 4바이트 캡슐화 헤더 뒤부터 센다."""

    def __init__(self, buf: bytes):
        if len(buf) < 4 or buf[1] != 1:  # 0x0001 = CDR_LE
            raise ValueError("not little-endian CDR")
        self.buf = buf
        self.pos = 4

    def _align(self, n: int) -> None:
        self.pos += (-(self.pos - 4)) % n

    def u8(self) -> int:
        v = self.buf[self.pos]
        self.pos += 1
        return v

    def u32(self) -> int:
        self._align(4)
        (v,) = struct.unpack_from("<I", self.buf, self.pos)
        self.pos += 4
        return v

    def string(self) -> str:
        n = self.u32()
        v = self.buf[self.pos:self.pos + max(n - 1, 0)].decode("utf-8", "replace")
        self.pos += n
        return v

    def octets(self) -> memoryview:
        n = self.u32()
        if self.pos + n > len(self.buf):
            raise ValueError("truncated data")
        v = memoryview(self.buf)[self.pos:self.pos + n]
        self.pos += n
        return v


def parse_xyz(raw: bytes) -> list[tuple[float, float, float]]:
    """PointCloud2 CDR → (x, y, z) 목록 (m). x, y, z가 float32가 아니면 ValueError."""
    r = _Cdr(raw)
    r.u32()          # stamp.sec
    r.u32()          # stamp.nanosec
    r.string()       # frame_id
    height, width = r.u32(), r.u32()
    fields = {}
    for _ in range(r.u32()):
        name = r.string()
        offset = r.u32()
        datatype = r.u8()
        r.u32()      # count
        fields[name] = (offset, datatype)
    if r.u8():
        raise ValueError("big-endian point data")
    point_step = r.u32()
    r.u32()          # row_step
    data = r.octets()
    try:
        offs = [fields[k][0] for k in "xyz"]
    except KeyError as exc:
        raise ValueError(f"no field {exc}") from None
    if any(fields[k][1] != FLOAT32 for k in "xyz") or point_step < 12 or max(offs) + 4 > point_step:
        raise ValueError("x/y/z are not float32")
    n = min(height * width, len(data) // point_step)
    if offs == [0, 4, 8]:
        fmt = "<fff" + (f"{point_step - 12}x" if point_step > 12 else "")
        return list(struct.iter_unpack(fmt, data[: n * point_step]))
    ox, oy, oz = offs
    return [
        (struct.unpack_from("<f", data, i + ox)[0], struct.unpack_from("<f", data, i + oy)[0],
         struct.unpack_from("<f", data, i + oz)[0])
        for i in range(0, n * point_step, point_step)
    ]


def _keep(p: tuple[float, float, float]) -> bool:
    x, y, z = p
    return (
        math.isfinite(x) and math.isfinite(y) and math.isfinite(z)
        and abs(x) < MAX_RANGE_M and abs(y) < MAX_RANGE_M and Z_RANGE_M[0] < z < Z_RANGE_M[1]
    )


def build_calview(bag_dir: Path, topics: list[str], out_path: Path, max_seconds: float = MAX_SECONDS) -> dict:
    """캘리 bag 폴더 → out_path(.json.gz). 토픽별 프레임 수를 돌려준다.

    재생 구간은 녹화의 첫 메시지부터 max_seconds까지다. 정의가 PointCloud2가 아닌 토픽은 뺀다.
    """
    rows: dict[str, list[tuple[int, bytes]]] = {t: [] for t in topics}
    for db_path in _db3_files(bag_dir):
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            ids = {
                tid: name for tid, name, msg_type in conn.execute("SELECT id, name, type FROM topics")
                if name in rows and msg_type == POINTCLOUD2
            }
            for tid, ts, data in conn.execute("SELECT topic_id, timestamp, data FROM messages ORDER BY timestamp"):
                if tid in ids:
                    rows[ids[tid]].append((ts, bytes(data)))
        finally:
            conn.close()
    stamps = [ts for msgs in rows.values() for ts, _ in msgs]
    if not stamps:
        raise ConversionError("no point cloud messages")
    t0 = min(stamps)
    t_end = t0 + int(max_seconds * 1e9)

    layers, frames, last = [], {}, 0.0
    for i, topic in enumerate(topics):
        buf = array("h")
        counts, times = [], []
        for ts, raw in rows[topic]:
            if ts > t_end:
                break
            try:
                pts = [p for p in parse_xyz(raw) if _keep(p)]
            except (ValueError, struct.error):
                continue
            for x, y, z in pts:
                buf.extend((round(x * 1000), round(y * 1000), round(z * 1000)))
            counts.append(len(pts))
            times.append(round((ts - t0) / 1e9, 3))
        if not counts:
            continue
        if sys.byteorder == "big":
            buf.byteswap()  # 파일은 리틀엔디언
        last = max(last, times[-1])
        frames[topic] = len(counts)
        layers.append({
            "topic": topic, "color": CALIB_COLORS[i % len(CALIB_COLORS)],
            "data": base64.b64encode(buf.tobytes()).decode("ascii"), "counts": counts, "times": times,
        })
    if not layers:
        raise ConversionError("no readable point cloud frames")
    doc = {"v": FORMAT_VERSION, "duration": round(min(max_seconds, last + 0.1), 3), "layers": layers}
    tmp = out_path.with_suffix(".part")
    tmp.write_bytes(gzip.compress(json.dumps(doc, separators=(",", ":")).encode(), compresslevel=6))
    tmp.replace(out_path)
    return frames


def calview_label(run) -> str:
    """캡처 그림 아래에 들어가는 한 줄: 시리얼 · 기종 · 녹화 시각. 로봇 IP는 넣지 않는다 (front에도 쓰므로)."""
    from datetime import datetime

    when = datetime.fromisoformat(run.created_at).strftime("%Y-%m-%d %H:%M")
    return " · ".join(x for x in (run.serial, run.model_label, when) if x)


def calview_pdf_name(run) -> str:
    from app.results.report import report_filename

    return report_filename(run).removesuffix(".pdf") + "_캘리포함.pdf"
