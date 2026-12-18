"""앞단 요청을 가져와 실행하고, 진행 상황과 결과를 앞단에 올린다.

worker_api 동작 (apps_script/worker_api/Code.gs):
  claim                       → {"job": {...} | null}   대기 중인 요청 하나를 "가져감"으로 바꿔 준다
  update  job_id, progress    → {"stop": bool}          진행 상황. 작업자가 [중지]를 눌렀으면 stop=true
  finish  job_id, status, message, result, pdf_base64, pdf_name
                              → {}                      끝(완료·실패·거절). PDF는 드라이브에 저장된다

앞단에는 작업자가 볼 내용만 보낸다. 로봇 IP, 상세 로그, 서버 경로, QC 원본은 보내지 않는다(원본은 PDF에 있다).
"""

import asyncio
import base64
import logging
from datetime import datetime

from app.core.models_config import ModelsConfig, RobotModel
from app.core.settings import Settings
from app.core.validation import InputError
from app.inspection.flow import Run, RunStatus
from app.inspection.manager import InspectionManager
from app.relay.client import FrontClient, FrontError
from app.relay.jobs import JobRejected, RemoteJob, SeenJobs, verify_job
from app.relay.ratelimit import RateLimiter
from app.results.calview import calview_label
from app.results.report import build_report, report_filename
from app.robot.robot_list import DEFAULT_MODEL, NOT_REGISTERED, RobotDirectory

log = logging.getLogger(__name__)

PROGRESS_MIN_INTERVAL_SEC = 2.0


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")

FINISH_ATTEMPTS = 5
FINISH_RETRY_DELAY_SEC = 10.0


def front_result(run: Run, model: RobotModel) -> dict:
    """앞단 화면에 보여줄 내용만 고른다."""
    return {
        "status": run.status.value,
        "error": run.error,
        "model_label": run.model_label,
        "serial": run.serial,
        "created_at": run.created_at,
        "finished_at": run.finished_at,
        "steps": [{"key": s.key, "title": s.title, "status": s.status.value, "message": s.message}
                  for s in run.steps],
        "qc_summary": run.qc_summary,
        "calib_counts": run.calib_counts,
        # 카메라는 화면 이름으로 (녹화 전이면 빈 목록)
        "cameras": [{"label": cam.label, "count": run.camera_counts[cam.name]}
                    for cam in model.cameras if cam.name in run.camera_counts],
        "logger_status": run.logger_status,
        "logger_warning": run.logger_warning,
        "calview_label": calview_label(run),  # 캘리 캡처 그림 아래 글자 (시리얼 · 기종 · 시각)
    }


