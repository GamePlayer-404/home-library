# 家藏书阁 (Home Library) — REST & SSE API 契约文档

版本：`1.0.0`（纯图书版 / Pure Books Edition）

默认监听地址：
- 电脑端 HTTP：`http://127.0.0.1:8765`（局域网：`http://<LAN-IP>:8765`）
- 手机端实时扫码 HTTPS：`https://<LAN-IP>:8766/mobile`
- 手机端免证书拍照 HTTP：`http://<LAN-IP>:8765/mobile`

---

## 1. 数据对象模型

### 1.1 Book（图书对象）

```json
{
  "id": 1,
  "isbn": "9787536692930",
  "title": "三体",
  "subtitle": "",
  "authors": ["刘慈欣"],
  "translators": [],
  "publisher": "重庆出版社",
  "pub_year": "2008",
  "pages": "302",
  "price": "23.00",
  "binding": "平装",
  "clc_code": "I247.55",
  "category": "科幻小说",
  "summary": "文化大革命如火如荼进行的同时……",
  "shelf_id": 1,
  "shelf_name": "书房书柜 · 第1层",
  "location_note": "左侧第二格",
  "copies": 1,
  "read_status": "unread",
  "rating": 5,
  "purchase_price": "19.80",
  "purchase_date": "2026-01-15",
  "purchase_channel": "实体书店",
  "notes": "精装典藏版",
  "metadata_status": "complete",
  "metadata_source": "douban+nlc",
  "has_cover": true,
  "cover_etag": "a1b2c3d4e5f67890",
  "cover_manual": false,
  "cover_thumb_url": "/api/covers/1?size=thumb&v=a1b2c3d4e5f67890",
  "cover_medium_url": "/api/covers/1?size=medium&v=a1b2c3d4e5f67890",
  "tags": ["科幻", "雨果奖"],
  "active_loan": null,
  "loaned_count": 0,
  "is_loaned": false,
  "created_at": "2026-01-15T10:00:00Z",
  "updated_at": "2026-01-15T10:00:00Z"
}
```

枚举值：
- `read_status`：`unread`（未读）| `reading`（在读）| `read`（已读）| `shelved`（搁置）
- `metadata_status`：`complete`（已完善）| `pending`（待补全）| `manual`（手动录入）

---

## 2. 系统健康、局域网与实时推送

### `GET /api/health`
返回服务状态、在线/离线模式、总藏书数、待补全数、缺封面数与端口信息。

### `GET /api/lan/info`
返回本机检测到的局域网私有 IPv4 地址、电脑/手机 HTTP & HTTPS 访问地址、纯内联 SVG 二维码与本地 CA 证书下载链接（`/api/lan/ca.crt`）。

### `GET /api/lan/ca.crt`
下载本机生成的局部根证书（`home-library-ca.crt`），供手机信任自签名局域网 HTTPS 证书以启用摄像头连续扫码。

### `GET /api/events`
Server-Sent Events (`text/event-stream`) 实时推送通道。事件类型：
- `connected`
- `book_created` / `book_updated` / `book_deleted`
- `scan_checkin` / `scan_duplicate` / `mobile_scan_push`
- `enrich_progress`
- `loan_updated` / `shelf_updated` / `settings_updated`

---

## 3. 图书 CRUD 与中文 FTS5 全文检索

- `GET /api/books`
  - 查询参数：`q`（支持单字/双字中文如 `三体`、`鲁迅`、作者、出版社、ISBN、书架、标签、备注）、`shelf_id`（`0` 表示未分配）、`read_status`、`loan_status`（`all` | `available` | `loaned`）、`metadata_status`、`tag`、`category`、`sort`（`created_at` | `updated_at` | `title` | `pub_year` | `rating` | `price` | `relevance`）、`order`（`asc` | `desc`）、`page`、`page_size`（默认 40，最大 200）。
- `GET /api/books/{id}`：获取单本图书详情。
- `POST /api/books`：手动新增图书（支持无 ISBN 旧书 / 线装书）。
- `PATCH /api/books/{id}`：局部更新书目字段、书架、标签、评分、阅读状态与笔记。
- `DELETE /api/books/{id}`：删除图书并同步清理 `covers.db` 中对应封面与 `books_fts` 索引。

