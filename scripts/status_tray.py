#!/usr/bin/python3
"""점검 서버 상태 아이콘 (이 PC의 상단바). 서버가 쓰는 data/status.json과 systemd 상태만 읽는다.

    /usr/bin/python3 scripts/status_tray.py                     # 실행
    /usr/bin/python3 scripts/status_tray.py --install-autostart # 로그인하면 자동으로 켜지게

- 시스템 파이썬으로 돈다(.venv가 아니라). 필요한 것: GTK(기본 설치), sudo apt install gir1.2-ayatanaappindicator3-0.1
- 앱 코드(app/)를 불러오지 않는다. 네트워크 포트를 쓰지 않는다. 비밀 정보를 읽지 않는다(.env를 열지 않음).

색: 초록 정상 / 파랑 점검 중 / 노랑 앞단 연결 안 됨 / 빨강 꺼짐·응답 없음 / 회색 끄는 중
상태가 바뀌면(점검 시작·끝, 서버 꺼짐·켜짐, 앞단 연결 끊김·복구) 알림을 띄운다.
"""

import argparse
import json
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ICON_DIR = Path(__file__).resolve().parent / "tray_icons"
SERVICE = "vdcheck"
REFRESH_SEC = 3
STALE_SEC = 30          # status.json이 이보다 오래 안 바뀌면 서버가 멈춘 것으로 본다
FRONT_GRACE_SEC = 30    # 앞단에 이보다 오래 못 닿으면 "연결 안 됨"
APP_NAME = "로봇 점검 서버"
STATUS_TEXT = {"running": "진행 중", "done": "완료", "failed": "실패", "cancelled": "중지됨"}


# ── 상태 판단 (GTK 없이 테스트할 수 있게 따로 둔다) ─────────────────────


def _parse(ts):
    try:
        return datetime.fromisoformat(ts) if ts else None
    except ValueError:
        return None


def ago(ts, now):
    t = _parse(ts)
    if t is None:
        return "없음"
    sec = max(0, int((now - t).total_seconds()))
    if sec < 60:
        return f"{sec}초 전"
    if sec < 3600:
        return f"{sec // 60}분 전"
    return t.strftime("%m-%d %H:%M")


def evaluate(service_active, status, now):
    """(색, 한 줄 요약, 자세한 줄 목록)."""
    if not service_active:
        return "red", "점검 서버 꺼짐", ["front에서 점검을 받을 수 없습니다. 메뉴의 [서버 켜기]로 켜세요."]
    if not status:
        return "red", "점검 서버 상태 파일 없음", ["서버가 막 켜졌거나 시작에 실패했습니다. [서버 로그 보기]로 확인하세요."]
    updated = _parse(status.get("updated_at"))
    if updated is None or (now - updated).total_seconds() > STALE_SEC:
        return "red", "점검 서버 응답 없음", [f"마지막 상태 기록: {ago(status.get('updated_at'), now)}. [서버 로그 보기]로 확인하세요."]
    front = status.get("front") or {}
    robots = status.get("robot_list") or {}
    runs = [r for r in status.get("runs", []) if r.get("status") == "running"]
    lines = [
        f"서버 켜진 시각: {ago(status.get('started_at'), now)}",
        f"앞단(front) 마지막 연결: {ago(front.get('last_contact_at'), now)}",
        f"로봇 목록: {robots.get('count', 0)}대 (갱신 {ago(robots.get('last_refresh_at'), now)})",
    ]
    if status.get("stopping"):
        return "gray", "점검 서버 끄는 중 (진행 중 점검 정리 대기)", lines
    contact = _parse(front.get("last_contact_at"))
    grace = max(FRONT_GRACE_SEC, 6 * float(front.get("poll_sec") or 5))
    if front.get("error") or contact is None or (now - contact).total_seconds() > grace:
        if not runs:  # 점검 중에는 결과 올리기 위주라 claim이 멈출 수 있다
            why = front.get("error") or "응답 없음"
            return "yellow", "앞단(front) 연결 안 됨", lines + [f"이유: {why}. 인터넷 연결을 확인하세요."]
    if runs:
        r = runs[0]
        more = f" 외 {len(runs) - 1}건" if len(runs) > 1 else ""
        return "blue", f"점검 중: {r.get('serial')} · {r.get('step') or '준비'}{more}", lines
    return "green", "점검 서버 정상", lines


