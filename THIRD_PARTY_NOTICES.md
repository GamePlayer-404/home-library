# Third-Party Notices

This project includes or depends on the following open-source third-party components. All rights remain with their respective copyright holders.

## Bundled Frontend Vendor Libraries (`frontend/vendor/`)

1. **`zbar-wasm` (`frontend/vendor/zbar-wasm.js`, `frontend/vendor/zbar.wasm`)**
   - License: GNU Lesser General Public License v2.1 (LGPL-2.1)
   - Full license text: `frontend/vendor/zbar-wasm.LICENSE`
   - Purpose: Local offline WebAssembly EAN-13 / ISBN-13 barcode decoding for the mobile scanner with zero CDN dependency.

2. **`html5-qrcode` (`frontend/vendor/html5-qrcode.min.js`)**
   - License: Apache License 2.0
   - Full license text: `frontend/vendor/html5-qrcode.LICENSE`
   - Purpose: Local offline fallback barcode decoder for camera and photo scanning.

## Python Runtime Dependencies (`requirements.txt`)

Installed locally by the user into `.venv/` via `pip install -r requirements.txt`:

- `fastapi` (MIT License)
- `uvicorn` (BSD-3-Clause License)
- `httpx` (BSD-3-Clause License)
- `Pillow` (MIT-CMU / HPND License)
- `openpyxl` (MIT License)
- `cryptography` (Apache-2.0 / BSD-3-Clause License)
- `qrcode` (BSD-3-Clause License)
- `python-multipart` (Apache-2.0 License)
- `beautifulsoup4` (MIT License)
- `pytest` (MIT License)
