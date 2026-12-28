"""FastAPI application factory for 家藏书阁 (Home Library — Pure Books Edition)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from backend import config
from backend.covers_db import CoversDB
from backend.db import LibraryDB
from backend.events import EventBroker
from backend.routes import books, covers, io_maintenance, scan, shelves_loans


def create_app(
    *,
    data_dir: Path | None = None,
    http_port: int | None = None,
    https_port: int | None = None,
    https_enabled: bool = False,
) -> FastAPI:
    resolved_data_dir = Path(data_dir).resolve() if data_dir is not None else config.get_data_dir()
    resolved_data_dir.mkdir(parents=True, exist_ok=True)
    certs_dir = resolved_data_dir / "certs"
    certs_dir.mkdir(parents=True, exist_ok=True)

    db = LibraryDB(resolved_data_dir / "library.db")
    covers_db = CoversDB(resolved_data_dir / "covers.db")
    event_broker = EventBroker()

    bg_tasks: set[asyncio.Task] = set()

    def track_bg_task(task: asyncio.Task) -> asyncio.Task:
        bg_tasks.add(task)
        task.add_done_callback(bg_tasks.discard)
        return task

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        app_instance.state.db.prewarm()
        app_instance.state.covers_db.prewarm_thumbs()
        try:
            yield
        finally:
            pending_tasks = list(bg_tasks)
            for t in pending_tasks:
                t.cancel()
            if pending_tasks:
                await asyncio.gather(*pending_tasks, return_exceptions=True)
            bg_tasks.clear()
            try:
                app_instance.state.db.optimize(vacuum=False)
            except Exception:
                pass
            app_instance.state.db.close()
            app_instance.state.covers_db.close()

    app = FastAPI(
        title=config.APP_NAME,
        version=config.APP_VERSION,
        lifespan=lifespan,
    )

    app.state.data_dir = resolved_data_dir
    app.state.certs_dir = certs_dir
    app.state.db = db
    app.state.covers_db = covers_db
    app.state.broker = event_broker
    app.state.bg_tasks = bg_tasks
    app.state.track_bg_task = track_bg_task
    app.state.inline_cover_budget = 2.5
    app.state.http_port = http_port if http_port is not None else config.HTTP_PORT
    app.state.https_port = https_port if https_port is not None else config.HTTPS_PORT
    app.state.https_enabled = https_enabled

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Register API routers (scan before books so /api/books/enrich-pending matches first)
    app.include_router(scan.router)
    app.include_router(books.router)
    app.include_router(covers.router)
    app.include_router(shelves_loans.router)
    app.include_router(io_maintenance.router)

    frontend_dir = config.FRONTEND_DIR
    _no_cache_headers = {"Cache-Control": "no-cache, no-store, must-revalidate"}

    @app.get("/", include_in_schema=False)
    def serve_desktop_index():
        index_path = frontend_dir / "index.html"
        if index_path.exists():
            return FileResponse(
                str(index_path),
                media_type="text/html; charset=utf-8",
                headers=_no_cache_headers,
            )
        return HTMLResponse(
            "<h1>家藏书阁</h1><p>前端文件尚未就绪 (frontend/index.html)。</p>",
            status_code=200,
            headers=_no_cache_headers,
        )

    @app.get("/mobile", include_in_schema=False)
    @app.get("/mobile/", include_in_schema=False)
    def serve_mobile_index():
        mobile_path = frontend_dir / "mobile.html"
        if mobile_path.exists():
            return FileResponse(
                str(mobile_path),
                media_type="text/html; charset=utf-8",
                headers=_no_cache_headers,
            )
        return HTMLResponse(
            "<h1>家藏书阁 · 手机扫码端</h1><p>移动端页面尚未就绪 (frontend/mobile.html)。</p>",
            status_code=200,
            headers=_no_cache_headers,
        )

    app.mount(
        "/static",
        StaticFiles(directory=str(frontend_dir), check_dir=False),
        name="static",
    )

    return app


_default_app: FastAPI | None = None


def __getattr__(name: str):
    """Lazily instantiate default ASGI `app` only when explicitly imported."""
    global _default_app
    if name == "app":
        if _default_app is None:
            _default_app = create_app()
        return _default_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
