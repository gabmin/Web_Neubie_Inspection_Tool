"""SSH 계층: bastion 경유 로봇 접속, 비밀번호 후보 시도, PTY 프롬프트 처리 (CLAUDE.md 4장).

    웹 서버 ──SSH──▶ bastion ──(direct-tcpip 터널)──▶ 로봇 메인보드

- 로봇 비밀번호는 후보(기본 → 예비) 순서로 시도한다. **인증 실패일 때만** 다음 후보로 넘어가고,
  네트워크 오류·타임아웃은 재시도하지 않는다.
- 로그인에 성공한 비밀번호를 그 세션의 sudo 프롬프트와 qc 안의 메인보드 계정 프롬프트에 쓴다.
  qc 안의 pi 보드 프롬프트에는 성공한 비밀번호를 먼저 보내고, 다시 물으면 다른 후보를 보낸다.
- 원격 출력은 줄 단위로 넘긴다. 비밀번호 프롬프트 줄과 비밀번호가 섞인 줄은 아예 넘기지 않는다.
- 호스트 키는 처음 보는 키를 기록하고(accept-new), 이후 바뀌면 중단한다.
"""

import asyncio
import contextlib
import json
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import asyncssh
from pydantic import SecretStr

from app.core.models_config import RobotModel
from app.core.settings import Settings

CONNECT_TIMEOUT = 20
KEEPALIVE_INTERVAL = 5
KEEPALIVE_COUNT_MAX = 3
# PTY 폭. 좁으면 일부 프로그램이 줄을 접는다
TERM_SIZE = (250, 50)
# 한 명령 안에서 프롬프트에 답하는 횟수 상한 (무한 반복 방지)
MAX_SUDO_PROMPTS = 5
MAX_PROMPTS_PER_ACCOUNT = 6

_SUDO_RETRY_RE = re.compile(r"Sorry, try again")


# ──────────────────────────────────────────────────────────────
# 오류. user_message는 현장 작업자에게 그대로 보여줄 수 있는 문장이다.
# ──────────────────────────────────────────────────────────────
class SSHLayerError(Exception):
    user_message = "로봇 연결 중 문제가 생겼습니다. 뉴빌리티 담당자에게 문의하세요."


class BastionAuthError(SSHLayerError):
    user_message = "중계 서버 인증에 실패했습니다. 뉴빌리티 담당자에게 문의하세요."


class BastionUnreachable(SSHLayerError):
    user_message = "중계 서버에 연결할 수 없습니다. 잠시 뒤 다시 시도하세요."


class RobotUnreachable(SSHLayerError):
    user_message = "로봇에 연결할 수 없습니다. 로봇 전원과 네트워크를 확인하세요."


class RobotAuthError(SSHLayerError):
    user_message = "로봇 비밀번호 인증에 실패했습니다. 뉴빌리티 담당자에게 문의하세요."


class HostKeyChanged(SSHLayerError):
    user_message = (
        "이 주소의 SSH 키가 예전과 다릅니다. 안전을 위해 중단했습니다. 뉴빌리티 담당자에게 문의하세요."
    )


class ConnectionLostError(SSHLayerError):
    user_message = "작업 중 로봇과 연결이 끊겼습니다. 네트워크 상태를 확인하세요."


class CommandTimeout(SSHLayerError):
    user_message = "로봇 응답이 없어 시간이 초과됐습니다."


class PromptError(SSHLayerError):
    user_message = "로봇이 비밀번호를 받아들이지 않았습니다. 뉴빌리티 담당자에게 문의하세요."


# ──────────────────────────────────────────────────────────────
# 호스트 키 (accept-new)
# ──────────────────────────────────────────────────────────────
class KnownHostsStore:
    """host:port → 공개키. 처음 보는 키는 기록하고, 바뀐 키는 거부한다."""

    def __init__(self, path: Path):
        self.path = path

    def _load(self) -> dict[str, str]:
        try:
            return json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}

    def _save(self, data: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".known_hosts.")
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=1, sort_keys=True)
        os.replace(tmp, self.path)

    def check(self, host: str, port: int, key: asyncssh.SSHKey) -> bool:
        entry = f"{host}:{port}"
        presented = key.export_public_key("openssh").decode().strip()
        data = self._load()
        known = data.get(entry)
        if known is None:
            data[entry] = presented
            self._save(data)
            return True
        return known == presented


class _HostKeyClient(asyncssh.SSHClient):
    def __init__(self, store: KnownHostsStore, port: int):
        self._store = store
        self._port = port
        self.key_mismatch = False

    def validate_host_public_key(self, host, addr, port, key) -> bool:
        ok = self._store.check(host, port or self._port, key)
        if not ok:
            self.key_mismatch = True
        return ok


