"""Book CRUD + FTS5 search routes (`/api/books*`)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from backend.models import BookCreate, BookUpdate

router = APIRouter(tags=["books"])


@router.get("/api/books")
def list_books(
    request: Request,
    q: str = Query(default=""),
    shelf_id: int | None = Query(default=None),
    read_status: str = Query(default=""),
    loan_status: str = Query(default="all"),
    metadata_status: str = Query(default=""),
    tag: str = Query(default=""),
    category: str = Query(default=""),
    sort: str = Query(default="created_at"),
    order: str = Query(default="desc"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=40, ge=1, le=200),
) -> dict[str, Any]:
    db = request.app.state.db
    return db.list_books(
        q=q,
        shelf_id=shelf_id,
        read_status=read_status,
        loan_status=loan_status,
        metadata_status=metadata_status,
        tag=tag,
        category=category,
        sort=sort,
        order=order,
        page=page,
        page_size=page_size,
    )


@router.get("/api/books/{book_id}")
def get_book(request: Request, book_id: int) -> dict[str, Any]:
    db = request.app.state.db
    book = db.get_book(book_id)
    if book is None:
        raise HTTPException(status_code=404, detail="未找到该图书")
    return book


@router.post("/api/books", status_code=201)
def create_book(request: Request, payload: BookCreate) -> dict[str, Any]:
    db = request.app.state.db
    broker = request.app.state.broker

    data = payload.model_dump()
    if not data["title"] and not data["isbn"]:
        raise HTTPException(status_code=400, detail="请至少填写书名或 ISBN")
    if not data["title"]:
        data["title"] = f"待补全书目 ({data['isbn']})"
        if data["metadata_status"] == "manual":
            data["metadata_status"] = "pending"

    book = db.create_book(data)
    broker.publish("book_created", {"book": book})
    return book


@router.patch("/api/books/{book_id}")
def update_book(request: Request, book_id: int, payload: BookUpdate) -> dict[str, Any]:
    db = request.app.state.db
    broker = request.app.state.broker

    fields = payload.model_dump(exclude_unset=True)
    updated = db.update_book(book_id, fields)
    if updated is None:
        raise HTTPException(status_code=404, detail="未找到该图书")
    broker.publish("book_updated", {"book": updated})
    return updated


@router.delete("/api/books/{book_id}")
def delete_book(request: Request, book_id: int) -> dict[str, Any]:
    db = request.app.state.db
    covers_db = request.app.state.covers_db
    broker = request.app.state.broker

    deleted = db.delete_book(book_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="未找到该图书")
    covers_db.delete(book_id)
    broker.publish("book_deleted", {"id": book_id})
    return {"deleted": True, "id": book_id}
