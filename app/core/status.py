"""상태 파일 data/status.json: 이 PC의 상단바 상태 아이콘(scripts/status_tray.py)이 읽는다.

네트워크 포트를 열지 않고, 같은 PC 안의 파일로만 상태를 알린다. 몇 초마다 새로 쓴다(updated_at).
비밀 정보·로봇 IP·서버 경로는 넣지 않는다. 오늘(한국 시각이 아니라 이 PC 시각) 점검 목록을 함께 넣는다.
"""

import json
import os
from datetime import datetime
from pathlib import Path

STATUS_FILE = "status.json"
FORMAT_VERSION = 1


def _now() -> datetime:
    return datetime.now().astimezone()


def build_status(manager, robots, relay, started_at: str, now: datetime | None = None) -> dict:
    now = now or _now()
    today = now.date().isoformat()
    runs = []
    for run in sorted(manager.runs.values(), key=lambda r: r.created_at):
        if run.created_at[:10] != today and run.status.value != "running":
            continue
        current = next((s.title for s in run.steps if s.status.value == "running"), "")
        runs.append({
            "serial": run.serial,
            "model": run.model_label,
            "created_at": run.created_at,
            "finished_at": run.finished_at,
            "status": run.status.value,           # running / done / failed / cancelled
            "step": current,
            "logger_warning": run.logger_warning,
            "requested_by": run.client_ip.removeprefix("front:"),
        })
    return {
        "v": FORMAT_VERSION,
        "pid": os.getpid(),
        "started_at": started_at,
        "updated_at": now.isoformat(timespec="seconds"),
        "front": {
            "last_contact_at": relay.last_contact_at,
            "error": relay.front_error,
            "poll_sec": relay.settings.front_poll_sec,
        },
        "robot_list": {"count": robots.count(), "last_refresh_at": robots.last_refresh_at},
        "capacity": {"running": sum(r["status"] == "running" for r in runs),
                     "max": manager.settings.max_concurrent_runs},
        "runs": runs,
    }


def write_status(path: Path, data: dict) -> None:
    """원자적으로 쓴다 (아이콘이 반쯤 쓴 파일을 읽지 않게)."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def mark_stopped(path: Path) -> None:
    """서버가 정상 종료할 때 표시해 둔다 (꺼진 것과 멈춘 것을 구분)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    data["stopped_at"] = _now().isoformat(timespec="seconds")
    write_status(path, data)
