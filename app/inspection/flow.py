"""자동 점검 흐름 (CLAUDE.md 5.2).

    1 로봇 연결 → 1-1 카메라 영상 녹화 → 2 QC → 3 로거 정지 → 4 토픽 확인 → 5 캘리 녹화
    → 6 녹화 확인 → 7 서버로 다운로드 → [정리] 8 로봇 bag 삭제 → 9 로거 재시작

- 카메라 녹화를 QC보다 먼저 한다. R3의 qc는 autonomy-perception-2d를 멈추는데, 이 서비스가
  일반 카메라 영상 토픽을 만들어서 qc 뒤에는 영상이 없다 (실제 R3 확인, 2026-12-09, 사용자 결정).
  QC는 로거 정지 전에 해야 한다 (QC의 Service Check가 로거 서비스 상태도 본다).
- 카메라 녹화(로봇에 bag을 만듦)를 시작한 뒤에는 어느 단계에서 실패·중지·연결 끊김이 일어나도
  8·9단계를 반드시 실행한다. 연결이 끊겼으면 다시 접속해서 정리한다.
- 카메라 녹화가 실패해도 QC와 캘리 녹화는 계속한다.
- 중지 요청은 진행 중인 단계만 취소한다. 정리 단계는 취소되지 않는다.
- QC 명령 자체가 실패(타임아웃 등)해도 녹화는 계속한다. QC와 캘리 녹화는 서로 독립이다.
"""

import asyncio
import json
import os
import re
import secrets
import sqlite3
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

from app.robot import commands
from app.results.bagconv import ConversionError, convert_db3_dir, extract_thumbnails
from app.results.calview import CALVIEW_FILE, build_calview
from app.core.models_config import RobotModel
from app.inspection.parsers import (
    parse_bag_topic_counts,
    parse_logger_status,
    parse_publisher_count,
    split_topic_blocks,
    strip_ansi,
)
from app.inspection.qc_parser import parse_qc_output
from app.core.settings import Settings
from app.robot.ssh import CommandTimeout, ConnectionLostError, PromptError, RobotSession, SSHLayerError

MAX_LOG_LINES = 5000
LOGGER_ERROR = "데이터 로거가 다시 켜지지 않았습니다. 뉴빌리티 담당자에게 바로 알려주세요."


class StepStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


class RunStatus(str, Enum):
    RUNNING = "running"
    DONE = "done"  # 흐름을 끝까지 마침 (QC 불합격 여부와는 별개)
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class Step:
    key: str
    title: str
    status: StepStatus = StepStatus.PENDING
    message: str = ""
    started_at: str | None = None
    finished_at: str | None = None


