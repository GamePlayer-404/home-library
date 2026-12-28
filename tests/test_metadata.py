"""Unit and mocked tests for pure-books `backend.metadata` (ISBN, parsers, merging, WebP covers)."""

from __future__ import annotations

import asyncio
import io
import os
import tempfile
import time
from pathlib import Path

import httpx
import pytest
from PIL import Image

from backend.metadata import (
    LookupResult,
    category_from_clc,
    fetch_and_optimize_cover,
    fetch_best_cover,
    hyphenate_isbn13,
    is_chinese_isbn,
    lookup_isbn,
    merge_lookup_results,
    normalize_isbn,
    optimize_cover_bytes,
)
from backend.metadata.cover import (
    cover_source_priority,
    expand_cover_url_variants,
    is_valid_cover_url,
    normalize_cover_url,
)
from backend.metadata.providers import (
    build_custom_api_request,
    parse_custom_api_json,
    parse_dangdang_html,
    parse_douban_html,
    parse_google_books_json,
    parse_kongfz_json,
    parse_nlc_detail_html,
    parse_nlc_search_html,
    parse_openlibrary_json,
)


def _make_image_bytes(
    size: tuple[int, int],
    mode: str = "RGB",
    fmt: str = "JPEG",
    solid_color: tuple[int, ...] | None = None,
) -> bytes:
    if solid_color is not None:
        img = Image.new(mode, size, solid_color)
    else:
        img = Image.new(mode, size)
        px = img.load()
        w, h = size
        for y in range(h):
            for x in range(w):
                r = (x * 255) // max(1, w - 1)
                g = (y * 255) // max(1, h - 1)
                b = ((x + y) * 127) // max(1, w + h - 2)
                if mode == "RGBA":
                    px[x, y] = (r, g, b, 200 if (x + y) % 2 == 0 else 255)
                elif mode == "CMYK":
                    px[x, y] = (r, g, b, 10)
                else:
                    px[x, y] = (r, g, b)
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


SAMPLE_DOUBAN_HTML = """<!DOCTYPE html>
<html lang="zh-cmn-Hans">
<head><title>人类简史 (豆瓣)</title>
<script type="application/ld+json">
{"@context":"http://schema.org","@type":"Book","name":"人类简史",
 "author":[{"@type":"Person","name":"[以色列] 尤瓦尔·赫拉利"}],
 "isbn":"9787508647357"}
</script>
</head>
<body>
<h1><span property="v:itemreviewed">人类简史</span></h1>
<div id="mainpic">
  <a class="nbg" href="https://img9.doubanio.com/view/subject/l/public/s27814883.jpg">
    <img src="https://img9.doubanio.com/view/subject/s/public/s27814883.jpg" />
  </a>
</div>
<div id="info">
  <span><span class="pl"> 作者</span>: <a href="/author/1">[以色列] 尤瓦尔·赫拉利</a></span><br/>
  <span><span class="pl"> 译者</span>: <a href="/author/2">林俊宏</a></span><br/>
  <span class="pl">出版社:</span> <a href="/press/1">中信出版社</a><br/>
  <span class="pl">出版时间:</span> 2014-11<br/>
  <span class="pl">页数:</span> 440<br/>
  <span class="pl">定价:</span> 68.00元<br/>
  <span class="pl">装帧:</span> 平装<br/>
  <span class="pl">ISBN:</span> 9787508647357<br/>
</div>
<div id="link-report">
  <span class="short"><div class="intro"><p>简短摘要(展开全部)</p></div></span>
  <span class="all hidden"><div class="intro">
    <p>十万年前，地球上至少有六种不同的人。</p>
    <p>--------------------------------</p>
    <p>但今日，世界舞台为什么只剩下了我们自己？</p>
  </div></span>
</div>
</body></html>
"""

