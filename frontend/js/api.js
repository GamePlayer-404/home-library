/**
 * API client for 家藏书阁 (Home Chinese Book Library — Pure Books Edition)
 * Aligned with API_CONTRACT.md
 */

export class ApiError extends Error {
  constructor(message, status = 0, code = '', payload = null) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.payload = payload;
  }
}

async function request(url, { method = 'GET', body = null, signal = null, isForm = false } = {}) {
  const headers = {};
  let reqBody = body;

  if (body !== null && !isForm) {
    headers['Content-Type'] = 'application/json';
    reqBody = JSON.stringify(body);
  }

  let res;
  try {
    res = await fetch(url, { method, headers, body: reqBody, signal });
  } catch (err) {
    if (err && err.name === 'AbortError') throw err;
    throw new ApiError('无法连接到本地书库服务，请确认程序正在运行', 0, 'network_error');
  }

  const contentType = res.headers.get('content-type') || '';
  let data = null;
  if (contentType.includes('application/json')) {
    try {
      data = await res.json();
    } catch {
      data = null;
    }
  } else if (res.status !== 204) {
    try {
      data = await res.text();
    } catch {
      data = null;
    }
  }

  if (!res.ok) {
    const detail =
      (data && typeof data === 'object' && (data.detail || data.message)) ||
      (typeof data === 'string' && data.trim()) ||
      `请求失败 (${res.status})`;
    const code = (data && typeof data === 'object' && data.code) || '';
    throw new ApiError(detail, res.status, code, data);
  }

  return data;
}

function buildQuery(params = {}) {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === '') continue;
    sp.set(k, String(v));
  }
  const q = sp.toString();
  return q ? `?${q}` : '';
}

export const api = {
  // Health & LAN
  getHealth() {
    return request('/api/health');
  },
  getLanInfo() {
    return request('/api/lan/info');
  },

  // Books
  listBooks(params = {}, signal = null) {
    return request(`/api/books${buildQuery(params)}`, { signal });
  },
  getBook(id) {
    return request(`/api/books/${encodeURIComponent(id)}`);
  },
  createBook(payload) {
    return request('/api/books', { method: 'POST', body: payload });
  },
  updateBook(id, payload) {
    return request(`/api/books/${encodeURIComponent(id)}`, { method: 'PATCH', body: payload });
  },
  deleteBook(id) {
    return request(`/api/books/${encodeURIComponent(id)}`, { method: 'DELETE' });
  },

  // Scanning & Enrichment
  scanIsbn({
    isbn = '',
    shelf_id = null,
    tags = [],
    source = 'manual',
    push_only = false,
    force_add_copy = false,
  }) {
    const payload = {
      isbn: String(isbn || '').trim(),
      source,
      push_only: Boolean(push_only),
      force_add_copy: Boolean(force_add_copy),
    };
    if (shelf_id !== null && shelf_id !== undefined && shelf_id !== '') {
      payload.shelf_id = Number(shelf_id);
    }
    if (Array.isArray(tags) && tags.length > 0) {
      payload.tags = tags;
    }
    return request('/api/scan', { method: 'POST', body: payload });
  },
  enrichBook(id, { force = true } = {}) {
    return request(`/api/books/${encodeURIComponent(id)}/enrich`, {
      method: 'POST',
      body: { force },
    });
  },
  enrichPending({ limit = 100, book_ids = null, include_missing_covers = true } = {}) {
    const body = { limit, include_missing_covers: Boolean(include_missing_covers) };
    if (book_ids) body.book_ids = book_ids;
    return request('/api/books/enrich-pending', { method: 'POST', body });
  },

  // Covers
  uploadCover(bookId, file) {
    const fd = new FormData();
    fd.append('file', file);
    return request(`/api/books/${encodeURIComponent(bookId)}/cover`, {
      method: 'POST',
      body: fd,
      isForm: true,
    });
  },
  deleteCover(bookId) {
    return request(`/api/books/${encodeURIComponent(bookId)}/cover`, { method: 'DELETE' });
  },

  // Shelves
  listShelves() {
    return request('/api/shelves');
  },
  createShelf(payload) {
    return request('/api/shelves', { method: 'POST', body: payload });
  },
  updateShelf(id, payload) {
    return request(`/api/shelves/${encodeURIComponent(id)}`, { method: 'PATCH', body: payload });
  },
  deleteShelf(id) {
    return request(`/api/shelves/${encodeURIComponent(id)}`, { method: 'DELETE' });
  },

  // Tags
  listTags() {
    return request('/api/tags');
  },

  // Loans
  listLoans({ status = 'active', book_id = '' } = {}) {
    return request(`/api/loans${buildQuery({ status, book_id })}`);
  },
  createLoan(payload) {
    return request('/api/loans', { method: 'POST', body: payload });
  },
  returnLoan(id) {
    return request(`/api/loans/${encodeURIComponent(id)}/return`, { method: 'POST' });
  },
  deleteLoan(id) {
    return request(`/api/loans/${encodeURIComponent(id)}`, { method: 'DELETE' });
  },

  // Stats & Settings
  getStats() {
    return request('/api/stats');
  },
  getSettings() {
    return request('/api/settings');
  },
  updateSettings(payload) {
    return request('/api/settings', { method: 'PATCH', body: payload });
  },

  // Import / Export & HDD Maintenance
  getExportUrl(format = 'xlsx') {
    return `/api/export?format=${encodeURIComponent(format)}`;
  },
  importFile(file, duplicateMode = 'skip') {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('duplicate_mode', duplicateMode);
    return request('/api/import', { method: 'POST', body: fd, isForm: true });
  },
  getMaintenanceStatus() {
    return request('/api/maintenance/status');
  },
  optimizeDatabase({ vacuum = false } = {}) {
    return request('/api/maintenance/optimize', { method: 'POST', body: { vacuum } });
  },
  getBackupUrl() {
    return '/api/maintenance/backup';
  },
  restoreBackup(file) {
    const fd = new FormData();
    fd.append('file', file);
    return request('/api/maintenance/restore', { method: 'POST', body: fd, isForm: true });
  },
};

/**
 * Connect to SSE event stream (`/api/events`) with automatic reconnect.
 */
export function connectEvents(handlers = {}) {
  let es = null;
  let closed = false;
  let retryTimer = null;

  const eventNames = [
    'connected',
    'scan_checkin',
    'scan_duplicate',
    'mobile_scan_push',
    'book_created',
    'book_updated',
    'book_deleted',
    'enrich_progress',
    'loan_updated',
    'shelf_updated',
    'settings_updated',
  ];

  function open() {
    if (closed) return;
    try {
      es = new EventSource('/api/events');
    } catch {
      handlers.onStatus?.('error');
      scheduleRetry();
      return;
    }

    es.onopen = () => {
      handlers.onStatus?.('connected');
    };

    es.onerror = () => {
      handlers.onStatus?.('error');
      if (es) {
        es.close();
        es = null;
      }
      scheduleRetry();
    };

    for (const name of eventNames) {
      es.addEventListener(name, (ev) => {
        let payload = null;
        try {
          payload = ev.data ? JSON.parse(ev.data) : {};
        } catch {
          payload = {};
        }
        if (name === 'connected') {
          handlers.onStatus?.('connected');
        }
        handlers.onEvent?.(name, payload);
      });
    }
  }

  function scheduleRetry() {
    if (closed || retryTimer) return;
    retryTimer = setTimeout(() => {
      retryTimer = null;
      open();
    }, 3500);
  }

  open();

  return {
    close() {
      closed = true;
      if (retryTimer) clearTimeout(retryTimer);
      if (es) es.close();
    },
  };
}
