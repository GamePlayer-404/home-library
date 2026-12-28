"""Live-verified bibliographic metadata providers for Chinese & international ISBNs.

Providers:
1. Douban Books (`https://book.douban.com/isbn/{isbn}/`) — richest metadata + covers (`img9` auto-rewritten to `img3`)
2. Kongfz Search JSON (`https://search.kongfz.com/pc-gw/search-web/client/pc/product/keyword/list`) — fast Chinese metadata & covers
3. National Library of China Wenjin (`http://find.nlc.cn/`) — official CLC 中图分类号 + authoritative Chinese CIP cataloging
4. Dangdang Search (`https://search.dangdang.com/`) — fast Chinese backup with multi-ISBN & volume-conflict guards
5. Open Library (`https://openlibrary.org/api/books`) — official JSON API for English & international fallback
6. Google Books (`https://www.googleapis.com/books/v1/volumes`) — last-resort international fallback
7. Custom user-configured JSON API (`custom_api_url` / `custom_api_key`)
"""

from __future__ import annotations

import asyncio
import json
import re
import socket
import time
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote, urlencode

import httpx
from bs4 import BeautifulSoup, NavigableString, Tag

from .cover import (
    dedupe_cover_candidates,
    expand_cover_url_variants,
    normalize_cover_url,
)
from .isbn import hyphenate_isbn13, normalize_isbn
from .models import LookupResult, category_from_clc

ProviderStatus = Literal["ok", "not_found", "http_error", "network_error"]

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# Gentle rate-limit spacing for Douban so batch enrichment stays polite.
_DOUBAN_MIN_INTERVAL = 0.25
_douban_lock: asyncio.Lock | None = None
_douban_last_req = 0.0

_BUNDLE_WORDS = (
    "全套",
    "套装",
    "系列作品",
    "合集",
    "合售",
    "礼盒",
    "三套",
    "两套",
    "上下册",
    "上册+下册",
    "上+下",
    "上中下",
    "共2册",
    "共3册",
    "共4册",
    "共5册",
    "全2册",
    "全3册",
    "全4册",
    "册装",
)

_ISBN13_IN_TEXT_RE = re.compile(r"(?<!\d)(97[89]\d{10})(?!\d)")

_VOLUME_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("vol_up", re.compile(r"上册|上卷|（上）|\(上\)")),
    ("vol_mid", re.compile(r"中册|中卷|（中）|\(中\)")),
    ("vol_down", re.compile(r"下册|下卷|（下）|\(下\)")),
    ("vol_1", re.compile(r"第[一1][册卷部]")),
    ("vol_2", re.compile(r"第[二2][册卷部]")),
    ("vol_3", re.compile(r"第[三3][册卷部]")),
)


def _extract_volume_tag(text: str) -> str | None:
    """Extract a single volume marker (e.g. 上册 vs 下册); returns None for bundles or none."""
    if not text:
        return None
    hits = [tag for tag, pat in _VOLUME_PATTERNS if pat.search(text)]
    if len(hits) == 1:
        return hits[0]
    return None


def _get_douban_lock() -> asyncio.Lock:
    global _douban_lock
    if _douban_lock is None:
        _douban_lock = asyncio.Lock()
    return _douban_lock


async def _respect_douban_rate_limit() -> None:
    global _douban_last_req
    lock = _get_douban_lock()
    async with lock:
        now = time.monotonic()
        wait = _DOUBAN_MIN_INTERVAL - (now - _douban_last_req)
        if wait > 0:
            await asyncio.sleep(wait)
        _douban_last_req = time.monotonic()


@dataclass
class ProviderResponse:
    provider: str
    status: ProviderStatus
    result: LookupResult | None = None
    error: str = ""


# ------------------------------------------------------------------
# Field cleaning & normalization helpers
# ------------------------------------------------------------------

def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\u00a0", " ")).strip()


def _clean_pub_year(raw: str) -> str:
    text = _collapse_ws(raw)
    if not text:
        return ""
    m = re.search(r"\b((?:18|19|20)\d{2})\b", text)
    if m:
        return m.group(1)
    m2 = re.search(r"((?:18|19|20)\d{2})", text)
    return m2.group(1) if m2 else ""


def _clean_pages(raw: str) -> str:
    text = _collapse_ws(raw)
    if not text:
        return ""
    m = re.search(r"(\d{1,5})\s*(?:页|pages?|p\.)", text, re.IGNORECASE)
    if m:
        return m.group(1)
    m2 = re.search(r"\b(\d{1,5})\b", text)
    return m2.group(1) if m2 else ""


def _clean_price(raw: str) -> str:
    text = _collapse_ws(raw)
    if not text:
        return ""
    text = re.sub(r"^(?:定价|价格|price)\s*[:：]?\s*", "", text, flags=re.IGNORECASE)
    foreign = re.search(
        r"\b(USD|US\$|EUR|GBP|JPY|HKD|HK\$|TWD|NT\$|\$|€|£)\s*([0-9]+(?:\.[0-9]{1,2})?)",
        text,
        re.IGNORECASE,
    )
    if foreign:
        cur = foreign.group(1).upper()
        val = foreign.group(2)
        return f"{cur} {val}"
    rmb = re.search(
        r"(?:CNY|RMB|￥|¥)?\s*([0-9]+(?:\.[0-9]{1,2})?)\s*(?:元|RMB|CNY)?",
        text,
        re.IGNORECASE,
    )
    if rmb:
        return rmb.group(1)
    return text