SAMPLE_NLC_SEARCH_HTML = """
<script>var resultCount = "1";</script>
<div class="article_item">
  <div class="book_name">
    <a onclick="makeDetailUrl(this, '/search/showDocDetails?', '8065123595970879497', 'ucs01', '978-7-5086-4735-7');">
      人类简史
    </a>
  </div>
  <div class="book_type">著者：<span class="book_val">尤瓦尔·赫拉利</span></div>
  <div class="book_type">出版年份：<span class="book_val">2014</span>
    <span class="book_she">出版社<span class="book_val">中信出版社</span></span>
  </div>
</div>
"""

SAMPLE_NLC_DETAIL_HTML = """<!DOCTYPE html>
<html><body>
<div class="book_name">人类简史</div>
<div class="book_item"><span class="book_val">所有责任者 ：</span><span class="book_type">(以)尤瓦尔·赫拉利著&nbsp;&nbsp;林俊宏译</span></div>
<div class="book_item"><span class="book_val">所有题名 ：</span><span class="book_type">其他题名信息 : 从动物到上帝 a brief history of humankind 并列正题名 : Sapiens</span></div>
<div class="book_item"><span class="book_val">标识号 ：</span><span class="book_type">ISBN : 978-7-5086-4735-7</span></div>
<div class="book_item"><span class="book_val">出版、发行者 ：</span><span class="book_type">中信出版社</span></div>
<div class="book_item"><span class="book_val">出版发行时间 ：</span><span class="book_type">2014</span></div>
<div class="book_item"><span class="book_val">关键词 ：</span><span class="book_type">社会发展史---通俗读物</span></div>
<div class="book_item"><span class="book_val">分类 ：</span><span class="book_type">中图分类 : K02-49</span></div>
<div class="book_item"><span class="book_val">载体形态 ：</span><span class="book_type">430页</span></div>
<div class="abstract">这是一部从十万年前有生命迹象开始到21世纪资本、科技交织的人类发展史。</div>
</body></html>
"""

SAMPLE_DANGDANG_HTML = """<!DOCTYPE html>
<html><body>
<ul class="bigimg">
  <li class="line1">
    <a class="pic"><img src="//img3m7.ddimg.cn/spam.jpg" /></a>
    <p class="name"><a title="【全套4册】百年孤独+老人与海 正版图书">全套</a></p>
    <p class="search_book_author"><span></span><span></span><span></span></p>
    <span class="search_now_price">&yen;0.01</span>
  </li>
  <li class="line2">
    <a class="pic"><img data-original="//img3m1.ddimg.cn/38/6/12345871961-1_b.jpg" src="images/model/guan/url_none.png" /></a>
    <p class="name"><a title="【正版】人类简史 中信出版社 新华书店旗舰店官网 9787508647357">人类简史</a></p>
    <p class="search_book_author">
      <span>[以色列] 尤瓦尔·赫拉利 著； 林俊宏 译</span>
      <span>/2014-11-01</span>
      <span>/ 中信出版社</span>
    </p>
    <span class="search_pre_price">&yen;68.00</span>
    <span class="search_now_price">&yen;39.80</span>
    <p class="detail">《人类简史：从动物到上帝》是以色列历史学家的重磅作品。</p>
  </li>
</ul>
</body></html>
"""

SAMPLE_KONGFZ_JSON = {
    "status": 1,
    "data": {
        "totalFound": 120,
        "itemResponse": {
            "list": [
                {
                    "isbn": "9787040599008",
                    "title": "【全套3册】马克思主义基本原理+毛概 合售",
                    "author": "本书编写组",
                    "press": "高等教育出版社",
                    "pubDateText": "2023",
                    "imgBigUrl": "https://www0.kfzimg.com/bundle_n.jpg",
                },
                {
                    "isbn": "9787040599008",
                    "title": "马克思主义基本原理 2023版",
                    "author": "本书编写组 编",
                    "press": "高等教育出版社",
                    "pubDateText": "2023",
                    "imgBigUrl": "https://www0.kfzimg.com/single1_n.jpg",
                    "imgUrl": "https://www0.kfzimg.com/single1_s.jpg",
                },
                {
                    "isbn": "9787040599008",
                    "title": "马克思主义基本原理(2023年版)",
                    "author": "本书编写组",
                    "press": "高等教育出版社",
                    "pubDateText": "2023",
                    "imgBigUrl": "https://www0.kfzimg.com/single2_n.jpg",
                },
            ]
        },
    },
}


