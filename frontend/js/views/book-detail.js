/**
 * Shared Book Detail Slide-over Drawer, Manual Add Book Modal, and Quick Loan Modal.
 * Preserves 720p viewport flex scrolling + sticky footer.
 */

import { api } from '../api.js?v=1';
import { formatIsbn } from '../hid-scanner.js?v=1';
import {
  drawer,
  escapeHtml,
  formatDate,
  formatDateTime,
  formatPeople,
  formatShelfLabel,
  modal,
  parseListInput,
  renderCoverMarkup,
  renderMetaStatusBadge,
  renderReadStatusBadge,
  showToast,
} from './utils.js?v=1';

let activeDrawerState = null;

function renderShelfOptions(shelves, selectedId) {
  const opts = [`<option value="">未分配书架</option>`];
  for (const s of shelves || []) {
    const sel = String(selectedId ?? '') === String(s.id) ? 'selected' : '';
    opts.push(`<option value="${s.id}" ${sel}>${escapeHtml(formatShelfLabel(s))}</option>`);
  }
  return opts.join('');
}

/**
 * Live-refresh an open Book Detail Drawer when SSE `book_updated` arrives
 * without clobbering unsaved form edits.
 */
export function handleBookUpdatedInDrawer(updatedBook) {
  if (!updatedBook || !drawer.isOpen() || !activeDrawerState) return;
  if (Number(activeDrawerState.bookId) !== Number(updatedBook.id)) return;

  const root = document.getElementById('drawer-content');
  if (!root) return;

  const prev = activeDrawerState.book || {};
  activeDrawerState.book = { ...prev, ...updatedBook };

  if (updatedBook.has_cover !== prev.has_cover || updatedBook.cover_etag !== prev.cover_etag) {
    const frame = root.querySelector('#drawer-cover-frame');
    if (frame) frame.innerHTML = renderCoverMarkup(activeDrawerState.book, 'medium');
    const delCoverBtn = root.querySelector('#drawer-cover-delete');
    if (delCoverBtn) delCoverBtn.classList.toggle('is-hidden', !updatedBook.has_cover);
  }

  const badgesWrap = root.querySelector('#drawer-meta-badges');
  if (badgesWrap) {
    badgesWrap.innerHTML = `
      ${renderMetaStatusBadge(updatedBook.metadata_status)}
      ${updatedBook.metadata_source ? `<span class="badge badge-neutral">来源: ${escapeHtml(updatedBook.metadata_source)}</span>` : ''}
    `;
  }

  const form = root.querySelector('#drawer-book-form');
  if (form) {
    const fillIfEmpty = (name, val) => {
      const el = form.querySelector(`[name="${name}"]`);
      if (!el || el.dataset.userEdited === '1') return;
      if (!String(el.value || '').trim() && val) el.value = String(val);
    };
    const titleEl = form.querySelector('[name="title"]');
    if (
      titleEl &&
      titleEl.dataset.userEdited !== '1' &&
      updatedBook.title &&
      (!titleEl.value.trim() || titleEl.value.startsWith('待补全'))
    ) {
      titleEl.value = updatedBook.title;
      const heroTitle = root.querySelector('.detail-title');
      if (heroTitle) heroTitle.textContent = updatedBook.title;
    }
    fillIfEmpty('subtitle', updatedBook.subtitle);
    fillIfEmpty('authors', formatPeople(updatedBook.authors));
    fillIfEmpty('translators', formatPeople(updatedBook.translators));
    fillIfEmpty('publisher', updatedBook.publisher);
    fillIfEmpty('pub_year', updatedBook.pub_year);
    fillIfEmpty('pages', updatedBook.pages);
    fillIfEmpty('price', updatedBook.price);
    fillIfEmpty('binding', updatedBook.binding);
    fillIfEmpty('category', updatedBook.category);
    fillIfEmpty('clc_code', updatedBook.clc_code);
    fillIfEmpty('summary', updatedBook.summary);
  }
}

