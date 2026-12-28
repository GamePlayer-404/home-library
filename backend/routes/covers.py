"""Cover serving (ETag/304/immutable WebP) and manual cover upload/delete routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, File, HTTPException, Query, Request, Response, UploadFile

from backend import integrations

router = APIRouter(tags=["covers"])

MAX_COVER_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB


def _etag_matches(header_val: str | None, etag: str) -> bool:
    if not header_val:
        return False
    for part in header_val.split(","):
        token = part.strip()
        if token == "*":
            return True
        if token.startswith("W/"):
            token = token[2:].strip()
        token = token.strip('"')
        if token == etag:
            return True
    return False


@router.get("/api/covers/{book_id}")
def get_cover(
    request: Request,
    book_id: int,
    size: str = Query(default="thumb", pattern="^(thumb|medium)$"),
) -> Response:
    covers_db = request.app.state.covers_db
    result = covers_db.get(book_id, size=size)
    if result is None:
        raise HTTPException(status_code=404, detail="该图书暂无封面")
    data, etag = result
    headers = {
        "ETag": f'"{etag}"',
        "Cache-Control": "public, max-age=31536000, immutable",
    }
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    return Response(content=data, media_type="image/webp", headers=headers)


@router.post("/api/books/{book_id}/cover")
async def upload_cover(
    request: Request,
    book_id: int,
    file: UploadFile = File(...),
) -> dict[str, Any]:
    db = request.app.state.db
    covers_db = request.app.state.covers_db
    broker = request.app.state.broker

    book = db.get_book(book_id)
    if book is None:
        raise HTTPException(status_code=404, detail="未找到该图书")

    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="上传的封面文件为空")
    if len(raw) > MAX_COVER_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="封面图片过大，请上传 20MB 以内的图片")

    try:
        thumb_webp, medium_webp = integrations.optimize_cover_bytes(raw)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"无法解析图片文件: {exc}") from exc

    etag = covers_db.put(book_id, thumb_webp, medium_webp)
    updated = db.set_book_cover_meta(book_id, True, etag, manual=True)
    if updated:
        broker.publish("book_updated", {"book": updated})
    return {
        "book_id": book_id,
        "has_cover": True,
        "cover_etag": etag,
        "cover_thumb_url": f"/api/covers/{book_id}?size=thumb&v={etag}",
        "cover_medium_url": f"/api/covers/{book_id}?size=medium&v={etag}",
    }


@router.delete("/api/books/{book_id}/cover")
def delete_cover(request: Request, book_id: int) -> dict[str, Any]:
    db = request.app.state.db
    covers_db = request.app.state.covers_db
    broker = request.app.state.broker

    book = db.get_book(book_id)
    if book is None:
        raise HTTPException(status_code=404, detail="未找到该图书")
    covers_db.delete(book_id)
    updated = db.set_book_cover_meta(book_id, False, "", manual=False)
    if updated:
        broker.publish("book_updated", {"book": updated})
    return {"deleted": True, "book_id": book_id}
