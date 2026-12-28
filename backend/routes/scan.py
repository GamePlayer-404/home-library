"""ISBN barcode scan check-in, online metadata enrichment, and fast real-cover fetching."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse

from backend import integrations
from backend.models import EnrichPendingRequest, EnrichRequest, ScanRequest

router = APIRouter(tags=["scan"])


def _is_placeholder_title(title: str) -> bool:
    t = (title or "").strip()
    return not t or t.startswith(("待补全", "未命名"))


def _payload_has_cover_hint(payload: dict[str, Any] | None) -> bool:
    if not isinstance(payload, dict):
        return False
    if str(payload.get("cover_url") or "").strip():
        return True
    cands = payload.get("cover_candidates")
    return isinstance(cands, list) and any(str(u or "").strip() for u in cands)


def _update_cache_winning_cover(
    db: Any,
    isbn: str,
    winning_url: str,
    base_payload: dict[str, Any] | None = None,
) -> None:
    """Persist a newly discovered winning real cover URL back into isbn_cache."""
    if not isbn or not winning_url:
        return
    try:
        cached = db.get_isbn_cache(isbn)
        if cached and isinstance(cached.get("payload"), dict):
            payload = dict(cached["payload"])
            source = str(cached.get("source") or payload.get("source") or "cache")
        elif isinstance(base_payload, dict) and base_payload.get("title"):
            payload = dict(base_payload)
            source = str(payload.get("source") or "online")
        else:
            return

        payload["cover_url"] = winning_url
        existing_cands = payload.get("cover_candidates")
        cands = (
            [str(u).strip() for u in existing_cands if str(u or "").strip()]
            if isinstance(existing_cands, list)
            else []
        )
        if winning_url in cands:
            cands.remove(winning_url)
        cands.insert(0, winning_url)
        payload["cover_candidates"] = cands
        db.put_isbn_cache(isbn, payload, source)
    except Exception:
        pass


async def _resolve_isbn_metadata(
    db: Any,
    isbn: str,
    settings: dict[str, Any],
    *,
    bypass_cache: bool = False,
    allow_network: bool = True,
    require_cover_hint: bool = False,
) -> tuple[dict[str, Any] | None, str, bool]:
    """Resolve ISBN metadata via local cache + Chinese-first online providers.

    Returns ``(payload_dict_or_none, source, offline_flag)``.
    """
    cached_fallback: tuple[dict[str, Any], str] | None = None
    if not bypass_cache:
        cached = db.get_isbn_cache(isbn)
        if cached and isinstance(cached.get("payload"), dict):
            payload = cached["payload"]
            if payload.get("title"):
                src = str(cached.get("source") or payload.get("source") or "cache")
                if not require_cover_hint or _payload_has_cover_hint(payload):
                    return payload, src, False
                cached_fallback = (payload, src)

    if not allow_network or settings.get("offline_mode", False):
        if cached_fallback is not None:
            return cached_fallback[0], cached_fallback[1], False
        return None, "", True

    result = await integrations.lookup_isbn(
        isbn,
        custom_api_url=str(settings.get("custom_api_url", "")),
        custom_api_key=str(settings.get("custom_api_key", "")),
        offline_mode=False,
        timeout=6.0,
    )
    if getattr(result, "found", False):
        payload = result.to_dict() if hasattr(result, "to_dict") else dict(result)
        source = str(payload.get("source") or "online")
        if payload.get("title"):
            db.put_isbn_cache(isbn, payload, source)
            return payload, source, False

    if cached_fallback is not None:
        return cached_fallback[0], cached_fallback[1], bool(getattr(result, "offline", False))
    return None, "", bool(getattr(result, "offline", False))


def _build_cover_lookup_payload(
    isbn: str,
    meta: dict[str, Any] | None = None,
    book: dict[str, Any] | None = None,
) -> dict[str, Any]:
    base: dict[str, Any] = {}
    if isinstance(book, dict):
        base.update(
            {
                "found": True,
                "isbn": isbn or str(book.get("isbn") or ""),
                "title": str(book.get("title") or ""),
                "subtitle": str(book.get("subtitle") or ""),
                "authors": list(book.get("authors") or []),
                "translators": list(book.get("translators") or []),
                "publisher": str(book.get("publisher") or ""),
                "pub_year": str(book.get("pub_year") or ""),
                "source": str(book.get("metadata_source") or ""),
            }
        )
    if isinstance(meta, dict):
        for k, v in meta.items():
            if v not in (None, "", []):
                base[k] = v
    base["isbn"] = isbn or str(base.get("isbn") or "")
    base["found"] = True
    return base


async def _fetch_and_store_best_cover(
    db: Any,
    covers_db: Any,
    book_id: int,
    lookup_payload: dict[str, Any],
    *,
    timeout: float = 10.0,
    update_db: bool = True,
) -> tuple[bool, str, str]:
    """Hunt best real cover via ``fetch_best_cover`` and store in covers.db. Never raises."""
    try:
        lookup_obj = integrations.build_lookup_result(lookup_payload)
        best = await integrations.fetch_best_cover(lookup_obj, timeout=timeout)
        if not best:
            return False, "", ""
        thumb_webp, medium_webp, winning_url = best
        etag = covers_db.put(book_id, thumb_webp, medium_webp)
        if update_db:
            db.set_book_cover_meta(book_id, True, etag, manual=False)
        isbn_key = str(lookup_payload.get("isbn") or "")
        if isbn_key and winning_url:
            _update_cache_winning_cover(db, isbn_key, winning_url, base_payload=lookup_payload)
        return True, etag, winning_url
    except asyncio.CancelledError:
        raise
    except Exception:
        return False, "", ""


def _schedule_bg_cover_hunt(
    request: Request,
    book_id: int,
    lookup_payload: dict[str, Any],
    *,
    publish_state: dict[str, bool] | None = None,
    timeout: float = 10.0,
) -> asyncio.Task:
    """Launch a tracked background task to fetch real cover & emit SSE ``book_updated``."""
    db = request.app.state.db
    covers_db = request.app.state.covers_db
    broker = request.app.state.broker
    state = publish_state if publish_state is not None else {"publish_on_complete": True}

    async def _job() -> bool:
        ok, _etag, _url = await _fetch_and_store_best_cover(
            db,
            covers_db,
            book_id,
            lookup_payload,
            timeout=timeout,
            update_db=True,
        )
        if ok and state.get("publish_on_complete", True):
            refreshed = db.get_book(book_id)
            if refreshed is not None:
                broker.publish("book_updated", {"book": refreshed})
        return ok

    task = asyncio.create_task(_job())
    return request.app.state.track_bg_task(task)


@router.post("/api/scan")
async def scan_book(request: Request, req: ScanRequest) -> Any:
    db = request.app.state.db
    broker = request.app.state.broker

    norm_isbn = integrations.normalize_isbn(req.isbn)
    if not norm_isbn:
        return JSONResponse(
            status_code=400,
            content={
                "detail": "无效的 ISBN 条码（请确认 10 位或 13 位标准图书 ISBN）",
                "code": "invalid_isbn",
                "raw_isbn": req.isbn,
            },
        )

    settings = db.get_settings()
    existing = db.find_book_by_isbn(norm_isbn)

    # Wireless scanner push-only mode (does not write to DB)
    if req.push_only:
        preview: dict[str, Any] | None = None
        offline = False
        if existing is None:
            meta, _src, offline = await _resolve_isbn_metadata(
                db,
                norm_isbn,
                settings,
                allow_network=bool(settings.get("auto_enrich_on_scan", True)),
            )
            preview = meta
        event_payload = {
            "isbn": norm_isbn,
            "exists": existing is not None,
            "book": existing,
            "preview": preview,
            "offline": offline,
            "source": req.source,
            "shelf_id": req.shelf_id,
            "tags": req.tags,
        }
        broker.publish("mobile_scan_push", event_payload)
        return {
            "action": "pushed",
            "isbn": norm_isbn,
            "exists": existing is not None,
            "book": existing,
            "preview": preview,
            "offline": offline,
            "source": req.source,
            "message": "已推送至电脑端" if existing is None else "书库已有此书，已推送至电脑端",
        }

    # Duplicate handling
    if existing is not None:
        if (
            not existing["has_cover"]
            and not existing.get("cover_manual")
            and not settings.get("offline_mode", False)
        ):
            cached = db.get_isbn_cache(norm_isbn)
            cached_meta = cached.get("payload") if cached else None
            _schedule_bg_cover_hunt(
                request,
                existing["id"],
                _build_cover_lookup_payload(norm_isbn, cached_meta, existing),
            )

        if not req.force_add_copy:
            broker.publish(
                "scan_duplicate",
                {
                    "isbn": norm_isbn,
                    "book": existing,
                    "source": req.source,
                },
            )
            return {
                "action": "duplicate",
                "isbn": norm_isbn,
                "exists": True,
                "book": existing,
                "preview": None,
                "offline": False,
                "source": req.source,
                "message": f"书库中已有《{existing['title']}》",
            }

        updated = db.increment_book_copies(existing["id"], extra_tags=req.tags)
        broker.publish("book_updated", {"book": updated})
        broker.publish(
            "scan_checkin",
            {
                "action": "incremented",
                "isbn": norm_isbn,
                "book": updated,
                "source": req.source,
                "offline": False,
            },
        )
        return {
            "action": "incremented",
            "isbn": norm_isbn,
            "exists": True,
            "book": updated,
            "preview": None,
            "offline": False,
            "source": req.source,
            "message": f"已增加复本（当前 {updated['copies']} 本）",
        }

    # New book check-in
    shelf_id = req.shelf_id if req.shelf_id is not None else settings.get("default_shelf_id")
    allow_net = bool(settings.get("auto_enrich_on_scan", True))
    meta, source, offline = await _resolve_isbn_metadata(
        db, norm_isbn, settings, allow_network=allow_net
    )

    if meta is not None and meta.get("title"):
        book_data: dict[str, Any] = {
            "isbn": norm_isbn,
            "title": meta.get("title", ""),
            "subtitle": meta.get("subtitle", ""),
            "authors": meta.get("authors", []),
            "translators": meta.get("translators", []),
            "publisher": meta.get("publisher", ""),
            "pub_year": meta.get("pub_year", ""),
            "pages": meta.get("pages", ""),
            "price": meta.get("price", ""),
            "binding": meta.get("binding", ""),
            "clc_code": meta.get("clc_code", ""),
            "category": meta.get("category", ""),
            "summary": meta.get("summary", ""),
            "shelf_id": shelf_id,
            "tags": req.tags,
            "metadata_status": "complete",
            "metadata_source": source,
        }
        book = db.create_book(book_data)

        if not settings.get("offline_mode", False) and allow_net:
            publish_state = {"publish_on_complete": False}
            lookup_payload = _build_cover_lookup_payload(norm_isbn, meta, book)
            cover_task = _schedule_bg_cover_hunt(
                request,
                book["id"],
                lookup_payload,
                publish_state=publish_state,
                timeout=10.0,
            )
            budget = float(getattr(request.app.state, "inline_cover_budget", 2.5))
            if budget > 0:
                await asyncio.wait({cover_task}, timeout=budget)
            if cover_task.done():
                book = db.get_book(book["id"]) or book
            else:
                publish_state["publish_on_complete"] = True

        action = "created"
        message = f"已入库：《{book['title']}》"
    else:
        book_data = {
            "isbn": norm_isbn,
            "title": f"待补全书目 ({norm_isbn})",
            "shelf_id": shelf_id,
            "tags": req.tags,
            "metadata_status": "pending",
            "metadata_source": "",
        }
        book = db.create_book(book_data)
        action = "queued_offline"
        message = (
            "当前离线，已暂存入库（联网后可一键补全）"
            if offline
            else "未查到线上书目信息，已暂存为待补全"
        )

    broker.publish("book_created", {"book": book})
    broker.publish(
        "scan_checkin",
        {
            "action": action,
            "isbn": norm_isbn,
            "book": book,
            "source": req.source,
            "offline": offline,
        },
    )
    return {
        "action": action,
        "isbn": norm_isbn,
        "exists": False,
        "book": book,
        "preview": None,
        "offline": offline,
        "source": req.source,
        "message": message,
    }


@router.post("/api/books/enrich-pending")
async def enrich_pending_books(
    request: Request,
    req: EnrichPendingRequest = Body(default_factory=EnrichPendingRequest),
) -> dict[str, Any]:
    db = request.app.state.db
    covers_db = request.app.state.covers_db
    broker = request.app.state.broker

    settings = db.get_settings()
    pending = db.get_pending_books(
        limit=req.limit,
        book_ids=req.book_ids,
        include_missing_covers=req.include_missing_covers,
    )
    total = len(pending)

    if total == 0:
        broker.publish(
            "enrich_progress",
            {
                "total": 0,
                "processed": 0,
                "succeeded": 0,
                "failed": 0,
                "offline": False,
                "current_isbn": "",
                "current_title": "",
                "done": True,
            },
        )
        return {
            "total": 0,
            "processed": 0,
            "succeeded": 0,
            "covers_fetched": 0,
            "failed": 0,
            "offline": False,
            "updated_ids": [],
        }

    if settings.get("offline_mode", False):
        broker.publish(
            "enrich_progress",
            {
                "total": total,
                "processed": 0,
                "succeeded": 0,
                "failed": 0,
                "offline": True,
                "current_isbn": "",
                "current_title": "",
                "done": True,
            },
        )
        return {
            "total": total,
            "processed": 0,
            "succeeded": 0,
            "covers_fetched": 0,
            "failed": 0,
            "offline": True,
            "updated_ids": [],
        }

    processed = 0
    succeeded = 0
    covers_fetched = 0
    failed = 0
    offline_hit = False
    updated_ids: list[int] = []
    batch: list[tuple[int, dict[str, Any]]] = []
    BATCH_FLUSH_SIZE = 10

    def _flush_batch() -> None:
        if not batch:
            return
        flushed = db.batch_apply_enrichment(batch)
        updated_ids.extend(flushed)
        batch.clear()
        for bid in flushed:
            refreshed = db.get_book(bid)
            if refreshed is not None:
                broker.publish("book_updated", {"book": refreshed})

    for book in pending:
        book_id = int(book["id"])
        isbn = integrations.normalize_isbn(book.get("isbn") or "")
        if not isbn:
            processed += 1
            failed += 1
            continue

        is_pending_meta = book["metadata_status"] == "pending" or _is_placeholder_title(book["title"])
        needs_cover = (not book["has_cover"]) and (not book.get("cover_manual"))

        meta, source, offline = await _resolve_isbn_metadata(
            db,
            isbn,
            settings,
            bypass_cache=False,
            allow_network=True,
            require_cover_hint=needs_cover,
        )
        processed += 1

        if offline and not meta:
            offline_hit = True
            failed += 1
            broker.publish(
                "enrich_progress",
                {
                    "total": total,
                    "processed": processed,
                    "succeeded": succeeded,
                    "failed": failed,
                    "offline": True,
                    "current_isbn": isbn,
                    "current_title": book["title"],
                    "done": False,
                },
            )
            break

        fields: dict[str, Any] = {}
        cur_title = book["title"]

        if meta and meta.get("title"):
            if is_pending_meta:
                fields.update(
                    {
                        "title": meta.get("title", "") or book["title"],
                        "subtitle": meta.get("subtitle", ""),
                        "authors": meta.get("authors", []),
                        "translators": meta.get("translators", []),
                        "publisher": meta.get("publisher", ""),
                        "pub_year": meta.get("pub_year", ""),
                        "pages": meta.get("pages", ""),
                        "price": meta.get("price", ""),
                        "binding": meta.get("binding", ""),
                        "clc_code": meta.get("clc_code", ""),
                        "category": meta.get("category", ""),
                        "summary": meta.get("summary", ""),
                        "metadata_status": "complete",
                        "metadata_source": source,
                    }
                )
                cur_title = fields["title"]
            else:
                for key in (
                    "subtitle",
                    "publisher",
                    "pub_year",
                    "pages",
                    "price",
                    "binding",
                    "clc_code",
                    "category",
                    "summary",
                ):
                    new_val = str(meta.get(key, "") or "").strip()
                    if new_val and not book.get(key):
                        fields[key] = new_val
                for list_key in ("authors", "translators"):
                    new_list = meta.get(list_key) or []
                    if new_list and not book.get(list_key):
                        fields[list_key] = new_list
                if source and not book.get("metadata_source"):
                    fields["metadata_source"] = source

        got_cover = False
        if needs_cover:
            lookup_payload = _build_cover_lookup_payload(isbn, meta, book)
            ok, etag, _win_url = await _fetch_and_store_best_cover(
                db,
                covers_db,
                book_id,
                lookup_payload,
                timeout=10.0,
                update_db=False,
            )
            if ok:
                fields["has_cover"] = True
                fields["cover_etag"] = etag
                fields["cover_manual"] = False
                covers_fetched += 1
                got_cover = True

        if fields:
            batch.append((book_id, fields))
            succeeded += 1
        elif not is_pending_meta and not needs_cover:
            succeeded += 1
        else:
            failed += 1

        if got_cover or len(batch) >= BATCH_FLUSH_SIZE:
            _flush_batch()

        broker.publish(
            "enrich_progress",
            {
                "total": total,
                "processed": processed,
                "succeeded": succeeded,
                "failed": failed,
                "offline": False,
                "current_isbn": isbn,
                "current_title": cur_title,
                "done": False,
            },
        )

    _flush_batch()

    broker.publish(
        "enrich_progress",
        {
            "total": total,
            "processed": processed,
            "succeeded": succeeded,
            "failed": failed,
            "offline": offline_hit,
            "current_isbn": "",
            "current_title": "",
            "done": True,
        },
    )
    return {
        "total": total,
        "processed": processed,
        "succeeded": succeeded,
        "covers_fetched": covers_fetched,
        "failed": failed,
        "offline": offline_hit,
        "updated_ids": updated_ids,
    }


@router.post("/api/books/{book_id}/enrich")
async def enrich_single_book(
    request: Request,
    book_id: int,
    req: EnrichRequest = Body(default_factory=EnrichRequest),
) -> dict[str, Any]:
    db = request.app.state.db
    covers_db = request.app.state.covers_db
    broker = request.app.state.broker

    book = db.get_book(book_id)
    if book is None:
        raise HTTPException(status_code=404, detail="未找到该图书")
    isbn = integrations.normalize_isbn(book.get("isbn") or "")
    if not isbn:
        raise HTTPException(status_code=400, detail="该图书无有效 ISBN，无法联网补全")

    settings = db.get_settings()
    if settings.get("offline_mode", False):
        return {
            "enriched": False,
            "offline": True,
            "source": "",
            "book": book,
            "message": "当前处于离线模式，请先在设置中关闭离线模式",
        }

    needs_cover = req.force or (not book["has_cover"] and not book.get("cover_manual"))
    meta, source, offline = await _resolve_isbn_metadata(
        db,
        isbn,
        settings,
        bypass_cache=req.force,
        allow_network=True,
        require_cover_hint=needs_cover,
    )
    if offline and not meta:
        return {
            "enriched": False,
            "offline": True,
            "source": "",
            "book": book,
            "message": "网络连接不可用，未能补全书目信息",
        }

    overwrite = req.force or book["metadata_status"] == "pending" or _is_placeholder_title(book["title"])
    fields: dict[str, Any] = {}

    if meta and meta.get("title"):
        fields["metadata_status"] = "complete"
        fields["metadata_source"] = source
        for key in (
            "title",
            "subtitle",
            "publisher",
            "pub_year",
            "pages",
            "price",
            "binding",
            "clc_code",
            "category",
            "summary",
        ):
            new_val = str(meta.get(key, "") or "").strip()
            if new_val and (overwrite or not book.get(key)):
                fields[key] = new_val
        for list_key in ("authors", "translators"):
            new_list = meta.get(list_key) or []
            if new_list and (overwrite or not book.get(list_key)):
                fields[list_key] = new_list

    got_cover = False
    if needs_cover:
        lookup_payload = _build_cover_lookup_payload(isbn, meta, book)
        ok, etag, _win_url = await _fetch_and_store_best_cover(
            db,
            covers_db,
            book_id,
            lookup_payload,
            timeout=10.0,
            update_db=False,
        )
        if ok:
            fields["has_cover"] = True
            fields["cover_etag"] = etag
            fields["cover_manual"] = False
            got_cover = True

    if not fields:
        return {
            "enriched": False,
            "offline": False,
            "source": "",
            "book": book,
            "message": "暂未在书目数据源中查询到新的详细信息或封面",
        }

    updated = db.update_book(book_id, fields) or book
    broker.publish("book_updated", {"book": updated})
    msg = "书目信息与封面已补全" if got_cover else "书目信息已补全"
    return {
        "enriched": True,
        "offline": False,
        "source": source or updated.get("metadata_source", ""),
        "book": updated,
        "message": msg,
    }
