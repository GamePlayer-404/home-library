/**
 * 书柜位置 (Shelves View)
 * Organize rooms, bookcases, and layers; display book/copy counts; jump straight to shelf books.
 */

import { api } from '../api.js?v=1';
import { escapeHtml, formatShelfLabel, modal, showToast } from './utils.js?v=1';

export function createShelvesView(ctx) {
  let container = null;
  let mounted = false;
  let shelves = [];
  let unassignedCount = 0;

  async function loadAndRender() {
    if (!mounted || !container) return;
    try {
      const res = await api.listShelves();
      shelves = res.items || [];
      unassignedCount = Number(res.unassigned_count || 0);
      render();
    } catch (err) {
      showToast(`加载书柜列表失败：${err.message}`, 'error');
    }
  }

  function openShelfModal(editing = null) {
    const isEdit = Boolean(editing);
    modal.open(
      `
      <div class="modal-header">
        <h3 class="modal-title">${isEdit ? '编辑书柜 / 书层' : '新建书柜 / 书层'}</h3>
        <button type="button" class="btn btn-ghost btn-sm" data-modal-close>&times;</button>
      </div>
      <div class="modal-body">
        <form id="shelf-form">
          <div class="form-grid">
            <div class="form-field is-full">
              <label class="form-label">显示名称 *</label>
              <input class="input" name="name" required value="${escapeHtml(editing?.name || '')}" placeholder="例如：书房主柜 · 第3层" />
            </div>
            <div class="form-field">
              <label class="form-label">房间 / 区域</label>
              <input class="input" name="room" value="${escapeHtml(editing?.room || '')}" placeholder="例如：书房 / 客厅 / 卧室" />
            </div>
            <div class="form-field">
              <label class="form-label">书柜名称</label>
              <input class="input" name="bookcase" value="${escapeHtml(editing?.bookcase || '')}" placeholder="例如：胡桃木大书柜" />
            </div>
            <div class="form-field">
              <label class="form-label">层号 / 格位</label>
              <input class="input" name="layer" value="${escapeHtml(editing?.layer || '')}" placeholder="例如：第3层" />
            </div>
            <div class="form-field">
              <label class="form-label">排序权重（越小越靠前）</label>
              <input class="input mono" type="number" name="sort_order" value="${editing?.sort_order ?? (shelves.length + 1)}" />
            </div>
            <div class="form-field is-full">
              <label class="form-label">备注说明</label>
              <input class="input" name="notes" value="${escapeHtml(editing?.notes || '')}" placeholder="例如：主要放中国古典文学与史书" />
            </div>
          </div>
        </form>
      </div>
      <div class="modal-footer">
        <button type="button" class="btn" data-modal-close>取消</button>
        <button type="submit" form="shelf-form" class="btn btn-primary" id="shelf-save-btn">${isEdit ? '保存修改' : '创建位置'}</button>
      </div>
      `,
      {
        width: '520px',
        onMount(root) {
          const form = root.querySelector('#shelf-form');
          const btn = root.querySelector('#shelf-save-btn');
          const nameInput = form?.querySelector('input[name="name"]');
          const roomInput = form?.querySelector('input[name="room"]');
          const caseInput = form?.querySelector('input[name="bookcase"]');
          const layerInput = form?.querySelector('input[name="layer"]');

          // Auto-compose name gently when creating if user hasn't edited name manually
          let manualName = isEdit;
          nameInput?.addEventListener('input', () => {
            manualName = Boolean(nameInput.value.trim());
          });
          const autoFillName = () => {
            if (manualName) return;
            const parts = [caseInput.value.trim() || roomInput.value.trim(), layerInput.value.trim()].filter(Boolean);
            if (parts.length) nameInput.value = parts.join(' · ');
          };
          roomInput?.addEventListener('input', autoFillName);
          caseInput?.addEventListener('input', autoFillName);
          layerInput?.addEventListener('input', autoFillName);

          form?.addEventListener('submit', async (e) => {
            e.preventDefault();
            const fd = new FormData(form);
            const payload = {
              name: String(fd.get('name') || '').trim(),
              room: String(fd.get('room') || '').trim(),
              bookcase: String(fd.get('bookcase') || '').trim(),
              layer: String(fd.get('layer') || '').trim(),
              sort_order: Number(fd.get('sort_order') || 0),
              notes: String(fd.get('notes') || '').trim(),
            };
            if (!payload.name) {
              showToast('请填写书柜位置名称', 'warn');
              return;
            }
            btn.disabled = true;
            try {
              if (isEdit) {
                await api.updateShelf(editing.id, payload);
                showToast('书柜位置已更新', 'success');
              } else {
                await api.createShelf(payload);
                showToast(`已新建位置「${payload.name}」`, 'success');
              }
              modal.close();
              ctx.notifyDataChanged('shelves');
              loadAndRender();
            } catch (err) {
              showToast(`保存失败：${err.message}`, 'error');
              btn.disabled = false;
            }
          });
        },
      }
    );
  }

  function confirmDeleteShelf(shelf) {
    modal.open(
      `
      <div class="modal-header">
        <h3 class="modal-title">删除书柜位置</h3>
        <button type="button" class="btn btn-ghost btn-sm" data-modal-close>&times;</button>
      </div>
      <div class="modal-body">
        <p style="margin:0 0 10px;">确定要删除书柜位置 <strong>${escapeHtml(formatShelfLabel(shelf))}</strong> 吗？</p>
        <p class="form-hint" style="margin:0;">该位置下现有的 <strong>${shelf.book_count || 0}</strong> 种藏书不会被删除，它们会自动归入「未分配书架」。</p>
      </div>
      <div class="modal-footer">
        <button type="button" class="btn" data-modal-close>取消</button>
        <button type="button" class="btn btn-danger" id="shelf-confirm-del">确认删除</button>
      </div>
      `,
      {
        width: '440px',
        onMount(root) {
          const btn = root.querySelector('#shelf-confirm-del');
          btn?.addEventListener('click', async () => {
            btn.disabled = true;
            try {
              await api.deleteShelf(shelf.id);
              showToast(`已删除「${formatShelfLabel(shelf)}」`, 'info');
              modal.close();
              ctx.notifyDataChanged('shelves');
              loadAndRender();
            } catch (err) {
              showToast(`删除失败：${err.message}`, 'error');
              btn.disabled = false;
            }
          });
        },
      }
    );
  }

  function render() {
    if (!container) return;

    // Group shelves by room
    const roomGroups = new Map();
    for (const s of shelves) {
      const room = (s.room || '').trim() || '未分组房间';
      if (!roomGroups.has(room)) roomGroups.set(room, []);
      roomGroups.get(room).push(s);
    }

    const groupsHtml = Array.from(roomGroups.entries())
      .map(([roomName, list]) => {
        const cards = list
          .map((s) => {
            const pathParts = [s.bookcase, s.layer].filter(Boolean).join(' · ');
            return `
              <article class="shelf-card">
                <div class="shelf-card-top">
                  <div style="min-width:0;">
                    <div class="shelf-card-name" data-open-shelf="${s.id}">${escapeHtml(formatShelfLabel(s))}</div>
                    <div class="shelf-card-path">${escapeHtml(pathParts || '自定义位置')}</div>
                  </div>
                  <div class="shelf-count-pill" title="共 ${s.copy_count || s.book_count || 0} 册">${s.book_count || 0} 种</div>
                </div>
                ${s.notes ? `<div class="form-hint">${escapeHtml(s.notes)}</div>` : ''}
                <div class="shelf-card-foot">
                  <button type="button" class="btn btn-sm btn-soft-jade" data-open-shelf="${s.id}">查看藏书 (${s.copy_count || s.book_count || 0}册)</button>
                  <div class="action-row" style="gap:4px;">
                    <button type="button" class="btn btn-sm btn-ghost" data-edit-shelf="${s.id}">编辑</button>
                    <button type="button" class="btn btn-sm btn-ghost text-danger" data-del-shelf="${s.id}">删除</button>
                  </div>
                </div>
              </article>
            `;
          })
          .join('');

        return `
          <section class="room-section">
            <h2 class="room-heading">${escapeHtml(roomName)} <span class="badge badge-neutral">${list.length} 格</span></h2>
            <div class="shelves-grid">${cards}</div>
          </section>
        `;
      })
      .join('');

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">书柜位置</h1>
          <p class="page-subtitle">按房间、书柜与层格规划藏书空间，点击任意书架即可直达对应藏书</p>
        </div>
        <div class="page-actions">
          <button type="button" class="btn btn-primary" id="btn-add-shelf">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>
            新建书柜 / 书层
          </button>
        </div>
      </div>

      ${groupsHtml || `<div class="card"><div class="empty-state"><h3>还没有书柜位置</h3><p>创建如“书房书柜 · 第1层”的位置，扫码入库时就能一键归位。</p></div></div>`}

      ${
        unassignedCount > 0
          ? `
        <section class="room-section">
          <h2 class="room-heading">待整理区</h2>
          <div class="shelves-grid">
            <article class="shelf-card" style="border-style:dashed;">
              <div class="shelf-card-top">
                <div>
                  <div class="shelf-card-name" data-open-shelf="0">未分配书架的图书</div>
                  <div class="shelf-card-path">尚未指定具体摆放位置</div>
                </div>
                <div class="shelf-count-pill" style="background:var(--amber-soft);color:var(--amber);">${unassignedCount} 种</div>
              </div>
              <div class="shelf-card-foot">
                <button type="button" class="btn btn-sm btn-soft-accent" data-open-shelf="0">前往整理归位</button>
              </div>
            </article>
          </div>
        </section>
      `
          : ''
      }
    `;

    container.querySelector('#btn-add-shelf')?.addEventListener('click', () => openShelfModal(null));

    container.querySelectorAll('[data-open-shelf]').forEach((el) => {
      el.addEventListener('click', () => {
        const id = Number(el.getAttribute('data-open-shelf'));
        ctx.navigate('library', { shelf_id: id });
      });
    });

    container.querySelectorAll('[data-edit-shelf]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const id = Number(btn.getAttribute('data-edit-shelf'));
        const target = shelves.find((s) => s.id === id);
        if (target) openShelfModal(target);
      });
    });

    container.querySelectorAll('[data-del-shelf]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const id = Number(btn.getAttribute('data-del-shelf'));
        const target = shelves.find((s) => s.id === id);
        if (target) confirmDeleteShelf(target);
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