export async function openBookDetailDrawer(bookId, ctx) {
  drawer.open(`
    <div class="drawer-inner">
      <div class="drawer-header">
        <h3 style="margin:0;font-family:var(--font-serif);">图书详情</h3>
        <button type="button" class="btn btn-ghost btn-sm" data-drawer-close>&times;</button>
      </div>
      <div class="drawer-body">
        <div class="empty-state" style="padding:48px 16px;"><p>正在读取图书信息…</p></div>
      </div>
    </div>
  `);

  let book;
  try {
    book = await api.getBook(bookId);
  } catch (err) {
    showToast(`加载详情失败：${err.message}`, 'error');
    drawer.close();
    return;
  }

  renderDrawerContent(book, ctx);
}

function renderDrawerContent(book, ctx) {
  activeDrawerState = { bookId: Number(book.id), book };
  const shelves = ctx.getShelves();
  const activeLoan = book.active_loan;
  const availableCopies = Math.max(0, (book.copies || 1) - (book.loaned_count || 0));
  let currentRating = Number(book.rating || 0);
  let deleteArmed = false;

  const isbnVal = (book.isbn || '').trim();
  const starsHtml = [1, 2, 3, 4, 5]
    .map(
      (n) =>
        `<button type="button" class="star-btn ${n <= currentRating ? 'is-filled' : ''}" data-star="${n}" title="${n} 星">★</button>`
    )
    .join('');

  drawer.open(
    `
    <div class="drawer-inner">
      <div class="drawer-header">
        <div style="display:flex;align-items:center;gap:8px;min-width:0;flex-wrap:wrap;">
          <h3 style="margin:0;font-family:var(--font-serif);font-size:17px;" class="truncate">书目详情与编辑</h3>
          <span id="drawer-meta-badges" style="display:inline-flex;align-items:center;gap:6px;flex-wrap:wrap;">
            ${renderMetaStatusBadge(book.metadata_status)}
            ${book.metadata_source ? `<span class="badge badge-neutral">来源: ${escapeHtml(book.metadata_source)}</span>` : ''}
          </span>
        </div>
        <button type="button" class="btn btn-ghost btn-sm" data-drawer-close aria-label="关闭">&times;</button>
      </div>

      <div class="drawer-body">
        <div class="detail-hero">
          <div class="detail-cover-box">
            <div class="detail-cover-frame" id="drawer-cover-frame">
              ${renderCoverMarkup(book, 'medium')}
            </div>
            <label class="btn btn-sm" style="width:100%;justify-content:center;cursor:pointer;">
              上传封面
              <input type="file" id="drawer-cover-input" accept="image/*" class="is-hidden" />
            </label>
            <button type="button" class="btn btn-sm btn-ghost text-muted ${book.has_cover ? '' : 'is-hidden'}" id="drawer-cover-delete" style="width:100%;">清除封面</button>
          </div>

          <div class="detail-summary-col">
            <h2 class="detail-title">${escapeHtml(book.title || '未命名藏书')}</h2>
            ${book.subtitle ? `<div class="text-secondary" style="font-size:13px;">${escapeHtml(book.subtitle)}</div>` : ''}
            <div class="text-secondary" style="font-size:13px;">
              ${escapeHtml(formatPeople(book.authors) || '作者未知')}
              ${book.translators?.length ? ` · 译：${escapeHtml(formatPeople(book.translators))}` : ''}
            </div>
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:2px;">
              ${
                isbnVal
                  ? `<span class="badge badge-neutral mono">ISBN ${escapeHtml(formatIsbn(isbnVal))}</span>`
                  : `<span class="badge badge-neutral">无 ISBN 旧书</span>`
              }
              ${renderReadStatusBadge(book.read_status)}
              <span class="badge badge-neutral">复本 ${book.copies || 1} 册 · 在架 ${availableCopies}</span>
            </div>

            <div style="display:flex;align-items:center;gap:8px;margin-top:4px;">
              <span class="text-muted" style="font-size:12px;">个人评分</span>
              <div class="star-rating" id="drawer-stars">${starsHtml}</div>
              <button type="button" class="btn btn-ghost btn-sm" id="drawer-star-clear" style="font-size:11.5px;padding:2px 6px;">清零</button>
            </div>

            <div class="action-row" style="margin-top:6px;">
              ${
                isbnVal
                  ? `<button type="button" class="btn btn-sm btn-soft-jade" id="drawer-btn-enrich">重新联网补全</button>`
                  : ''
              }
              ${
                availableCopies > 0
                  ? `<button type="button" class="btn btn-sm btn-soft-accent" id="drawer-btn-borrow">登记借出</button>`
                  : ''
              }
            </div>
          </div>
        </div>

        ${
          activeLoan
            ? `
          <div class="card" style="margin-bottom:18px;border-color:${activeLoan.is_overdue ? 'var(--danger)' : 'var(--accent)'};background:${activeLoan.is_overdue ? 'var(--danger-soft)' : 'var(--accent-soft)'};box-shadow:none;">
            <div class="card-body" style="padding:12px 15px;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;">
              <div>
                <div style="font-weight:600;font-size:13.5px;">
                  已借给：${escapeHtml(activeLoan.borrower)}
                  ${activeLoan.is_overdue ? `<span class="badge badge-danger" style="margin-left:6px;">已逾期</span>` : ''}
                </div>
                <div class="form-hint" style="margin-top:2px;">
                  借出日期 ${formatDate(activeLoan.borrowed_at)}
                  ${activeLoan.due_date ? ` · 应还 ${formatDate(activeLoan.due_date)}` : ''}
                  ${activeLoan.notes ? ` · ${escapeHtml(activeLoan.notes)}` : ''}
                </div>
              </div>
              <button type="button" class="btn btn-sm btn-jade" id="drawer-btn-return" data-loan-id="${activeLoan.id}">确认归还</button>
            </div>
          </div>
        `
            : ''
        }

        <form id="drawer-book-form">
          <div class="form-grid">
            <div class="form-field is-full">
              <label class="form-label">书名 *</label>
              <input class="input" name="title" value="${escapeHtml(book.title || '')}" required />
            </div>
            <div class="form-field is-full">
              <label class="form-label">副标题</label>
              <input class="input" name="subtitle" value="${escapeHtml(book.subtitle || '')}" />
            </div>
            <div class="form-field">
              <label class="form-label">ISBN</label>
              <input class="input mono" name="isbn" value="${escapeHtml(isbnVal)}" placeholder="13位或10位ISBN，旧书可留空" />
            </div>
            <div class="form-field">
              <label class="form-label">作者（多位用逗号或斜杠分隔）</label>
              <input class="input" name="authors" value="${escapeHtml(formatPeople(book.authors))}" />
            </div>
            <div class="form-field">
              <label class="form-label">译者</label>
              <input class="input" name="translators" value="${escapeHtml(formatPeople(book.translators))}" />
            </div>
            <div class="form-field">
              <label class="form-label">出版社</label>
              <input class="input" name="publisher" value="${escapeHtml(book.publisher || '')}" />
            </div>
            <div class="form-field">
              <label class="form-label">出版年份</label>
              <input class="input" name="pub_year" value="${escapeHtml(book.pub_year || '')}" placeholder="例如 2008 或 2023-06" />
            </div>
            <div class="form-field">
              <label class="form-label">页数</label>
              <input class="input" name="pages" value="${escapeHtml(book.pages || '')}" placeholder="例如 302" />
            </div>
            <div class="form-field">
              <label class="form-label">定价 (码洋)</label>
              <input class="input" name="price" value="${escapeHtml(book.price || '')}" placeholder="例如 48.00" />
            </div>
            <div class="form-field">
              <label class="form-label">装帧</label>
              <input class="input" name="binding" value="${escapeHtml(book.binding || '')}" placeholder="平装 / 精装 / 线装" />
            </div>
            <div class="form-field">
              <label class="form-label">分类</label>
              <input class="input" name="category" value="${escapeHtml(book.category || '')}" placeholder="文学 / 历史 / 社科…" />
            </div>
            <div class="form-field">
              <label class="form-label">中图分类号 (CLC)</label>
              <input class="input mono" name="clc_code" value="${escapeHtml(book.clc_code || '')}" placeholder="例如 I247.55" />
            </div>
            <div class="form-field">
              <label class="form-label">所在书架 / 位置</label>
              <select class="select" name="shelf_id">${renderShelfOptions(shelves, book.shelf_id)}</select>
            </div>
            <div class="form-field">
              <label class="form-label">精细位置备注</label>
              <input class="input" name="location_note" value="${escapeHtml(book.location_note || '')}" placeholder="例如 左侧靠窗第二格" />
            </div>
            <div class="form-field">
              <label class="form-label">复本册数</label>
              <input class="input mono" type="number" min="1" max="999" name="copies" value="${book.copies || 1}" />
            </div>
            <div class="form-field">
              <label class="form-label">阅读状态</label>
              <select class="select" name="read_status">
                <option value="unread" ${book.read_status === 'unread' ? 'selected' : ''}>未读</option>
                <option value="reading" ${book.read_status === 'reading' ? 'selected' : ''}>在读</option>
                <option value="read" ${book.read_status === 'read' ? 'selected' : ''}>已读</option>
                <option value="shelved" ${book.read_status === 'shelved' ? 'selected' : ''}>搁置</option>
              </select>
            </div>
            <div class="form-field is-full">
              <label class="form-label">标签（用逗号或斜杠分隔）</label>
              <input class="input" name="tags" value="${escapeHtml((book.tags || []).join(', '))}" placeholder="科幻, 必读, 签名本" />
            </div>
            <div class="form-field">
              <label class="form-label">实付购入价</label>
              <input class="input" name="purchase_price" value="${escapeHtml(book.purchase_price || '')}" placeholder="例如 32.50" />
            </div>
            <div class="form-field">
              <label class="form-label">购入日期</label>
              <input class="input" type="date" name="purchase_date" value="${escapeHtml(book.purchase_date || '')}" />
            </div>
            <div class="form-field is-full">
              <label class="form-label">购入渠道</label>
              <input class="input" name="purchase_channel" value="${escapeHtml(book.purchase_channel || '')}" placeholder="孔夫子旧书网 / 多抓鱼 / 京东 / 实体书店" />
            </div>
            <div class="form-field is-full">
              <label class="form-label">内容简介</label>
              <textarea class="textarea" name="summary" rows="3">${escapeHtml(book.summary || '')}</textarea>
            </div>
            <div class="form-field is-full">
              <label class="form-label">读书笔记 / 藏书备注</label>
              <textarea class="textarea" name="notes" rows="3" placeholder="记录购买记忆、品相、批注页码或简短书评…">${escapeHtml(book.notes || '')}</textarea>
            </div>
          </div>

          <div class="form-hint" style="margin-top:12px;">
            入库时间：${formatDateTime(book.created_at)} · 最近更新：${formatDateTime(book.updated_at)}
          </div>
        </form>
      </div>

      <div class="drawer-footer">
        <button type="button" class="btn btn-danger" id="drawer-btn-delete">删除此书</button>
        <div class="action-row">
          <button type="button" class="btn" data-drawer-close>取消</button>
          <button type="submit" form="drawer-book-form" class="btn btn-primary" id="drawer-btn-save">保存修改</button>
        </div>
      </div>
    </div>
    `,
    {
      onClose() {
        activeDrawerState = null;
      },
      onMount(root) {
        const bodyEl = root.querySelector('.drawer-body');
        if (bodyEl) bodyEl.scrollTop = 0;

        const form = root.querySelector('#drawer-book-form');
        form?.querySelectorAll('input, textarea, select').forEach((el) => {
          el.addEventListener('input', () => {
            el.dataset.userEdited = '1';
          });
          el.addEventListener('change', () => {
            el.dataset.userEdited = '1';
          });
        });

        const updateStars = (val) => {
          currentRating = val;
          root.querySelectorAll('[data-star]').forEach((btn) => {
            const n = Number(btn.getAttribute('data-star'));
            btn.classList.toggle('is-filled', n <= currentRating);
          });
        };
        root.querySelectorAll('[data-star]').forEach((btn) => {
          btn.addEventListener('click', () => updateStars(Number(btn.getAttribute('data-star'))));
        });
        root.querySelector('#drawer-star-clear')?.addEventListener('click', () => updateStars(0));

        const coverInput = root.querySelector('#drawer-cover-input');
        coverInput?.addEventListener('change', async () => {
          const file = coverInput.files?.[0];
          if (!file) return;
          try {
            const res = await api.uploadCover(book.id, file);
            book = {
              ...book,
              has_cover: res.has_cover,
              cover_etag: res.cover_etag,
              cover_thumb_url: res.cover_thumb_url,
              cover_medium_url: res.cover_medium_url,
            };
            showToast('封面已优化为 WebP 并存入本地封面库', 'success');
            renderDrawerContent(book, ctx);
            ctx.notifyDataChanged('books');
          } catch (err) {
            showToast(`封面上传失败：${err.message}`, 'error');
          }
        });

        root.querySelector('#drawer-cover-delete')?.addEventListener('click', async () => {
          try {
            await api.deleteCover(book.id);
            book = {
              ...book,
              has_cover: false,
              cover_etag: '',
              cover_thumb_url: null,
              cover_medium_url: null,
            };
            showToast('封面已清除，恢复模板封面', 'info');
            renderDrawerContent(book, ctx);
            ctx.notifyDataChanged('books');
          } catch (err) {
            showToast(`清除封面失败：${err.message}`, 'error');
          }
        });

        const enrichBtn = root.querySelector('#drawer-btn-enrich');
        enrichBtn?.addEventListener('click', async () => {
          enrichBtn.disabled = true;
          enrichBtn.textContent = '联网检索中…';
          try {
            const res = await api.enrichBook(book.id, { force: true });
            if (res.book) book = res.book;
            showToast(res.message || (res.enriched ? '书目信息已补全' : '暂未查到更新信息'), res.enriched ? 'success' : 'warn');
            renderDrawerContent(book, ctx);
            ctx.notifyDataChanged('books');
          } catch (err) {
            showToast(`补全失败：${err.message}`, 'error');
            enrichBtn.disabled = false;
            enrichBtn.textContent = '重新联网补全';
          }
        });

        root.querySelector('#drawer-btn-borrow')?.addEventListener('click', () => {
          openCreateLoanModal(ctx, book, async () => {
            try {
              const refreshed = await api.getBook(book.id);
              renderDrawerContent(refreshed, ctx);
            } catch {
              drawer.close();
            }
          });
        });

        const returnBtn = root.querySelector('#drawer-btn-return');
        returnBtn?.addEventListener('click', async () => {
          const loanId = returnBtn.getAttribute('data-loan-id');
          returnBtn.disabled = true;
          try {
            await api.returnLoan(loanId);
            showToast('已确认归还，恢复在架状态', 'success');
            const refreshed = await api.getBook(book.id);
            renderDrawerContent(refreshed, ctx);
            ctx.notifyDataChanged('loans');
          } catch (err) {
            showToast(`归还失败：${err.message}`, 'error');
            returnBtn.disabled = false;
          }
        });

        const saveBtn = root.querySelector('#drawer-btn-save');
        form?.addEventListener('submit', async (e) => {
          e.preventDefault();
          const fd = new FormData(form);
          const shelfVal = String(fd.get('shelf_id') || '').trim();
          const payload = {
            isbn: String(fd.get('isbn') || '').trim(),
            title: String(fd.get('title') || '').trim(),
            subtitle: String(fd.get('subtitle') || '').trim(),
            authors: parseListInput(fd.get('authors')),
            translators: parseListInput(fd.get('translators')),
            publisher: String(fd.get('publisher') || '').trim(),
            pub_year: String(fd.get('pub_year') || '').trim(),
            pages: String(fd.get('pages') || '').trim(),
            price: String(fd.get('price') || '').trim(),
            binding: String(fd.get('binding') || '').trim(),
            category: String(fd.get('category') || '').trim(),
            clc_code: String(fd.get('clc_code') || '').trim(),
            shelf_id: shelfVal ? Number(shelfVal) : null,
            location_note: String(fd.get('location_note') || '').trim(),
            copies: Math.max(1, Number(fd.get('copies') || 1)),
            read_status: String(fd.get('read_status') || 'unread'),
            rating: currentRating,
            tags: parseListInput(fd.get('tags')),
            purchase_price: String(fd.get('purchase_price') || '').trim(),
            purchase_date: String(fd.get('purchase_date') || '').trim(),
            purchase_channel: String(fd.get('purchase_channel') || '').trim(),
            summary: String(fd.get('summary') || '').trim(),
            notes: String(fd.get('notes') || '').trim(),
          };
          if (!payload.title) {
            showToast('请填写书名', 'warn');
            return;
          }
          saveBtn.disabled = true;
          saveBtn.textContent = '保存中…';
          try {
            const updated = await api.updateBook(book.id, payload);
            book = updated;
            showToast('修改已保存', 'success');
            renderDrawerContent(book, ctx);
            ctx.notifyDataChanged('books');
          } catch (err) {
            showToast(`保存失败：${err.message}`, 'error');
            saveBtn.disabled = false;
            saveBtn.textContent = '保存修改';
          }
        });

        const delBtn = root.querySelector('#drawer-btn-delete');
        delBtn?.addEventListener('click', async () => {
          if (!deleteArmed) {
            deleteArmed = true;
            delBtn.textContent = '再次点击确认彻底删除';
            delBtn.classList.add('btn-primary');
            setTimeout(() => {
              if (deleteArmed && delBtn) {
                deleteArmed = false;
                delBtn.textContent = '删除此书';
                delBtn.classList.remove('btn-primary');
              }
            }, 4000);
            return;
          }
          delBtn.disabled = true;
          try {
            await api.deleteBook(book.id);
            showToast(`已删除《${book.title || isbnVal}》`, 'info');
            drawer.close();
            ctx.notifyDataChanged('books');
          } catch (err) {
            showToast(`删除失败：${err.message}`, 'error');
            delBtn.disabled = false;
          }
        });
      },
    }
  );
}

