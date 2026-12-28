"""Shelves, tags, loans, stats, settings, LAN/TLS info, health, and SSE routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse

from backend import config, integrations
from backend.models import LoanCreate, SettingsUpdate, ShelfCreate, ShelfUpdate

router = APIRouter(tags=["core"])


@router.get("/api/health")
def health(request: Request) -> dict[str, Any]:
    db = request.app.state.db
    settings = db.get_settings()
    counts = db.get_counts()
    return {
        "status": "ok",
        "app": config.APP_NAME,
        "version": config.APP_VERSION,
        "schema_version": getattr(db, "schema_version", 1),
        "offline_mode": settings["offline_mode"],
        "books_count": counts["books_count"],
        "pending_count": counts["pending_count"],
        "missing_cover_count": counts["missing_cover_count"],
        "enrichable_count": counts["enrichable_count"],
        "http_port": request.app.state.http_port,
        "https_port": request.app.state.https_port,
        "https_enabled": bool(request.app.state.https_enabled),
    }


@router.get("/api/lan/info")
def lan_info(request: Request) -> dict[str, Any]:
    certs_dir = request.app.state.certs_dir
    info = integrations.get_lan_info(
        request.app.state.http_port,
        request.app.state.https_port,
        certs_dir,
    )
    info.setdefault("ca_cert_url", "/api/lan/ca.crt")
    return info


@router.get("/api/lan/ca.crt")
def download_ca_cert(request: Request) -> Response:
    certs_dir = request.app.state.certs_dir
    ca_path = certs_dir / "ca.crt"
    if not ca_path.exists():
        try:
            ip = integrations.get_lan_ip()
            integrations.ensure_local_certs(certs_dir, ip)
        except Exception:
            pass
    if not ca_path.exists():
        raise HTTPException(status_code=404, detail="本地 CA 证书尚未生成")
    return FileResponse(
        path=str(ca_path),
        media_type="application/x-x509-ca-cert",
        filename="home-library-ca.crt",
    )


@router.get("/api/events")
async def sse_events(request: Request) -> StreamingResponse:
    broker = request.app.state.broker
    return StreamingResponse(
        broker.subscribe(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/api/shelves")
def list_shelves(request: Request) -> dict[str, Any]:
    return request.app.state.db.list_shelves()


@router.post("/api/shelves", status_code=201)
def create_shelf(request: Request, payload: ShelfCreate) -> dict[str, Any]:
    shelf = request.app.state.db.create_shelf(payload.model_dump())
    request.app.state.broker.publish("shelf_updated", {"action": "created", "shelf_id": shelf["id"]})
    return shelf


@router.patch("/api/shelves/{shelf_id}")
def update_shelf(request: Request, shelf_id: int, payload: ShelfUpdate) -> dict[str, Any]:
    updated = request.app.state.db.update_shelf(
        shelf_id, payload.model_dump(exclude_unset=True)
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="未找到该书架")
    request.app.state.broker.publish("shelf_updated", {"action": "updated", "shelf_id": shelf_id})
    return updated


@router.delete("/api/shelves/{shelf_id}")
def delete_shelf(request: Request, shelf_id: int) -> dict[str, Any]:
    res = request.app.state.db.delete_shelf(shelf_id)
    if res is None:
        raise HTTPException(status_code=404, detail="未找到该书架")
    request.app.state.broker.publish("shelf_updated", {"action": "deleted", "shelf_id": shelf_id})
    return res


@router.get("/api/tags")
def list_tags(request: Request) -> dict[str, Any]:
    return {"items": request.app.state.db.list_tags()}


@router.get("/api/loans")
def list_loans(
    request: Request,
    status: str = Query(default="all", pattern="^(all|active|returned)$"),
    book_id: int | None = Query(default=None),
) -> dict[str, Any]:
    return request.app.state.db.list_loans(status=status, book_id=book_id)


@router.post("/api/loans", status_code=201)
def create_loan(request: Request, payload: LoanCreate) -> dict[str, Any]:
    loan, err = request.app.state.db.create_loan(
        book_id=payload.book_id,
        borrower=payload.borrower,
        due_date=payload.due_date,
        notes=payload.notes,
    )
    if err == "not_found":
        raise HTTPException(status_code=404, detail="未找到该书籍")
    if err == "all_loaned":
        raise HTTPException(status_code=409, detail="该书籍全部复本均已借出")
    request.app.state.broker.publish("loan_updated", {"action": "created", "loan": loan})
    return loan  # type: ignore[return-value]


@router.post("/api/loans/{loan_id}/return")
def return_loan(request: Request, loan_id: int) -> dict[str, Any]:
    loan = request.app.state.db.return_loan(loan_id)
    if loan is None:
        raise HTTPException(status_code=404, detail="未找到该借阅记录")
    request.app.state.broker.publish("loan_updated", {"action": "returned", "loan": loan})
    return loan


@router.delete("/api/loans/{loan_id}")
def delete_loan(request: Request, loan_id: int) -> dict[str, Any]:
    deleted = request.app.state.db.delete_loan(loan_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="未找到该借阅记录")
    request.app.state.broker.publish("loan_updated", {"action": "deleted", "loan": {"id": loan_id}})
    return {"deleted": True, "id": loan_id}


@router.get("/api/stats")
def get_stats(request: Request) -> dict[str, Any]:
    covers_count = request.app.state.covers_db.count()
    return request.app.state.db.get_stats(covers_count=covers_count)


@router.get("/api/settings")
def get_settings(request: Request) -> dict[str, Any]:
    return request.app.state.db.get_settings()


@router.patch("/api/settings")
def patch_settings(request: Request, payload: SettingsUpdate) -> dict[str, Any]:
    updated = request.app.state.db.update_settings(payload.model_dump(exclude_unset=True))
    request.app.state.broker.publish("settings_updated", {"settings": updated})
    return updated
