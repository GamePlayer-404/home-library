# 家藏书阁 (Home Library)

> **纯本地、离线可用、面向机械硬盘（HDD）深度优化的家庭中文图书管理系统**
> 支持电脑 USB/蓝牙扫码枪盲扫入库 + 手机局域网 WASM 摄像头连续扫码 + 防重查书 + 书架位置 + 借出管理 + 一键热备份。

---

## 核心特性

- **纯图书聚焦 · 开箱即用**：所有运行时数据均存放在项目根目录相对路径 `./data/` 下，整夹复制到任意移动硬盘或电脑即可直接运行，不写系统盘、零云端账号绑定。
- **机械硬盘（HDD）深度优化**：
  - `library.db` 启用 `WAL` 顺序写模式、`synchronous=NORMAL`、32MB RAM 页缓存、`temp_store=MEMORY`、`mmap_size=128MB`，启动自动预热索引。
  - **封面聚合单库 (`./data/covers.db`)**：所有图书封面在内存中由 Pillow 直接压缩为 `thumb` (240×360) 和 `medium` (520×780) WebP 存入单库，配合 **64MB 内存 LRU 缓存** 与 HTTP `ETag`/`304`/`immutable`，零散小文件数为 **0**，彻底杜绝机械硬盘磁头寻道抖动。
  - 批量导入与联网补全全部在单/分批 SQLite 事务内完成，内置 SQLite Online Backup API 热备份与一键 `VACUUM` 压缩维护。
- **中文优先书目与封面引擎**：
  - 并发聚合 **豆瓣读书**（自动绕过 `img9` 挑战并切换镜像）、**国家图书馆文津检索**（官方中图法 CLC 分类号与 CIP 编目）、**孔夫子旧书网**、**当当网**（含多 ISBN / 上下册冲突防护）、**Open Library**、**Google Books** 以及可选的自定义 ISBN API。
  - **离线优先（Offline-First）**：断网或开启手动离线模式时，零外网请求秒速登记 ISBN；联网后点击「一键补全书目与真实封面」即可批量抓回书目信息与高清封面。
- **双端高效扫码**：
  - **电脑端**：全局监听 USB/蓝牙 HID 扫码枪（无需点中输入框即可盲扫），3 路并发非阻塞入库队列，支持书架/标签锁定与 4 种 Web Audio 提示音反馈。
  - **手机端 (`/mobile`)**：内置离线 **C-WASM (`zbar-wasm`)** 高速条码引擎（零外部 CDN），支持双帧校验防误读、点击对焦、1x/1.5x/2x 变焦、手电筒补光；支持 **直接入库**、**推至电脑大屏（无线扫码枪）** 与 **防重查书**（共享实时镜头无需重启）；同时提供无需证书的 HTTP 拍照识码兜底与断网 `localStorage` 离线队列一键同步。
- **中文全文检索 (FTS5)**：字符切分 CJK 索引，1～2 字中文关键词（如「三体」「鲁迅」「史记」）、作者、出版社、ISBN、书架名、标签与读书笔记均毫秒级命中。
- **书香排版界面**：暖纸宣纸亮色主题 + 护眼深色模式、封面墙/表格双视图、纯本地内联 SVG 藏书统计图表、Excel/CSV (UTF-8 BOM)/JSON 导入导出。

---

## 快速开始

### 环境要求

- Python 3.10+（推荐 Python 3.12 / 3.13）
- 现代浏览器（Chrome / Edge / Safari / Firefox）

### 1. 创建虚拟环境并安装依赖

**Windows (PowerShell)：**
```powershell
git clone https://github.com/GamePlayer-404/home-library.git
cd home-library
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

**macOS / Linux：**
```bash
git clone https://github.com/GamePlayer-404/home-library.git
cd home-library
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

### 2. 启动服务

