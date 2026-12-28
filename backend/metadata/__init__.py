"""Chinese-first bibliographic ISBN metadata & in-RAM WebP cover engine."""

from .cover import fetch_and_optimize_cover, fetch_best_cover, optimize_cover_bytes
from .isbn import hyphenate_isbn13, is_chinese_isbn, normalize_isbn
from .models import LookupResult, category_from_clc
from .resolver import lookup_isbn, merge_lookup_results

__all__ = [
    "LookupResult",
    "category_from_clc",
    "normalize_isbn",
    "hyphenate_isbn13",
    "is_chinese_isbn",
    "lookup_isbn",
    "merge_lookup_results",
    "fetch_and_optimize_cover",
    "fetch_best_cover",
    "optimize_cover_bytes",
]
