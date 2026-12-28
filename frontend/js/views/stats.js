/**
 * 藏书统计 (Stats View — Pure Books Edition)
 * Pure local inline SVG charts — ZERO external CDN chart libraries!
 */

import { api } from '../api.js?v=1';
import { openBookDetailDrawer } from './book-detail.js?v=1';
import { escapeHtml, formatCurrency, renderCoverMarkup, showToast } from './utils.js?v=1';

function renderHorizontalBarSvg(
  items,
  { valueKey = 'count', labelKey = 'name', barColor = 'var(--accent)', clickableAttr = '', attrKey = 'shelf_id' } = {}
) {
  if (!items || !items.length) {
    return `<div class="empty-state" style="padding:28px 12px;"><p>暂无统计数据</p></div>`;
  }

  const rows = items.slice(0, 10);
  const maxVal = Math.max(1, ...rows.map((r) => Number(r[valueKey] || 0)));
  const rowH = 30;
  const padTop = 8;
  const labelW = 136;
  const valW = 48;
  const chartW = 520;
  const barMaxW = chartW - labelW - valW - 14;
  const height = padTop + rows.length * rowH + 6;

  const bars = rows
    .map((r, i) => {
      const val = Number(r[valueKey] || 0);
      const y = padTop + i * rowH;
      const w = Math.max(4, Math.round((val / maxVal) * barMaxW));
      const rawLabel = String(r[labelKey] || '未分类');
      const shortLabel = rawLabel.length > 10 ? rawLabel.slice(0, 9) + '…' : rawLabel;
      const attrVal = r[attrKey];
      const clickPart =
        clickableAttr && attrVal !== undefined
          ? `${clickableAttr}="${escapeHtml(attrVal ?? 0)}" style="cursor:pointer;"`
          : '';

      return `
        <g class="svg-bar-row" ${clickPart}>
          <title>${escapeHtml(rawLabel)}：${val}</title>
          <text x="${labelW - 10}" y="${y + 17}" text-anchor="end" fill="var(--text-secondary)" font-size="12.5">${escapeHtml(shortLabel)}</text>
          <rect x="${labelW}" y="${y + 5}" width="${barMaxW}" height="16" rx="4" fill="var(--bg-surface-alt)" />
          <rect x="${labelW}" y="${y + 5}" width="${w}" height="16" rx="4" fill="${barColor}" opacity="0.88" />
          <text x="${labelW + barMaxW + 8}" y="${y + 17}" text-anchor="start" fill="var(--text-primary)" font-size="12.5" font-family="var(--font-mono)" font-weight="600">${val}</text>
        </g>
      `;
    })
    .join('');

  return `
    <div class="svg-chart-wrap">
      <svg viewBox="0 0 ${chartW} ${height}" role="img" aria-label="横向柱状统计图">
        ${bars}
      </svg>
    </div>
  `;
}

function renderReadDonutSvg(readCounts = {}) {
  const segments = [
    { label: '已读', val: Number(readCounts.read || 0), color: 'var(--jade)' },
    { label: '在读', val: Number(readCounts.reading || 0), color: 'var(--amber)' },
    { label: '未读', val: Number(readCounts.unread || 0), color: 'var(--accent)' },
    { label: '搁置', val: Number(readCounts.shelved || 0), color: 'var(--border-strong)' },
  ];
  const total = segments.reduce((acc, s) => acc + s.val, 0);
  const readPct = total > 0 ? Math.round((segments[0].val / total) * 100) : 0;
  const r = 60;
  const c = 2 * Math.PI * r;
  let offset = 0;

  const circles =
    total === 0
      ? `<circle cx="80" cy="80" r="${r}" fill="none" stroke="var(--bg-surface-alt)" stroke-width="20" />`
      : segments
          .filter((s) => s.val > 0)
          .map((s) => {
            const len = (s.val / total) * c;
            const dash = `${len} ${Math.max(0, c - len)}`;
            const el = `<circle cx="80" cy="80" r="${r}" fill="none" stroke="${s.color}" stroke-width="20" stroke-dasharray="${dash}" stroke-dashoffset="${-offset}" transform="rotate(-90 80 80)"><title>${escapeHtml(s.label)}：${s.val}</title></circle>`;
            offset += len;
            return el;
          })
          .join('');

  const legend = segments
    .map((s) => {
      const pct = total > 0 ? Math.round((s.val / total) * 100) : 0;
      return `
        <div class="legend-row">
          <div class="legend-left">
            <span class="legend-swatch" style="background:${s.color};"></span>
            <span>${escapeHtml(s.label)}</span>
          </div>
          <div class="mono" style="font-weight:600;">${s.val} <span class="text-muted" style="font-weight:400;">(${pct}%)</span></div>
        </div>
      `;
    })
    .join('');

  return `
    <div class="donut-layout">
      <svg width="160" height="160" viewBox="0 0 160 160" role="img" aria-label="阅读进度占比">
        ${circles}
        <text x="80" y="75" text-anchor="middle" fill="var(--text-primary)" font-family="var(--font-mono)" font-size="22" font-weight="700">${readPct}%</text>
        <text x="80" y="96" text-anchor="middle" fill="var(--text-muted)" font-size="12">已读比例</text>
      </svg>
      <div class="donut-legend">${legend}</div>
    </div>
  `;
}