async def _connect(host: str, port: int, store: KnownHostsStore, **kwargs) -> asyncssh.SSHClientConnection:
    client = _HostKeyClient(store, port)
    try:
        conn, _ = await asyncssh.create_connection(
            lambda: client, host, port,
            # 빈 신뢰 목록을 주면 asyncssh가 매번 validate_host_public_key로 판단을 넘긴다
            known_hosts=([], [], []),
            connect_timeout=CONNECT_TIMEOUT,
            keepalive_interval=KEEPALIVE_INTERVAL,
            keepalive_count_max=KEEPALIVE_COUNT_MAX,
            # ~/.ssh의 키나 에이전트를 쓰지 않고 지정한 비밀번호로만 인증한다.
            # 서버가 keyboard-interactive로 비밀번호를 물어도 같은 비밀번호로 답한다
            client_keys=None, agent_path=None,
            preferred_auth=("password", "keyboard-interactive"),
            **kwargs,
        )
    except asyncssh.HostKeyNotVerifiable:
        if client.key_mismatch:
            raise HostKeyChanged(f"host key changed: {host}:{port}") from None
        raise
    return conn


# ──────────────────────────────────────────────────────────────
# 명령 실행 결과
# ──────────────────────────────────────────────────────────────
@dataclass
class CommandResult:
    exit_status: int | None
    lines: list[str] = field(default_factory=list)
    # stop_when에 걸려서 명령이 끝나기 전에 닫은 경우
    stopped_early: bool = False

    @property
    def output(self) -> str:
        return "\n".join(self.lines)


LineCallback = Callable[[str], None]


