/**
 * 扫码入库工作台 (Scan Station — Pure Books Edition)
 * - Non-blocking concurrent PC HID scan queue (max 3 in-flight) + SSE-before-HTTP local-echo dedupe
 * - Live ISBN-13 / ISBN-10 validation preview
 * - Sticky default shelf, default tags, auto-increment duplicate toggle
 * - Live SSE mobile check-in, wireless push preview, real-cover updates, and batch enrich progress
 */

import { api } from '../api.js?v=1';
import { soundEngine } from '../audio.js';
import { formatIsbn, normalizeIsbn } from '../hid-scanner.js?v=1';
import { openBookDetailDrawer, openManualAddBookModal } from './book-detail.js?v=1';
import { openPhoneQrModal } from './phone-qr.js?v=1';
import {
  escapeHtml,
  formatPeople,
  formatShelfLabel,
  parseListInput,
  renderMiniThumb,
  showToast,
} from './utils.js?v=1';

const PREFS_KEY = 'hlib_scan_prefs';

function loadPrefs() {
  try {
    const raw = localStorage.getItem(PREFS_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch {
    return {};
  }
}

function savePrefs(prefs) {
  try {
    localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
  } catch {}
}

const SOURCE_LABELS = {
  hid: '扫码枪',
  pc_hid: '扫码枪',
  manual: '键盘录入',
  mobile_camera: '手机连扫',
  mobile_photo: '手机拍照',
};

const MAX_CONCURRENT_SCANS = 3;

export function createScanView(ctx) {
  const saved = loadPrefs();
  const state = {
    shelf_id: saved.shelf_id ?? '',
    tags_text: saved.tags_text ?? '',
    force_add_copy: Boolean(saved.force_add_copy),
    inFlightCount: 0,
    scanQueue: [],
    lastHidBounce: { isbn: '', ts: 0 },
    feed: [],
    wirelessPush: null,
    pendingLocalEchoes: [],
    sessionCounts: { added: 0, duplicate: 0, queued: 0 },
  };

  let container = null;
  let mounted = false;

  function persistPrefs() {
    savePrefs({
      shelf_id: state.shelf_id,
      tags_text: state.tags_text,
      force_add_copy: state.force_add_copy,
    });
  }

  function nowTimeStr() {
    const d = new Date();
    return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}:${String(d.getSeconds()).padStart(2, '0')}`;
  }

  function pruneExpiredEchoes() {
    const now = Date.now();
    state.pendingLocalEchoes = state.pendingLocalEchoes.filter((t) => t.expiresAt > now);
  }

  function registerLocalEcho(isbn, source) {
    pruneExpiredEchoes();
    const token = {
      id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
      isbn: String(isbn || ''),
      source: String(source || ''),
      expiresAt: Date.now() + 20000,
    };
    state.pendingLocalEchoes.push(token);
    return token;
  }

  function refreshLocalEchoWindow(token) {
    if (token) token.expiresAt = Date.now() + 6000;
  }

  function cancelLocalEcho(token) {
    if (token) {
      state.pendingLocalEchoes = state.pendingLocalEchoes.filter((t) => t.id !== token.id);
    }
  }

  function consumeLocalEcho(isbn, source) {
    pruneExpiredEchoes();
    const targetIsbn = String(isbn || '');
    const targetSource = String(source || '');
    let idx = state.pendingLocalEchoes.findIndex(
      (t) => t.isbn === targetIsbn && (!targetSource || t.source === targetSource)
    );
    if (idx === -1 && targetSource && !targetSource.startsWith('mobile')) {
      idx = state.pendingLocalEchoes.findIndex(
        (t) => t.isbn === targetIsbn && !t.source.startsWith('mobile')
      );
    }
    if (idx !== -1) {
      state.pendingLocalEchoes.splice(idx, 1);
      return true;
    }
    return false;
  }

  function pushFeedEntry(entry) {
    const uid = entry.uid || `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
    state.feed.unshift({ uid, time: nowTimeStr(), ...entry });
    if (state.feed.length > 60) state.feed.length = 60;

    if (entry.action === 'created' || entry.action === 'incremented') {
      state.sessionCounts.added += 1;
    } else if (entry.action === 'duplicate') {
      state.sessionCounts.duplicate += 1;
    } else if (entry.action === 'queued_offline') {
      state.sessionCounts.queued += 1;
    }

    if (mounted) {
      renderFeed();
      renderMiniStats();
    }
    return uid;
  }

  function resolveFeedEntry(uid, patch) {
    const idx = state.feed.findIndex((x) => x.uid === uid);
    if (idx === -1) {
      pushFeedEntry(patch);
      return;
    }
    state.feed[idx] = { ...state.feed[idx], ...patch };
    if (patch.action === 'created' || patch.action === 'incremented') {
      state.sessionCounts.added += 1;
    } else if (patch.action === 'duplicate') {
      state.sessionCounts.duplicate += 1;
    } else if (patch.action === 'queued_offline') {
      state.sessionCounts.queued += 1;
    }
    if (mounted) {
      renderFeed();
      renderMiniStats();
    }
  }

  function updateQueueBadge() {
    if (!container) return;
    const pill = container.querySelector('#scan-queue-pill');
    const pendingTotal = state.inFlightCount + state.scanQueue.length;
    if (pill) {
      pill.textContent = `并发检索中 ${pendingTotal} 本（可继续连扫）`;
      pill.classList.toggle('is-hidden', pendingTotal <= 0);
    }
  }

  function pumpScanQueue() {
    while (state.inFlightCount < MAX_CONCURRENT_SCANS && state.scanQueue.length > 0) {
      const task = state.scanQueue.shift();
      state.inFlightCount += 1;
      updateQueueBadge();
      executeScanTask(task)
        .then(task.resolve, task.reject)
        .finally(() => {
          state.inFlightCount = Math.max(0, state.inFlightCount - 1);
          updateQueueBadge();
          pumpScanQueue();
        });
    }
  }

  async function executeScanTask({ uid, isbn, shelfId, tags, apiSource, forceCopy }) {
    const echoToken = registerLocalEcho(isbn, apiSource);
    try {
      const res = await api.scanIsbn({
        isbn,
        shelf_id: shelfId,
        tags,
        source: apiSource,
        push_only: false,
        force_add_copy: forceCopy,
      });

      refreshLocalEchoWindow(echoToken);
      const finalIsbn = res.isbn || isbn;
      const titleLabel = res.book?.title || `ISBN ${finalIsbn}`;

      if (res.action === 'created') {
        soundEngine.playSuccess();
        showToast(`入库成功：《${titleLabel}》`, 'success', 2600);
      } else if (res.action === 'incremented') {
        soundEngine.playSuccess();
        showToast(`复本数 +1：《${titleLabel}》（现 ${res.book?.copies || 2} 册）`, 'success', 2800);
      } else if (res.action === 'duplicate') {
        soundEngine.playDuplicate();
        showToast(`书库已有《${titleLabel}》，未重复添加`, 'warn', 3200);
      } else if (res.action === 'queued_offline') {
        soundEngine.playQueued();
        showToast(
          res.offline
            ? `离线入库：已暂存 ISBN ${finalIsbn}，联网后可一键补全`
            : `已入库并标记为待完善：${titleLabel}`,
          'info',
          3200
        );
      }

      resolveFeedEntry(uid, {
        isbn: finalIsbn,
        action: res.action,
        source: apiSource,
        book: res.book,
        offline: Boolean(res.offline),
        message: res.message || '',
      });

      ctx.notifyDataChanged('books');
      return res;
    } catch (err) {
      cancelLocalEcho(echoToken);
      soundEngine.playError();
      showToast(`扫码入库失败：${err.message}`, 'error');
      resolveFeedEntry(uid, {
        isbn,
        action: 'error',
        source: apiSource,
        book: null,
        message: err.message,
      });
      return null;
    }
  }

  function handleScan(
    rawInput,
    { source = 'manual', forceAddCopy = null, customShelfId = undefined, customTags = undefined } = {}
  ) {
    const raw = String(rawInput || '').trim();
    if (!raw) return Promise.resolve(null);

    const isbn13 = normalizeIsbn(raw);
    if (!isbn13) {
      soundEngine.playError();
      const errMsg = '无效的 ISBN 图书条码（请确认 10 位或 13 位标准图书 ISBN）';
      showToast(errMsg, 'error', 3600);
      pushFeedEntry({
        isbn: raw,
        action: 'error',
        source,
        book: null,
        message: errMsg,
      });
      return Promise.resolve(null);
    }

    const now = Date.now();
    if (
      (source === 'pc_hid' || source === 'hid') &&
      !forceAddCopy &&
      state.lastHidBounce.isbn === isbn13 &&
      now - state.lastHidBounce.ts < 300
    ) {
      return Promise.resolve(null);
    }
    if (source === 'pc_hid' || source === 'hid') {
      state.lastHidBounce = { isbn: isbn13, ts: now };
    }

    const shelfId =
      customShelfId !== undefined
        ? customShelfId
        : state.shelf_id !== ''
          ? Number(state.shelf_id)
          : null;
    const tags = customTags !== undefined ? customTags : parseListInput(state.tags_text);
    const forceCopy = forceAddCopy !== null ? forceAddCopy : state.force_add_copy;
    const apiSource = source === 'pc_hid' ? 'hid' : source;

    const uid = pushFeedEntry({
      isbn: isbn13,
      action: 'pending_scan',
      source: apiSource,
      book: null,
      message: '正在联网检索书目资料与真实封面…',
    });

    return new Promise((resolve, reject) => {
      state.scanQueue.push({
        uid,
        isbn: isbn13,
        shelfId,
        tags,
        apiSource,
        forceCopy,
        resolve,
        reject,
      });
      updateQueueBadge();
      pumpScanQueue();
    });
  }

  function handleSseEvent(eventName, payload) {
    if (eventName === 'scan_checkin' || eventName === 'scan_duplicate') {
      const action = eventName === 'scan_duplicate' ? 'duplicate' : payload.action || 'created';
      const isbn = payload.isbn || payload.book?.isbn || '';
      const src = payload.source || 'mobile_camera';
      if (consumeLocalEcho(isbn, src)) return;

      const isMobile = src === 'mobile_camera' || src === 'mobile_photo';
      const prefix = isMobile ? '手机' : '外部';
      const bookLabel = payload.book?.title || isbn;

      if (action === 'duplicate') {
        soundEngine.playDuplicate();
        showToast(`${prefix}扫码重复提醒：《${bookLabel}》`, 'warn', 3600);
      } else if (action === 'queued_offline') {
        soundEngine.playQueued();
        showToast(`${prefix}离线扫码已入库（待补全）：${isbn}`, 'info', 3400);
      } else if (action === 'incremented') {
        soundEngine.playRemotePush();
        showToast(`${prefix}扫码复本 +1：《${bookLabel}》`, 'success', 3400);
      } else {
        soundEngine.playRemotePush();
        showToast(`${prefix}已扫入：《${bookLabel}》`, 'success', 3400);
      }

      pushFeedEntry({
        isbn,
        action,
        source: src,
        book: payload.book || null,
        offline: Boolean(payload.offline),
        message: action === 'duplicate' ? `${prefix}端扫码发现已有图书` : `${prefix}端实时入库`,
      });
      return;
    }

    if (eventName === 'mobile_scan_push') {
      soundEngine.playRemotePush();
      state.wirelessPush = payload;
      const isbn = payload.isbn || '';
      const title = payload.book?.title || payload.preview?.title || isbn;
      showToast(
        payload.exists
          ? `手机无线推送：《${title}》（书库已有）`
          : `手机无线推送：《${title}》— 请在扫码工作台确认入库`,
        'info',
        4600
      );
      if (mounted) renderWirelessPushBanner();
      return;
    }

    if (eventName === 'enrich_progress') {
      if (mounted) renderEnrichBanner();
      return;
    }

    if (eventName === 'book_updated' && payload?.book) {
      const updated = payload.book;
      let touched = false;
      for (const item of state.feed) {
        if (item.book && Number(item.book.id) === Number(updated.id)) {
          item.book = { ...item.book, ...updated };
          touched = true;
        }
      }
      if (touched && mounted) renderFeed();
    }
  }

  function renderCodePreview(rawVal) {
    const slot = container?.querySelector('#scan-code-preview-slot');
    if (!slot) return;
    const val = String(rawVal || '').trim();
    if (!val) {
      slot.innerHTML = '';
      return;
    }
    const isbn13 = normalizeIsbn(val);
    if (isbn13) {
      slot.innerHTML = `
        <div class="scan-code-preview">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <span class="badge badge-neutral mono">ISBN</span>
            <strong class="mono">${escapeHtml(formatIsbn(isbn13))}</strong>
          </div>
          <span class="text-jade" style="font-weight:600;">校验通过，按回车入库</span>
        </div>
      `;
    } else if (val.length >= 8) {
      slot.innerHTML = `
        <div class="scan-code-preview is-invalid">
          <span class="text-danger">请确认输入有效的 13 位（978/979）或 10 位 ISBN 图书条码</span>
        </div>
      `;
    } else {
      slot.innerHTML = '';
    }
  }

  function render() {
    if (!container) return;
    const shelves = ctx.getShelves();
    const tags = ctx.getTags();
    const settings = ctx.getSettings();
    const isOffline = Boolean(settings?.offline_mode);

    if (state.shelf_id === '' && settings?.default_shelf_id) {
      state.shelf_id = String(settings.default_shelf_id);
    }

    const shelfOptions = [
      `<option value="">不指定（未分配书架）</option>`,
      ...shelves.map(
        (s) =>
          `<option value="${s.id}" ${String(state.shelf_id) === String(s.id) ? 'selected' : ''}>${escapeHtml(formatShelfLabel(s))}</option>`
      ),
    ].join('');

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">扫码入库工作台</h1>
          <p class="page-subtitle">支持 USB / 蓝牙扫码枪全局盲扫、手机局域网无线连扫，以及断网先入库后补全</p>
        </div>
        <div class="page-actions">
          <button type="button" class="btn btn-soft-jade" id="scan-btn-phone-qr">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="5" y="2" width="14" height="20" rx="2"/><line x1="12" y1="18" x2="12.01" y2="18"/></svg>
            连接手机扫码 (二维码)
          </button>
          <button type="button" class="btn" id="scan-btn-manual">手动添加无ISBN旧书</button>
        </div>
      </div>

      <div class="scan-layout">
        <div>
          <section class="scan-hero-card">
            <div class="scan-hero-top">
              <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
                <span class="hid-badge">
                  <span class="hid-pulse"></span>
                  USB / 蓝牙扫码枪全局监听已就绪
                </span>
                <button type="button" class="status-pill" id="scan-offline-pill" style="flex:0 0 auto;">
                  <span class="status-dot ${isOffline ? 'is-offline' : 'is-online'}"></span>
                  <span>${isOffline ? '离线扫码模式（仅存ISBN）' : '在线自动补全模式'}</span>
                </button>
                <span class="scan-queue-pill is-hidden" id="scan-queue-pill">并发检索中 0 本</span>
              </div>
              <span class="form-hint">即使鼠标未点中输入框，直接按扫码枪也可自动捕获</span>
            </div>

            <form id="scan-form" class="scan-input-row">
              <input
                type="text"
                id="scan-isbn-input"
                class="scan-input-big"
                placeholder="请对准图书背面 ISBN 条码扫描，或直接输入 978…"
                autocomplete="off"
                inputmode="numeric"
              />
              <button type="submit" id="scan-submit-btn" class="btn btn-primary btn-lg">扫码入库</button>
            </form>

            <div id="scan-code-preview-slot"></div>

            <div class="scan-sticky-bar">
              <div class="form-field">
                <label class="form-label">锁定默认入库书架</label>
                <select class="select" id="scan-default-shelf">${shelfOptions}</select>
              </div>
              <div class="form-field">
                <label class="form-label">批量附加默认标签（逗号分隔）</label>
                <input
                  type="text"
                  class="input"
                  id="scan-default-tags"
                  value="${escapeHtml(state.tags_text)}"
                  placeholder="例如：新购, 书房精读"
                />
              </div>
              ${
                tags.length > 0
                  ? `<div class="form-field is-full" style="gap:4px;">
                       <div class="active-tags-bar">
                         <span class="form-hint">快速点选标签：</span>
                         ${tags
                           .slice(0, 10)
                           .map(
                             (t) =>
                               `<button type="button" class="tag-chip" data-append-tag="${escapeHtml(t.name)}">+ ${escapeHtml(t.name)}</button>`
                           )
                           .join('')}
                       </div>
                     </div>`
                  : ''
              }
              <div class="scan-sticky-full">
                <label class="toggle-switch">
                  <input type="checkbox" id="scan-auto-inc" ${state.force_add_copy ? 'checked' : ''} />
                  <span>扫到重复 ISBN 时自动将复本数 +1（关闭则弹提醒防误买）</span>
                </label>
                <button type="button" class="btn btn-sm btn-ghost" id="scan-test-sound">测试提示音</button>
              </div>
            </div>

            <div id="scan-wireless-push-slot"></div>
            <div id="scan-enrich-slot"></div>
          </section>

          <section style="margin-top:20px;">
            <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px;">
              <h2 style="margin:0;font-family:var(--font-serif);font-size:17px;">本次入库流水</h2>
              <button type="button" class="btn btn-sm btn-ghost" id="scan-clear-feed">清空本次流水显示</button>
            </div>
            <div id="scan-feed-slot"></div>
          </section>
        </div>

        <aside style="display:flex;flex-direction:column;gap:16px;">
          <div class="card">
            <div class="card-header"><h3 class="card-title">本次扫码计数</h3></div>
            <div class="card-body">
              <div class="scan-stats-mini" id="scan-mini-stats"></div>
              <div class="form-hint" style="line-height:1.6;">
                <div>• <strong>清脆双音</strong>：新书入库 / 复本 +1</div>
                <div>• <strong>重音双击</strong>：书库已有（防重）</div>
                <div>• <strong>柔和提示</strong>：离线暂存 / 待补全</div>
                <div>• <strong>低沉蜂鸣</strong>：条码无效或网络异常</div>
              </div>
            </div>
          </div>

          <div class="card">
            <div class="card-header"><h3 class="card-title">高效盘点小贴士</h3></div>
            <div class="card-body" style="font-size:13px;color:var(--text-secondary);display:flex;flex-direction:column;gap:9px;">
              <div><strong>1. 按层锁定书架</strong>：先选定“书房书柜 · 第1层”，整层扫完再切换第2层，省去逐本填位置。</div>
              <div><strong>2. 断网也能飞速扫</strong>：把移动硬盘带到无网房间时，打开“离线扫码模式”，连扫 100 本秒入库，回书房联网后一键批量补全封面与作者！</div>
              <div><strong>3. 手机当无线扫码枪</strong>：点右上角“连接手机扫码”，手机切到“推至电脑大屏”模式，走动扫码即可实时推送到本页审核。</div>
            </div>
          </div>
        </aside>
      </div>
    `;

    bindEvents();
    updateQueueBadge();
    renderMiniStats();
    renderWirelessPushBanner();
    renderEnrichBanner();
    renderFeed();

    setTimeout(() => container?.querySelector('#scan-isbn-input')?.focus(), 50);
  }

  function bindEvents() {
    const form = container.querySelector('#scan-form');
    const input = container.querySelector('#scan-isbn-input');
    let firstCharTs = 0;

    input?.addEventListener('input', () => {
      if (!input.value) firstCharTs = 0;
      else if (!firstCharTs) firstCharTs = performance.now();
      renderCodePreview(input.value);
    });

    form?.addEventListener('submit', (e) => {
      e.preventDefault();
      const val = input?.value?.trim() || '';
      if (!val) return;
      const elapsed = firstCharTs ? performance.now() - firstCharTs : 9999;
      const detectedSource = val.length >= 10 && elapsed < 500 ? 'hid' : 'manual';
      firstCharTs = 0;
      if (input) {
        input.value = '';
        input.focus();
      }
      renderCodePreview('');
      handleScan(val, { source: detectedSource });
    });

    container.querySelector('#scan-default-shelf')?.addEventListener('change', (e) => {
      state.shelf_id = e.target.value;
      persistPrefs();
    });

    const tagsInput = container.querySelector('#scan-default-tags');
    tagsInput?.addEventListener('input', () => {
      state.tags_text = tagsInput.value;
      persistPrefs();
    });

    container.querySelectorAll('[data-append-tag]').forEach((chip) => {
      chip.addEventListener('click', () => {
        const tag = chip.getAttribute('data-append-tag');
        const list = parseListInput(state.tags_text);
        if (!list.includes(tag)) {
          list.push(tag);
          state.tags_text = list.join(', ');
          if (tagsInput) tagsInput.value = state.tags_text;
          persistPrefs();
        }
      });
    });

    container.querySelector('#scan-auto-inc')?.addEventListener('change', (e) => {
      state.force_add_copy = e.target.checked;
      persistPrefs();
    });

    container.querySelector('#scan-test-sound')?.addEventListener('click', () => {
      if (!soundEngine.enabled) {
        soundEngine.setEnabled(true);
        ctx.syncSoundUi();
      }
      soundEngine.playSuccess();
      showToast('已播放入库提示音', 'info', 1600);
    });

    container.querySelector('#scan-offline-pill')?.addEventListener('click', async () => {
      await ctx.toggleOfflineMode();
      render();
    });

    container.querySelector('#scan-btn-phone-qr')?.addEventListener('click', openPhoneQrModal);
    container.querySelector('#scan-btn-manual')?.addEventListener('click', () => {
      openManualAddBookModal(ctx, {
        onCreated: (book) => {
          pushFeedEntry({
            isbn: book.isbn || '无ISBN',
            action: 'created',
            source: 'manual',
            book,
            message: '手动添加成功',
          });
        },
      });
    });

    container.querySelector('#scan-clear-feed')?.addEventListener('click', () => {
      state.feed = [];
      state.sessionCounts = { added: 0, duplicate: 0, queued: 0 };
      renderFeed();
      renderMiniStats();
    });
  }

  function renderMiniStats() {
    const slot = container?.querySelector('#scan-mini-stats');
    if (!slot) return;
    slot.innerHTML = `
      <div class="mini-stat-box">
        <div class="mini-stat-val text-jade">${state.sessionCounts.added}</div>
        <div class="mini-stat-lbl">新入库/复本</div>
      </div>
      <div class="mini-stat-box">
        <div class="mini-stat-val text-amber">${state.sessionCounts.duplicate}</div>
        <div class="mini-stat-lbl">重复拦截</div>
      </div>
      <div class="mini-stat-box">
        <div class="mini-stat-val">${state.sessionCounts.queued}</div>
        <div class="mini-stat-lbl">离线待补全</div>
      </div>
    `;
  }

  function renderWirelessPushBanner() {
    const slot = container?.querySelector('#scan-wireless-push-slot');
    if (!slot) return;
    const p = state.wirelessPush;
    if (!p) {
      slot.innerHTML = '';
      return;
    }

    const isbn = p.isbn || '';
    const title = p.book?.title || p.preview?.title || `ISBN ${isbn}`;
    const authors = formatPeople(p.book?.authors || p.preview?.authors) || '作者待补全';
    const publisher = p.book?.publisher || p.preview?.publisher || '';

    slot.innerHTML = `
      <div class="wireless-push-card">
        <div style="min-width:0;flex:1;">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <span class="badge badge-jade">手机无线扫码推送</span>
            <strong>${escapeHtml(title)}</strong>
            ${p.exists ? `<span class="badge badge-amber">书库已有 (${p.book?.copies || 1} 册)</span>` : `<span class="badge badge-neutral">尚未入库</span>`}
          </div>
          <div class="form-hint" style="margin-top:4px;">
            <span class="mono">${escapeHtml(formatIsbn(isbn))}</span> · ${escapeHtml(authors)}${publisher ? ` · ${escapeHtml(publisher)}` : ''}
          </div>
        </div>
        <div class="action-row">
          ${
            p.exists
              ? `<button type="button" class="btn btn-sm btn-jade" id="push-btn-add-copy">复本 +1</button>
                 ${p.book?.id ? `<button type="button" class="btn btn-sm" id="push-btn-view">查看详情</button>` : ''}`
              : `<button type="button" class="btn btn-sm btn-primary" id="push-btn-confirm">确认入库到锁定书架</button>`
          }
          <button type="button" class="btn btn-sm btn-ghost" id="push-btn-dismiss">忽略</button>
        </div>
      </div>
    `;

    slot.querySelector('#push-btn-confirm')?.addEventListener('click', () => {
      const shelfId = p.shelf_id ?? (state.shelf_id !== '' ? Number(state.shelf_id) : null);
      const tags = Array.isArray(p.tags) && p.tags.length ? p.tags : parseListInput(state.tags_text);
      state.wirelessPush = null;
      renderWirelessPushBanner();
      handleScan(isbn, {
        source: p.source || 'mobile_camera',
        forceAddCopy: false,
        customShelfId: shelfId,
        customTags: tags,
      });
    });

    slot.querySelector('#push-btn-add-copy')?.addEventListener('click', () => {
      state.wirelessPush = null;
      renderWirelessPushBanner();
      handleScan(isbn, { source: p.source || 'mobile_camera', forceAddCopy: true });
    });

    slot.querySelector('#push-btn-view')?.addEventListener('click', () => {
      if (p.book?.id) openBookDetailDrawer(p.book.id, ctx);
    });

    slot.querySelector('#push-btn-dismiss')?.addEventListener('click', () => {
      state.wirelessPush = null;
      renderWirelessPushBanner();
    });
  }

  function renderEnrichBanner() {
    const slot = container?.querySelector('#scan-enrich-slot');
    if (!slot) return;
    const h = ctx.getHealth() || {};
    const pendingCount = Number(h.pending_count || 0);
    const missingCoverCount = Number(h.missing_cover_count || 0);
    const enrichableCount = Number(
      h.enrichable_count !== undefined
        ? h.enrichable_count
        : Math.max(pendingCount, missingCoverCount)
    );
    const enrichState = ctx.getEnrichState?.() || { running: false, progress: null };
    const enriching = Boolean(enrichState.running);
    const prog = enrichState.progress;

    if (enrichableCount === 0 && !enriching && !(prog && prog.processed > 0)) {
      slot.innerHTML = '';
      return;
    }

    const total = prog?.total || enrichableCount || 1;
    const processed = prog?.processed || 0;
    const pct = Math.min(100, Math.round((processed / Math.max(1, total)) * 100));

    let headingText = '';
    if (enriching) {
      headingText = `正在联网补全书目与真实封面 (${processed} / ${total})…`;
    } else if (enrichableCount > 0) {
      const parts = [];
      if (pendingCount > 0) parts.push(`${pendingCount} 本待补全书目`);
      if (missingCoverCount > 0) parts.push(`${missingCoverCount} 本缺真实封面`);
      headingText = `当前有 ${parts.join('、') || `${enrichableCount} 本书目可完善`}`;
    } else {
      const coversPart = prog?.covers_fetched ? `，新抓真实封面 ${prog.covers_fetched} 张` : '';
      headingText = `最近批量补全已完成（成功 ${prog?.succeeded || 0} 本${coversPart}，未命中 ${prog?.failed || 0} 本）`;
    }

    const btnText = enriching
      ? '补全中…'
      : pendingCount === 0 && missingCoverCount > 0
        ? `一键补全缺失真实封面 (${missingCoverCount})`
        : `一键补全书目与真实封面 (${enrichableCount})`;

    slot.innerHTML = `
      <div class="enrich-banner">
        <div class="enrich-banner-top">
          <div>
            <strong style="font-size:13.5px;">${escapeHtml(headingText)}</strong>
            ${
              enriching && prog?.current_isbn
                ? `<div class="form-hint" style="margin-top:2px;">正在检索：<span class="mono">${escapeHtml(prog.current_isbn)}</span> ${escapeHtml(prog.current_title || '')}</div>`
                : ''
            }
          </div>
          <div class="action-row">
            ${
              enrichableCount > 0
                ? `<button type="button" class="btn btn-sm btn-jade" id="btn-batch-enrich" ${enriching ? 'disabled' : ''}>${escapeHtml(btnText)}</button>`
                : ''
            }
          </div>
        </div>
        ${
          enriching || (prog && prog.total > 0)
            ? `<div class="progress-track"><div class="progress-fill" style="width:${enriching ? pct : 100}%;"></div></div>`
            : ''
        }
      </div>
    `;

    slot.querySelector('#btn-batch-enrich')?.addEventListener('click', () => {
      ctx.triggerBatchEnrich?.({ include_missing_covers: true });
    });
  }

  function renderFeed() {
    const slot = container?.querySelector('#scan-feed-slot');
    if (!slot) return;

    if (!state.feed.length) {
      slot.innerHTML = `
        <div class="card">
          <div class="empty-state" style="padding:40px 18px;">
            <p>暂无本次扫码记录 — 拿起扫码枪或用手机扫一本书的背面条码即可开始！</p>
          </div>
        </div>
      `;
      return;
    }

    const html = state.feed
      .map((item) => {
        const book = item.book;
        const isbn = item.isbn || book?.isbn || '';

        const statusMeta =
          item.action === 'pending_scan'
            ? { label: '检索中…', badge: 'badge-jade', cls: 'is-pending-scan' }
            : item.action === 'created'
              ? { label: '新书入库', badge: 'badge-jade', cls: 'is-created' }
              : item.action === 'incremented'
                ? { label: `复本 +1 (共 ${book?.copies || 2} 册)`, badge: 'badge-jade', cls: 'is-created' }
                : item.action === 'duplicate'
                  ? { label: '书库已存在', badge: 'badge-amber', cls: 'is-duplicate' }
                  : item.action === 'queued_offline'
                    ? { label: '待完善', badge: 'badge-neutral', cls: 'is-queued' }
                    : { label: '扫描异常', badge: 'badge-danger', cls: 'is-error' };

        const title = escapeHtml(
          item.action === 'pending_scan'
            ? `正在识别 ISBN ${isbn}…`
            : book?.title || (isbn ? `ISBN ${isbn}` : '未识别条码')
        );
        const srcText = SOURCE_LABELS[item.source] || item.source || '录入';
        const subParts = [
          `<span class="mono">${escapeHtml(formatIsbn(isbn))}</span>`,
          book?.authors?.length ? escapeHtml(formatPeople(book.authors)) : null,
          book?.shelf_name ? escapeHtml(book.shelf_name) : null,
          `<span>${escapeHtml(srcText)}</span>`,
          `<span>${escapeHtml(item.time)}</span>`,
        ].filter(Boolean);

        return `
          <div class="scan-feed-item ${statusMeta.cls}" data-uid="${item.uid}">
            <div class="scan-feed-cover">
              ${
                book
                  ? renderMiniThumb(book)
                  : item.action === 'pending_scan'
                    ? `<div class="table-thumb-mini cover-tone-2">…</div>`
                    : `<div class="table-thumb-mini cover-tone-5">!</div>`
              }
            </div>
            <div class="scan-feed-info">
              <div class="scan-feed-title">
                <span class="truncate">${title}</span>
                <span class="badge ${statusMeta.badge}">${statusMeta.label}</span>
              </div>
              <div class="scan-feed-sub">${subParts.join(' · ')}</div>
              ${item.action === 'error' && item.message ? `<div class="text-danger" style="font-size:12px;margin-top:2px;">${escapeHtml(item.message)}</div>` : ''}
            </div>
            <div class="scan-feed-actions">
              ${
                item.action === 'duplicate' && isbn
                  ? `<button type="button" class="btn btn-sm btn-soft-jade" data-feed-inc="${escapeHtml(isbn)}">复本 +1</button>`
                  : ''
              }
              ${
                book?.id
                  ? `<button type="button" class="btn btn-sm" data-feed-edit="${book.id}">编辑</button>`
                  : ''
              }
              <button type="button" class="btn btn-sm btn-ghost text-muted" data-feed-remove="${item.uid}" title="移除记录">移除</button>
            </div>
          </div>
        `;
      })
      .join('');

    slot.innerHTML = `<div class="scan-feed-list">${html}</div>`;

    slot.querySelectorAll('[data-feed-inc]').forEach((btn) => {
      btn.addEventListener('click', () => {
        handleScan(btn.getAttribute('data-feed-inc'), { source: 'manual', forceAddCopy: true });
      });
    });

    slot.querySelectorAll('[data-feed-edit]').forEach((btn) => {
      btn.addEventListener('click', () => openBookDetailDrawer(btn.getAttribute('data-feed-edit'), ctx));
    });

    slot.querySelectorAll('[data-feed-remove]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const uid = btn.getAttribute('data-feed-remove');
        state.feed = state.feed.filter((x) => x.uid !== uid);
        renderFeed();
      });
    });
  }

  return {
    mount(el) {
      container = el;
      mounted = true;
      render();
    },
    unmount() {
      mounted = false;
      container = null;
    },
    refresh() {
      if (!mounted) return;
      const isOffline = Boolean(ctx.getSettings()?.offline_mode);
      const pill = container?.querySelector('#scan-offline-pill');
      if (pill) {
        pill.innerHTML = `<span class="status-dot ${isOffline ? 'is-offline' : 'is-online'}"></span><span>${isOffline ? '离线扫码模式（仅存ISBN）' : '在线自动补全模式'}</span>`;
      }
      renderEnrichBanner();
    },
    handleScan,
    handleSseEvent,
    getDedicatedInput() {
      return mounted ? container?.querySelector('#scan-isbn-input') || null : null;
    },
  };
}