def _clean_people(names: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in names:
        cleaned = _collapse_ws(raw).strip("/、,;；|· ")
        cleaned = re.sub(r"\[\s*([^\]]+?)\s*\]", r"[\1]", cleaned)
        cleaned = re.sub(r"（\s*([^）]+?)\s*）", r"(\1)", cleaned)
        cleaned = re.sub(r"\(\s*([^)]+?)\s*\)", r"(\1)", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if not cleaned or cleaned in ("等", "无", "佚名", "None"):
            continue
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            out.append(cleaned)
    return out


def _clean_summary(text: str, max_len: int = 1800) -> str:
    if not text:
        return ""
    lines = []
    for raw_line in text.splitlines():
        line = _collapse_ws(raw_line)
        if not line:
            continue
        if re.fullmatch(r"[-=_*~·—–\s]{4,}", line):
            continue
        line = re.sub(r"\(展开全部\)\s*$", "", line).strip()
        if line:
            lines.append(line)
    joined = "\n".join(lines).strip()
    if len(joined) > max_len:
        joined = joined[: max_len - 1].rstrip() + "…"
    return joined


def _split_people_roles(text: str) -> tuple[list[str], list[str]]:
    """Parse Chinese responsibility strings like '(以)尤瓦尔·赫拉利著 林俊宏译'."""
    cleaned = _collapse_ws(text)
    if not cleaned:
        return [], []

    normalized = re.sub(
        r"(编著|主编|翻译|译注|校注|整理|原著|合著|著|编|译|绘|撰)\s+",
        r"\1;",
        cleaned,
    )
    tokens = re.split(r"[;；/]", normalized)
    authors: list[str] = []
    translators: list[str] = []

    for tok in tokens:
        part = _collapse_ws(tok).strip(",，、;； ")
        if not part:
            continue
        if re.search(r"(?:翻译|译注|译)$", part):
            name = re.sub(r"(?:等)?(?:翻译|译注|译)$", "", part).strip()
            for sub in re.split(r"[,，、]", name):
                sub = sub.strip()
                if sub:
                    translators.append(sub)
        elif re.search(r"(?:校注|整理|续|审校|校订|出品)$", part):
            continue
        else:
            name = re.sub(
                r"(?:等)?(?:编著|主编|原著|合著|著|编|撰|绘)$", "", part
            ).strip()
            name = re.sub(r"等$", "", name).strip()
            for sub in re.split(r"[,，、]", name):
                sub = sub.strip()
                if sub:
                    authors.append(sub)

    return _clean_people(authors), _clean_people(translators)


def _is_network_exception(exc: BaseException) -> bool:
    return isinstance(
        exc,
        (
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.NetworkError,
            httpx.ProxyError,
            socket.gaierror,
            ConnectionError,
            OSError,
        ),
    )


def _title_core(title: str) -> str:
    """Normalize a book title down to core CJK/alphanumeric characters for loose matching."""
    t = re.sub(r"[《》【】\[\]()（）:：\-—·\s.,，。!?？！'\"`]+", "", title or "")
    return t.lower()


def _titles_overlap(a: str, b: str) -> bool:
    ca, cb = _title_core(a), _title_core(b)
    if not ca or not cb:
        return True
    if ca in cb or cb in ca:
        return True
    short, long = (ca, cb) if len(ca) <= len(cb) else (cb, ca)
    matched = sum(1 for ch in short if ch in long)
    return matched >= max(2, int(len(short) * 0.6))


# ------------------------------------------------------------------
# Provider 1: Douban Books (Primary Chinese + English)
# ------------------------------------------------------------------

def parse_douban_html(html: str, requested_isbn: str) -> LookupResult | None:
    """Parse a Douban book subject HTML page into a ``LookupResult``."""
    if not html or len(html) < 200:
        return None

    soup = BeautifulSoup(html, "html.parser")

    title_tag = soup.title.get_text(strip=True) if soup.title else ""
    if any(k in title_tag for k in ("登录豆瓣", "页面不存在", "禁止访问", "安全验证")):
        return None

    ld_data: dict[str, Any] = {}
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw_ld = script.string or script.get_text()
        if not raw_ld:
            continue
        try:
            parsed = json.loads(raw_ld)
            if isinstance(parsed, dict) and parsed.get("@type") == "Book":
                ld_data = parsed
                break
        except Exception:
            continue

    info_div = soup.select_one("#info")
    if not info_div and not ld_data:
        return None

    info_fields: dict[str, str] = {}
    info_links: dict[str, list[str]] = {}
    if info_div:
        for pl in info_div.select("span.pl"):
            label = _collapse_ws(pl.get_text()).rstrip(":：").strip()
            if not label:
                continue

            values: list[str] = []
            links: list[str] = []
            parent = pl.parent
            if isinstance(parent, Tag) and parent.name == "span" and parent is not info_div:
                for sib in pl.next_siblings:
                    if isinstance(sib, Tag):
                        if sib.name == "a":
                            txt = _collapse_ws(sib.get_text())
                            if txt:
                                links.append(txt)
                                values.append(txt)
                        else:
                            txt = _collapse_ws(sib.get_text())
                            if txt:
                                values.append(txt)
                    elif isinstance(sib, NavigableString):
                        txt = _collapse_ws(str(sib))
                        if txt and txt not in (":", "："):
                            values.append(txt)
            else:
                for sib in pl.next_siblings:
                    if isinstance(sib, Tag):
                        if sib.name == "br":
                            break
                        if sib.name == "span" and "pl" in (sib.get("class") or []):
                            break
                        if sib.name == "a":
                            txt = _collapse_ws(sib.get_text())
                            if txt:
                                links.append(txt)
                                values.append(txt)
                        else:
                            txt = _collapse_ws(sib.get_text())
                            if txt:
                                values.append(txt)
                    elif isinstance(sib, NavigableString):
                        txt = _collapse_ws(str(sib))
                        if txt and txt not in (":", "："):
                            values.append(txt)

            raw_val = _collapse_ws(" ".join(values)).lstrip(":：").strip()
            if raw_val:
                info_fields[label] = raw_val
            if links:
                info_links[label] = links

    page_isbn_raw = info_fields.get("ISBN") or str(ld_data.get("isbn") or "")
    if page_isbn_raw:
        page_isbn = normalize_isbn(page_isbn_raw)
        if page_isbn and page_isbn != requested_isbn:
            return None

    h1 = soup.select_one("h1 span[property='v:itemreviewed']") or soup.select_one("h1")
    title = _collapse_ws(h1.get_text()) if h1 else ""
    if not title:
        title = _collapse_ws(str(ld_data.get("name") or ""))
    if not title and title_tag:
        title = re.sub(r"\s*\(豆瓣\)\s*$", "", title_tag).strip()
    if not title:
        return None

    authors: list[str] = []
    if info_links.get("作者"):
        authors = _clean_people(info_links["作者"])
    elif info_fields.get("作者"):
        authors = _clean_people(re.split(r"[/、;；]", info_fields["作者"]))
    elif isinstance(ld_data.get("author"), list):
        authors = _clean_people(
            [
                str(a.get("name") or "") if isinstance(a, dict) else str(a)
                for a in ld_data["author"]
            ]
        )

    translators: list[str] = []
    if info_links.get("译者"):
        translators = _clean_people(info_links["译者"])
    elif info_fields.get("译者"):
        translators = _clean_people(re.split(r"[/、;；]", info_fields["译者"]))

    subtitle = _collapse_ws(info_fields.get("副标题", ""))
    publisher = _collapse_ws(
        info_links.get("出版社", [""])[0] or info_fields.get("出版社", "")
    )
    pub_year = _clean_pub_year(
        info_fields.get("出版年") or info_fields.get("出版时间") or ""
    )
    pages = _clean_pages(info_fields.get("页数", ""))
    price = _clean_price(info_fields.get("定价", ""))
    binding = _collapse_ws(info_fields.get("装帧", ""))

    cover_candidates: list[str] = []
    raw_cover_sources: list[str] = []
    mainpic = soup.select_one("#mainpic")
    if mainpic:
        a_nbg = mainpic.select_one("a.nbg")
        img = mainpic.select_one("img")
        if a_nbg and a_nbg.get("href"):
            raw_cover_sources.append(str(a_nbg.get("href")))
        if img and img.get("src"):
            raw_cover_sources.append(str(img.get("src")))
    og_img = soup.find("meta", attrs={"property": "og:image"})
    if og_img and og_img.get("content"):
        raw_cover_sources.append(str(og_img.get("content")))

    for raw_cand in raw_cover_sources:
        for variant in expand_cover_url_variants(raw_cand):
            if variant not in cover_candidates:
                cover_candidates.append(variant)
    cover_url = cover_candidates[0] if cover_candidates else ""

    summary = ""
    report = soup.select_one("#link-report")
    if report:
        intro = report.select_one("span.all.hidden .intro") or report.select_one(".intro")
        if intro:
            paras = [p.get_text(" ", strip=True) for p in intro.select("p")]
            if paras:
                summary = _clean_summary("\n".join(paras))
            else:
                summary = _clean_summary(intro.get_text("\n"))

    category = ""
    tag_el = soup.select_one("#db-tags-section a.tag")
    if tag_el:
        category = _collapse_ws(tag_el.get_text())

    return LookupResult(
        found=True,
        offline=False,
        source="douban",
        isbn=requested_isbn,
        title=title,
        subtitle=subtitle,
        authors=authors,
        translators=translators,
        publisher=publisher,
        pub_year=pub_year,
        pages=pages,
        price=price,
        binding=binding,
        clc_code="",
        category=category,
        summary=summary,
        cover_url=cover_url,
        cover_candidates=cover_candidates,
        error="",
    )


async def fetch_douban(
    isbn: str, client: httpx.AsyncClient, timeout: float
) -> ProviderResponse:
    url = f"https://book.douban.com/isbn/{isbn}/"
    headers = {
        "User-Agent": _BROWSER_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Referer": "https://book.douban.com/",
    }
    try:
        await _respect_douban_rate_limit()
        resp = await client.get(
            url,
            headers=headers,
            timeout=httpx.Timeout(timeout, connect=min(2.5, timeout)),
        )
        if resp.status_code == 404:
            return ProviderResponse("douban", "not_found")
        if resp.status_code != 200:
            return ProviderResponse("douban", "http_error", error=f"HTTP {resp.status_code}")

        final_host = (resp.url.host or "").lower()
        if "sec.douban.com" in final_host or "accounts.douban.com" in final_host:
            return ProviderResponse("douban", "http_error", error="Douban rate limit / challenge")

        result = parse_douban_html(resp.text, isbn)
        if result is None:
            return ProviderResponse("douban", "not_found")
        return ProviderResponse("douban", "ok", result=result)
    except httpx.TimeoutException as exc:
        status: ProviderStatus = (
            "network_error" if isinstance(exc, httpx.ConnectTimeout) else "http_error"
        )
        return ProviderResponse("douban", status, error=str(exc))
    except Exception as exc:
        if _is_network_exception(exc):
            return ProviderResponse("douban", "network_error", error=str(exc))
        return ProviderResponse("douban", "http_error", error=str(exc))


async def hunt_douban_suggest_covers(
    title: str,
    pub_year: str,
    client: httpx.AsyncClient,
    timeout: float,
) -> list[str]:
    """Query Douban's fast JSON `subject_suggest` API for matching book covers."""
    query = _collapse_ws(f"{title} {pub_year}" if pub_year else title)
    if not query:
        return []
    url = f"https://book.douban.com/j/subject_suggest?q={quote(query)}"
    try:
        resp = await client.get(
            url,
            headers={"User-Agent": _BROWSER_UA, "Referer": "https://book.douban.com/"},
            timeout=httpx.Timeout(timeout, connect=min(2.0, timeout)),
        )
        if resp.status_code != 200:
            return []
        items = resp.json()
        if not isinstance(items, list):
            return []
        covers: list[str] = []
        for it in items[:5]:
            if not isinstance(it, dict):
                continue
            cand_title = str(it.get("title") or "")
            if title and not _titles_overlap(title, cand_title):
                continue
            pic = normalize_cover_url(str(it.get("pic") or ""))
            if pic and pic not in covers:
                covers.append(pic)
        return covers
    except Exception:
        return []


# ------------------------------------------------------------------
# Provider 2: Kongfz JSON API (Fast Chinese Metadata & Covers)
# ------------------------------------------------------------------

def _clean_kongfz_title(raw_title: str, isbn: str) -> str:
    title = _collapse_ws(raw_title)
    if not title:
        return ""
    title = re.sub(r"^(?:【[^】]*】|\[[^\]]*\]|（[^）]*）|\([^)]*\))\s*", "", title).strip()
    if isbn:
        title = re.sub(rf"\s*{re.escape(isbn)}.*$", "", title)
    title = re.sub(
        r"\s*(?:正版.*|包邮.*|全新.*|品相好.*|现货.*|九成新.*|未写划.*|高教版.*)$",
        "",
        title,
    ).strip()
    return title.strip(" -—·/|,，")


def parse_kongfz_json(
    data: Any,
    requested_isbn: str,
    *,
    expected_title: str = "",
) -> LookupResult | None:
    """Parse Kongfz search JSON into a ``LookupResult`` with multiple clean real cover URLs."""
    if not isinstance(data, dict):
        return None
    inner = data.get("data")
    if not isinstance(inner, dict):
        return None
    item_resp = inner.get("itemResponse")
    if not isinstance(item_resp, dict):
        return None
    items = item_resp.get("list")
    if not isinstance(items, list) or not items:
        return None

    scored: list[tuple[int, dict[str, Any], str]] = []
    for it in items[:25]:
        if not isinstance(it, dict):
            continue
        raw_title = _collapse_ws(str(it.get("title") or ""))
        if not raw_title:
            continue

        item_isbn = normalize_isbn(str(it.get("isbn") or ""))
        if requested_isbn and item_isbn and item_isbn != requested_isbn:
            continue

        if expected_title and not requested_isbn and not _titles_overlap(expected_title, raw_title):
            continue

        cover = normalize_cover_url(
            str(it.get("imgBigUrl") or it.get("imgUrl") or "")
        )

        score = 0
        if requested_isbn and item_isbn == requested_isbn:
            score += 60
        if cover:
            score += 25
            if "_n.jpg" in cover:
                score += 10
        if it.get("press"):
            score += 15
        if it.get("author"):
            score += 15
        if it.get("pubDateText"):
            score += 10
        if it.get("shopIsOfficialStore"):
            score += 8
        if any(w in raw_title for w in _BUNDLE_WORDS):
            score -= 70
        if "+" in raw_title or "、" in raw_title:
            score -= 40
        if expected_title and _titles_overlap(expected_title, raw_title):
            score += 20
        exp_vol = _extract_volume_tag(expected_title)
        cand_vol = _extract_volume_tag(raw_title)
        if exp_vol and cand_vol:
            score += 25 if exp_vol == cand_vol else -120

        scored.append((score, it, cover))

    if not scored:
        return None

    scored.sort(key=lambda x: x[0], reverse=True)
    best_score, best_it, _ = scored[0]
    if requested_isbn and best_score < 20:
        if not any(
            normalize_isbn(str(it.get("isbn") or "")) == requested_isbn
            for _, it, _ in scored[:5]
        ):
            return None

    cover_candidates: list[str] = []
    for sc, _it, cov in scored[:8]:
        if cov and sc >= best_score - 35 and cov not in cover_candidates:
            cover_candidates.append(cov)
            if len(cover_candidates) >= 3:
                break

    authors, translators = _split_people_roles(str(best_it.get("author") or ""))
    clean_title = _clean_kongfz_title(str(best_it.get("title") or ""), requested_isbn)
    if not clean_title:
        return None

    return LookupResult(
        found=True,
        offline=False,
        source="kongfz",
        isbn=requested_isbn or (normalize_isbn(str(best_it.get("isbn") or "")) or ""),
        title=clean_title,
        authors=authors,
        translators=translators,
        publisher=_collapse_ws(str(best_it.get("press") or "")),
        pub_year=_clean_pub_year(str(best_it.get("pubDateText") or "")),
        cover_url=cover_candidates[0] if cover_candidates else "",
        cover_candidates=cover_candidates,
    )


async def fetch_kongfz(
    isbn: str, client: httpx.AsyncClient, timeout: float
) -> ProviderResponse:
    url = (
        "https://search.kongfz.com/pc-gw/search-web/client/pc/product/keyword/list"
        f"?keyword={quote(isbn)}&dataType=0&page=1"
    )
    headers = {
        "User-Agent": _BROWSER_UA,
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://search.kongfz.com/",
    }
    try:
        resp = await client.get(
            url,
            headers=headers,
            timeout=httpx.Timeout(timeout, connect=min(2.0, timeout)),
        )
        if resp.status_code == 404:
            return ProviderResponse("kongfz", "not_found")
        if resp.status_code != 200:
            return ProviderResponse("kongfz", "http_error", error=f"HTTP {resp.status_code}")

        try:
            payload = resp.json()
        except Exception as exc:
            return ProviderResponse("kongfz", "http_error", error=f"Invalid JSON: {exc}")

        result = parse_kongfz_json(payload, isbn)
        if result is None:
            return ProviderResponse("kongfz", "not_found")
        return ProviderResponse("kongfz", "ok", result=result)
    except httpx.TimeoutException as exc:
        status: ProviderStatus = (
            "network_error" if isinstance(exc, httpx.ConnectTimeout) else "http_error"
        )
        return ProviderResponse("kongfz", status, error=str(exc))
    except Exception as exc:
        if _is_network_exception(exc):
            return ProviderResponse("kongfz", "network_error", error=str(exc))
        return ProviderResponse("kongfz", "http_error", error=str(exc))


async def hunt_kongfz_covers(
    query: str,
    isbn: str,
    title: str,
    client: httpx.AsyncClient,
    timeout: float,
) -> list[str]:
    """Fast cover-only query against Kongfz JSON API."""
    q = _collapse_ws(query)
    if not q:
        return []
    url = (
        "https://search.kongfz.com/pc-gw/search-web/client/pc/product/keyword/list"
        f"?keyword={quote(q)}&dataType=0&page=1"
    )
    try:
        resp = await client.get(
            url,
            headers={"User-Agent": _BROWSER_UA, "Referer": "https://search.kongfz.com/"},
            timeout=httpx.Timeout(timeout, connect=min(2.0, timeout)),
        )
        if resp.status_code != 200:
            return []
        res = parse_kongfz_json(resp.json(), isbn, expected_title=title)
        if res is None:
            return []
        return dedupe_cover_candidates([res.cover_url, *res.cover_candidates])
    except Exception:
        return []


# ------------------------------------------------------------------
# Provider 3: National Library of China Wenjin (find.nlc.cn)
# ------------------------------------------------------------------

def parse_nlc_search_html(
    html: str, requested_isbn: str
) -> tuple[LookupResult | None, tuple[str, str] | None]:
    """Parse NLC Wenjin `ajaxSearch` HTML; returns (partial_result, (doc_id, data_source))."""
    if not html:
        return None, None

    cnt_m = re.search(r'var\s+resultCount\s*=\s*"(\d+)"', html)
    if cnt_m and cnt_m.group(1) == "0":
        return None, None

    soup = BeautifulSoup(html, "html.parser")
    item = soup.select_one("div.article_item")
    if not item:
        return None, None

    title_a = item.select_one(".book_name a")
    title = _collapse_ws(title_a.get_text()) if title_a else ""
    if not title:
        return None, None

    doc_ref: tuple[str, str] | None = None
    onclick = str(title_a.get("onclick") or "") if title_a else ""
    m = re.search(
        r"makeDetailUrl\([^,]+,\s*'/search/showDocDetails\?',\s*'([^']+)',\s*'([^']+)'",
        onclick,
    )
    if m:
        doc_ref = (m.group(1), m.group(2))

    authors: list[str] = []
    pub_year = ""
    publisher = ""

    for div in item.select("div.book_type"):
        text = _collapse_ws(div.get_text(" "))
        if text.startswith("著者"):
            val = div.select_one("span.book_val")
            if val:
                a_list, _ = _split_people_roles(val.get_text())
                authors = a_list
        elif text.startswith("出版年份"):
            val = div.select_one("span.book_val")
            if val:
                pub_year = _clean_pub_year(val.get_text())
            she = div.select_one("span.book_she span.book_val")
            if she:
                publisher = _collapse_ws(she.get_text())

    partial = LookupResult(
        found=True,
        offline=False,
        source="nlc",
        isbn=requested_isbn,
        title=title,
        authors=authors,
        publisher=publisher,
        pub_year=pub_year,
    )
    return partial, doc_ref


def parse_nlc_detail_html(
    html: str, requested_isbn: str, fallback: LookupResult | None = None
) -> LookupResult | None:
    """Parse NLC Wenjin `showDocDetails` HTML into a rich ``LookupResult`` with CLC code."""
    if not html or len(html) < 200:
        return fallback

    soup = BeautifulSoup(html, "html.parser")

    fields: dict[str, str] = {}
    for div in soup.select("div.book_item"):
        label_el = div.select_one("span.book_val")
        val_el = div.select_one("span.book_type")
        if label_el and val_el:
            lbl = _collapse_ws(label_el.get_text()).rstrip(":：").strip()
            val = _collapse_ws(val_el.get_text(" "))
            if lbl and val:
                fields[lbl] = val
        else:
            txt = _collapse_ws(div.get_text(" "))
            if "：" in txt or ":" in txt:
                parts = re.split(r"[:：]", txt, maxsplit=1)
                lbl = parts[0].strip()
                val = parts[1].strip()
                if lbl and val and lbl not in fields:
                    fields[lbl] = val

    id_field = fields.get("标识号", "")
    if id_field:
        isbn_m = re.search(r"ISBN\s*[:：]?\s*([0-9Xx\s-]{10,20})", id_field, re.IGNORECASE)
        if isbn_m:
            found_isbn = normalize_isbn(isbn_m.group(1))
            if found_isbn and found_isbn != requested_isbn:
                return None

    title_el = soup.select_one(".book_name, h1, .title")
    title = _collapse_ws(title_el.get_text()) if title_el else ""
    if not title and fallback:
        title = fallback.title
    if not title:
        return fallback

    authors: list[str] = []
    translators: list[str] = []
    if fields.get("所有责任者"):
        authors, translators = _split_people_roles(fields["所有责任者"])
    if not authors and fields.get("责任者"):
        authors, extra_tr = _split_people_roles(fields["责任者"])
        if not translators:
            translators = extra_tr
    if not authors and fallback:
        authors = list(fallback.authors)

    subtitle = ""
    all_titles = fields.get("所有题名", "")
    if all_titles:
        sub_m = re.search(
            r"其他题名信息\s*[:：]\s*(.+?)(?:\s+并列正题名\s*[:：]|$)", all_titles
        )
        if sub_m:
            raw_sub = _collapse_ws(sub_m.group(1))
            zh_m = re.match(r"^([\u4e00-\u9fff0-9·—《》：，、？！（）\s]+?)\s+[A-Za-z]", raw_sub)
            subtitle = zh_m.group(1).strip() if zh_m else raw_sub

    publisher = _collapse_ws(fields.get("出版、发行者", "")) or (
        fallback.publisher if fallback else ""
    )
    pub_year = _clean_pub_year(fields.get("出版发行时间", "")) or (
        fallback.pub_year if fallback else ""
    )
    pages = _clean_pages(fields.get("载体形态", ""))

    clc_code = ""
    cls_field = fields.get("分类", "")
    if cls_field:
        clc_m = re.search(
            r"(?:中图分类|中图法分类)\s*[:：]\s*([A-Z][A-Z0-9./-]*)", cls_field, re.IGNORECASE
        )
        if clc_m:
            clc_code = clc_m.group(1).upper()

    category = ""
    kw_field = fields.get("关键词", "")
    if kw_field:
        first_kw = re.split(r"---|--|\s+", kw_field)[0].strip()
        if first_kw and len(first_kw) <= 20:
            category = first_kw
    if not category and clc_code:
        category = category_from_clc(clc_code)

    summary = ""
    for node in soup.find_all(["div", "p"]):
        cls = " ".join(node.get("class") or [])
        nid = str(node.get("id") or "")
        if any(k in (cls + " " + nid).lower() for k in ("abstract", "summary", "zhaiyao")):
            txt = _collapse_ws(node.get_text(" "))
            txt = re.sub(r"^摘要\s*", "", txt).strip()
            if len(txt) >= 15 and "未登录" not in txt and "馆藏信息" not in txt:
                summary = _clean_summary(txt)
                break
    if not summary:
        for el in soup.find_all(string=re.compile(r"^\s*摘要\s*$")):
            parent = el.parent
            if not parent:
                continue
            nxt = parent.find_next_sibling()
            if nxt:
                txt = _collapse_ws(nxt.get_text(" "))
                if len(txt) >= 15 and "未登录" not in txt and "位置 提供服务" not in txt:
                    summary = _clean_summary(txt)
                    break

    return LookupResult(
        found=True,
        offline=False,
        source="nlc",
        isbn=requested_isbn,
        title=title,
        subtitle=subtitle,
        authors=authors,
        translators=translators,
        publisher=publisher,
        pub_year=pub_year,
        pages=pages,
        price="",
        binding="",
        clc_code=clc_code,
        category=category,
        summary=summary,
        cover_url="",
        cover_candidates=[],
        error="",
    )


async def fetch_nlc(
    isbn: str, client: httpx.AsyncClient, timeout: float
) -> ProviderResponse:
    """Query National Library of China Wenjin (`find.nlc.cn`) using hyphenated ISBN."""
    isbn_hyph = hyphenate_isbn13(isbn)
    if not isbn_hyph:
        return ProviderResponse("nlc", "not_found")

    t_start = time.monotonic()
    search_url = "http://find.nlc.cn/search/ajaxSearch"
    payload = {
        "query": isbn_hyph,
        "secQuery": "",
        "actualQuery": isbn_hyph,
        "searchType": "2",
        "docType": "全部",
        "isGroup": "isGroup",
        "targetFieldLog": "全部字段",
        "orderBy": "RELATIVE",
        "pageNo": "1",
        "pageSize": "5",
        "mediaTypes": "01",
    }
    headers = {
        "User-Agent": _BROWSER_UA,
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "X-Requested-With": "XMLHttpRequest",
        "Referer": "http://find.nlc.cn/search/doSearch",
    }

    try:
        search_timeout = min(timeout, 2.5)
        resp = await client.post(
            search_url,
            data=payload,
            headers=headers,
            timeout=httpx.Timeout(search_timeout, connect=min(2.0, search_timeout)),
        )
        if resp.status_code != 200:
            return ProviderResponse("nlc", "http_error", error=f"HTTP {resp.status_code}")

        partial, doc_ref = parse_nlc_search_html(resp.text, isbn)
        if partial is None:
            return ProviderResponse("nlc", "not_found")

        remaining = timeout - (time.monotonic() - t_start)
        if doc_ref and remaining > 0.6:
            doc_id, data_source = doc_ref
            detail_url = (
                f"http://find.nlc.cn/search/showDocDetails"
                f"?docId={quote(doc_id)}&dataSource={quote(data_source)}&query={quote(isbn_hyph)}"
            )
            try:
                d_resp = await client.get(
                    detail_url,
                    headers={
                        "User-Agent": _BROWSER_UA,
                        "Referer": "http://find.nlc.cn/search/doSearch",
                    },
                    timeout=httpx.Timeout(remaining, connect=min(2.0, remaining)),
                )
                if d_resp.status_code == 200:
                    detailed = parse_nlc_detail_html(d_resp.text, isbn, fallback=partial)
                    if detailed is not None:
                        return ProviderResponse("nlc", "ok", result=detailed)
                    return ProviderResponse("nlc", "not_found")
            except Exception:
                pass

        return ProviderResponse("nlc", "ok", result=partial)
    except httpx.TimeoutException as exc:
        status: ProviderStatus = (
            "network_error" if isinstance(exc, httpx.ConnectTimeout) else "http_error"
        )
        return ProviderResponse("nlc", status, error=str(exc))
    except Exception as exc:
        if _is_network_exception(exc):
            return ProviderResponse("nlc", "network_error", error=str(exc))
        return ProviderResponse("nlc", "http_error", error=str(exc))


# ------------------------------------------------------------------
# Provider 4: Dangdang Search (Fast Chinese Backup + Covers)
# ------------------------------------------------------------------

def _clean_dangdang_title(raw_title: str, isbn: str) -> str:
    title = _collapse_ws(raw_title)
    if not title:
        return ""
    title = re.sub(r"^(?:【[^】]*】|\[[^\]]*\])\s*", "", title).strip()
    title = re.sub(rf"\s*{re.escape(isbn)}.*$", "", title)
    title = re.sub(
        r"\s*(?:新华书店.*|旗舰店.*|官方正版.*|正版图书.*|正版现货.*|当当自营.*|包邮.*|现货速发.*|多仓.*|团购.*)$",
        "",
        title,
    ).strip()
    if len(title) > 36:
        parts = [p.strip() for p in re.split(r"\s{1,}", title) if p.strip()]
        if parts:
            core = parts[0]
            if len(core) < 6 and len(parts) > 1:
                core = f"{core} {parts[1]}"
            title = core
    return title.strip(" -—·/|,，")


def parse_dangdang_html(
    html: str,
    requested_isbn: str,
    *,
    expected_title: str = "",
) -> LookupResult | None:
    """Parse Dangdang search results HTML and pick the cleanest single-book match."""
    if not html or len(html) < 200:
        return None

    soup = BeautifulSoup(html, "html.parser")
    items = soup.select("ul.bigimg > li")
    if not items:
        return None

    candidates: list[tuple[int, LookupResult]] = []
    exp_vol = _extract_volume_tag(expected_title)

    for li in items[:15]:
        title_a = li.select_one("p.name a")
        if not title_a:
            continue
        raw_title = _collapse_ws(
            str(title_a.get("title") or "") or title_a.get_text(" ")
        )
        if not raw_title:
            continue

        author_p = li.select_one("p.search_book_author")
        spans = author_p.select("span") if author_p else []
        raw_author = _collapse_ws(spans[0].get_text(" ")) if len(spans) >= 1 else ""
        raw_date = _collapse_ws(spans[1].get_text(" ")).lstrip("/").strip() if len(spans) >= 2 else ""
        raw_pub = _collapse_ws(spans[2].get_text(" ")).lstrip("/").strip() if len(spans) >= 3 else ""

        pre_price_el = li.select_one("span.search_pre_price")
        now_price_el = li.select_one("span.search_now_price")
        raw_pre = _collapse_ws(pre_price_el.get_text()) if pre_price_el else ""
        raw_now = _collapse_ws(now_price_el.get_text()) if now_price_el else ""
        price = _clean_price(raw_pre) or _clean_price(raw_now)

        score = 0
        if raw_author:
            score += 30
        if raw_pub:
            score += 30
        if raw_date:
            score += 20
        if raw_pre:
            score += 10
        if price in ("0.01", "0.00", "0"):
            score -= 80
        if any(w in raw_title for w in _BUNDLE_WORDS):
            score -= 65
        if "+" in raw_title:
            score -= 40
        if "二手" in raw_title and "二手" not in expected_title:
            score -= 45
        if "习题" in raw_title and "习题" not in expected_title:
            score -= 45

        found_isbns = set(_ISBN13_IN_TEXT_RE.findall(raw_title))
        if requested_isbn:
            other_isbns = found_isbns - {requested_isbn}
            if requested_isbn in found_isbns and not other_isbns:
                score += 45
            elif other_isbns:
                score -= 95

        cand_vol = _extract_volume_tag(raw_title)
        if exp_vol and cand_vol:
            score += 35 if exp_vol == cand_vol else -140
        if expected_title and _titles_overlap(expected_title, raw_title):
            score += 20

        img = li.select_one("a.pic img")
        cover_url = ""
        if img:
            for attr in ("data-original", "src"):
                src = normalize_cover_url(str(img.get(attr) or ""))
                if src:
                    cover_url = src
                    score += 15
                    break

        detail_p = li.select_one("p.detail")
        summary = _clean_summary(detail_p.get_text(" ")) if detail_p else ""
        if summary:
            score += 10

        if not raw_author and not raw_pub:
            continue

        authors, translators = _split_people_roles(raw_author)
        clean_title = _clean_dangdang_title(raw_title, requested_isbn)
        if not clean_title:
            continue

        cand = LookupResult(
            found=True,
            offline=False,
            source="dangdang",
            isbn=requested_isbn,
            title=clean_title,
            authors=authors,
            translators=translators,
            publisher=raw_pub,
            pub_year=_clean_pub_year(raw_date),
            price=price,
            summary=summary,
            cover_url=cover_url,
            cover_candidates=[cover_url] if cover_url else [],
        )
        candidates.append((score, cand))

    if not candidates:
        return None

    candidates.sort(key=lambda x: x[0], reverse=True)
    best_score, best_result = candidates[0]
    extra_covers = [best_result.cover_url] if best_result.cover_url else []
    for sc, c in candidates[1:5]:
        if sc >= best_score - 30 and c.cover_url and c.cover_url not in extra_covers:
            extra_covers.append(c.cover_url)
            if len(extra_covers) >= 3:
                break
    best_result.cover_candidates = extra_covers
    return best_result


async def fetch_dangdang(
    isbn: str,
    client: httpx.AsyncClient,
    timeout: float,
    *,
    expected_title: str = "",
) -> ProviderResponse:
    url = f"https://search.dangdang.com/?key={isbn}&act=input"
    headers = {
        "User-Agent": _BROWSER_UA,
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Referer": "https://search.dangdang.com/",
    }
    try:
        resp = await client.get(
            url,
            headers=headers,
            timeout=httpx.Timeout(timeout, connect=min(2.5, timeout)),
        )
        if resp.status_code == 404:
            return ProviderResponse("dangdang", "not_found")
        if resp.status_code != 200:
            return ProviderResponse("dangdang", "http_error", error=f"HTTP {resp.status_code}")

        html = resp.content.decode("gb18030", errors="replace")
        result = parse_dangdang_html(html, isbn, expected_title=expected_title)
        if result is None:
            return ProviderResponse("dangdang", "not_found")
        return ProviderResponse("dangdang", "ok", result=result)
    except httpx.TimeoutException as exc:
        status: ProviderStatus = (
            "network_error" if isinstance(exc, httpx.ConnectTimeout) else "http_error"
        )
        return ProviderResponse("dangdang", status, error=str(exc))
    except Exception as exc:
        if _is_network_exception(exc):
            return ProviderResponse("dangdang", "network_error", error=str(exc))
        return ProviderResponse("dangdang", "http_error", error=str(exc))


# ------------------------------------------------------------------
# Provider 5: Open Library (Official JSON International Fallback)
# ------------------------------------------------------------------

def parse_openlibrary_json(data: Any, requested_isbn: str) -> LookupResult | None:
    if not isinstance(data, dict):
        return None
    entry = data.get(f"ISBN:{requested_isbn}")
    if not isinstance(entry, dict):
        return None

    title = _collapse_ws(str(entry.get("title") or "")).lstrip(":： ").strip()
    if not title:
        return None

    subtitle = _collapse_ws(str(entry.get("subtitle") or ""))
    authors = _clean_people(
        [
            str(a.get("name") or "") if isinstance(a, dict) else str(a)
            for a in (entry.get("authors") or [])
        ]
    )
    publishers = entry.get("publishers") or []
    publisher = ""
    if publishers:
        first_pub = publishers[0]
        publisher = _collapse_ws(
            str(first_pub.get("name") or "") if isinstance(first_pub, dict) else str(first_pub)
        )

    pub_year = _clean_pub_year(str(entry.get("publish_date") or ""))
    pages = _clean_pages(str(entry.get("number_of_pages") or ""))

    category = ""
    subjects = entry.get("subjects") or []
    for subj in subjects:
        name = _collapse_ws(
            str(subj.get("name") or "") if isinstance(subj, dict) else str(subj)
        )
        if name and len(name) <= 30:
            category = name
            break

    cover_candidates: list[str] = []
    cover = entry.get("cover")
    if isinstance(cover, dict):
        for key in ("large", "medium", "small"):
            cand = normalize_cover_url(str(cover.get(key) or ""))
            if cand and cand not in cover_candidates:
                cover_candidates.append(cand)
    if requested_isbn:
        direct_ol = f"https://covers.openlibrary.org/b/isbn/{requested_isbn}-L.jpg?default=false"
        if direct_ol not in cover_candidates:
            cover_candidates.append(direct_ol)
    cover_url = cover_candidates[0] if cover_candidates else ""

    summary = ""
    excerpts = entry.get("excerpts") or []
    if excerpts and isinstance(excerpts[0], dict):
        summary = _clean_summary(str(excerpts[0].get("text") or ""))
    elif isinstance(entry.get("notes"), str):
        summary = _clean_summary(entry["notes"])

    return LookupResult(
        found=True,
        offline=False,
        source="openlibrary",
        isbn=requested_isbn,
        title=title,
        subtitle=subtitle,
        authors=authors,
        publisher=publisher,
        pub_year=pub_year,
        pages=pages,
        category=category,
        summary=summary,
        cover_url=cover_url,
        cover_candidates=cover_candidates,
    )


async def fetch_openlibrary(
    isbn: str, client: httpx.AsyncClient, timeout: float
) -> ProviderResponse:
    url = f"https://openlibrary.org/api/books?bibkeys=ISBN:{isbn}&format=json&jscmd=data"
    try:
        resp = await client.get(
            url,
            headers={"User-Agent": _BROWSER_UA, "Accept": "application/json"},
            timeout=httpx.Timeout(timeout, connect=min(2.5, timeout)),
        )
        if resp.status_code == 404:
            return ProviderResponse("openlibrary", "not_found")
        if resp.status_code != 200:
            return ProviderResponse("openlibrary", "http_error", error=f"HTTP {resp.status_code}")

        try:
            payload = resp.json()
        except Exception as exc:
            return ProviderResponse("openlibrary", "http_error", error=f"Invalid JSON: {exc}")

        result = parse_openlibrary_json(payload, isbn)
        if result is None:
            return ProviderResponse("openlibrary", "not_found")
        return ProviderResponse("openlibrary", "ok", result=result)
    except httpx.TimeoutException as exc:
        status: ProviderStatus = (
            "network_error" if isinstance(exc, httpx.ConnectTimeout) else "http_error"
        )
        return ProviderResponse("openlibrary", status, error=str(exc))
    except Exception as exc:
        if _is_network_exception(exc):
            return ProviderResponse("openlibrary", "network_error", error=str(exc))
        return ProviderResponse("openlibrary", "http_error", error=str(exc))


# ------------------------------------------------------------------
# Provider 6: Google Books (Last-Resort International Fallback)
# ------------------------------------------------------------------

def parse_google_books_json(data: Any, requested_isbn: str) -> LookupResult | None:
    if not isinstance(data, dict):
        return None
    items = data.get("items")
    if not isinstance(items, list) or not items:
        return None

    chosen: dict[str, Any] | None = None
    for item in items:
        if not isinstance(item, dict):
            continue
        vi = item.get("volumeInfo")
        if not isinstance(vi, dict):
            continue
        ids = vi.get("industryIdentifiers") or []
        matched = any(
            normalize_isbn(str(x.get("identifier") or "")) == requested_isbn
            for x in ids
            if isinstance(x, dict)
        )
        if matched:
            chosen = vi
            break
    if chosen is None:
        first_vi = items[0].get("volumeInfo") if isinstance(items[0], dict) else None
        if isinstance(first_vi, dict):
            chosen = first_vi
    if not chosen:
        return None

    title = _collapse_ws(str(chosen.get("title") or ""))
    if not title:
        return None

    cover_candidates: list[str] = []
    img_links = chosen.get("imageLinks")
    if isinstance(img_links, dict):
        for k in ("large", "medium", "thumbnail", "smallThumbnail"):
            cand = str(img_links.get(k) or "").strip()
            if cand.startswith("http://"):
                cand = "https://" + cand[7:]
            norm = normalize_cover_url(cand)
            if norm and norm not in cover_candidates:
                cover_candidates.append(norm)
    cover_url = cover_candidates[0] if cover_candidates else ""

    categories = chosen.get("categories") or []
    category = _collapse_ws(str(categories[0])) if categories else ""

    return LookupResult(
        found=True,
        offline=False,
        source="google_books",
        isbn=requested_isbn,
        title=title,
        subtitle=_collapse_ws(str(chosen.get("subtitle") or "")),
        authors=_clean_people([str(a) for a in (chosen.get("authors") or [])]),
        publisher=_collapse_ws(str(chosen.get("publisher") or "")),
        pub_year=_clean_pub_year(str(chosen.get("publishedDate") or "")),
        pages=_clean_pages(str(chosen.get("pageCount") or "")),
        category=category,
        summary=_clean_summary(str(chosen.get("description") or "")),
        cover_url=cover_url,
        cover_candidates=cover_candidates,
    )


async def fetch_google_books(
    isbn: str, client: httpx.AsyncClient, timeout: float
) -> ProviderResponse:
    url = f"https://www.googleapis.com/books/v1/volumes?q=isbn:{isbn}"
    try:
        resp = await client.get(
            url,
            headers={"User-Agent": _BROWSER_UA, "Accept": "application/json"},
            timeout=httpx.Timeout(timeout, connect=min(2.5, timeout)),
        )
        if resp.status_code == 404:
            return ProviderResponse("google_books", "not_found")
        if resp.status_code != 200:
            return ProviderResponse("google_books", "http_error", error=f"HTTP {resp.status_code}")

        try:
            payload = resp.json()
        except Exception as exc:
            return ProviderResponse("google_books", "http_error", error=f"Invalid JSON: {exc}")

        result = parse_google_books_json(payload, isbn)
        if result is None:
            return ProviderResponse("google_books", "not_found")
        return ProviderResponse("google_books", "ok", result=result)
    except httpx.TimeoutException as exc:
        status: ProviderStatus = (
            "network_error" if isinstance(exc, httpx.ConnectTimeout) else "http_error"
        )
        return ProviderResponse("google_books", status, error=str(exc))
    except Exception as exc:
        if _is_network_exception(exc):
            return ProviderResponse("google_books", "network_error", error=str(exc))
        return ProviderResponse("google_books", "http_error", error=str(exc))


# ------------------------------------------------------------------
# Provider 7: Custom User-Configured ISBN API
# ------------------------------------------------------------------

def _pick_first(obj: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for k in keys:
        val = obj.get(k)
        if val is not None and val != "" and val != []:
            return val
    return None


def _coerce_people_list(val: Any) -> list[str]:
    if not val:
        return []
    if isinstance(val, list):
        out: list[str] = []
        for item in val:
            if isinstance(item, dict):
                out.append(str(item.get("name") or ""))
            else:
                out.append(str(item))
        return _clean_people(out)
    if isinstance(val, str):
        return _clean_people(re.split(r"[,，、;；/]", val))
    return []


def parse_custom_api_json(data: Any, requested_isbn: str) -> LookupResult | None:
    """Parse flexible JSON schemas from user-configured ISBN APIs."""
    if not isinstance(data, dict):
        return None

    record: dict[str, Any] = data
    for wrapper_key in ("data", "result", "book", "showapi_res_body"):
        inner = record.get(wrapper_key)
        if isinstance(inner, dict) and inner:
            if isinstance(inner.get("data"), dict) and inner["data"]:
                record = inner["data"]
            else:
                record = inner
            break
        if isinstance(inner, list) and inner and isinstance(inner[0], dict):
            record = inner[0]
            break

    if isinstance(record.get("items"), list) and record["items"]:
        first = record["items"][0]
        if isinstance(first, dict) and isinstance(first.get("volumeInfo"), dict):
            return parse_google_books_json(record, requested_isbn)

    title_val = _pick_first(
        record, ("title", "bookName", "book_name", "name", "Title")
    )
    title = _collapse_ws(str(title_val or ""))
    if not title:
        return None

    subtitle = _collapse_ws(
        str(_pick_first(record, ("subtitle", "subTitle", "sub_title")) or "")
    )
    authors = _coerce_people_list(
        _pick_first(record, ("authors", "author", "writer", "Authors"))
    )
    translators = _coerce_people_list(
        _pick_first(record, ("translators", "translator", "Translators"))
    )
    publisher = _collapse_ws(
        str(_pick_first(record, ("publisher", "press", "publishing", "Publisher")) or "")
    )
    pub_year = _clean_pub_year(
        str(
            _pick_first(
                record,
                ("pub_year", "pubdate", "pubDate", "publishDate", "published", "year"),
            )
            or ""
        )
    )
    pages = _clean_pages(
        str(_pick_first(record, ("pages", "page", "pageCount", "page_count")) or "")
    )
    price = _clean_price(
        str(_pick_first(record, ("price", "pricing", "listPrice")) or "")
    )
    binding = _collapse_ws(
        str(_pick_first(record, ("binding", "format", "edition")) or "")
    )
    clc_code = _collapse_ws(
        str(_pick_first(record, ("clc_code", "clc", "clcCode", "classNo")) or "")
    ).upper()

    cat_raw = _pick_first(record, ("category", "genre", "subject", "categories"))
    if isinstance(cat_raw, list):
        category = _collapse_ws(str(cat_raw[0])) if cat_raw else ""
    else:
        category = _collapse_ws(str(cat_raw or ""))
    if not category and clc_code:
        category = category_from_clc(clc_code)

    summary = _clean_summary(
        str(
            _pick_first(
                record, ("summary", "description", "gist", "abstract", "intro")
            )
            or ""
        )
    )

    cover_raw = _pick_first(
        record, ("cover_url", "cover", "img", "image", "pic", "photoUrl", "thumbnail")
    )
    cover_url = normalize_cover_url(str(cover_raw or ""))
    cover_candidates = [cover_url] if cover_url else []

    return LookupResult(
        found=True,
        offline=False,
        source="custom_api",
        isbn=requested_isbn,
        title=title,
        subtitle=subtitle,
        authors=authors,
        translators=translators,
        publisher=publisher,
        pub_year=pub_year,
        pages=pages,
        price=price,
        binding=binding,
        clc_code=clc_code,
        category=category,
        summary=summary,
        cover_url=cover_url,
        cover_candidates=cover_candidates,
    )


def build_custom_api_request(
    url_template: str, isbn: str, api_key: str
) -> tuple[str, dict[str, str]]:
    """Build URL and headers for a user-configured custom ISBN API."""
    url = url_template.strip()
    headers = {"User-Agent": _BROWSER_UA, "Accept": "application/json"}

    has_isbn_placeholder = "{isbn}" in url
    has_key_placeholder = "{key}" in url

    if has_isbn_placeholder:
        url = url.replace("{isbn}", quote(isbn, safe=""))
    else:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}{urlencode({'isbn': isbn})}"

    key = (api_key or "").strip()
    if has_key_placeholder:
        url = url.replace("{key}", quote(key, safe=""))
    elif key:
        headers["Authorization"] = f"Bearer {key}"
        headers["X-API-Key"] = key

    return url, headers


async def fetch_custom_api(
    isbn: str,
    url_template: str,
    api_key: str,
    client: httpx.AsyncClient,
    timeout: float,
) -> ProviderResponse:
    template = (url_template or "").strip()
    if not template or not template.startswith(("http://", "https://")):
        return ProviderResponse("custom_api", "http_error", error="Invalid custom API URL")

    url, headers = build_custom_api_request(template, isbn, api_key)
    try:
        resp = await client.get(
            url,
            headers=headers,
            timeout=httpx.Timeout(timeout, connect=min(2.5, timeout)),
        )
        if resp.status_code == 404:
            return ProviderResponse("custom_api", "not_found")
        if resp.status_code != 200:
            return ProviderResponse("custom_api", "http_error", error=f"HTTP {resp.status_code}")

        try:
            payload = resp.json()
        except Exception as exc:
            return ProviderResponse("custom_api", "http_error", error=f"Invalid JSON: {exc}")

        result = parse_custom_api_json(payload, isbn)
        if result is None:
            return ProviderResponse("custom_api", "not_found")
        return ProviderResponse("custom_api", "ok", result=result)
    except httpx.TimeoutException as exc:
        status: ProviderStatus = (
            "network_error" if isinstance(exc, httpx.ConnectTimeout) else "http_error"
        )
        return ProviderResponse("custom_api", status, error=str(exc))
    except Exception as exc:
        if _is_network_exception(exc):
            return ProviderResponse("custom_api", "network_error", error=str(exc))
        return ProviderResponse("custom_api", "http_error", error=str(exc))
