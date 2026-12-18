"""실행 기록 (CLAUDE.md 7.3). SQLite에 남기고, 웹에서는 고치거나 지울 수 없다.

남기는 것: 시간, 접속 IP, 기종, 로봇 IP, 단계별 결과, 로거 최종 상태, QC·카메라 요약.
비밀번호와 원격 출력은 남기지 않는다. bag·결과 파일과 달리 보관 기간이 지나도 지우지 않는다.

뉴빌리티 쪽에서 볼 때:
    .venv/bin/python -m app.core.audit            # 최근 30건
    .venv/bin/python -m app.core.audit --limit 100
"""

import argparse
import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from app.inspection.flow import Run

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    client_ip TEXT NOT NULL,
    model TEXT NOT NULL,
    robot_ip TEXT NOT NULL,
    status TEXT NOT NULL,
    error TEXT NOT NULL DEFAULT '',
    logger_status TEXT NOT NULL DEFAULT '',
    logger_warning INTEGER NOT NULL DEFAULT 0,
    qc_ok INTEGER,
    qc_failed_items TEXT NOT NULL DEFAULT '[]',
    calib_counts TEXT NOT NULL DEFAULT '{}',
    cameras_without_video TEXT NOT NULL DEFAULT '[]',
    steps TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS runs_created_at ON runs(created_at);
"""


class AuditLog:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as conn:
            conn.executescript(_SCHEMA)
            # 시리얼 번호 열은 나중에 생겼다 (2026-12-11). 예전 DB에는 열을 더한다
            cols = {r[1] for r in conn.execute("PRAGMA table_info(runs)")}
            if "serial" not in cols:
                conn.execute("ALTER TABLE runs ADD COLUMN serial TEXT NOT NULL DEFAULT ''")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path, timeout=10)) as conn, conn:
            yield conn

    def record_start(self, run: Run) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO runs (id, created_at, client_ip, model, serial, robot_ip, status) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (run.id, run.created_at, run.client_ip, run.model_code, run.serial, run.robot_ip,
                 run.status.value),
            )

    def record_finish(self, run: Run) -> None:
        qc = run.qc_summary
        failed = [
            f"{sec['title']}: {item['label']}"
            for sec in (qc or {}).get("sections", []) for item in sec["items"] if item["ok"] is False
        ]
        no_video = [name for name, count in run.camera_counts.items() if count == 0]
        steps = [{"key": s.key, "status": s.status.value, "message": s.message} for s in run.steps]
        with self._lock, self._connect() as conn:
            conn.execute(
                """UPDATE runs SET finished_at=?, status=?, error=?, logger_status=?, logger_warning=?,
                   qc_ok=?, qc_failed_items=?, calib_counts=?, cameras_without_video=?, steps=?
                   WHERE id=?""",
                (run.finished_at, run.status.value, run.error, run.logger_status, int(run.logger_warning),
                 None if qc is None else int(qc["ok"]), json.dumps(failed, ensure_ascii=False),
                 json.dumps(run.calib_counts), json.dumps(no_video), json.dumps(steps, ensure_ascii=False),
                 run.id),
            )

    def recent(self, limit: int = 30) -> list[dict]:
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]


def _main() -> None:
    from app.core.settings import get_settings

    parser = argparse.ArgumentParser(description="점검 실행 기록 보기")
    parser.add_argument("--limit", type=int, default=30)
    args = parser.parse_args()
    for r in AuditLog(get_settings().data_dir / "audit.db").recent(args.limit):
        warn = "  [로거 경고]" if r["logger_warning"] else ""
        qc = {None: "QC 없음", 1: "QC 통과", 0: "QC 불합격"}[r["qc_ok"]]
        print(f"{r['created_at']}  {r['model']:3} {r['serial'] or '-':20} {r['robot_ip']:15}  접속 {r['client_ip']:15}  "
              f"{r['status']:9}  {qc}  로거 {r['logger_status'] or '-'}{warn}")
        if r["error"]:
            print(f"    {r['error']}")


if __name__ == "__main__":
    _main()
