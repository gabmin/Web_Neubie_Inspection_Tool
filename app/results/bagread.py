"""ROS 2 .db3(sqlite3) bag 읽기. 서버에 ROS를 설치하지 않고 Python만으로 한다.

- 결과 PDF용 카메라 대표 프레임 꺼내기 (extract_thumbnails, CLAUDE.md 5.5)
- 캘리 확인 3D 데이터(app/results/calview.py)가 .db3 파일 목록(_db3_files)을 쓴다
"""

import sqlite3
from pathlib import Path


class ConversionError(Exception):
    """bag을 읽지 못했다 (파일 없음, 메시지 없음 등)."""


def _db3_files(bag_dir: Path) -> list[Path]:
    files = sorted(bag_dir.glob("*.db3"), key=lambda p: (len(p.name), p.name))
    if not files:
        raise ConversionError(f"no .db3 files in {bag_dir.name}")
    return files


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
