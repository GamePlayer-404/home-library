"""Export (XLSX/CSV/JSON), Import (CSV/XLSX/JSON), and HDD Maintenance / Backup / Restore."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Body, File, Form, HTTPException, Query, Request, Response, UploadFile
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

from backend import config, integrations
from backend.models import OptimizeRequest, normalize_str_list, utc_now_iso

router = APIRouter(tags=["io-maintenance"])

EXPORT_COLUMNS: list[tuple[str, str]] = [
    ("isbn", "ISBN"),
    ("title", "书名"),
    ("subtitle", "副标题"),
    ("authors", "作者"),
    ("translators", "译者"),
    ("publisher", "出版社"),
    ("pub_year", "出版年"),
    ("pages", "页数"),
    ("price", "定价"),
    ("binding", "装帧"),
    ("clc_code", "中图法分类号"),
    ("category", "分类"),
    ("shelf_name", "书架位置"),
    ("location_note", "位置备注"),
    ("copies", "复本数"),
    ("read_status", "阅读状态"),
    ("rating", "评分"),
    ("purchase_price", "购入价"),
    ("purchase_date", "购入日期"),
    ("purchase_channel", "购入渠道"),
    ("tags", "标签"),
    ("notes", "备注"),
    ("summary", "简介"),
    ("metadata_status", "元数据状态"),
]

_HEADER_ALIASES: dict[str, str] = {
    "isbn": "isbn",
    "书号": "isbn",
    "isbn13": "isbn",
    "title": "title",
    "书名": "title",
    "题名": "title",
    "subtitle": "subtitle",
    "副标题": "subtitle",
    "authors": "authors",
    "author": "authors",
    "作者": "authors",
    "著者": "authors",
    "translators": "translators",
    "translator": "translators",
    "译者": "translators",
    "publisher": "publisher",
    "出版社": "publisher",
    "出版者": "publisher",
    "pub_year": "pub_year",
    "publish_date": "pub_year",
    "出版年": "pub_year",
    "出版日期": "pub_year",
    "pages": "pages",
    "页数": "pages",
    "price": "price",
    "定价": "price",
    "价格": "price",
    "binding": "binding",
    "装帧": "binding",
    "clc_code": "clc_code",
    "中图法分类号": "clc_code",
    "分类号": "clc_code",
    "category": "category",
    "分类": "category",
    "shelf_name": "shelf_name",
    "shelf": "shelf_name",
    "书架位置": "shelf_name",
    "书架": "shelf_name",
    "位置": "shelf_name",
    "location_note": "location_note",
    "位置备注": "location_note",
    "copies": "copies",
    "复本数": "copies",
    "数量": "copies",
    "册数": "copies",
    "read_status": "read_status",
    "阅读状态": "read_status",
    "状态": "read_status",
    "rating": "rating",
    "评分": "rating",
    "purchase_price": "purchase_price",
    "购入价": "purchase_price",
    "实付价": "purchase_price",
    "purchase_date": "purchase_date",
    "购入日期": "purchase_date",
    "purchase_channel": "purchase_channel",
    "购入渠道": "purchase_channel",
    "tags": "tags",
    "标签": "tags",
    "notes": "notes",
    "备注": "notes",
    "读书笔记": "notes",
    "summary": "summary",
    "简介": "summary",
    "内容简介": "summary",
    "metadata_status": "metadata_status",
    "元数据状态": "metadata_status",
}

_READ_STATUS_ZH_TO_EN = {
    "未读": "unread",
    "在读": "reading",
    "已读": "read",
    "搁置": "shelved",
    "unread": "unread",
    "reading": "reading",
    "read": "read",
    "shelved": "shelved",
}
_READ_STATUS_EN_TO_ZH = {
    "unread": "未读",
    "reading": "在读",
    "read": "已读",
    "shelved": "搁置",
}
_META_STATUS_ZH_TO_EN = {
    "已完善": "complete",
    "待补全": "pending",
    "手动录入": "manual",
    "complete": "complete",
    "pending": "pending",
    "manual": "manual",
}


def _book_to_export_row(book: dict[str, Any]) -> list[Any]:
    row: list[Any] = []
    for key, _label in EXPORT_COLUMNS:
        val = book.get(key, "")
        if key in ("authors", "translators", "tags"):
            val = " / ".join(val) if isinstance(val, list) else str(val or "")
        elif key == "read_status":
            val = _READ_STATUS_EN_TO_ZH.get(str(val), str(val))
        row.append("" if val is None else val)
    return row


def _normalize_imported_row(raw_map: dict[str, Any]) -> dict[str, Any]:
    rec: dict[str, Any] = {}
    for k, v in raw_map.items():
        if k is None or v is None:
            continue
        norm_key = _HEADER_ALIASES.get(str(k).strip().lower().lstrip("\ufeff"))
        if norm_key:
            rec[norm_key] = v

    if "isbn" in rec:
        raw_c = str(rec["isbn"]).strip()
        if raw_c.endswith(".0") and raw_c[:-2].isdigit():
            raw_c = raw_c[:-2]
        rec["isbn"] = integrations.normalize_isbn(raw_c) or raw_c

    if "read_status" in rec:
        rs = str(rec["read_status"]).strip().lower()
        rec["read_status"] = _READ_STATUS_ZH_TO_EN.get(rs, "unread")

    if "metadata_status" in rec:
        ms = str(rec["metadata_status"]).strip().lower()
        rec["metadata_status"] = _META_STATUS_ZH_TO_EN.get(ms, "")

    for list_field in ("authors", "translators", "tags"):
        if list_field in rec:
            rec[list_field] = normalize_str_list(rec[list_field])

    for int_field, default_v in (("copies", 1), ("rating", 0)):
        if int_field in rec:
            try:
                rec[int_field] = int(float(str(rec[int_field]).strip()))
            except Exception:
                rec[int_field] = default_v

    return rec


@router.get("/api/export")
def export_library(
    request: Request,
    format: str = Query(default="xlsx", pattern="^(xlsx|csv|json)$"),
) -> Response:
    db = request.app.state.db
    books = db.export_all_books()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

    if format == "json":
        payload = {
            "exported_at": utc_now_iso(),
            "app": config.APP_NAME,
            "version": config.APP_VERSION,
            "schema_version": getattr(db, "schema_version", 1),
            "shelves": db.list_shelves()["items"],
            "books": books,
            "loans": db.list_loans(status="all")["items"],
        }
        data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        return Response(
            content=data,
            media_type="application/json; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="home-library-{stamp}.json"'
            },
        )

    if format == "csv":
        s_buf = io.StringIO()
        writer = csv.writer(s_buf)
        writer.writerow([label for _, label in EXPORT_COLUMNS])
        for book in books:
            writer.writerow(_book_to_export_row(book))
        data = ("\ufeff" + s_buf.getvalue()).encode("utf-8")
        return Response(
            content=data,
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="home-library-{stamp}.csv"'
            },
        )

    wb = Workbook()
    ws = wb.active
    ws.title = "家藏书目"
    headers = [label for _, label in EXPORT_COLUMNS]
    ws.append(headers)

    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="B84A39", end_color="B84A39", fill_type="solid")
    for cell in ws[1]:
        cell.font = header_font
        cell.fill = header_fill

    for book in books:
        ws.append(_book_to_export_row(book))

    ws.freeze_panes = "A2"
    col_widths = [
        18, 28, 18, 18, 14, 22, 10, 8, 10, 10,
        14, 14, 20, 14, 8, 10, 8, 10, 12, 12,
        18, 24, 36, 12,
    ]
    for idx, width in enumerate(col_widths, start=1):
        col_letter = ws.cell(row=1, column=idx).column_letter
        ws.column_dimensions[col_letter].width = width

    out = io.BytesIO()
    wb.save(out)
    return Response(
        content=out.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="home-library-{stamp}.xlsx"'
        },
    )


@router.post("/api/import")
async def import_library(
    request: Request,
    file: UploadFile = File(...),
    duplicate_mode: str = Form(default="skip"),
) -> dict[str, Any]:
    if duplicate_mode not in ("skip", "update", "add_copy"):
        duplicate_mode = "skip"

    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="上传文件为空")

    filename = (file.filename or "").lower()
    records: list[dict[str, Any]] = []

    try:
        if filename.endswith(".json"):
            parsed = json.loads(raw.decode("utf-8-sig"))
            raw_list = parsed.get("books", []) if isinstance(parsed, dict) else parsed
            if not isinstance(raw_list, list):
                raise ValueError("JSON 格式须包含 books 数组")
            for item in raw_list:
                if isinstance(item, dict):
                    records.append(_normalize_imported_row(item))
        elif filename.endswith(".xlsx"):
            wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            ws = wb.active
            rows_iter = ws.iter_rows(values_only=True)
            header_row = next(rows_iter, None)
            if not header_row:
                raise ValueError("Excel 文件缺少表头行")
            headers = [str(h or "").strip() for h in header_row]
            for r in rows_iter:
                if not any(cell is not None and str(cell).strip() != "" for cell in r):
                    continue
                row_map = {headers[i]: r[i] for i in range(min(len(headers), len(r)))}
                records.append(_normalize_imported_row(row_map))
            wb.close()
        else:
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("gb18030", errors="replace")
            reader = csv.DictReader(io.StringIO(text))
            for row_map in reader:
                if not any(v and str(v).strip() for v in row_map.values()):
                    continue
                records.append(_normalize_imported_row(row_map))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"导入文件解析失败: {exc}") from exc

    db = request.app.state.db
    result = db.bulk_import_books(records, duplicate_mode=duplicate_mode)
    request.app.state.broker.publish(
        "settings_updated", {"settings": db.get_settings(), "reason": "import"}
    )
    return result


@router.get("/api/maintenance/status")
def maintenance_status(request: Request) -> dict[str, Any]:
    db = request.app.state.db
    covers_db = request.app.state.covers_db
    lib_info = db.get_pragmas_and_sizes()
    cov_info = covers_db.stats()
    total_bytes = db.storage_bytes() + covers_db.storage_bytes()
    return {
        "data_dir": "./data",
        **lib_info,
        **cov_info,
        "total_bytes": total_bytes,
    }


@router.post("/api/maintenance/optimize")
def maintenance_optimize(
    request: Request,
    req: OptimizeRequest = Body(default_factory=OptimizeRequest),
) -> dict[str, Any]:
    db = request.app.state.db
    covers_db = request.app.state.covers_db
    before = db.storage_bytes() + covers_db.storage_bytes()
    db.optimize(vacuum=req.vacuum)
    covers_db.optimize(vacuum=req.vacuum)
    after = db.storage_bytes() + covers_db.storage_bytes()
    return {
        "optimized": True,
        "vacuumed": req.vacuum,
        "before_bytes": before,
        "after_bytes": after,
        "saved_bytes": max(0, before - after),
    }


@router.get("/api/maintenance/backup")
def maintenance_backup(request: Request) -> Response:
    db = request.app.state.db
    covers_db = request.app.state.covers_db

    lib_bytes = db.backup_to_bytes()
    cov_bytes = covers_db.backup_to_bytes()
    counts = db.get_counts()
    manifest = {
        "app": config.APP_NAME,
        "version": config.APP_VERSION,
        "schema_version": getattr(db, "schema_version", 1),
        "created_at": utc_now_iso(),
        "books_count": counts["books_count"],
        "covers_count": covers_db.count(),
    }

    z_buf = io.BytesIO()
    with zipfile.ZipFile(z_buf, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("library.db", lib_bytes)
        zf.writestr("covers.db", cov_bytes)
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return Response(
        content=z_buf.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="home-library-backup-{stamp}.zip"'
        },
    )


@router.post("/api/maintenance/restore")
async def maintenance_restore(
    request: Request,
    file: UploadFile = File(...),
) -> dict[str, Any]:
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="上传的备份文件为空")

    try:
        with zipfile.ZipFile(io.BytesIO(raw), mode="r") as zf:
            names = zf.namelist()
            if "library.db" not in names:
                raise ValueError("备份压缩包中缺少 library.db")
            lib_bytes = zf.read("library.db")
            cov_bytes = zf.read("covers.db") if "covers.db" in names else None
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"无效的备份压缩包: {exc}") from exc

    db = request.app.state.db
    covers_db = request.app.state.covers_db
    try:
        books_count = db.restore_from_bytes(lib_bytes)
        if cov_bytes is not None:
            covers_db.restore_from_bytes(cov_bytes)
        else:
            covers_db.clear_cache()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"备份恢复失败: {exc}") from exc

    request.app.state.broker.publish(
        "settings_updated", {"settings": db.get_settings(), "reason": "restore"}
    )
    return {
        "restored": True,
        "books_count": books_count,
        "covers_count": covers_db.count(),
    }
