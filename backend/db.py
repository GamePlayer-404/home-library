"""HDD-optimized SQLite storage (`library.db`) for 家藏书阁 (Pure Books Edition) with CJK FTS5.

Key HDD optimizations:
- Single persistent WAL-mode connection guarded by RLock to keep the 32 MB RAM
  page cache hot across requests and avoid repeated HDD seeks.
- PRAGMA journal_mode=WAL, synchronous=NORMAL, cache_size=-32768,
  temp_store=MEMORY, mmap_size=134217728, busy_timeout=5000, foreign_keys=ON.
- Character-segmented CJK FTS5 virtual table (`books_fts`) so 1-char, 2-char
  ("三体", "鲁迅", "史记"), and multi-term Chinese/English/ISBN queries resolve
  via index in milliseconds.
- Single-transaction bulk import & batch enrichment helpers, plus WAL-consistent
  in-RAM SQLite Online Backup and Restore.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any

from backend import integrations
from backend.config import (
    APP_NAME,
    SQLITE_BUSY_TIMEOUT_MS,
    SQLITE_CACHE_KB,
    SQLITE_MMAP_BYTES,
)
from backend.models import (
    VALID_METADATA_STATUSES,
    VALID_READ_STATUSES,
    normalize_str_list,
    parse_price_float,
    today_iso,
    utc_now_iso,
)

SCHEMA_VERSION = 1

_TOKEN_PART_RE = re.compile(
    r"([\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]+|[A-Za-z0-9]+)"
)
_CJK_RUN_RE = re.compile(
    r"^[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]+$"
)
_ISBN_LIKE_RE = re.compile(r"^[0-9Xx\-]+$")

DEFAULT_SHELVES: list[dict[str, Any]] = [
    {
        "name": "书房书柜 · 第1层",
        "room": "书房",
        "bookcase": "书房书柜",
        "layer": "第1层",
        "sort_order": 1,
        "notes": "常用藏书与文学社科",
    },
    {
        "name": "书房书柜 · 第2层",
        "room": "书房",
        "bookcase": "书房书柜",
        "layer": "第2层",
        "sort_order": 2,
        "notes": "历史、科技与工具书",
    },
    {
        "name": "客厅书架 · 默认层",
        "room": "客厅",
        "bookcase": "客厅书架",
        "layer": "默认层",
        "sort_order": 3,
        "notes": "随手翻阅与绘本画册",
    },
]

_PUBLIC_SETTING_KEYS = {
    "offline_mode",
    "custom_api_url",
    "custom_api_key",
    "default_shelf_id",
    "library_name",
    "auto_enrich_on_scan",
}

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS shelves (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL DEFAULT '',
    room TEXT NOT NULL DEFAULT '',
    bookcase TEXT NOT NULL DEFAULT '',
    layer TEXT NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS books (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    isbn TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    subtitle TEXT NOT NULL DEFAULT '',
    authors TEXT NOT NULL DEFAULT '[]',
    translators TEXT NOT NULL DEFAULT '[]',
    publisher TEXT NOT NULL DEFAULT '',
    pub_year TEXT NOT NULL DEFAULT '',
    pages TEXT NOT NULL DEFAULT '',
    price TEXT NOT NULL DEFAULT '',
    binding TEXT NOT NULL DEFAULT '',
    clc_code TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    shelf_id INTEGER REFERENCES shelves(id) ON DELETE SET NULL,
    location_note TEXT NOT NULL DEFAULT '',
    copies INTEGER NOT NULL DEFAULT 1,
    read_status TEXT NOT NULL DEFAULT 'unread',
    rating INTEGER NOT NULL DEFAULT 0,
    purchase_price TEXT NOT NULL DEFAULT '',
    purchase_date TEXT NOT NULL DEFAULT '',
    purchase_channel TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    metadata_status TEXT NOT NULL DEFAULT 'manual',
    metadata_source TEXT NOT NULL DEFAULT '',
    has_cover INTEGER NOT NULL DEFAULT 0,
    cover_etag TEXT NOT NULL DEFAULT '',
    cover_manual INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_books_isbn ON books(isbn);
CREATE INDEX IF NOT EXISTS idx_books_shelf_id ON books(shelf_id);
CREATE INDEX IF NOT EXISTS idx_books_read_status ON books(read_status);
CREATE INDEX IF NOT EXISTS idx_books_metadata_status ON books(metadata_status);
CREATE INDEX IF NOT EXISTS idx_books_created_at ON books(created_at DESC);

CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS book_tags (
    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (book_id, tag_id)
);
CREATE INDEX IF NOT EXISTS idx_book_tags_tag_id ON book_tags(tag_id);

CREATE TABLE IF NOT EXISTS loans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    borrower TEXT NOT NULL,
    borrowed_at TEXT NOT NULL,
    due_date TEXT NOT NULL DEFAULT '',
    returned_at TEXT,
    notes TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_loans_book_active ON loans(book_id, returned_at);
CREATE INDEX IF NOT EXISTS idx_loans_returned ON loans(returned_at);

CREATE TABLE IF NOT EXISTS isbn_cache (
    isbn TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);

CREATE VIRTUAL TABLE IF NOT EXISTS books_fts USING fts5(
    book_id UNINDEXED,
    title_tok,
    authors_tok,
    publisher_tok,
    isbn_tok,
    meta_tok,
    tokenize='unicode61'
);
"""


def tokenize_cjk(text: str) -> str:
    """Segment CJK characters into space-separated unigrams while keeping ASCII words intact."""
    if not text:
        return ""
    tokens: list[str] = []
    for match in _TOKEN_PART_RE.finditer(text):
        part = match.group(1)
        if _CJK_RUN_RE.match(part):
            tokens.extend(list(part))
        else:
            tokens.append(part.lower())
    return " ".join(tokens)


def build_fts_query(raw_q: str) -> str:
    """Convert a user search string into a safe FTS5 MATCH expression."""
    q = (raw_q or "").strip()
    if not q:
        return ""

    clauses: list[str] = []
    for raw_term in q.split():
        term = raw_term.strip()
        if not term:
            continue
        if "-" in term and _ISBN_LIKE_RE.match(term):
            compact = term.replace("-", "").lower()
            if len(compact) >= 4:
                clauses.append(f'"{compact}"*')
                continue
        for match in _TOKEN_PART_RE.finditer(term):
            part = match.group(1)
            if _CJK_RUN_RE.match(part):
                spaced = " ".join(list(part))
                clauses.append(f'"{spaced}"')
            else:
                clauses.append(f'"{part.lower()}"*')
    return " ".join(clauses)


def _json_loads_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(x) for x in parsed if str(x).strip()]
    except Exception:
        pass
    return normalize_str_list(raw)


def _cover_url(book_id: int, has_cover: bool, etag: str, size: str) -> str | None:
    if not has_cover:
        return None
    suffix = f"&v={etag}" if etag else ""
    return f"/api/covers/{book_id}?size={size}{suffix}"


def _is_loan_overdue(due_date: str, returned_at: str | None) -> bool:
    if returned_at or not due_date:
        return False
    return due_date.strip()[:10] < today_iso()


