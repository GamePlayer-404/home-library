"""ISBN-10 / ISBN-13 validation, normalization, and Chinese hyphenation helpers."""

from __future__ import annotations

import re

# Full-width digit / letter translation table for Chinese IME & barcode scanners
_FULLWIDTH_TRANS = str.maketrans(
    "０１２３４５６７８９Ｘｘ－—–－＿　",
    "0123456789Xx----- ",
)

_ISBN_PREFIX_RE = re.compile(r"^\s*(?:isbn(?:-?1[03])?\s*[:：]?\s*)", re.IGNORECASE)


def isbn13_check_digit(first12: str) -> str:
    """Compute the EAN-13 / ISBN-13 check digit for a 12-digit string."""
    total = sum(int(ch) * (1 if idx % 2 == 0 else 3) for idx, ch in enumerate(first12))
    return str((10 - (total % 10)) % 10)


def _is_valid_isbn13(digits: str) -> bool:
    if len(digits) != 13 or not digits.isdigit():
        return False
    # 9790 is reserved outside standard books; only standard bookland 978 / 9791-9799 are ISBNs
    if digits.startswith("9790"):
        return False
    if not (digits.startswith("978") or digits.startswith("979")):
        return False
    return isbn13_check_digit(digits[:12]) == digits[12]


def _is_valid_isbn10(code: str) -> bool:
    if len(code) != 10 or not code[:9].isdigit():
        return False
    last = code[9]
    if last not in "0123456789X":
        return False
    total = sum((10 - idx) * int(ch) for idx, ch in enumerate(code[:9]))
    total += 10 if last == "X" else int(last)
    return total % 11 == 0


def isbn10_to_isbn13(isbn10: str) -> str | None:
    """Convert a valid 10-character ISBN to canonical 13-digit ISBN-13."""
    clean = isbn10.strip().upper()
    if not _is_valid_isbn10(clean):
        return None
    body12 = "978" + clean[:9]
    return body12 + isbn13_check_digit(body12)


def normalize_isbn(raw: str | None) -> str | None:
    """Validate and normalize any ISBN-10 or ISBN-13 string into canonical 13 digits.

    Handles spaces, hyphens, full-width characters, ``ISBN:`` prefixes,
    and 15/18-digit barcode strings (EAN-13 + 2/5-digit add-on).
    Returns ``None`` if invalid.
    """
    if not raw or not isinstance(raw, str):
        return None

    text = raw.translate(_FULLWIDTH_TRANS).strip()
    text = _ISBN_PREFIX_RE.sub("", text)
    compact = re.sub(r"[^0-9Xx]", "", text).upper()

    if len(compact) == 13:
        return compact if _is_valid_isbn13(compact) else None

    if len(compact) == 10:
        return isbn10_to_isbn13(compact)

    # Some barcode scanners append a 2-digit or 5-digit price/issue add-on to EAN-13
    if len(compact) in (15, 18) and compact[:13].isdigit():
        head13 = compact[:13]
        if _is_valid_isbn13(head13):
            return head13

    return None


def is_chinese_isbn(isbn13: str) -> bool:
    """Return True if the normalized ISBN-13 belongs to Mainland China (978-7)."""
    return bool(isbn13) and len(isbn13) == 13 and isbn13.startswith("9787")


def hyphenate_isbn13(isbn13: str) -> str:
    """Insert official ISBN-13 hyphens (needed by National Library of China Wenjin search).

    Uses the official China (group 7) publisher-prefix length ranges from ISBN Agency:
      - 00..09      -> 2-digit publisher code
      - 100..499    -> 3-digit publisher code
      - 5000..7999  -> 4-digit publisher code
      - 80000..89999 -> 5-digit publisher code
      - 900000..999999 -> 6-digit publisher code
    """
    norm = normalize_isbn(isbn13)
    if not norm:
        return ""

    prefix = norm[:3]
    check = norm[12]

    if prefix == "978" and norm[3] == "7":
        rest = norm[4:12]  # 8 digits = publisher + title
        d1 = int(rest[0])
        if d1 == 0:
            pub_len = 2
        elif 1 <= d1 <= 4:
            pub_len = 3
        elif 5 <= d1 <= 7:
            pub_len = 4
        elif d1 == 8:
            pub_len = 5
        else:
            pub_len = 6
        return f"978-7-{rest[:pub_len]}-{rest[pub_len:]}-{check}"

    return norm