def run_label(r):
    t = (r.get("created_at") or "")[11:16]
    text = STATUS_TEXT.get(r.get("status"), r.get("status"))
    warn = " ⚠ 로거 경고" if r.get("logger_warning") else ""
    who = r.get("requested_by") or ""
    return f"{t}  {r.get('serial') or '-'} ({r.get('model')})  {text}{warn}  · {who}"


def events(prev, cur, prev_active, cur_active):
    """알림할 일 목록: (제목, 내용, 긴급 여부)."""
    out = []
    if prev_active and not cur_active:
        out.append(("점검 서버가 꺼졌습니다", "front에서 점검을 받을 수 없습니다.", True))
    if prev_active is False and cur_active:
        out.append(("점검 서버가 켜졌습니다", "", False))
    if not prev or not cur:
        return out
    before = {(r.get("created_at"), r.get("serial")): r for r in prev.get("runs", [])}
    for r in cur.get("runs", []):
        key = (r.get("created_at"), r.get("serial"))
        old = before.get(key)
        if old is None and r.get("status") == "running":
            out.append((f"점검 시작: {r.get('serial')}", f"{r.get('model')} · 요청 {r.get('requested_by')}", False))
        elif old is not None and old.get("status") == "running" and r.get("status") != "running":
            text = STATUS_TEXT.get(r.get("status"), r.get("status"))
            if r.get("logger_warning"):
                out.append((f"점검 {text}: {r.get('serial')} — 로거 경고", "데이터 로거가 다시 켜지지 않았습니다. 로봇을 확인하세요.", True))
            else:
                out.append((f"점검 {text}: {r.get('serial')}", "", r.get("status") == "failed"))
    pf, cf = (prev.get("front") or {}).get("error"), (cur.get("front") or {}).get("error")
    if not pf and cf:
        out.append(("앞단(front) 연결 끊김", f"{cf}. 인터넷 연결을 확인하세요.", False))
    if pf and not cf:
        out.append(("앞단(front) 다시 연결됨", "", False))
    return out


def read_status(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def service_active():
    r = subprocess.run(["systemctl", "--user", "is-active", SERVICE], capture_output=True, text=True)
    return r.stdout.strip() in ("active", "deactivating", "reloading")


# ── 자동 시작 ────────────────────────────────────────────────────────


def install_autostart():
    target = Path.home() / ".config" / "autostart" / "vdcheck-tray.desktop"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "[Desktop Entry]\nType=Application\nName=로봇 점검 서버 상태\n"
        f"Exec=/usr/bin/python3 {Path(__file__).resolve()}\n"
        f"Icon={ICON_DIR / 'vdcheck-green.svg'}\nX-GNOME-Autostart-enabled=true\n",
        encoding="utf-8",
    )
    print(f"wrote {target}")


# ── GTK 아이콘 ───────────────────────────────────────────────────────


