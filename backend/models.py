"""Pydantic request/response models, enums, and parsing helpers for 家藏书阁 (Pure Books)."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

ReadStatus = Literal["unread", "reading", "read", "shelved"]
MetadataStatus = Literal["complete", "pending", "manual"]

VALID_READ_STATUSES: frozenset[str] = frozenset({"unread", "reading", "read", "shelved"})
VALID_METADATA_STATUSES: frozenset[str] = frozenset({"complete", "pending", "manual"})

_LIST_SPLIT_RE = re.compile(r"[,，、;；/|]+")
_PRICE_NUM_RE = re.compile(r"(\d+(?:\.\d{1,2})?)")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def normalize_str_list(val: Any) -> list[str]:
    """Normalize a list of strings or delimited string into a clean deduplicated list."""
    if val is None:
        return []
    if isinstance(val, str):
        raw_items = _LIST_SPLIT_RE.split(val)
    elif isinstance(val, (list, tuple, set)):
        raw_items = [str(x) for x in val if x is not None]
    else:
        raw_items = [str(val)]

    result: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        cleaned = item.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def parse_price_float(raw: str | float | int | None) -> float:
    """Extract numeric price from strings like '¥58.00', 'CNY 23.00', '39.8元'."""
    if raw is None:
        return 0.0
    if isinstance(raw, (int, float)):
        return max(0.0, float(raw))
    text = str(raw).strip()
    if not text:
        return 0.0
    m = _PRICE_NUM_RE.search(text.replace(",", ""))
    if not m:
        return 0.0
    try:
        return max(0.0, float(m.group(1)))
    except ValueError:
        return 0.0


class BookCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    isbn: str = ""
    title: str = ""
    subtitle: str = ""
    authors: list[str] = Field(default_factory=list)
    translators: list[str] = Field(default_factory=list)
    publisher: str = ""
    pub_year: str = ""
    pages: str = ""
    price: str = ""
    binding: str = ""
    clc_code: str = ""
    category: str = ""
    summary: str = ""
    shelf_id: int | None = None
    location_note: str = ""
    copies: int = Field(default=1, ge=1, le=9999)
    read_status: ReadStatus = "unread"
    rating: int = Field(default=0, ge=0, le=5)
    purchase_price: str = ""
    purchase_date: str = ""
    purchase_channel: str = ""
    notes: str = ""
    metadata_status: MetadataStatus = "manual"
    metadata_source: str = ""
    tags: list[str] = Field(default_factory=list)

    @field_validator("authors", "translators", "tags", mode="before")
    @classmethod
    def _coerce_lists(cls, v: Any) -> list[str]:
        return normalize_str_list(v)

    @field_validator(
        "isbn", "title", "subtitle", "publisher", "pub_year", "pages",
        "price", "binding", "clc_code", "category", "summary", "location_note",
        "purchase_price", "purchase_date", "purchase_channel", "notes", "metadata_source",
        mode="before",
    )
    @classmethod
    def _coerce_str(cls, v: Any) -> str:
        return "" if v is None else str(v).strip()


class BookUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    isbn: str | None = None
    title: str | None = None
    subtitle: str | None = None
    authors: list[str] | None = None
    translators: list[str] | None = None
    publisher: str | None = None
    pub_year: str | None = None
    pages: str | None = None
    price: str | None = None
    binding: str | None = None
    clc_code: str | None = None
    category: str | None = None
    summary: str | None = None
    shelf_id: int | None = None
    location_note: str | None = None
    copies: int | None = Field(default=None, ge=1, le=9999)
    read_status: ReadStatus | None = None
    rating: int | None = Field(default=None, ge=0, le=5)
    purchase_price: str | None = None
    purchase_date: str | None = None
    purchase_channel: str | None = None
    notes: str | None = None
    metadata_status: MetadataStatus | None = None
    metadata_source: str | None = None
    tags: list[str] | None = None

    @field_validator("authors", "translators", "tags", mode="before")
    @classmethod
    def _coerce_opt_lists(cls, v: Any) -> list[str] | None:
        if v is None:
            return None
        return normalize_str_list(v)

    @field_validator(
        "isbn", "title", "subtitle", "publisher", "pub_year", "pages",
        "price", "binding", "clc_code", "category", "summary", "location_note",
        "purchase_price", "purchase_date", "purchase_channel", "notes", "metadata_source",
        mode="before",
    )
    @classmethod
    def _coerce_opt_str(cls, v: Any) -> str | None:
        if v is None:
            return None
        return str(v).strip()


class ScanRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    isbn: str = ""
    shelf_id: int | None = None
    tags: list[str] = Field(default_factory=list)
    source: str = "manual"
    push_only: bool = False
    force_add_copy: bool = False

    @field_validator("tags", mode="before")
    @classmethod
    def _coerce_tags(cls, v: Any) -> list[str]:
        return normalize_str_list(v)

    @field_validator("isbn", "source", mode="before")
    @classmethod
    def _coerce_scan_str(cls, v: Any) -> str:
        return "" if v is None else str(v).strip()


class EnrichRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    force: bool = False


class EnrichPendingRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    limit: int = Field(default=100, ge=1, le=1000)
    book_ids: list[int] | None = None
    include_missing_covers: bool = True


class ShelfCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = ""
    room: str = ""
    bookcase: str = ""
    layer: str = ""
    sort_order: int = 0
    notes: str = ""


class ShelfUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str | None = None
    room: str | None = None
    bookcase: str | None = None
    layer: str | None = None
    sort_order: int | None = None
    notes: str | None = None


class LoanCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    book_id: int
    borrower: str = Field(..., min_length=1, max_length=100)
    due_date: str = ""
    notes: str = ""


class SettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    offline_mode: bool | None = None
    custom_api_url: str | None = None
    custom_api_key: str | None = None
    default_shelf_id: int | None = None
    library_name: str | None = None
    auto_enrich_on_scan: bool | None = None


class OptimizeRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    vacuum: bool = False
