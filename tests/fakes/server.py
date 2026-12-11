"""테스트용 가짜 bastion과 가짜 로봇 (asyncssh 서버).

    테스트 코드 ──SSH──▶ 가짜 bastion ──(포트 포워딩)──▶ 가짜 로봇

- 가짜 로봇은 받은 명령을 이 PC의 bash로 실제 실행한다. 단 `sudo`, `systemctl`은
  tests/fakes/bin의 가짜로 바꿔 끼우고, `ros2`, `qc`는 ~/.bashrc를 읽어야 보이게 해서
  (`bash -ic`가 필요한) 실제 로봇과 같게 만든다.
- 로봇 경로 `/media/link`는 로봇마다 임시 폴더로 바꿔서 실행한다.
- 테스트 전용이다. 127.0.0.1에만 열리고, 운영 코드는 이 파일을 쓰지 않는다.
"""

import asyncio
import contextlib
import fcntl
import json
import os
import pty
import signal
import termios
from dataclasses import dataclass, field
from pathlib import Path

import asyncssh

from tests.fakes.scenario import Scenario

FAKES_DIR = Path(__file__).resolve().parent
FAKE_BIN = FAKES_DIR / "bin"
FAKE_ROSBIN = FAKES_DIR / "rosbin"
ROBOT_MEDIA = "/media/link"


@dataclass
class FakeRobot:
    ip: str
    ssh_user: str
    scenario: Scenario
    root: Path
    host_key: asyncssh.SSHKey = field(default_factory=lambda: asyncssh.generate_private_key("ssh-ed25519"))
    server: asyncssh.SSHAcceptor | None = None
    # 실행된 명령 기록 (테스트에서 어떤 명령이 갔는지 확인용)
    commands: list[str] = field(default_factory=list)
    # 로그인 시도 결과 기록: True=성공, False=실패
    auth_attempts: list[bool] = field(default_factory=list)

    @property
    def port(self) -> int:
        return self.server.get_port()

    @property
    def media_dir(self) -> Path:
        return self.root / "media_link"

    @property
    def home(self) -> Path:
        return self.root / "home"

    def logger_state(self) -> str:
        path = self.root / "logger_state.json"
        return json.loads(path.read_text())["state"] if path.exists() else "running"

    def service_state(self, unit: str) -> str:
        path = self.root / "services.json"
        services = json.loads(path.read_text()) if path.exists() else {}
        return services.get(unit, "inactive" if unit == "autonomy-QC-manager.service" else "active")

    def prepare(self) -> None:
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self.home.mkdir(parents=True, exist_ok=True)
        # Ubuntu bash가 처음에 찍는 sudo 안내문을 끈다
        (self.home / ".sudo_as_admin_successful").touch()
        (self.home / ".bashrc").write_text(
            "# 실제 로봇처럼 ROS 환경과 qc는 .bashrc에서만 잡힌다\n"
            f'export PATH="{FAKE_ROSBIN}:$PATH"\n'
            "export ROS_DOMAIN_ID=7\n"
        )
        self.write_scenario()

    def write_scenario(self) -> None:
        (self.root / "scenario.json").write_text(json.dumps(self.scenario.to_json_dict()))


class _RobotSSHServer(asyncssh.SSHServer):
    def __init__(self, robot: FakeRobot):
        self._robot = robot

    def begin_auth(self, username: str) -> bool:
        return True

    def password_auth_supported(self) -> bool:
        return True

    def validate_password(self, username: str, password: str) -> bool:
        ok = username == self._robot.ssh_user and password == self._robot.scenario.password
        self._robot.auth_attempts.append(ok)
        return ok


