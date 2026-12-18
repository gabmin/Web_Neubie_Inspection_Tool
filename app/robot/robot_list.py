"""기체 시리얼 번호 → 로봇 IP·기종 목록.

원본은 사내 구글 시트 `ubase_robot_ip`의 `main` 탭이다(A열 시리얼, B열 IP, C열 기체 종류).
IP와 기체 종류는 사람이 시트에서 관리한다. 이 앱은 읽기만 한다.

가져오는 방법 (둘 중 하나):
1. 구글 Apps Script 웹 앱(`apps_script/robot_list/robot_list.gs`)을 서버가 주기적으로 부른다.
   `.env`의 `ROBOT_LIST_URL`, `ROBOT_LIST_TOKEN`. 받은 목록은 `data/robots.json`에 저장해서
   서버를 다시 켰을 때 구글에 닿지 않아도 마지막 목록을 쓴다.
2. 시트를 CSV로 내려받아 `config/robots.csv`에 둔다 (URL을 설정하지 않았을 때만 쓴다).

같은 시리얼이 여러 줄이면 아래쪽 줄을 쓴다. IP가 비었거나 형식이 틀리면 "IP 없음"으로 둔다.
"""

import asyncio
import csv
import json
import logging
import re
import threading
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pydantic import SecretStr

from app.core.validation import InputError, validate_robot_ip

log = logging.getLogger(__name__)

_SERIAL_RE = re.compile(r"[A-Z0-9][A-Z0-9_-]{0,39}")
# 시트 C열 기체 종류 → 이 앱의 기종 코드 (R1은 R2와 같은 계정·설정을 쓴다)
MODEL_ALIASES = {"R1": "R2", "R2": "R2", "R3": "R3"}
# C열이 비었거나 모르는 값이면 R3로 본다 (사용자 결정, 2026-12-11)
DEFAULT_MODEL = "R3"
NOT_REGISTERED = "등록된 기체가 없습니다."
FETCH_TIMEOUT_SEC = 15
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
# 목록에 없는 시리얼을 물으면 바로 다시 가져오되, 이 간격 안에는 한 번만
MISS_REFRESH_MIN_SEC = 30


def normalize_serial(value: str) -> str:
    serial = value.strip().upper()
    if not _SERIAL_RE.fullmatch(serial):
        raise InputError("시리얼 번호 형식이 올바르지 않습니다.")
    return serial


@dataclass(frozen=True)
class RobotEntry:
    ip: str | None
    model: str | None  # 이 앱의 기종 코드(R2/R3). 시트 값이 비었거나 모르는 값이면 None


def parse_rows(rows) -> dict[str, RobotEntry]:
    """[시리얼, IP, 기체 종류, ...] 줄들 → 표. 형식이 틀린 시리얼은 건너뛴다."""
    table: dict[str, RobotEntry] = {}
    for row in rows:
        if not isinstance(row, (list, tuple)) or not row:
            continue
        cells = [str(c).strip() if c is not None else "" for c in row[:3]] + ["", "", ""]
        try:
            serial = normalize_serial(cells[0])
        except InputError:
            continue
        try:
            ip = validate_robot_ip(cells[1]) if cells[1] else None
        except InputError:
            ip = None
        table[serial] = RobotEntry(ip=ip, model=MODEL_ALIASES.get(cells[2].upper()))
    return table


