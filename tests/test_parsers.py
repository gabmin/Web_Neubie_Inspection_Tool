"""기존 툴의 파싱 함수와 같은 입력에서 같은 결과가 나오는지 확인한다 (CLAUDE.md 9장).

기존 코드(legacy/neubie_tool.py)는 tkinter·pexpect를 불러오므로 통째로 import하지 않고,
필요한 함수와 정규식만 소스에서 꺼내 실행한다. legacy/가 없으면(다른 PC) 건너뛴다.
"""

import ast
import re
from pathlib import Path

import pytest

from app.inspection import parsers

LEGACY = Path(__file__).resolve().parent.parent / "legacy" / "neubie_tool.py"
WANTED = {
    "_ANSI_RE", "_ANSI_TOKEN_RE", "_ANSI_RESET_CODES", "_ANSI_COLOR_MAP",
    "_PUBLISHER_COUNT_RE", "_BAG_TOPIC_COUNT_RE",
    "strip_ansi", "ansi_segments", "_parse_publisher_count", "_parse_bag_topic_counts",
    "_log_logger_status",
}


@pytest.fixture(scope="module")
def legacy():
    if not LEGACY.exists():
        pytest.skip("legacy/neubie_tool.py 없음")
    tree = ast.parse(LEGACY.read_text(encoding="utf-8"))
    nodes = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in WANTED:
            nodes.append(node)
        elif isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id in WANTED for t in node.targets
        ):
            nodes.append(node)
    ns = {"re": re}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(LEGACY), "exec"), ns)
    return ns


TOPIC_INFO = [
    "Type: x/msg/Y\n\nPublisher count: 2\n\nNode name: a\n",
    "Type: x/msg/Y\n\nPublisher count: 0\n\nSubscription count: 1\n",
    "WARNING: topic [/combine_msg] does not appear to be published yet\n",
    "",
]

BAG_INFO = [
    "Files: a.db3\nTopic information: Topic: /combine_ground_msg | Type: a/b | Count: 301 | Serialization Format: cdr\n"
    "                   Topic: /combine_msg | Type: a/b | Count: 0 | Serialization Format: cdr\n",
    "Topic information: Topic: /other | Type: a/b | Count: 5 | Serialization Format: cdr\n",
    "[ERROR] could not read metadata\n",
]

ANSI = [
    "[Connection] linkpi2 : \x1b[34mTrue\x1b[0m",
    "linkpi2 : svc  [정상상태] \x1b[31minactive\x1b[0m  [현재상태] \x1b[1;31minactive\x1b[39m done",
    "plain text\r",
    "\x1b[2K\x1b]0;title\x07cursor stuff",
]

STATUS = [
    "● s.service\n     Loaded: loaded\n     Active: active (running) since Mon\n",
    "● s.service\n     Active: inactive (dead) since Mon\n   Docs: failed to x\n",
    "● s.service\n     Active: failed (Result: exit-code)\n",
    "Unit s.service could not be found.\n",
]


@pytest.mark.parametrize("text", TOPIC_INFO)
def test_publisher_count_same(legacy, text):
    assert parsers.parse_publisher_count(text) == legacy["_parse_publisher_count"](text)


@pytest.mark.parametrize("text", BAG_INFO)
def test_bag_topic_counts_same(legacy, text):
    topics = ["/combine_ground_msg", "/combine_msg"]
    assert parsers.parse_bag_topic_counts(text, topics) == legacy["_parse_bag_topic_counts"](text, topics)


@pytest.mark.parametrize("text", ANSI)
def test_ansi_same(legacy, text):
    assert parsers.strip_ansi(text) == legacy["strip_ansi"](text)
    assert parsers.ansi_segments(text) == legacy["ansi_segments"](text)


@pytest.mark.parametrize("text", STATUS)
def test_logger_status_same_verdict(legacy, text):
    colors = []
    legacy["_log_logger_status"](text, lambda msg, color=None: colors.append(color))
    expected = {"green": "running", "yellow": "dead"}.get(colors[0])
    ours = parsers.parse_logger_status(text)
    if expected:
        assert ours == expected
    else:  # 기존 툴은 failed와 파싱 불가를 둘 다 빨간색으로 표시
        assert ours in ("failed", "unknown")


def test_split_topic_blocks():
    out = "___TOPIC___/a___\nPublisher count: 1\n___TOPIC___/b___\nPublisher count: 0\n"
    blocks = parsers.split_topic_blocks(out)
    assert parsers.parse_publisher_count(blocks["/a"]) == 1
    assert parsers.parse_publisher_count(blocks["/b"]) == 0