export function openManualAddBookModal(ctx, { onCreated } = {}) {
  const shelves = ctx.getShelves();
  const defaultShelf = ctx.getSettings()?.default_shelf_id ?? '';

  modal.open(
    `
    <div class="modal-header">
      <div>
        <h3 class="modal-title">手动添加藏书（旧书 / 线装书 / 无条码）</h3>
        <div class="form-hint">无需 ISBN 即可直接录入，入库后也可随时上传自拍封面</div>
      </div>
      <button type="button" class="btn btn-ghost btn-sm" data-modal-close>&times;</button>
    </div>
    <div class="modal-body">
      <form id="manual-add-form">
        <div class="form-grid">
          <div class="form-field is-full">
            <label class="form-label">书名 *</label>
            <input class="input" name="title" required placeholder="例如：世说新语笺疏" autofocus />
          </div>
          <div class="form-field">
            <label class="form-label">作者（多位用逗号分隔）</label>
            <input class="input" name="authors" placeholder="例如：余嘉锡" />
          </div>
          <div class="form-field">
            <label class="form-label">出版社</label>
            <input class="input" name="publisher" placeholder="例如：中华书局" />
          </div>
          <div class="form-field">
            <label class="form-label">ISBN（可选，旧书可留空）</label>
            <input class="input mono" name="isbn" placeholder="可留空" />
          </div>
          <div class="form-field">
            <label class="form-label">出版年份</label>
            <input class="input" name="pub_year" placeholder="例如：1983" />
          </div>
          <div class="form-field">
            <label class="form-label">定价 / 码洋</label>
            <input class="input" name="price" placeholder="例如：68.00" />
          </div>
          <div class="form-field">
            <label class="form-label">分类</label>
            <input class="input" name="category" placeholder="古典文学 / 历史 / 工具书" />
          </div>
          <div class="form-field">
            <label class="form-label">放置书架</label>
            <select class="select" name="shelf_id">${renderShelfOptions(shelves, defaultShelf)}</select>
          </div>
          <div class="form-field">
            <label class="form-label">复本数</label>
            <input class="input mono" type="number" name="copies" min="1" value="1" />
          </div>
          <div class="form-field">
            <label class="form-label">阅读状态</label>
            <select class="select" name="read_status">
              <option value="unread">未读</option>
              <option value="reading">在读</option>
              <option value="read">已读</option>
              <option value="shelved">搁置</option>
            </select>
          </div>
          <div class="form-field is-full">
            <label class="form-label">标签（逗号分隔）</label>
            <input class="input" name="tags" placeholder="旧书, 珍藏" />
          </div>
          <div class="form-field is-full">
            <label class="form-label">备注 / 品相说明</label>
            <textarea class="textarea" name="notes" rows="2" placeholder="例如：一版一印、民国影印本、扉页有藏书章…"></textarea>
          </div>
        </div>
      </form>
    </div>
    <div class="modal-footer">
      <button type="button" class="btn" data-modal-close>取消</button>
      <button type="submit" form="manual-add-form" class="btn btn-primary" id="manual-add-submit">确认入库</button>
    </div>
    `,
    {
      width: '620px',
      onMount(root) {
        const form = root.querySelector('#manual-add-form');
        const btn = root.querySelector('#manual-add-submit');
        form?.querySelector('input[name="title"]')?.focus();

        form?.addEventListener('submit', async (e) => {
          e.preventDefault();
          const fd = new FormData(form);
          const shelfVal = String(fd.get('shelf_id') || '').trim();
          const payload = {
            isbn: String(fd.get('isbn') || '').trim(),
            title: String(fd.get('title') || '').trim(),
            authors: parseListInput(fd.get('authors')),
            publisher: String(fd.get('publisher') || '').trim(),
            pub_year: String(fd.get('pub_year') || '').trim(),
            price: String(fd.get('price') || '').trim(),
            category: String(fd.get('category') || '').trim(),
            shelf_id: shelfVal ? Number(shelfVal) : null,
            copies: Math.max(1, Number(fd.get('copies') || 1)),
            read_status: String(fd.get('read_status') || 'unread'),
            tags: parseListInput(fd.get('tags')),
            notes: String(fd.get('notes') || '').trim(),
            metadata_status: 'manual',
          };
          if (!payload.title) {
            showToast('请填写书名', 'warn');
            return;
          }
          btn.disabled = true;
          btn.textContent = '入库中…';
          try {
            const created = await api.createBook(payload);
            showToast(`《${created.title}》已成功入库`, 'success');
            modal.close();
            ctx.notifyDataChanged('books');
            if (typeof onCreated === 'function') onCreated(created);
          } catch (err) {
            showToast(`添加失败：${err.message}`, 'error');
            btn.disabled = false;
            btn.textContent = '确认入库';
          }
        });
      },
    }
  );
}