class RobotDirectory:
    def __init__(self, csv_path: Path, cache_path: Path, url: str | None = None,
                 token: SecretStr | None = None, refresh_sec: int = 300):
        self.csv_path = csv_path
        self.cache_path = cache_path
        self.url = url or None
        self.token = token
        self.refresh_sec = refresh_sec
        self._lock = threading.Lock()
        self._table: dict[str, RobotEntry] = {}
        self._csv_mtime: tuple[int, int] | None = None
        self._last_fetch = 0.0
        self._remote_loaded = False  # 시트에서(또는 저장본에서) 목록을 한 번이라도 읽었는지
        self.last_refresh_at: str | None = None  # 시트에서 마지막으로 받은 시각 (상태 표시용)
        self._fetching: asyncio.Lock | None = None
        if self.url:
            self._load_cache()

    # --- 원격(Apps Script) ---
    def _load_cache(self) -> None:
        try:
            rows = json.loads(self.cache_path.read_text(encoding="utf-8"))["rows"]
        except (OSError, ValueError, KeyError, TypeError):
            return
        self._table = parse_rows(rows)
        self._remote_loaded = True

    def _fetch_rows(self) -> list:
        body = json.dumps({"token": self.token.get_secret_value() if self.token else ""}).encode()
        req = urllib.request.Request(
            self.url, data=body, method="POST", headers={"Content-Type": "application/json"},
        )
        # Apps Script는 POST에 302로 답하고, 결과는 리다이렉트된 주소(GET)에서 받는다. urllib이 따라간다
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_SEC) as resp:
            data = json.loads(resp.read(MAX_RESPONSE_BYTES + 1)[:MAX_RESPONSE_BYTES])
        if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
            raise ValueError(f"unexpected response: {str(data)[:100]}")
        return data["rows"]

    async def refresh(self) -> bool:
        """시트에서 다시 가져온다. 실패하면 이전 목록을 그대로 쓴다."""
        if not self.url:
            return False
        if self._fetching is None:
            self._fetching = asyncio.Lock()
        async with self._fetching:
            self._last_fetch = time.monotonic()
            try:
                rows = await asyncio.to_thread(self._fetch_rows)
            except Exception as exc:  # 네트워크·구글 쪽 문제. 토큰이 섞이지 않게 종류와 짧은 내용만 남긴다
                log.warning("robot list fetch failed: %s: %.200s", type(exc).__name__, exc)
                return False
            table = parse_rows(rows)
            with self._lock:
                self._table = table
                self._remote_loaded = True
            try:
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.cache_path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"rows": rows}, ensure_ascii=False), encoding="utf-8")
                tmp.replace(self.cache_path)
            except OSError as exc:
                log.warning("robot list cache write failed: %s", exc)
            self.last_refresh_at = datetime.now().astimezone().isoformat(timespec="seconds")
            log.info("robot list refreshed: %d robots", len(table))
            return True

    async def run_refresh_loop(self) -> None:
        if not self.url:
            return
        while True:
            await self.refresh()
            await asyncio.sleep(self.refresh_sec)

    # --- CSV ---
    def _reload_csv_if_changed(self) -> None:
        try:
            st = self.csv_path.stat()
            mtime = (st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            self._csv_mtime, self._table = None, {}
            return
        if mtime == self._csv_mtime:
            return
        with self.csv_path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))[1:]  # 첫 줄은 제목
        self._csv_mtime, self._table = mtime, parse_rows(rows)

    # --- 조회 ---
    def _get(self, serial: str) -> RobotEntry | None:
        with self._lock:
            # 시트에서 아직 한 번도 못 받았으면(설정 오류 등) CSV로 버틴다
            if not self._remote_loaded:
                self._reload_csv_if_changed()
            return self._table.get(serial)

    async def lookup(self, serial: str) -> RobotEntry | None:
        """형식이 틀리면 InputError, 목록에 없으면 None."""
        key = normalize_serial(serial)
        entry = self._get(key)
        # 방금 시트에 추가한 기체일 수 있으니 한 번 더 가져와 본다
        if entry is None and self.url and time.monotonic() - self._last_fetch > MISS_REFRESH_MIN_SEC:
            await self.refresh()
            entry = self._get(key)
        return entry

    def count(self) -> int:
        with self._lock:
            return len(self._table)

    @property
    def available(self) -> bool:
        with self._lock:
            if self._remote_loaded:
                return bool(self._table)
            self._reload_csv_if_changed()
            return bool(self._table)
