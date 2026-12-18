"""이 PC의 상태 표시: 서버가 쓰는 data/status.json, 상단바 아이콘의 판단·알림 (scripts/status_tray.py)."""

from datetime import datetime, timedelta

from scripts.status_tray import evaluate, events, run_label

NOW = datetime(2026, 12, 18, 15, 0, 0).astimezone()


def iso(sec_ago):
    return (NOW - timedelta(seconds=sec_ago)).isoformat(timespec="seconds")


def status(**kw):
    base = {
        "v": 1, "started_at": iso(3600), "updated_at": iso(2),
        "front": {"last_contact_at": iso(3), "error": "", "poll_sec": 5},
        "robot_list": {"count": 409, "last_refresh_at": iso(100)},
        "capacity": {"running": 0, "max": 5}, "runs": [],
    }
    base.update(kw)
    return base


def run(status="running", **kw):
    r = {"serial": "N15030S2", "model": "R3", "created_at": iso(60), "finished_at": None,
         "status": status, "step": "QC 점검", "logger_warning": False, "requested_by": "a@neubility.co.kr"}
    r.update(kw)
    return r


def test_colors():
    assert evaluate(False, None, NOW)[0] == "red"
    assert evaluate(True, None, NOW)[0] == "red"
    assert evaluate(True, status(updated_at=iso(120)), NOW)[:2] == ("red", "점검 서버 응답 없음")
    color, head, lines = evaluate(True, status(), NOW)
    assert color == "green" and "409대" in lines[2]
    assert evaluate(True, status(front={"last_contact_at": iso(200), "error": "claim: URLError", "poll_sec": 5}), NOW)[0] == "yellow"
    color, head, _ = evaluate(True, status(runs=[run()]), NOW)
    assert color == "blue" and "N15030S2" in head and "QC 점검" in head
    assert evaluate(True, status(stopping=True), NOW)[0] == "gray"


def test_events():
    started = events(status(), status(runs=[run()]), True, True)
    assert started and started[0][0].startswith("점검 시작")
    done = events(status(runs=[run()]), status(runs=[run("done")]), True, True)
    assert done[0][0] == "점검 완료: N15030S2" and done[0][2] is False
    warn = events(status(runs=[run()]), status(runs=[run("done", logger_warning=True)]), True, True)
    assert "로거 경고" in warn[0][0] and warn[0][2] is True
    assert events(status(), None, True, False)[0][0] == "점검 서버가 꺼졌습니다"
    assert events(None, status(), False, True)[0][0] == "점검 서버가 켜졌습니다"
    assert events(status(), status(), True, True) == []


def test_run_label_has_no_ip():
    text = run_label(run("failed"))
    assert "N15030S2" in text and "실패" in text
