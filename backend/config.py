"""Portable path and runtime configuration for 家藏书阁 (Home Library).

All runtime data defaults to relative `./data/` under the project root so the
entire folder can be moved to any drive letter or external mechanical HDD.
"""

from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "家藏书阁"
APP_VERSION = "1.0.0"

BASE_DIR: Path = Path(__file__).resolve().parent.parent
FRONTEND_DIR: Path = BASE_DIR / "frontend"


def get_data_dir() -> Path:
    """Resolve the active data directory (supports env override for tests/benchmarks)."""
    override = os.environ.get("HOME_LIBRARY_DATA_DIR", "").strip()
    if override:
        p = Path(override).resolve()
    else:
        p = BASE_DIR / "data"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_library_db_path(data_dir: Path | None = None) -> Path:
    return (data_dir or get_data_dir()) / "library.db"


def get_covers_db_path(data_dir: Path | None = None) -> Path:
    return (data_dir or get_data_dir()) / "covers.db"


def get_certs_dir(data_dir: Path | None = None) -> Path:
    d = (data_dir or get_data_dir()) / "certs"
    d.mkdir(parents=True, exist_ok=True)
    return d


HTTP_HOST: str = os.environ.get("HOME_LIBRARY_HOST", "0.0.0.0")
HTTP_PORT: int = int(os.environ.get("HOME_LIBRARY_HTTP_PORT", "8765"))
HTTPS_PORT: int = int(os.environ.get("HOME_LIBRARY_HTTPS_PORT", "8766"))

# HDD-friendly RAM cache budgets
SQLITE_CACHE_KB: int = -32768          # 32 MB RAM page cache for library.db
COVERS_SQLITE_CACHE_KB: int = -16384   # 16 MB RAM page cache for covers.db
SQLITE_MMAP_BYTES: int = 134217728     # 128 MB mmap
SQLITE_BUSY_TIMEOUT_MS: int = 5000
COVER_LRU_MAX_BYTES: int = 64 * 1024 * 1024  # 64 MB in-memory cover LRU cache
