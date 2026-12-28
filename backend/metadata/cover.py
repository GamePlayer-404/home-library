"""In-RAM book cover download, multi-source cover hunting, and WebP optimization.

Strictly uses ``io.BytesIO`` in RAM — zero temporary files written to disk (HDD-friendly).
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import re
import ssl
import time
from typing import Any
from urllib.parse import urlparse

import httpx
from PIL import Image, ImageOps

_SSL_CONTEXT: ssl.SSLContext | None = None


def get_ssl_context() -> ssl.SSLContext:
    """Return a cached SSLContext so Windows doesn't reload the root cert store per client."""
    global _SSL_CONTEXT
    if _SSL_CONTEXT is None:
        _SSL_CONTEXT = ssl.create_default_context()
    return _SSL_CONTEXT


THUMB_MAX_SIZE = (240, 360)
THUMB_QUALITY = 78

MEDIUM_MAX_SIZE = (520, 780)
MEDIUM_QUALITY = 82

MAX_COVER_DOWNLOAD_BYTES = 15 * 1024 * 1024  # 15 MB safety cap
MIN_REMOTE_IMAGE_DIM = 60  # Reject tiny icons / 1x1 tracking pixels
MIN_REMOTE_COVER_BYTES_STRICT = 1500  # Reject tiny dummy GIF/JPEG placeholders
MIN_REMOTE_COVER_BYTES_ANY = 400

# Known Douban default placeholder GIF (book-default-lpic/medium/small.gif, 100x145, 1220 bytes).
KNOWN_PLACEHOLDER_SHA256: frozenset[str] = frozenset(
    {
        "7118c2871375fe237dd65ecb4c10ec144eaa5a32721631dd6aa805be89db9199",
    }
)

_PLACEHOLDER_URL_MARKERS = (
    "book-default",
    "nopic",
    "no-pic",
    "default-cover",
    "default_cover",
    "no_cover",
    "nocover",
    "update_image",
    "url_none",
    "/pictures/0.jpg",
    "blank.",
    "placeholder",
    "/pics/icon/",
)

# Guard against decompression bombs while still allowing large scanned covers.
Image.MAX_IMAGE_PIXELS = 40_000_000

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

_DOUBAN_IMG_HOST_RE = re.compile(
    r"^https?://img\d+\.doubanio\.com(/.*)$", re.IGNORECASE
)


def is_valid_cover_url(url: str) -> bool:
    """Return True if ``url`` is an HTTP(S) URL that is not a known placeholder."""
    cand = (url or "").strip()
    if not cand or not cand.startswith(("http://", "https://")):
        return False
    low = cand.lower()
    return not any(marker in low for marker in _PLACEHOLDER_URL_MARKERS)


def normalize_cover_url(url: str) -> str:
    """Normalize protocol, upgrade Douban ``img9`` (JS-challenged) -> ``img3``, and prefer large size."""
    cand = (url or "").strip()
    if not cand:
        return ""
    if cand.startswith("//"):
        cand = "https:" + cand
    if not is_valid_cover_url(cand):
        return ""

    m = _DOUBAN_IMG_HOST_RE.match(cand)
    if m:
        path = m.group(1)
        path = path.replace("/view/subject/s/", "/view/subject/l/")
        path = path.replace("/view/subject/m/", "/view/subject/l/")
        host_m = re.match(r"^https?://(img\d+\.doubanio\.com)", cand, re.IGNORECASE)
        host = host_m.group(1).lower() if host_m else "img3.doubanio.com"
        if host == "img9.doubanio.com":
            host = "img3.doubanio.com"
        return f"https://{host}{path}"

    # Upgrade Kongfz thumbnail (_s.jpg) to larger image (_n.jpg)
    if "kfzimg.com" in cand.lower() and cand.endswith("_s.jpg"):
        return cand[:-6] + "_n.jpg"

    return cand