class RelayWorker:
    def __init__(self, settings: Settings, manager: InspectionManager, robots: RobotDirectory,
                 models_config: ModelsConfig, client: FrontClient | None = None,
                 progress_interval: float = PROGRESS_MIN_INTERVAL_SEC,
                 finish_retry_delay: float = FINISH_RETRY_DELAY_SEC):
        if not settings.relay_enabled:
            raise ValueError("앞단 연동 설정(FRONT_API_URL, FRONT_API_TOKEN, JOB_SIGNING_KEY)이 없습니다")
        if len(settings.job_signing_key.get_secret_value()) < 32:
            raise ValueError("JOB_SIGNING_KEY는 32자 이상이어야 합니다")
        self.settings = settings
        self.manager = manager
        self.robots = robots
        self.models_config = models_config
        self.client = client or FrontClient(settings.front_api_url, settings.front_api_token)
        self.seen = SeenJobs(settings.data_dir / "relay_seen.json", keep_sec=86400)
        self.limiter = RateLimiter(settings.front_rate_limit, settings.front_rate_window_sec)
        self.progress_interval = progress_interval
        self.finish_retry_delay = finish_retry_delay
        self._handlers: set[asyncio.Task] = set()
        self._starting = 0  # 가져왔지만 아직 점검을 시작하지 않은 요청 수 (칸 계산에 넣는다)
        self._fail_logged = False
        # 상태 표시용 (app/core/status.py): 앞단에 마지막으로 닿은 시각, 지금 닿지 않으면 그 이유
        self.last_contact_at: str | None = None
        self.front_error: str = ""

    # ── 가져오기 ─────────────────────────────────────────────
    async def run_forever(self) -> None:
        while True:
            try:
                await self.poll_once()
                self.front_error = ""
                if self._fail_logged:
                    log.info("relay: front reachable again")
                    self._fail_logged = False
            except FrontError as exc:
                self.front_error = str(exc)[:200]
                # 인터넷이 끊기면 몇 초마다 같은 오류가 나므로 처음 한 번만 남긴다
                if not self._fail_logged:
                    log.warning("relay: %s", exc)
                    self._fail_logged = True
            except Exception:
                log.exception("relay: poll failed")
            await asyncio.sleep(self.settings.front_poll_sec)

    async def poll_once(self) -> bool:
        """요청 하나를 가져와 처리를 시작한다. 가져왔으면 True."""
        # 여유가 없으면 가져가지 않는다. 앞단에서 대기 상태로 남아 있다가 다음에 가져간다
        if self._starting or not self.manager.has_capacity:
            return False
        data = await self.client.call("claim")
        self.last_contact_at = _now_iso()
        raw = data.get("job")
        if not raw:
            return False
        self._starting += 1
        task = asyncio.create_task(self._handle(raw))
        self._handlers.add(task)
        task.add_done_callback(self._handlers.discard)
        return True

    async def drain(self, timeout: float = 60) -> None:
        """서버를 끌 때, 끝난 점검의 결과 올리기를 잠시 기다린다."""
        if self._handlers:
            await asyncio.wait(list(self._handlers), timeout=timeout)

    # ── 처리 ─────────────────────────────────────────────────
    async def _handle(self, raw: dict) -> None:
        job_id = raw.get("id") if isinstance(raw, dict) and isinstance(raw.get("id"), str) else None
        try:
            job = verify_job(raw, self.settings.job_signing_key, self.settings.allowed_email_domain,
                             self.settings.job_max_age_sec, self.seen)
            run = await self._start(job)
        except JobRejected as exc:
            self._starting -= 1
            log.warning("relay: rejected job %s: %s", job_id, exc.reason)
            if job_id:
                await self._finish(job_id, "rejected", exc.message)
            return
        except BaseException:
            self._starting -= 1
            raise
        self._starting -= 1
        log.info("relay: job %s → run %s", job.id, run.id)
        await self._follow(job, run)

    async def _start(self, job: RemoteJob) -> Run:
        if not self.limiter.allow(job.email):
            raise JobRejected("점검 요청이 너무 많습니다. 잠시 뒤 다시 시도하세요.", "rate limited")
        try:
            entry = await self.robots.lookup(job.serial)
        except InputError as exc:
            raise JobRejected(str(exc), "bad serial") from None
        if entry is None or not entry.ip:
            raise JobRejected(NOT_REGISTERED, "not registered")
        if not self._role_may_check(job.role, job.serial):
            raise JobRejected("이 계정으로 점검할 수 없는 기체입니다. 뉴빌리티 담당자에게 문의하세요.", "role")
        try:
            # 실행 기록의 접속 칸에는 앞단 계정을 남긴다 (누가 요청했는지)
            return self.manager.start(entry.model or DEFAULT_MODEL, entry.ip, f"front:{job.email}", job.serial)
        except InputError as exc:  # 이미 점검 중, 서버 바쁨 등
            raise JobRejected(str(exc), type(exc).__name__) from None

    def _role_may_check(self, role: str, serial: str) -> bool:
        # VD 공용 계정도 목록의 모든 기체를 점검할 수 있다 (사용자 결정, 2026-12-18)
        return role in ("staff", "vd")

    async def _follow(self, job: RemoteJob, run: Run) -> None:
        """끝날 때까지 진행 상황을 올리고, 작업자의 중지 요청을 전달한다."""
        queue = run.subscribe()
        last_sent = -1
        try:
            while run.status == RunStatus.RUNNING:
                if run.version != last_sent:
                    last_sent = run.version
                    await self._update(job.id, run)
                try:
                    await asyncio.wait_for(queue.get(), timeout=10)
                except asyncio.TimeoutError:
                    await self._update(job.id, run)  # 변화가 없어도 중지 요청을 확인한다
                await asyncio.sleep(self.progress_interval)
        finally:
            run.unsubscribe(queue)
        await self.manager.wait(run.id)
        await self._finish(job.id, run.status.value, run.error, run)

    async def _update(self, job_id: str, run: Run) -> None:
        try:
            progress = front_result(run, self.models_config.models[run.model_code])
            data = await self.client.call("update", job_id=job_id, progress=progress)
        except FrontError as exc:
            log.warning("relay: update %s failed: %s", job_id, exc)
            return
        if data.get("stop") and not run.stop_requested:
            log.info("relay: stop requested from front for %s", job_id)
            self.manager.stop(run.id)

    async def _finish(self, job_id: str, status: str, message: str, run: Run | None = None) -> None:
        payload = {"job_id": job_id, "status": status, "message": message}
        if run is not None:
            model = self.models_config.models[run.model_code]
            payload["result"] = front_result(run, model)
            try:
                # 앞단용 PDF에는 로봇 IP를 넣지 않는다 (사용자 결정, 2026-12-18)
                pdf = await asyncio.to_thread(build_report, run, model, self.manager.runs_dir / run.id, False)
                payload["pdf_base64"] = base64.b64encode(pdf).decode("ascii")
                payload["pdf_name"] = report_filename(run, include_ip=False)
            except Exception:  # PDF가 없어도 결과는 올린다
                log.exception("relay: report failed for %s", run.id)
            # 캘리 확인 3D 화면용 데이터 (front가 three.js로 보여 준다). 로봇 IP·경로는 들어 있지 않다
            if run.calview:
                try:
                    data = await asyncio.to_thread((self.manager.runs_dir / run.id / run.calview).read_bytes)
                    payload["calview_base64"] = base64.b64encode(data).decode("ascii")
                except OSError:
                    log.exception("relay: calview read failed for %s", run.id)
        for attempt in range(1, FINISH_ATTEMPTS + 1):
            try:
                await self.client.call("finish", **payload)
                return
            except FrontError as exc:
                log.warning("relay: finish %s failed (%d/%d): %s", job_id, attempt, FINISH_ATTEMPTS, exc)
                if attempt < FINISH_ATTEMPTS:
                    await asyncio.sleep(self.finish_retry_delay)
