/**
 * 家藏书阁 · 手机扫码台前端控制器 (纯图书版)
 * - 纯 ISBN-13 / ISBN-10 识别（支持 1x/1.5x/2x 变焦 + 点击对焦 + 手电筒 + HTTP 拍照兜底）
 * - 三大模式共享实时镜头：直接入库 / 推至电脑大屏 / 防重查书（切入防重查书保持镜头连扫！）
 * - 非阻塞连续扫码流水线（最高 3 路并发，乐观卡片秒出）+ SSE 实时刷新后台下载的真实封面
 * - 断网 localStorage 离线暂存队列与一键同步、书架列表离线缓存
 */
(function () {
  "use strict";

  const STORAGE_KEYS = {
    SHELVES: "home_library_mobile_shelves_v1",
    SELECTED_SHELF: "home_library_mobile_selected_shelf_v1",
    OFFLINE_QUEUE: "home_library_mobile_offline_queue_v1",
    HISTORY: "home_library_mobile_history_v1",
    MUTED: "home_library_mobile_muted_v1",
    THEME: "home_library_theme",
    MODE: "home_library_mobile_mode_v1",
  };

  const MAX_HISTORY_ITEMS = 50;
  const MAX_CONCURRENT_SCANS = 3;
  const REQUEST_TIMEOUT_MS = 14000;

  const READ_STATUS_LABELS = {
    unread: "未读",
    reading: "在读",
    read: "已读",
    shelved: "搁置",
  };

  const els = {
    connPill: document.getElementById("conn-pill"),
    connLabel: document.getElementById("conn-label"),
    btnSound: document.getElementById("btn-sound"),
    iconSoundOn: document.getElementById("icon-sound-on"),
    iconSoundOff: document.getElementById("icon-sound-off"),
    btnTheme: document.getElementById("btn-theme"),
    shelfSelect: document.getElementById("shelf-select"),

    offlineQueueBar: document.getElementById("offline-queue-bar"),
    offlineQueueBadge: document.getElementById("offline-queue-badge"),
    btnViewQueue: document.getElementById("btn-view-queue"),
    btnSyncQueue: document.getElementById("btn-sync-queue"),

    modeTabs: Array.from(document.querySelectorAll(".mode-tab")),
    panelScanner: document.getElementById("panel-scanner"),
    panelLookup: document.getElementById("panel-lookup"),
    modeHint: document.getElementById("mode-hint"),

    viewfinderCard: document.getElementById("viewfinder-card"),
    scannerViewport: document.getElementById("scanner-viewport"),
    focusRing: document.getElementById("focus-ring"),
    vfStatusPill: document.getElementById("vf-status-pill"),
    vfIdle: document.getElementById("vf-idle"),
    vfIdleTitle: document.getElementById("vf-idle-title"),
    vfIdleDesc: document.getElementById("vf-idle-desc"),
    vfIdleActions: document.getElementById("vf-idle-actions"),
    btnStartCamera: document.getElementById("btn-start-camera"),
    btnZoom: document.getElementById("btn-zoom"),
    zoomLabel: document.getElementById("zoom-label"),
    btnTorch: document.getElementById("btn-torch"),
    btnCameraToggle: document.getElementById("btn-camera-toggle"),
    cameraToggleLabel: document.getElementById("camera-toggle-label"),

    photoFileInput: document.getElementById("photo-file-input"),
    btnPhotoScan: document.getElementById("btn-photo-scan"),
    btnPhotoLabel: document.getElementById("btn-photo-label"),
    manualForm: document.getElementById("manual-isbn-form"),
    manualInput: document.getElementById("manual-isbn-input"),
    btnManualSubmit: document.getElementById("btn-manual-submit"),
    manualParsePreview: document.getElementById("manual-parse-preview"),

    feedbackBanner: document.getElementById("feedback-banner"),
    feedbackText: document.getElementById("feedback-text"),
    feedbackAction: document.getElementById("feedback-action"),

    historyCount: document.getElementById("history-count"),
    inflightBadge: document.getElementById("inflight-badge"),
    historyList: document.getElementById("history-list"),
    btnClearHistory: document.getElementById("btn-clear-history"),

    lookupInput: document.getElementById("lookup-input"),
    lookupPhotoInput: document.getElementById("lookup-photo-input"),
    btnLookupPhoto: document.getElementById("btn-lookup-photo"),
    lookupVerdict: document.getElementById("lookup-verdict"),
    lookupCount: document.getElementById("lookup-count"),
    lookupList: document.getElementById("lookup-list"),
    btnLookupClear: document.getElementById("btn-lookup-clear"),

    queueSheet: document.getElementById("queue-sheet"),
    queueSheetList: document.getElementById("queue-sheet-list"),
    btnCloseQueue: document.getElementById("btn-close-queue"),
    btnSheetClear: document.getElementById("btn-sheet-clear"),
    btnSheetSync: document.getElementById("btn-sheet-sync"),
  };

  const state = {
    mode: "checkin", // "checkin" | "push" | "lookup"
    serverOnline: true,
    serverOfflineMode: false,
    shelves: [],
    selectedShelfId: "",
    offlineQueue: [],
    history: [],
    lookupItems: [],
    muted: false,
    syncing: false,
    lanInfo: null,
    lookupTimer: null,
    lookupRequestSeq: 0,
    scanner: null,
    audioCtx: null,
    scanQueue: [],
    activeScans: 0,
    inFlightIsbns: new Set(),
    eventSource: null,
    sseRetryTimer: null,
  };

  function loadJson(key, fallback) {
    try {
      const raw = localStorage.getItem(key);
      if (!raw) return fallback;
      const parsed = JSON.parse(raw);
      return parsed == null ? fallback : parsed;
    } catch (_err) {
      return fallback;
    }
  }

  function saveJson(key, value) {
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch (_err) {}
  }

  function escapeHtml(str) {
    return String(str == null ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatTime(isoOrTs) {
    const d = isoOrTs ? new Date(isoOrTs) : new Date();
    if (Number.isNaN(d.getTime())) return "";
    return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(
      2,
      "0"
    )}:${String(d.getSeconds()).padStart(2, "0")}`;
  }

  function normalizeIsbnClient(raw) {
    if (window.IsbnCameraScanner && typeof window.IsbnCameraScanner.normalizeIsbn === "function") {
      return window.IsbnCameraScanner.normalizeIsbn(raw);
    }
    return null;
  }

  // ---------- Web Audio & Haptics ----------
  function ensureAudioContext() {
    if (state.muted) return null;
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return null;
    if (!state.audioCtx) state.audioCtx = new AudioCtx();
    if (state.audioCtx.state === "suspended") state.audioCtx.resume().catch(() => {});
    return state.audioCtx;
  }

  function playTone(freq, startOffsetSec, durationSec, gainVal, type) {
    const ctx = ensureAudioContext();
    if (!ctx) return;
    try {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = type || "sine";
      osc.frequency.setValueAtTime(freq, ctx.currentTime + startOffsetSec);
      gain.gain.setValueAtTime(0.0001, ctx.currentTime + startOffsetSec);
      gain.gain.exponentialRampToValueAtTime(gainVal, ctx.currentTime + startOffsetSec + 0.01);
      gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + startOffsetSec + durationSec);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(ctx.currentTime + startOffsetSec);
      osc.stop(ctx.currentTime + startOffsetSec + durationSec + 0.02);
    } catch (_err) {}
  }

  function feedbackSignal(kind) {
    if (!state.muted) {
      if (kind === "locked") {
        playTone(1046.5, 0, 0.075, 0.14, "triangle");
      } else if (kind === "created" || kind === "incremented") {
        playTone(880, 0, 0.08, 0.12, "triangle");
        playTone(1320, 0.075, 0.12, 0.14, "triangle");
      } else if (kind === "pushed") {
        playTone(1174.66, 0, 0.09, 0.13, "sine");
      } else if (kind === "duplicate") {
        playTone(523.25, 0, 0.09, 0.15, "sine");
        playTone(523.25, 0.13, 0.11, 0.15, "sine");
      } else if (kind === "offline") {
        playTone(659.25, 0, 0.09, 0.13, "sine");
        playTone(493.88, 0.1, 0.13, 0.13, "sine");
      } else if (kind === "error") {
        playTone(220, 0, 0.18, 0.15, "sawtooth");
      }
    }

    if (!state.muted && typeof navigator.vibrate === "function") {
      try {
        if (kind === "locked") navigator.vibrate(38);
        else if (kind === "created" || kind === "incremented") navigator.vibrate(45);
        else if (kind === "pushed") navigator.vibrate(35);
        else if (kind === "duplicate") navigator.vibrate([70, 50, 70]);
        else if (kind === "offline") navigator.vibrate([45, 40, 45]);
        else if (kind === "error") navigator.vibrate([120, 45, 120]);
      } catch (_ignore) {}
    }
  }

  // ---------- HTTP Helper ----------
  async function apiFetch(url, options) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
    try {
      const resp = await fetch(
        url,
        Object.assign({ cache: "no-store", signal: controller.signal }, options)
      );
      const isJson = (resp.headers.get("content-type") || "").includes("application/json");
      const data = isJson ? await resp.json().catch(() => null) : null;
      return { ok: resp.ok, status: resp.status, data };
    } catch (err) {
      return { ok: false, status: 0, networkError: true, error: err };
    } finally {
      clearTimeout(timer);
    }
  }

  // ---------- Live SSE for Real Book Cover Updates ----------
  function connectSse() {
    if (typeof window.EventSource !== "function") return;
    if (state.eventSource) {
      try {
        state.eventSource.close();
      } catch (_ignore) {}
      state.eventSource = null;
    }
    clearTimeout(state.sseRetryTimer);

    try {
      const es = new EventSource("/api/events");
      state.eventSource = es;

      es.addEventListener("book_updated", (ev) => {
        try {
          const payload = JSON.parse(ev.data);
          if (payload && payload.book) applyLiveBookUpdate(payload.book);
        } catch (_ignore) {}
      });

      es.addEventListener("shelf_updated", () => {
        refreshShelves();
      });

      es.onerror = () => {
        try {
          es.close();
        } catch (_ignore) {}
        if (state.eventSource === es) state.eventSource = null;
        if (!document.hidden) {
          clearTimeout(state.sseRetryTimer);
          state.sseRetryTimer = setTimeout(connectSse, 5000);
        }
      };
    } catch (_ignore) {}
  }

  function disconnectSse() {
    clearTimeout(state.sseRetryTimer);
    if (state.eventSource) {
      try {
        state.eventSource.close();
      } catch (_ignore) {}
      state.eventSource = null;
    }
  }

  function applyLiveBookUpdate(book) {
    if (!book) return;
    let historyChanged = false;
    for (const item of state.history) {
      const sameId = item.book_id != null && book.id != null && item.book_id === book.id;
      const sameIsbn = !item.local_offline && item.isbn && book.isbn && item.isbn === book.isbn;
      if (sameId || sameIsbn) {
        item.book_id = book.id;
        if (book.title) item.title = book.title;
        if (Array.isArray(book.authors)) item.authors = book.authors;
        if (book.publisher) item.publisher = book.publisher;
        if (book.shelf_name) item.shelf_name = book.shelf_name;
        if (typeof book.copies === "number") item.copies = book.copies;
        if (book.metadata_status) item.metadata_status = book.metadata_status;
        if (book.has_cover && book.cover_thumb_url) item.cover_thumb_url = book.cover_thumb_url;
        historyChanged = true;
      }
    }
    if (historyChanged) {
      persistHistory();
      renderHistory();
    }

    if (state.mode === "lookup" && state.lookupItems.length > 0) {
      let lookupChanged = false;
      for (let i = 0; i < state.lookupItems.length; i++) {
        if (state.lookupItems[i].id === book.id) {
          state.lookupItems[i] = book;
          lookupChanged = true;
        }
      }
      if (lookupChanged) renderLookupList(state.lookupItems);
    }
  }

  function updateConnectionUI() {
    if (!state.serverOnline) {
      els.connPill.classList.add("offline");
      els.connLabel.textContent = "断网暂存";
    } else if (state.serverOfflineMode) {
      els.connPill.classList.add("offline");
      els.connLabel.textContent = "离线入库";
    } else {
      els.connPill.classList.remove("offline");
      els.connLabel.textContent = window.isSecureContext ? "HTTPS 在线" : "在线";
    }
  }

  function updateRunningStatusPill() {
    if (!state.scanner || !state.scanner.isRunning) return;
    const engine = state.scanner.engine;
    const engineLabel =
      engine === "native" ? "原生加速" : engine === "zbar-wasm" ? "WASM高速" : "兼容引擎";
    els.vfStatusPill.textContent = `实时扫码中 · ${engineLabel}`;
  }

  function applyTheme(theme) {
    const isDark = theme === "dark";
    document.documentElement.setAttribute("data-theme", isDark ? "dark" : "light");
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", isDark ? "#17191C" : "#FAF7F2");
    try {
      localStorage.setItem(STORAGE_KEYS.THEME, isDark ? "dark" : "light");
    } catch (_err) {}
  }

  function applyMutedUI() {
    els.btnSound.classList.toggle("muted", state.muted);
    els.iconSoundOn.hidden = state.muted;
    els.iconSoundOff.hidden = !state.muted;
  }

  function updateInflightUI() {
    const totalPending = state.activeScans + state.scanQueue.length;
    if (els.inflightBadge) {
      els.inflightBadge.hidden = totalPending === 0;
      els.inflightBadge.textContent = `识别中 ${totalPending}`;
    }
  }

  function renderManualParsePreview() {
    const raw = els.manualInput.value.trim();
    if (!raw) {
      els.manualParsePreview.hidden = true;
      els.manualParsePreview.innerHTML = "";
      return;
    }
    const isbn = normalizeIsbnClient(raw);
    els.manualParsePreview.hidden = false;
    if (isbn) {
      els.manualParsePreview.className = "parse-preview valid";
      els.manualParsePreview.innerHTML = `
        <span class="tag-pill pub-book">有效 ISBN</span>
        <span class="tag-pill isbn">${escapeHtml(isbn)}</span>
      `;
    } else {
      els.manualParsePreview.className = "parse-preview invalid";
      els.manualParsePreview.textContent = "请输入有效的 10 位或 13 位 ISBN 图书条码";
    }
  }

  let feedbackHideTimer = null;

  function showFeedback(kind, message, actionOpts) {
    clearTimeout(feedbackHideTimer);
    els.feedbackBanner.className = `feedback-banner ${kind}`;
    els.feedbackText.textContent = message;
    if (actionOpts && actionOpts.label && typeof actionOpts.onClick === "function") {
      els.feedbackAction.textContent = actionOpts.label;
      els.feedbackAction.hidden = false;
      els.feedbackAction.onclick = actionOpts.onClick;
    } else {
      els.feedbackAction.hidden = true;
      els.feedbackAction.onclick = null;
    }
    els.feedbackBanner.hidden = false;

    if (!actionOpts || !actionOpts.sticky) {
      feedbackHideTimer = setTimeout(() => {
        els.feedbackBanner.hidden = true;
      }, 6500);
    }
  }

  // ---------- Shelves ----------
  function getSelectedShelfIdInt() {
    if (!state.selectedShelfId) return null;
    const n = Number(state.selectedShelfId);
    return Number.isInteger(n) && n > 0 ? n : null;
  }

  function getShelfNameById(shelfId) {
    if (shelfId == null || shelfId === "") return "未指定书架";
    const found = state.shelves.find((s) => String(s.id) === String(shelfId));
    return found ? found.name : `书架 #${shelfId}`;
  }

  function renderShelfOptions() {
    const current = state.selectedShelfId;
    const optionsHtml = ['<option value="">暂不指定书架</option>'];
    for (const shelf of state.shelves) {
      const countText = typeof shelf.book_count === "number" ? `（${shelf.book_count}本）` : "";
      optionsHtml.push(
        `<option value="${escapeHtml(shelf.id)}">${escapeHtml(shelf.name)}${countText}</option>`
      );
    }
    els.shelfSelect.innerHTML = optionsHtml.join("");

    if (current && state.shelves.some((s) => String(s.id) === String(current))) {
      els.shelfSelect.value = String(current);
    } else if (
      !current &&
      state.shelves.length > 0 &&
      localStorage.getItem(STORAGE_KEYS.SELECTED_SHELF) === null
    ) {
      state.selectedShelfId = String(state.shelves[0].id);
      els.shelfSelect.value = state.selectedShelfId;
      saveJson(STORAGE_KEYS.SELECTED_SHELF, state.selectedShelfId);
    } else {
      els.shelfSelect.value = "";
    }
  }

  async function refreshShelves() {
    const res = await apiFetch("/api/shelves");
    if (res.ok && res.data && Array.isArray(res.data.items)) {
      state.shelves = res.data.items;
      saveJson(STORAGE_KEYS.SHELVES, state.shelves);
      renderShelfOptions();
      state.serverOnline = true;
      updateConnectionUI();
    } else if (res.networkError) {
      state.serverOnline = false;
      updateConnectionUI();
    }
  }

  async function refreshHealthAndLan() {
    const health = await apiFetch("/api/health");
    if (health.ok && health.data) {
      state.serverOnline = true;
      state.serverOfflineMode = Boolean(health.data.offline_mode);
    } else if (health.networkError) {
      state.serverOnline = false;
    }
    updateConnectionUI();

    if (!window.isSecureContext && state.serverOnline) {
      const lan = await apiFetch("/api/lan/info");
      if (lan.ok && lan.data) {
        state.lanInfo = lan.data;
        renderIdleOverlay();
      }
    }
  }

  // ---------- Offline Queue ----------
  function renderOfflineQueueBar() {
    const count = state.offlineQueue.length;
    els.offlineQueueBar.hidden = count === 0;
    els.offlineQueueBadge.textContent = `离线暂存 ${count} 本 — 一键同步`;
    els.btnSyncQueue.disabled = state.syncing;
    els.btnSyncQueue.textContent = state.syncing ? "同步中..." : "一键同步";
    if (!els.queueSheet.hidden) renderQueueSheet();
  }

  function enqueueOfflineScan(entry) {
    const idx = state.offlineQueue.findIndex(
      (item) => item.isbn === entry.isbn && Boolean(item.push_only) === Boolean(entry.push_only)
    );
    if (idx >= 0) {
      state.offlineQueue[idx] = Object.assign({}, state.offlineQueue[idx], entry);
    } else {
      state.offlineQueue.push(entry);
    }
    saveJson(STORAGE_KEYS.OFFLINE_QUEUE, state.offlineQueue);
    renderOfflineQueueBar();
  }

  function removeOfflineQueueItem(id) {
    state.offlineQueue = state.offlineQueue.filter((item) => item.id !== id);
    saveJson(STORAGE_KEYS.OFFLINE_QUEUE, state.offlineQueue);
    renderOfflineQueueBar();
  }

  function renderQueueSheet() {
    if (state.offlineQueue.length === 0) {
      els.queueSheetList.innerHTML = '<div class="empty-state">当前没有离线暂存记录。</div>';
      els.btnSheetSync.disabled = true;
      return;
    }
    els.btnSheetSync.disabled = state.syncing;
    els.queueSheetList.innerHTML = state.offlineQueue
      .map(
        (item) => `
        <div class="queue-row">
          <div>
            <div class="queue-row-isbn">${escapeHtml(item.isbn || "")}</div>
            <div class="queue-row-sub">
              ${item.push_only ? "推至电脑大屏" : `书架：${escapeHtml(item.shelf_name || "未指定")}`}
              · ${escapeHtml(formatTime(item.scanned_at))}
            </div>
          </div>
          <button class="btn-mini" type="button" data-remove-queue="${escapeHtml(item.id)}">移除</button>
        </div>`
      )
      .join("");
  }

  async function syncOfflineQueue() {
    if (state.syncing || state.offlineQueue.length === 0) return;
    state.syncing = true;
    renderOfflineQueueBar();

    const total = state.offlineQueue.length;
    const remaining = [];
    let syncedCount = 0;
    let duplicateCount = 0;
    let invalidCount = 0;
    let networkStopped = false;

    for (let i = 0; i < state.offlineQueue.length; i++) {
      const item = state.offlineQueue[i];
      if (networkStopped) {
        remaining.push(item);
        continue;
      }
      els.btnSyncQueue.textContent = `同步 ${i + 1}/${total}`;
      const res = await apiFetch("/api/scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          isbn: item.isbn,
          shelf_id: item.shelf_id,
          source: item.source || "mobile_camera",
          push_only: Boolean(item.push_only),
          force_add_copy: false,
        }),
      });

      if (res.networkError || res.status >= 500) {
        networkStopped = true;
        state.serverOnline = false;
        remaining.push(item);
        continue;
      }

      state.serverOnline = true;
      if (res.ok && res.data) {
        syncedCount += 1;
        if (res.data.action === "duplicate") duplicateCount += 1;
        upsertHistoryFromScanResponse(null, res.data, item.shelf_name);
      } else if (res.status === 400) {
        invalidCount += 1;
      } else {
        remaining.push(item);
      }
    }

    state.offlineQueue = remaining;
    saveJson(STORAGE_KEYS.OFFLINE_QUEUE, state.offlineQueue);
    state.syncing = false;
    updateConnectionUI();
    renderOfflineQueueBar();

    if (networkStopped) {
      feedbackSignal("error");
      showFeedback(
        "warning",
        `服务器暂不可达，已同步 ${syncedCount} 条，剩余 ${remaining.length} 条仍安全暂存在手机本地。`
      );
    } else {
      feedbackSignal("created");
      const parts = [`同步完成：处理 ${syncedCount} 条`];
      if (duplicateCount > 0) parts.push(`其中重复 ${duplicateCount} 条`);
      if (invalidCount > 0) parts.push(`跳过无效条码 ${invalidCount} 条`);
      showFeedback("success", parts.join("，"));
      refreshShelves();
    }
  }

  // ---------- History Rendering & Optimistic Updates ----------
  function persistHistory() {
    const settled = state.history.filter((h) => !h.resolving).slice(0, MAX_HISTORY_ITEMS);
    saveJson(STORAGE_KEYS.HISTORY, settled);
  }

  function pushOrReplaceHistoryEntry(tempId, entry) {
    if (tempId) {
      const idx = state.history.findIndex((h) => h.id === tempId);
      if (idx >= 0) {
        state.history[idx] = Object.assign({}, entry, { id: tempId });
        persistHistory();
        renderHistory();
        return;
      }
    }
    state.history = state.history.filter(
      (h) => !(h.local_offline && h.isbn === entry.isbn)
    );
    state.history.unshift(entry);
    if (state.history.length > MAX_HISTORY_ITEMS) {
      state.history = state.history.slice(0, MAX_HISTORY_ITEMS);
    }
    persistHistory();
    renderHistory();
  }

  function upsertHistoryFromScanResponse(tempId, data, fallbackShelfName) {
    const book = data.book || null;
    const preview = data.preview || null;
    const isbn = data.isbn || (book && book.isbn) || "";
    const title = (book && book.title) || (preview && preview.title) || `ISBN ${isbn}`;
    const authors = (book && book.authors) || (preview && preview.authors) || [];
    const publisher = (book && book.publisher) || (preview && preview.publisher) || "";
    const shelfName =
      (book && book.shelf_name) ||
      (data.action === "pushed" ? "推送至电脑大屏" : fallbackShelfName || "未指定书架");

    pushOrReplaceHistoryEntry(tempId, {
      id: tempId || `${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
      action: data.action,
      isbn,
      book_id: book ? book.id : null,
      title,
      authors: Array.isArray(authors) ? authors : [String(authors)],
      publisher,
      shelf_name: shelfName,
      copies: book ? book.copies : 1,
      metadata_status: book ? book.metadata_status : data.offline ? "pending" : "complete",
      cover_thumb_url: book && book.has_cover ? book.cover_thumb_url : null,
      exists: Boolean(data.exists),
      local_offline: false,
      resolving: false,
      time: new Date().toISOString(),
    });
  }

  function renderCoverHtml(title, coverThumbUrl, resolving) {
    if (coverThumbUrl) {
      return `<div class="book-cover"><img src="${escapeHtml(
        coverThumbUrl
      )}" alt="" loading="lazy" decoding="async"></div>`;
    }
    if (resolving) {
      return '<div class="book-cover is-loading"><span class="cover-spinner" aria-hidden="true"></span></div>';
    }
    const ch = (String(title || "书").trim().charAt(0) || "书").toUpperCase();
    return `<div class="book-cover"><span class="cover-fallback">${escapeHtml(ch)}</span></div>`;
  }

  function statusBadgeForHistory(item) {
    if (item.resolving) return '<span class="badge resolving">识别中...</span>';
    if (item.error_msg) return '<span class="badge loaned">识别失败</span>';
    if (item.local_offline) return '<span class="badge offline">离线暂存</span>';
    if (item.action === "duplicate") {
      return `<span class="badge duplicate">已有藏书 (${item.copies || 1}册)</span>`;
    }
    if (item.action === "incremented") {
      return `<span class="badge created">复本 +1 (${item.copies || 2}册)</span>`;
    }
    if (item.action === "pushed") {
      return item.exists
        ? '<span class="badge pushed">已推电脑 · 已有</span>'
        : '<span class="badge pushed">已推至电脑</span>';
    }
    if (item.action === "queued_offline" || item.metadata_status === "pending") {
      return '<span class="badge pending">待联网补全</span>';
    }
    return '<span class="badge created">已入库</span>';
  }

  function renderHistory() {
    els.historyCount.textContent = String(state.history.length);
    if (state.history.length === 0) {
      els.historyList.innerHTML =
        '<div class="empty-state"><strong>暂无扫码记录</strong><p>对准书背 ISBN 条码即可极速连扫，无需等待上一本查完即可扫下一本。</p></div>';
      return;
    }

    els.historyList.innerHTML = state.history
      .map((item) => {
        const metaLine = item.error_msg
          ? item.error_msg
          : [
              Array.isArray(item.authors) && item.authors.length ? item.authors.join(" / ") : "",
              item.publisher || "",
            ]
              .filter(Boolean)
              .join(" · ");

        const addCopyBtn =
          item.action === "duplicate" && !item.local_offline && !item.resolving
            ? `<button class="btn-mini accent" type="button" data-add-copy="${escapeHtml(
                item.isbn || ""
              )}">+1 复本</button>`
            : "";

        const cls = [
          "book-card",
          item.local_offline ? "is-offline-queued" : "",
          item.resolving ? "is-resolving" : "",
        ]
          .filter(Boolean)
          .join(" ");

        return `
        <article class="${cls}">
          ${renderCoverHtml(item.title, item.cover_thumb_url, item.resolving)}
          <div class="book-body">
            <div class="book-top-row">
              <h3 class="book-title">${escapeHtml(item.title)}</h3>
              ${statusBadgeForHistory(item)}
            </div>
            ${metaLine ? `<div class="book-meta">${escapeHtml(metaLine)}</div>` : ""}
            <div class="book-footer">
              <span class="tag-pill">${escapeHtml(item.shelf_name || "未指定书架")}</span>
              <span class="tag-pill isbn">${escapeHtml(item.isbn || "")}</span>
              ${addCopyBtn}
              <span class="card-time">${escapeHtml(formatTime(item.time))}</span>
            </div>
          </div>
        </article>`;
      })
      .join("");
  }

  // ---------- Non-Blocking Concurrent ISBN Scan Pipeline ----------
  function submitScan(rawCode, source, options) {
    const opts = options || {};
    const isbn = normalizeIsbnClient(rawCode);
    if (!isbn) {
      feedbackSignal("error");
      showFeedback("error", `无效的 ISBN 条码：${rawCode || "空"}（请输入 10 位或 13 位标准图书 ISBN）`);
      return;
    }

    const forceAddCopy = Boolean(opts.forceAddCopy);
    if (!forceAddCopy && state.inFlightIsbns.has(isbn)) return;

    const pushOnly = typeof opts.pushOnly === "boolean" ? opts.pushOnly : state.mode === "push";
    const shelfId = getSelectedShelfIdInt();
    const shelfName = getShelfNameById(shelfId);

    els.viewfinderCard.classList.remove("flash-partial");
    els.viewfinderCard.classList.add("flash-success");
    setTimeout(() => els.viewfinderCard.classList.remove("flash-success"), 320);
    feedbackSignal("locked");

    const tempId = `opt_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
    pushOrReplaceHistoryEntry(null, {
      id: tempId,
      action: "resolving",
      isbn,
      book_id: null,
      title: `正在识别 ${isbn} ...`,
      authors: [],
      publisher: pushOnly ? "正在推送至电脑大屏..." : "正在查询书目与真实封面，可继续扫下一本",
      shelf_name: pushOnly ? "推至电脑大屏" : shelfName,
      copies: 1,
      metadata_status: "pending",
      cover_thumb_url: null,
      exists: false,
      local_offline: false,
      resolving: true,
      time: new Date().toISOString(),
    });

    showFeedback("info", `已捕获 ${isbn}，后台识别书目与封面中，可继续扫下一本`);

    state.inFlightIsbns.add(isbn);
    state.scanQueue.push({
      tempId,
      isbn,
      shelfId,
      shelfName,
      source: source || "manual",
      pushOnly,
      forceAddCopy,
      onSettled: typeof opts.onSettled === "function" ? opts.onSettled : null,
    });
    updateInflightUI();
    drainScanQueue();
  }

  function drainScanQueue() {
    while (state.activeScans < MAX_CONCURRENT_SCANS && state.scanQueue.length > 0) {
      const task = state.scanQueue.shift();
      state.activeScans += 1;
      updateInflightUI();
      executeScanTask(task).finally(() => {
        state.activeScans -= 1;
        state.inFlightIsbns.delete(task.isbn);
        updateInflightUI();
        if (task.onSettled) {
          try {
            task.onSettled();
          } catch (_ignore) {}
        }
        drainScanQueue();
      });
    }
  }

  async function executeScanTask(task) {
    const res = await apiFetch("/api/scan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        isbn: task.isbn,
        shelf_id: task.shelfId,
        source: task.source,
        push_only: task.pushOnly,
        force_add_copy: task.forceAddCopy,
      }),
    });

    if (res.networkError || res.status >= 500) {
      state.serverOnline = false;
      updateConnectionUI();

      enqueueOfflineScan({
        id: `${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
        isbn: task.isbn,
        shelf_id: task.shelfId,
        shelf_name: task.shelfName,
        source: task.source,
        push_only: task.pushOnly,
        scanned_at: new Date().toISOString(),
      });

      pushOrReplaceHistoryEntry(task.tempId, {
        id: task.tempId,
        action: "local_offline",
        isbn: task.isbn,
        book_id: null,
        title: `待同步图书 (${task.isbn})`,
        authors: [],
        publisher: "已安全保存在手机本地离线队列",
        shelf_name: task.pushOnly ? "待推至电脑" : task.shelfName,
        copies: 1,
        metadata_status: "pending",
        cover_thumb_url: null,
        exists: false,
        local_offline: true,
        resolving: false,
        time: new Date().toISOString(),
      });

      feedbackSignal("offline");
      showFeedback(
        "warning",
        `连接失败，已将 ${task.isbn} 存入离线队列（共 ${state.offlineQueue.length} 本），恢复局域网后一键同步。`,
        { label: "重试同步", onClick: () => syncOfflineQueue() }
      );
      return;
    }

    state.serverOnline = true;
    updateConnectionUI();

    if (!res.ok || !res.data) {
      feedbackSignal("error");
      const detail = (res.data && res.data.detail) || `请求失败 (${res.status})`;
      pushOrReplaceHistoryEntry(task.tempId, {
        id: task.tempId,
        action: "error",
        isbn: task.isbn,
        book_id: null,
        title: `条码 ${task.isbn}`,
        authors: [],
        publisher: "",
        error_msg: detail,
        shelf_name: task.shelfName,
        copies: 1,
        metadata_status: "pending",
        cover_thumb_url: null,
        exists: false,
        local_offline: false,
        resolving: false,
        time: new Date().toISOString(),
      });
      showFeedback("error", detail);
      return;
    }

    const data = res.data;
    upsertHistoryFromScanResponse(task.tempId, data, task.shelfName);

    const bookTitle =
      (data.book && data.book.title) || (data.preview && data.preview.title) || data.isbn;

    if (data.action === "created") {
      feedbackSignal("created");
      showFeedback(
        "success",
        `已入库《${bookTitle}》→ ${
          data.book && data.book.shelf_name ? data.book.shelf_name : task.shelfName
        }`
      );
    } else if (data.action === "queued_offline") {
      feedbackSignal("offline");
      showFeedback("warning", `已速记《${bookTitle}》（待联网补全书目信息）`);
    } else if (data.action === "duplicate") {
      feedbackSignal("duplicate");
      const where = data.book && data.book.shelf_name ? `，位于 ${data.book.shelf_name}` : "";
      showFeedback(
        "warning",
        `书库已有《${bookTitle}》（共 ${data.book ? data.book.copies : 1} 册${where}）`,
        {
          label: "+1 复本",
          onClick: () =>
            submitScan(data.isbn || task.isbn, task.source, {
              forceAddCopy: true,
              pushOnly: false,
            }),
        }
      );
    } else if (data.action === "incremented") {
      feedbackSignal("incremented");
      showFeedback("success", `《${bookTitle}》复本已增加至 ${data.book ? data.book.copies : 2} 册`);
    } else if (data.action === "pushed") {
      feedbackSignal("pushed");
      showFeedback("info", `已推送至电脑大屏：《${bookTitle}》${data.exists ? "（书库已有）" : ""}`);
    }
  }

  // ---------- Anti-Duplicate Lookup (Live Camera + Photo + Keyword) ----------
  function renderLookupList(items, emptyMessage) {
    if (!items || items.length === 0) {
      els.lookupList.innerHTML = `<div class="empty-state">${escapeHtml(
        emptyMessage || "书库暂无匹配记录。"
      )}</div>`;
      return;
    }
    els.lookupList.innerHTML = items
      .map((book) => {
        const authors = Array.isArray(book.authors) ? book.authors.join(" / ") : "";
        const metaLine = [authors, book.publisher, book.pub_year].filter(Boolean).join(" · ");
        const readLabel = READ_STATUS_LABELS[book.read_status] || "未读";
        const loanBadge = book.is_loaned
          ? `<span class="badge loaned">已借给 ${escapeHtml(
              (book.active_loan && book.active_loan.borrower) || "他人"
            )}</span>`
          : `<span class="badge created">在架 · ${book.copies || 1}册</span>`;

        return `
        <article class="book-card">
          ${renderCoverHtml(book.title, book.has_cover ? book.cover_thumb_url : null, false)}
          <div class="book-body">
            <div class="book-top-row">
              <h3 class="book-title">${escapeHtml(book.title)}</h3>
              ${loanBadge}
            </div>
            ${metaLine ? `<div class="book-meta">${escapeHtml(metaLine)}</div>` : ""}
            <div class="book-footer">
              <span class="tag-pill">${escapeHtml(book.shelf_name || "未指定书架")}</span>
              <span class="tag-pill">${escapeHtml(readLabel)}</span>
              ${book.isbn ? `<span class="tag-pill isbn">${escapeHtml(book.isbn)}</span>` : ""}
            </div>
          </div>
        </article>`;
      })
      .join("");
  }

  function handleDetectedIsbn(isbn, source) {
    if (state.mode === "lookup") {
      els.viewfinderCard.classList.remove("flash-partial");
      els.viewfinderCard.classList.add("flash-success");
      setTimeout(() => els.viewfinderCard.classList.remove("flash-success"), 320);

      els.lookupInput.value = isbn;
      runLookup(isbn, { fromScan: true, scanSource: source || "mobile_camera" });
      return;
    }
    submitScan(isbn, source || "mobile_camera");
  }

  async function runLookup(queryText, options) {
    const opts = options || {};
    const fromScan = Boolean(opts.fromScan);
    const scanSource = opts.scanSource || "mobile_camera";
    const q = String(queryText || "").trim();
    const seq = ++state.lookupRequestSeq;

    if (!q) {
      state.lookupItems = [];
      els.lookupVerdict.hidden = true;
      els.lookupCount.textContent = "0";
      els.lookupList.innerHTML =
        '<div class="empty-state"><strong>防重查书</strong><p>用上方镜头实时扫码，或输入书名 / 作者 / ISBN，秒查家里有没有这本书。</p></div>';
      return;
    }

    const normIsbn = normalizeIsbnClient(q);
    const searchQuery = normIsbn || q;

    if (fromScan) showFeedback("info", `正在查重 ${searchQuery}...`);

    const res = await apiFetch(
      `/api/books?q=${encodeURIComponent(searchQuery)}&page=1&page_size=30`
    );

    if (seq !== state.lookupRequestSeq) return;

    if (res.networkError || !res.ok || !res.data) {
      state.serverOnline = false;
      updateConnectionUI();
      state.lookupItems = [];
      const low = q.toLowerCase();
      const compactQ = q.replace(/[^0-9Xx]/g, "").toUpperCase();
      const localMatches = state.history.filter(
        (h) =>
          (h.title && h.title.toLowerCase().includes(low)) ||
          (h.isbn && h.isbn.toUpperCase().includes(compactQ))
      );
      if (fromScan) {
        feedbackSignal("offline");
        showFeedback("warning", "当前离线，无法连上电脑书库查重，已展示本机缓存匹配结果");
      }
      els.lookupVerdict.hidden = false;
      els.lookupVerdict.innerHTML = `
        <div class="lookup-verdict owned">
          <div>
            <p class="verdict-title">当前未连上电脑书库</p>
            <p class="verdict-sub">仅展示本机最近扫码缓存中匹配的 ${localMatches.length} 条记录。</p>
          </div>
        </div>`;
      els.lookupCount.textContent = String(localMatches.length);
      els.lookupList.innerHTML = localMatches.length
        ? localMatches
            .map(
              (m) => `
          <article class="book-card">
            ${renderCoverHtml(m.title, null, false)}
            <div class="book-body">
              <div class="book-top-row">
                <h3 class="book-title">${escapeHtml(m.title)}</h3>
                ${statusBadgeForHistory(m)}
              </div>
              <div class="book-footer">
                <span class="tag-pill">${escapeHtml(m.shelf_name || "未指定书架")}</span>
                <span class="tag-pill isbn">${escapeHtml(m.isbn || "")}</span>
              </div>
            </div>
          </article>`
            )
            .join("")
        : '<div class="empty-state">本地缓存无匹配记录。</div>';
      return;
    }

    state.serverOnline = true;
    updateConnectionUI();

    const rawItems = Array.isArray(res.data.items) ? res.data.items : [];
    let items = rawItems;
    if (normIsbn) {
      const exactMatches = rawItems.filter((b) => b.isbn === normIsbn);
      if (exactMatches.length > 0) {
        const rest = rawItems.filter((b) => b.isbn !== normIsbn);
        items = exactMatches.concat(rest);
      }
    }
    state.lookupItems = items;
    const total = typeof res.data.total === "number" ? res.data.total : items.length;
    els.lookupCount.textContent = String(total);

    if (total > 0) {
      const first = items[0];
      const totalCopies = items.reduce((acc, b) => acc + (b.copies || 1), 0);
      const shelfSummary = (first && first.shelf_name) || "未指定书架";
      const ownedBannerText =
        first && first.title
          ? `家里已有《${first.title}》（共 ${totalCopies} 册 · ${shelfSummary}）`
          : `书库已收录（找到 ${total} 种 · 共 ${totalCopies} 册）`;

      if (fromScan) {
        feedbackSignal("duplicate");
        showFeedback("warning", ownedBannerText);
      }

      els.lookupVerdict.hidden = false;
      els.lookupVerdict.innerHTML = `
        <div class="lookup-verdict owned">
          <div>
            <p class="verdict-title">${escapeHtml(ownedBannerText)}</p>
            <p class="verdict-sub">请核对下方书架位置，避免重复购买。</p>
          </div>
        </div>`;
      renderLookupList(items);
    } else if (normIsbn) {
      const notOwnedTitle = `家里暂无此书（${normIsbn}）`;
      const triggerQuickCheckin = () => {
        submitScan(normIsbn, fromScan ? scanSource : "manual", {
          pushOnly: false,
          onSettled: () => {
            if (state.mode === "lookup" && els.lookupInput.value.trim() === normIsbn) {
              runLookup(normIsbn, { fromScan: false });
            }
          },
        });
      };

      if (fromScan) {
        feedbackSignal("created");
        showFeedback("success", notOwnedTitle, {
          label: "直接入库",
          onClick: triggerQuickCheckin,
          sticky: true,
        });
      }

      els.lookupVerdict.hidden = false;
      els.lookupVerdict.innerHTML = `
        <div class="lookup-verdict not-owned">
          <div>
            <p class="verdict-title">${escapeHtml(notOwnedTitle)}</p>
            <p class="verdict-sub">未在书库中，可放心入手，或点右侧直接入库到当前默认书架。</p>
          </div>
          <button id="btn-quick-checkin-code" class="btn-sync" style="background: var(--jade);" type="button">直接入库</button>
        </div>`;
      const quickBtn = document.getElementById("btn-quick-checkin-code");
      if (quickBtn) quickBtn.addEventListener("click", triggerQuickCheckin);
      renderLookupList([], "书库中暂无此书");
    } else {
      els.lookupVerdict.hidden = false;
      els.lookupVerdict.innerHTML = `
        <div class="lookup-verdict not-owned">
          <div>
            <p class="verdict-title">未检索到匹配藏书</p>
            <p class="verdict-sub">书库中暂无包含“${escapeHtml(q)}”的记录。</p>
          </div>
        </div>`;
      renderLookupList([], "书库中暂无匹配记录。");
    }
  }

  // ---------- Camera Lifecycle & Viewfinder Overlay ----------
  function renderIdleOverlay(errorMsg) {
    const env = window.IsbnCameraScanner.getEnvironmentSupport();

    if (state.scanner && state.scanner.isRunning) {
      els.vfIdle.hidden = true;
      els.viewfinderCard.classList.add("scanning");
      els.cameraToggleLabel.textContent = "暂停";
      updateRunningStatusPill();
      return;
    }

    els.vfIdle.hidden = false;
    els.viewfinderCard.classList.remove("scanning");
    els.cameraToggleLabel.textContent = "开启";

    if (!env.isSecureContext) {
      els.btnPhotoScan.classList.add("primary-emphasis");
      els.vfIdleTitle.textContent = "HTTP 模式下请使用「拍照识别条码」";
      els.vfIdleDesc.textContent =
        "手机浏览器仅在 HTTPS 下开放实时连续镜头；点下方按钮可直接拍条码识别，或切换到 HTTPS 地址开启高速连续扫码。";
      const httpsUrl = state.lanInfo && state.lanInfo.mobile_https_url;
      const caUrl =
        state.lanInfo && state.lanInfo.ca_cert_available ? state.lanInfo.ca_cert_url : null;
      const actions = [];
      if (httpsUrl) {
        actions.push(
          `<a class="btn-vf-primary" href="${escapeHtml(httpsUrl)}">切换 HTTPS 实时扫码</a>`
        );
      }
      if (caUrl) {
        actions.push(
          `<a class="btn-vf-ghost" href="${escapeHtml(caUrl)}">下载本地证书 (ca.crt)</a>`
        );
      }
      if (!actions.length) {
        actions.push(
          `<button id="btn-inline-photo-trigger" class="btn-vf-primary" type="button">立即拍照识别</button>`
        );
      }
      els.vfIdleActions.innerHTML = actions.join("");
      const trigger = document.getElementById("btn-inline-photo-trigger");
      if (trigger) trigger.addEventListener("click", () => els.photoFileInput.click());
      els.vfStatusPill.textContent = "HTTP 兼容模式 · 支持拍照识码";
      return;
    }

    els.btnPhotoScan.classList.remove("primary-emphasis");
    els.vfIdleTitle.textContent = errorMsg ? "未能开启摄像头" : "对准书背 ISBN 条码连续扫描";
    els.vfIdleDesc.textContent =
      errorMsg || "本地 WASM 高速解码 + 双帧校验防误读，支持点击画面对焦与变焦，扫完即刻换下一本。";
    els.vfIdleActions.innerHTML =
      '<button id="btn-start-camera" class="btn-vf-primary" type="button">开启实时摄像头</button>';
    const startBtn = document.getElementById("btn-start-camera");
    if (startBtn) startBtn.addEventListener("click", () => startLiveCamera());
    els.vfStatusPill.textContent = "镜头已暂停 · 点击开启";
  }

  function showFocusRingAt(clientX, clientY) {
    if (!els.focusRing || !els.viewfinderCard) return;
    const rect = els.viewfinderCard.getBoundingClientRect();
    els.focusRing.style.left = `${clientX - rect.left}px`;
    els.focusRing.style.top = `${clientY - rect.top}px`;
    els.focusRing.hidden = false;
    els.focusRing.classList.remove("animate");
    void els.focusRing.offsetWidth;
    els.focusRing.classList.add("animate");
    clearTimeout(els.focusRing._hideTimer);
    els.focusRing._hideTimer = setTimeout(() => {
      els.focusRing.hidden = true;
      els.focusRing.classList.remove("animate");
    }, 650);
  }

  async function startLiveCamera() {
    ensureAudioContext();
    if (!state.scanner) return;
    els.vfStatusPill.textContent = "正在启动高清后置镜头...";
    try {
      await state.scanner.start();
      renderIdleOverlay();
    } catch (err) {
      const msg = (err && err.message) || "请检查浏览器摄像头权限，或使用下方拍照识别。";
      renderIdleOverlay(msg);
      showFeedback("warning", msg);
    }
  }

  async function stopLiveCamera() {
    if (!state.scanner) return;
    await state.scanner.stop();
    renderIdleOverlay();
  }

  function updateModeHint() {
    if (state.mode === "lookup") {
      els.modeHint.className = "mode-hint lookup-mode";
      els.modeHint.innerHTML =
        "<span><strong>防重查书：</strong>对准书背条码实时连续扫码，秒查家里有没有（不会自动入库）</span>";
    } else if (state.mode === "push") {
      els.modeHint.className = "mode-hint push-mode";
      els.modeHint.innerHTML =
        "<span><strong>无线扫码枪模式：</strong>扫到的图书实时推送到电脑大屏（不直接改动手机书架）</span>";
      els.btnManualSubmit.textContent = "推送";
    } else {
      els.modeHint.className = "mode-hint";
      els.modeHint.innerHTML =
        "<span><strong>直接入库：</strong>扫到图书 ISBN 条码立即记入上方选定书架，可连续扫下一本</span>";
      els.btnManualSubmit.textContent = "入库";
    }
  }

  function setMode(nextMode) {
    if (!["checkin", "push", "lookup"].includes(nextMode)) return;
    state.mode = nextMode;
    saveJson(STORAGE_KEYS.MODE, nextMode);

    for (const tab of els.modeTabs) {
      const active = tab.dataset.mode === nextMode;
      tab.classList.toggle("active", active);
      tab.setAttribute("aria-selected", active ? "true" : "false");
    }

    const isLookup = nextMode === "lookup";
    els.panelScanner.hidden = isLookup;
    els.panelLookup.hidden = !isLookup;
    updateModeHint();

    // Shared live WASM camera stays mounted & running seamlessly in 防重查书!
    if (isLookup && !els.lookupList.innerHTML.trim()) {
      runLookup(els.lookupInput.value);
    }
  }

  async function handlePhotoSelected(file, target) {
    if (!file || !state.scanner) return;
    ensureAudioContext();

    if (target === "lookup") {
      els.btnLookupPhoto.disabled = true;
      els.lookupVerdict.hidden = false;
      els.lookupVerdict.innerHTML =
        '<div class="lookup-verdict not-owned"><div><p class="verdict-title">正在识别照片中的条码...</p></div></div>';
      try {
        const result = await state.scanner.scanImageFile(file);
        els.lookupInput.value = result.isbn;
        await runLookup(result.isbn, { fromScan: true, scanSource: "mobile_photo" });
      } catch (err) {
        feedbackSignal("error");
        const msg = (err && err.message) || "请靠近条码清晰拍摄后重试";
        showFeedback("error", msg);
        els.lookupVerdict.innerHTML = `<div class="lookup-verdict owned"><div><p class="verdict-title">识别失败</p><p class="verdict-sub">${escapeHtml(
          msg
        )}</p></div></div>`;
      } finally {
        els.btnLookupPhoto.disabled = false;
      }
      return;
    }

    els.btnPhotoScan.disabled = true;
    els.btnPhotoLabel.textContent = "正在识别条码...";
    try {
      const result = await state.scanner.scanImageFile(file);
      submitScan(result.isbn, "mobile_photo");
    } catch (err) {
      feedbackSignal("error");
      showFeedback(
        "error",
        (err && err.message) || "未能识别照片中的 ISBN 图书条码，请靠近对焦重拍。"
      );
    } finally {
      els.btnPhotoScan.disabled = false;
      els.btnPhotoLabel.textContent = "拍照识别条码 (无需HTTPS)";
    }
  }

  function init() {
    applyTheme(localStorage.getItem(STORAGE_KEYS.THEME) || "light");

    state.muted = Boolean(loadJson(STORAGE_KEYS.MUTED, false));
    applyMutedUI();

    state.shelves = loadJson(STORAGE_KEYS.SHELVES, []);
    state.selectedShelfId = String(loadJson(STORAGE_KEYS.SELECTED_SHELF, "") || "");
    renderShelfOptions();

    state.offlineQueue = loadJson(STORAGE_KEYS.OFFLINE_QUEUE, []);
    renderOfflineQueueBar();

    state.history = loadJson(STORAGE_KEYS.HISTORY, []);
    renderHistory();

    state.scanner = new window.IsbnCameraScanner({
      containerId: "scanner-viewport",
      cooldownMs: 2500,
      consensusCount: 2,
      consensusWindowMs: 700,
      onPartialLock: () => {
        els.viewfinderCard.classList.add("flash-partial");
        setTimeout(() => els.viewfinderCard.classList.remove("flash-partial"), 160);
      },
      onDetect: (isbn) => {
        handleDetectedIsbn(isbn, "mobile_camera");
      },
      onTorchChange: (supported, enabled) => {
        els.btnTorch.disabled = !supported;
        els.btnTorch.classList.toggle("active", Boolean(supported && enabled));
      },
      onZoomChange: (zoomInfo) => {
        if (!els.btnZoom || !els.zoomLabel) return;
        const supported = Boolean(zoomInfo && zoomInfo.supported);
        els.btnZoom.hidden = !supported;
        els.btnZoom.disabled = !supported;
        const cur = zoomInfo && zoomInfo.current ? zoomInfo.current : 1;
        els.zoomLabel.textContent = `${cur}x`;
        els.btnZoom.classList.toggle("active", supported && cur > 1.05);
      },
    });

    setMode(loadJson(STORAGE_KEYS.MODE, "checkin"));
    renderIdleOverlay();

    els.btnTheme.addEventListener("click", () => {
      const next =
        document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
      applyTheme(next);
    });

    els.btnSound.addEventListener("click", () => {
      state.muted = !state.muted;
      saveJson(STORAGE_KEYS.MUTED, state.muted);
      applyMutedUI();
      if (!state.muted) feedbackSignal("pushed");
    });

    els.shelfSelect.addEventListener("change", () => {
      state.selectedShelfId = els.shelfSelect.value;
      saveJson(STORAGE_KEYS.SELECTED_SHELF, state.selectedShelfId);
    });

    for (const tab of els.modeTabs) {
      tab.addEventListener("click", () => setMode(tab.dataset.mode));
    }

    els.btnCameraToggle.addEventListener("click", () => {
      if (state.scanner.isRunning) stopLiveCamera();
      else startLiveCamera();
    });

    els.btnTorch.addEventListener("click", () => state.scanner.toggleTorch());
    if (els.btnZoom) els.btnZoom.addEventListener("click", () => state.scanner.cycleZoom());

    if (els.scannerViewport) {
      els.scannerViewport.addEventListener("click", (ev) => {
        if (!state.scanner || !state.scanner.isRunning) return;
        const rect = els.scannerViewport.getBoundingClientRect();
        const normX = rect.width > 0 ? (ev.clientX - rect.left) / rect.width : 0.5;
        const normY = rect.height > 0 ? (ev.clientY - rect.top) / rect.height : 0.5;
        showFocusRingAt(ev.clientX, ev.clientY);
        state.scanner.triggerRefocus(normX, normY);
      });
    }

    els.btnPhotoScan.addEventListener("click", () => {
      ensureAudioContext();
      els.photoFileInput.value = "";
      els.photoFileInput.click();
    });

    els.photoFileInput.addEventListener("change", () => {
      const file = els.photoFileInput.files && els.photoFileInput.files[0];
      if (file) handlePhotoSelected(file, "scan");
    });

    els.manualInput.addEventListener("input", () => renderManualParsePreview());
    els.manualForm.addEventListener("submit", (e) => {
      e.preventDefault();
      ensureAudioContext();
      const val = els.manualInput.value.trim();
      if (!val) return;
      els.manualInput.value = "";
      renderManualParsePreview();
      submitScan(val, "manual");
    });

    els.btnClearHistory.addEventListener("click", () => {
      state.history = state.history.filter((h) => h.resolving);
      persistHistory();
      renderHistory();
    });

    els.historyList.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-add-copy]");
      if (!btn) return;
      const isbn = btn.getAttribute("data-add-copy");
      if (isbn) submitScan(isbn, "manual", { forceAddCopy: true, pushOnly: false });
    });

    els.btnSyncQueue.addEventListener("click", () => syncOfflineQueue());
    els.btnSheetSync.addEventListener("click", () => syncOfflineQueue());
    els.btnViewQueue.addEventListener("click", () => {
      els.queueSheet.hidden = false;
      renderQueueSheet();
    });
    els.btnCloseQueue.addEventListener("click", () => {
      els.queueSheet.hidden = true;
    });
    els.queueSheet.addEventListener("click", (e) => {
      if (e.target === els.queueSheet) els.queueSheet.hidden = true;
    });
    els.queueSheetList.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-remove-queue]");
      if (btn) removeOfflineQueueItem(btn.getAttribute("data-remove-queue"));
    });
    els.btnSheetClear.addEventListener("click", () => {
      state.offlineQueue = [];
      saveJson(STORAGE_KEYS.OFFLINE_QUEUE, state.offlineQueue);
      renderOfflineQueueBar();
      els.queueSheet.hidden = true;
    });

    els.lookupInput.addEventListener("input", () => {
      clearTimeout(state.lookupTimer);
      state.lookupTimer = setTimeout(() => runLookup(els.lookupInput.value), 220);
    });
    els.btnLookupClear.addEventListener("click", () => {
      els.lookupInput.value = "";
      runLookup("");
    });
    els.btnLookupPhoto.addEventListener("click", () => {
      ensureAudioContext();
      els.lookupPhotoInput.value = "";
      els.lookupPhotoInput.click();
    });
    els.lookupPhotoInput.addEventListener("change", () => {
      const file = els.lookupPhotoInput.files && els.lookupPhotoInput.files[0];
      if (file) handlePhotoSelected(file, "lookup");
    });

    window.addEventListener("online", () => {
      refreshHealthAndLan();
      refreshShelves();
      connectSse();
    });
    window.addEventListener("offline", () => {
      state.serverOnline = false;
      updateConnectionUI();
      disconnectSse();
    });
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) {
        if (state.scanner && state.scanner.isRunning) stopLiveCamera();
        disconnectSse();
      } else {
        connectSse();
      }
    });

    refreshHealthAndLan();
    refreshShelves();
    connectSse();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