export function openCreateLoanModal(ctx, preselectedBook = null, onCreated = null) {
  const defaultDue = new Date(Date.now() + 30 * 86400 * 1000).toISOString().slice(0, 10);

  modal.open(
    `
    <div class="modal-header">
      <h3 class="modal-title">登记图书借出</h3>
      <button type="button" class="btn btn-ghost btn-sm" data-modal-close>&times;</button>
    </div>
    <div class="modal-body">
      <form id="create-loan-form">
        <div class="form-grid">
          <div class="form-field is-full">
            <label class="form-label">借出图书 *</label>
            ${
              preselectedBook
                ? `<div class="card" style="padding:10px 12px;background:var(--bg-surface-alt);box-shadow:none;">
                     <strong>${escapeHtml(preselectedBook.title)}</strong>
                     <span class="text-muted" style="margin-left:8px;font-size:12px;">${escapeHtml(formatPeople(preselectedBook.authors))}</span>
                   </div>
                   <input type="hidden" name="book_id" value="${preselectedBook.id}" />`
                : `<input class="input" id="loan-book-search" placeholder="输入书名、作者或 ISBN 检索在架图书…" autocomplete="off" />
                   <select class="select" name="book_id" id="loan-book-select" required size="5" style="margin-top:6px;height:auto;">
                     <option value="">请搜索并选择一本在架图书…</option>
                   </select>`
            }
          </div>
          <div class="form-field">
            <label class="form-label">借阅人姓名 *</label>
            <input class="input" name="borrower" required placeholder="例如：张三 / 表弟" />
          </div>
          <div class="form-field">
            <label class="form-label">约定归还日期</label>
            <input class="input" type="date" name="due_date" value="${defaultDue}" />
          </div>
          <div class="form-field is-full">
            <label class="form-label">备注</label>
            <input class="input" name="notes" placeholder="例如：附书签一枚" />
          </div>
        </div>
      </form>
    </div>
    <div class="modal-footer">
      <button type="button" class="btn" data-modal-close>取消</button>
      <button type="submit" form="create-loan-form" class="btn btn-primary" id="loan-submit-btn">确认借出</button>
    </div>
    `,
    {
      width: '520px',
      onMount(root) {
        const searchInput = root.querySelector('#loan-book-search');
        const selectEl = root.querySelector('#loan-book-select');

        const loadCandidates = async (q = '') => {
          if (!selectEl) return;
          try {
            const res = await api.listBooks({ q, loan_status: 'available', page_size: 30 });
            if (!res.items.length) {
              selectEl.innerHTML = `<option value="">未找到可借的在架图书</option>`;
              return;
            }
            selectEl.innerHTML = res.items
              .map(
                (b) =>
                  `<option value="${b.id}">${escapeHtml(b.title)} — ${escapeHtml(formatPeople(b.authors) || '佚名')} (在架 ${Math.max(1, (b.copies || 1) - (b.loaned_count || 0))} 册)</option>`
              )
              .join('');
            selectEl.selectedIndex = 0;
          } catch {
            selectEl.innerHTML = `<option value="">加载列表失败</option>`;
          }
        };

        if (searchInput) {
          loadCandidates('');
          let t = null;
          searchInput.addEventListener('input', () => {
            if (t) clearTimeout(t);
            t = setTimeout(() => loadCandidates(searchInput.value.trim()), 200);
          });
        }

        const form = root.querySelector('#create-loan-form');
        const btn = root.querySelector('#loan-submit-btn');
        form?.addEventListener('submit', async (e) => {
          e.preventDefault();
          const fd = new FormData(form);
          const bookId = Number(fd.get('book_id'));
          const borrower = String(fd.get('borrower') || '').trim();
          if (!bookId) {
            showToast('请先选择一本在架图书', 'warn');
            return;
          }
          if (!borrower) {
            showToast('请填写借阅人姓名', 'warn');
            return;
          }
          btn.disabled = true;
          btn.textContent = '提交中…';
          try {
            const loan = await api.createLoan({
              book_id: bookId,
              borrower,
              due_date: String(fd.get('due_date') || '').trim(),
              notes: String(fd.get('notes') || '').trim(),
            });
            showToast(`已登记借出给 ${borrower}`, 'success');
            modal.close();
            ctx.notifyDataChanged('loans');
            if (typeof onCreated === 'function') onCreated(loan);
          } catch (err) {
            showToast(`借出登记失败：${err.message}`, 'error');
            btn.disabled = false;
            btn.textContent = '确认借出';
          }
        });
      },
    }
  );
}