class TestNormalizeIsbn:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("9787536692930", "9787536692930"),
            ("978-7-5366-9293-0", "9787536692930"),
            ("978 7 5086 4735 7", "9787508647357"),
            ("ISBN 978-7-02-000220-7", "9787020002207"),
            ("ISBN-13：９７８－７－５４４２－９１１７－０", "9787544291170"),
            ("9780134685991 55499", "9780134685991"),
            ("978013468599155499", "9780134685991"),
            ("7-5366-9293-5", "9787536692930"),
            ("0-13-468599-7", "9780134685991"),
            ("0-306-40615-2", "9780306406157"),
            ("0-8044-2957-X", "9780804429573"),
            ("080442957x", "9780804429573"),
            ("ISBN-10: 0-8044-2957-X", "9780804429573"),
        ],
    )
    def test_valid_inputs(self, raw: str, expected: str):
        assert normalize_isbn(raw) == expected

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "   ",
            "abc-def-ghi",
            "9787536692931",
            "7-5366-9293-4",
            "0-8044-2957-9",
            "978753669293",
            "97875366929301",
            "1234567890128",
            "9790260000438",
            "978753669293X",
        ],
    )
    def test_invalid_inputs(self, raw: str):
        assert normalize_isbn(raw) is None

    def test_non_string_input(self):
        assert normalize_isbn(None) is None

    def test_hyphenation_and_chinese_detection(self):
        assert hyphenate_isbn13("9787040599008") == "978-7-04-059900-8"
        assert hyphenate_isbn13("9787020002207") == "978-7-02-000220-7"
        assert hyphenate_isbn13("9787115546081") == "978-7-115-54608-1"
        assert hyphenate_isbn13("9787536692930") == "978-7-5366-9293-0"
        assert is_chinese_isbn("9787536692930") is True
        assert is_chinese_isbn("9780134685991") is False

    def test_clc_category_mapping(self):
        assert category_from_clc("TP312") == "计算机与自动化"
        assert category_from_clc("I247.55") == "文学"
        assert category_from_clc("K02-49") == "历史、地理"
        assert category_from_clc("") == ""


