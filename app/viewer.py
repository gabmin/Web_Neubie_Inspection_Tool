"""브라우저 뷰어(Lichtblick) 연결: 레이아웃과 뷰어 주소 (CLAUDE.md 5.4, 5.5).

- 뷰어는 서버가 /viewer/ 에서 직접 제공한다 (외부 SaaS로 로봇 데이터를 보내지 않는다).
- 레이아웃은 주소(layoutUrl)로 넘긴다. Lichtblick은 같은 이름의 레이아웃을 새것으로 바꾸므로
  작업자가 패널을 만질 필요가 없다.
- 열 때 time을 녹화 끝 시각으로 주면, 반복 재생이 켜진 상태에서 처음으로 돌아가 자동 재생한다
  (Lichtblick RepeatAdapter 동작). 반복 재생은 화면 쪽 JS가 미리 켜 둔다.
"""

from urllib.parse import quote, urlencode

from app.models_config import RobotModel

CALIB_COLORS = ["#ff9f1a", "#29b6f6", "#66bb6a", "#ef5350"]


def _grid_layer() -> dict:
    return {
        "grid": {
            "visible": True, "frameLocked": True, "label": "Grid", "instanceId": "grid",
            "layerId": "foxglove.Grid", "size": 20, "divisions": 20, "lineWidth": 1,
            "color": "#248eff55", "position": [0, 0, 0], "rotation": [0, 0, 0], "order": 1,
        }
    }


def calib_layout(model: RobotModel) -> dict:
    """캘리 확인용: 3D 화면 하나에 녹화 토픽(포인트클라우드)을 색을 달리해 겹쳐 본다."""
    topics = {
        # colorField를 비워 두면 Lichtblick이 무지개색(colormap)을 자동으로 골라 버린다. 토픽별 단색을 쓰려고 지정
        topic: {"visible": True, "colorMode": "flat", "flatColor": CALIB_COLORS[i % len(CALIB_COLORS)],
                "colorField": "z", "pointSize": 3}
        for i, topic in enumerate(model.calib_topics)
    }
    return {
        "configById": {
            "3D!calib": {
                "layers": _grid_layer(),
                "topics": topics,
                "cameraState": {
                    "distance": 18, "perspective": True, "phi": 55, "thetaOffset": 45,
                    "target": [0, 0, 0], "targetOffset": [0, 0, 0], "targetOrientation": [0, 0, 0, 1],
                    "fovy": 45, "near": 0.01, "far": 5000,
                },
                "followMode": "follow-pose",
                "scene": {},
                "transforms": {},
                "publish": {"type": "point"},
                "imageMode": {},
            }
        },
        "globalVariables": {},
        "userNodes": {},
        "playbackConfig": {"speed": 1},
        "layout": "3D!calib",
    }


def _split(panels: list[str], direction: str):
    """패널 목록을 같은 크기로 나눈 모자이크 트리."""
    if len(panels) == 1:
        return panels[0]
    mid = len(panels) // 2
    return {
        "first": _split(panels[:mid], direction),
        "second": _split(panels[mid:], direction),
        "direction": direction,
        "splitPercentage": mid / len(panels) * 100,
    }


def camera_layout(model: RobotModel) -> dict:
    """카메라 확인용: Image 패널을 2줄 격자로 둔다 (8대 → 2×4, 6대 → 2×3)."""
    topics = model.camera_topics()
    config = {}
    ids = []
    for cam, topic in zip(model.cameras, topics):
        panel_id = f"Image!{cam.name}"
        ids.append(panel_id)
        config[panel_id] = {"imageMode": {"imageTopic": topic}, "foxglovePanelTitle": cam.label}
    per_row = (len(ids) + 1) // 2
    rows = [_split(ids[i:i + per_row], "row") for i in range(0, len(ids), per_row)]
    return {
        "configById": config,
        "globalVariables": {},
        "userNodes": {},
        "playbackConfig": {"speed": 1},
        "layout": _split(rows, "column"),
    }


LAYOUTS = {"calib": calib_layout, "camera": camera_layout}


def viewer_url(base_url: str, run_id: str, kind: str, file_name: str, end_time: str) -> str:
    base = base_url.rstrip("/")
    params = {
        "openIn": "web",
        "ds": "remote-file",
        "ds.url": f"{base}/runs/{quote(run_id)}/files/{quote(file_name)}",
        "layoutUrl": f"{base}/runs/{quote(run_id)}/layouts/vdcheck-{kind}.json",
        "time": end_time,
    }
    return f"{base}/viewer/?{urlencode(params)}"
