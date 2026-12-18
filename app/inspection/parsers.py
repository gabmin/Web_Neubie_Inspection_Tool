"""원격 명령 출력 파싱. 기존 툴(legacy/neubie_tool.py)의 파싱 로직을 그대로 옮겼다.

tests/test_parsers.py가 기존 함수와 같은 입력에서 같은 결과가 나오는지 확인한다.
"""

import re

# ANSI 이스케이프 제거 (기존 _ANSI_RE)
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|\x1b\].*?\x07|\r")

# ANSI 색상 코드 → (텍스트, 색) 세그먼트 (기존 ansi_segments)
_ANSI_TOKEN_RE = re.compile(r"\x1b\[([0-9;]*)m|\x1b\[[0-9;]*[A-Za-z]|\x1b\].*?\x07|\r")
_ANSI_RESET_CODES = {"0", "", "39"}
_ANSI_COLOR_MAP = {
    "30": "black", "31": "red", "32": "green", "33": "yellow",
    "34": "blue", "35": "magenta", "36": "cyan", "37": "white",
    "90": "black", "91": "red", "92": "green", "93": "yellow",
    "94": "blue", "95": "magenta", "96": "cyan", "97": "white",
}

_PUBLISHER_COUNT_RE = re.compile(r"Publisher count:\s*(\d+)")
_BAG_TOPIC_COUNT_RE = re.compile(r"Topic:\s*(\S+)\s*\|.*?Count:\s*(\d+)")


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def ansi_segments(text: str) -> list[tuple[str, str | None]]:
    segments = []
    pos = 0
    tag = None
    for m in _ANSI_TOKEN_RE.finditer(text):
        if m.start() > pos:
            segments.append((text[pos:m.start()], tag))
        sgr = m.group(1)
        if sgr is not None:
            for code in (sgr.split(";") if sgr else [""]):
                if code in _ANSI_RESET_CODES:
                    tag = None
                elif code in _ANSI_COLOR_MAP:
                    tag = _ANSI_COLOR_MAP[code]
        pos = m.end()
    if pos < len(text):
        segments.append((text[pos:], tag))
    return segments


def parse_publisher_count(info_output: str) -> int:
    m = _PUBLISHER_COUNT_RE.search(info_output)
    return int(m.group(1)) if m else 0


def parse_bag_topic_counts(info_output: str, topics: list[str]) -> dict[str, int]:
    counts = {t: 0 for t in topics}
    for m in _BAG_TOPIC_COUNT_RE.finditer(info_output):
        name, cnt = m.group(1), int(m.group(2))
        if name in counts:
            counts[name] = cnt
    return counts


def parse_logger_status(status_out: str) -> str:
    """systemctl status 출력의 "Active:" 줄만 보고 판정 (기존 _log_logger_status의 판정 부분).

    반환: "running" / "failed" / "dead" / "unknown"
    """
    active_line = next(
        (l for l in status_out.splitlines() if strip_ansi(l).strip().lower().startswith("active:")), ""
    )
    lower = strip_ansi(active_line).lower()
    if "active (running)" in lower:
        return "running"
    if "failed" in lower:
        return "failed"
    if "inactive (dead)" in lower:
        return "dead"
    return "unknown"


def split_topic_blocks(output: str) -> dict[str, str]:
    """`echo ___TOPIC___<토픽>___; ros2 topic info ...` 묶음 출력을 토픽별로 나눈다 (기존 do_check_publishers)."""
    blocks = re.split(r"___TOPIC___(\S+?)___", output)[1:]
    return dict(zip(blocks[0::2], blocks[1::2]))
