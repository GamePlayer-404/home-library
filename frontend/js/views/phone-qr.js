/**
 * "连接手机扫码" LAN QR Modal — shows HTTPS live camera QR, HTTP photo fallback QR,
 * CA cert download button, and 3-step mobile connection guide.
 */

import { api } from '../api.js?v=1';
import { escapeHtml, modal, showToast } from './utils.js?v=1';

export async function openPhoneQrModal() {
  modal.open(
    `
    <div class="modal-header">
      <h3 class="modal-title">连接手机扫码入库</h3>
      <button type="button" class="btn btn-ghost btn-sm" data-modal-close aria-label="关闭">&times;</button>
    </div>
    <div class="modal-body">
      <div class="empty-state" style="padding:36px 12px;">
        <p>正在获取局域网地址与本地二维码…</p>
      </div>
    </div>
    `,
    { width: '680px' }
  );

  try {
    const info = await api.getLanInfo();
    const httpsUrl = info.mobile_https_url || '';
    const httpUrl = info.mobile_http_url || '';
    const caUrl = info.ca_cert_url || '/api/lan/ca.crt';

    modal.open(
      `
      <div class="modal-header">
        <div>
          <h3 class="modal-title">连接手机扫码入库</h3>
          <div class="form-hint" style="margin-top:2px;">请确保手机与电脑处于同一局域网 Wi-Fi（本机 IP：<span class="mono">${escapeHtml(info.lan_ip || '未知')}</span>）</div>
        </div>
        <button type="button" class="btn btn-ghost btn-sm" data-modal-close aria-label="关闭">&times;</button>
      </div>
      <div class="modal-body">
        <div class="qr-grid">
          <div class="qr-card">
            <span class="badge badge-jade">推荐 · HTTPS 实时连扫</span>
            <div class="qr-svg-box">${info.qr_https_svg || '<span class="text-muted">HTTPS 未启用</span>'}</div>
            <div class="qr-url-code">${escapeHtml(httpsUrl || '未启用')}</div>
            <div class="action-row" style="justify-content:center;">
              ${httpsUrl ? `<button type="button" class="btn btn-sm" data-copy-url="${escapeHtml(httpsUrl)}">复制 HTTPS 链接</button>` : ''}
            </div>
            <div class="form-hint">支持后置摄像头连续扫描 ISBN 条码与手电筒补光</div>
          </div>

          <div class="qr-card">
            <span class="badge badge-neutral">免证书 · HTTP 拍照识码</span>
            <div class="qr-svg-box">${info.qr_http_svg || '<span class="text-muted">无二维码</span>'}</div>
            <div class="qr-url-code">${escapeHtml(httpUrl || '不可用')}</div>
            <div class="action-row" style="justify-content:center;">
              ${httpUrl ? `<button type="button" class="btn btn-sm" data-copy-url="${escapeHtml(httpUrl)}">复制 HTTP 链接</button>` : ''}
            </div>
            <div class="form-hint">无需信任证书，直接调用系统相机拍照识别条码或防重查书</div>
          </div>
        </div>

        <div class="card" style="background:var(--bg-surface-alt);box-shadow:none;">
          <div class="card-body" style="padding:14px 16px;">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:10px;">
              <strong style="font-size:13.5px;">三步快速使用指南</strong>
              ${
                info.ca_cert_available
                  ? `<a class="btn btn-sm btn-soft-jade" href="${escapeHtml(caUrl)}" download="home-library-ca.crt">下载本地 CA 根证书 (ca.crt)</a>`
                  : ''
              }
            </div>
            <ol class="guide-steps">
              <li><strong>扫一扫打开</strong>：用手机相机或浏览器扫描上方二维码（推荐 HTTPS 实时连扫；若不便信任自签名证书，可直接扫右侧 HTTP 码用“拍照识别条码”）。</li>
              <li><strong>首次 HTTPS 放行</strong>：浏览器若提示“此连接非私密/证书不受信任”，点击<strong>高级 → 继续前往</strong>即可；或下载上方本地 CA 证书安装信任后将不再提示。</li>
              <li><strong>选择模式开扫</strong>：在手机端锁定书架，选<strong>直接入库</strong>或<strong>推至电脑大屏</strong>（无线扫码枪模式），扫描结果会实时推送到电脑屏幕。</li>
            </ol>
          </div>
        </div>
      </div>
      <div class="modal-footer">
        <a class="btn btn-ghost" href="/mobile" target="_blank" rel="noopener">在本机新标签预览手机端</a>
        <button type="button" class="btn btn-primary" data-modal-close>知道了</button>
      </div>
      `,
      {
        width: '680px',
        onMount(container) {
          container.querySelectorAll('[data-copy-url]').forEach((btn) => {
            btn.addEventListener('click', async () => {
              const url = btn.getAttribute('data-copy-url');
              try {
                await navigator.clipboard.writeText(url);
                showToast('链接已复制到剪贴板', 'success', 2000);
              } catch {
                showToast(`请手动复制：${url}`, 'info', 4000);
              }
            });
          });
        },
      }
    );
  } catch (err) {
    modal.open(
      `
      <div class="modal-header">
        <h3 class="modal-title">连接手机扫码</h3>
        <button type="button" class="btn btn-ghost btn-sm" data-modal-close>&times;</button>
      </div>
      <div class="modal-body">
        <p class="text-danger">获取局域网扫码信息失败：${escapeHtml(err.message)}</p>
      </div>
      <div class="modal-footer">
        <button type="button" class="btn" data-modal-close>关闭</button>
      </div>
      `,
      { width: '480px' }
    );
  }
}
