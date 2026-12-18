"""화면 확인용: 가짜 bastion·로봇을 띄우고 그 위에서 웹 서버를 실행한다. 실제 로봇에 접속하지 않는다.

    .venv/bin/python -m tests.fakes.dev_server            # http://127.0.0.1:8000
    .venv/bin/python -m tests.fakes.dev_server --port 8010

가짜 기체 시리얼 (IP, 시나리오):
    DEV1 10.0.0.1 R2 정상              DEV2 10.0.0.2 R2 예비 비밀번호
    DEV3 10.0.0.3 R2 QC 불합격·카메라 1대 영상 없음
    DEV4 10.0.0.4 R2 publisher 0개    DEV5 10.0.0.5 R2 로거 재시작 실패
    DEV6 10.0.0.6 R2 녹화 중 연결 끊김  DEV7 10.0.0.7 R3 정상
    DEV8 10.0.0.8 (로봇 없음: 연결 불가)  DEV9 IP 없음 (등록된 기체가 없습니다)
"""

import argparse
import asyncio
import os
import tempfile
from pathlib import Path

import uvicorn

from tests.fakes.scenario import Scenario
from tests.fakes.server import FakeEnv

# 개발용 가짜 값. 실제 비밀번호가 아니다.
BASTION_USER, BASTION_PW = "dev-bastion", "dev-bastion-pw"
PRIMARY, FALLBACK = "dev-robot-pw-1", "dev-robot-pw-2"

ROBOTS = [
    ("10.0.0.1", "linkxavier", Scenario(password=PRIMARY)),
    ("10.0.0.2", "linkxavier", Scenario(password=FALLBACK)),
    ("10.0.0.3", "linkxavier", Scenario(
        password=PRIMARY, qc_failures=["cam_fl", "autonomy-planning-devel.service"],
        msgs_per_sec={"/cam_fl/image/reduced/compressed": 0},
    )),
    ("10.0.0.4", "linkxavier", Scenario(password=PRIMARY, publishers={"/combine_msg": 0})),
    ("10.0.0.5", "linkxavier", Scenario(password=PRIMARY, logger_start_fails=True)),
    ("10.0.0.6", "linkxavier", Scenario(password=PRIMARY, disconnect_on="bag record", disconnect_after_sec=3)),
    ("10.0.0.7", "linkorinagx", Scenario(password=PRIMARY)),
]


async def main(port: int, record_seconds: int) -> None:
    root = Path(tempfile.mkdtemp(prefix="vdcheck-dev-"))
    async with FakeEnv(root / "fake", BASTION_USER, BASTION_PW) as env:
        for ip, user, scenario in ROBOTS:
            await env.add_robot(ip, user, scenario)
        robot_list = root / "robots.csv"
        lines = ["serial,ip_address,기체 종류"]
        for i, (ip, user, _) in enumerate(ROBOTS, 1):
            lines.append(f"DEV{i},{ip},{'R3' if user == 'linkorinagx' else 'R2'}")
        lines += ["DEV8,10.0.0.8,R2", "DEV9,,R2"]
        robot_list.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.environ.update({
            "ROBOT_LIST_PATH": str(robot_list),
            "ROBOT_LIST_URL": "",
            "APP_ENV": "development",
            "BASTION_HOST": "127.0.0.1",
            "BASTION_PORT": str(env.bastion.port),
            "BASTION_USER": BASTION_USER,
            "BASTION_PASSWORD": BASTION_PW,
            "ROBOT_PASSWORD_PRIMARY": PRIMARY,
            "ROBOT_PASSWORD_FALLBACK": FALLBACK,
            "DATA_DIR": str(root / "data"),
        })
        from app.inspection.manager import InspectionManager
        from app.main import create_app
        from app.core.models_config import ModelsConfig, get_models_config
        from app.core.settings import get_settings

        base = get_models_config()
        models = ModelsConfig(models={
            code: m.model_copy(update={"calib_record_seconds": record_seconds})
            for code, m in base.models.items()
        })
        app = create_app(InspectionManager(get_settings(), models))
        print(f"가짜 환경: {root}  /  http://127.0.0.1:{port}")
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="info"))
        await server.serve()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--record-seconds", type=int, default=8, help="캘리 녹화 시간 (실제 설정은 config/models.yaml의 20초)")
    args = parser.parse_args()
    asyncio.run(main(args.port, args.record_seconds))
