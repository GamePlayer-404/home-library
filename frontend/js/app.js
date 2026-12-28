/**
 * 家藏书阁 (Home Chinese Book Library) — Main Application Controller
 */

import { api, connectEvents } from './api.js?v=1';
import { soundEngine } from './audio.js';
import { HidScannerListener } from './hid-scanner.js?v=1';
import { handleBookUpdatedInDrawer } from './views/book-detail.js?v=1';
import { createLibraryView } from './views/library.js?v=1';
import { createLoansView } from './views/loans.js?v=1';
import { openPhoneQrModal } from './views/phone-qr.js?v=1';
import { createScanView } from './views/scan.js?v=1';
import { createSettingsView } from './views/settings.js?v=1';
import { createShelvesView } from './views/shelves.js?v=1';
import { createStatsView } from './views/stats.js?v=1';
import { drawer, modal, showToast } from './views/utils.js?v=1';

const THEME_KEY = 'hlib_theme';
const VALID_VIEWS = ['library', 'scan', 'shelves', 'loans', 'stats', 'settings'];

class HomeLibraryApp {
  constructor() {
    this.health = null;
    this.settings = { offline_mode: false, library_name: '家藏书阁', auto_enrich_on_scan: true };
    this.shelves = [];
    this.tags = [];
    this.activeLoansCount = 0;

    this.currentViewName = null;
    this.currentView = null;
    this.sse = null;
    this.hidScanner = null;
    this._refreshDebounce = null;
    this.enrichState = { running: false, progress: null };

    this.ctx = {
      getHealth: () => this.health,
      getSettings: () => this.settings,
      getShelves: () => this.shelves,
      getTags: () => this.tags,
      getEnrichState: () => this.enrichState,
      triggerBatchEnrich: (opts) => this.triggerBatchEnrich(opts),
      navigate: (name, params) => this.navigate(name, params),
      notifyDataChanged: (scope) => this.handleDataChanged(scope),
      toggleOfflineMode: () => this.toggleOfflineMode(),
      syncSoundUi: () => this.syncSoundUi(),
    };

    this.views = {
      library: createLibraryView(this.ctx),
      scan: createScanView(this.ctx),
      shelves: createShelvesView(this.ctx),
      loans: createLoansView(this.ctx),
      stats: createStatsView(this.ctx),
      settings: createSettingsView(this.ctx),
    };
  }