def _rfc3339(ns: int) -> str:
    """나노초 → 2026-12-07T05:00:00.123456789Z (Lichtblick의 time 주소 파라미터 형식)."""
    sec, nsec = divmod(ns, 1_000_000_000)
    return datetime.fromtimestamp(sec, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + f".{nsec:09d}Z"


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@dataclass
class Timings:
    """원격 명령 타임아웃 (초). 테스트에서 줄인다."""

    connect_check_idle: float = 30
    qc_idle: float = 90
    qc_total: float = 300
    logger_idle: float = 60
    publishers_idle: float = 60
    record_margin: float = 60  # 녹화 시간 + 이만큼 출력이 없어도 기다린다
    bag_info_idle: float = 60
    delete_idle: float = 30
    cleanup_reconnect_attempts: int = 3
    cleanup_reconnect_delay: float = 5
    # 점검 시작 때 꺼져 있던 서비스(perception-2d)를 켰으면 카메라 토픽이 나올 때까지 기다린다
    service_start_wait: float = 15


class StepFailed(Exception):
    """흐름을 멈추는 실패. message는 작업자에게 보여줄 문장이다."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass
class Run:
    id: str
    model_code: str
    model_label: str
    robot_ip: str
    client_ip: str
    created_at: str
    stamp: str  # 폴더 이름용 시각 YYYYMMDD-HHMMSS
    steps: list[Step]
    status: RunStatus = RunStatus.RUNNING
    error: str = ""
    finished_at: str | None = None
    log: list[str] = field(default_factory=list)
    qc_lines: list[str] = field(default_factory=list)  # ANSI 색상 포함 원본
    qc_summary: dict | None = None
    calib_counts: dict[str, int] = field(default_factory=dict)
    camera_counts: dict[str, int] = field(default_factory=dict)  # 카메라 name → 메시지 수
    logger_status: str = ""  # running / dead / failed / unknown, 정리 전이면 ""
    # 브라우저 뷰어용 MCAP: "calib"/"camera" → {"file": 파일명, "end": 마지막 메시지 시각(RFC3339)}
    viewer_files: dict[str, dict] = field(default_factory=dict)
    serial: str = ""  # 기체 시리얼 번호 (작업자 입력). 예전 결과에는 없다
    # 결과 PDF용 카메라 대표 프레임: 카메라 name → run 폴더 안 thumbs/ 의 파일명
    thumbnails: dict[str, str] = field(default_factory=dict)
    # 캘리 확인 3D 화면용 데이터 (run 폴더 안 파일명, app/results/calview.py). 만들지 못했으면 ""
    calview: str = ""
    stop_requested: bool = False
    version: int = 0
    _subscribers: list[asyncio.Queue] = field(default_factory=list, repr=False)

    def step(self, key: str) -> Step:
        return next(s for s in self.steps if s.key == key)

    @property
    def logger_warning(self) -> bool:
        """로거를 정지했는데 다시 켜진 것을 확인하지 못한 상태 (결과 화면 맨 위 빨간 경고).

        점검 중에는 일부러 꺼 둔 상태이므로, 정리까지 끝난 뒤에만 판정한다.
        """
        if self.finished_at is None:
            return False
        touched = self.step("logger_stop").status not in (StepStatus.PENDING, StepStatus.SKIPPED)
        return touched and self.logger_status != "running"

    def touch(self) -> None:
        self.version += 1
        for q in list(self._subscribers):
            if q.empty():
                q.put_nowait(self.version)

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=1)
        self._subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        if q in self._subscribers:
            self._subscribers.remove(q)

    def add_log(self, line: str) -> None:
        self.log.append(strip_ansi(line))
        if len(self.log) > MAX_LOG_LINES:
            del self.log[: len(self.log) - MAX_LOG_LINES]
        self.touch()

    @classmethod
    def from_dict(cls, data: dict) -> "Run":
        """result.json에서 되살린다 (서버를 다시 켜도 보관 기간 안의 결과를 볼 수 있게)."""
        steps = [
            Step(s["key"], s["title"], StepStatus(s["status"]), s.get("message", ""),
                 s.get("started_at"), s.get("finished_at"))
            for s in data["steps"]
        ]
        created = datetime.fromisoformat(data["created_at"])
        return cls(
            id=data["id"], model_code=data["model_code"], model_label=data["model_label"],
            robot_ip=data["robot_ip"], client_ip=data.get("client_ip", ""), created_at=data["created_at"],
            stamp=created.strftime("%Y%m%d-%H%M%S"), steps=steps, status=RunStatus(data["status"]),
            error=data.get("error", ""), finished_at=data.get("finished_at"),
            qc_lines=data.get("qc_lines", []), qc_summary=data.get("qc_summary"),
            calib_counts=data.get("calib_counts", {}), camera_counts=data.get("camera_counts", {}),
            logger_status=data.get("logger_status", ""), viewer_files=data.get("viewer_files", {}),
            thumbnails=data.get("thumbnails", {}), serial=data.get("serial", ""),
            calview=data.get("calview", ""),
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "model_code": self.model_code,
            "model_label": self.model_label,
            "serial": self.serial,
            "robot_ip": self.robot_ip,
            "client_ip": self.client_ip,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "status": self.status.value,
            "error": self.error,
            "steps": [
                {**s.__dict__, "status": s.status.value} for s in self.steps
            ],
            "qc_lines": self.qc_lines,
            "qc_summary": self.qc_summary,
            "calib_counts": self.calib_counts,
            "camera_counts": self.camera_counts,
            "viewer_files": self.viewer_files,
            "thumbnails": self.thumbnails,
            "calview": self.calview,
            "logger_status": self.logger_status,
            "logger_warning": self.logger_warning,
            "version": self.version,
        }


def new_run(model_code: str, model: RobotModel, robot_ip: str, client_ip: str, serial: str = "") -> Run:
    now = datetime.now().astimezone()
    return Run(
        id=secrets.token_urlsafe(16),
        model_code=model_code,
        model_label=model.label,
        robot_ip=robot_ip,
        serial=serial,
        client_ip=client_ip,
        created_at=now.isoformat(timespec="seconds"),
        stamp=now.strftime("%Y%m%d-%H%M%S"),
        steps=[
            Step("connect", "로봇 연결"),
            Step("camera", f"카메라 영상 녹화 ({model.camera_record_seconds}초)"),
            Step("qc", "QC 점검"),
            Step("logger_stop", "데이터 로거 정지"),
            Step("publishers", "토픽 확인"),
            Step("record", f"데이터 녹화 ({model.calib_record_seconds}초)"),
            Step("verify", "녹화 결과 확인"),
            Step("download", "결과 저장"),
            Step("bag_delete", "로봇 임시 파일 정리"),
            Step("logger_start", "데이터 로거 다시 켜기"),
        ],
    )


SessionOpener = Callable[[Settings, RobotModel, str], Awaitable[RobotSession]]


class Inspection:
    def __init__(self, run: Run, settings: Settings, model: RobotModel,
                 timings: Timings | None = None, open_session: SessionOpener = RobotSession.open):
        self.run = run
        self.settings = settings
        self.model = model
        self.t = timings or Timings()
        self._open_session = open_session
        self._session: RobotSession | None = None
        self._main_task: asyncio.Task | None = None
        self._needs_cleanup = False
        ip_tag = run.robot_ip.replace(".", "-")
        # 로봇 쪽 경로는 점검 시작 때 한 번만 정한다 (자정을 넘겨도 같은 경로)
        self.remote_calib = commands.remote_bag_path(model, f"cali_{run.stamp}")
        self.remote_camera = commands.remote_bag_path(model, f"cam_{run.stamp}")
        self.run_dir = settings.data_dir / "runs" / run.id
        self.local_calib = self.run_dir / f"cali_{ip_tag}_{run.stamp}"
        self.local_camera = self.run_dir / f"cam_{ip_tag}_{run.stamp}"

    # ── 외부에서 부르는 것 ────────────────────────────────────
    def request_stop(self) -> None:
        if self.run.status != RunStatus.RUNNING or self.run.stop_requested:
            return
        self.run.stop_requested = True
        self.run.add_log("[중지 요청] 진행 중인 단계를 멈추고 정리합니다.")
        if self._main_task is not None:
            self._main_task.cancel()

    async def execute(self) -> Run:
        run = self.run
        self._main_task = asyncio.create_task(self._main())
        # 결과 상태는 정리 단계까지 끝난 뒤에 바꾼다. 먼저 바꾸면 화면이 정리 도중에
        # "점검 완료"로 넘어간다 (실제 로봇 테스트에서 발견, 2026-12-09)
        try:
            await self._main_task
            outcome, error = RunStatus.DONE, ""
        except asyncio.CancelledError:
            outcome, error = RunStatus.CANCELLED, "작업자가 점검을 중지했습니다."
            if not run.stop_requested:
                # 서버 종료 등 바깥에서 취소된 경우에도 정리는 시도한다
                await self._finish(outcome, error)
                raise
        except StepFailed as exc:
            outcome, error = RunStatus.FAILED, exc.message
        except Exception as exc:  # 예상 못 한 오류도 정리는 한다
            outcome = RunStatus.FAILED
            error = getattr(exc, "user_message", "점검 중 오류가 발생했습니다. 뉴빌리티 담당자에게 문의하세요.")
            run.add_log(f"[오류] {type(exc).__name__}")
        await self._finish(outcome, error)
        return run

    async def _finish(self, outcome: RunStatus, error: str) -> None:
        run = self.run
        for step in run.steps:
            if step.status == StepStatus.RUNNING:
                self._end_step(step, StepStatus.FAILED, "중단됨")
        if self._needs_cleanup:
            await self._cleanup()
        for step in run.steps:
            if step.status == StepStatus.PENDING:
                step.status = StepStatus.SKIPPED
        if self._session is not None:
            await self._session.close()
            self._session = None
        run.finished_at = _now()
        run.status, run.error = outcome, error
        if run.logger_warning and run.status == RunStatus.DONE:
            run.status = RunStatus.FAILED
            run.error = LOGGER_ERROR
        self._write_result()
        run.touch()

    # ── 단계 도우미 ───────────────────────────────────────────
    def _begin_step(self, key: str) -> Step:
        step = self.run.step(key)
        step.status = StepStatus.RUNNING
        step.started_at = _now()
        self.run.add_log(f"=== {step.title} ===")
        return step

    def _end_step(self, step: Step, status: StepStatus, message: str = "") -> None:
        step.status = status
        step.message = message
        step.finished_at = _now()
        if message:
            self.run.add_log(f"  → {message}")
        self.run.touch()

    async def _step(self, key: str, body: Callable[[Step], Awaitable[str | None]]) -> None:
        """단계를 실행한다. 실패하면 step을 failed로 남기고 StepFailed를 올린다."""
        step = self._begin_step(key)
        try:
            message = await body(step)
        except StepFailed as exc:
            self._end_step(step, StepStatus.FAILED, exc.message)
            raise
        except SSHLayerError as exc:
            self._end_step(step, StepStatus.FAILED, exc.user_message)
            raise StepFailed(exc.user_message) from exc
        self._end_step(step, StepStatus.DONE, message or "")

    async def _remote(self, command: str, idle: float, **kwargs):
        assert self._session is not None
        return await self._session.run(command, on_line=self.run.add_log, idle_timeout=idle, **kwargs)

    # ── 1~7단계 ──────────────────────────────────────────────
    async def _main(self) -> None:
        await self._step("connect", self._connect)
        self._needs_cleanup = True  # 여기서부터 로봇에 bag을 만든다
        # 앞서 다른 qc가 perception-2d를 멈춰 두었으면 카메라 영상이 안 나온다 (실제 R3, 2026-12-11)
        if await self._ensure_services("점검 시작"):
            await asyncio.sleep(self.t.service_start_wait)
        await self._step_camera()
        await self._step_qc()
        await self._step("logger_stop", self._logger_stop)
        await self._step("publishers", self._publishers)
        await self._step("record", self._record)
        await self._step("verify", self._verify)
        await self._step("download", self._download)

    async def _step_camera(self) -> None:
        """카메라 녹화. 실패해도 흐름은 계속한다(연결이 끊긴 경우만 멈춘다)."""
        try:
            await self._step("camera", self._camera)
        except StepFailed as exc:
            if isinstance(exc.__cause__, ConnectionLostError):
                raise
            self.run.add_log("[계속] 카메라 녹화는 실패했지만 QC와 데이터 녹화를 계속합니다.")

    async def _connect(self, step: Step) -> str:
        self._session = await self._open_session(self.settings, self.model, self.run.robot_ip)
        result = await self._remote(commands.connect_check(), self.t.connect_check_idle)
        if "__ok__" not in result.output:
            raise StepFailed("로봇 응답을 확인하지 못했습니다.")
        return "연결됨"

    def _parse_states(self, output: str) -> dict[str, str]:
        return {m["unit"]: m["state"] for m in commands.SERVICE_STATE_RE.finditer(output)}

    async def _ensure_services(self, when: str) -> bool:
        """평소 켜져 있어야 하는 서비스(R3 perception-2d)가 꺼져 있으면 켠다. 켰으면 True.
        실패해도 흐름은 계속한다(상세 로그에만 남긴다)."""
        services = self.model.ensure_active_services
        if not services:
            return False
        try:
            await self._ensure_session()
            states = self._parse_states(
                (await self._remote(commands.services_state(services), self.t.logger_idle)).output)
            off = [s for s in services if states.get(s) not in ("active", "activating")]
            if not off:
                return False
            self.run.add_log(f"[{when}] 꺼져 있는 서비스를 켭니다: {', '.join(off)}")
            states = self._parse_states(
                (await self._remote(commands.services_start(off), self.t.logger_idle)).output)
        except SSHLayerError as exc:
            self.run.add_log(f"[주의] 서비스를 확인·켜기 못했습니다: {exc.user_message}")
            return False
        still_off = [s for s in off if states.get(s) not in ("active", "activating")]
        if still_off:
            self.run.add_log(f"[주의] 켰지만 실행 중이 아닙니다: {', '.join(still_off)}")
        return True

    async def _step_qc(self) -> None:
        await self._run_qc()
        # R3 qc가 멈춘 perception-2d를 다시 켠다. qc가 중지·연결 끊김으로 여기까지 못 오면 정리 단계에서 켠다
        await self._ensure_services("QC 뒤")

    async def _run_qc(self) -> None:
        step = self._begin_step("qc")
        try:
            result = await self._remote(
                commands.qc(self.model), self.t.qc_idle, total_timeout=self.t.qc_total,
                stop_when=re.compile(self.model.qc_end_pattern),
            )
        except (CommandTimeout, PromptError) as exc:
            # QC 명령이 끝까지 못 가도 캘리 녹화는 계속한다
            self._end_step(step, StepStatus.FAILED, exc.user_message)
            return
        except SSHLayerError as exc:
            self._end_step(step, StepStatus.FAILED, exc.user_message)
            raise StepFailed(exc.user_message) from exc
        # 첫 섹션 구분선(=====) 앞의 잡음(빈 줄, 셸 안내문 등)은 결과에서 뺀다
        start = next((i for i, l in enumerate(result.lines) if strip_ansi(l).strip().startswith("=====")), 0)
        self.run.qc_lines = result.lines[start:]
        summary = parse_qc_output(result.lines, self.model.qc_exempt_services)
        self.run.qc_summary = summary.to_dict()
        if not result.stopped_early:
            self._end_step(step, StepStatus.FAILED, "QC 결과를 끝까지 받지 못했습니다.")
        elif summary.ok:
            self._end_step(step, StepStatus.DONE, "QC 통과")
        else:
            # 불합격은 흐름 실패가 아니다. 결과 화면에서 보여준다
            self._end_step(step, StepStatus.DONE, f"QC 불합격 항목 {len(summary.failed_items)}개")

    async def _logger_stop(self, step: Step) -> str:
        result = await self._remote(commands.logger_stop(self.model), self.t.logger_idle)
        if result.exit_status != 0:
            raise StepFailed("데이터 로거를 정지하지 못했습니다.")
        return "정지됨"

    async def _publishers(self, step: Step) -> str:
        topics = self.model.calib_topics
        result = await self._remote(commands.check_publishers(topics), self.t.publishers_idle)
        blocks = split_topic_blocks(result.output)
        missing = [t for t in topics if parse_publisher_count(blocks.get(t, "")) == 0]
        if missing:
            raise StepFailed(
                "토픽 데이터가 나오지 않습니다. 로봇이 정상 부팅됐는지 확인하세요. "
                f"({', '.join(missing)})"
            )
        return "정상"

    async def _record(self, step: Step) -> str:
        seconds = self.model.calib_record_seconds
        result = await self._remote(
            commands.record(self.model, self.remote_calib, self.model.calib_topics, seconds),
            seconds + self.t.record_margin,
        )
        if result.exit_status != 0:
            raise StepFailed("데이터 녹화에 실패했습니다.")
        return "녹화 완료"

    async def _bag_counts(self, path: str, topics: list[str]) -> dict[str, int]:
        result = await self._remote(commands.bag_info(self.model, path), self.t.bag_info_idle)
        if result.exit_status != 0:
            raise StepFailed("녹화 파일을 읽지 못했습니다.")
        return parse_bag_topic_counts(result.output, topics)

    async def _verify(self, step: Step) -> str:
        counts = await self._bag_counts(self.remote_calib, self.model.calib_topics)
        self.run.calib_counts = counts
        empty = [t for t, c in counts.items() if c == 0]
        if empty:
            # 메시지 0개면 데이터가 안 넘어온 것이므로 실패 (사용자 결정, OPEN_QUESTIONS A7)
            raise StepFailed(f"녹화된 데이터가 없습니다: {', '.join(empty)}")
        return ", ".join(f"{t} {c}개" for t, c in counts.items())

    async def _camera(self, step: Step) -> str:
        seconds = self.model.camera_record_seconds
        topics = self.model.camera_topics()
        result = await self._remote(
            commands.record(self.model, self.remote_camera, topics, seconds),
            seconds + self.t.record_margin,
        )
        if result.exit_status != 0:
            raise StepFailed("카메라 영상 녹화에 실패했습니다.")
        counts = await self._bag_counts(self.remote_camera, topics)
        self.run.camera_counts = {
            cam.name: counts[topic] for cam, topic in zip(self.model.cameras, topics)
        }
        # 영상이 없는 카메라는 흐름 실패가 아니라 카메라 이상 신호로 결과에 표시한다
        no_video = [cam.label for cam in self.model.cameras if self.run.camera_counts[cam.name] == 0]
        return f"영상 없음: {', '.join(no_video)}" if no_video else f"카메라 {len(self.model.cameras)}대 영상 확인"

    async def _download(self, step: Step) -> str:
        assert self._session is not None
        await self._session.download(self.remote_calib, self.local_calib)
        bags = [("calib", self.local_calib)]
        # 카메라 녹화가 실패했으면 받을 카메라 bag이 없다
        if self.run.step("camera").status == StepStatus.DONE:
            await self._session.download(self.remote_camera, self.local_camera)
            bags.append(("camera", self.local_camera))
        # 브라우저 뷰어용 MCAP으로 바꾼다. 실패해도 bag은 서버에 있으므로 점검 실패로 보지 않는다
        failed = []
        for kind, bag_dir in bags:
            out = self.run_dir / f"{bag_dir.name}.mcap"
            try:
                result = await asyncio.to_thread(convert_db3_dir, bag_dir, out)
            except ConversionError as exc:
                self.run.add_log(f"[변환 실패] {bag_dir.name}: {exc}")
                failed.append(kind)
                continue
            if result.skipped_topics:
                self.run.add_log(f"[변환] 정의가 없어 뺀 토픽: {', '.join(result.skipped_topics)}")
            self.run.viewer_files[kind] = {"file": out.name, "end": _rfc3339(result.end_ns)}
        # 캘리 확인 3D 화면용 데이터. 실패해도 점검 실패로 보지 않는다 (Lichtblick 보기는 그대로 된다)
        try:
            await asyncio.to_thread(
                build_calview, self.local_calib, list(self.model.calib_topics), self.run_dir / CALVIEW_FILE
            )
            self.run.calview = CALVIEW_FILE
        except (ConversionError, OSError, sqlite3.Error) as exc:
            self.run.add_log(f"[캘리 3D 데이터 실패] {exc}")
        topics = dict(zip(self.model.camera_topics(), (cam.name for cam in self.model.cameras)))
        try:
            self.run.thumbnails = await asyncio.to_thread(
                extract_thumbnails, self.local_camera, topics, self.run_dir / "thumbs"
            )
        except (ConversionError, OSError) as exc:
            self.run.add_log(f"[썸네일 실패] {exc}")
        if failed:
            return "서버에 저장됨 (화면 보기용 변환 일부 실패)"
        return "서버에 저장됨"

    # ── 8·9단계: 무조건 정리 ─────────────────────────────────
    async def _ensure_session(self) -> RobotSession:
        """정리용 세션. 기존 연결이 살아 있으면 쓰고, 끊겼으면 다시 접속한다."""
        if self._session is not None:
            try:
                await self._session.run(commands.connect_check(), idle_timeout=self.t.connect_check_idle)
                return self._session
            except SSHLayerError:
                await self._session.close()
                self._session = None
        last: SSHLayerError | None = None
        for attempt in range(self.t.cleanup_reconnect_attempts):
            if attempt:
                await asyncio.sleep(self.t.cleanup_reconnect_delay)
            try:
                self.run.add_log("[정리] 로봇에 다시 연결합니다.")
                self._session = await self._open_session(self.settings, self.model, self.run.robot_ip)
                return self._session
            except SSHLayerError as exc:
                last = exc
        assert last is not None
        raise last

    async def _cleanup(self) -> None:
        # qc 도중 중지·연결 끊김이면 qc가 멈춘 서비스가 아직 꺼져 있다
        if self.run.step("qc").status != StepStatus.PENDING:
            try:
                await self._ensure_services("정리")
            except Exception:  # 정리의 나머지(bag 삭제, 로거 재시작)는 반드시 해야 한다
                self.run.add_log("[주의] 서비스 켜기 중 오류")
        delete = self._begin_step("bag_delete")
        try:
            await self._ensure_session()
            result = await self._remote(
                commands.delete_bags(self.model, [self.remote_calib, self.remote_camera]),
                self.t.delete_idle,
            )
            if "__DONE__" not in result.output or "__EXISTS__" in result.output:
                self._end_step(delete, StepStatus.FAILED, "로봇의 임시 파일이 남아 있습니다.")
            else:
                self._end_step(delete, StepStatus.DONE, "삭제됨")
        except SSHLayerError as exc:
            self._end_step(delete, StepStatus.FAILED, exc.user_message)

        start = self._begin_step("logger_start")
        try:
            await self._ensure_session()
            result = await self._remote(commands.logger_start_and_status(self.model), self.t.logger_idle)
            self.run.logger_status = parse_logger_status(result.output)
        except SSHLayerError as exc:
            self.run.logger_status = "unknown"
            self._end_step(start, StepStatus.FAILED, exc.user_message)
            return
        if self.run.logger_status == "running":
            self._end_step(start, StepStatus.DONE, "active (running)")
        else:
            self._end_step(start, StepStatus.FAILED, f"로거 상태: {self.run.logger_status}")

    def _write_result(self) -> None:
        """결과(result.json)와 상세 로그(log.txt)를 서버에 남긴다. 상세 로그는 브라우저로 보내지 않는다."""
        self.run_dir.mkdir(parents=True, exist_ok=True)
        for name, content in (
            ("result.json", json.dumps(self.run.to_dict(), ensure_ascii=False, indent=1)),
            ("log.txt", "\n".join(self.run.log) + "\n"),
        ):
            fd, tmp = tempfile.mkstemp(dir=self.run_dir, prefix=f".{name}.")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(content)
            os.replace(tmp, self.run_dir / name)
