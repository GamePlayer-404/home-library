/**
 * Smart USB / Bluetooth HID Barcode Scanner Listener + Pure Book ISBN-10/ISBN-13 Helpers.
 */

function toHalfWidth(str) {
  return String(str || '')
    .replace(/[\uFF01-\uFF5E]/g, (ch) => String.fromCharCode(ch.charCodeAt(0) - 0xfee0))
    .replace(/\u3000/g, ' ');
}

function isValidIsbn13(digits) {
  if (!/^\d{13}$/.test(digits)) return false;
  if (digits.startsWith('9790')) return false;
  if (!digits.startsWith('978') && !digits.startsWith('979')) return false;
  let sum = 0;
  for (let i = 0; i < 12; i++) {
    sum += Number(digits[i]) * (i % 2 === 0 ? 1 : 3);
  }
  const check = (10 - (sum % 10)) % 10;
  return check === Number(digits[12]);
}

function isValidIsbn10(code) {
  if (!/^\d{9}[\dX]$/.test(code)) return false;
  let sum = 0;
  for (let i = 0; i < 10; i++) {
    const val = code[i] === 'X' ? 10 : Number(code[i]);
    sum += val * (10 - i);
  }
  return sum % 11 === 0;
}

function isbn10To13(isbn10) {
  const core = '978' + isbn10.slice(0, 9);
  let sum = 0;
  for (let i = 0; i < 12; i++) {
    sum += Number(core[i]) * (i % 2 === 0 ? 1 : 3);
  }
  const check = (10 - (sum % 10)) % 10;
  return core + String(check);
}

/**
 * Validate and normalize an ISBN-10 or ISBN-13 string into canonical 13 digits, or null.
 */
export function normalizeIsbn(raw) {
  if (!raw) return null;
  let s = toHalfWidth(raw).trim();
  s = s.replace(/^\][A-Za-z][0-9]/, '').trim();
  s = s.replace(/^(?:ISBN-?13|ISBN-?10|ISBN|书号)\s*[:：]?\s*/i, '').trim();
  const compact = s.replace(/[^0-9Xx]/g, '').toUpperCase();

  if (compact.length === 13 && isValidIsbn13(compact)) {
    return compact;
  }
  if (compact.length === 10 && isValidIsbn10(compact)) {
    return isbn10To13(compact);
  }
  if ((compact.length === 15 || compact.length === 18) && isValidIsbn13(compact.slice(0, 13))) {
    return compact.slice(0, 13);
  }
  return null;
}

/**
 * Format 13-digit ISBN for readable display.
 */
export function formatIsbn(isbn) {
  if (!isbn) return '';
  const digits = String(isbn).replace(/[^0-9X]/gi, '');
  if (digits.length === 13) {
    return `${digits.slice(0, 3)}-${digits.slice(3, 4)}-${digits.slice(4, 8)}-${digits.slice(8, 12)}-${digits.slice(12)}`;
  }
  return isbn;
}

export class HidScannerListener {
  constructor(options = {}) {
    this.onScan = options.onScan || (() => {});
    this.getDedicatedInput = options.getDedicatedInput || (() => null);
    this.isActive = options.isActive || (() => true);
    this.maxInterKeyMs = options.maxInterKeyMs ?? 80;
    this.maxTotalMs = options.maxTotalMs ?? 1200;
    this.minLength = options.minLength ?? 10;

    this._buffer = '';
    this._firstTs = 0;
    this._lastTs = 0;
    this._resetTimer = null;
    this._boundHandler = this._handleKeyDown.bind(this);
    this._attached = false;
  }

  attach() {
    if (this._attached) return;
    window.addEventListener('keydown', this._boundHandler, true);
    this._attached = true;
  }

  detach() {
    if (!this._attached) return;
    window.removeEventListener('keydown', this._boundHandler, true);
    this._attached = false;
    this._reset();
  }

  _reset() {
    this._buffer = '';
    this._firstTs = 0;
    this._lastTs = 0;
    if (this._resetTimer) {
      clearTimeout(this._resetTimer);
      this._resetTimer = null;
    }
  }

  _isEditableTarget(el) {
    if (!el) return false;
    const tag = (el.tagName || '').toUpperCase();
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
    if (el.isContentEditable) return true;
    return false;
  }

  _handleKeyDown(e) {
    if (!this.isActive()) return;
    if (e.ctrlKey || e.altKey || e.metaKey) return;

    const dedicated = this.getDedicatedInput();
    const target = e.target;

    if (dedicated && target === dedicated) {
      this._reset();
      return;
    }
    if (this._isEditableTarget(target)) {
      this._reset();
      return;
    }

    const now = performance.now();

    if (e.key === 'Enter' || e.key === 'Tab') {
      if (this._buffer.length >= this.minLength) {
        const elapsed = now - this._firstTs;
        const avgInterval = elapsed / Math.max(1, this._buffer.length);
        if (elapsed <= this.maxTotalMs && avgInterval <= this.maxInterKeyMs) {
          const captured = this._buffer;
          e.preventDefault();
          e.stopPropagation();
          this._reset();
          this.onScan(captured, { source: 'pc_hid' });
          return;
        }
      }
      this._reset();
      return;
    }

    if (e.key.length === 1 && /^[0-9Xx-]$/.test(e.key)) {
      if (this._lastTs && now - this._lastTs > this.maxInterKeyMs * 1.5) {
        this._reset();
      }
      if (!this._buffer) {
        this._firstTs = now;
      }
      this._buffer += e.key;
      this._lastTs = now;

      if (this._resetTimer) clearTimeout(this._resetTimer);
      this._resetTimer = setTimeout(() => this._reset(), this.maxInterKeyMs * 2.5);
    } else if (e.key !== 'Shift') {
      this._reset();
    }
  }
}
