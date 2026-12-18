"""원격 명령 템플릿 (CLAUDE.md 7.2).

로봇에 보내는 명령은 여기서만 만든다. 들어가는 값은 기종 설정(형식 검증됨)과 서버가 만든
bag 경로뿐이고, 모든 값은 shlex.quote로 감싼다. 작업자 입력은 명령에 들어가지 않는다.

ros2와 qc는 ~/.bashrc를 읽어야 PATH에 잡히므로 `bash -ic`로 감싼다.
"""

import re
import shlex

from app.core.models_config import RobotModel

_BAG_NAME_RE = re.compile(r"[A-Za-z0-9_-]+")
TOPIC_MARKER = "___TOPIC___{}___"


def _q(value: str) -> str:
    return shlex.quote(value)


def _interactive(inner: str) -> str:
    return f"bash -ic {_q(inner)}"


def remote_bag_path(model: RobotModel, name: str) -> str:
    """로봇 쪽 bag 경로. 이름은 서버가 만든 값만 허용한다 (rm -rf 대상이므로 엄격히)."""
    if not _BAG_NAME_RE.fullmatch(name):
        raise ValueError(f"invalid bag name: {name!r}")
    return f"{model.bag_base}/{name}"


def _check_bag_path(model: RobotModel, path: str) -> str:
    prefix = model.bag_base + "/"
    if not path.startswith(prefix) or not _BAG_NAME_RE.fullmatch(path[len(prefix):]):
        raise ValueError(f"refusing bag path outside {model.bag_base}: {path!r}")
    return path


def connect_check() -> str:
    return "echo __ok__"


def qc(model: RobotModel) -> str:
    return _interactive(model.qc_command)


SERVICE_STATE_RE = re.compile(r"^(?P<unit>\S+\.service)=(?P<state>\S*)$", re.M)


def services_state(services: list[str]) -> str:
    """서비스마다 `<이름>=<is-active 결과>` 한 줄씩. 서비스명은 기종 설정(형식 검증됨)."""
    return "; ".join(f"echo {_q(s)}=$(systemctl is-active {_q(s)})" for s in services) + "; true"


def services_start(services: list[str]) -> str:
    """서비스를 켜고 상태를 services_state 형식으로 찍는다."""
    units = " ".join(_q(s) for s in services)
    return f"sudo systemctl start {units}; rc=$?; {services_state(services)}; exit $rc"


def logger_stop(model: RobotModel) -> str:
    return f"sudo systemctl stop {_q(model.data_logger_service)}"


def logger_start_and_status(model: RobotModel) -> str:
    svc = _q(model.data_logger_service)
    # start가 실패해도 status는 찍어서 상태를 판정한다. 종료코드는 start의 것
    return (
        f"sudo systemctl start {svc}; rc=$?; "
        f"sudo systemctl status {svc} --no-pager; exit $rc"
    )


def check_publishers(topics: list[str]) -> str:
    inner = "; ".join(
        f"echo {_q(TOPIC_MARKER.format(t))}; ros2 topic info {_q(t)} -v || true" for t in topics
    )
    return _interactive(inner)


def record(model: RobotModel, path: str, topics: list[str], seconds: int) -> str:
    path = _check_bag_path(model, path)
    topic_args = " ".join(_q(t) for t in topics)
    # --signal=INT: SIGINT로 끝내야 ros2 bag record가 bag을 제대로 닫는다 (기존 툴과 같음)
    # timeout이 끝내면 종료코드 124 → 정상으로 본다
    inner = (
        f"rm -rf {_q(path)} && "
        f"timeout --signal=INT {int(seconds)} ros2 bag record -o {_q(path)} {topic_args}; "
        f"rc=$?; [ $rc -eq 124 ] && exit 0 || exit $rc"
    )
    return _interactive(inner)


def bag_info(model: RobotModel, path: str) -> str:
    return _interactive(f"ros2 bag info {_q(_check_bag_path(model, path))}")


def delete_bags(model: RobotModel, paths: list[str]) -> str:
    quoted = " ".join(_q(_check_bag_path(model, p)) for p in paths)
    return (
        f"rm -rf {quoted}; "
        f"for p in {quoted}; do [ -e \"$p\" ] && echo __EXISTS__; done; echo __DONE__"
    )