  async init() {
    this.syncThemeUi();
    this.syncSoundUi();
    this.bindGlobalUi();
    this.setupHidScanner();
    this.setupSse();

    await this.loadGlobalMeta();

    const initialHash = (window.location.hash || '').replace(/^#/, '').split('?')[0];
    const startView = VALID_VIEWS.includes(initialHash) ? initialHash : 'library';
    this.navigate(startView);

    window.addEventListener('hashchange', () => {
      const target = (window.location.hash || '').replace(/^#/, '').split('?')[0];
      if (VALID_VIEWS.includes(target) && target !== this.currentViewName) {
        this.navigate(target, {}, { updateHash: false });
      }
    });
  }

  async loadGlobalMeta() {
    const [healthRes, settingsRes, shelvesRes, tagsRes, loansRes] = await Promise.allSettled([
      api.getHealth(),
      api.getSettings(),
      api.listShelves(),
      api.listTags(),
      api.listLoans({ status: 'active' }),
    ]);

    if (healthRes.status === 'fulfilled' && healthRes.value) {
      this.health = healthRes.value;
    }
    if (settingsRes.status === 'fulfilled' && settingsRes.value) {
      this.settings = settingsRes.value;
    }
    if (shelvesRes.status === 'fulfilled' && shelvesRes.value) {
      this.shelves = shelvesRes.value.items || [];
    }
    if (tagsRes.status === 'fulfilled' && tagsRes.value) {
      this.tags = tagsRes.value.items || [];
    }
    if (loansRes.status === 'fulfilled' && loansRes.value) {
      this.activeLoansCount = Number(loansRes.value.active_count ?? (loansRes.value.items || []).length);
    }

    this.updateSidebarUi();
  }

  updateSidebarUi() {
    const booksBadge = document.getElementById('nav-badge-books');
    const pendingBadge = document.getElementById('nav-badge-pending');
    const shelvesBadge = document.getElementById('nav-badge-shelves');
    const loansBadge = document.getElementById('nav-badge-loans');

    if (booksBadge) booksBadge.textContent = String(this.health?.books_count ?? 0);
    if (shelvesBadge) shelvesBadge.textContent = String(this.shelves.length);

    const pending = Number(this.health?.pending_count ?? 0);
    const missingCovers = Number(this.health?.missing_cover_count ?? 0);
    const enrichable = Number(
      this.health?.enrichable_count !== undefined
        ? this.health.enrichable_count
        : Math.max(pending, missingCovers)
    );
    if (pendingBadge) {
      pendingBadge.textContent = String(enrichable);
      pendingBadge.classList.toggle('is-hidden', enrichable <= 0);
      pendingBadge.title = `待补全书目 ${pending} 本 · 缺真实封面 ${missingCovers} 本`;
    }

    if (loansBadge) {
      loansBadge.textContent = String(this.activeLoansCount);
      loansBadge.classList.toggle('is-hidden', this.activeLoansCount <= 0);
    }

    const isOffline = Boolean(this.settings?.offline_mode);
    const dot = document.getElementById('status-network-dot');
    const text = document.getElementById('status-network-text');
    if (dot) {
      dot.classList.toggle('is-online', !isOffline);
      dot.classList.toggle('is-offline', isOffline);
    }
    if (text) {
      text.textContent = isOffline ? '离线模式' : '在线检索';
    }

    const libName = (this.settings?.library_name || '家藏书阁').trim() || '家藏书阁';
    const brandTitle = document.querySelector('.brand-title');
    const mobileBrand = document.querySelector('.mobile-brand-title');
    if (brandTitle) brandTitle.textContent = libName;
    if (mobileBrand) mobileBrand.textContent = libName;
    document.title = `${libName} · 家庭藏书管理`;
  }

  navigate(name, params = {}, { updateHash = true } = {}) {
    if (!VALID_VIEWS.includes(name)) name = 'library';
    const mountPoint = document.getElementById('view-container');
    if (!mountPoint) return;

    if (this.currentView && typeof this.currentView.unmount === 'function') {
      this.currentView.unmount();
    }

    this.currentViewName = name;
    this.currentView = this.views[name];

    document.querySelectorAll('#sidebar-nav .nav-item').forEach((btn) => {
      btn.classList.toggle('is-active', btn.getAttribute('data-nav') === name);
    });

    if (updateHash && window.location.hash !== `#${name}`) {
      try {
        window.history.replaceState(null, '', `#${name}`);
      } catch {
        window.location.hash = name;
      }
    }

    this.closeMobileSidebar();
    this.currentView.mount(mountPoint, params);
  }

  async toggleOfflineMode() {
    const next = !Boolean(this.settings?.offline_mode);
    try {
      this.settings = await api.updateSettings({ offline_mode: next });
      this.updateSidebarUi();
      showToast(
        next
          ? '已切换至【离线扫码模式】— 扫码将零外网请求秒入库'
          : '已切换至【在线自动检索模式】— 扫码自动联网抓封面与书目',
        next ? 'warn' : 'success',
        3200
      );
      if (this.currentViewName === 'settings' || this.currentViewName === 'scan') {
        this.currentView?.refresh?.();
      }
    } catch (err) {
      showToast(`切换模式失败：${err.message}`, 'error');
    }
  }

  async triggerBatchEnrich({ include_missing_covers = true, limit = 100 } = {}) {
    if (this.enrichState.running) return;
    if (this.settings?.offline_mode) {
      showToast('当前处于手动离线模式，请先切换为在线检索后再补全书目与封面', 'warn');
      return;
    }

    const totalHint = Number(
      this.health?.enrichable_count ??
        Math.max(this.health?.pending_count || 0, this.health?.missing_cover_count || 0)
    );
    this.enrichState = {
      running: true,
      progress: {
        total: totalHint,
        processed: 0,
        succeeded: 0,
        covers_fetched: 0,
        failed: 0,
        current_isbn: '',
        current_title: '正在连接书目与封面源…',
        done: false,
      },
    };
    this.views.scan.refresh?.();
    this.views.library.refreshEnrichUi?.();

    try {
      const res = await api.enrichPending({ limit, include_missing_covers });
      this.enrichState = {
        running: false,
        progress: {
          total: res.total,
          processed: res.processed,
          succeeded: res.succeeded,
          covers_fetched: res.covers_fetched || 0,
          failed: res.failed,
          offline: res.offline,
          done: true,
        },
      };
      if (res.offline) {
        showToast('当前网络不可达，请检查联网状态后重试', 'warn');
      } else {
        const coversMsg = res.covers_fetched ? `，成功抓取真实封面 ${res.covers_fetched} 张` : '';
        showToast(
          `补全完成：更新 ${res.succeeded} 本${coversMsg}${res.failed ? `，未命中 ${res.failed} 本` : ''}`,
          res.succeeded > 0 || res.covers_fetched > 0 ? 'success' : 'info',
          4400
        );
      }
      await this.loadGlobalMeta();
      this.views.scan.refresh?.();
      this.views.library.refreshEnrichUi?.();
      if (this.currentViewName === 'library') {
        this.views.library.refresh?.();
      }
    } catch (err) {
      this.enrichState = { running: false, progress: null };
      showToast(`批量补全失败：${err.message}`, 'error');
      this.views.scan.refresh?.();
      this.views.library.refreshEnrichUi?.();
    }
  }

  handleDataChanged(scope = 'all') {
    if (this._refreshDebounce) clearTimeout(this._refreshDebounce);
    this._refreshDebounce = setTimeout(async () => {
      await this.loadGlobalMeta();
      if (scope === 'meta_only') {
        if (this.currentViewName === 'library') {
          this.views.library.refreshEnrichUi?.();
        } else if (this.currentViewName === 'scan') {
          this.views.scan.refresh?.();
        }
        return;
      }
      if (scope === 'all' || scope === 'books' || scope === 'shelves' || scope === 'loans') {
        this.currentView?.refresh?.();
      }
    }, 120);
  }

  setupHidScanner() {
    this.hidScanner = new HidScannerListener({
      isActive: () => !modal.isOpen() && !drawer.isOpen(),
      getDedicatedInput: () => this.views.scan.getDedicatedInput(),
      onScan: (raw) => {
        if (this.currentViewName !== 'scan') {
          this.navigate('scan');
        }
        this.views.scan.handleScan(raw, { source: 'pc_hid' });
      },
    });
    this.hidScanner.attach();
  }

  setupSse() {
    const indicator = document.getElementById('sse-indicator');
    this.sse = connectEvents({
      onStatus: (status) => {
        if (!indicator) return;
        indicator.classList.toggle('is-connected', status === 'connected');
        indicator.classList.toggle('is-error', status === 'error');
        indicator.title =
          status === 'connected' ? '实时推送已连接（手机扫码将同步显示）' : '实时推送重连中…';
      },
      onEvent: (eventName, payload) => {
        if (eventName === 'enrich_progress' && payload) {
          this.enrichState = {
            running: !payload.done,
            progress: payload,
          };
          this.views.scan.handleSseEvent(eventName, payload);
          this.views.library.refreshEnrichUi?.();
          if (payload.done) {
            this.handleDataChanged('all');
          }
          return;
        }

        if (eventName === 'book_updated' && payload?.book) {
          this.views.scan.handleSseEvent(eventName, payload);
          const patchedInLib = this.views.library.patchBookInPlace?.(payload.book);
          handleBookUpdatedInDrawer(payload.book);
          this.handleDataChanged(
            this.currentViewName === 'library' && patchedInLib ? 'meta_only' : 'all'
          );
          return;
        }

        if (
          eventName === 'scan_checkin' ||
          eventName === 'scan_duplicate' ||
          eventName === 'mobile_scan_push'
        ) {
          this.views.scan.handleSseEvent(eventName, payload);
        }

        if (
          eventName === 'scan_checkin' ||
          eventName === 'book_created' ||
          eventName === 'book_deleted' ||
          eventName === 'loan_updated' ||
          eventName === 'shelf_updated' ||
          eventName === 'settings_updated'
        ) {
          this.handleDataChanged('all');
        }
      },
    });
  }

  toggleTheme() {
    const cur = document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
    const next = cur === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    try {
      localStorage.setItem(THEME_KEY, next);
    } catch {}
    this.syncThemeUi();
  }

  syncThemeUi() {
    const isDark = document.documentElement.getAttribute('data-theme') === 'dark';
    const sun = document.querySelector('#btn-toggle-theme .icon-sun');
    const moon = document.querySelector('#btn-toggle-theme .icon-moon');
    const label = document.getElementById('theme-label');
    sun?.classList.toggle('is-hidden', !isDark);
    moon?.classList.toggle('is-hidden', isDark);
    if (label) label.textContent = isDark ? '暖纸亮色' : '护眼深色';
  }

  syncSoundUi() {
    const on = soundEngine.enabled;
    const onIcon = document.querySelector('#btn-toggle-sound .icon-sound-on');
    const offIcon = document.querySelector('#btn-toggle-sound .icon-sound-off');
    const label = document.getElementById('sound-label');
    onIcon?.classList.toggle('is-hidden', !on);
    offIcon?.classList.toggle('is-hidden', on);
    if (label) label.textContent = on ? '音效开' : '已静音';
  }

  openMobileSidebar() {
    document.getElementById('app-sidebar')?.classList.add('is-open');
    document.getElementById('sidebar-backdrop')?.classList.remove('is-hidden');
  }

  closeMobileSidebar() {
    document.getElementById('app-sidebar')?.classList.remove('is-open');
    document.getElementById('sidebar-backdrop')?.classList.add('is-hidden');
  }

  bindGlobalUi() {
    document.querySelectorAll('[data-nav]').forEach((el) => {
      el.addEventListener('click', () => {
        const target = el.getAttribute('data-nav');
        if (target) this.navigate(target);
      });
    });

    document.getElementById('btn-open-phone-qr')?.addEventListener('click', openPhoneQrModal);
    document.getElementById('btn-mobile-qr')?.addEventListener('click', openPhoneQrModal);
    document.getElementById('btn-toggle-offline')?.addEventListener('click', () => this.toggleOfflineMode());
    document.getElementById('btn-toggle-theme')?.addEventListener('click', () => this.toggleTheme());
    document.getElementById('btn-mobile-theme')?.addEventListener('click', () => this.toggleTheme());
    document.getElementById('btn-toggle-sound')?.addEventListener('click', () => {
      soundEngine.toggle();
      this.syncSoundUi();
    });

    document.getElementById('btn-mobile-menu')?.addEventListener('click', () => this.openMobileSidebar());
    document.getElementById('sidebar-backdrop')?.addEventListener('click', () => this.closeMobileSidebar());

    document.addEventListener('click', (e) => {
      if (e.target.closest('[data-modal-close]')) {
        modal.close();
      } else if (e.target.closest('[data-drawer-close]')) {
        drawer.close();
      }
    });

    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        if (modal.isOpen()) {
          modal.close();
        } else if (drawer.isOpen()) {
          drawer.close();
        } else {
          this.closeMobileSidebar();
        }
        return;
      }

      if (e.key === '/' && !e.ctrlKey && !e.metaKey && !e.altKey) {
        const tag = (document.activeElement?.tagName || '').toUpperCase();
        if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || modal.isOpen() || drawer.isOpen()) {
          return;
        }
        e.preventDefault();
        if (this.currentViewName !== 'library') {
          this.navigate('library');
        }
        setTimeout(() => this.views.library.focusSearch(), 40);
      }
    });
  }
}

const app = new HomeLibraryApp();
app.init();
