"""Thorough offline test suite for 家藏书阁 (Pure Books Edition) backend API & HDD storage."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from backend import integrations
from backend.app import create_app
from backend.metadata.models import LookupResult


def _make_cover_png(color: tuple[int, int, int] = (184, 74, 57)) -> bytes:
    img = Image.new("RGB", (600, 900), color)
    px = img.load()
    for y in range(0, 900, 15):
        for x in range(0, 600, 15):
            px[x, y] = (250, 247, 242)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    app = create_app(data_dir=tmp_path / "data", http_port=18765, https_port=18766, https_enabled=False)

    async def _mock_lookup_isbn(isbn: str, **kwargs: Any) -> LookupResult:
        if kwargs.get("offline_mode"):
            return LookupResult(found=False, offline=True, isbn=isbn)
        if isbn == "9787536692930":
            return LookupResult(
                found=True,
                offline=False,
                source="douban+nlc",
                isbn=isbn,
                title="三体",
                authors=["刘慈欣"],
                publisher="重庆出版社",
                pub_year="2008",
                pages="302",
                price="23.00",
                binding="平装",
                clc_code="I247.55",
                category="科幻小说",
                summary="红岸工程与三体文明的故事。",
                cover_url="https://img3.doubanio.com/view/subject/l/public/s2768378.jpg",
                cover_candidates=["https://img3.doubanio.com/view/subject/l/public/s2768378.jpg"],
            )
        if isbn == "9787020002207":
            return LookupResult(
                found=True,
                offline=False,
                source="douban",
                isbn=isbn,
                title="红楼梦",
                authors=["曹雪芹"],
                publisher="人民文学出版社",
                pub_year="1996",
                price="59.70",
                category="古典文学",
            )
        return LookupResult(found=False, offline=False, isbn=isbn)

    async def _mock_fetch_best_cover(result: Any, **kwargs: Any):
        isbn = getattr(result, "isbn", "")
        if isbn == "9787536692930":
            thumb, med = integrations.optimize_cover_bytes(_make_cover_png())
            return thumb, med, "https://img3.doubanio.com/view/subject/l/public/s2768378.jpg"
        return None

    monkeypatch.setattr(integrations, "lookup_isbn", _mock_lookup_isbn)
    monkeypatch.setattr(integrations, "fetch_best_cover", _mock_fetch_best_cover)

    with TestClient(app) as tc:
        yield tc


def test_health_default_shelves_and_hdd_pragmas(client: TestClient):
    h = client.get("/api/health").json()
    assert h["status"] == "ok"
    assert h["books_count"] == 0
    assert h["offline_mode"] is False

    shelves = client.get("/api/shelves").json()
    assert len(shelves["items"]) == 3

    st = client.get("/api/maintenance/status").json()
    assert st["journal_mode"].lower() == "wal"
    assert st["synchronous"] == 1
    assert st["temp_store"] == 2
    assert st["cache_size"] == -32768


def test_book_crud_and_cjk_fts5_search(client: TestClient):
    r1 = client.post(
        "/api/books",
        json={
            "isbn": "9787536692930",
            "title": "三体",
            "authors": ["刘慈欣"],
            "publisher": "重庆出版社",
            "pub_year": "2008",
            "price": "23.00",
            "tags": ["科幻", "必读"],
        },
    )
    assert r1.status_code == 201
    b1 = r1.json()
    assert b1["title"] == "三体"
    assert b1["tags"] == ["必读", "科幻"]

    r2 = client.post(
        "/api/books",
        json={
            "title": "呐喊",
            "authors": ["鲁迅"],
            "publisher": "人民文学出版社",
            "notes": "民国珍藏旧书",
        },
    )
    assert r2.status_code == 201

    # 2-char Chinese FTS5 queries
    assert client.get("/api/books", params={"q": "三体"}).json()["total"] == 1
    assert client.get("/api/books", params={"q": "鲁迅"}).json()["total"] == 1
    assert client.get("/api/books", params={"q": "重庆"}).json()["total"] == 1
    assert client.get("/api/books", params={"q": "978-7-5366-9293-0"}).json()["total"] == 1

    # Update & delete
    upd = client.patch(f"/api/books/{b1['id']}", json={"read_status": "read", "rating": 5})
    assert upd.status_code == 200
    assert upd.json()["read_status"] == "read"
    assert upd.json()["rating"] == 5

    assert client.delete(f"/api/books/{b1['id']}").status_code == 200
    assert client.get(f"/api/books/{b1['id']}").status_code == 404


def test_scan_online_duplicate_increment_push_and_offline_enrich(client: TestClient):
    # Invalid ISBN rejected
    bad = client.post("/api/scan", json={"isbn": "123456"})
    assert bad.status_code == 400
    assert bad.json()["code"] == "invalid_isbn"

    # Non-book 9790 code rejected in pure-books edition
    non_book = client.post("/api/scan", json={"isbn": "9790260000438"})
    assert non_book.status_code == 400

    # Push-only preview does not write to DB
    push = client.post("/api/scan", json={"isbn": "9787536692930", "push_only": True, "source": "mobile_camera"})
    assert push.status_code == 200
    assert push.json()["action"] == "pushed"
    assert push.json()["exists"] is False
    assert push.json()["preview"]["title"] == "三体"
    assert client.get("/api/books").json()["total"] == 0

    # Direct check-in creates book + fetches cover inline
    r = client.post("/api/scan", json={"isbn": "978-7-5366-9293-0", "source": "hid"})
    assert r.status_code == 200
    data = r.json()
    assert data["action"] == "created"
    assert data["book"]["title"] == "三体"
    assert data["book"]["has_cover"] is True
    book_id = data["book"]["id"]

    # Cover serving with ETag + 304 Not Modified
    cov = client.get(f"/api/covers/{book_id}?size=thumb")
    assert cov.status_code == 200
    assert cov.headers["content-type"] == "image/webp"
    etag = cov.headers["etag"]
    cov304 = client.get(f"/api/covers/{book_id}?size=thumb", headers={"If-None-Match": etag})
    assert cov304.status_code == 304

    # Duplicate without force_add_copy
    dup = client.post("/api/scan", json={"isbn": "9787536692930"})
    assert dup.json()["action"] == "duplicate"
    assert dup.json()["book"]["copies"] == 1

    # Duplicate with force_add_copy increments copies
    inc = client.post("/api/scan", json={"isbn": "9787536692930", "force_add_copy": True, "tags": ["复本"]})
    assert inc.json()["action"] == "incremented"
    assert inc.json()["book"]["copies"] == 2
    assert "复本" in inc.json()["book"]["tags"]

    # Switch to offline mode -> scan queues offline without network
    assert client.patch("/api/settings", json={"offline_mode": True}).status_code == 200
    q = client.post("/api/scan", json={"isbn": "9787020002207"})
    assert q.status_code == 200
    assert q.json()["action"] == "queued_offline"
    assert q.json()["book"]["metadata_status"] == "pending"
    pending_id = q.json()["book"]["id"]

    # Switch back online -> batch enrich pending resolves metadata
    assert client.patch("/api/settings", json={"offline_mode": False}).status_code == 200
    enr = client.post("/api/books/enrich-pending", json={"include_missing_covers": True})
    assert enr.status_code == 200
    assert enr.json()["succeeded"] >= 1
    refreshed = client.get(f"/api/books/{pending_id}").json()
    assert refreshed["title"] == "红楼梦"
    assert refreshed["metadata_status"] == "complete"


def test_cover_upload_delete_shelves_loans_and_stats(client: TestClient):
    shelf = client.post("/api/shelves", json={"room": "卧室", "bookcase": "床头柜", "layer": "上层"}).json()
    assert shelf["name"] == "床头柜 · 上层"

    b = client.post(
        "/api/books",
        json={"title": "史记", "authors": ["司马迁"], "price": "128.00", "shelf_id": shelf["id"], "copies": 1},
    ).json()

    # Manual cover upload & delete
    up = client.post(
        f"/api/books/{b['id']}/cover",
        files={"file": ("cover.png", _make_cover_png((61, 107, 94)), "image/png")},
    )
    assert up.status_code == 200
    assert up.json()["has_cover"] is True

    # Loan checkout -> conflict when all copies loaned -> return
    loan = client.post("/api/loans", json={"book_id": b["id"], "borrower": "小明", "due_date": "2020-01-01"})
    assert loan.status_code == 201
    assert loan.json()["is_overdue"] is True
    assert client.post("/api/loans", json={"book_id": b["id"], "borrower": "小红"}).status_code == 409

    stats = client.get("/api/stats").json()
    assert stats["total_books"] == 1
    assert stats["active_loans"] == 1
    assert stats["overdue_loans"] == 1
    assert stats["total_value"] == 128.0

    ret = client.post(f"/api/loans/{loan.json()['id']}/return")
    assert ret.status_code == 200
    assert ret.json()["returned_at"] is not None

    # Deleting shelf preserves books as unassigned
    del_s = client.delete(f"/api/shelves/{shelf['id']}").json()
    assert del_s["unassigned_books"] == 1
    assert client.get(f"/api/books/{b['id']}").json()["shelf_id"] is None

    # Cover delete
    assert client.delete(f"/api/books/{b['id']}/cover").status_code == 200
    assert client.get(f"/api/covers/{b['id']}").status_code == 404


def test_export_import_backup_restore_and_static_headers(client: TestClient):
    b = client.post(
        "/api/books",
        json={"isbn": "9787536692930", "title": "三体", "authors": ["刘慈欣"], "publisher": "重庆出版社"},
    ).json()
    client.post(
        f"/api/books/{b['id']}/cover",
        files={"file": ("c.png", _make_cover_png(), "image/png")},
    )

    # Exports
    csv_r = client.get("/api/export?format=csv")
    assert csv_r.status_code == 200
    assert csv_r.content.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM for Excel

    xlsx_r = client.get("/api/export?format=xlsx")
    assert xlsx_r.status_code == 200 and len(xlsx_r.content) > 1000

    json_r = client.get("/api/export?format=json")
    assert json_r.status_code == 200 and len(json_r.json()["books"]) == 1

    # Online backup zip
    bak = client.get("/api/maintenance/backup")
    assert bak.status_code == 200
    with zipfile.ZipFile(io.BytesIO(bak.content)) as zf:
        assert "library.db" in zf.namelist()
        assert "covers.db" in zf.namelist()
        assert "manifest.json" in zf.namelist()

    # Delete book, then restore backup -> book & cover return intact
    client.delete(f"/api/books/{b['id']}")
    assert client.get("/api/books").json()["total"] == 0

    rest = client.post(
        "/api/maintenance/restore",
        files={"file": ("backup.zip", bak.content, "application/zip")},
    )
    assert rest.status_code == 200
    assert rest.json()["books_count"] == 1
    assert rest.json()["covers_count"] == 1
    assert client.get(f"/api/covers/{b['id']}").status_code == 200

    # Import CSV with skip duplicate
    imp = client.post(
        "/api/import",
        files={"file": ("books.csv", csv_r.content, "text/csv")},
        data={"duplicate_mode": "skip"},
    )
    assert imp.status_code == 200
    assert imp.json()["skipped"] == 1

    # Optimize + VACUUM
    opt = client.post("/api/maintenance/optimize", json={"vacuum": True})
    assert opt.status_code == 200 and opt.json()["vacuumed"] is True

    # Desktop & mobile HTML served with no-cache headers
    for path in ("/", "/mobile"):
        resp = client.get(path)
        assert resp.status_code == 200
        assert "no-store" in resp.headers.get("cache-control", "")