function renderYearBarSvg(byYear = []) {
  if (!byYear || !byYear.length) {
    return `<div class="empty-state" style="padding:28px 12px;"><p>暂无出版年份分布</p></div>`;
  }
  const rows = byYear.slice(-12);
  const maxVal = Math.max(1, ...rows.map((r) => Number(r.count || 0)));
  const chartW = 520;
  const chartH = 190;
  const padB = 28;
  const padT = 22;
  const usableH = chartH - padB - padT;
  const colW = Math.floor((chartW - 24) / rows.length);
  const barW = Math.min(28, Math.max(12, colW - 10));

  const bars = rows
    .map((r, i) => {
      const val = Number(r.count || 0);
      const h = Math.max(4, Math.round((val / maxVal) * usableH));
      const x = 12 + i * colW + Math.floor((colW - barW) / 2);
      const y = padT + (usableH - h);
      return `
        <g>
          <title>${escapeHtml(r.year)} 年：${val} 种</title>
          <rect x="${x}" y="${y}" width="${barW}" height="${h}" rx="4" fill="var(--jade)" opacity="0.86" />
          <text x="${x + barW / 2}" y="${y - 5}" text-anchor="middle" fill="var(--text-secondary)" font-size="11" font-family="var(--font-mono)">${val}</text>
          <text x="${x + barW / 2}" y="${chartH - 8}" text-anchor="middle" fill="var(--text-muted)" font-size="11" font-family="var(--font-mono)">${escapeHtml(String(r.year).slice(-4))}</text>
        </g>
      `;
    })
    .join('');

  return `
    <div class="svg-chart-wrap">
      <svg viewBox="0 0 ${chartW} ${chartH}" role="img" aria-label="出版年份分布">
        <line x1="10" y1="${chartH - padB}" x2="${chartW - 10}" y2="${chartH - padB}" stroke="var(--border-subtle)" stroke-width="1" />
        ${bars}
      </svg>
    </div>
  `;
}