- **Windows 快捷脚本（推荐）**：
  - 双击 **`启动藏书管理.vbs`**：静默无黑窗后台启动并自动打开浏览器（推荐日常使用）。
  - 双击 **`启动藏书管理.bat`**：带控制台窗口启动（查看实时日志）；首次运行若未创建 `.venv`，可按提示自动初始化。
  - 双击 **`停止藏书管理.bat`**：安全停止当前安装目录的后台服务并释放端口 `8765` / `8766`。
  - 双击 **`重启藏书管理.bat`**：停止旧进程并静默重启。
- **命令行启动（跨平台）**：
  ```bash
  .venv/bin/python run.py --open-browser
  ```

启动后访问：
- 电脑端书库：`http://127.0.0.1:8765`
- 手机扫码端：点击电脑端左下角 **「连接手机扫码」**，用手机扫描二维码即可：
  - **推荐 HTTPS (`https://<局域网IP>:8766/mobile`)**：首次放行自签名证书（或下载安装本地 `ca.crt`）即可开启高速实时摄像头连扫。
  - **免证书 HTTP (`http://<局域网IP>:8765/mobile`)**：无需配置证书，直接拍照识别书背 ISBN 条码或防重查书。

### 3. 命令行参数

```text
python run.py [--host 0.0.0.0] [--http-port 8765] [--https-port 8766]
              [--data-dir ./data] [--no-https] [--open-browser]
python run.py --stop          # 安全停止后台服务
```

环境变量支持：`HOME_LIBRARY_DATA_DIR`、`HOME_LIBRARY_HOST`、`HOME_LIBRARY_HTTP_PORT`、`HOME_LIBRARY_HTTPS_PORT`、`HOME_LIBRARY_NO_BROWSER=1`。

---

## 目录结构

```text
home-library/
├── run.py                  # 双协议 (HTTP+HTTPS) 便携启动器
├── 启动藏书管理.vbs        # Windows 静默启动脚本
├── 启动藏书管理.bat        # Windows 控制台启动脚本
├── 停止藏书管理.bat        # Windows 停止服务脚本
├── 重启藏书管理.bat        # Windows 重启服务脚本
├── requirements.txt        # 精简 Python 依赖清单
├── API_CONTRACT.md         # REST & SSE API 接口契约
├── THIRD_PARTY_NOTICES.md  # 第三方开源组件声明
├── LICENSE                 # MITNC-1.1 许可证全文
├── backend/
│   ├── app.py              # FastAPI 应用工厂与生命周期预热
│   ├── config.py           # 相对路径与 HDD SQLite 参数配置
│   ├── db.py               # library.db 存储引擎 + CJK FTS5 + 热备份
│   ├── covers_db.py        # covers.db 单库封面存储 + 64MB LRU 缓存
│   ├── events.py           # SSE 实时事件广播器
│   ├── lan_tls.py          # 局域网 IP 检测、本地 Root CA/TLS 与 SVG 二维码
│   ├── models.py           # Pydantic 请求/响应模型
│   ├── integrations.py     # 元数据与局域网证书集成适配层
│   ├── metadata/           # 中文优先 ISBN 聚合引擎与纯内存 WebP 封面处理
│   └── routes/             # books / scan / covers / shelves_loans / io_maintenance
├── frontend/
│   ├── index.html          # 电脑端 SPA
│   ├── mobile.html         # 手机端扫码与防重查书 PWA 界面
│   ├── css/                # 暖纸亮色 / 护眼深色样式表
│   ├── js/                 # 原生 ES Modules 前端（零框架、零 CDN）
│   └── vendor/             # 本地离线 zbar-wasm 与 html5-qrcode
└── tests/                  # 离线自动化测试套件 (pytest)
```

---

## 运行测试

```bash
pytest -v -k "not live"
```

---

## 许可证与第三方声明

- 本项目采用 **MIT + No Capture License (MITNC-1.1)**（`SPDX-License-Identifier: LicenseRef-MITNC-1.1`），属于 **Source-Available（源码可用，非 OSI 开源定义）** 许可证。详见根目录 [LICENSE](LICENSE)。
- 捆绑的本地前端解码库（`zbar-wasm` / `html5-qrcode`）及其他第三方组件许可信息详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