class LibraryDB:
    """Thread-safe, HDD-optimized SQLite storage engine for `./data/library.db`."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.schema_version = SCHEMA_VERSION
        self._conn: sqlite3.Connection = self._open_connection()
        self._init_schema()
        self._seed_defaults()

    def _open_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            isolation_level=None,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute(f"PRAGMA cache_size={SQLITE_CACHE_KB};")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute(f"PRAGMA mmap_size={SQLITE_MMAP_BYTES};")
        conn.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS};")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(_SCHEMA_SQL)
            # Ensure cover_manual column exists on restored older backups
            cols = {
                str(r["name"])
                for r in self._conn.execute("PRAGMA table_info(books)").fetchall()
            }
            if "cover_manual" not in cols:
                self._conn.execute(
                    "ALTER TABLE books ADD COLUMN cover_manual INTEGER NOT NULL DEFAULT 0"
                )
            self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION};")
            book_c = int(self._conn.execute("SELECT COUNT(*) FROM books").fetchone()[0])
            fts_c = int(self._conn.execute("SELECT COUNT(*) FROM books_fts").fetchone()[0])
            if book_c != fts_c:
                self.rebuild_fts()

    def _seed_defaults(self) -> None:
        with self._lock:
            seeded = self._conn.execute(
                "SELECT value FROM settings WHERE key = '_seeded_defaults'"
            ).fetchone()
            shelf_count = int(
                self._conn.execute("SELECT COUNT(*) AS c FROM shelves").fetchone()["c"]
            )
            if not seeded and shelf_count == 0:
                self._conn.execute("BEGIN")
                try:
                    first_id = None
                    for item in DEFAULT_SHELVES:
                        cur = self._conn.execute(
                            """
                            INSERT INTO shelves (name, room, bookcase, layer, sort_order, notes)
                            VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            (
                                item["name"],
                                item["room"],
                                item["bookcase"],
                                item["layer"],
                                item["sort_order"],
                                item["notes"],
                            ),
                        )
                        if first_id is None:
                            first_id = int(cur.lastrowid)
                    default_settings = {
                        "_seeded_defaults": "1",
                        "offline_mode": "false",
                        "custom_api_url": "",
                        "custom_api_key": "",
                        "default_shelf_id": str(first_id or ""),
                        "library_name": APP_NAME,
                        "auto_enrich_on_scan": "true",
                    }
                    for k, v in default_settings.items():
                        self._conn.execute(
                            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                            (k, v),
                        )
                    self._conn.execute("COMMIT")
                except Exception:
                    self._conn.execute("ROLLBACK")
                    raise

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass

    def prewarm(self) -> dict[str, int]:
        """Touch primary indexes and FTS5 table on startup to warm RAM page cache."""
        with self._lock:
            b = int(self._conn.execute("SELECT COUNT(*) FROM books").fetchone()[0])
            s = int(self._conn.execute("SELECT COUNT(*) FROM shelves").fetchone()[0])
            f = int(self._conn.execute("SELECT COUNT(*) FROM books_fts").fetchone()[0])
            self._conn.execute(
                "SELECT id, title, shelf_id FROM books ORDER BY created_at DESC LIMIT 100"
            ).fetchall()
            return {"books": b, "shelves": s, "fts_rows": f}

    # ------------------------------------------------------------------
    # FTS5 Synchronization
    # ------------------------------------------------------------------

    def _sync_book_fts_unlocked(self, book_id: int) -> None:
        row = self._conn.execute(
            """
            SELECT b.id, b.isbn, b.title, b.subtitle, b.authors, b.translators,
                   b.publisher, b.clc_code, b.category, b.location_note, b.notes,
                   COALESCE(s.name, '') AS shelf_name,
                   COALESCE(s.room, '') AS shelf_room,
                   COALESCE(s.bookcase, '') AS shelf_bookcase
            FROM books b
            LEFT JOIN shelves s ON s.id = b.shelf_id
            WHERE b.id = ?
            """,
            (book_id,),
        ).fetchone()
        self._conn.execute("DELETE FROM books_fts WHERE book_id = ?", (book_id,))
        if row is None:
            return

        tag_rows = self._conn.execute(
            """
            SELECT t.name FROM book_tags bt
            JOIN tags t ON t.id = bt.tag_id
            WHERE bt.book_id = ?
            """,
            (book_id,),
        ).fetchall()
        tags_text = " ".join(str(r["name"]) for r in tag_rows)
        authors_text = " ".join(_json_loads_list(row["authors"]))
        translators_text = " ".join(_json_loads_list(row["translators"]))

        title_tok = tokenize_cjk(f"{row['title']} {row['subtitle']}")
        authors_tok = tokenize_cjk(f"{authors_text} {translators_text}")
        publisher_tok = tokenize_cjk(str(row["publisher"]))
        isbn_clean = str(row["isbn"] or "").replace("-", "").strip()
        isbn_tok = tokenize_cjk(f"{row['isbn']} {isbn_clean}")
        meta_tok = tokenize_cjk(
            " ".join(
                [
                    str(row["clc_code"] or ""),
                    str(row["category"] or ""),
                    str(row["shelf_name"] or ""),
                    str(row["shelf_room"] or ""),
                    str(row["shelf_bookcase"] or ""),
                    str(row["location_note"] or ""),
                    str(row["notes"] or ""),
                    tags_text,
                ]
            )
        )
        self._conn.execute(
            """
            INSERT INTO books_fts (
                book_id, title_tok, authors_tok, publisher_tok, isbn_tok, meta_tok
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (book_id, title_tok, authors_tok, publisher_tok, isbn_tok, meta_tok),
        )

    def rebuild_fts(self) -> int:
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                self._conn.execute("DELETE FROM books_fts")
                ids = [int(r["id"]) for r in self._conn.execute("SELECT id FROM books").fetchall()]
                for bid in ids:
                    self._sync_book_fts_unlocked(bid)
                self._conn.execute("COMMIT")
                return len(ids)
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    # ------------------------------------------------------------------
    # Tags
    # ------------------------------------------------------------------

    def _set_book_tags_unlocked(self, book_id: int, tags: list[str]) -> None:
        clean_tags = normalize_str_list(tags)
        self._conn.execute("DELETE FROM book_tags WHERE book_id = ?", (book_id,))
        for name in clean_tags:
            self._conn.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (name,))
            tag_row = self._conn.execute("SELECT id FROM tags WHERE name = ?", (name,)).fetchone()
            if tag_row:
                self._conn.execute(
                    "INSERT OR IGNORE INTO book_tags (book_id, tag_id) VALUES (?, ?)",
                    (book_id, int(tag_row["id"])),
                )

    def _add_book_tags_unlocked(self, book_id: int, tags: list[str]) -> None:
        clean_tags = normalize_str_list(tags)
        if not clean_tags:
            return
        for name in clean_tags:
            self._conn.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (name,))
            tag_row = self._conn.execute("SELECT id FROM tags WHERE name = ?", (name,)).fetchone()
            if tag_row:
                self._conn.execute(
                    "INSERT OR IGNORE INTO book_tags (book_id, tag_id) VALUES (?, ?)",
                    (book_id, int(tag_row["id"])),
                )

    def list_tags(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT t.id, t.name, COUNT(bt.book_id) AS book_count
                FROM tags t
                LEFT JOIN book_tags bt ON bt.tag_id = t.id
                GROUP BY t.id, t.name
                HAVING book_count > 0
                ORDER BY book_count DESC, t.name ASC
                """
            ).fetchall()
            return [
                {"id": int(r["id"]), "name": str(r["name"]), "book_count": int(r["book_count"])}
                for r in rows
            ]

    # ------------------------------------------------------------------
    # Book hydration
    # ------------------------------------------------------------------

    def _hydrate_books_unlocked(self, rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
        if not rows:
            return []
        book_ids = [int(r["id"]) for r in rows]
        placeholders = ",".join("?" for _ in book_ids)

        tags_map: dict[int, list[str]] = {bid: [] for bid in book_ids}
        tag_rows = self._conn.execute(
            f"""
            SELECT bt.book_id, t.name
            FROM book_tags bt
            JOIN tags t ON t.id = bt.tag_id
            WHERE bt.book_id IN ({placeholders})
            ORDER BY t.name ASC
            """,
            book_ids,
        ).fetchall()
        for tr in tag_rows:
            tags_map[int(tr["book_id"])].append(str(tr["name"]))

        loans_map: dict[int, list[dict[str, Any]]] = {bid: [] for bid in book_ids}
        loan_rows = self._conn.execute(
            f"""
            SELECT id, book_id, borrower, borrowed_at, due_date, returned_at, notes
            FROM loans
            WHERE returned_at IS NULL AND book_id IN ({placeholders})
            ORDER BY borrowed_at DESC, id DESC
            """,
            book_ids,
        ).fetchall()
        for lr in loan_rows:
            bid = int(lr["book_id"])
            loans_map[bid].append(
                {
                    "id": int(lr["id"]),
                    "book_id": bid,
                    "borrower": str(lr["borrower"]),
                    "borrowed_at": str(lr["borrowed_at"]),
                    "due_date": str(lr["due_date"]),
                    "notes": str(lr["notes"]),
                    "is_overdue": _is_loan_overdue(str(lr["due_date"]), lr["returned_at"]),
                }
            )

        items: list[dict[str, Any]] = []
        for r in rows:
            bid = int(r["id"])
            has_cover = bool(r["has_cover"])
            etag = str(r["cover_etag"] or "")
            active_loans = loans_map.get(bid, [])

            items.append(
                {
                    "id": bid,
                    "isbn": str(r["isbn"] or ""),
                    "title": str(r["title"] or ""),
                    "subtitle": str(r["subtitle"] or ""),
                    "authors": _json_loads_list(r["authors"]),
                    "translators": _json_loads_list(r["translators"]),
                    "publisher": str(r["publisher"] or ""),
                    "pub_year": str(r["pub_year"] or ""),
                    "pages": str(r["pages"] or ""),
                    "price": str(r["price"] or ""),
                    "binding": str(r["binding"] or ""),
                    "clc_code": str(r["clc_code"] or ""),
                    "category": str(r["category"] or ""),
                    "summary": str(r["summary"] or ""),
                    "shelf_id": int(r["shelf_id"]) if r["shelf_id"] is not None else None,
                    "shelf_name": str(r["shelf_name"] or ""),
                    "location_note": str(r["location_note"] or ""),
                    "copies": int(r["copies"]),
                    "read_status": str(r["read_status"] or "unread"),
                    "rating": int(r["rating"]),
                    "purchase_price": str(r["purchase_price"] or ""),
                    "purchase_date": str(r["purchase_date"] or ""),
                    "purchase_channel": str(r["purchase_channel"] or ""),
                    "notes": str(r["notes"] or ""),
                    "metadata_status": str(r["metadata_status"] or "manual"),
                    "metadata_source": str(r["metadata_source"] or ""),
                    "has_cover": has_cover,
                    "cover_etag": etag,
                    "cover_manual": bool(r["cover_manual"]),
                    "cover_thumb_url": _cover_url(bid, has_cover, etag, "thumb"),
                    "cover_medium_url": _cover_url(bid, has_cover, etag, "medium"),
                    "tags": tags_map.get(bid, []),
                    "active_loan": active_loans[0] if active_loans else None,
                    "loaned_count": len(active_loans),
                    "is_loaned": len(active_loans) > 0,
                    "created_at": str(r["created_at"]),
                    "updated_at": str(r["updated_at"]),
                }
            )
        return items

    # ------------------------------------------------------------------
    # Books CRUD & FTS5 Search
    # ------------------------------------------------------------------

    def get_book(self, book_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT b.*, COALESCE(s.name, '') AS shelf_name
                FROM books b
                LEFT JOIN shelves s ON s.id = b.shelf_id
                WHERE b.id = ?
                """,
                (book_id,),
            ).fetchone()
            if row is None:
                return None
            return self._hydrate_books_unlocked([row])[0]

    def find_book_by_isbn(self, isbn: str) -> dict[str, Any] | None:
        norm = integrations.normalize_isbn(isbn) or (isbn or "").strip()
        if not norm:
            return None
        with self._lock:
            row = self._conn.execute(
                """
                SELECT b.*, COALESCE(s.name, '') AS shelf_name
                FROM books b
                LEFT JOIN shelves s ON s.id = b.shelf_id
                WHERE b.isbn = ?
                ORDER BY b.id ASC
                LIMIT 1
                """,
                (norm,),
            ).fetchone()
            if row is None:
                return None
            return self._hydrate_books_unlocked([row])[0]

    def list_books(
        self,
        *,
        q: str = "",
        shelf_id: int | None = None,
        read_status: str = "",
        loan_status: str = "all",
        metadata_status: str = "",
        tag: str = "",
        category: str = "",
        sort: str = "created_at",
        order: str = "desc",
        page: int = 1,
        page_size: int = 40,
    ) -> dict[str, Any]:
        page = max(1, page)
        page_size = max(1, min(200, page_size))

        joins: list[str] = ["LEFT JOIN shelves s ON s.id = b.shelf_id"]
        where: list[str] = []
        params: list[Any] = []

        use_fts = False
        q_clean = (q or "").strip()
        if q_clean:
            fts_expr = build_fts_query(q_clean)
            if fts_expr:
                joins.insert(0, "JOIN books_fts f ON f.book_id = b.id")
                where.append("books_fts MATCH ?")
                params.append(fts_expr)
                use_fts = True
            else:
                like = f"%{q_clean}%"
                where.append("(b.title LIKE ? OR b.isbn LIKE ? OR b.notes LIKE ?)")
                params.extend([like, like, like])

        if shelf_id is not None:
            if shelf_id == 0:
                where.append("b.shelf_id IS NULL")
            else:
                where.append("b.shelf_id = ?")
                params.append(shelf_id)

        if read_status:
            where.append("b.read_status = ?")
            params.append(read_status)

        if metadata_status:
            where.append("b.metadata_status = ?")
            params.append(metadata_status)

        if category:
            where.append("b.category = ?")
            params.append(category)

        if tag:
            where.append(
                """
                EXISTS (
                    SELECT 1 FROM book_tags bt
                    JOIN tags t ON t.id = bt.tag_id
                    WHERE bt.book_id = b.id AND t.name = ?
                )
                """
            )
            params.append(tag)

        if loan_status == "loaned":
            where.append(
                "EXISTS (SELECT 1 FROM loans l WHERE l.book_id = b.id AND l.returned_at IS NULL)"
            )
        elif loan_status == "available":
            where.append(
                "(SELECT COUNT(*) FROM loans l WHERE l.book_id = b.id AND l.returned_at IS NULL) < b.copies"
            )

        join_sql = " ".join(joins)
        where_sql = f"WHERE {' AND '.join(where)}" if where else ""

        sort_dir = "ASC" if str(order).lower() == "asc" else "DESC"
        if sort == "relevance" and use_fts:
            order_sql = "ORDER BY bm25(books_fts, 10.0, 6.0, 3.0, 8.0, 1.0) ASC, b.id DESC"
        elif sort == "title":
            order_sql = f"ORDER BY b.title {sort_dir}, b.id DESC"
        elif sort == "pub_year":
            order_sql = f"ORDER BY b.pub_year {sort_dir}, b.id DESC"
        elif sort == "rating":
            order_sql = f"ORDER BY b.rating {sort_dir}, b.created_at DESC"
        elif sort == "price":
            order_sql = f"ORDER BY CAST(REPLACE(REPLACE(b.price, '¥', ''), '￥', '') AS REAL) {sort_dir}, b.id DESC"
        elif sort == "updated_at":
            order_sql = f"ORDER BY b.updated_at {sort_dir}, b.id DESC"
        else:
            order_sql = f"ORDER BY b.created_at {sort_dir}, b.id DESC"

        offset = (page - 1) * page_size

        with self._lock:
            count_row = self._conn.execute(
                f"SELECT COUNT(*) AS total FROM books b {join_sql} {where_sql}",
                params,
            ).fetchone()
            total = int(count_row["total"]) if count_row else 0

            rows = self._conn.execute(
                f"""
                SELECT b.*, COALESCE(s.name, '') AS shelf_name
                FROM books b
                {join_sql}
                {where_sql}
                {order_sql}
                LIMIT ? OFFSET ?
                """,
                [*params, page_size, offset],
            ).fetchall()
            items = self._hydrate_books_unlocked(rows)

        total_pages = max(1, math.ceil(total / page_size)) if total > 0 else 1
        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
        }

    def create_book(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        tags = normalize_str_list(data.get("tags", []))
        authors = normalize_str_list(data.get("authors", []))
        translators = normalize_str_list(data.get("translators", []))
        shelf_id = data.get("shelf_id")

        raw_isbn = str(data.get("isbn", "") or "").strip()
        isbn = (integrations.normalize_isbn(raw_isbn) or raw_isbn) if raw_isbn else ""

        with self._lock:
            if shelf_id is not None:
                exists = self._conn.execute(
                    "SELECT id FROM shelves WHERE id = ?", (shelf_id,)
                ).fetchone()
                if not exists:
                    shelf_id = None

            self._conn.execute("BEGIN")
            try:
                cur = self._conn.execute(
                    """
                    INSERT INTO books (
                        isbn, title, subtitle, authors, translators, publisher, pub_year,
                        pages, price, binding, clc_code, category, summary,
                        shelf_id, location_note, copies, read_status, rating,
                        purchase_price, purchase_date, purchase_channel, notes,
                        metadata_status, metadata_source, has_cover, cover_etag, cover_manual,
                        created_at, updated_at
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        ?, ?, ?, ?, ?,
                        ?, ?
                    )
                    """,
                    (
                        isbn,
                        str(data.get("title", "")).strip() or "未命名藏书",
                        str(data.get("subtitle", "")).strip(),
                        json.dumps(authors, ensure_ascii=False),
                        json.dumps(translators, ensure_ascii=False),
                        str(data.get("publisher", "")).strip(),
                        str(data.get("pub_year", "")).strip(),
                        str(data.get("pages", "")).strip(),
                        str(data.get("price", "")).strip(),
                        str(data.get("binding", "")).strip(),
                        str(data.get("clc_code", "")).strip(),
                        str(data.get("category", "")).strip(),
                        str(data.get("summary", "")).strip(),
                        shelf_id,
                        str(data.get("location_note", "")).strip(),
                        max(1, int(data.get("copies", 1) or 1)),
                        str(data.get("read_status", "unread") or "unread"),
                        max(0, min(5, int(data.get("rating", 0) or 0))),
                        str(data.get("purchase_price", "")).strip(),
                        str(data.get("purchase_date", "")).strip(),
                        str(data.get("purchase_channel", "")).strip(),
                        str(data.get("notes", "")).strip(),
                        str(data.get("metadata_status", "manual") or "manual"),
                        str(data.get("metadata_source", "")).strip(),
                        1 if data.get("has_cover") else 0,
                        str(data.get("cover_etag", "")).strip(),
                        1 if data.get("cover_manual") else 0,
                        now,
                        now,
                    ),
                )
                book_id = int(cur.lastrowid)
                if tags:
                    self._set_book_tags_unlocked(book_id, tags)
                self._sync_book_fts_unlocked(book_id)
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

        return self.get_book(book_id)  # type: ignore[return-value]

    def update_book(self, book_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
        direct_cols = {
            "isbn", "title", "subtitle", "authors", "translators", "publisher",
            "pub_year", "pages", "price", "binding", "clc_code", "category",
            "summary", "shelf_id", "location_note", "copies", "read_status",
            "rating", "purchase_price", "purchase_date", "purchase_channel",
            "notes", "metadata_status", "metadata_source", "has_cover",
            "cover_etag", "cover_manual",
        }
        with self._lock:
            existing_row = self._conn.execute(
                "SELECT id FROM books WHERE id = ?", (book_id,)
            ).fetchone()
            if existing_row is None:
                return None

            mut = dict(fields)
            if "isbn" in mut and mut["isbn"]:
                raw_isbn = str(mut["isbn"]).strip()
                mut["isbn"] = integrations.normalize_isbn(raw_isbn) or raw_isbn

            sets: list[str] = []
            vals: list[Any] = []
            for key, val in mut.items():
                if key not in direct_cols:
                    continue
                if key in ("authors", "translators"):
                    val = json.dumps(normalize_str_list(val), ensure_ascii=False)
                elif key in ("has_cover", "cover_manual"):
                    val = 1 if val else 0
                elif key == "shelf_id" and val is not None:
                    shelf_exists = self._conn.execute(
                        "SELECT id FROM shelves WHERE id = ?", (val,)
                    ).fetchone()
                    if not shelf_exists:
                        val = None
                sets.append(f"{key} = ?")
                vals.append(val)

            tags_provided = "tags" in mut and mut["tags"] is not None

            self._conn.execute("BEGIN")
            try:
                sets.append("updated_at = ?")
                vals.append(utc_now_iso())
                vals.append(book_id)
                self._conn.execute(
                    f"UPDATE books SET {', '.join(sets)} WHERE id = ?",
                    vals,
                )
                if tags_provided:
                    self._set_book_tags_unlocked(book_id, mut["tags"])
                self._sync_book_fts_unlocked(book_id)
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

        return self.get_book(book_id)

    def increment_book_copies(
        self, book_id: int, extra_tags: list[str] | None = None
    ) -> dict[str, Any] | None:
        with self._lock:
            existing = self._conn.execute("SELECT id FROM books WHERE id = ?", (book_id,)).fetchone()
            if existing is None:
                return None
            self._conn.execute("BEGIN")
            try:
                self._conn.execute(
                    "UPDATE books SET copies = copies + 1, updated_at = ? WHERE id = ?",
                    (utc_now_iso(), book_id),
                )
                if extra_tags:
                    self._add_book_tags_unlocked(book_id, extra_tags)
                self._sync_book_fts_unlocked(book_id)
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        return self.get_book(book_id)

    def set_book_cover_meta(
        self,
        book_id: int,
        has_cover: bool,
        etag: str,
        *,
        manual: bool = False,
    ) -> dict[str, Any] | None:
        patch: dict[str, Any] = {
            "has_cover": has_cover,
            "cover_etag": etag if has_cover else "",
            "cover_manual": bool(manual) if has_cover else False,
        }
        return self.update_book(book_id, patch)

    def delete_book(self, book_id: int) -> bool:
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                cur = self._conn.execute("DELETE FROM books WHERE id = ?", (book_id,))
                self._conn.execute("DELETE FROM books_fts WHERE book_id = ?", (book_id,))
                self._conn.execute("COMMIT")
                return cur.rowcount > 0
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def get_pending_books(
        self,
        limit: int = 100,
        book_ids: list[int] | None = None,
        include_missing_covers: bool = True,
    ) -> list[dict[str, Any]]:
        with self._lock:
            if book_ids:
                placeholders = ",".join("?" for _ in book_ids)
                rows = self._conn.execute(
                    f"""
                    SELECT b.*, COALESCE(s.name, '') AS shelf_name
                    FROM books b
                    LEFT JOIN shelves s ON s.id = b.shelf_id
                    WHERE b.id IN ({placeholders}) AND b.isbn != ''
                    ORDER BY b.id ASC
                    LIMIT ?
                    """,
                    [*book_ids, limit],
                ).fetchall()
            elif include_missing_covers:
                rows = self._conn.execute(
                    """
                    SELECT b.*, COALESCE(s.name, '') AS shelf_name
                    FROM books b
                    LEFT JOIN shelves s ON s.id = b.shelf_id
                    WHERE b.isbn != ''
                      AND (
                          b.metadata_status = 'pending'
                          OR (b.has_cover = 0 AND b.cover_manual = 0)
                      )
                    ORDER BY (b.metadata_status = 'pending') DESC, b.created_at ASC, b.id ASC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT b.*, COALESCE(s.name, '') AS shelf_name
                    FROM books b
                    LEFT JOIN shelves s ON s.id = b.shelf_id
                    WHERE b.isbn != '' AND b.metadata_status = 'pending'
                    ORDER BY b.created_at ASC, b.id ASC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return self._hydrate_books_unlocked(rows)

    def batch_apply_enrichment(self, updates: list[tuple[int, dict[str, Any]]]) -> list[int]:
        """Apply multiple enriched book records in ONE SQLite transaction (HDD-friendly)."""
        if not updates:
            return []
        direct_allowed = {
            "title", "subtitle", "authors", "translators", "publisher",
            "pub_year", "pages", "price", "binding", "clc_code", "category",
            "summary", "has_cover", "cover_etag", "cover_manual",
            "metadata_status", "metadata_source",
        }
        updated_ids: list[int] = []
        now = utc_now_iso()
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                for book_id, fields in updates:
                    sets: list[str] = []
                    vals: list[Any] = []
                    for key, val in fields.items():
                        if key not in direct_allowed:
                            continue
                        if key in ("authors", "translators"):
                            val = json.dumps(normalize_str_list(val), ensure_ascii=False)
                        elif key in ("has_cover", "cover_manual"):
                            val = 1 if val else 0
                        sets.append(f"{key} = ?")
                        vals.append(val)
                    if not sets:
                        continue
                    sets.append("updated_at = ?")
                    vals.append(now)
                    vals.append(book_id)
                    cur = self._conn.execute(
                        f"UPDATE books SET {', '.join(sets)} WHERE id = ?",
                        vals,
                    )
                    if cur.rowcount > 0:
                        self._sync_book_fts_unlocked(book_id)
                        updated_ids.append(book_id)
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        return updated_ids

    def bulk_import_books(
        self,
        records: list[dict[str, Any]],
        duplicate_mode: str = "skip",
    ) -> dict[str, Any]:
        """Batch-import books in a SINGLE SQLite transaction for maximal HDD speed."""
        imported = 0
        updated = 0
        skipped = 0
        errors: list[dict[str, Any]] = []
        now = utc_now_iso()

        with self._lock:
            shelf_map: dict[str, int] = {
                str(r["name"]).strip(): int(r["id"])
                for r in self._conn.execute("SELECT id, name FROM shelves").fetchall()
            }
            isbn_map: dict[str, int] = {
                str(r["isbn"]).strip(): int(r["id"])
                for r in self._conn.execute("SELECT id, isbn FROM books WHERE isbn != ''").fetchall()
            }

            self._conn.execute("BEGIN")
            try:
                for idx, rec in enumerate(records, start=1):
                    try:
                        raw_isbn = str(rec.get("isbn", "") or "").strip()
                        isbn = (integrations.normalize_isbn(raw_isbn) or raw_isbn) if raw_isbn else ""
                        title = str(rec.get("title", "") or "").strip()
                        if not title and not isbn:
                            errors.append({"row": idx, "reason": "书名与 ISBN 均为空"})
                            continue
                        if not title:
                            title = f"待补全书目 ({isbn})"

                        shelf_id = rec.get("shelf_id")
                        shelf_name = str(rec.get("shelf_name", "") or "").strip()
                        if shelf_id is None and shelf_name:
                            if shelf_name in shelf_map:
                                shelf_id = shelf_map[shelf_name]
                            else:
                                cur_s = self._conn.execute(
                                    "INSERT INTO shelves (name, room, bookcase, layer, sort_order, notes) VALUES (?, '', ?, '', ?, '')",
                                    (shelf_name, shelf_name, len(shelf_map) + 1),
                                )
                                shelf_id = int(cur_s.lastrowid)
                                shelf_map[shelf_name] = shelf_id

                        authors = normalize_str_list(rec.get("authors", []))
                        translators = normalize_str_list(rec.get("translators", []))
                        tags = normalize_str_list(rec.get("tags", []))
                        read_status = str(rec.get("read_status", "unread") or "unread").strip()
                        if read_status not in VALID_READ_STATUSES:
                            read_status = "unread"
                        metadata_status = str(rec.get("metadata_status", "") or "").strip()
                        if metadata_status not in VALID_METADATA_STATUSES:
                            metadata_status = "complete" if (title and not title.startswith("待补全书目")) else "pending"

                        copies = max(1, int(rec.get("copies", 1) or 1))
                        rating = max(0, min(5, int(rec.get("rating", 0) or 0)))

                        existing_id = isbn_map.get(isbn) if isbn else None
                        if existing_id is not None:
                            if duplicate_mode == "skip":
                                skipped += 1
                                continue
                            elif duplicate_mode == "add_copy":
                                self._conn.execute(
                                    "UPDATE books SET copies = copies + ?, updated_at = ? WHERE id = ?",
                                    (copies, now, existing_id),
                                )
                                if tags:
                                    self._add_book_tags_unlocked(existing_id, tags)
                                self._sync_book_fts_unlocked(existing_id)
                                updated += 1
                                continue
                            elif duplicate_mode == "update":
                                self._conn.execute(
                                    """
                                    UPDATE books SET
                                        title=?, subtitle=?, authors=?, translators=?, publisher=?,
                                        pub_year=?, pages=?, price=?, binding=?, clc_code=?,
                                        category=?, summary=?, shelf_id=?, location_note=?,
                                        copies=?, read_status=?, rating=?, purchase_price=?,
                                        purchase_date=?, purchase_channel=?, notes=?,
                                        metadata_status=?, updated_at=?
                                    WHERE id=?
                                    """,
                                    (
                                        title,
                                        str(rec.get("subtitle", "") or "").strip(),
                                        json.dumps(authors, ensure_ascii=False),
                                        json.dumps(translators, ensure_ascii=False),
                                        str(rec.get("publisher", "") or "").strip(),
                                        str(rec.get("pub_year", "") or "").strip(),
                                        str(rec.get("pages", "") or "").strip(),
                                        str(rec.get("price", "") or "").strip(),
                                        str(rec.get("binding", "") or "").strip(),
                                        str(rec.get("clc_code", "") or "").strip(),
                                        str(rec.get("category", "") or "").strip(),
                                        str(rec.get("summary", "") or "").strip(),
                                        shelf_id,
                                        str(rec.get("location_note", "") or "").strip(),
                                        copies,
                                        read_status,
                                        rating,
                                        str(rec.get("purchase_price", "") or "").strip(),
                                        str(rec.get("purchase_date", "") or "").strip(),
                                        str(rec.get("purchase_channel", "") or "").strip(),
                                        str(rec.get("notes", "") or "").strip(),
                                        metadata_status,
                                        now,
                                        existing_id,
                                    ),
                                )
                                if tags:
                                    self._set_book_tags_unlocked(existing_id, tags)
                                self._sync_book_fts_unlocked(existing_id)
                                updated += 1
                                continue

                        cur = self._conn.execute(
                            """
                            INSERT INTO books (
                                isbn, title, subtitle, authors, translators, publisher, pub_year,
                                pages, price, binding, clc_code, category, summary,
                                shelf_id, location_note, copies, read_status, rating,
                                purchase_price, purchase_date, purchase_channel, notes,
                                metadata_status, metadata_source, has_cover, cover_etag, cover_manual,
                                created_at, updated_at
                            ) VALUES (
                                ?, ?, ?, ?, ?, ?, ?,
                                ?, ?, ?, ?, ?, ?,
                                ?, ?, ?, ?, ?,
                                ?, ?, ?, ?,
                                ?, ?, 0, '', 0,
                                ?, ?
                            )
                            """,
                            (
                                isbn,
                                title,
                                str(rec.get("subtitle", "") or "").strip(),
                                json.dumps(authors, ensure_ascii=False),
                                json.dumps(translators, ensure_ascii=False),
                                str(rec.get("publisher", "") or "").strip(),
                                str(rec.get("pub_year", "") or "").strip(),
                                str(rec.get("pages", "") or "").strip(),
                                str(rec.get("price", "") or "").strip(),
                                str(rec.get("binding", "") or "").strip(),
                                str(rec.get("clc_code", "") or "").strip(),
                                str(rec.get("category", "") or "").strip(),
                                str(rec.get("summary", "") or "").strip(),
                                shelf_id,
                                str(rec.get("location_note", "") or "").strip(),
                                copies,
                                read_status,
                                rating,
                                str(rec.get("purchase_price", "") or "").strip(),
                                str(rec.get("purchase_date", "") or "").strip(),
                                str(rec.get("purchase_channel", "") or "").strip(),
                                str(rec.get("notes", "") or "").strip(),
                                metadata_status,
                                str(rec.get("metadata_source", "import") or "import").strip(),
                                now,
                                now,
                            ),
                        )
                        new_id = int(cur.lastrowid)
                        if isbn:
                            isbn_map[isbn] = new_id
                        if tags:
                            self._set_book_tags_unlocked(new_id, tags)
                        self._sync_book_fts_unlocked(new_id)
                        imported += 1
                    except Exception as exc:
                        errors.append({"row": idx, "reason": str(exc)})
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

        return {
            "imported": imported,
            "updated": updated,
            "skipped": skipped,
            "errors": errors,
        }

    # ------------------------------------------------------------------
    # Shelves CRUD
    # ------------------------------------------------------------------

    def list_shelves(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT s.*,
                       COUNT(b.id) AS book_count,
                       COALESCE(SUM(b.copies), 0) AS copy_count
                FROM shelves s
                LEFT JOIN books b ON b.shelf_id = s.id
                GROUP BY s.id
                ORDER BY s.sort_order ASC, s.id ASC
                """
            ).fetchall()
            unassigned = int(
                self._conn.execute(
                    "SELECT COUNT(*) AS c FROM books WHERE shelf_id IS NULL"
                ).fetchone()["c"]
            )
            items = [
                {
                    "id": int(r["id"]),
                    "name": str(r["name"]),
                    "room": str(r["room"]),
                    "bookcase": str(r["bookcase"]),
                    "layer": str(r["layer"]),
                    "sort_order": int(r["sort_order"]),
                    "notes": str(r["notes"]),
                    "book_count": int(r["book_count"]),
                    "copy_count": int(r["copy_count"]),
                }
                for r in rows
            ]
            return {"items": items, "unassigned_count": unassigned}

    def get_shelf(self, shelf_id: int) -> dict[str, Any] | None:
        with self._lock:
            r = self._conn.execute(
                """
                SELECT s.*,
                       COUNT(b.id) AS book_count,
                       COALESCE(SUM(b.copies), 0) AS copy_count
                FROM shelves s
                LEFT JOIN books b ON b.shelf_id = s.id
                WHERE s.id = ?
                GROUP BY s.id
                """,
                (shelf_id,),
            ).fetchone()
            if r is None:
                return None
            return {
                "id": int(r["id"]),
                "name": str(r["name"]),
                "room": str(r["room"]),
                "bookcase": str(r["bookcase"]),
                "layer": str(r["layer"]),
                "sort_order": int(r["sort_order"]),
                "notes": str(r["notes"]),
                "book_count": int(r["book_count"]),
                "copy_count": int(r["copy_count"]),
            }

    @staticmethod
    def _compose_shelf_name(name: str, room: str, bookcase: str, layer: str) -> str:
        if name.strip():
            return name.strip()
        parts = [p.strip() for p in (bookcase or room, layer) if p and p.strip()]
        if parts:
            return " · ".join(parts)
        return "新建书架"

    def create_shelf(self, data: dict[str, Any]) -> dict[str, Any]:
        room = str(data.get("room", "") or "").strip()
        bookcase = str(data.get("bookcase", "") or "").strip()
        layer = str(data.get("layer", "") or "").strip()
        name = self._compose_shelf_name(str(data.get("name", "") or ""), room, bookcase, layer)
        notes = str(data.get("notes", "") or "").strip()
        sort_order = int(data.get("sort_order", 0) or 0)

        with self._lock:
            if sort_order == 0:
                max_row = self._conn.execute(
                    "SELECT COALESCE(MAX(sort_order), 0) AS m FROM shelves"
                ).fetchone()
                sort_order = int(max_row["m"]) + 1
            self._conn.execute("BEGIN")
            try:
                cur = self._conn.execute(
                    """
                    INSERT INTO shelves (name, room, bookcase, layer, sort_order, notes)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (name, room, bookcase, layer, sort_order, notes),
                )
                sid = int(cur.lastrowid)
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        return self.get_shelf(sid)  # type: ignore[return-value]

    def update_shelf(self, shelf_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
        with self._lock:
            cur_shelf = self.get_shelf(shelf_id)
            if cur_shelf is None:
                return None
            room = str(fields.get("room", cur_shelf["room"]) or "").strip()
            bookcase = str(fields.get("bookcase", cur_shelf["bookcase"]) or "").strip()
            layer = str(fields.get("layer", cur_shelf["layer"]) or "").strip()
            raw_name = fields.get("name", cur_shelf["name"])
            name = self._compose_shelf_name(str(raw_name or ""), room, bookcase, layer)
            sort_order = int(
                fields["sort_order"] if fields.get("sort_order") is not None else cur_shelf["sort_order"]
            )
            notes = str(fields.get("notes", cur_shelf["notes"]) or "").strip()

            self._conn.execute("BEGIN")
            try:
                self._conn.execute(
                    """
                    UPDATE shelves SET name=?, room=?, bookcase=?, layer=?, sort_order=?, notes=?
                    WHERE id=?
                    """,
                    (name, room, bookcase, layer, sort_order, notes, shelf_id),
                )
                book_ids = [
                    int(r["id"])
                    for r in self._conn.execute(
                        "SELECT id FROM books WHERE shelf_id = ?", (shelf_id,)
                    ).fetchall()
                ]
                for bid in book_ids:
                    self._sync_book_fts_unlocked(bid)
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        return self.get_shelf(shelf_id)

    def delete_shelf(self, shelf_id: int) -> dict[str, Any] | None:
        with self._lock:
            exists = self._conn.execute("SELECT id FROM shelves WHERE id = ?", (shelf_id,)).fetchone()
            if exists is None:
                return None
            self._conn.execute("BEGIN")
            try:
                affected_ids = [
                    int(r["id"])
                    for r in self._conn.execute(
                        "SELECT id FROM books WHERE shelf_id = ?", (shelf_id,)
                    ).fetchall()
                ]
                self._conn.execute(
                    "UPDATE books SET shelf_id = NULL WHERE shelf_id = ?", (shelf_id,)
                )
                self._conn.execute("DELETE FROM shelves WHERE id = ?", (shelf_id,))
                for bid in affected_ids:
                    self._sync_book_fts_unlocked(bid)
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
            return {"deleted": True, "id": shelf_id, "unassigned_books": len(affected_ids)}

    # ------------------------------------------------------------------
    # Loans CRUD
    # ------------------------------------------------------------------

    def _row_to_loan(self, r: sqlite3.Row) -> dict[str, Any]:
        bid = int(r["book_id"])
        has_cover = bool(r["book_has_cover"])
        etag = str(r["book_cover_etag"] or "")
        return {
            "id": int(r["id"]),
            "book_id": bid,
            "book_title": str(r["book_title"]),
            "book_isbn": str(r["book_isbn"] or ""),
            "book_has_cover": has_cover,
            "book_cover_thumb_url": _cover_url(bid, has_cover, etag, "thumb"),
            "borrower": str(r["borrower"]),
            "borrowed_at": str(r["borrowed_at"]),
            "due_date": str(r["due_date"]),
            "returned_at": str(r["returned_at"]) if r["returned_at"] else None,
            "notes": str(r["notes"]),
            "is_overdue": _is_loan_overdue(str(r["due_date"]), r["returned_at"]),
        }

    def list_loans(self, status: str = "all", book_id: int | None = None) -> dict[str, Any]:
        where: list[str] = []
        params: list[Any] = []
        if status == "active":
            where.append("l.returned_at IS NULL")
        elif status == "returned":
            where.append("l.returned_at IS NOT NULL")
        if book_id is not None:
            where.append("l.book_id = ?")
            params.append(book_id)
        where_sql = f"WHERE {' AND '.join(where)}" if where else ""

        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT l.*,
                       b.title AS book_title,
                       b.isbn AS book_isbn,
                       b.has_cover AS book_has_cover,
                       b.cover_etag AS book_cover_etag
                FROM loans l
                JOIN books b ON b.id = l.book_id
                {where_sql}
                ORDER BY (l.returned_at IS NOT NULL) ASC, l.borrowed_at DESC, l.id DESC
                """,
                params,
            ).fetchall()
            items = [self._row_to_loan(r) for r in rows]

            active_rows = self._conn.execute(
                "SELECT due_date FROM loans WHERE returned_at IS NULL"
            ).fetchall()
            active_count = len(active_rows)
            overdue_count = sum(
                1 for ar in active_rows if _is_loan_overdue(str(ar["due_date"]), None)
            )
            return {
                "items": items,
                "active_count": active_count,
                "overdue_count": overdue_count,
            }

    def get_loan(self, loan_id: int) -> dict[str, Any] | None:
        with self._lock:
            r = self._conn.execute(
                """
                SELECT l.*,
                       b.title AS book_title,
                       b.isbn AS book_isbn,
                       b.has_cover AS book_has_cover,
                       b.cover_etag AS book_cover_etag
                FROM loans l
                JOIN books b ON b.id = l.book_id
                WHERE l.id = ?
                """,
                (loan_id,),
            ).fetchone()
            return self._row_to_loan(r) if r else None

    def create_loan(
        self, book_id: int, borrower: str, due_date: str = "", notes: str = ""
    ) -> tuple[dict[str, Any] | None, str | None]:
        with self._lock:
            book = self._conn.execute(
                "SELECT id, copies FROM books WHERE id = ?", (book_id,)
            ).fetchone()
            if book is None:
                return None, "not_found"
            active_count = int(
                self._conn.execute(
                    "SELECT COUNT(*) AS c FROM loans WHERE book_id = ? AND returned_at IS NULL",
                    (book_id,),
                ).fetchone()["c"]
            )
            if active_count >= int(book["copies"]):
                return None, "all_loaned"

            now = utc_now_iso()
            self._conn.execute("BEGIN")
            try:
                cur = self._conn.execute(
                    """
                    INSERT INTO loans (book_id, borrower, borrowed_at, due_date, returned_at, notes)
                    VALUES (?, ?, ?, ?, NULL, ?)
                    """,
                    (book_id, borrower.strip(), now, due_date.strip(), notes.strip()),
                )
                lid = int(cur.lastrowid)
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        return self.get_loan(lid), None

    def return_loan(self, loan_id: int) -> dict[str, Any] | None:
        with self._lock:
            existing = self._conn.execute(
                "SELECT id, returned_at FROM loans WHERE id = ?", (loan_id,)
            ).fetchone()
            if existing is None:
                return None
            if existing["returned_at"] is None:
                self._conn.execute("BEGIN")
                try:
                    self._conn.execute(
                        "UPDATE loans SET returned_at = ? WHERE id = ?",
                        (utc_now_iso(), loan_id),
                    )
                    self._conn.execute("COMMIT")
                except Exception:
                    self._conn.execute("ROLLBACK")
                    raise
        return self.get_loan(loan_id)

    def delete_loan(self, loan_id: int) -> bool:
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                cur = self._conn.execute("DELETE FROM loans WHERE id = ?", (loan_id,))
                self._conn.execute("COMMIT")
                return cur.rowcount > 0
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    # ------------------------------------------------------------------
    # ISBN Cache & Settings
    # ------------------------------------------------------------------

    def get_isbn_cache(self, isbn: str) -> dict[str, Any] | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT isbn, payload_json, source, updated_at FROM isbn_cache WHERE isbn = ?",
                (isbn,),
            ).fetchone()
            if r is None:
                return None
            try:
                payload = json.loads(str(r["payload_json"]))
            except Exception:
                return None
            return {
                "isbn": str(r["isbn"]),
                "payload": payload,
                "source": str(r["source"]),
                "updated_at": str(r["updated_at"]),
            }

    def put_isbn_cache(self, isbn: str, payload: dict[str, Any], source: str) -> None:
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                self._conn.execute(
                    """
                    INSERT INTO isbn_cache (isbn, payload_json, source, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(isbn) DO UPDATE SET
                        payload_json=excluded.payload_json,
                        source=excluded.source,
                        updated_at=excluded.updated_at
                    """,
                    (isbn, json.dumps(payload, ensure_ascii=False), source, utc_now_iso()),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
            raw = {str(r["key"]): str(r["value"]) for r in rows}

        def _parse_bool(k: str, default: bool) -> bool:
            v = raw.get(k)
            if v is None:
                return default
            return v.lower() in ("1", "true", "yes", "on")

        def_shelf_raw = raw.get("default_shelf_id", "").strip()
        default_shelf_id: int | None = int(def_shelf_raw) if def_shelf_raw.isdigit() else None

        return {
            "offline_mode": _parse_bool("offline_mode", False),
            "custom_api_url": raw.get("custom_api_url", ""),
            "custom_api_key": raw.get("custom_api_key", ""),
            "default_shelf_id": default_shelf_id,
            "library_name": raw.get("library_name", APP_NAME) or APP_NAME,
            "auto_enrich_on_scan": _parse_bool("auto_enrich_on_scan", True),
        }

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                for k, v in updates.items():
                    if k not in _PUBLIC_SETTING_KEYS:
                        continue
                    if isinstance(v, bool):
                        serialized = "true" if v else "false"
                    elif v is None:
                        serialized = ""
                    else:
                        serialized = str(v).strip()
                    self._conn.execute(
                        """
                        INSERT INTO settings (key, value) VALUES (?, ?)
                        ON CONFLICT(key) DO UPDATE SET value=excluded.value
                        """,
                        (k, serialized),
                    )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        return self.get_settings()

    # ------------------------------------------------------------------
    # Counts, Statistics & Export
    # ------------------------------------------------------------------

    def get_counts(self) -> dict[str, int]:
        with self._lock:
            total = int(self._conn.execute("SELECT COUNT(*) FROM books").fetchone()[0])
            pending = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM books WHERE metadata_status = 'pending'"
                ).fetchone()[0]
            )
            missing_cover = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM books WHERE isbn != '' AND has_cover = 0 AND cover_manual = 0"
                ).fetchone()[0]
            )
            enrichable = int(
                self._conn.execute(
                    """
                    SELECT COUNT(*) FROM books
                    WHERE isbn != ''
                      AND (metadata_status = 'pending' OR (has_cover = 0 AND cover_manual = 0))
                    """
                ).fetchone()[0]
            )
            return {
                "books_count": total,
                "pending_count": pending,
                "missing_cover_count": missing_cover,
                "enrichable_count": enrichable,
            }

    def get_stats(self, covers_count: int = 0) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, price, purchase_price, copies, read_status, metadata_status,
                       publisher, authors, category, pub_year
                FROM books
                """
            ).fetchall()

            total_books = len(rows)
            total_copies = 0
            total_value = 0.0
            total_purchase_value = 0.0
            read_counts = {"unread": 0, "reading": 0, "read": 0, "shelved": 0}
            metadata_counts = {"complete": 0, "pending": 0, "manual": 0}
            pub_counter: dict[str, int] = {}
            author_counter: dict[str, int] = {}
            cat_counter: dict[str, int] = {}
            year_counter: dict[str, int] = {}

            for r in rows:
                copies = max(1, int(r["copies"] or 1))
                total_copies += copies
                total_value += parse_price_float(r["price"]) * copies
                total_purchase_value += parse_price_float(r["purchase_price"]) * copies

                rs = str(r["read_status"])
                read_counts[rs] = read_counts.get(rs, 0) + 1
                ms = str(r["metadata_status"])
                metadata_counts[ms] = metadata_counts.get(ms, 0) + 1

                pub = str(r["publisher"] or "").strip()
                if pub:
                    pub_counter[pub] = pub_counter.get(pub, 0) + 1

                for a in _json_loads_list(r["authors"]):
                    author_counter[a] = author_counter.get(a, 0) + 1

                cat = str(r["category"] or "").strip() or "未分类"
                cat_counter[cat] = cat_counter.get(cat, 0) + 1

                yr_raw = str(r["pub_year"] or "").strip()
                yr_m = re.search(r"(19\d{2}|20\d{2})", yr_raw)
                if yr_m:
                    yr = yr_m.group(1)
                    year_counter[yr] = year_counter.get(yr, 0) + 1

            shelf_rows = self._conn.execute(
                """
                SELECT s.id AS shelf_id, s.name,
                       COUNT(b.id) AS book_count,
                       COALESCE(SUM(b.copies), 0) AS copy_count
                FROM shelves s
                LEFT JOIN books b ON b.shelf_id = s.id
                GROUP BY s.id
                ORDER BY s.sort_order ASC, s.id ASC
                """
            ).fetchall()
            by_shelf = [
                {
                    "shelf_id": int(sr["shelf_id"]),
                    "name": str(sr["name"]),
                    "book_count": int(sr["book_count"]),
                    "copy_count": int(sr["copy_count"]),
                }
                for sr in shelf_rows
            ]
            unassigned_row = self._conn.execute(
                "SELECT COUNT(*) AS bc, COALESCE(SUM(copies), 0) AS cc FROM books WHERE shelf_id IS NULL"
            ).fetchone()
            if unassigned_row and int(unassigned_row["bc"]) > 0:
                by_shelf.append(
                    {
                        "shelf_id": 0,
                        "name": "未分配书架",
                        "book_count": int(unassigned_row["bc"]),
                        "copy_count": int(unassigned_row["cc"]),
                    }
                )

            active_loan_rows = self._conn.execute(
                "SELECT due_date FROM loans WHERE returned_at IS NULL"
            ).fetchall()
            active_loans = len(active_loan_rows)
            overdue_loans = sum(
                1 for lr in active_loan_rows if _is_loan_overdue(str(lr["due_date"]), None)
            )

            recent_rows = self._conn.execute(
                """
                SELECT b.*, COALESCE(s.name, '') AS shelf_name
                FROM books b
                LEFT JOIN shelves s ON s.id = b.shelf_id
                ORDER BY b.created_at DESC, b.id DESC
                LIMIT 6
                """
            ).fetchall()
            recent_books = self._hydrate_books_unlocked(recent_rows)

        read_rate = round((read_counts["read"] / total_books) * 100.0, 1) if total_books else 0.0
        return {
            "total_books": total_books,
            "total_copies": total_copies,
            "total_value": round(total_value, 2),
            "total_purchase_value": round(total_purchase_value, 2),
            "read_counts": read_counts,
            "read_rate": read_rate,
            "metadata_counts": metadata_counts,
            "active_loans": active_loans,
            "overdue_loans": overdue_loans,
            "covers_count": covers_count,
            "by_shelf": by_shelf,
            "by_category": [
                {"name": k, "count": v}
                for k, v in sorted(cat_counter.items(), key=lambda x: (-x[1], x[0]))[:12]
            ],
            "top_publishers": [
                {"name": k, "count": v}
                for k, v in sorted(pub_counter.items(), key=lambda x: (-x[1], x[0]))[:10]
            ],
            "top_authors": [
                {"name": k, "count": v}
                for k, v in sorted(author_counter.items(), key=lambda x: (-x[1], x[0]))[:10]
            ],
            "by_year": [
                {"year": k, "count": v}
                for k, v in sorted(year_counter.items(), key=lambda x: x[0])[-15:]
            ],
            "recent_books": recent_books,
        }

    def export_all_books(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT b.*, COALESCE(s.name, '') AS shelf_name
                FROM books b
                LEFT JOIN shelves s ON s.id = b.shelf_id
                ORDER BY b.id ASC
                """
            ).fetchall()
            return self._hydrate_books_unlocked(rows)

    # ------------------------------------------------------------------
    # Maintenance, Online Backup & Restore
    # ------------------------------------------------------------------

    def get_pragmas_and_sizes(self) -> dict[str, Any]:
        with self._lock:
            journal_mode = str(self._conn.execute("PRAGMA journal_mode;").fetchone()[0])
            synchronous = int(self._conn.execute("PRAGMA synchronous;").fetchone()[0])
            temp_store = int(self._conn.execute("PRAGMA temp_store;").fetchone()[0])
            cache_size = int(self._conn.execute("PRAGMA cache_size;").fetchone()[0])
            mmap_size = int(self._conn.execute("PRAGMA mmap_size;").fetchone()[0])
            books_count = int(self._conn.execute("SELECT COUNT(*) FROM books").fetchone()[0])
            user_version = int(self._conn.execute("PRAGMA user_version;").fetchone()[0])

        db_bytes = self.db_path.stat().st_size if self.db_path.exists() else 0
        wal_path = Path(f"{self.db_path}-wal")
        wal_bytes = wal_path.stat().st_size if wal_path.exists() else 0
        return {
            "library_db_bytes": db_bytes,
            "library_wal_bytes": wal_bytes,
            "journal_mode": journal_mode,
            "synchronous": synchronous,
            "temp_store": temp_store,
            "cache_size": cache_size,
            "mmap_size": mmap_size,
            "books_count": books_count,
            "schema_version": user_version,
        }

    def storage_bytes(self) -> int:
        total = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{self.db_path}{suffix}")
            if p.exists():
                total += p.stat().st_size
        return total

    def optimize(self, vacuum: bool = False) -> None:
        with self._lock:
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            self._conn.execute("PRAGMA optimize;")
            if vacuum:
                self._conn.execute("VACUUM;")
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")

    def backup_to_bytes(self) -> bytes:
        """Consistent online snapshot in RAM via SQLite online backup + serialize."""
        with self._lock:
            mem = sqlite3.connect(":memory:")
            try:
                self._conn.backup(mem)
                raw = bytearray(mem.serialize())
                if len(raw) >= 20 and raw[18] == 2 and raw[19] == 2:
                    raw[18] = 1
                    raw[19] = 1
                return bytes(raw)
            finally:
                mem.close()

    def restore_from_bytes(self, raw_bytes: bytes) -> int:
        """Validate and restore library.db safely in RAM before replacing disk file."""
        if not raw_bytes.startswith(b"SQLite format 3\x00"):
            raise ValueError("备份文件中的 library.db 不是有效的 SQLite 数据库")
        buf = bytearray(raw_bytes)
        if len(buf) >= 20 and buf[18] == 2 and buf[19] == 2:
            buf[18] = 1
            buf[19] = 1
        src = sqlite3.connect(":memory:")
        try:
            src.deserialize(bytes(buf))
            check = src.execute("PRAGMA quick_check").fetchone()
            if not check or str(check[0]).lower() != "ok":
                raise ValueError("备份文件中的 library.db 完整性校验未通过")
            tbl = src.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name = 'books'"
            ).fetchone()
            if tbl is None:
                raise ValueError("备份文件中的 library.db 缺少 books 表")
            with self._lock:
                self.close()
                for suffix in ("-wal", "-shm"):
                    p = Path(f"{self.db_path}{suffix}")
                    if p.exists():
                        p.unlink()
                dest = sqlite3.connect(str(self.db_path))
                try:
                    src.backup(dest)
                finally:
                    dest.close()
                self._conn = self._open_connection()
                self._init_schema()
                return int(self._conn.execute("SELECT COUNT(*) FROM books").fetchone()[0])
        finally:
            src.close()
