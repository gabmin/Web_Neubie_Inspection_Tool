"""점검 작업 관리. 점검은 서버 작업으로 돌고, 브라우저를 닫아도 정리까지 끝난다 (CLAUDE.md 5.2).

- 같은 로봇 IP로 동시에 두 점검을 돌리지 않는다.
- 서버 전체 동시 점검 수를 제한한다 (CLAUDE.md 7.3 남용 방지).
- 시작과 끝을 실행 기록(app/core/audit.py)에 남긴다.
- 보관 기간(settings.retention_hours)이 지난 bag·결과 파일은 지운다. 실행 기록은 남긴다.
- 서버를 다시 켜면 보관 기간 안의 결과(result.json)를 다시 읽어 화면에서 볼 수 있게 한다.
"""

import asyncio
import json
import logging
import shutil
from datetime import datetime, timedelta

from app.core.audit import AuditLog
from app.inspection.flow import Inspection, Run, RunStatus, Timings, new_run
from app.core.models_config import ModelsConfig
from app.core.settings import Settings
from app.core.validation import InputError, validate_model_code, validate_robot_ip

log = logging.getLogger(__name__)


class RobotBusy(InputError):
    pass


class ServerBusy(InputError):
    pass


class InspectionManager:
    def __init__(self, settings: Settings, models_config: ModelsConfig, timings: Timings | None = None,
                 inspection_factory=Inspection):
        self.settings = settings
        self.models_config = models_config
        self.timings = timings
        self._factory = inspection_factory
        self.audit = AuditLog(settings.data_dir / "audit.db")
        self.runs: dict[str, Run] = {}
        self._inspections: dict[str, Inspection] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._busy_ips: set[str] = set()
        self._load_saved_runs()

    @property
    def runs_dir(self):
        return self.settings.data_dir / "runs"

    def start(self, model_code: str, robot_ip: str, client_ip: str, serial: str = "") -> Run:
        model_code = validate_model_code(model_code, list(self.models_config.models))
        robot_ip = validate_robot_ip(robot_ip)
        # 같은 로봇 IP로 두 점검이 동시에 돌지 않게 잠근다
        if robot_ip in self._busy_ips:
            raise RobotBusy("이 로봇은 이미 점검 중입니다. 진행 중인 점검이 끝난 뒤 다시 시도하세요.")
        if len(self._tasks) >= self.settings.max_concurrent_runs:
            raise ServerBusy("지금 진행 중인 점검이 많습니다. 잠시 뒤 다시 시도하세요.")
        model = self.models_config.models[model_code]
        run = new_run(model_code, model, robot_ip, client_ip, serial)
        inspection = self._factory(run, self.settings, model, timings=self.timings)
        self.audit.record_start(run)
        self._busy_ips.add(robot_ip)
        self.runs[run.id] = run
        self._inspections[run.id] = inspection

        async def _job():
            try:
                await inspection.execute()
            finally:
                try:
                    self.audit.record_finish(run)
                except Exception:  # 기록 실패가 정리 흐름을 막으면 안 된다
                    log.exception("audit record_finish failed for %s", run.id)
                self._busy_ips.discard(robot_ip)
                self._inspections.pop(run.id, None)
                self._tasks.pop(run.id, None)

        self._tasks[run.id] = asyncio.create_task(_job())
        return run

    @property
    def has_capacity(self) -> bool:
        return len(self._tasks) < self.settings.max_concurrent_runs

    def get(self, run_id: str) -> Run | None:
        return self.runs.get(run_id)

    def stop(self, run_id: str) -> bool:
        inspection = self._inspections.get(run_id)
        if inspection is None:
            return False
        inspection.request_stop()
        return True

    async def wait(self, run_id: str) -> Run:
        task = self._tasks.get(run_id)
        if task is not None:
            await task
        return self.runs[run_id]

    async def shutdown(self) -> None:
        """서버 종료 때 진행 중인 점검을 끝까지(정리 포함) 기다린다."""
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)

    # ── 보관 기간 ────────────────────────────────────────────
    def _expired(self, run: Run, now: datetime) -> bool:
        if run.status == RunStatus.RUNNING or run.finished_at is None:
            return False
        finished = datetime.fromisoformat(run.finished_at)
        return now - finished > timedelta(hours=self.settings.retention_hours)

    def _load_saved_runs(self) -> None:
        if not self.runs_dir.is_dir():
            return
        for result in self.runs_dir.glob("*/result.json"):
            try:
                run = Run.from_dict(json.loads(result.read_text(encoding="utf-8")))
            except (ValueError, KeyError, OSError):
                log.warning("cannot read %s", result)
                continue
            # 서버가 꺼질 때 진행 중이던 점검은 정리까지 기다렸으므로 여기 남지 않는다
            if run.status != RunStatus.RUNNING and run.id == result.parent.name:
                self.runs[run.id] = run
        self.cleanup_expired()

    def cleanup_expired(self, now: datetime | None = None) -> list[str]:
        """보관 기간이 지난 점검의 bag·MCAP·결과 파일을 지우고 화면에서도 뺀다."""
        now = now or datetime.now().astimezone()
        removed = []
        for run_id, run in list(self.runs.items()):
            if self._expired(run, now):
                shutil.rmtree(self.runs_dir / run_id, ignore_errors=True)
                del self.runs[run_id]
                removed.append(run_id)
        # 기록에 없는 남은 폴더(결과 파일을 못 쓴 채 끝난 경우 등)도 보관 기간이 지나면 지운다
        if self.runs_dir.is_dir():
            limit = now - timedelta(hours=self.settings.retention_hours)
            for folder in self.runs_dir.iterdir():
                if folder.name in self.runs or not folder.is_dir():
                    continue
                mtime = datetime.fromtimestamp(folder.stat().st_mtime).astimezone()
                if mtime < limit:
                    shutil.rmtree(folder, ignore_errors=True)
                    removed.append(folder.name)
        return removed

    async def run_cleanup_loop(self, interval_sec: float = 600) -> None:
        while True:
            await asyncio.sleep(interval_sec)
            try:
                removed = await asyncio.to_thread(self.cleanup_expired)
                if removed:
                    log.info("retention: removed %d runs", len(removed))
            except Exception:
                log.exception("retention cleanup failed")
