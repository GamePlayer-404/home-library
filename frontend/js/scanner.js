/**
 * IsbnCameraScanner — Pure Books Local Offline WASM ISBN-13 Barcode Scanner.
 *
 * Engine priority (100% offline, ZERO CDN):
 *   1. Native browser `BarcodeDetector` API (if `ean_13` is supported).
 *   2. Locally bundled C-WASM `zbar-wasm` (`/static/vendor/zbar-wasm.js` + `/static/vendor/zbar.wasm`)
 *      on a tight horizontal ROI (~18 FPS, ~1ms/frame).
 *   3. Locally bundled `Html5Qrcode` (`/static/vendor/html5-qrcode.min.js`) fallback
 *      (hiding `#qr-shaded-region` so only one unified scan box renders).
 */
(function (global) {
  "use strict";

  const DEFAULT_COOLDOWN_MS = 2500;
  const DEFAULT_CONSENSUS_COUNT = 2;
  const DEFAULT_CONSENSUS_WINDOW_MS = 700;
  const SCAN_INTERVAL_MS = 55;
  const WASM_VENDOR_PREFIX = "/static/vendor/";

  let zbarInitPromise = null;
  let zbarScannerSingleton = null;

  function toHalfWidth(str) {
    return String(str || "")
      .replace(/\u3000/g, " ")
      .replace(/[\uFF01-\uFF5E]/g, (ch) => String.fromCharCode(ch.charCodeAt(0) - 0xfee0));
  }

  function isValidEan13Checksum(code) {
    if (!/^\d{13}$/.test(code)) return false;
    let sum = 0;
    for (let i = 0; i < 12; i++) {
      const digit = code.charCodeAt(i) - 48;
      sum += i % 2 === 0 ? digit : digit * 3;
    }
    const check = (10 - (sum % 10)) % 10;
    return check === code.charCodeAt(12) - 48;
  }

  function isIsbn13(code) {
    return (
      typeof code === "string" &&
      !code.startsWith("9790") &&
      (code.startsWith("978") || code.startsWith("979")) &&
      isValidEan13Checksum(code)
    );
  }

  function isValidIsbn10(code) {
    if (!/^\d{9}[\dX]$/.test(code)) return false;
    let sum = 0;
    for (let i = 0; i < 9; i++) {
      sum += (code.charCodeAt(i) - 48) * (10 - i);
    }
    const last = code[9] === "X" ? 10 : code.charCodeAt(9) - 48;
    return (sum + last) % 11 === 0;
  }

  function isbn10To13(isbn10) {
    const core = "978" + isbn10.slice(0, 9);
    let sum = 0;
    for (let i = 0; i < 12; i++) {
      const digit = core.charCodeAt(i) - 48;
      sum += i % 2 === 0 ? digit : digit * 3;
    }
    const check = (10 - (sum % 10)) % 10;
    return core + String(check);
  }

  function normalizeIsbn(raw) {
    if (!raw) return null;
    let cleaned = toHalfWidth(String(raw)).trim();
    cleaned = cleaned.replace(/^\][A-Za-z][0-9]/, "").trim();
    cleaned = cleaned.replace(/^(?:ISBN-?1[03]|ISBN|书号)\s*[:：#]?\s*/i, "").trim();
    const compact = cleaned.replace(/[^0-9Xx]/g, "").toUpperCase();

    if (compact.length === 13 && isIsbn13(compact)) {
      return compact;
    }
    if (compact.length === 10 && isValidIsbn10(compact)) {
      return isbn10To13(compact);
    }
    if ((compact.length === 15 || compact.length === 18) && isIsbn13(compact.slice(0, 13))) {
      return compact.slice(0, 13);
    }
    return null;
  }

  async function detectNativeSupportedFormats() {
    if (typeof global.BarcodeDetector !== "function") return [];
    try {
      if (typeof global.BarcodeDetector.getSupportedFormats !== "function") return [];
      const supported = await global.BarcodeDetector.getSupportedFormats();
      return Array.isArray(supported) ? supported : [];
    } catch (_err) {
      return [];
    }
  }

  function applyZbarIsbnConfig(scanner) {
    const zbar = global.zbarWasm || {};
    const Sym = zbar.ZBarSymbolType || {};
    const Cfg = zbar.ZBarConfigType || {};
    const ZBAR_NONE = Sym.ZBAR_NONE != null ? Sym.ZBAR_NONE : 0;
    const ZBAR_EAN13 = Sym.ZBAR_EAN13 != null ? Sym.ZBAR_EAN13 : 13;
    const CFG_ENABLE = Cfg.ZBAR_CFG_ENABLE != null ? Cfg.ZBAR_CFG_ENABLE : 0;
    const CFG_X_DENSITY = Cfg.ZBAR_CFG_X_DENSITY != null ? Cfg.ZBAR_CFG_X_DENSITY : 256;
    const CFG_Y_DENSITY = Cfg.ZBAR_CFG_Y_DENSITY != null ? Cfg.ZBAR_CFG_Y_DENSITY : 257;
    const CFG_UNCERTAINTY = Cfg.ZBAR_CFG_UNCERTAINTY != null ? Cfg.ZBAR_CFG_UNCERTAINTY : 64;

    scanner.setConfig(ZBAR_NONE, CFG_ENABLE, 0);
    scanner.setConfig(ZBAR_EAN13, CFG_ENABLE, 1);
    scanner.setConfig(ZBAR_NONE, CFG_Y_DENSITY, 2);
    scanner.setConfig(ZBAR_NONE, CFG_X_DENSITY, 2);
    scanner.setConfig(ZBAR_EAN13, CFG_UNCERTAINTY, 1);
    if (typeof scanner.enableCache === "function") {
      scanner.enableCache(false);
    }
  }

  async function ensureZbarScanner() {
    const zbar = global.zbarWasm;
    if (!zbar || typeof zbar.ZBarScanner !== "function" || typeof zbar.scanImageData !== "function") {
      return null;
    }
    if (zbarScannerSingleton) {
      applyZbarIsbnConfig(zbarScannerSingleton);
      return zbarScannerSingleton;
    }
    if (!zbarInitPromise) {
      zbarInitPromise = (async () => {
        if (typeof zbar.setModuleArgs === "function") {
          zbar.setModuleArgs({
            locateFile: (filename) => WASM_VENDOR_PREFIX + filename,
          });
        }
        const scanner = await zbar.ZBarScanner.create();
        zbarScannerSingleton = scanner;
        return scanner;
      })().catch((err) => {
        zbarInitPromise = null;
        zbarScannerSingleton = null;
        throw err;
      });
    }
    const scanner = await zbarInitPromise;
    applyZbarIsbnConfig(scanner);
    return scanner;
  }

  function loadImageFromFile(file) {
    return new Promise((resolve, reject) => {
      const url = URL.createObjectURL(file);
      const img = new Image();
      img.onload = () => {
        URL.revokeObjectURL(url);
        resolve(img);
      };
      img.onerror = (err) => {
        URL.revokeObjectURL(url);
        reject(err || new Error("无法加载图片"));
      };
      img.src = url;
    });
  }

  function renderCanvasElement(img, maxDim, rotateDeg, cropCenterBand) {
    const srcW = img.naturalWidth || img.width;
    const srcH = img.naturalHeight || img.height;

    let sx = 0;
    let sy = 0;
    let sw = srcW;
    let sh = srcH;

    if (cropCenterBand) {
      sy = Math.floor(srcH * 0.2);
      sh = Math.max(1, Math.floor(srcH * 0.6));
    }

    const scale = Math.min(1, maxDim / Math.max(sw, sh));
    const dw = Math.max(1, Math.round(sw * scale));
    const dh = Math.max(1, Math.round(sh * scale));

    const canvas = document.createElement("canvas");
    const rotated = rotateDeg === 90 || rotateDeg === 270;
    canvas.width = rotated ? dh : dw;
    canvas.height = rotated ? dw : dh;

    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    if (!ctx) throw new Error("Canvas unavailable");
    ctx.fillStyle = "#FFFFFF";
    ctx.fillRect(0, 0, canvas.width, canvas.height);

    ctx.save();
    ctx.translate(canvas.width / 2, canvas.height / 2);
    if (rotateDeg) ctx.rotate((rotateDeg * Math.PI) / 180);
    ctx.drawImage(img, sx, sy, sw, sh, -dw / 2, -dh / 2, dw, dh);
    ctx.restore();
    return { canvas, ctx };
  }

  function canvasToJpegFile(canvas) {
    return new Promise((resolve, reject) => {
      canvas.toBlob(
        (blob) => {
          if (!blob) {
            reject(new Error("图像转换失败"));
            return;
          }
          resolve(new File([blob], "scan-frame.jpg", { type: "image/jpeg" }));
        },
        "image/jpeg",
        0.92
      );
    });
  }

  function computeVideoRoi(videoEl) {
    const vw = videoEl.videoWidth || 0;
    const vh = videoEl.videoHeight || 0;
    if (!vw || !vh) return null;

    const cw = videoEl.clientWidth || vw;
    const ch = videoEl.clientHeight || vh;

    const videoAspect = vw / vh;
    const boxAspect = cw / ch;
    let visibleW = vw;
    let visibleH = vh;
    if (videoAspect > boxAspect) {
      visibleW = Math.round(vh * boxAspect);
    } else if (videoAspect < boxAspect) {
      visibleH = Math.round(vw / boxAspect);
    }

    const roiW = Math.max(160, Math.min(vw, Math.round(visibleW * 0.9)));
    const roiH = Math.max(96, Math.min(vh, Math.round(visibleH * 0.58)));
    const sx = Math.max(0, Math.round((vw - roiW) / 2));
    const sy = Math.max(0, Math.round((vh - roiH) / 2));

    const scale = Math.min(1, 960 / roiW);
    const dw = Math.max(160, Math.round(roiW * scale));
    const dh = Math.max(96, Math.round(roiH * scale));

    return { sx, sy, sw: roiW, sh: roiH, dw, dh };
  }

  function computeZoomPresets(zoomCaps) {
    if (!zoomCaps || typeof zoomCaps.min !== "number" || typeof zoomCaps.max !== "number") {
      return [];
    }
    const min = zoomCaps.min;
    const max = zoomCaps.max;
    if (max - min < 0.25) return [];

    const targets = [1, 1.5, 2];
    const presets = [];
    for (const z of targets) {
      if (z >= min - 0.05 && z <= max + 0.05) {
        const clamped = Math.min(max, Math.max(min, z));
        const rounded = Math.round(clamped * 10) / 10;
        if (!presets.includes(rounded)) presets.push(rounded);
      }
    }
    if (presets.length === 1 && max > presets[0] + 0.25) {
      presets.push(Math.round(Math.min(max, 2) * 10) / 10);
    }
    return presets.length >= 2 ? presets : [];
  }

  class IsbnCameraScanner {
    constructor(options) {
      const opts = options || {};
      this.containerId = opts.containerId;
      this.onDetect = typeof opts.onDetect === "function" ? opts.onDetect : () => {};
      this.onPartialLock =
        typeof opts.onPartialLock === "function" ? opts.onPartialLock : () => {};
      this.onStatus = typeof opts.onStatus === "function" ? opts.onStatus : () => {};
      this.onTorchChange =
        typeof opts.onTorchChange === "function" ? opts.onTorchChange : () => {};
      this.onZoomChange =
        typeof opts.onZoomChange === "function" ? opts.onZoomChange : () => {};
      this.cooldownMs =
        typeof opts.cooldownMs === "number" && opts.cooldownMs >= 0
          ? opts.cooldownMs
          : DEFAULT_COOLDOWN_MS;
      this.consensusCount =
        typeof opts.consensusCount === "number" && opts.consensusCount >= 1
          ? Math.floor(opts.consensusCount)
          : DEFAULT_CONSENSUS_COUNT;
      this.consensusWindowMs =
        typeof opts.consensusWindowMs === "number" && opts.consensusWindowMs > 0
          ? opts.consensusWindowMs
          : DEFAULT_CONSENSUS_WINDOW_MS;

      this._running = false;
      this._paused = false;
      this._engine = null;
      this._torchSupported = false;
      this._torchEnabled = false;
      this._zoomSupported = false;
      this._zoomPresets = [];
      this._zoomCurrent = 1;
      this._lastSeenAt = new Map();
      this._consensus = { code: null, count: 0, lastAt: 0 };

      this._stream = null;
      this._videoTrack = null;
      this._videoEl = null;
      this._detector = null;
      this._zbarScanner = null;
      this._roiCanvas = null;
      this._roiCtx = null;
      this._rafId = null;
      this._lastDetectAt = 0;
      this._detectInFlight = false;

      this._html5Qrcode = null;
      this._fileScannerElId = null;
    }

    static getEnvironmentSupport() {
      const isSecure = Boolean(global.isSecureContext);
      const hasMediaDevices = Boolean(
        navigator.mediaDevices && typeof navigator.mediaDevices.getUserMedia === "function"
      );
      const hasWasmDecoder = Boolean(
        global.zbarWasm && typeof global.zbarWasm.scanImageData === "function"
      );
      const hasLocalFallback = Boolean(global.Html5Qrcode);
      const hasNativeApi = typeof global.BarcodeDetector === "function";
      return {
        isSecureContext: isSecure,
        hasCameraApi: hasMediaDevices,
        hasWasmDecoder,
        hasLocalDecoder: hasWasmDecoder || hasLocalFallback,
        hasNativeApi,
        canLiveScan:
          isSecure && hasMediaDevices && (hasNativeApi || hasWasmDecoder || hasLocalFallback),
        canPhotoScan: hasNativeApi || hasWasmDecoder || hasLocalFallback,
      };
    }

    static normalizeIsbn(raw) {
      return normalizeIsbn(raw);
    }

    static isIsbn13(code) {
      return isIsbn13(String(code || ""));
    }

    get isRunning() {
      return this._running;
    }

    get engine() {
      return this._engine;
    }

    clearCooldown(code) {
      if (code) this._lastSeenAt.delete(code);
      else this._lastSeenAt.clear();
      this._consensus = { code: null, count: 0, lastAt: 0 };
    }

    _handleDecoded(rawText, meta) {
      if (this._paused) return false;
      const isbn = normalizeIsbn(rawText);
      if (!isbn) return false;

      const now = Date.now();
      const prevAt = this._lastSeenAt.get(isbn) || 0;
      if (now - prevAt < this.cooldownMs) return false;

      if (
        this._consensus.code === isbn &&
        now - this._consensus.lastAt <= this.consensusWindowMs
      ) {
        this._consensus.count += 1;
        this._consensus.lastAt = now;
      } else {
        this._consensus = { code: isbn, count: 1, lastAt: now };
      }

      if (this._consensus.count < this.consensusCount) {
        this.onPartialLock(isbn);
        return false;
      }

      this._consensus = { code: null, count: 0, lastAt: 0 };
      this._lastSeenAt.set(isbn, now);

      if (this._lastSeenAt.size > 200) {
        for (const [k, ts] of this._lastSeenAt.entries()) {
          if (now - ts > this.cooldownMs * 4) this._lastSeenAt.delete(k);
        }
      }

      this.onDetect(isbn, Object.assign({ raw: rawText, engine: this._engine }, meta));
      return true;
    }

    async start() {
      if (this._running) {
        return {
          engine: this._engine,
          torchSupported: this._torchSupported,
          zoomSupported: this._zoomSupported,
        };
      }

      const env = IsbnCameraScanner.getEnvironmentSupport();
      if (!env.isSecureContext || !env.hasCameraApi) {
        const err = new Error(
          !env.isSecureContext
            ? "当前为 HTTP 非安全上下文，浏览器禁止调用实时摄像头，请使用 HTTPS 地址或下方“拍照识别条码”。"
            : "当前浏览器不支持实时摄像头访问，请使用“拍照识别条码”。"
        );
        err.code = !env.isSecureContext ? "INSECURE_CONTEXT" : "NO_CAMERA_API";
        throw err;
      }

      const nativeFormats = await detectNativeSupportedFormats();
      if (nativeFormats.includes("ean_13")) {
        try {
          await this._startDirectCamera("native");
          return {
            engine: this._engine,
            torchSupported: this._torchSupported,
            zoomSupported: this._zoomSupported,
          };
        } catch (nativeErr) {
          if (nativeErr && (nativeErr.name === "NotAllowedError" || nativeErr.name === "SecurityError")) {
            throw nativeErr;
          }
          await this._stopDirectCamera();
        }
      }

      if (env.hasWasmDecoder) {
        try {
          await this._startDirectCamera("zbar-wasm");
          return {
            engine: this._engine,
            torchSupported: this._torchSupported,
            zoomSupported: this._zoomSupported,
          };
        } catch (wasmErr) {
          if (wasmErr && (wasmErr.name === "NotAllowedError" || wasmErr.name === "SecurityError")) {
            throw wasmErr;
          }
          await this._stopDirectCamera();
        }
      }

      if (!global.Html5Qrcode) {
        throw new Error("本地条码解码引擎未加载，请刷新页面重试。");
      }
      await this._startHtml5Qrcode();
      return {
        engine: this._engine,
        torchSupported: this._torchSupported,
        zoomSupported: this._zoomSupported,
      };
    }

    async _acquireCameraStream() {
      const constraintSteps = [
        {
          video: {
            facingMode: { ideal: "environment" },
            width: { ideal: 1280 },
            height: { ideal: 720 },
          },
          audio: false,
        },
        { video: { facingMode: "environment" }, audio: false },
        { video: true, audio: false },
      ];

      let lastErr = null;
      for (const constraints of constraintSteps) {
        try {
          return await navigator.mediaDevices.getUserMedia(constraints);
        } catch (err) {
          lastErr = err;
          if (err && (err.name === "NotAllowedError" || err.name === "SecurityError")) {
            throw err;
          }
        }
      }
      throw lastErr || new Error("无法启动后置摄像头");
    }

    _inspectTrackCapabilities(videoTrack) {
      let torchSupported = false;
      let zoomPresets = [];
      let zoomCurrent = 1;

      if (videoTrack && typeof videoTrack.getCapabilities === "function") {
        try {
          const caps = videoTrack.getCapabilities();
          if (caps) {
            torchSupported = Boolean(caps.torch);
            if (caps.zoom) zoomPresets = computeZoomPresets(caps.zoom);
          }
        } catch (_ignore) {}
      }

      if (videoTrack && typeof videoTrack.getSettings === "function") {
        try {
          const settings = videoTrack.getSettings();
          if (settings && typeof settings.zoom === "number" && Number.isFinite(settings.zoom)) {
            zoomCurrent = Math.round(settings.zoom * 10) / 10;
          }
        } catch (_ignore) {}
      }

      this._torchSupported = torchSupported;
      this._torchEnabled = false;
      this._zoomPresets = zoomPresets;
      this._zoomSupported = zoomPresets.length >= 2;
      this._zoomCurrent = zoomPresets.length ? zoomPresets[0] : zoomCurrent;

      this.onTorchChange(this._torchSupported, this._torchEnabled);
      this.onZoomChange({
        supported: this._zoomSupported,
        current: this._zoomCurrent,
        presets: this._zoomPresets.slice(),
      });
    }

    async _startDirectCamera(mode) {
      const container = document.getElementById(this.containerId);
      if (!container) throw new Error(`找不到扫码容器 #${this.containerId}`);

      let zbarScanner = null;
      if (mode === "zbar-wasm") {
        zbarScanner = await ensureZbarScanner();
        if (!zbarScanner) throw new Error("WASM 解码器初始化失败");
      }

      const stream = await this._acquireCameraStream();
      const tracks = stream.getVideoTracks();
      const videoTrack = tracks[0] || null;

      if (videoTrack && typeof videoTrack.getCapabilities === "function") {
        try {
          const caps = videoTrack.getCapabilities();
          if (caps && Array.isArray(caps.focusMode) && caps.focusMode.includes("continuous")) {
            await videoTrack.applyConstraints({ advanced: [{ focusMode: "continuous" }] });
          }
        } catch (_ignore) {}
      }

      container.innerHTML = "";
      const video = document.createElement("video");
      video.className = "scanner-video";
      video.setAttribute("playsinline", "true");
      video.setAttribute("webkit-playsinline", "true");
      video.muted = true;
      video.autoplay = true;
      video.srcObject = stream;
      container.appendChild(video);

      await video.play();

      this._stream = stream;
      this._videoTrack = videoTrack;
      this._videoEl = video;
      this._engine = mode;
      this._running = true;
      this._paused = false;
      this._consensus = { code: null, count: 0, lastAt: 0 };

      if (mode === "native") {
        this._detector = new global.BarcodeDetector({ formats: ["ean_13"] });
        this._zbarScanner = null;
      } else {
        this._detector = null;
        this._zbarScanner = zbarScanner;
        if (!this._roiCanvas) {
          this._roiCanvas = document.createElement("canvas");
          this._roiCtx = this._roiCanvas.getContext("2d", { willReadFrequently: true });
        }
      }

      this._inspectTrackCapabilities(videoTrack);
      this.onStatus(mode === "native" ? "native_started" : "wasm_started");

      const tick = (ts) => {
        if (!this._running || (this._engine !== "native" && this._engine !== "zbar-wasm")) {
          return;
        }
        this._rafId = global.requestAnimationFrame(tick);

        if (
          this._paused ||
          this._detectInFlight ||
          !this._videoEl ||
          this._videoEl.readyState < 2 ||
          ts - this._lastDetectAt < SCAN_INTERVAL_MS
        ) {
          return;
        }

        this._lastDetectAt = ts;
        this._detectInFlight = true;

        const work =
          this._engine === "native" ? this._detectNativeFrame() : this._detectZbarFrame();

        work.catch(() => {}).finally(() => {
          this._detectInFlight = false;
        });
      };

      this._rafId = global.requestAnimationFrame(tick);
    }

    async _detectNativeFrame() {
      if (!this._detector || !this._videoEl) return;
      const barcodes = await this._detector.detect(this._videoEl);
      if (!Array.isArray(barcodes) || barcodes.length === 0) return;
      for (const item of barcodes) {
        if (item && item.rawValue) {
          if (this._handleDecoded(item.rawValue, { format: item.format || "ean_13" })) break;
        }
      }
    }

    async _detectZbarFrame() {
      if (!this._zbarScanner || !this._videoEl || !this._roiCanvas || !this._roiCtx) return;
      const roi = computeVideoRoi(this._videoEl);
      if (!roi) return;

      if (this._roiCanvas.width !== roi.dw || this._roiCanvas.height !== roi.dh) {
        this._roiCanvas.width = roi.dw;
        this._roiCanvas.height = roi.dh;
      }

      this._roiCtx.drawImage(
        this._videoEl,
        roi.sx,
        roi.sy,
        roi.sw,
        roi.sh,
        0,
        0,
        roi.dw,
        roi.dh
      );
      const imageData = this._roiCtx.getImageData(0, 0, roi.dw, roi.dh);
      const symbols = await global.zbarWasm.scanImageData(imageData, this._zbarScanner);
      if (!Array.isArray(symbols) || symbols.length === 0) return;

      const sorted = symbols.slice().sort((a, b) => (b.quality || 0) - (a.quality || 0));
      for (const sym of sorted) {
        if (!sym || typeof sym.decode !== "function") continue;
        const text = sym.decode();
        if (text) {
          if (this._handleDecoded(text, { format: sym.typeName || "EAN_13", quality: sym.quality || 1 })) {
            break;
          }
        }
      }
    }

    async _stopDirectCamera() {
      if (this._rafId != null) {
        global.cancelAnimationFrame(this._rafId);
        this._rafId = null;
      }
      if (this._torchEnabled && this._videoTrack) {
        try {
          await this._videoTrack.applyConstraints({ advanced: [{ torch: false }] });
        } catch (_ignore) {}
      }
      if (this._stream) {
        for (const track of this._stream.getTracks()) {
          try {
            track.stop();
          } catch (_ignore) {}
        }
      }
      if (this._videoEl) {
        this._videoEl.srcObject = null;
        if (this._videoEl.parentNode) this._videoEl.parentNode.removeChild(this._videoEl);
      }
      this._stream = null;
      this._videoTrack = null;
      this._videoEl = null;
      this._detector = null;
      this._zbarScanner = null;
      this._detectInFlight = false;
    }

    async _startHtml5Qrcode() {
      const container = document.getElementById(this.containerId);
      if (!container) throw new Error(`找不到扫码容器 #${this.containerId}`);
      container.innerHTML = "";

      const Fmt = global.Html5QrcodeSupportedFormats;
      const formatsToSupport = Fmt ? [Fmt.EAN_13] : undefined;

      const qr = new global.Html5Qrcode(this.containerId, {
        formatsToSupport,
        useBarCodeDetectorIfSupported: false,
        verbose: false,
      });

      const scanConfig = {
        fps: 15,
        qrbox: (viewfinderWidth, viewfinderHeight) => ({
          width: Math.max(180, Math.floor(Math.min(viewfinderWidth * 0.84, 320))),
          height: Math.max(100, Math.floor(Math.min(viewfinderHeight * 0.48, 130))),
        }),
        disableFlip: false,
      };

      await qr.start(
        { facingMode: "environment" },
        scanConfig,
        (decodedText) => {
          this._handleDecoded(decodedText, { format: "EAN_13" });
        },
        () => {}
      );

      const shadedRegion = container.querySelector("#qr-shaded-region");
      if (shadedRegion) {
        shadedRegion.style.display = "none";
        shadedRegion.setAttribute("aria-hidden", "true");
      }

      this._html5Qrcode = qr;
      this._engine = "html5-qrcode";
      this._running = true;
      this._paused = false;
      this._consensus = { code: null, count: 0, lastAt: 0 };

      let torchSupported = false;
      let zoomPresets = [];
      try {
        if (typeof qr.getRunningTrackCameraCapabilities === "function") {
          const camCaps = qr.getRunningTrackCameraCapabilities();
          if (camCaps && typeof camCaps.torchFeature === "function") {
            torchSupported = Boolean(camCaps.torchFeature().isSupported());
          }
        }
        if (typeof qr.getRunningTrackCapabilities === "function") {
          const trackCaps = qr.getRunningTrackCapabilities();
          if (!torchSupported) torchSupported = Boolean(trackCaps && trackCaps.torch);
          if (trackCaps && trackCaps.zoom) zoomPresets = computeZoomPresets(trackCaps.zoom);
        }
      } catch (_ignore) {}

      this._torchSupported = torchSupported;
      this._torchEnabled = false;
      this._zoomPresets = zoomPresets;
      this._zoomSupported = zoomPresets.length >= 2;
      this._zoomCurrent = zoomPresets.length ? zoomPresets[0] : 1;

      this.onTorchChange(this._torchSupported, this._torchEnabled);
      this.onZoomChange({
        supported: this._zoomSupported,
        current: this._zoomCurrent,
        presets: this._zoomPresets.slice(),
      });
      this.onStatus("html5_qrcode_started");
    }

    async _stopHtml5Qrcode() {
      const qr = this._html5Qrcode;
      this._html5Qrcode = null;
      if (!qr) return;
      try {
        if (qr.isScanning) await qr.stop();
      } catch (_ignore) {}
      try {
        qr.clear();
      } catch (_ignore) {}
    }

    async stop() {
      this._running = false;
      this._paused = false;
      this._consensus = { code: null, count: 0, lastAt: 0 };
      if (this._engine === "native" || this._engine === "zbar-wasm") {
        await this._stopDirectCamera();
      } else if (this._engine === "html5-qrcode") {
        await this._stopHtml5Qrcode();
      }
      this._engine = null;
      this._torchSupported = false;
      this._torchEnabled = false;
      this._zoomSupported = false;
      this._zoomPresets = [];
      this._zoomCurrent = 1;
      this.onTorchChange(false, false);
      this.onZoomChange({ supported: false, current: 1, presets: [] });
      this.onStatus("stopped");
    }

    async setTorch(enabled) {
      if (!this._running || !this._torchSupported) return false;
      const nextState = Boolean(enabled);
      try {
        if ((this._engine === "native" || this._engine === "zbar-wasm") && this._videoTrack) {
          await this._videoTrack.applyConstraints({ advanced: [{ torch: nextState }] });
        } else if (this._engine === "html5-qrcode" && this._html5Qrcode) {
          let applied = false;
          if (typeof this._html5Qrcode.getRunningTrackCameraCapabilities === "function") {
            const camCaps = this._html5Qrcode.getRunningTrackCameraCapabilities();
            if (camCaps && typeof camCaps.torchFeature === "function") {
              const torch = camCaps.torchFeature();
              if (torch && torch.isSupported()) {
                await torch.apply(nextState);
                applied = true;
              }
            }
          }
          if (!applied && typeof this._html5Qrcode.applyVideoConstraints === "function") {
            await this._html5Qrcode.applyVideoConstraints({ advanced: [{ torch: nextState }] });
          }
        }
        this._torchEnabled = nextState;
        this.onTorchChange(this._torchSupported, this._torchEnabled);
        return this._torchEnabled;
      } catch (_err) {
        this._torchSupported = false;
        this._torchEnabled = false;
        this.onTorchChange(false, false);
        return false;
      }
    }

    async toggleTorch() {
      return this.setTorch(!this._torchEnabled);
    }

    async setZoom(level) {
      if (!this._running || !this._zoomSupported) return this._zoomCurrent;
      const target = Number(level);
      if (!Number.isFinite(target) || target <= 0) return this._zoomCurrent;
      try {
        if ((this._engine === "native" || this._engine === "zbar-wasm") && this._videoTrack) {
          await this._videoTrack.applyConstraints({ advanced: [{ zoom: target }] });
        } else if (
          this._engine === "html5-qrcode" &&
          this._html5Qrcode &&
          typeof this._html5Qrcode.applyVideoConstraints === "function"
        ) {
          await this._html5Qrcode.applyVideoConstraints({ advanced: [{ zoom: target }] });
        }
        this._zoomCurrent = target;
        this.onZoomChange({
          supported: this._zoomSupported,
          current: this._zoomCurrent,
          presets: this._zoomPresets.slice(),
        });
        return this._zoomCurrent;
      } catch (_err) {
        return this._zoomCurrent;
      }
    }

    async cycleZoom() {
      if (!this._zoomSupported || this._zoomPresets.length < 2) return this._zoomCurrent;
      const idx = this._zoomPresets.findIndex((z) => Math.abs(z - this._zoomCurrent) < 0.05);
      const next = this._zoomPresets[(idx + 1) % this._zoomPresets.length];
      return this.setZoom(next);
    }

    async triggerRefocus(normX, normY) {
      if (!this._running) return false;
      const track = this._videoTrack;
      if (!track || typeof track.getCapabilities !== "function") return false;
      try {
        const caps = track.getCapabilities();
        if (!caps) return false;
        const adv = {};
        if (caps.pointsOfInterest && typeof normX === "number" && typeof normY === "number") {
          adv.pointsOfInterest = [
            { x: Math.min(1, Math.max(0, normX)), y: Math.min(1, Math.max(0, normY)) },
          ];
        }
        if (Array.isArray(caps.focusMode)) {
          if (caps.focusMode.includes("single-shot")) {
            await track.applyConstraints({
              advanced: [Object.assign({ focusMode: "single-shot" }, adv)],
            });
            if (caps.focusMode.includes("continuous")) {
              setTimeout(() => {
                if (this._running && this._videoTrack === track) {
                  track
                    .applyConstraints({ advanced: [{ focusMode: "continuous" }] })
                    .catch(() => {});
                }
              }, 300);
            }
            return true;
          }
          if (caps.focusMode.includes("continuous")) {
            await track.applyConstraints({
              advanced: [Object.assign({ focusMode: "continuous" }, adv)],
            });
            return true;
          }
        }
      } catch (_ignore) {}
      return false;
    }

    _ensureFileScratchEl() {
      if (this._fileScannerElId && document.getElementById(this._fileScannerElId)) {
        return this._fileScannerElId;
      }
      const id = "isbn-photo-decoder-scratch";
      let el = document.getElementById(id);
      if (!el) {
        el = document.createElement("div");
        el.id = id;
        el.style.position = "fixed";
        el.style.left = "-9999px";
        el.style.top = "-9999px";
        el.style.width = "1px";
        el.style.height = "1px";
        el.style.overflow = "hidden";
        el.setAttribute("aria-hidden", "true");
        document.body.appendChild(el);
      }
      this._fileScannerElId = id;
      return id;
    }

    async _decodeImageWithNative(imgEl) {
      const supported = await detectNativeSupportedFormats();
      if (!supported.includes("ean_13")) return null;
      const detector = new global.BarcodeDetector({ formats: ["ean_13"] });
      const results = await detector.detect(imgEl);
      if (!Array.isArray(results) || results.length === 0) return null;
      for (const item of results) {
        const isbn = normalizeIsbn(item && item.rawValue);
        if (isbn) return isbn;
      }
      return null;
    }

    async _decodeImageWithZbar(imgEl) {
      const scanner = await ensureZbarScanner().catch(() => null);
      if (!scanner) return null;
      const variants = [
        { maxDim: 1600, rotateDeg: 0, cropCenterBand: false },
        { maxDim: 1200, rotateDeg: 0, cropCenterBand: true },
        { maxDim: 1200, rotateDeg: 90, cropCenterBand: false },
        { maxDim: 800, rotateDeg: 0, cropCenterBand: false },
      ];
      for (const v of variants) {
        const { canvas, ctx } = renderCanvasElement(
          imgEl,
          v.maxDim,
          v.rotateDeg,
          v.cropCenterBand
        );
        const imageData = ctx.getImageData(0, 0, canvas.width, canvas.height);
        const symbols = await global.zbarWasm.scanImageData(imageData, scanner);
        if (!Array.isArray(symbols) || symbols.length === 0) continue;
        const sorted = symbols.slice().sort((a, b) => (b.quality || 0) - (a.quality || 0));
        for (const sym of sorted) {
          const text = sym && typeof sym.decode === "function" ? sym.decode() : "";
          const isbn = normalizeIsbn(text);
          if (isbn) return isbn;
        }
      }
      return null;
    }

    async _decodeFileWithHtml5Qrcode(file) {
      if (!global.Html5Qrcode) return null;
      const scratchId = this._ensureFileScratchEl();
      const Fmt = global.Html5QrcodeSupportedFormats;
      const formatsToSupport = Fmt ? [Fmt.EAN_13] : undefined;
      const qr = new global.Html5Qrcode(scratchId, {
        formatsToSupport,
        useBarCodeDetectorIfSupported: false,
        verbose: false,
      });
      try {
        const decodedText = await qr.scanFile(file, false);
        return normalizeIsbn(decodedText);
      } catch (_err) {
        return null;
      } finally {
        try {
          qr.clear();
        } catch (_ignore) {}
      }
    }

    async scanImageFile(file) {
      if (!file) throw new Error("未选择图片文件");

      let imgEl = null;
      try {
        imgEl = await loadImageFromFile(file);
      } catch (_ignore) {}

      if (imgEl) {
        try {
          const nativeIsbn = await this._decodeImageWithNative(imgEl);
          if (nativeIsbn) return { isbn: nativeIsbn, engine: "native-photo" };
        } catch (_ignore) {}
      }

      if (imgEl) {
        try {
          const wasmIsbn = await this._decodeImageWithZbar(imgEl);
          if (wasmIsbn) return { isbn: wasmIsbn, engine: "zbar-wasm-photo" };
        } catch (_ignore) {}
      }

      const directIsbn = await this._decodeFileWithHtml5Qrcode(file);
      if (directIsbn) return { isbn: directIsbn, engine: "html5-qrcode-photo" };

      if (imgEl) {
        try {
          const variants = [
            { maxDim: 1280, rotateDeg: 0, cropCenterBand: true },
            { maxDim: 1280, rotateDeg: 90, cropCenterBand: false },
          ];
          for (const v of variants) {
            const { canvas } = renderCanvasElement(
              imgEl,
              v.maxDim,
              v.rotateDeg,
              v.cropCenterBand
            );
            const variantFile = await canvasToJpegFile(canvas);
            const isbn = await this._decodeFileWithHtml5Qrcode(variantFile);
            if (isbn) return { isbn, engine: "html5-qrcode-photo-enhanced" };
          }
        } catch (_ignore) {}
      }

      throw new Error("未能从照片中识别出有效的 ISBN 图书条码，请靠近条码、保持清晰并重拍。");
    }
  }

  global.IsbnCameraScanner = IsbnCameraScanner;
})(window);
