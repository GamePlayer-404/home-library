/**
 * Shared UI helpers for 家藏书阁 (Home Chinese Book Library — Pure Books Edition).
 * Pure vanilla JS — zero external dependencies.
 */

import { formatIsbn } from '../hid-scanner.js?v=1';

export function escapeHtml(str) {
  if (str === null || str === undefined) return '';
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

export function debounce(fn, delay = 180) {
  let timer = null;
  return function (...args) {
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => fn.apply(this, args), delay);
  };
}

export function formatBytes(bytes) {
  const n = Number(bytes || 0);
  if (!Number.isFinite(n) || n <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB'];
  let idx = 0;
  let val = n;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx++;
  }
  return `${val >= 100 || idx === 0 ? val.toFixed(0) : val.toFixed(2)} ${units[idx]}`;
}

export function formatDate(isoStr) {
  if (!isoStr) return '—';
  const s = String(isoStr).trim();
  if (/^\d{4}-\d{2}-\d{2}/.test(s)) return s.slice(0, 10);
  const d = new Date(s);
  if (Number.isNaN(d.getTime())) return s;
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

export function formatDateTime(isoStr) {
  if (!isoStr) return '—';
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return String(isoStr).slice(0, 16);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

export function formatCurrency(num) {
  const val = Number(num || 0);
  if (!Number.isFinite(val)) return '¥0.00';
  return `¥${val.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function formatPeople(val) {
  if (!val) return '';
  if (Array.isArray(val)) return val.filter(Boolean).join(' / ');
  return String(val);
}

export function parseListInput(str) {
  if (!str) return [];
  if (Array.isArray(str)) return str.map((s) => String(s).trim()).filter(Boolean);
  return String(str)
    .split(/[,，、;；/]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

export const READ_STATUS_MAP = {
  unread: { label: '未读', cls: 'badge-neutral' },
  reading: { label: '在读', cls: 'badge-amber' },
  read: { label: '已读', cls: 'badge-jade' },
  shelved: { label: '搁置', cls: 'badge-neutral' },
};

export const META_STATUS_MAP = {
  complete: { label: '已完善', cls: 'badge-jade' },
  pending: { label: '待补全', cls: 'badge-amber' },
  manual: { label: '手动录入', cls: 'badge-neutral' },
};

export function renderReadStatusBadge(status) {
  const info = READ_STATUS_MAP[status] || READ_STATUS_MAP.unread;
  return `<span class="badge ${info.cls}">${info.label}</span>`;
}

export function renderMetaStatusBadge(status) {
  const info = META_STATUS_MAP[status] || META_STATUS_MAP.manual;
  return `<span class="badge ${info.cls}">${info.label}</span>`;
}

/** Deterministic traditional Chinese bookbinding tone index (0..5) */
export function coverToneIndex(book) {
  const seed = String(book?.isbn || book?.title || book?.id || '0');
  let h = 2166136261;
  for (let i = 0; i < seed.length; i++) {
    h ^= seed.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return Math.abs(h) % 6;
}

export function getBookCoverUrl(book, size = 'thumb') {
  if (!book || !book.has_cover) return null;
  if (size === 'medium' && book.cover_medium_url) return book.cover_medium_url;
  if (size === 'thumb' && book.cover_thumb_url) return book.cover_thumb_url;
  if (!book.id) return null;
  const v = book.cover_etag ? `&v=${encodeURIComponent(book.cover_etag)}` : '';
  return `/api/covers/${encodeURIComponent(book.id)}?size=${size}${v}`;
}

/**
 * Render cover HTML: lazy-loaded WebP image if present, or tactile Chinese typography fallback cover.
 */
export function renderCoverMarkup(book, size = 'thumb', extraClass = '') {
  const url = getBookCoverUrl(book, size);
  const isbn = (book?.isbn || '').trim();
  const title = escapeHtml(book?.title || (isbn ? `ISBN ${isbn}` : '未命名藏书'));
  const author = escapeHtml(formatPeople(book?.authors) || (book?.publisher || '佚名'));
  const pubLine = escapeHtml(book?.publisher || (isbn ? formatIsbn(isbn) : ''));
  const tone = coverToneIndex(book);

  const fallbackBlock = (hiddenCls = '') => `
    <div class="book-cover-fallback cover-tone-${tone} ${extraClass} ${hiddenCls}">
      <div class="fallback-top-group">
        <div class="fallback-title">${title}</div>
      </div>
      <div class="fallback-meta">
        <div class="fallback-author">${author}</div>
        ${pubLine ? `<div class="fallback-pub">${pubLine}</div>` : ''}
      </div>
    </div>
  `;

  if (url) {
    return `
      <img
        class="book-cover-img ${extraClass}"
        src="${url}"
        alt="${title}"
        loading="lazy"
        decoding="async"
        onerror="this.style.display='none'; if(this.nextElementSibling) this.nextElementSibling.classList.remove('is-hidden');"
      />
      ${fallbackBlock('is-hidden')}
    `;
  }

  return fallbackBlock('');
}

export function renderMiniThumb(book) {
  const url = getBookCoverUrl(book, 'thumb');
  const ch = escapeHtml((book?.title || '书').trim().charAt(0) || '书');
  const tone = coverToneIndex(book);
  if (url) {
    return `<img src="${url}" alt="" loading="lazy" decoding="async" onerror="this.outerHTML='<div class=\\'table-thumb-mini cover-tone-${tone}\\'>${ch}</div>'" />`;
  }
  return `<div class="table-thumb-mini cover-tone-${tone}">${ch}</div>`;
}

export function showToast(message, type = 'success', duration = 3600) {
  const root = document.getElementById('toast-root');
  if (!root) return;
  const el = document.createElement('div');
  const cls = type === 'error' ? 'toast-error' : type === 'warn' ? 'toast-warn' : type === 'info' ? 'toast-info' : '';
  el.className = `toast ${cls}`;
  el.innerHTML = `
    <div style="flex:1;line-height:1.45;">${escapeHtml(message)}</div>
    <button type="button" class="btn-ghost" style="border:none;padding:0 4px;font-size:16px;line-height:1;" aria-label="关闭">&times;</button>
  `;
  const remove = () => {
    if (el.parentNode) el.parentNode.removeChild(el);
  };
  el.querySelector('button').addEventListener('click', remove);
  root.appendChild(el);
  if (duration > 0) setTimeout(remove, duration);
}

export const modal = {
  open(html, { width = '620px', onMount } = {}) {
    const root = document.getElementById('modal-root');
    const dialog = document.getElementById('modal-dialog');
    const content = document.getElementById('modal-content');
    if (!root || !dialog || !content) return;
    dialog.style.width = `min(${width}, 100%)`;
    content.innerHTML = html;
    root.classList.remove('is-hidden');
    root.setAttribute('aria-hidden', 'false');
    if (typeof onMount === 'function') onMount(content);
  },
  close() {
    const root = document.getElementById('modal-root');
    const content = document.getElementById('modal-content');
    if (!root) return;
    root.classList.add('is-hidden');
    root.setAttribute('aria-hidden', 'true');
    if (content) content.innerHTML = '';
  },
  isOpen() {
    const root = document.getElementById('modal-root');
    return Boolean(root && !root.classList.contains('is-hidden'));
  },
};

let _drawerOnClose = null;
export const drawer = {
  open(html, { onMount, onClose } = {}) {
    const root = document.getElementById('drawer-root');
    const content = document.getElementById('drawer-content');
    if (!root || !content) return;
    _drawerOnClose = typeof onClose === 'function' ? onClose : null;
    content.innerHTML = html;
    root.classList.remove('is-hidden');
    root.setAttribute('aria-hidden', 'false');
    if (typeof onMount === 'function') onMount(content);
  },
  close() {
    const root = document.getElementById('drawer-root');
    const content = document.getElementById('drawer-content');
    if (!root) return;
    root.classList.add('is-hidden');
    root.setAttribute('aria-hidden', 'true');
    if (content) content.innerHTML = '';
    if (_drawerOnClose) {
      const cb = _drawerOnClose;
      _drawerOnClose = null;
      try {
        cb();
      } catch {}
    }
  },
  isOpen() {
    const root = document.getElementById('drawer-root');
    return Boolean(root && !root.classList.contains('is-hidden'));
  },
};

export function formatShelfLabel(shelf) {
  if (!shelf) return '未分配书架';
  if (shelf.name) return shelf.name;
  return [shelf.room, shelf.bookcase, shelf.layer].filter(Boolean).join(' / ') || `书架 #${shelf.id}`;
}