def expand_cover_url_variants(url: str) -> list[str]:
    """Expand a cover URL into prioritized downloadable mirror/size variants."""
    raw = (url or "").strip()
    if raw.startswith("//"):
        raw = "https:" + raw
    if not is_valid_cover_url(raw):
        return []

    out: list[str] = []

    def _add(u: str) -> None:
        if u and is_valid_cover_url(u) and u not in out:
            out.append(u)

    m = _DOUBAN_IMG_HOST_RE.match(raw)
    if m:
        orig_path = m.group(1)
        l_path = orig_path.replace("/view/subject/s/", "/view/subject/l/").replace(
            "/view/subject/m/", "/view/subject/l/"
        )
        m_path = l_path.replace("/view/subject/l/", "/view/subject/m/")
        s_path = l_path.replace("/view/subject/l/", "/view/subject/s/")
        for host in ("img3.doubanio.com", "img2.doubanio.com", "img1.doubanio.com"):
            _add(f"https://{host}{l_path}")
        if m_path != l_path:
            _add(f"https://img3.doubanio.com{m_path}")
        if s_path != l_path:
            _add(f"https://img3.doubanio.com{s_path}")
            _add(f"https://img2.doubanio.com{s_path}")
        return out

    if "kfzimg.com" in raw.lower():
        if raw.endswith("_s.jpg"):
            _add(raw[:-6] + "_n.jpg")
            _add(raw)
        elif raw.endswith("_n.jpg"):
            _add(raw)
            _add(raw[:-6] + "_s.jpg")
        else:
            _add(raw)
        return out

    _add(raw)
    return out


def cover_source_priority(url: str) -> int:
    """Rank clean official bibliographic covers ahead of e-commerce thumbnails."""
    host = (urlparse(url).hostname or "").lower()
    if "doubanio.com" in host or "douban.com" in host:
        return 0
    if "openlibrary.org" in host or "googleusercontent.com" in host or "books.google." in host:
        return 1
    if "kfzimg.com" in host or "kongfz.com" in host:
        return 2
    if "ddimg.cn" in host or "dangdang.com" in host:
        return 3
    return 1


def dedupe_cover_candidates(
    urls: list[str], *, prefer_clean_sources: bool = False
) -> list[str]:
    """Normalize and deduplicate cover URLs, optionally prioritizing official sources."""
    out: list[str] = []
    seen: set[str] = set()
    for u in urls:
        norm = normalize_cover_url(u)
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    if prefer_clean_sources and len(out) > 1:
        out.sort(key=cover_source_priority)
    return out


def _to_rgb(img: Image.Image) -> Image.Image:
    """Convert any Pillow image mode safely to RGB (white background for alpha)."""
    img = ImageOps.exif_transpose(img)
    if img.mode == "RGB":
        return img
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[3])
        return background
    return img.convert("RGB")


