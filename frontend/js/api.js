let sessionGeneration=0;
export function invalidateRequests(){ sessionGeneration++; }
let currentCsrfToken = null;

export function setCsrfToken(token) {
  currentCsrfToken = token || null;
}

export function getCsrfToken() {
  return currentCsrfToken;
}

export function makeIdempotencyKey(prefix = 'wb') {
  const rnd = (typeof crypto !== 'undefined' && crypto.randomUUID)
    ? crypto.randomUUID().replace(/-/g, '')
    : `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 12)}`;
  return `${prefix}_${rnd}`;
}

export async function api(path, options = {}) {
  const generation=sessionGeneration;
  const method = (options.method || 'GET').toUpperCase();
  const headers = { 'Content-Type': 'application/json', ...(options.headers || {}) };
  if (currentCsrfToken && method!=='GET' && !navigator.onLine)throw new Error('離線，暫停寫入');
  if (currentCsrfToken && ['POST', 'PUT', 'DELETE', 'PATCH'].includes(method) && !headers['X-CSRF-Token']) {
    headers['X-CSRF-Token'] = currentCsrfToken;
  }
  const opts = {
    credentials: 'same-origin',
    ...options,
    headers,
  };
  if (opts.body && typeof opts.body !== 'string') {
    opts.body = JSON.stringify(opts.body);
  }
  const res = await fetch(path, opts);
  const ct = res.headers.get('content-type') || '';
  const data = ct.includes('application/json') ? await res.json() : await res.text();
  if (generation!==sessionGeneration) throw new DOMException('戶口已切換','AbortError');
  if (!res.ok) {
    const msg = (data && data.detail) ? data.detail : (typeof data === 'string' ? data : `HTTP ${res.status}`);
    const err = new Error(msg);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

export function esc(str) {
  if (str === null || str === undefined) return '';
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

export function fmtUsd(val, showSign = false) {
  if (val === null || val === undefined || val === '') return '未知';
  const num = Number(val);
  if (Number.isNaN(num)) return esc(val);
  const absStr = Math.abs(num).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  if (num < 0) return `-$${absStr}`;
  if (showSign && num > 0) return `+$${absStr}`;
  return `$${absStr}`;
}

export function pnlClass(val) {
  const n = Number(val);
  if (Number.isNaN(n) || n === 0) return '';
  return n > 0 ? 'val-pos' : 'val-neg';
}

let toastTimer = null;
export function showToast(msg, isError = false) {
  const el = document.getElementById('toast');
  if (!el) return;
  el.textContent = msg;
  el.style.borderColor = isError ? 'var(--danger)' : 'var(--accent)';
  el.classList.remove('hidden');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add('hidden'), 3600);
}

export function openModal(title, html) {
  document.getElementById('modalTitle').textContent = title;
  document.getElementById('modalBody').innerHTML = html;
  document.getElementById('modalBackdrop').classList.remove('hidden');
}

export function closeModal() {
  document.getElementById('modalBackdrop').classList.add('hidden');
}

export function downloadTextFile(filename, content, mime = 'text/plain;charset=utf-8') {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}