class _BastionSSHServer(asyncssh.SSHServer):
    def __init__(self, bastion: "FakeBastion"):
        self._bastion = bastion

    def begin_auth(self, username: str) -> bool:
        return True

    def password_auth_supported(self) -> bool:
        return True

    def validate_password(self, username: str, password: str) -> bool:
        return username == self._bastion.user and password == self._bastion.password

    def connection_requested(self, dest_host, dest_port, orig_host, orig_port):
        self._bastion.tunnel_requests.append(dest_host)
        if dest_host in self._bastion.blackholes:
            # TCP는 열리지만 SSH 응답이 없는 로봇 (타임아웃 상황)
            async def silent(reader, writer):
                await asyncio.sleep(3600)

            return silent
        robot = self._bastion.robots.get(dest_host)
        if robot is None or dest_port != 22:
            # 없는 로봇 IP: 실제로는 연결 시간 초과나 거부로 나타난다
            raise asyncssh.ChannelOpenError(asyncssh.OPEN_CONNECT_FAILED, "Connection refused")

        async def relay(reader, writer):
            r_reader, r_writer = await asyncio.open_connection("127.0.0.1", robot.port)

            async def pipe(src, dst):
                try:
                    while data := await src.read(65536):
                        dst.write(data)
                finally:
                    with contextlib.suppress(Exception):
                        dst.write_eof()

            await asyncio.gather(pipe(reader, r_writer), pipe(r_reader, writer), return_exceptions=True)
            r_writer.close()

        return relay


@dataclass
class FakeBastion:
    user: str
    password: str
    robots: dict[str, FakeRobot] = field(default_factory=dict)
    blackholes: set[str] = field(default_factory=set)
    tunnel_requests: list[str] = field(default_factory=list)
    host_key: asyncssh.SSHKey = field(default_factory=lambda: asyncssh.generate_private_key("ssh-ed25519"))
    server: asyncssh.SSHAcceptor | None = None

    @property
    def port(self) -> int:
        return self.server.get_port()


def _robot_env(robot: FakeRobot, username: str, term: str | None) -> dict:
    env = {
        "PATH": f"{FAKE_BIN}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "HOME": str(robot.home),
        "USER": username,
        "LOGNAME": username,
        "LANG": "C.UTF-8",
        "FAKE_ROBOT_DIR": str(robot.root),
    }
    if term:
        env["TERM"] = term
    return env


def _make_controlling_tty():
    # getpass가 /dev/tty로 에코 없이 읽을 수 있게 PTY를 제어 터미널로 잡는다
    os.setsid()
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


async def _run_with_pty(process: asyncssh.SSHServerProcess, argv, env, cwd) -> int:
    master, slave = pty.openpty()
    proc = await asyncio.create_subprocess_exec(
        *argv, stdin=slave, stdout=slave, stderr=slave, env=env, cwd=cwd,
        preexec_fn=_make_controlling_tty,
    )
    os.close(slave)
    loop = asyncio.get_running_loop()
    eof = asyncio.Event()

    def on_readable():
        try:
            data = os.read(master, 65536)
        except OSError:  # 자식이 끝나면 EIO
            data = b""
        if not data:
            loop.remove_reader(master)
            eof.set()
            return
        try:
            process.stdout.write(data)
        except OSError:  # 클라이언트가 채널을 이미 닫음 (중지, stop_when)
            loop.remove_reader(master)
            eof.set()

    loop.add_reader(master, on_readable)

    async def feed_stdin():
        with contextlib.suppress(Exception):
            while data := await process.stdin.read(4096):
                os.write(master, data)

    stdin_task = asyncio.create_task(feed_stdin())
    try:
        await eof.wait()
        return await proc.wait()
    finally:
        stdin_task.cancel()
        loop.remove_reader(master)
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        # 이벤트 루프가 닫히기 전에 자식 프로세스 정리를 끝낸다
        with contextlib.suppress(Exception, asyncio.CancelledError):
            await proc.wait()
        os.close(master)


