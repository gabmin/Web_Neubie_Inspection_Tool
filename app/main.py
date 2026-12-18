import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, Form, Request
from fastapi.responses import (
    FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.inspection.flow import LOGGER_ERROR, RunStatus
from app.results.calview import calview_label, calview_pdf_name
from app.results.report import build_report, report_filename
from app.core.security import RateLimiter, SecurityHeadersMiddleware
from app.inspection.manager import InspectionManager
from app.core.models_config import get_models_config
from app.inspection.parsers import ansi_segments
from app.robot.robot_list import DEFAULT_MODEL, MODEL_ALIASES, NOT_REGISTERED, RobotDirectory, normalize_serial
from app.core.settings import get_settings
from app.core.validation import InputError
from app.relay.worker import RelayWorker
from app.results.viewer import LAYOUTS, viewer_url

WEB_DIR = Path(__file__).resolve().parent / "web"
templates = Jinja2Templates(directory=WEB_DIR / "templates")
templates.env.filters["ansi_segments"] = ansi_segments
# CSS·JS 주소에 버전을 붙여, 서버를 고친 뒤 브라우저가 예전 파일을 쓰지 않게 한다
templates.env.globals["static_version"] = int(max(
    p.stat().st_mtime for p in (WEB_DIR / "static").iterdir() if p.is_file()
))

SSE_KEEPALIVE_SEC = 15

# 앱 자체 로그(로봇 목록 갱신, 보관 기간 정리 등)를 INFO부터 서버 로그(journalctl)에 남긴다.
# 원격 출력·비밀번호는 여기로 오지 않는다 (상세 로그는 data/runs/<id>/log.txt)
_app_log = logging.getLogger("app")
if not _app_log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
    _app_log.addHandler(_handler)
    _app_log.setLevel(logging.INFO)


def _same_origin(request: Request) -> bool:
    """POST는 같은 사이트에서 온 것만 받는다 (CSRF 방어, CLAUDE.md 7.4)."""
    source = request.headers.get("origin") or request.headers.get("referer")
    if not source:
        return False
    host = request.headers.get("host", "")
    return urlsplit(source).netloc == host


def _snapshot(run) -> dict:
    data = run.to_dict()
    # 진행 화면에는 큰 QC 원본을 보내지 않는다 (결과 화면에서 서버가 그린다).
    # 상세 로그(run.log)는 to_dict에 없다. 브라우저로 보내지 않고 서버 파일에만 남긴다
    data.pop("qc_lines", None)
    return data


def create_app(manager: InspectionManager | None = None) -> FastAPI:
    settings = manager.settings if manager else get_settings()
    # 설정 파일이 잘못됐으면 요청을 받기 전에 바로 죽는다
    models_config = manager.models_config if manager else get_models_config()
    manager = manager or InspectionManager(settings, models_config)
    # 시트의 기체 종류가 가리키는 기종이 config/models.yaml에 모두 있어야 한다
    missing = ({DEFAULT_MODEL} | set(MODEL_ALIASES.values())) - set(models_config.models)
    if missing:
        raise RuntimeError(f"config/models.yaml에 기종이 없습니다: {sorted(missing)}")

    robots = RobotDirectory(
        settings.robot_list_path, settings.data_dir / "robots.json",
        settings.robot_list_url, settings.robot_list_token, settings.robot_list_refresh_sec,
    )
    start_limiter = RateLimiter(settings.start_rate_limit, settings.start_rate_window_sec)
    # 앞단(구글 Apps Script) 연동. 설정이 있을 때만 켠다 (app/relay)
    relay = RelayWorker(settings, manager, robots, models_config) if settings.relay_enabled else None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        cleanup = asyncio.create_task(manager.run_cleanup_loop())
        robot_refresh = asyncio.create_task(robots.run_refresh_loop())
        relay_poll = asyncio.create_task(relay.run_forever()) if relay else None
        yield
        # 새 요청은 더 가져오지 않는다
        if relay_poll:
            relay_poll.cancel()
        cleanup.cancel()
        robot_refresh.cancel()
        # 서버를 끌 때 진행 중인 점검은 정리 단계까지 끝낸다
        await manager.shutdown()
        if relay:
            await relay.drain()

    docs_kwargs = (
        {"docs_url": None, "redoc_url": None, "openapi_url": None}
        if settings.is_production
        else {}
    )
    app = FastAPI(title="VD프렌즈 로봇 점검", debug=False, lifespan=lifespan, **docs_kwargs)
    app.state.manager = manager
    app.add_middleware(SecurityHeadersMiddleware)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception):
        # 사용자에게 스택 트레이스를 보여주지 않는다 (CLAUDE.md 7.4)
        return HTMLResponse("서버 오류가 발생했습니다. 뉴빌리티 담당자에게 문의하세요.", status_code=500)
    app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")
    viewer_available = (settings.viewer_dir / "index.html").exists()
    if viewer_available:
        app.mount("/viewer", StaticFiles(directory=settings.viewer_dir, html=True), name="viewer")

    def render_start(request: Request, error: str = "", form: dict | None = None, status_code: int = 200):
        return templates.TemplateResponse(
            request, "start.html",
            {"error": error, "form": form or {}, "list_ready": robots.available},
            status_code=status_code,
        )

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    # 시리얼 번호로 IP·기종 찾기 (시작 화면이 IP 칸과 기종을 채우는 데 쓴다)
    @app.get("/robots/lookup")
    async def robot_lookup(serial: str = ""):
        try:
            entry = await robots.lookup(serial)
        except InputError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        if entry is None or entry.ip is None:
            return JSONResponse({"error": NOT_REGISTERED}, status_code=404)
        return {"ip": entry.ip, "model": entry.model or DEFAULT_MODEL}

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return render_start(request)

    # 점검 작업(asyncio 태스크)을 만들므로 async로 둔다 (동기 함수는 스레드에서 돌아 이벤트 루프가 없다)
    @app.post("/runs")
    async def start_run(request: Request, serial: str = Form("")):
        form = {"serial": serial}
        if not _same_origin(request):
            return render_start(request, "잘못된 요청입니다. 페이지를 새로고침한 뒤 다시 시도하세요.", form, 403)
        client_ip = request.client.host if request.client else ""
        if not start_limiter.allow(client_ip):
            return render_start(request, "점검 시작 요청이 너무 많습니다. 잠시 뒤 다시 시도하세요.", form, 429)
        try:
            serial = normalize_serial(serial)
            entry = await robots.lookup(serial)
            if entry is None or entry.ip is None:
                raise InputError(NOT_REGISTERED)
            run = manager.start(entry.model or DEFAULT_MODEL, entry.ip, client_ip, serial)
        except InputError as exc:
            return render_start(request, str(exc), form, 400)
        return RedirectResponse(f"/runs/{run.id}", status_code=303)

    def get_run_or_404(request: Request, run_id: str):
        run = manager.get(run_id)
        if run is None:
            return None, templates.TemplateResponse(request, "not_found.html", {}, status_code=404)
        return run, None

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    def run_page(request: Request, run_id: str):
        run, not_found = get_run_or_404(request, run_id)
        if not_found:
            return not_found
        model = models_config.models[run.model_code]
        viewers = {}
        if viewer_available:
            for kind, info in run.viewer_files.items():
                viewers[kind] = viewer_url(str(request.base_url), run.id, kind, info["file"], info["end"])
        return templates.TemplateResponse(
            request, "run.html",
            {"run": run, "snapshot": _snapshot(run), "cameras": model.cameras, "viewers": viewers,
             "viewer_available": viewer_available,
             "running": run.status == RunStatus.RUNNING, "logger_error": LOGGER_ERROR,
             "qc_failed_count": sum(
                 1 for sec in (run.qc_summary or {}).get("sections", [])
                 for item in sec["items"] if item["ok"] is False
             )},
        )

    @app.get("/runs/{run_id}/files/{file_name}")
    def run_file(run_id: str, file_name: str):
        """뷰어가 여는 MCAP 파일. 그 점검이 만든 파일 이름만 허용한다 (임의 경로 접근 차단).

        FileResponse는 HTTP Range 요청을 지원한다. 뷰어는 큰 파일을 나눠서 읽는다.
        """
        run = manager.get(run_id)
        allowed = {info["file"] for info in run.viewer_files.values()} if run else set()
        if file_name not in allowed:
            return HTMLResponse("", status_code=404)
        path = settings.data_dir / "runs" / run.id / file_name
        if not path.is_file():
            return HTMLResponse("", status_code=404)
        return FileResponse(path, media_type="application/octet-stream")

    @app.get("/runs/{run_id}/calview", response_class=HTMLResponse)
    def calview_page(request: Request, run_id: str):
        """캘리 확인 3D 화면 (app/web/static/calview.js). 데이터가 없으면 결과 화면으로 돌려보낸다."""
        run, not_found = get_run_or_404(request, run_id)
        if not_found:
            return not_found
        if not run.calview or run.status == RunStatus.RUNNING:
            return RedirectResponse(f"/runs/{run.id}", status_code=303)
        return templates.TemplateResponse(
            request, "calview.html",
            {"run": run, "label": calview_label(run), "pdf_name": calview_pdf_name(run)},
        )

    @app.get("/runs/{run_id}/calview.json.gz")
    def calview_data(run_id: str):
        """3D 화면용 데이터 (gzip JSON). 화면 JS가 직접 압축을 푼다 (Content-Encoding을 붙이지 않는다)."""
        run = manager.get(run_id)
        if run is None or not run.calview:
            return HTMLResponse("", status_code=404)
        path = settings.data_dir / "runs" / run.id / run.calview
        if not path.is_file():
            return HTMLResponse("", status_code=404)
        return FileResponse(path, media_type="application/gzip")

    @app.get("/runs/{run_id}/report.pdf")
    async def run_report(run_id: str):
        run = manager.get(run_id)
        if run is None or run.status == RunStatus.RUNNING:
            return HTMLResponse("", status_code=404)
        model = models_config.models[run.model_code]
        pdf = await asyncio.to_thread(build_report, run, model, settings.data_dir / "runs" / run.id)
        name = report_filename(run)
        return Response(
            pdf, media_type="application/pdf",
            # 한글 파일 이름은 filename*(RFC 5987)로, 옛 브라우저용 filename은 ASCII로
            headers={"Content-Disposition": f"attachment; filename=\"qc-report.pdf\"; filename*=UTF-8''{quote(name)}"},
        )

    @app.get("/runs/{run_id}/layouts/vdcheck-{kind}.json")
    def run_layout(run_id: str, kind: str):
        run = manager.get(run_id)
        if run is None or kind not in LAYOUTS:
            return HTMLResponse("", status_code=404)
        return JSONResponse(LAYOUTS[kind](models_config.models[run.model_code]))

    @app.post("/runs/{run_id}/stop")
    async def stop_run(request: Request, run_id: str):
        if not _same_origin(request):
            return HTMLResponse("잘못된 요청입니다.", status_code=403)
        manager.stop(run_id)
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @app.get("/runs/{run_id}/events")
    async def run_events(request: Request, run_id: str):
        run = manager.get(run_id)
        if run is None:
            return HTMLResponse("", status_code=404)

        async def stream():
            queue = run.subscribe()
            try:
                while True:
                    yield f"data: {json.dumps(_snapshot(run), ensure_ascii=False)}\n\n"
                    if run.status != RunStatus.RUNNING:
                        return
                    try:
                        await asyncio.wait_for(queue.get(), SSE_KEEPALIVE_SEC)
                        # 출력이 몰릴 때 한 번에 묶어서 보낸다
                        await asyncio.sleep(0.3)
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                    if await request.is_disconnected():
                        return
            finally:
                run.unsubscribe(queue)

        return StreamingResponse(
            stream(), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app