class TestOfflineAndNetworkDetection:
    def test_offline_mode_makes_zero_network_calls(self):
        called = False

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal called
            called = True
            raise AssertionError("Should never touch network in offline_mode=True")

        async def _run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await lookup_isbn("978-7-5366-9293-0", offline_mode=True, client=client)

        res = asyncio.run(_run())
        assert called is False
        assert res.found is False
        assert res.offline is True
        assert res.isbn == "9787536692930"

    def test_fast_offline_short_circuit_on_connect_error(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("DNS lookup failed", request=request)

        async def _run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                t0 = time.monotonic()
                res = await lookup_isbn("9787536692930", timeout=5.0, client=client)
                return res, time.monotonic() - t0

        res, elapsed = asyncio.run(_run())
        assert res.found is False
        assert res.offline is True
        assert elapsed < 2.0

    def test_online_404_is_not_marked_offline(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, request=request)

        async def _run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await lookup_isbn("9787536692930", timeout=4.0, client=client)

        res = asyncio.run(_run())
        assert res.found is False
        assert res.offline is False


class TestParsersAndMerging:
    def test_parse_douban_html_rewrites_img9_and_expands_candidates(self):
        res = parse_douban_html(SAMPLE_DOUBAN_HTML, "9787508647357")
        assert res is not None
        assert res.title == "人类简史"
        assert res.authors == ["[以色列] 尤瓦尔·赫拉利"]
        assert res.translators == ["林俊宏"]
        assert res.publisher == "中信出版社"
        assert res.cover_url == "https://img3.doubanio.com/view/subject/l/public/s27814883.jpg"
        assert "https://img2.doubanio.com/view/subject/l/public/s27814883.jpg" in res.cover_candidates

    def test_parse_kongfz_nlc_dangdang_and_volume_guard(self):
        kfz = parse_kongfz_json(SAMPLE_KONGFZ_JSON, "9787040599008")
        assert kfz is not None
        assert "全套" not in kfz.title
        assert kfz.cover_url == "https://www0.kfzimg.com/single1_n.jpg"

        partial, doc_ref = parse_nlc_search_html(SAMPLE_NLC_SEARCH_HTML, "9787508647357")
        assert partial is not None and doc_ref == ("8065123595970879497", "ucs01")
        detailed = parse_nlc_detail_html(SAMPLE_NLC_DETAIL_HTML, "9787508647357", fallback=partial)
        assert detailed is not None and detailed.clc_code == "K02-49"

        dd = parse_dangdang_html(SAMPLE_DANGDANG_HTML, "9787508647357")
        assert dd is not None and dd.price == "68.00"

        vol_html = """<html><body><ul class="bigimg">
          <li><a class="pic"><img data-original="//img3m1.ddimg.cn/wrong.jpg" /></a>
              <p class="name"><a title="高等数学第八版下册 9787040588682/9787040589818">下册</a></p>
              <p class="search_book_author"><span>同济</span><span>/2023</span><span>/高教社</span></p></li>
          <li><a class="pic"><img data-original="//img3m4.ddimg.cn/right.jpg" /></a>
              <p class="name"><a title="高等数学 第八版 上册 9787040589818">上册</a></p>
              <p class="search_book_author"><span>同济</span><span>/2023</span><span>/高教社</span></p></li>
        </ul></body></html>"""
        vol_res = parse_dangdang_html(vol_html, "9787040589818", expected_title="高等数学 第八版 上册")
        assert vol_res is not None and vol_res.cover_url == "https://img3m4.ddimg.cn/right.jpg"

    def test_parse_openlibrary_google_and_custom_api(self):
        ol = parse_openlibrary_json(
            {
                "ISBN:9780134685991": {
                    "title": "Effective Java",
                    "authors": [{"name": "Joshua Bloch"}],
                    "publishers": [{"name": "Addison-Wesley"}],
                    "publish_date": "2018",
                    "number_of_pages": 412,
                    "cover": {"large": "https://covers.openlibrary.org/b/id/12420356-L.jpg"},
                }
            },
            "9780134685991",
        )
        assert ol is not None and ol.title == "Effective Java" and ol.pages == "412"

        gb = parse_google_books_json(
            {
                "items": [
                    {
                        "volumeInfo": {
                            "title": "Effective Java",
                            "authors": ["Joshua Bloch"],
                            "publishedDate": "2017-12-27",
                            "imageLinks": {"thumbnail": "http://books.google.com/thumb.jpg"},
                            "industryIdentifiers": [{"type": "ISBN_13", "identifier": "9780134685991"}],
                        }
                    }
                ]
            },
            "9780134685991",
        )
        assert gb is not None and gb.cover_url == "https://books.google.com/thumb.jpg"

        url, headers = build_custom_api_request("https://api.example.test/lookup", "9787536692930", "tok")
        assert url == "https://api.example.test/lookup?isbn=9787536692930"
        assert headers["Authorization"] == "Bearer tok"

        custom = parse_custom_api_json(
            {"data": {"bookName": "三体", "author": "刘慈欣", "clc": "I247.55"}},
            "9787536692930",
        )
        assert custom is not None and custom.title == "三体" and custom.category == "文学"

    def test_merge_lookup_results_combines_douban_and_nlc(self):
        db = LookupResult(
            found=True,
            source="douban",
            isbn="9787508647357",
            title="人类简史",
            price="68.00",
            cover_url="https://img9.doubanio.com/view/subject/l/public/s27814883.jpg",
        )
        nlc = LookupResult(
            found=True,
            source="nlc",
            isbn="9787508647357",
            title="人类简史(NLC)",
            clc_code="K02-49",
            subtitle="从动物到上帝",
        )
        merged = merge_lookup_results([db, nlc])
        assert merged.title == "人类简史"
        assert merged.clc_code == "K02-49"
        assert merged.subtitle == "从动物到上帝"
        assert merged.cover_url == "https://img3.doubanio.com/view/subject/l/public/s27814883.jpg"
        assert merged.source == "douban+nlc"


class TestCoverOptimization:
    def test_placeholder_rejection_and_cover_priority(self):
        assert is_valid_cover_url("https://img3.doubanio.com/pics/book-default-lpic.gif") is False
        assert is_valid_cover_url("https://example.com/nopic.jpg") is False
        assert normalize_cover_url("https://img9.doubanio.com/view/subject/s/public/s123.jpg") == (
            "https://img3.doubanio.com/view/subject/l/public/s123.jpg"
        )
        variants = expand_cover_url_variants("https://img9.doubanio.com/view/subject/l/public/s123.jpg")
        assert variants[0].startswith("https://img3.doubanio.com/")
        assert cover_source_priority("https://img3.doubanio.com/a.jpg") < cover_source_priority(
            "https://img3m1.ddimg.cn/a.jpg"
        )

    def test_optimize_cover_bytes_in_ram_zero_temp_files(self):
        tmp_dir = Path(tempfile.gettempdir())
        before = set(os.listdir(tmp_dir)) if tmp_dir.exists() else set()
        for mode, fmt in [("RGB", "JPEG"), ("RGBA", "PNG"), ("CMYK", "JPEG")]:
            raw = _make_image_bytes((1200, 1800), mode=mode, fmt=fmt)
            thumb, med = optimize_cover_bytes(raw)
            with Image.open(io.BytesIO(thumb)) as ti:
                assert ti.format == "WEBP" and ti.size == (240, 360)
            with Image.open(io.BytesIO(med)) as mi:
                assert mi.format == "WEBP" and mi.size == (520, 780)
            assert len(thumb) < len(med)
        after = set(os.listdir(tmp_dir)) if tmp_dir.exists() else set()
        assert before == after

    def test_fetch_and_optimize_and_fetch_best_cover(self):
        img_bytes = _make_image_bytes((600, 900), mode="RGB", fmt="JPEG")
        blank_bytes = _make_image_bytes((200, 300), mode="RGB", fmt="JPEG", solid_color=(220, 220, 220))

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "img3.doubanio.com" and "good.jpg" in request.url.path:
                return httpx.Response(200, content=img_bytes, headers={"Content-Type": "image/jpeg"}, request=request)
            if "blank.jpg" in request.url.path:
                return httpx.Response(200, content=blank_bytes, headers={"Content-Type": "image/jpeg"}, request=request)
            return httpx.Response(404, request=request)

        async def _run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                ok = await fetch_and_optimize_cover(
                    "https://img9.doubanio.com/view/subject/l/public/good.jpg",
                    client=client,
                )
                blank = await fetch_and_optimize_cover("https://covers.example.test/blank.jpg", client=client)
                best = await fetch_best_cover(
                    LookupResult(
                        found=True,
                        isbn="9787508647357",
                        title="人类简史",
                        cover_url="https://covers.example.test/blank.jpg",
                        cover_candidates=["https://img9.doubanio.com/view/subject/l/public/good.jpg"],
                    ),
                    client=client,
                )
                return ok, blank, best

        ok, blank, best = asyncio.run(_run())
        assert ok is not None
        assert blank is None
        assert best is not None
        assert best[2].startswith("https://img3.doubanio.com/")
