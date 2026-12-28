/**
 * 数据与维护 (Settings & HDD Maintenance View — Pure Books Edition)
 */

import { api } from '../api.js?v=1';
import { escapeHtml, formatBytes, formatShelfLabel, showToast } from './utils.js?v=1';

export function createSettingsView(ctx) {
  let container = null;
  let mounted = false;
  let settings = {};
  let maint = null;
  let importReport = null;

  async function loadAndRender() {
    if (!mounted || !container) return;
    try {
      const [st, mt] = await Promise.all([api.getSettings(), api.getMaintenanceStatus()]);
      settings = st || {};
      maint = mt || null;
      render();
    } catch (err) {
      showToast(`读取设置与存储状态失败：${err.message}`, 'error');
    }
  }

  function render() {
    if (!container) return;
    const shelves = ctx.getShelves();
    const shelfOpts = [
      `<option value="">不预设默认书架</option>`,
      ...shelves.map(
        (s) =>
          `<option value="${s.id}" ${String(settings.default_shelf_id ?? '') === String(s.id) ? 'selected' : ''}>${escapeHtml(formatShelfLabel(s))}</option>`
      ),
    ].join('');

    const cacheMb = maint?.cache_size < 0 ? `${Math.round(Math.abs(maint.cache_size) / 1024)} MB` : String(maint?.cache_size || '默认');
    const totalReq = (maint?.cover_cache_hits || 0) + (maint?.cover_cache_misses || 0);
    const hitRate = totalReq > 0 ? `${Math.round((maint.cover_cache_hits / totalReq) * 100)}%` : '—';
    const isWal = String(maint?.journal_mode || '').toLowerCase() === 'wal';

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">数据与维护</h1>
          <p class="page-subtitle">联网数据源设置、Excel/CSV 导入导出，以及面向机械硬盘的 SQLite 健康优化与备份</p>
        </div>
      </div>

      <div class="settings-grid">
        <section class="card">
          <div class="card-header">
            <h3 class="card-title">书库与联网检索设置</h3>
            <span class="badge ${settings.offline_mode ? 'badge-amber' : 'badge-jade'}">
              ${settings.offline_mode ? '离线模式' : '在线模式'}
            </span>
          </div>
          <div class="card-body">
            <form id="settings-form" style="display:flex;flex-direction:column;gap:14px;">
              <div class="form-field">
                <label class="toggle-switch">
                  <input type="checkbox" name="offline_mode" ${settings.offline_mode ? 'checked' : ''} />
                  <span><strong>手动离线模式</strong>（开启后扫码零外网请求，直接存 ISBN 等待后续一键补全）</span>
                </label>
              </div>

              <div class="form-field">
                <label class="toggle-switch">
                  <input type="checkbox" name="auto_enrich_on_scan" ${settings.auto_enrich_on_scan !== false ? 'checked' : ''} />
                  <span>在线扫码时自动联网抓取中文书目资料与封面</span>
                </label>
              </div>

              <div class="form-grid">
                <div class="form-field">
                  <label class="form-label">书阁名称</label>
                  <input class="input" name="library_name" value="${escapeHtml(settings.library_name || '家藏书阁')}" />
                </div>
                <div class="form-field">
                  <label class="form-label">默认入库书架</label>
                  <select class="select" name="default_shelf_id">${shelfOpts}</select>
                </div>
              </div>

              <div class="form-field">
                <label class="form-label">自定义 ISBN 书目 API 地址（可选）</label>
                <input
                  class="input mono"
                  name="custom_api_url"
                  value="${escapeHtml(settings.custom_api_url || '')}"
                  placeholder="例如：https://api.example.com/isbn/{isbn}?key={key}"
                />
                <div class="form-hint">支持 <code>{isbn}</code> 与 <code>{key}</code> 占位符，留空则优先使用内置中文书目源</div>
              </div>

              <div class="form-field">
                <label class="form-label">自定义 API Key（可选）</label>
                <input
                  class="input mono"
                  type="password"
                  name="custom_api_key"
                  value="${escapeHtml(settings.custom_api_key || '')}"
                  placeholder="留空则不使用"
                />
              </div>

              <div class="action-row" style="justify-content:flex-end;">
                <button type="submit" class="btn btn-primary" id="settings-save-btn">保存设置</button>
              </div>
            </form>
          </div>
        </section>

        <section class="card">
          <div class="card-header">
            <h3 class="card-title">机械硬盘 (HDD) 存储健康</h3>
            <span class="badge ${isWal ? 'badge-jade' : 'badge-amber'}">
              ${isWal ? 'WAL 顺序写已启用' : escapeHtml(maint?.journal_mode || '未知')}
            </span>
          </div>
          <div class="card-body">
            ${
              maint
                ? `
              <div class="hdd-metric-grid">
                <div class="hdd-metric">
                  <div class="hdd-metric-label">主数据库 (library.db)</div>
                  <div class="hdd-metric-val">${formatBytes(maint.library_db_bytes)}</div>
                  <div class="form-hint">WAL: ${formatBytes(maint.library_wal_bytes)}</div>
                </div>
                <div class="hdd-metric">
                  <div class="hdd-metric-label">封面单库 (covers.db)</div>
                  <div class="hdd-metric-val">${formatBytes(maint.covers_db_bytes)}</div>
                  <div class="form-hint">共 ${maint.covers_count || 0} 张 WebP</div>
                </div>
                <div class="hdd-metric">
                  <div class="hdd-metric-label">内存索引缓存</div>
                  <div class="hdd-metric-val text-jade">${cacheMb}</div>
                  <div class="form-hint">temp_store=${maint.temp_store === 2 ? 'MEMORY' : maint.temp_store}</div>
                </div>
                <div class="hdd-metric">
                  <div class="hdd-metric-label">封面内存 LRU 缓存</div>
                  <div class="hdd-metric-val">${formatBytes(maint.cover_cache_bytes)}</div>
                  <div class="form-hint">${maint.cover_cache_entries || 0} 项 · 命中率 ${hitRate}</div>
                </div>
              </div>
              <div class="form-hint" style="margin-bottom:14px;">
                数据目录：<span class="mono">${escapeHtml(maint.data_dir || './data')}</span> · 总占用 <strong>${formatBytes(maint.total_bytes)}</strong> · 零散封面文件数：<strong>0</strong>（全部聚合在单库内避免磁头频繁寻道）
              </div>
            `
                : `<p class="text-muted">正在检测数据库状态…</p>`
            }

            <div style="display:flex;flex-direction:column;gap:12px;">
              <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:12px;border-radius:var(--radius-md);background:var(--bg-surface-alt);">
                <label class="toggle-switch">
                  <input type="checkbox" id="opt-vacuum-check" />
                  <span>同时执行深度压缩整理 (VACUUM)</span>
                </label>
                <button type="button" class="btn btn-soft-jade" id="btn-hdd-optimize">优化与压缩数据库</button>
              </div>

              <div class="action-row">
                <a class="btn btn-primary" href="${api.getBackupUrl()}" download>下载全量备份 (.zip)</a>
                <label class="btn" style="cursor:pointer;">
                  从备份恢复 (.zip)
                  <input type="file" id="input-restore-zip" accept=".zip" class="is-hidden" />
                </label>
                <button type="button" class="btn btn-ghost btn-sm" id="btn-refresh-maint">刷新状态</button>
              </div>
              <div class="form-hint">备份采用 SQLite Online Backup API，热备份安全一致，整夹拷贝至任意移动硬盘即插即用。</div>
            </div>
          </div>
        </section>

        <section class="card">
          <div class="card-header"><h3 class="card-title">导出藏书清单</h3></div>
          <div class="card-body" style="display:flex;flex-direction:column;gap:12px;">
            <p class="text-secondary" style="margin:0;font-size:13px;">
              随时将全部藏书导出为标准格式留档或在 Excel 中查阅统计，不锁定任何专有格式。
            </p>
            <div class="action-row">
              <a class="btn btn-jade" href="${api.getExportUrl('xlsx')}" download>导出 Excel (.xlsx)</a>
              <a class="btn" href="${api.getExportUrl('csv')}" download>导出 CSV (UTF-8 BOM)</a>
              <a class="btn" href="${api.getExportUrl('json')}" download>导出完整 JSON</a>
            </div>
            <div class="form-hint">CSV 已自动附带 UTF-8 BOM 头，Windows Excel 双击打开不会出现中文乱码。</div>
          </div>
        </section>

        <section class="card">
          <div class="card-header"><h3 class="card-title">批量导入藏书 (CSV / Excel / JSON)</h3></div>
          <div class="card-body" style="display:flex;flex-direction:column;gap:12px;">
            <div class="form-field">
              <label class="form-label">遇到重复 ISBN 时的处理方式</label>
              <select class="select" id="import-dup-mode">
                <option value="skip">跳过重复书目（默认，最安全）</option>
                <option value="update">用导入数据更新已有书目字段</option>
                <option value="add_copy">重复书目复本数 +1</option>
              </select>
            </div>

            <label class="file-drop-zone" id="import-drop-zone">
              <div style="font-weight:600;margin-bottom:4px;">点击选择文件，或拖拽 .xlsx / .csv / .json 到此处</div>
              <div class="form-hint">单事务批量写入，导入数百本书也仅需毫秒级，保护机械硬盘寿命</div>
              <input type="file" id="import-file-input" accept=".xlsx,.csv,.json" class="is-hidden" />
            </label>

            <div id="import-report-slot">${renderImportReport()}</div>
          </div>
        </section>
      </div>
    `;

    bindEvents();
  }

  function renderImportReport() {
    if (!importReport) return '';
    const errs = importReport.errors || [];
    return `
      <div class="card" style="background:var(--bg-surface-alt);box-shadow:none;">
        <div class="card-body" style="padding:12px 14px;font-size:13px;">
          <div style="font-weight:600;margin-bottom:4px;">最近导入结果</div>
          <div>新增 <strong>${importReport.imported || 0}</strong> 本 · 更新 <strong>${importReport.updated || 0}</strong> 本 · 跳过 <strong>${importReport.skipped || 0}</strong> 本${errs.length ? ` · 异常 <strong class="text-danger">${errs.length}</strong> 条` : ''}</div>
          ${
            errs.length
              ? `<ul style="margin:8px 0 0;padding-left:18px;font-size:12px;color:var(--danger);max-height:110px;overflow:auto;">
                   ${errs.slice(0, 15).map((e) => `<li>第 ${e.row} 行：${escapeHtml(e.reason)}</li>`).join('')}
                 </ul>`
              : ''
          }
        </div>
      </div>
    `;
  }

  async function runImport(file) {
    if (!file) return;
    const mode = container?.querySelector('#import-dup-mode')?.value || 'skip';
    showToast(`正在导入 ${file.name}…`, 'info', 2000);
    try {
      importReport = await api.importFile(file, mode);
      showToast(
        `导入完成：新增 ${importReport.imported || 0} 本，更新 ${importReport.updated || 0} 本，跳过 ${importReport.skipped || 0} 本`,
        'success',
        4200
      );
      const slot = container?.querySelector('#import-report-slot');
      if (slot) slot.innerHTML = renderImportReport();
      ctx.notifyDataChanged('books');
      loadAndRender();
    } catch (err) {
      showToast(`导入失败：${err.message}`, 'error');
    }
  }

  function bindEvents() {
    const form = container.querySelector('#settings-form');
    const saveBtn = container.querySelector('#settings-save-btn');
    form?.addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = new FormData(form);
      const defaultShelf = String(fd.get('default_shelf_id') || '').trim();
      const payload = {
        offline_mode: form.querySelector('input[name="offline_mode"]').checked,
        auto_enrich_on_scan: form.querySelector('input[name="auto_enrich_on_scan"]').checked,
        library_name: String(fd.get('library_name') || '家藏书阁').trim() || '家藏书阁',
        default_shelf_id: defaultShelf ? Number(defaultShelf) : null,
        custom_api_url: String(fd.get('custom_api_url') || '').trim(),
        custom_api_key: String(fd.get('custom_api_key') || '').trim(),
      };
      saveBtn.disabled = true;
      try {
        settings = await api.updateSettings(payload);
        showToast('系统设置已保存', 'success');
        ctx.notifyDataChanged('settings');
        render();
      } catch (err) {
        showToast(`保存失败：${err.message}`, 'error');
        saveBtn.disabled = false;
      }
    });

    const optBtn = container.querySelector('#btn-hdd-optimize');
    optBtn?.addEventListener('click', async () => {
      const vacuum = Boolean(container.querySelector('#opt-vacuum-check')?.checked);
      optBtn.disabled = true;
      optBtn.textContent = vacuum ? '正在压缩整理…' : '正在优化…';
      try {
        const res = await api.optimizeDatabase({ vacuum });
        const saved = Number(res.saved_bytes || 0);
        showToast(
          `数据库优化完成（优化前 ${formatBytes(res.before_bytes)} → 优化后 ${formatBytes(res.after_bytes)}${saved > 0 ? `，释放 ${formatBytes(saved)}` : ''}）`,
          'success',
          4200
        );
        loadAndRender();
      } catch (err) {
        showToast(`优化失败：${err.message}`, 'error');
        optBtn.disabled = false;
        optBtn.textContent = '优化与压缩数据库';
      }
    });

    container.querySelector('#btn-refresh-maint')?.addEventListener('click', loadAndRender);

    const restoreInput = container.querySelector('#input-restore-zip');
    restoreInput?.addEventListener('change', async () => {
      const file = restoreInput.files?.[0];
      restoreInput.value = '';
      if (!file) return;
      const ok = window.confirm(
        `确定使用备份包「${file.name}」覆盖恢复当前书库吗？\n建议先下载一份当前全量备份。`
      );
      if (!ok) return;
      showToast('正在校验并恢复备份包…', 'info', 2500);
      try {
        const res = await api.restoreBackup(file);
        showToast(
          `备份恢复成功！已载入 ${res.books_count || 0} 种图书与 ${res.covers_count || 0} 张封面`,
          'success',
          4600
        );
        ctx.notifyDataChanged('all');
        loadAndRender();
      } catch (err) {
        showToast(`恢复失败：${err.message}`, 'error');
      }
    });

    const importInput = container.querySelector('#import-file-input');
    const dropZone = container.querySelector('#import-drop-zone');

    importInput?.addEventListener('change', () => {
      const file = importInput.files?.[0];
      importInput.value = '';
      if (file) runImport(file);
    });

    dropZone?.addEventListener('dragover', (e) => {
      e.preventDefault();
      dropZone.classList.add('is-dragover');
    });
    dropZone?.addEventListener('dragleave', () => dropZone.classList.remove('is-dragover'));
    dropZone?.addEventListener('drop', (e) => {
      e.preventDefault();
      dropZone.classList.remove('is-dragover');
      const file = e.dataTransfer?.files?.[0];
      if (file) runImport(file);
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