def main_gui(data_dir):
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as AppIndicator
    from gi.repository import GLib, Gtk

    status_path = data_dir / "status.json"
    ind = AppIndicator.Indicator.new("vdcheck-tray", "vdcheck-gray",
                                     AppIndicator.IndicatorCategory.APPLICATION_STATUS)
    ind.set_icon_theme_path(str(ICON_DIR))
    ind.set_status(AppIndicator.IndicatorStatus.ACTIVE)
    ind.set_title(APP_NAME)

    menu = Gtk.Menu()

    def info_item():
        item = Gtk.MenuItem(label="")
        item.set_sensitive(False)
        menu.append(item)
        return item

    summary = info_item()
    details = [info_item() for _ in range(5)]
    menu.append(Gtk.SeparatorMenuItem())
    today_item = Gtk.MenuItem(label="오늘 점검")
    today_menu = Gtk.Menu()
    today_item.set_submenu(today_menu)
    menu.append(today_item)
    menu.append(Gtk.SeparatorMenuItem())

    def spawn(args):
        try:
            subprocess.Popen(args, start_new_session=True)
        except OSError as exc:
            notify("실행하지 못했습니다", str(exc), True)

    def confirm(text):
        if not shutil.which("zenity"):
            return True
        return subprocess.run(["zenity", "--question", "--title", APP_NAME, "--width", "380", "--text", text]).returncode == 0

    def show_log(_):
        cmd = ["journalctl", "--user", "-u", SERVICE, "-n", "200", "-f"]
        spawn(["gnome-terminal", "--title", "점검 서버 로그", "--", *cmd] if shutil.which("gnome-terminal")
              else ["x-terminal-emulator", "-e", *cmd])

    def running_count():
        return (state["status"] or {}).get("capacity", {}).get("running", 0) if state["active"] else 0

    def restart(_):
        extra = "\n\n진행 중인 점검은 정리(녹화 파일 삭제, 로거 켜기)까지 끝낸 뒤 다시 켜집니다." if running_count() else ""
        if confirm("점검 서버를 다시 시작할까요?" + extra):
            spawn(["systemctl", "--user", "restart", SERVICE])

    def start(_):
        spawn(["systemctl", "--user", "start", SERVICE])

    def stop(_):
        extra = "\n\n진행 중인 점검은 정리까지 끝낸 뒤 꺼집니다." if running_count() else ""
        if confirm("점검 서버를 끌까요? 끄면 front에서 점검을 받을 수 없습니다." + extra):
            spawn(["systemctl", "--user", "stop", SERVICE])

    def add(label, cb):
        item = Gtk.MenuItem(label=label)
        item.connect("activate", cb)
        menu.append(item)
        return item

    add("서버 로그 보기", show_log)
    start_item = add("서버 켜기", start)
    restart_item = add("서버 다시 시작", restart)
    stop_item = add("서버 끄기", stop)
    menu.append(Gtk.SeparatorMenuItem())
    add("상태 아이콘 닫기", lambda _: Gtk.main_quit())
    menu.show_all()
    ind.set_menu(menu)

    def notify(title, body, urgent=False):
        if shutil.which("notify-send"):
            subprocess.Popen(["notify-send", "-a", APP_NAME, "-u", "critical" if urgent else "normal",
                              "-i", str(ICON_DIR / ("vdcheck-red.svg" if urgent else "vdcheck-green.svg")),
                              title, body])

    state = {"status": None, "active": None, "runs_key": None}

    def refresh():
        now = datetime.now().astimezone()
        active = service_active()
        status = read_status(status_path) if active else None
        if state["active"] is not None:
            for title, body, urgent in events(state["status"], status, state["active"], active):
                notify(title, body, urgent)
        color, head, lines = evaluate(active, status, now)
        ind.set_icon_full(f"vdcheck-{color}", head)
        ind.set_label("점검 중" if color == "blue" else "", "점검 중")
        summary.set_label(head)
        for i, item in enumerate(details):
            item.set_label(lines[i] if i < len(lines) else "")
            item.set_visible(i < len(lines))
        start_item.set_visible(not active)
        restart_item.set_visible(active)
        stop_item.set_visible(active)
        runs = (status or {}).get("runs", [])
        key = json.dumps(runs, sort_keys=True)
        if key != state["runs_key"]:  # 바뀌었을 때만 다시 만든다 (열려 있는 메뉴가 깜빡이지 않게)
            for child in today_menu.get_children():
                today_menu.remove(child)
            labels = [run_label(r) for r in reversed(runs)] or (["아직 없습니다"] if active else ["서버가 꺼져 있습니다"])
            for text in labels:
                item = Gtk.MenuItem(label=text)
                item.set_sensitive(False)
                today_menu.append(item)
            today_menu.show_all()
            today_item.set_label(f"오늘 점검 ({len(runs)}건)")
            state["runs_key"] = key
        state["status"], state["active"] = status, active
        return True

    refresh()
    GLib.timeout_add_seconds(REFRESH_SEC, refresh)
    Gtk.main()


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--data-dir", type=Path, default=ROOT / "data", help="서버의 data 폴더 (.env의 DATA_DIR을 바꿨다면)")
    p.add_argument("--install-autostart", action="store_true", help="로그인하면 자동으로 켜지게 등록")
    args = p.parse_args()
    if args.install_autostart:
        install_autostart()
        return
    try:
        main_gui(args.data_dir)
    except (ImportError, ValueError) as exc:
        sys.exit(f"상단바 아이콘을 띄울 수 없습니다: {exc}\n  sudo apt install gir1.2-ayatanaappindicator3-0.1")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