def _encode_webp_in_ram(
    rgb_img: Image.Image, max_size: tuple[int, int], quality: int
) -> bytes:
    resized = rgb_img.copy()
    resized.thumbnail(max_size, Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    resized.save(buf, format="WEBP", quality=quality, method=4)
    return buf.getvalue()


def optimize_cover_bytes(raw_bytes: bytes) -> tuple[bytes, bytes]:
    """Convert raw cover image bytes into ``(thumb_webp, medium_webp)`` strictly in RAM.

    - ``thumb``: max 240x360, WebP quality 78 (~10-25 KB)
    - ``medium``: max 520x780, WebP quality 82 (~30-65 KB)

    Raises ``ValueError`` if ``raw_bytes`` is empty or not a valid image.
    """
    if not raw_bytes or not isinstance(raw_bytes, (bytes, bytearray)):
        raise ValueError("Cover image bytes are empty")

    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img.load()
            if img.width < 1 or img.height < 1:
                raise ValueError("Invalid image dimensions")
            rgb = _to_rgb(img)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Invalid cover image: {exc}") from exc

    thumb_bytes = _encode_webp_in_ram(rgb, THUMB_MAX_SIZE, THUMB_QUALITY)
    medium_bytes = _encode_webp_in_ram(rgb, MEDIUM_MAX_SIZE, MEDIUM_QUALITY)
    return thumb_bytes, medium_bytes


def _referer_for_url(url: str) -> str | None:
    host = (urlparse(url).hostname or "").lower()
    if "doubanio.com" in host or "douban.com" in host:
        return "https://book.douban.com/"
    if "ddimg.cn" in host or "dangdang.com" in host:
        return "https://search.dangdang.com/"
    if "360buyimg.com" in host or "jd.com" in host:
        return "https://search.jd.com/"
    if "kongfz.com" in host or "kfzimg.com" in host:
        return "https://search.kongfz.com/"
    if "nlc.cn" in host:
        return "http://opac.nlc.cn/"
    return None


def _is_blank_or_monochrome(rgb: Image.Image) -> bool:
    """Return True if an image is essentially a single flat color (blank placeholder)."""
    extrema = rgb.getextrema()
    if not extrema:
        return True
    return all((hi - lo) < 8 for lo, hi in extrema)


def _validate_and_optimize_remote(raw_bytes: bytes) -> tuple[bytes, bytes] | None:
    """Validate downloaded remote cover bytes (anti-placeholder) and encode WebP in RAM."""
    if not raw_bytes or len(raw_bytes) < MIN_REMOTE_COVER_BYTES_ANY:
        return None

    digest = hashlib.sha256(raw_bytes).hexdigest()
    if digest in KNOWN_PLACEHOLDER_SHA256:
        return None

    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            fmt = (img.format or "").upper()
            img.load()
            if img.width < MIN_REMOTE_IMAGE_DIM or img.height < MIN_REMOTE_IMAGE_DIM:
                return None
            if len(raw_bytes) < MIN_REMOTE_COVER_BYTES_STRICT and fmt in ("GIF", "JPEG", "JPG"):
                return None
            rgb = _to_rgb(img)
            if _is_blank_or_monochrome(rgb):
                return None
    except Exception:
        return None

    thumb_bytes = _encode_webp_in_ram(rgb, THUMB_MAX_SIZE, THUMB_QUALITY)
    medium_bytes = _encode_webp_in_ram(rgb, MEDIUM_MAX_SIZE, MEDIUM_QUALITY)
    return thumb_bytes, medium_bytes


async def _fetch_single_cover_url(
    url: str,
    timeout: float,
    client: httpx.AsyncClient,
) -> tuple[bytes, bytes] | None:
    if not is_valid_cover_url(url) or timeout <= 0.1:
        return None

    headers = {
        "User-Agent": _BROWSER_UA,
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }
    referer = _referer_for_url(url)
    if referer:
        headers["Referer"] = referer

    try:
        chunks = bytearray()
        async with client.stream(
            "GET",
            url,
            headers=headers,
            timeout=httpx.Timeout(timeout, connect=min(3.0, timeout)),
        ) as resp:
            if resp.status_code != 200:
                return None
            content_type = (resp.headers.get("content-type") or "").lower()
            if content_type and not (
                content_type.startswith("image/")
                or "octet-stream" in content_type
            ):
                return None
            async for chunk in resp.aiter_bytes(65536):
                chunks.extend(chunk)
                if len(chunks) > MAX_COVER_DOWNLOAD_BYTES:
                    return None

        if len(chunks) < MIN_REMOTE_COVER_BYTES_ANY:
            return None

        raw_bytes = bytes(chunks)
        return await asyncio.to_thread(_validate_and_optimize_remote, raw_bytes)
    except Exception:
        return None


async def fetch_and_optimize_cover(
    cover_url: str,
    timeout: float = 8.0,
    *,
    client: httpx.AsyncClient | None = None,
) -> tuple[bytes, bytes] | None:
    """Download a remote cover image strictly into RAM and convert to WebP sizes.

    Automatically retries Douban mirror variants (e.g. ``img9`` -> ``img3``/``img2``/``img1``)
    and rejects known placeholders. Returns ``(thumb_webp, medium_webp)`` or ``None``.
    """
    variants = expand_cover_url_variants(cover_url)
    if not variants:
        return None

    deadline = time.monotonic() + max(0.5, float(timeout))
    owns_client = client is None
    if owns_client:
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=min(3.5, timeout)),
            follow_redirects=True,
            verify=get_ssl_context(),
        )

    try:
        for variant in variants:
            rem = deadline - time.monotonic()
            if rem <= 0.2:
                break
            pair = await _fetch_single_cover_url(variant, min(rem, 4.0), client)
            if pair is not None:
                return pair
        return None
    finally:
        if owns_client:
            await client.aclose()


async def _hunt_secondary_cover_urls(
    isbn: str,
    title: str,
    publisher: str,
    pub_year: str,
    client: httpx.AsyncClient,
    timeout: float,
    *,
    skip_douban_isbn: bool = False,
) -> list[str]:
    """Perform fast parallel on-demand cover hunting across live Chinese & international book sources."""
    from .providers import (
        fetch_dangdang,
        fetch_douban,
        hunt_douban_suggest_covers,
        hunt_kongfz_covers,
    )

    tasks: list[asyncio.Task[list[str]]] = []
    per_call = min(timeout, 3.0)

    if isbn and not skip_douban_isbn:
        async def _db_isbn() -> list[str]:
            resp = await fetch_douban(isbn, client, per_call)
            if resp.result and resp.result.found:
                return dedupe_cover_candidates(
                    [resp.result.cover_url, *resp.result.cover_candidates]
                )
            return []

        tasks.append(asyncio.create_task(_db_isbn()))

    if title:
        tasks.append(
            asyncio.create_task(
                hunt_douban_suggest_covers(title, pub_year, client, min(per_call, 2.0))
            )
        )

    if isbn:
        tasks.append(
            asyncio.create_task(
                hunt_kongfz_covers(isbn, isbn, title, client, per_call)
            )
        )

        async def _dd_isbn() -> list[str]:
            resp = await fetch_dangdang(
                isbn, client, per_call, expected_title=title
            )
            if resp.result and resp.result.found:
                return dedupe_cover_candidates(
                    [resp.result.cover_url, *resp.result.cover_candidates]
                )
            return []

        tasks.append(asyncio.create_task(_dd_isbn()))
    elif title:
        q = f"{title} {publisher}".strip()
        tasks.append(
            asyncio.create_task(
                hunt_kongfz_covers(q, "", title, client, per_call)
            )
        )

    if not tasks:
        return []

    done, pending = await asyncio.wait(tasks, timeout=max(0.2, timeout))
    for t in pending:
        t.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)

    discovered: list[str] = []
    for t in tasks:
        if t in done and not t.cancelled():
            if t.exception() is None:
                discovered.extend(t.result())

    if isbn:
        discovered.append(
            f"https://covers.openlibrary.org/b/isbn/{isbn}-L.jpg?default=false"
        )

    return dedupe_cover_candidates(discovered, prefer_clean_sources=True)


