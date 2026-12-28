"""Clean integration adapters for `backend.metadata` and `backend.lan_tls`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from backend import lan_tls, metadata
from backend.metadata.models import LookupResult


def normalize_isbn(raw: str) -> str | None:
    return metadata.normalize_isbn(raw)


async def lookup_isbn(
    isbn: str,
    *,
    custom_api_url: str = "",
    custom_api_key: str = "",
    offline_mode: bool = False,
    timeout: float = 6.0,
) -> LookupResult:
    return await metadata.lookup_isbn(
        isbn,
        custom_api_url=custom_api_url,
        custom_api_key=custom_api_key,
        offline_mode=offline_mode,
        timeout=timeout,
    )


def build_lookup_result(payload: dict[str, Any]) -> LookupResult:
    """Construct a ``LookupResult`` from a dictionary payload."""
    data = dict(payload or {})
    if "cover_candidates" not in data or not isinstance(data.get("cover_candidates"), list):
        cands: list[str] = []
        if data.get("cover_url"):
            cands.append(str(data["cover_url"]).strip())
        data["cover_candidates"] = cands
    elif data.get("cover_url") and data["cover_url"] not in data["cover_candidates"]:
        data["cover_candidates"] = [str(data["cover_url"]).strip(), *data["cover_candidates"]]

    valid_fields = LookupResult.__dataclass_fields__
    filtered = {k: v for k, v in data.items() if k in valid_fields}
    return LookupResult(**filtered)


async def fetch_and_optimize_cover(
    cover_url: str,
    timeout: float = 8.0,
) -> tuple[bytes, bytes] | None:
    return await metadata.fetch_and_optimize_cover(cover_url, timeout=timeout)


async def fetch_best_cover(
    result: Any,
    *,
    timeout: float = 8.0,
) -> tuple[bytes, bytes, str] | None:
    if isinstance(result, dict):
        result = build_lookup_result(result)
    return await metadata.fetch_best_cover(result, timeout=timeout)


def optimize_cover_bytes(raw_bytes: bytes) -> tuple[bytes, bytes]:
    return metadata.optimize_cover_bytes(raw_bytes)


def get_lan_ip() -> str:
    return lan_tls.get_lan_ip()


def ensure_local_certs(cert_dir: Path, lan_ip: str) -> dict[str, Any]:
    return lan_tls.ensure_local_certs(cert_dir, lan_ip)


def generate_qr_svg(url: str) -> str:
    return lan_tls.generate_qr_svg(url)


def get_lan_info(http_port: int, https_port: int, cert_dir: Path) -> dict[str, Any]:
    info = dict(lan_tls.get_lan_info(http_port, https_port, cert_dir))
    info.setdefault("ca_cert_url", "/api/lan/ca.crt")
    return info
