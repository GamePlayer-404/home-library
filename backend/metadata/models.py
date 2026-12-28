"""Pure-books metadata models and Chinese Library Classification (CLC) mapping."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

# Standard 22-class Chinese Library Classification (中图法基本大类)
CLC_TOP_LEVEL_CATEGORIES: dict[str, str] = {
    "A": "马克思主义、列宁主义、毛泽东思想、邓小平理论",
    "B": "哲学、宗教",
    "C": "社会科学总论",
    "D": "政治、法律",
    "E": "军事",
    "F": "经济",
    "G": "文化、科学、教育、体育",
    "H": "语言、文字",
    "I": "文学",
    "J": "艺术",
    "K": "历史、地理",
    "N": "自然科学总论",
    "O": "数理科学和化学",
    "P": "天文学、地球科学",
    "Q": "生物科学",
    "R": "医药、卫生",
    "S": "农业科学",
    "T": "工业技术",
    "U": "交通运输",
    "V": "航空、航天",
    "X": "环境科学、安全科学",
    "Z": "综合性图书",
}


def category_from_clc(clc_code: str) -> str:
    """Derive a concise Chinese category name from a CLC code (e.g. ``I247.5`` -> ``文学``)."""
    code = (clc_code or "").strip().upper()
    if not code:
        return ""
    if code.startswith("TP"):
        return "计算机与自动化"
    if code.startswith("TN"):
        return "电子与通信技术"
    if code.startswith("TU"):
        return "建筑科学"
    return CLC_TOP_LEVEL_CATEGORIES.get(code[0], "")


@dataclass
class LookupResult:
    """Normalized bibliographic lookup result returned by ``lookup_isbn``."""

    found: bool = False
    offline: bool = False
    source: str = ""
    isbn: str = ""
    title: str = ""
    subtitle: str = ""
    authors: list[str] = field(default_factory=list)
    translators: list[str] = field(default_factory=list)
    publisher: str = ""
    pub_year: str = ""
    pages: str = ""
    price: str = ""
    binding: str = ""
    clc_code: str = ""
    category: str = ""
    summary: str = ""
    cover_url: str = ""
    cover_candidates: list[str] = field(default_factory=list)
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def is_complete_enough(self) -> bool:
        """Return True if core fields (title + author/publisher + cover) are present."""
        return bool(
            self.found
            and self.title
            and (self.authors or self.publisher)
            and (self.cover_url or self.cover_candidates)
        )
