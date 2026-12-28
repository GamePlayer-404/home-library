/**
 * 借出管理 (Loans View)
 */

import { api } from '../api.js?v=1';
import { formatIsbn } from '../hid-scanner.js?v=1';
import { openBookDetailDrawer, openCreateLoanModal } from './book-detail.js?v=1';
import { escapeHtml, formatDate, showToast } from './utils.js?v=1';

export function createLoansView(ctx) {
  let container = null;
  let mounted = false;
  let tab = 'active';
  let data = { items: [], active_count: 0, overdue_count: 0 };

  async function loadAndRender() {
    if (!mounted || !container) return;
    try {
      data = await api.listLoans({ status: tab });
      render();
    } catch (err) {
      showToast(`加载借阅记录失败：${err.message}`, 'error');
    }
  }

  function render() {
    if (!container) return;
    const items = data.items || [];

    const cardsHtml = items
      .map((loan) => {
        const isReturned = Boolean(loan.returned_at);
        const thumb =
          loan.book_has_cover && loan.book_cover_thumb_url
            ? `<img src="${escapeHtml(loan.book_cover_thumb_url)}" alt="" loading="lazy" decoding="async" />`
            : `<div class="table-thumb-mini cover-tone-1">${escapeHtml((loan.book_title || '书').charAt(0))}</div>`;

        return `
          <article class="loan-card ${!isReturned && loan.is_overdue ? 'is-overdue' : ''}">
            <div style="display:flex;align-items:center;gap:14px;min-width:0;flex:1;">
              <div class="scan-feed-cover" style="cursor:pointer;" data-open-book="${loan.book_id}">
                ${thumb}
              </div>
              <div style="min-width:0;">
                <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                  <strong style="font-size:15px;cursor:pointer;" data-open-book="${loan.book_id}">${escapeHtml(loan.book_title || `书目 #${loan.book_id}`)}</strong>
                  ${
                    isReturned
                      ? `<span class="badge badge-jade">已归还</span>`
                      : loan.is_overdue
                        ? `<span class="badge badge-danger">已逾期</span>`
                        : `<span class="badge badge-accent">借出中</span>`
                  }
                </div>
                <div class="form-hint" style="margin-top:4px;display:flex;gap:12px;flex-wrap:wrap;">
                  <span>借阅人：<strong>${escapeHtml(loan.borrower)}</strong></span>
                  <span>借出：${formatDate(loan.borrowed_at)}</span>
                  ${loan.due_date ? `<span>应还：${formatDate(loan.due_date)}</span>` : ''}
                  ${isReturned ? `<span>实还：${formatDate(loan.returned_at)}</span>` : ''}
                  ${loan.book_isbn ? `<span class="mono">ISBN ${escapeHtml(formatIsbn(loan.book_isbn))}</span>` : ''}
                </div>
                ${loan.notes ? `<div class="text-secondary" style="font-size:12.5px;margin-top:4px;">备注：${escapeHtml(loan.notes)}</div>` : ''}
              </div>
            </div>
            <div class="action-row">
              <button type="button" class="btn btn-sm" data-open-book="${loan.book_id}">查看图书</button>
              ${
                !isReturned
                  ? `<button type="button" class="btn btn-sm btn-jade" data-return-loan="${loan.id}">确认归还</button>`
                  : `<button type="button" class="btn btn-sm btn-ghost text-muted" data-del-loan="${loan.id}">删除记录</button>`
              }
            </div>
          </article>
        `;
      })
      .join('');

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">借出管理</h1>
          <p class="page-subtitle">记录好友借书去向，逾期自动提醒，归还一键核销</p>
        </div>
        <div class="page-actions">
          <button type="button" class="btn btn-primary" id="loans-btn-create">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>
            登记借出
          </button>
        </div>
      </div>

      <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:16px;">
        <div class="tabs-bar" style="margin-bottom:0;">
          <button type="button" class="tab-btn ${tab === 'active' ? 'is-active' : ''}" data-loan-tab="active">
            当前借出 (${data.active_count || 0})
          </button>
          <button type="button" class="tab-btn ${tab === 'returned' ? 'is-active' : ''}" data-loan-tab="returned">
            已归还历史
          </button>
          <button type="button" class="tab-btn ${tab === 'all' ? 'is-active' : ''}" data-loan-tab="all">
            全部记录
          </button>
        </div>
        ${
          data.overdue_count > 0
            ? `<span class="badge badge-danger" style="font-size:12.5px;padding:4px 10px;">当前有 ${data.overdue_count} 本已逾期未还</span>`
            : ''
        }
      </div>

      ${
        items.length
          ? `<div class="loan-list">${cardsHtml}</div>`
          : `<div class="card"><div class="empty-state"><h3>${tab === 'active' ? '目前没有外借中的图书' : '暂无相关借阅记录'}</h3><p>点击右上角“登记借出”，或在任意图书详情页即可登记借书给亲友。</p></div></div>`
      }
    `;

    container.querySelector('#loans-btn-create')?.addEventListener('click', () => {
      openCreateLoanModal(ctx, null, () => loadAndRender());
    });

    container.querySelectorAll('[data-loan-tab]').forEach((btn) => {
      btn.addEventListener('click', () => {
        tab = btn.getAttribute('data-loan-tab');
        loadAndRender();
      });
    });

    container.querySelectorAll('[data-open-book]').forEach((el) => {
      el.addEventListener('click', () => openBookDetailDrawer(el.getAttribute('data-open-book'), ctx));
    });

    container.querySelectorAll('[data-return-loan]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const id = btn.getAttribute('data-return-loan');
        btn.disabled = true;
        btn.textContent = '处理中…';
        try {
          await api.returnLoan(id);
          showToast('已确认归还！', 'success');
          ctx.notifyDataChanged('loans');
          loadAndRender();
        } catch (err) {
          showToast(`归还失败：${err.message}`, 'error');
          btn.disabled = false;
          btn.textContent = '确认归还';
        }
      });
    });

    container.querySelectorAll('[data-del-loan]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const id = btn.getAttribute('data-del-loan');
        btn.disabled = true;
        try {
          await api.deleteLoan(id);
          showToast('已删除该条历史借阅记录', 'info');
          loadAndRender();
        } catch (err) {
          showToast(`删除失败：${err.message}`, 'error');
          btn.disabled = false;
        }
      });
    });
  }

  return {
    mount(el) {
      container = el;
      mounted = true;
      loadAndRender();
    },
    unmount() {
      mounted = false;
      container = null;
    },
    refresh() {
      if (mounted) loadAndRender();
    },
  };
}