async def fetch_best_cover(
    result: Any,
    *,
    timeout: float = 8.0,
    client: httpx.AsyncClient | None = None,
) -> tuple[bytes, bytes, str] | None:
    """Download the best real book cover strictly in RAM across all candidate book sources.

    Returns ``(thumb_webp_bytes, medium_webp_bytes, winning_url)`` or ``None``.
    """
    if isinstance(result, dict):
        isbn = str(result.get("isbn") or "").strip()
        title = str(result.get("title") or "").strip()
        publisher = str(result.get("publisher") or "").strip()
        pub_year = str(result.get("pub_year") or "").strip()
        primary_url = str(result.get("cover_url") or "").strip()
        raw_candidates = list(result.get("cover_candidates") or [])
    else:
        isbn = str(getattr(result, "isbn", "") or "").strip()
        title = str(getattr(result, "title", "") or "").strip()
        publisher = str(getattr(result, "publisher", "") or "").strip()
        pub_year = str(getattr(result, "pub_year", "") or "").strip()
        primary_url = str(getattr(result, "cover_url", "") or "").strip()
        raw_candidates = list(getattr(result, "cover_candidates", []) or [])

    budget = max(0.8, float(timeout))
    deadline = time.monotonic() + budget

    def _remaining(cap: float | None = None) -> float:
        rem = max(0.0, deadline - time.monotonic())
        return min(rem, cap) if cap is not None else rem

    owns_client = client is None
    if owns_client:
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(budget, connect=min(3.0, budget)),
            follow_redirects=True,
            verify=get_ssl_context(),
        )

    tried: set[str] = set()

    async def _try_urls(urls: list[str]) -> tuple[bytes, bytes, str] | None:
        for base_url in urls:
            for variant in expand_cover_url_variants(base_url):
                if variant in tried:
                    continue
                rem = _remaining(3.0)
                if rem <= 0.15:
                    return None
                tried.add(variant)
                pair = await _fetch_single_cover_url(variant, rem, client)
                if pair is not None:
                    return pair[0], pair[1], variant
        return None

    try:
        # Phase 1: Try candidate URLs already discovered during ISBN lookup (Douban/clean sources first)
        initial_urls = dedupe_cover_candidates(
            [primary_url, *raw_candidates], prefer_clean_sources=True
        )
        already_tried_douban = any("doubanio.com" in u.lower() for u in initial_urls)
        if initial_urls:
            hit = await _try_urls(initial_urls)
            if hit is not None:
                return hit

        # Phase 2: On-demand parallel cover hunt across Douban, Kongfz, Dangdang & Open Library
        rem = _remaining()
        if rem > 0.6 and (isbn or title):
            hunted = await _hunt_secondary_cover_urls(
                isbn,
                title,
                publisher,
                pub_year,
                client,
                min(rem * 0.55, 3.2),
                skip_douban_isbn=already_tried_douban,
            )
            if hunted:
                hit = await _try_urls(hunted)
                if hit is not None:
                    return hit

        # Phase 3: Title+publisher fallback hunt on Kongfz if ISBN hunt came up empty
        rem = _remaining()
        if rem > 0.8 and title and isbn:
            from .providers import hunt_kongfz_covers

            q = f"{title} {publisher}".strip() if publisher else title
            title_hits = await hunt_kongfz_covers(
                q, "", title, client, min(rem * 0.5, 2.0)
            )
            if title_hits:
                hit = await _try_urls(title_hits)
                if hit is not None:
                    return hit

        return None
    finally:
        if owns_client:
            await client.aclose()
