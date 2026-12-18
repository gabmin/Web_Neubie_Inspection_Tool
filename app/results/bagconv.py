"""ROS 2 .db3(sqlite3) bag → MCAP 변환. 서버에 ROS를 설치하지 않고 Python만으로 한다.

브라우저 뷰어(Lichtblick)는 MCAP 파일을 주소로 바로 열 수 있지만 .db3는 못 연다.
로봇(Galactic) 기본 녹화 형식이 .db3이므로 서버에서 바꾼다 (CLAUDE.md 5.4).
메시지 바이트(CDR)는 그대로 옮기고, 정의는 app/msgdefs.py의 것을 붙인다.
"""

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from mcap.writer import CompressionType, Writer

from app.results.msgdefs import MESSAGE_DEFINITIONS


class ConversionError(Exception):
    pass


@dataclass
class ConversionResult:
    path: Path
    start_ns: int
    end_ns: int
    counts: dict[str, int] = field(default_factory=dict)
    skipped_topics: dict[str, str] = field(default_factory=dict)  # 토픽 → 타입 (정의가 없어 뺀 것)


def _db3_files(bag_dir: Path) -> list[Path]:
    files = sorted(bag_dir.glob("*.db3"), key=lambda p: (len(p.name), p.name))
    if not files:
        raise ConversionError(f"no .db3 files in {bag_dir.name}")
    return files


def convert_db3_dir(bag_dir: Path, out_path: Path) -> ConversionResult:
    """bag 폴더 안의 .db3 파일들(분할 녹화 포함)을 MCAP 하나로 합친다."""
    files = _db3_files(bag_dir)
    tmp_path = out_path.with_suffix(".mcap.part")
    start_ns: int | None = None
    end_ns: int | None = None
    counts: dict[str, int] = {}
    skipped: dict[str, str] = {}
    schema_ids: dict[str, int] = {}
    channel_ids: dict[str, int] = {}

    with open(tmp_path, "wb") as stream:
        writer = Writer(stream, compression=CompressionType.ZSTD)
        writer.start(profile="ros2", library="vdcheck")
        for db_path in files:
            # 읽기 전용으로 연다 (bag을 실수로 바꾸지 않게)
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            try:
                topics = conn.execute(
                    "SELECT id, name, type, serialization_format FROM topics"
                ).fetchall()
                local_channel: dict[int, int] = {}
                for topic_id, name, msg_type, fmt in topics:
                    definition = MESSAGE_DEFINITIONS.get(msg_type)
                    if definition is None or fmt != "cdr":
                        skipped[name] = msg_type
                        continue
                    if msg_type not in schema_ids:
                        schema_ids[msg_type] = writer.register_schema(
                            name=msg_type, encoding="ros2msg", data=definition.encode()
                        )
                    if name not in channel_ids:
                        channel_ids[name] = writer.register_channel(
                            topic=name, message_encoding="cdr", schema_id=schema_ids[msg_type]
                        )
                    local_channel[topic_id] = channel_ids[name]
                    counts.setdefault(name, 0)
                names = {tid: n for tid, n, _, _ in topics}
                rows = conn.execute(
                    "SELECT topic_id, timestamp, data FROM messages ORDER BY timestamp"
                )
                for seq, (topic_id, timestamp, data) in enumerate(rows):
                    channel_id = local_channel.get(topic_id)
                    if channel_id is None:
                        continue
                    writer.add_message(
                        channel_id=channel_id, log_time=timestamp, publish_time=timestamp,
                        data=bytes(data), sequence=seq,
                    )
                    counts[names[topic_id]] += 1
                    start_ns = timestamp if start_ns is None else min(start_ns, timestamp)
                    end_ns = timestamp if end_ns is None else max(end_ns, timestamp)
            except sqlite3.DatabaseError as exc:
                raise ConversionError(f"cannot read {db_path.name}: {exc}") from None
            finally:
                conn.close()
        writer.finish()

    if start_ns is None or end_ns is None:
        tmp_path.unlink(missing_ok=True)
        raise ConversionError("bag has no convertible messages")
    tmp_path.replace(out_path)
    return ConversionResult(out_path, start_ns, end_ns, counts, skipped)


# ──────────────────────────────────────────────────────────────
# 카메라 썸네일 (결과 PDF용, CLAUDE.md 5.5)
# ──────────────────────────────────────────────────────────────
_IMAGE_MAGIC = {b"\xff\xd8": "jpg", b"\x89P": "png"}


def _parse_compressed_image(raw: bytes) -> bytes:
    """sensor_msgs/CompressedImage CDR에서 이미지 바이트만 꺼낸다 (디코딩하지 않는다)."""
    if len(raw) < 4 or raw[1] not in (0, 1):
        raise ValueError("not CDR")
    order = "<" if raw[1] == 1 else ">"
    body = memoryview(raw)[4:]
    pos = 0

    def align(n: int) -> None:
        nonlocal pos
        pos += (-pos) % n

    def u32() -> int:
        nonlocal pos
        align(4)
        value = int.from_bytes(body[pos:pos + 4], "little" if order == "<" else "big")
        pos += 4
        return value

    def skip_bytes(n: int) -> None:
        nonlocal pos
        if pos + n > len(body):
            raise ValueError("truncated CDR")
        pos += n

    u32()  # header.stamp.sec
    u32()  # header.stamp.nanosec
    skip_bytes(u32())  # header.frame_id
    skip_bytes(u32())  # format
    size = u32()
    if pos + size > len(body):
        raise ValueError("truncated CDR")
    return bytes(body[pos:pos + size])


def extract_thumbnails(bag_dir: Path, topics: dict[str, str], out_dir: Path) -> dict[str, str]:
    """토픽별로 녹화 중간쯤의 프레임 한 장을 파일로 꺼낸다.

    topics: 토픽 → 저장할 이름(카메라 name). 반환: 이름 → 파일명. 영상이 없는 토픽은 빠진다.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    found: dict[str, str] = {}
    for db_path in _db3_files(bag_dir):
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            for topic_id, name in conn.execute("SELECT id, name FROM topics"):
                cam = topics.get(name)
                if cam is None or cam in found:
                    continue
                (count,) = conn.execute(
                    "SELECT COUNT(*) FROM messages WHERE topic_id = ?", (topic_id,)
                ).fetchone()
                if count == 0:
                    continue
                row = conn.execute(
                    "SELECT data FROM messages WHERE topic_id = ? ORDER BY timestamp LIMIT 1 OFFSET ?",
                    (topic_id, count // 2),
                ).fetchone()
                try:
                    image = _parse_compressed_image(bytes(row[0]))
                except ValueError:
                    continue
                ext = _IMAGE_MAGIC.get(image[:2])
                if ext is None:  # JPEG/PNG가 아니면 PDF에 넣지 않는다
                    continue
                file_name = f"{cam}.{ext}"
                (out_dir / file_name).write_bytes(image)
                found[cam] = file_name
        except sqlite3.DatabaseError as exc:
            raise ConversionError(f"cannot read {db_path.name}: {exc}") from None
        finally:
            conn.close()
    return found