export function createStatsView(ctx) {
  let container = null;
  let mounted = false;

  async function loadAndRender() {
    if (!mounted || !container) return;
    try {
      const s = await api.getStats();
      render(s);
    } catch (err) {
      showToast(`加载藏书统计失败：${err.message}`, 'error');
    }
  }

  function render(s) {
    if (!container) return;
    const pending = s.metadata_counts?.pending || 0;
    const readCount = s.read_counts?.read || 0;
    const recentBooks = s.recent_books || [];

    container.innerHTML = `
      <div class="page-header">
        <div>
          <h1 class="page-title">藏书统计</h1>
          <p class="page-subtitle">一目了然掌握藏书规模、码洋价值、书架密度与阅读进度</p>
        </div>
        <div class="page-actions">
          <button type="button" class="btn btn-sm" id="stats-btn-refresh">刷新数据</button>
        </div>
      </div>

      <section class="kpi-grid">
        <div class="kpi-card">
          <div class="kpi-label">藏书总种数</div>
          <div class="kpi-value">${s.total_books || 0}</div>
          <div class="kpi-sub">总册数 ${s.total_copies || 0} 册 · 封面 ${s.covers_count || 0} 张</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">藏书码洋总价</div>
          <div class="kpi-value text-accent">${formatCurrency(s.total_value || 0)}</div>
          <div class="kpi-sub">已记录实付 ${formatCurrency(s.total_purchase_value || 0)}</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">综合已读率</div>
          <div class="kpi-value text-jade">${Number(s.read_rate || 0).toFixed(1)}%</div>
          <div class="kpi-sub">已读 ${readCount} 种 · 在读 ${s.read_counts?.reading || 0} 种</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">外借与待补全</div>
          <div class="kpi-value ${pending > 0 ? 'text-amber' : ''}">${pending} <span style="font-size:13px;font-weight:500;" class="text-muted">待补全</span></div>
          <div class="kpi-sub">借出 ${s.active_loans || 0} 本${s.overdue_loans ? `（逾期 ${s.overdue_loans}）` : ''}</div>
        </div>
      </section>

      <section class="charts-grid">
        <div class="card">
          <div class="card-header"><h3 class="card-title">阅读进度分布</h3></div>
          <div class="card-body">${renderReadDonutSvg(s.read_counts)}</div>
        </div>

        <div class="card">
          <div class="card-header">
            <h3 class="card-title">书柜藏书分布</h3>
            <span class="form-hint">点击柱条可跳转书架</span>
          </div>
          <div class="card-body">
            ${renderHorizontalBarSvg(s.by_shelf, { valueKey: 'book_count', labelKey: 'name', barColor: 'var(--jade)', clickableAttr: 'data-jump-shelf', attrKey: 'shelf_id' })}
          </div>
        </div>

        <div class="card">
          <div class="card-header"><h3 class="card-title">常见出版社 TOP 10</h3></div>
          <div class="card-body">
            ${renderHorizontalBarSvg(s.top_publishers, { valueKey: 'count', labelKey: 'name', barColor: 'var(--accent)' })}
          </div>
        </div>

        <div class="card">
          <div class="card-header"><h3 class="card-title">常见作者 TOP 10</h3></div>
          <div class="card-body">
            ${renderHorizontalBarSvg(s.top_authors, { valueKey: 'count', labelKey: 'name', barColor: '#6D5A82' })}
          </div>
        </div>

        <div class="card">
          <div class="card-header"><h3 class="card-title">藏书分类分布</h3></div>
          <div class="card-body">
            ${renderHorizontalBarSvg(s.by_category, { valueKey: 'count', labelKey: 'name', barColor: 'var(--amber)' })}
          </div>
        </div>

        <div class="card">
          <div class="card-header"><h3 class="card-title">出版年份分布</h3></div>
          <div class="card-body">
            ${renderYearBarSvg(s.by_year)}
          </div>
        </div>
      </section>

      ${
        recentBooks.length
          ? `
        <section style="margin-top:22px;">
          <h2 style="margin:0 0 12px;font-family:var(--font-serif);font-size:17px;">最近新入藏书</h2>
          <div class="book-grid" style="grid-template-columns:repeat(auto-fill, minmax(150px, 1fr));">
            ${recentBooks
              .map(
                (b) => `
              <article class="book-card" data-recent-book="${b.id}">
                <div class="book-cover-wrap">${renderCoverMarkup(b, 'thumb')}</div>
                <div class="book-card-body">
                  <div class="book-card-title">${escapeHtml(b.title || b.isbn)}</div>
                </div>
              </article>
            `
              )
              .join('')}
          </div>
        </section>
      `
          : ''
      }
    `;

    container.querySelector('#stats-btn-refresh')?.addEventListener('click', loadAndRender);

    container.querySelectorAll('[data-jump-shelf]').forEach((el) => {
      el.addEventListener('click', () => {
        const sid = Number(el.getAttribute('data-jump-shelf'));
        ctx.navigate('library', { shelf_id: Number.isNaN(sid) ? 0 : sid });
      });
    });

    container.querySelectorAll('[data-recent-book]').forEach((card) => {
      card.addEventListener('click', () => {
        openBookDetailDrawer(card.getAttribute('data-recent-book'), ctx);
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