---

## 4. 扫码入库与联网补全

### `POST /api/scan`
请求体：
```json
{
  "isbn": "9787536692930",
  "shelf_id": 1,
  "tags": ["新购"],
  "source": "hid",
  "push_only": false,
  "force_add_copy": false
}
```
处理逻辑：
1. 校验并规范化 10 位 / 13 位标准图书 ISBN（非法条码返回 HTTP 400 + `code: "invalid_isbn"`）。
2. `push_only: true`：仅查重/预览并广播 `mobile_scan_push` SSE 事件，不写入数据库。
3. 查重：若已存在且 `force_add_copy: false`，返回 `{ "action": "duplicate", "book": ... }` 并广播 `scan_duplicate`；若 `force_add_copy: true`，复本数 `+1` 并返回 `{ "action": "incremented", "book": ... }`。
4. 新书入库：先查本地 `isbn_cache`；在线模式下并发请求中文优先书目源（豆瓣 / 孔夫子 / 国图文津 / 当当 / Open Library / Google Books / 自定义 API）；离线或未命中则立即保存为 `metadata_status: "pending"` 并返回 `action: "queued_offline"`。
5. 真实封面抓取：同步等待最多 2.5s 快速抓取真实封面并转为 WebP 存入 `covers.db`，超时则转入受托管后台任务并在完成后广播 `book_updated` SSE 自动刷新前端。

### `POST /api/books/{id}/enrich`
请求体：`{ "force": true }` — 重新联网检索单本图书的详细信息与高清封面。

### `POST /api/books/enrich-pending`
请求体：`{ "limit": 100, "book_ids": null, "include_missing_covers": true }` — 批量补全待补全书目及缺失真实封面的图书，单事务分批落盘并通过 `enrich_progress` SSE 推送进度。

---

## 5. 封面单库服务（WebP BLOB + ETag/304）

- `GET /api/covers/{book_id}?size=thumb|medium`：从 `./data/covers.db` + 64MB 内存 LRU 返回 `image/webp`，支持 `ETag`、`If-None-Match` (`304 Not Modified`) 与 `Cache-Control: public, max-age=31536000, immutable`。
- `POST /api/books/{book_id}/cover`：手动上传图片，纯内存通过 Pillow 压缩为 `thumb` (240×360) 与 `medium` (520×780) WebP 存入 `covers.db`。
- `DELETE /api/books/{book_id}/cover`：移除自定义封面，恢复中式排版模板封面。

---

## 6. 书柜、标签、借阅、统计与设置

- 书柜：`GET /api/shelves`、`POST /api/shelves`、`PATCH /api/shelves/{id}`、`DELETE /api/shelves/{id}`（删除书柜不删书，自动将书归入未分配）。
- 标签：`GET /api/tags`
- 借阅：`GET /api/loans?status=all|active|returned&book_id=`、`POST /api/loans`、`POST /api/loans/{id}/return`、`DELETE /api/loans/{id}`
- 统计：`GET /api/stats`（总种数/总册数/码洋/实付/已读率/书架/分类/出版社/作者/年份分布与最近入库）
- 设置：`GET /api/settings`、`PATCH /api/settings`（`offline_mode`、`auto_enrich_on_scan`、`library_name`、`default_shelf_id`、`custom_api_url`、`custom_api_key`）

---

## 7. 导入导出与机械硬盘维护

- `GET /api/export?format=xlsx|csv|json`（CSV 自动带 UTF-8 BOM 防 Windows Excel 中文乱码）
- `POST /api/import`（`multipart/form-data`: `file` + `duplicate_mode=skip|update|add_copy`，单 SQLite 事务批量写入）
- `GET /api/maintenance/status`（返回 `library.db` / `covers.db` / WAL 大小、SQLite PRAGMA 参数与封面 LRU 命中率）
- `POST /api/maintenance/optimize`（请求体 `{ "vacuum": false }`，执行 WAL checkpoint + `PRAGMA optimize` + 可选 `VACUUM`）
- `GET /api/maintenance/backup`（使用 SQLite Online Backup API 内存中热备份导出一致的 `.zip`）
- `POST /api/maintenance/restore`（校验完整性后原子恢复 `.zip` 备份）
