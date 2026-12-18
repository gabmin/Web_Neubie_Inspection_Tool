"""점검 서버(사무실 PC). 화면·열린 포트 없이, 앞단(Apps Script)에서 요청을 가져와 점검하고 결과를 올린다.

실행: .venv/bin/python -m app.main   (systemd 사용자 서비스 vdcheck, docs/INSTALL.md)

- 앞단 연동 설정(.env의 FRONT_API_URL, FRONT_API_TOKEN, JOB_SIGNING_KEY)이 없으면 켜지지 않는다.
- 서버는 밖으로만 연결한다(worker_api, 로봇 목록, bastion). 받는 포트가 없다.
- 끌 때(SIGTERM·Ctrl+C) 새 요청은 더 가져오지 않고, 진행 중인 점검은 정리 단계(bag 삭제·로거 재시작)까지 끝낸 뒤
  결과를 올리고 끝난다. systemd의 TimeoutStopSec는 이보다 넉넉해야 한다.
"""

import asyncio
import logging
import signal
import sys
from datetime import datetime

from app.core.models_config import ModelsConfig, get_models_config
from app.core.settings import Settings, get_settings
from app.core.status import STATUS_FILE, build_status, mark_stopped, write_status
from app.inspection.manager import InspectionManager
from app.relay.worker import RelayWorker
from app.robot.robot_list import DEFAULT_MODEL, MODEL_ALIASES, RobotDirectory

log = logging.getLogger("app")


class ServiceConfigError(RuntimeError):
    """설정이 잘못돼 서버를 켤 수 없다."""


def _setup_logging() -> None:
    # 앱 자체 로그(로봇 목록 갱신, 보관 기간 정리, 앞단 연결 등)를 INFO부터 서버 로그(journalctl)에 남긴다.
    # 원격 출력·비밀번호는 여기로 오지 않는다 (상세 로그는 data/runs/<id>/log.txt)
    if not log.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s: %(name)s: %(message)s"))
        log.addHandler(handler)
        log.setLevel(logging.INFO)


def build_service(settings: Settings, models_config: ModelsConfig,
                  manager: InspectionManager | None = None) -> tuple[InspectionManager, RobotDirectory, RelayWorker]:
    """설정을 검사하고 구성 요소를 만든다. 잘못됐으면 점검을 받기 전에 바로 죽는다."""
    if not settings.relay_enabled:
        raise ServiceConfigError("앞단 연동 설정이 없습니다: .env의 FRONT_API_URL, FRONT_API_TOKEN, JOB_SIGNING_KEY")
    # 시트의 기체 종류가 가리키는 기종이 config/models.yaml에 모두 있어야 한다
    missing = ({DEFAULT_MODEL} | set(MODEL_ALIASES.values())) - set(models_config.models)
    if missing:
        raise ServiceConfigError(f"config/models.yaml에 기종이 없습니다: {sorted(missing)}")
    manager = manager or InspectionManager(settings, models_config)
    robots = RobotDirectory(
        settings.robot_list_path, settings.data_dir / "robots.json",
        settings.robot_list_url, settings.robot_list_token, settings.robot_list_refresh_sec,
    )
    relay = RelayWorker(settings, manager, robots, models_config)
    return manager, robots, relay


STATUS_INTERVAL_SEC = 3


async def _status_loop(manager: InspectionManager, robots: RobotDirectory, relay: RelayWorker,
                       stop: asyncio.Event, interval: float = STATUS_INTERVAL_SEC) -> None:
    """data/status.json을 몇 초마다 새로 쓴다 (이 PC의 상단바 상태 아이콘용, app/core/status.py)."""
    path = manager.settings.data_dir / STATUS_FILE
    started_at = datetime.now().astimezone().isoformat(timespec="seconds")
    while True:
        try:
            data = build_status(manager, robots, relay, started_at)
            data["stopping"] = stop.is_set()  # 끄는 중: 진행 중인 점검 정리를 기다리는 동안
            write_status(path, data)
        except Exception:
            log.exception("status file write failed")
        await asyncio.sleep(interval)


async def serve(manager: InspectionManager, robots: RobotDirectory, relay: RelayWorker,
                stop: asyncio.Event, status_interval: float = STATUS_INTERVAL_SEC) -> None:
    """stop이 켜질 때까지 요청을 가져오고, 끝나면 진행 중인 점검을 정리까지 마친다."""
    status = asyncio.create_task(_status_loop(manager, robots, relay, stop, status_interval))
    loops = [
        asyncio.create_task(manager.run_cleanup_loop()),
        asyncio.create_task(robots.run_refresh_loop()),
        asyncio.create_task(relay.run_forever()),
    ]
    log.info("service: started (polling front every %ss)", relay.settings.front_poll_sec)
    try:
        await stop.wait()
    finally:
        log.info("service: stopping; finishing running inspections")
        for task in loops:  # 새 요청은 더 가져오지 않는다
            task.cancel()
        await asyncio.gather(*loops, return_exceptions=True)
        # 진행 중인 점검은 정리 단계까지 끝내고, 결과 올리기를 기다린다
        await manager.shutdown()
        await relay.drain()
        status.cancel()
        await asyncio.gather(status, return_exceptions=True)
        mark_stopped(manager.settings.data_dir / STATUS_FILE)
        log.info("service: stopped")


async def _main() -> None:
    manager, robots, relay = build_service(get_settings(), get_models_config())
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await serve(manager, robots, relay, stop)


def main() -> None:
    _setup_logging()
    try:
        asyncio.run(_main())
    except ServiceConfigError as exc:
        log.error("%s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