async def _run_with_pipes(process: asyncssh.SSHServerProcess, argv, env, cwd) -> int:
    proc = await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, env=env, cwd=cwd, start_new_session=True,
    )

    async def pump(src, dst):
        while data := await src.read(65536):
            try:
                dst.write(data)
            except OSError:  # 클라이언트가 채널을 이미 닫음
                return

    async def feed_stdin():
        with contextlib.suppress(Exception):
            while data := await process.stdin.read(4096):
                proc.stdin.write(data)
                await proc.stdin.drain()
            proc.stdin.close()

    stdin_task = asyncio.create_task(feed_stdin())
    try:
        await asyncio.gather(pump(proc.stdout, process.stdout), pump(proc.stderr, process.stderr))
        return await proc.wait()
    finally:
        stdin_task.cancel()
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        # 이벤트 루프가 닫히기 전에 자식 프로세스 정리를 끝낸다
        with contextlib.suppress(Exception, asyncio.CancelledError):
            await proc.wait()


def _robot_process_handler(robot: FakeRobot):
    async def handle(process: asyncssh.SSHServerProcess) -> None:
        command = process.command
        if command is None:
            process.stderr.write(b"interactive shell is not supported by the fake robot\n")
            process.exit(1)
            return
        robot.commands.append(command)
        sc = robot.scenario
        conn = process.channel.get_connection()

        if sc.hang_on and sc.hang_on in command:
            await asyncio.sleep(3600)
            return
        if sc.disconnect_on and sc.disconnect_on in command:
            asyncio.get_running_loop().call_later(sc.disconnect_after_sec, conn.abort)

        command = command.replace(ROBOT_MEDIA, str(robot.media_dir))
        argv = ["bash", "-c", command]
        username = conn.get_extra_info("username")
        term = process.get_terminal_type()
        env = _robot_env(robot, username, term)
        runner = _run_with_pty if term else _run_with_pipes
        try:
            rc = await runner(process, argv, env, str(robot.home))
        except (asyncio.CancelledError, asyncssh.Error):
            return
        if rc < 0:
            rc = 128 - rc
        with contextlib.suppress(Exception):
            process.exit(rc)

    return handle


def _robot_sftp_factory(robot: FakeRobot):
    """SFTP는 /media/link 아래만 로봇별 임시 폴더로 바꿔서 연다."""
    media = ROBOT_MEDIA.encode()
    local = str(robot.media_dir).encode()

    class _SFTPServer(asyncssh.SFTPServer):
        def map_path(self, path: bytes) -> bytes:
            if path == media or path.startswith(media + b"/"):
                return local + path[len(media):]
            raise asyncssh.SFTPPermissionDenied("fake robot: only /media/link is served")

        def reverse_map_path(self, path: bytes) -> bytes:
            if path == local or path.startswith(local + b"/"):
                return media + path[len(local):]
            return path

    return _SFTPServer


class FakeEnv:
    """가짜 bastion 하나와 가짜 로봇 여러 대를 띄운다.

    async with FakeEnv(tmp_path, bastion_user=..., bastion_password=...) as env:
        robot = await env.add_robot("10.0.0.1", "linkxavier", Scenario(password=...))
    """

    def __init__(self, root: Path, bastion_user: str, bastion_password: str):
        self.root = root
        self.bastion = FakeBastion(bastion_user, bastion_password)

    async def __aenter__(self) -> "FakeEnv":
        self.bastion.server = await asyncssh.create_server(
            lambda: _BastionSSHServer(self.bastion), "127.0.0.1", 0,
            server_host_keys=[self.bastion.host_key],
        )
        return self

    async def add_robot(self, ip: str, ssh_user: str, scenario: Scenario) -> FakeRobot:
        robot = FakeRobot(ip=ip, ssh_user=ssh_user, scenario=scenario, root=self.root / f"robot_{ip}")
        robot.prepare()
        robot.server = await asyncssh.create_server(
            lambda: _RobotSSHServer(robot), "127.0.0.1", 0,
            server_host_keys=[robot.host_key],
            process_factory=_robot_process_handler(robot),
            sftp_factory=_robot_sftp_factory(robot),
            encoding=None,
        )
        self.bastion.robots[ip] = robot
        return robot

    async def __aexit__(self, *exc) -> None:
        servers = [robot.server for robot in self.bastion.robots.values()] + [self.bastion.server]
        for server in servers:
            server.close()
        for server in servers:
            await server.wait_closed()
