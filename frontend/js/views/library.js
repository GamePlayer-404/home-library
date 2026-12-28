/**
 * 藏书书架 (Library View — Pure Books Edition)
 * Debounced FTS5 search, multi-dimensional filters, Cover Wall & Compact Table toggle,
 * pagination, live SSE cover patching, Detail Drawer, and Manual Add modal.
 */

import { api } from '../api.js?v=1';
import { formatIsbn } from '../hid-scanner.js?v=1';
import { openBookDetailDrawer, openManualAddBookModal } from './book-detail.js?v=1';
import {
  debounce,
  escapeHtml,
  formatPeople,
  formatShelfLabel,
  renderCoverMarkup,
  renderMetaStatusBadge,
  renderMiniThumb,
  renderReadStatusBadge,
  showToast,
} from './utils.js?v=1';

const VIEW_MODE_KEY = 'hlib_library_view_mode';

function loadViewMode() {
  try {
    return localStorage.getItem(VIEW_MODE_KEY) === 'table' ? 'table' : 'grid';
  } catch {
    return 'grid';
  }
}

export function createLibraryView(ctx) {
  const state = {
    q: '',
    shelf_id: '',
    read_status: '',
    loan_status: 'all',
    metadata_status: '',
    tag: '',
    sort: 'created_at',
    order: 'desc',
    page: 1,
    page_size: 36,
    viewMode: loadViewMode(),
    items: [],
    total: 0,
    total_pages: 1,
    loading: false,
  };

  let container = null;
  let abortCtrl = null;
  let mounted = false;

  const debouncedFetch = debounce(() => {
    state.page = 1;
    fetchBooks();
  }, 180);

  function applyExternalFilter(filter = {}) {
    if (!filter || typeof filter !== 'object') return;
    if ('shelf_id' in filter) state.shelf_id = filter.shelf_id === null ? '' : String(filter.shelf_id);
    if ('metadata_status' in filter) state.metadata_status = filter.metadata_status || '';
    if ('read_status' in filter) state.read_status = filter.read_status || '';
    if ('loan_status' in filter) state.loan_status = filter.loan_status || 'all';
    if ('tag' in filter) state.tag = filter.tag || '';
    if ('q' in filter) state.q = filter.q || '';
    state.page = 1;
  }

  function hasActiveFilters() {
    return Boolean(
      state.q ||
        state.shelf_id !== '' ||
        state.read_status ||
        (state.loan_status && state.loan_status !== 'all') ||
        state.metadata_status ||
        state.tag
    );
  }

  function resetFilters() {
    state.q = '';
    state.shelf_id = '';
    state.read_status = '';
    state.loan_status = 'all';
    state.metadata_status = '';
    state.tag = '';
    state.page = 1;
    syncToolbarInputs();
    fetchBooks();
  }

  function syncToolbarInputs() {
    if (!container) return;
    const setVal = (sel, val) => {
      const el = container.querySelector(sel);
      if (el) el.value = val;
    };
    setVal('#lib-search-input', state.q);
    setVal('#lib-filter-shelf', state.shelf_id);
    setVal('#lib-filter-read', state.read_status);
    setVal('#lib-filter-loan', state.loan_status);
    setVal('#lib-filter-meta', state.metadata_status);
    setVal('#lib-filter-tag', state.tag);
    setVal('#lib-sort', `${state.sort}:${state.order}`);
    const clearBtn = container.querySelector('#lib-search-clear');
    if (clearBtn) clearBtn.classList.toggle('is-hidden', !state.q);
  }

  function getEnrichSummary() {
    const h = ctx.getHealth() || {};
    const pendingCount = Number(h.pending_count || 0);
    const missingCoverCount = Number(h.missing_cover_count || 0);
    const enrichableCount = Number(
      h.enrichable_count !== undefined
        ? h.enrichable_count
        : Math.max(pendingCount, missingCoverCount)
    );
    return { pendingCount, missingCoverCount, enrichableCount };
  }

  function formatEnrichBtnLabel() {
    const { pendingCount, missingCoverCount, enrichableCount } = getEnrichSummary();
    if (ctx.getEnrichState?.()?.running) return '正在补全书目与封面…';
    if (pendingCount === 0 && missingCoverCount > 0) {
      return `一键补全真实封面 (${missingCoverCount})`;
    }
    return `一键补全书目与封面 (${enrichableCount})`;
  }

  function renderEnrichProgressBar() {
    const slot = container?.querySelector('#lib-enrich-progress-slot');
    if (!slot) return;
    const st = ctx.getEnrichState?.();
    if (!st || !st.running) {
      slot.innerHTML = '';
      return;
    }
    const prog = st.progress || {};
    const total = Math.max(1, Number(prog.total || getEnrichSummary().enrichableCount || 1));
    const processed = Number(prog.processed || 0);
    const pct = Math.min(100, Math.round((processed / total) * 100));
    slot.innerHTML = `
      <div class="lib-enrich-banner">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;">
          <strong style="font-size:13.5px;">正在联网抓取书目资料与真实封面 (${processed} / ${total})…</strong>
          <span class="form-hint">${prog.current_isbn ? `<span class="mono">${escapeHtml(prog.current_isbn)}</span> ${escapeHtml(prog.current_title || '')}` : '请稍候…'}</span>
        </div>
        <div class="progress-track"><div class="progress-fill" style="width:${pct}%;"></div></div>
      </div>
    `;
  }

  function renderShell() {
    const shelves = ctx.getShelves();
    const tags = ctx.getTags();
    const { enrichableCount } = getEnrichSummary();
    const isEnriching = Boolean(ctx.getEnrichState?.()?.running);

    const shelfOptions = [
      `<option value="">全部书架</option>`,
      `<option value="0">未分配书架</option>`,
      ...shelves.map(
        (s) =>
          `<option value="${s.id}">${escapeHtml(formatShelfLabel(s))} (${s.book_count ?? 0})</option>`
      ),
    ].join('');

    const tagOptions = [
      `<option value="">全部标签</option>`,
      ...tags.map(
        (t) => `<option value="${escapeHtml(t.name)}">#${escapeHtml(t.name)} (${t.book_count})</option>`
      ),
    ].join('');

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">藏书书架</h1>
          <p class="page-subtitle">快速检索书名、作者、出版社、ISBN、笔记与书架位置</p>
        </div>
        <div class="page-actions">
          <button type="button" class="btn btn-sm btn-soft-jade ${enrichableCount > 0 || isEnriching ? '' : 'is-hidden'}" id="lib-btn-enrich-all" ${isEnriching ? 'disabled' : ''}>${escapeHtml(formatEnrichBtnLabel())}</button>
          <button type="button" class="btn" id="lib-btn-manual-add">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>
            手动添加旧书 / 无ISBN书
          </button>
          <button type="button" class="btn btn-primary" id="lib-btn-go-scan">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 7V5a2 2 0 0 1 2-2h2"/><path d="M17 3h2a2 2 0 0 1 2 2v2"/><path d="M21 17v2a2 2 0 0 1-2 2h-2"/><path d="M7 21H5a2 2 0 0 1-2-2v-2"/><path d="M8 8v8"/><path d="M12 8v8"/><path d="M16 8v8"/></svg>
            扫码入库
          </button>
        </div>
      </div>

      <div id="lib-enrich-progress-slot"></div>

      <section class="toolbar-card">
        <div class="toolbar-top">
          <div class="search-box">
            <svg class="search-box-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>
            <input
              type="text"
              class="input"
              id="lib-search-input"
              placeholder="搜书名、作者、出版社、ISBN、笔记、书架…（按 / 快速聚焦）"
              autocomplete="off"
            />
            <button type="button" class="search-clear-btn is-hidden" id="lib-search-clear" title="清空搜索">&times;</button>
          </div>

          <div class="view-switcher" role="group" aria-label="视图切换">
            <button type="button" data-view-mode="grid" class="${state.viewMode === 'grid' ? 'is-active' : ''}">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="7" height="7"/><rect x="14" y="3" width="7" height="7"/><rect x="3" y="14" width="7" height="7"/><rect x="14" y="14" width="7" height="7"/></svg>
              封面墙
            </button>
            <button type="button" data-view-mode="table" class="${state.viewMode === 'table' ? 'is-active' : ''}">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/><line x1="8" y1="18" x2="21" y2="18"/><line x1="3" y1="6" x2="3.01" y2="6"/><line x1="3" y1="12" x2="3.01" y2="12"/><line x1="3" y1="18" x2="3.01" y2="18"/></svg>
              表格列表
            </button>
          </div>
        </div>

        <div class="toolbar-filters">
          <select class="select filter-select" id="lib-filter-shelf" aria-label="书架筛选">${shelfOptions}</select>
          <select class="select filter-select" id="lib-filter-read" aria-label="阅读状态">
            <option value="">全部阅读状态</option>
            <option value="unread">未读</option>
            <option value="reading">在读</option>
            <option value="read">已读</option>
            <option value="shelved">搁置</option>
          </select>
          <select class="select filter-select" id="lib-filter-loan" aria-label="借阅状态">
            <option value="all">全部借出状态</option>
            <option value="available">在架可阅</option>
            <option value="loaned">已借出</option>
          </select>
          <select class="select filter-select" id="lib-filter-meta" aria-label="资料完整度">
            <option value="">全部资料状态</option>
            <option value="complete">已完善</option>
            <option value="pending">待补全</option>
            <option value="manual">手动录入</option>
          </select>
          <select class="select filter-select" id="lib-filter-tag" aria-label="标签筛选">${tagOptions}</select>
          <select class="select filter-select" id="lib-sort" aria-label="排序方式">
            <option value="created_at:desc">最新入库</option>
            <option value="updated_at:desc">最近更新</option>
            <option value="title:asc">书名 A-Z</option>
            <option value="pub_year:desc">出版年份（新→旧）</option>
            <option value="rating:desc">评分（高→低）</option>
            <option value="price:desc">定价（高→低）</option>
          </select>
          <button type="button" class="btn btn-sm btn-ghost is-hidden" id="lib-reset-filters">重置筛选</button>
        </div>

        <div class="toolbar-meta-row">
          <div id="lib-result-summary">正在载入书库…</div>
          ${
            tags.length > 0
              ? `<div class="active-tags-bar" id="lib-quick-tags">
                   <span class="text-muted">常用标签：</span>
                   ${tags
                     .slice(0, 8)
                     .map(
                       (t) =>
                         `<button type="button" class="tag-chip ${state.tag === t.name ? 'is-active' : ''}" data-quick-tag="${escapeHtml(t.name)}">#${escapeHtml(t.name)}</button>`
                     )
                     .join('')}
                 </div>`
              : ''
          }
        </div>
      </section>

      <div id="lib-books-stage"></div>
      <div id="lib-pagination-stage"></div>
    `;

    syncToolbarInputs();
    bindShellEvents();
  }

  function bindShellEvents() {
    const searchInput = container.querySelector('#lib-search-input');
    const clearBtn = container.querySelector('#lib-search-clear');

    searchInput?.addEventListener('input', () => {
      state.q = searchInput.value.trim();
      clearBtn?.classList.toggle('is-hidden', !state.q);
      debouncedFetch();
    });

    clearBtn?.addEventListener('click', () => {
      state.q = '';
      if (searchInput) searchInput.value = '';
      clearBtn.classList.add('is-hidden');
      state.page = 1;
      fetchBooks();
      searchInput?.focus();
    });

    const bindSelect = (sel, key, isSort = false) => {
      container.querySelector(sel)?.addEventListener('change', (e) => {
        if (isSort) {
          const [s, o] = String(e.target.value).split(':');
          state.sort = s || 'created_at';
          state.order = o || 'desc';
        } else {
          state[key] = e.target.value;
        }
        state.page = 1;
        fetchBooks();
      });
    };

    bindSelect('#lib-filter-shelf', 'shelf_id');
    bindSelect('#lib-filter-read', 'read_status');
    bindSelect('#lib-filter-loan', 'loan_status');
    bindSelect('#lib-filter-meta', 'metadata_status');
    bindSelect('#lib-filter-tag', 'tag');
    bindSelect('#lib-sort', 'sort', true);

    container.querySelector('#lib-reset-filters')?.addEventListener('click', resetFilters);

    container.querySelectorAll('[data-view-mode]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const mode = btn.getAttribute('data-view-mode');
        state.viewMode = mode;
        try {
          localStorage.setItem(VIEW_MODE_KEY, mode);
        } catch {}
        container.querySelectorAll('[data-view-mode]').forEach((b) => {
          b.classList.toggle('is-active', b.getAttribute('data-view-mode') === mode);
        });
        renderBooksStage();
      });
    });

    container.querySelectorAll('[data-quick-tag]').forEach((chip) => {
      chip.addEventListener('click', () => {
        const tag = chip.getAttribute('data-quick-tag');
        state.tag = state.tag === tag ? '' : tag;
        state.page = 1;
        syncToolbarInputs();
        updateQuickTagChips();
        fetchBooks();
      });
    });

    container.querySelector('#lib-btn-manual-add')?.addEventListener('click', () => {
      openManualAddBookModal(ctx, { onCreated: () => fetchBooks() });
    });
    container.querySelector('#lib-btn-go-scan')?.addEventListener('click', () => ctx.navigate('scan'));
    container.querySelector('#lib-btn-enrich-all')?.addEventListener('click', () => {
      ctx.triggerBatchEnrich?.({ include_missing_covers: true });
    });
    renderEnrichProgressBar();
  }

  function updateQuickTagChips() {
    container?.querySelectorAll('[data-quick-tag]').forEach((chip) => {
      chip.classList.toggle('is-active', chip.getAttribute('data-quick-tag') === state.tag);
    });
  }

  async function fetchBooks() {
    if (!mounted || !container) return;
    if (abortCtrl) abortCtrl.abort();
    abortCtrl = new AbortController();
    state.loading = true;

    const resetBtn = container.querySelector('#lib-reset-filters');
    if (resetBtn) resetBtn.classList.toggle('is-hidden', !hasActiveFilters());
    updateQuickTagChips();

    try {
      const res = await api.listBooks(
        {
          q: state.q,
          shelf_id: state.shelf_id,
          read_status: state.read_status,
          loan_status: state.loan_status,
          metadata_status: state.metadata_status,
          tag: state.tag,
          sort: state.sort,
          order: state.order,
          page: state.page,
          page_size: state.page_size,
        },
        abortCtrl.signal
      );
      if (!mounted) return;
      state.items = res.items || [];
      state.total = Number(res.total || 0);
      state.page = Number(res.page || 1);
      state.total_pages = Math.max(1, Number(res.total_pages || 1));
      state.loading = false;
      renderBooksStage();
      renderPagination();
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      state.loading = false;
      showToast(`读取书目失败：${err.message}`, 'error');
    }
  }

  function renderBooksStage() {
    const stage = container?.querySelector('#lib-books-stage');
    const summary = container?.querySelector('#lib-result-summary');
    if (!stage) return;

    if (summary) {
      summary.innerHTML = hasActiveFilters()
        ? `筛选结果：共 <strong>${state.total}</strong> 种图书`
        : `馆藏总计：共 <strong>${state.total}</strong> 种图书（第 ${state.page} / ${state.total_pages} 页）`;
    }

    if (!state.items.length) {
      stage.innerHTML = `
        <div class="card">
          <div class="empty-state">
            <div class="empty-state-icon">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>
            </div>
            <h3>${hasActiveFilters() ? '没有找到符合条件的图书' : '书架还是空的，开始录入第一本书吧'}</h3>
            <p>${
              hasActiveFilters()
                ? '可以尝试调整关键词或清空当前筛选条件。'
                : '支持电脑 USB/蓝牙扫码枪、手机局域网扫码，或手动录入无条码旧书。'
            }</p>
            <div class="action-row" style="margin-top:6px;">
              ${
                hasActiveFilters()
                  ? `<button type="button" class="btn" id="empty-btn-reset">清空所有筛选</button>`
                  : `<button type="button" class="btn btn-primary" id="empty-btn-scan">前往扫码入库</button>
                     <button type="button" class="btn" id="empty-btn-manual">手动添加一本</button>`
              }
            </div>
          </div>
        </div>
      `;
      stage.querySelector('#empty-btn-reset')?.addEventListener('click', resetFilters);
      stage.querySelector('#empty-btn-scan')?.addEventListener('click', () => ctx.navigate('scan'));
      stage.querySelector('#empty-btn-manual')?.addEventListener('click', () =>
        openManualAddBookModal(ctx, { onCreated: () => fetchBooks() })
      );
      return;
    }

    if (state.viewMode === 'table') renderTableView(stage);
    else renderGridView(stage);
  }

  function renderCardCoverHtml(book) {
    return `
      ${renderCoverMarkup(book, 'thumb')}
      <div class="cover-badges-tl">
        ${book.is_loaned ? `<span class="cover-pill cover-pill-loaned">已借出</span>` : ''}
        ${book.metadata_status === 'pending' ? `<span class="cover-pill cover-pill-pending">待补全</span>` : ''}
      </div>
      <div class="cover-badges-tr">
        ${book.copies > 1 ? `<span class="cover-pill cover-pill-copies">&times;${book.copies}</span>` : ''}
      </div>
    `;
  }

  function renderGridView(stage) {
    const cards = state.items
      .map((book) => {
        const title = escapeHtml(book.title || (book.isbn ? `ISBN ${book.isbn}` : '未命名藏书'));
        const author = escapeHtml(formatPeople(book.authors) || '佚名');
        const shelf = escapeHtml(book.shelf_name || '未分配');
        const ratingStars = book.rating > 0 ? `<span class="text-amber">★${book.rating}</span>` : '';

        return `
          <article class="book-card" data-book-id="${book.id}" tabindex="0" role="button" aria-label="查看《${title}》">
            <div class="book-cover-wrap">${renderCardCoverHtml(book)}</div>
            <div class="book-card-body">
              <div class="book-card-title" title="${title}">${title}</div>
              <div class="book-card-author" title="${author}">${author}</div>
              <div class="book-card-foot">
                <span class="book-card-shelf" title="${shelf}">${shelf}</span>
                <span style="display:inline-flex;align-items:center;gap:4px;">
                  ${ratingStars}
                  ${renderReadStatusBadge(book.read_status)}
                </span>
              </div>
            </div>
          </article>
        `;
      })
      .join('');

    stage.innerHTML = `<div class="book-grid">${cards}</div>`;

    stage.querySelectorAll('[data-book-id]').forEach((card) => {
      const open = () => openBookDetailDrawer(card.getAttribute('data-book-id'), ctx);
      card.addEventListener('click', open);
      card.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          open();
        }
      });
    });
  }

  function renderTableView(stage) {
    const rows = state.items
      .map((book) => {
        const title = escapeHtml(book.title || `ISBN ${book.isbn || ''}`);
        const author = escapeHtml(formatPeople(book.authors) || '—');
        const pub = escapeHtml([book.publisher, book.pub_year].filter(Boolean).join(' · ') || '—');
        const shelf = escapeHtml(book.shelf_name || '未分配');
        const loanTag = book.is_loaned
          ? `<span class="badge badge-accent">借给 ${escapeHtml(book.active_loan?.borrower || '他人')}</span>`
          : `<span class="text-muted">在架</span>`;
        const isbnText = book.isbn ? escapeHtml(formatIsbn(book.isbn)) : '无 ISBN';

        return `
          <tr class="is-clickable" data-book-id="${book.id}">
            <td>
              <div class="table-book-cell">
                <div class="table-thumb">${renderMiniThumb(book)}</div>
                <div style="min-width:0;">
                  <div style="font-weight:600;" class="truncate">${title}</div>
                  <div class="text-muted mono" style="font-size:11.5px;">${isbnText}</div>
                </div>
              </div>
            </td>
            <td>${author}</td>
            <td class="text-secondary">${pub}</td>
            <td>${shelf}</td>
            <td class="mono">${book.copies || 1}</td>
            <td>${renderReadStatusBadge(book.read_status)}</td>
            <td>${loanTag}</td>
            <td>${renderMetaStatusBadge(book.metadata_status)}</td>
          </tr>
        `;
      })
      .join('');

    stage.innerHTML = `
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>书名 / ISBN</th>
              <th>作者</th>
              <th>出版社 · 年份</th>
              <th>所在书架</th>
              <th>册数</th>
              <th>阅读</th>
              <th>在架状态</th>
              <th>资料状态</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    `;

    stage.querySelectorAll('tr[data-book-id]').forEach((row) => {
      row.addEventListener('click', () =>
        openBookDetailDrawer(row.getAttribute('data-book-id'), ctx)
      );
    });
  }

  function renderPagination() {
    const pgStage = container?.querySelector('#lib-pagination-stage');
    if (!pgStage) return;
    if (state.total <= state.page_size && state.total_pages <= 1) {
      pgStage.innerHTML = '';
      return;
    }

    const pages = [];
    const cur = state.page;
    const max = state.total_pages;
    const start = Math.max(1, cur - 2);
    const end = Math.min(max, cur + 2);

    if (start > 1) {
      pages.push(1);
      if (start > 2) pages.push('…');
    }
    for (let p = start; p <= end; p++) pages.push(p);
    if (end < max) {
      if (end < max - 1) pages.push('…');
      pages.push(max);
    }

    pgStage.innerHTML = `
      <div class="pagination-bar">
        <div class="text-muted" style="font-size:12.5px;">
          共 ${state.total} 种图书 · 每页
          <select class="select" id="lib-page-size" style="width:auto;display:inline-block;padding:3px 8px;margin:0 4px;font-size:12px;">
            <option value="24" ${state.page_size === 24 ? 'selected' : ''}>24</option>
            <option value="36" ${state.page_size === 36 ? 'selected' : ''}>36</option>
            <option value="60" ${state.page_size === 60 ? 'selected' : ''}>60</option>
            <option value="100" ${state.page_size === 100 ? 'selected' : ''}>100</option>
          </select>
          种
        </div>
        <div class="pagination-controls">
          <button type="button" class="btn btn-sm" data-goto-page="${cur - 1}" ${cur <= 1 ? 'disabled' : ''}>上一页</button>
          ${pages
            .map((p) =>
              p === '…'
                ? `<span class="text-muted" style="padding:0 4px;">…</span>`
                : `<button type="button" class="page-num-btn ${p === cur ? 'is-active' : ''}" data-goto-page="${p}">${p}</button>`
            )
            .join('')}
          <button type="button" class="btn btn-sm" data-goto-page="${cur + 1}" ${cur >= max ? 'disabled' : ''}>下一页</button>
        </div>
      </div>
    `;

    pgStage.querySelectorAll('[data-goto-page]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const next = Number(btn.getAttribute('data-goto-page'));
        if (next >= 1 && next <= state.total_pages && next !== state.page) {
          state.page = next;
          fetchBooks();
          window.scrollTo({ top: 0, behavior: 'smooth' });
        }
      });
    });

    pgStage.querySelector('#lib-page-size')?.addEventListener('change', (e) => {
      state.page_size = Number(e.target.value) || 36;
      state.page = 1;
      fetchBooks();
    });
  }

  function updateDynamicControls() {
    if (!container) return;
    const shelves = ctx.getShelves();
    const tags = ctx.getTags();
    const { enrichableCount } = getEnrichSummary();
    const isEnriching = Boolean(ctx.getEnrichState?.()?.running);

    const shelfSel = container.querySelector('#lib-filter-shelf');
    if (shelfSel) {
      shelfSel.innerHTML = [
        `<option value="">全部书架</option>`,
        `<option value="0">未分配书架</option>`,
        ...shelves.map(
          (s) =>
            `<option value="${s.id}">${escapeHtml(formatShelfLabel(s))} (${s.book_count ?? 0})</option>`
        ),
      ].join('');
      shelfSel.value = state.shelf_id;
    }

    const tagSel = container.querySelector('#lib-filter-tag');
    if (tagSel) {
      tagSel.innerHTML = [
        `<option value="">全部标签</option>`,
        ...tags.map(
          (t) => `<option value="${escapeHtml(t.name)}">#${escapeHtml(t.name)} (${t.book_count})</option>`
        ),
      ].join('');
      tagSel.value = state.tag;
    }

    const enrichBtn = container.querySelector('#lib-btn-enrich-all');
    if (enrichBtn) {
      enrichBtn.textContent = formatEnrichBtnLabel();
      enrichBtn.disabled = isEnriching;
      enrichBtn.classList.toggle('is-hidden', enrichableCount <= 0 && !isEnriching);
    }

    renderEnrichProgressBar();
  }

  function patchBookInPlace(updatedBook) {
    if (!updatedBook || !updatedBook.id) return false;
    const idx = state.items.findIndex((b) => Number(b.id) === Number(updatedBook.id));
    if (idx === -1) return false;

    state.items[idx] = { ...state.items[idx], ...updatedBook };
    if (!mounted || !container) return true;

    const book = state.items[idx];
    const el = container.querySelector(`[data-book-id="${book.id}"]`);
    if (!el) return true;

    if (state.viewMode === 'table') {
      const thumbEl = el.querySelector('.table-thumb');
      if (thumbEl) thumbEl.innerHTML = renderMiniThumb(book);
      const cells = el.querySelectorAll('td');
      if (cells[0]) {
        const titleEl = cells[0].querySelector('.truncate');
        if (titleEl) titleEl.textContent = book.title || book.isbn || '未命名藏书';
      }
      if (cells[1]) cells[1].textContent = formatPeople(book.authors) || '—';
      if (cells[2]) cells[2].textContent = [book.publisher, book.pub_year].filter(Boolean).join(' · ') || '—';
      if (cells[3]) cells[3].textContent = book.shelf_name || '未分配';
      if (cells[4]) cells[4].textContent = String(book.copies || 1);
      if (cells[5]) cells[5].innerHTML = renderReadStatusBadge(book.read_status);
      if (cells[7]) cells[7].innerHTML = renderMetaStatusBadge(book.metadata_status);
    } else {
      const coverWrap = el.querySelector('.book-cover-wrap');
      if (coverWrap) coverWrap.innerHTML = renderCardCoverHtml(book);
      const titleEl = el.querySelector('.book-card-title');
      if (titleEl) {
        const t = book.title || book.isbn || '未命名藏书';
        titleEl.textContent = t;
        titleEl.title = t;
      }
      const authorEl = el.querySelector('.book-card-author');
      if (authorEl) {
        const a = formatPeople(book.authors) || '佚名';
        authorEl.textContent = a;
        authorEl.title = a;
      }
      const shelfEl = el.querySelector('.book-card-shelf');
      if (shelfEl) {
        const sh = book.shelf_name || '未分配';
        shelfEl.textContent = sh;
        shelfEl.title = sh;
      }
    }
    return true;
  }

  return {
    mount(el, params = {}) {
      container = el;
      mounted = true;
      applyExternalFilter(params);
      renderShell();
      fetchBooks();
    },
    unmount() {
      mounted = false;
      if (abortCtrl) abortCtrl.abort();
      container = null;
    },
    refresh() {
      if (!mounted) return;
      updateDynamicControls();
      fetchBooks();
    },
    refreshEnrichUi() {
      if (!mounted) return;
      updateDynamicControls();
    },
    patchBookInPlace,
    focusSearch() {
      const input = container?.querySelector('#lib-search-input');
      if (input) {
        input.focus();
        input.select();
      }
    },
  };
}
