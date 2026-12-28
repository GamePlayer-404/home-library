"""HDD-optimized SQLite cover BLOB store (`covers.db`) with 64 MB RAM LRU cache.

Keeping all WebP thumbnails and medium covers inside a single SQLite database
eliminates thousands of tiny files that cause mechanical HDD seek thrashing
and slow folder copy/move operations.
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

from backend.config import (
    COVER_LRU_MAX_BYTES,
    COVERS_SQLITE_CACHE_KB,
    SQLITE_BUSY_TIMEOUT_MS,
    SQLITE_MMAP_BYTES,
)
from backend.models import utc_now_iso


class CoversDB:
    """Manages `./data/covers.db` with an in-memory bounded LRU cache."""

    def __init__(self, db_path: Path, max_cache_bytes: int = COVER_LRU_MAX_BYTES) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._max_cache_bytes = max_cache_bytes
        self._cache: OrderedDict[tuple[int, str], tuple[bytes, str]] = OrderedDict()
        self._cache_bytes = 0
        self._cache_hits = 0
        self._cache_misses = 0
        self._conn: sqlite3.Connection = self._open_connection()
        self._init_schema()

    def _open_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            isolation_level=None,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute(f"PRAGMA cache_size={COVERS_SQLITE_CACHE_KB};")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute(f"PRAGMA mmap_size={SQLITE_MMAP_BYTES};")
        conn.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS};")
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS covers (
                    book_id INTEGER PRIMARY KEY,
                    thumb_webp BLOB NOT NULL,
                    medium_webp BLOB NOT NULL,
                    etag TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass

    def reopen(self) -> None:
        with self._lock:
            self.close()
            self.clear_cache()
            self._conn = self._open_connection()
            self._init_schema()

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()
            self._cache_bytes = 0

    def _cache_put(self, key: tuple[int, str], data: bytes, etag: str) -> None:
        size = len(data)
        if size > self._max_cache_bytes:
            return
        if key in self._cache:
            old_data, _ = self._cache.pop(key)
            self._cache_bytes -= len(old_data)
        while self._cache and (self._cache_bytes + size) > self._max_cache_bytes:
            _, (evicted, _) = self._cache.popitem(last=False)
            self._cache_bytes -= len(evicted)
        self._cache[key] = (data, etag)
        self._cache_bytes += size

    def _cache_invalidate_book(self, book_id: int) -> None:
        for sz in ("thumb", "medium"):
            key = (book_id, sz)
            if key in self._cache:
                old_data, _ = self._cache.pop(key)
                self._cache_bytes -= len(old_data)

    @staticmethod
    def compute_etag(thumb_webp: bytes, medium_webp: bytes) -> str:
        h = hashlib.sha256()
        h.update(thumb_webp)
        h.update(b"::")
        h.update(medium_webp)
        return h.hexdigest()[:20]

    def put(self, book_id: int, thumb_webp: bytes, medium_webp: bytes) -> str:
        """Store WebP blobs for a book and return its ETag."""
        etag = self.compute_etag(thumb_webp, medium_webp)
        now = utc_now_iso()
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                self._conn.execute(
                    """
                    INSERT INTO covers (book_id, thumb_webp, medium_webp, etag, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(book_id) DO UPDATE SET
                        thumb_webp=excluded.thumb_webp,
                        medium_webp=excluded.medium_webp,
                        etag=excluded.etag,
                        updated_at=excluded.updated_at
                    """,
                    (book_id, sqlite3.Binary(thumb_webp), sqlite3.Binary(medium_webp), etag, now),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
            self._cache_put((book_id, "thumb"), thumb_webp, etag)
            self._cache_put((book_id, "medium"), medium_webp, etag)
        return etag

    def get(self, book_id: int, size: str = "thumb") -> tuple[bytes, str] | None:
        """Fetch `(webp_bytes, etag)` from RAM LRU cache or SQLite."""
        norm_size = "medium" if size == "medium" else "thumb"
        key = (book_id, norm_size)
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                self._cache_hits += 1
                return cached
            self._cache_misses += 1
            col = "medium_webp" if norm_size == "medium" else "thumb_webp"
            row = self._conn.execute(
                f"SELECT {col} AS blob_data, etag FROM covers WHERE book_id = ?",
                (book_id,),
            ).fetchone()
            if row is None:
                return None
            data = bytes(row["blob_data"])
            etag = str(row["etag"])
            self._cache_put(key, data, etag)
            return data, etag

    def delete(self, book_id: int) -> bool:
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                cur = self._conn.execute("DELETE FROM covers WHERE book_id = ?", (book_id,))
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
            self._cache_invalidate_book(book_id)
            return cur.rowcount > 0

    def count(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS c FROM covers").fetchone()
            return int(row["c"]) if row else 0

    def prewarm_thumbs(self, limit: int = 80) -> int:
        """Warm recent cover thumbnails into RAM LRU on startup."""
        loaded = 0
        with self._lock:
            rows = self._conn.execute(
                "SELECT book_id, thumb_webp, etag FROM covers ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            for r in rows:
                data = bytes(r["thumb_webp"])
                if self._cache_bytes + len(data) > self._max_cache_bytes // 2:
                    break
                self._cache_put((int(r["book_id"]), "thumb"), data, str(r["etag"]))
                loaded += 1
        return loaded

    def storage_bytes(self) -> int:
        total = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{self.db_path}{suffix}")
            if p.exists():
                total += p.stat().st_size
        return total

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "covers_db_bytes": self.storage_bytes(),
                "covers_count": self.count(),
                "cover_cache_entries": len(self._cache),
                "cover_cache_bytes": self._cache_bytes,
                "cover_cache_max_bytes": self._max_cache_bytes,
                "cover_cache_hits": self._cache_hits,
                "cover_cache_misses": self._cache_misses,
            }

    def optimize(self, vacuum: bool = False) -> None:
        with self._lock:
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            self._conn.execute("PRAGMA optimize;")
            if vacuum:
                self._conn.execute("VACUUM;")
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")

    def backup_to_bytes(self) -> bytes:
        """Consistent online snapshot in memory via SQLite backup + serialize API."""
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

    def restore_from_bytes(self, raw_bytes: bytes) -> None:
        """Restore covers.db safely from validated SQLite database bytes."""
        if not raw_bytes.startswith(b"SQLite format 3\x00"):
            raise ValueError("Invalid covers.db SQLite header")
        buf = bytearray(raw_bytes)
        if len(buf) >= 20 and buf[18] == 2 and buf[19] == 2:
            buf[18] = 1
            buf[19] = 1
        src = sqlite3.connect(":memory:")
        try:
            src.deserialize(bytes(buf))
            check = src.execute("PRAGMA quick_check").fetchone()
            if not check or str(check[0]).lower() != "ok":
                raise ValueError("Invalid covers.db integrity check")
            src.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='covers'").fetchone()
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
                self.clear_cache()
        finally:
            src.close()
