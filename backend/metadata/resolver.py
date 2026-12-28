"""Chinese-first parallel ISBN metadata resolver with graceful offline resilience."""

from __future__ import annotations

import asyncio
import time
from typing import Iterable

import httpx

from .cover import dedupe_cover_candidates, get_ssl_context
from .isbn import is_chinese_isbn, normalize_isbn
from .models import LookupResult, category_from_clc
from .providers import (
    ProviderResponse,
    fetch_custom_api,
    fetch_dangdang,
    fetch_douban,
    fetch_google_books,
    fetch_kongfz,
    fetch_nlc,
    fetch_openlibrary,
)

# Source authority rankings (lower is higher priority)
_META_PRIORITY: dict[str, int] = {
    "custom_api": 0,
    "douban": 1,
    "nlc": 2,
    "openlibrary": 3,
    "kongfz": 4,
    "dangdang": 5,
    "google_books": 6,
}

_COVER_PRIORITY: dict[str, int] = {
    "custom_api": 0,
    "douban": 1,
    "openlibrary": 2,
    "kongfz": 3,
    "dangdang": 4,
    "google_books": 5,
    "nlc": 6,
}


def merge_lookup_results(results: Iterable[LookupResult]) -> LookupResult:
    """Merge multiple provider ``LookupResult`` objects, preferring authoritative metadata & best covers."""
    valid = [r for r in results if r and r.found]
    if not valid:
        return LookupResult(found=False)

    meta_ordered = sorted(
        valid, key=lambda r: _META_PRIORITY.get(r.source, 99)
    )
    cover_ordered = sorted(
        valid, key=lambda r: _COVER_PRIORITY.get(r.source, 99)
    )

    primary = meta_ordered[0]
    merged = LookupResult(
        found=True,
        offline=False,
        source=primary.source,
        isbn=primary.isbn,
        title=primary.title,
        subtitle=primary.subtitle,
        authors=list(primary.authors),
        translators=list(primary.translators),
        publisher=primary.publisher,
        pub_year=primary.pub_year,
        pages=primary.pages,
        price=primary.price,
        binding=primary.binding,
        clc_code=primary.clc_code,
        category=primary.category,
        summary=primary.summary,
        cover_url="",
        cover_candidates=[],
        error="",
    )

    sources_used: list[str] = [primary.source] if primary.source else []

    for r in meta_ordered[1:]:
        contributed = False
        for attr in (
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
            cur = getattr(merged, attr)
            cand = getattr(r, attr)
            if not cur and cand:
                setattr(merged, attr, cand)
                contributed = True
        if not merged.authors and r.authors:
            merged.authors = list(r.authors)
            contributed = True
        if not merged.translators and r.translators:
            merged.translators = list(r.translators)
            contributed = True
        if contributed and r.source and r.source not in sources_used:
            sources_used.append(r.source)

    # Collect & rank cover URLs from all providers (Douban -> OpenLibrary -> Kongfz -> Dangdang)
    raw_covers: list[str] = []
    for r in cover_ordered:
        if r.cover_url:
            raw_covers.append(r.cover_url)
        if r.cover_candidates:
            raw_covers.extend(r.cover_candidates)
        if (r.cover_url or r.cover_candidates) and r.source and r.source not in sources_used:
            sources_used.append(r.source)

    deduped_covers = dedupe_cover_candidates(raw_covers)
    merged.cover_candidates = deduped_covers
    merged.cover_url = deduped_covers[0] if deduped_covers else ""

    if not merged.category and merged.clc_code:
        merged.category = category_from_clc(merged.clc_code)

    merged.source = "+".join(sources_used) if sources_used else primary.source
    return merged


async def _gather_bounded(
    coros: list[asyncio.Future[ProviderResponse] | asyncio.Task[ProviderResponse]],
    timeout: float,
) -> list[ProviderResponse]:
    """Run provider tasks concurrently up to ``timeout`` seconds, returning completed ones."""
    if not coros or timeout <= 0.1:
        return []
    tasks = [c if isinstance(c, asyncio.Task) else asyncio.create_task(c) for c in coros]
    done, pending = await asyncio.wait(tasks, timeout=timeout)
    for p in pending:
        p.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)

    out: list[ProviderResponse] = []
    for t in tasks:
        if t in done and not t.cancelled():
            exc = t.exception()
            if exc is None:
                out.append(t.result())
    return out