class RobotSession:
    """로봇 한 대에 대한 SSH 세션. `async with await RobotSession.open(...) as s:` 로 쓴다.

    비밀번호는 SecretStr로만 들고 있고, 보낼 때와 출력에 섞였는지 확인할 때만 꺼낸다.
    어느 후보로 접속했는지는 로그·화면에 남기지 않고, 어디에도 기억하지 않는다.
    """

    def __init__(self, bastion: asyncssh.SSHClientConnection, robot: asyncssh.SSHClientConnection,
                 model: RobotModel, used: SecretStr, candidates: list[SecretStr],
                 bastion_password: SecretStr):
        self._bastion = bastion
        self._robot = robot
        self.model = model
        self._used = used
        self._candidates = candidates
        self._all_secrets = [*candidates, bastion_password]

    @classmethod
    async def open(cls, settings: Settings, model: RobotModel, robot_ip: str) -> "RobotSession":
        """bastion에 붙고, 로봇 비밀번호 후보(기본 → 예비)를 차례로 시도한다."""
        store = KnownHostsStore(settings.data_dir / "known_hosts.json")
        candidates = [settings.robot_password_primary]
        if settings.robot_password_fallback is not None:
            candidates.append(settings.robot_password_fallback)

        try:
            bastion = await _connect(
                settings.bastion_host, settings.bastion_port, store,
                username=settings.bastion_user,
                password=settings.bastion_password.get_secret_value(),
            )
        except asyncssh.PermissionDenied:
            raise BastionAuthError("bastion permission denied") from None
        except (OSError, asyncio.TimeoutError, asyncssh.Error) as exc:
            raise BastionUnreachable(f"bastion connect failed: {type(exc).__name__}") from None

        try:
            for candidate in candidates:
                try:
                    robot = await _connect(
                        robot_ip, 22, store, tunnel=bastion,
                        username=model.ssh_user,
                        password=candidate.get_secret_value(),
                    )
                except asyncssh.PermissionDenied:
                    continue  # 인증 실패일 때만 다음 후보
                except asyncssh.ChannelOpenError as exc:
                    raise RobotUnreachable(f"tunnel open failed: {exc.reason}") from None
                except (OSError, asyncio.TimeoutError, asyncssh.Error) as exc:
                    raise RobotUnreachable(f"robot connect failed: {type(exc).__name__}") from None
                return cls(bastion, robot, model, candidate, candidates, settings.bastion_password)
            raise RobotAuthError("all robot password candidates rejected")
        except BaseException:
            bastion.close()
            raise

    async def __aenter__(self) -> "RobotSession":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def close(self) -> None:
        for conn in (self._robot, self._bastion):
            conn.close()
        for conn in (self._robot, self._bastion):
            with contextlib.suppress(Exception):
                await asyncio.wait_for(conn.wait_closed(), 5)

    def _contains_secret(self, text: str) -> bool:
        return any(secret.get_secret_value() in text for secret in self._all_secrets)

    def _account_password_order(self, account: str) -> list[SecretStr]:
        """qc 안의 계정 프롬프트에 보낼 비밀번호 순서. 성공한 것 먼저, 나머지 후보 뒤에."""
        if account == self.model.ssh_user:
            return [self._used]
        return [self._used, *(c for c in self._candidates if c is not self._used)]

    async def run(self, command: str, *, on_line: LineCallback | None = None,
                  idle_timeout: float = 90, total_timeout: float | None = None,
                  stop_when: re.Pattern | None = None) -> CommandResult:
        """PTY로 명령을 실행하고, 비밀번호 프롬프트에 답하면서 출력을 줄 단위로 넘긴다.

        - idle_timeout: 이 시간 동안 출력이 없으면 CommandTimeout
        - total_timeout: 전체 실행 시간 상한
        - stop_when: 이 패턴이 든 줄이 나오면 명령을 닫고 돌려준다 (qc처럼 끝나지 않는 명령용)
        - 비밀번호 프롬프트 줄과 비밀번호가 섞인 줄은 결과와 on_line 어디에도 넘기지 않는다.
        - 실행 중 취소되면 채널을 닫고 CancelledError를 그대로 올린다.
        명령 문자열 자체는 서버 코드의 고정 템플릿이어야 한다 (CLAUDE.md 7.2).
        """
        coro = self._run(command, on_line, idle_timeout, stop_when)
        if total_timeout is None:
            return await coro
        try:
            return await asyncio.wait_for(coro, total_timeout)
        except asyncio.TimeoutError:
            raise CommandTimeout("total timeout") from None

    async def _run(self, command, on_line, idle_timeout, stop_when) -> CommandResult:
        sudo_re = re.compile(self.model.prompts.sudo)
        account_re = re.compile(self.model.prompts.qc_account)
        result = CommandResult(exit_status=None)
        sudo_prompts = 0
        account_prompts: dict[str, int] = {}
        pending = ""
        sudo_retry_seen = False

        def emit(raw_line: str) -> bool:
            nonlocal sudo_retry_seen
            line = raw_line.rstrip("\r")
            if self._contains_secret(line):
                return False
            if _SUDO_RETRY_RE.search(line):
                sudo_retry_seen = True
            result.lines.append(line)
            if on_line:
                on_line(line)
            return bool(stop_when and stop_when.search(line))

        def answer_prompt(text: str) -> bool:
            """비밀번호 프롬프트면 답을 보내고 True. 프롬프트 줄은 결과·화면에 넘기지 않는다."""
            nonlocal sudo_prompts
            if sudo_re.search(text):
                sudo_prompts += 1
                if sudo_prompts > MAX_SUDO_PROMPTS or sudo_retry_seen:
                    raise PromptError("sudo rejected password")
                process.stdin.write(self._used.get_secret_value() + "\n")
                return True
            if m := account_re.search(text):
                account = m.group(1)
                n = account_prompts.get(account, 0)
                account_prompts[account] = n + 1
                if n >= MAX_PROMPTS_PER_ACCOUNT:
                    raise PromptError(f"too many password prompts for {account}")
                order = self._account_password_order(account)
                # 후보를 다 썼으면 빈 줄을 보내 qc가 자기 규칙대로 실패 처리하게 둔다
                answer = order[n].get_secret_value() if n < len(order) else ""
                process.stdin.write(answer + "\n")
                return True
            return False

        try:
            process = await self._robot.create_process(
                command, term_type="xterm", term_size=TERM_SIZE,
                encoding="utf-8", errors="replace",
            )
        except (OSError, asyncssh.Error) as exc:
            raise ConnectionLostError(f"open channel failed: {type(exc).__name__}") from None

        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(process.stdout.read(4096), idle_timeout)
                except asyncio.TimeoutError:
                    raise CommandTimeout(f"no output for {idle_timeout}s") from None
                except (OSError, asyncssh.Error):
                    raise ConnectionLostError("read failed") from None
                if not chunk:
                    break
                pending += chunk
                *complete, pending = pending.split("\n")
                for raw_line in complete:
                    # 실제 qc는 "Enter password of linkxavier :" 뒤에 줄바꿈을 붙여 출력한 뒤 입력을 기다린다
                    if answer_prompt(raw_line):
                        continue
                    if emit(raw_line):
                        result.stopped_early = True
                        return result
                # sudo처럼 줄바꿈 없이 입력을 기다리는 프롬프트
                if answer_prompt(pending):
                    pending = ""
            if pending.strip():
                emit(pending)
            await process.wait_closed()
            result.exit_status = process.exit_status
            if result.exit_status is None and process.exit_signal is None:
                # asyncssh는 연결이 끊겨도 예외 없이 exit_status=None을 돌려준다
                raise ConnectionLostError("channel closed without exit status")
            if result.exit_status is None:
                result.exit_status = -1
            return result
        finally:
            process.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(process.wait_closed(), 5)

    async def download(self, remote_path: str, local_path: Path) -> None:
        """원격 폴더(또는 파일)를 SFTP로 받는다."""
        local_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            async with self._robot.start_sftp_client() as sftp:
                await sftp.get(remote_path, str(local_path), recurse=True, preserve=False)
        except asyncssh.SFTPNoSuchFile:
            raise SSHLayerError(f"remote path not found: {remote_path}") from None
        except (OSError, asyncssh.Error) as exc:
            if isinstance(exc, asyncssh.SFTPError):
                raise SSHLayerError(f"sftp failed: {exc.reason}") from None
            raise ConnectionLostError(f"download failed: {type(exc).__name__}") from None