async def lookup_isbn(
    isbn: str,
    *,
    custom_api_url: str = "",
    custom_api_key: str = "",
    offline_mode: bool = False,
    timeout: float = 6.0,
    client: httpx.AsyncClient | None = None,
) -> LookupResult:
    """Resolve Chinese-first bibliographic metadata + real cover candidates for an ISBN.

    - Strictly respects ``offline_mode=True`` (ZERO outbound network requests).
    - Never raises on network failures or malformed remote responses.
    """
    norm = normalize_isbn(isbn)
    if not norm:
        return LookupResult(
            found=False,
            offline=False,
            isbn=(isbn or "").strip(),
            error="Invalid ISBN",
        )

    if offline_mode:
        return LookupResult(
            found=False,
            offline=True,
            isbn=norm,
            error="Offline mode enabled",
        )

    budget = max(1.0, float(timeout))
    deadline = time.monotonic() + budget

    def _remaining(cap: float | None = None) -> float:
        rem = max(0.0, deadline - time.monotonic())
        return min(rem, cap) if cap is not None else rem

    owns_client = client is None
    if owns_client:
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(budget, connect=min(2.5, budget)),
            follow_redirects=True,
            verify=get_ssl_context(),
        )

    all_responses: list[ProviderResponse] = []
    found_results: list[LookupResult] = []

    try:
        # 1. Optional Custom User API (highest priority when configured)
        if custom_api_url and custom_api_url.strip():
            rem = _remaining(min(budget * 0.5, 3.0))
            if rem > 0.2:
                custom_resp = await fetch_custom_api(
                    norm, custom_api_url, custom_api_key, client, rem
                )
                all_responses.append(custom_resp)
                if custom_resp.status == "ok" and custom_resp.result:
                    found_results.append(custom_resp.result)
                    if custom_resp.result.is_complete_enough():
                        return custom_resp.result

        cn_isbn = is_chinese_isbn(norm)

        # 2. Primary parallel wave
        if cn_isbn:
            wave1_budget = _remaining(min(budget * 0.78, 4.8))
            if wave1_budget > 0.25:
                wave1_resps = await _gather_bounded(
                    [
                        asyncio.create_task(fetch_douban(norm, client, wave1_budget)),
                        asyncio.create_task(fetch_kongfz(norm, client, min(wave1_budget, 3.0))),
                        asyncio.create_task(fetch_nlc(norm, client, wave1_budget)),
                        asyncio.create_task(fetch_dangdang(norm, client, min(wave1_budget, 3.5))),
                    ],
                    timeout=wave1_budget,
                )
                all_responses.extend(wave1_resps)
                for resp in wave1_resps:
                    if resp.status == "ok" and resp.result:
                        found_results.append(resp.result)

            if not found_results:
                rem = _remaining()
                if rem > 0.5:
                    fb_resps = await _gather_bounded(
                        [
                            asyncio.create_task(fetch_openlibrary(norm, client, rem)),
                            asyncio.create_task(fetch_google_books(norm, client, rem)),
                        ],
                        timeout=rem,
                    )
                    all_responses.extend(fb_resps)
                    for resp in fb_resps:
                        if resp.status == "ok" and resp.result:
                            found_results.append(resp.result)
        else:
            wave1_budget = _remaining(min(budget * 0.72, 4.5))
            if wave1_budget > 0.25:
                wave1_resps = await _gather_bounded(
                    [
                        asyncio.create_task(fetch_douban(norm, client, wave1_budget)),
                        asyncio.create_task(fetch_openlibrary(norm, client, wave1_budget)),
                        asyncio.create_task(fetch_kongfz(norm, client, min(wave1_budget, 3.0))),
                    ],
                    timeout=wave1_budget,
                )
                all_responses.extend(wave1_resps)
                for resp in wave1_resps:
                    if resp.status == "ok" and resp.result:
                        found_results.append(resp.result)

            if not found_results or not any(
                r.cover_url or r.cover_candidates for r in found_results
            ):
                rem = _remaining()
                if rem > 0.5:
                    fb_resps = await _gather_bounded(
                        [
                            asyncio.create_task(fetch_dangdang(norm, client, rem)),
                            asyncio.create_task(fetch_google_books(norm, client, rem)),
                        ],
                        timeout=rem,
                    )
                    all_responses.extend(fb_resps)
                    for resp in fb_resps:
                        if resp.status == "ok" and resp.result:
                            found_results.append(resp.result)

        if found_results:
            return merge_lookup_results(found_results)

        if not all_responses:
            return LookupResult(
                found=False,
                offline=True,
                isbn=norm,
                error="All metadata providers timed out",
            )

        all_network_failed = all(r.status == "network_error" for r in all_responses)
        if all_network_failed:
            return LookupResult(
                found=False,
                offline=True,
                isbn=norm,
                error="Network unreachable across all metadata providers",
            )

        return LookupResult(
            found=False,
            offline=False,
            isbn=norm,
            error="Book not found in bibliographic metadata sources",
        )
    finally:
        if owns_client:
            await client.aclose()
