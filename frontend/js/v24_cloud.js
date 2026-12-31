/**
 * V2.4.0 Private Invite-Only Auth, Device Sessions, Cross-Device SSE Sync,
 * AI Assisted Entry（「協助記帳」&「核對代記」）, Encrypted Backup & Safe Cloud Migration.
 */
import { api, closeModal, downloadTextFile, esc, fmtUsd, makeIdempotencyKey, openModal, setCsrfToken, showToast } from './api.js?v=2.4.1';
import { clearOrderCheckSessionDraft } from './order_check.js?v=2.4.1';

const XSP_IC_SAMPLE_TEXT = [
  'XSP Iron Condor',
  '開倉 2026-12-21T10:30:00-05:00',
  '時區 America/New_York',
  '到期 2027-02-05',
  'Buy 686P @4.29',
  'Sell 691P @4.77',
  'Sell 765C @3.44',
  'Buy 770C @2.46',
  '共 4 組',
  '乘數 100',
  'Net Credit 1.46',
  '總手續費 5.84',
].join('\n');

let syncEpoch=0;
let visibilityEpoch=0;
let pageHidden=false;
let privacyConcealed=false;
let pendingMigration=null;
let previewSequence=0;
let previewPollTimer=null;
let otpModalTimer=null;
const otpUiStateByEmail=new Map(); // email -> { resendUntilMs, otpExpiresAtMs, lastEmail }
let lastOtpEmail='';
export function invalidatePrivatePreview(){
  clearInterval(previewPollTimer);
  clearInterval(assistStatusTimer);
  clearInterval(otpModalTimer);
  otpModalTimer=null;
  activeAssistDraft=null;
  pendingMigration=null;
  previewSequence++;
  for(const id of ['encBackupPass','migJsonText','restoreJsonText','impText','impFile']) {
    const el=document.getElementById(id); if(el) el.value='';
  }
  for(const id of ['migPreviewArea','restoreOutput','importPreviewArea','modalBody']){
    const el=document.getElementById(id); if(el) el.replaceChildren();
  }
  closeModal();
}
let syncEventSource = null;
let syncReconnectTimer = null;
let syncPollTimer = null;
let sseConsecutiveFailures = 0;
let syncTransportMode = 'sse'; // 'sse' | 'poll'
let syncCurrentVersion = 0;
let syncAccountId = 'ACC_DEMO';
let lastSyncTimeStr = '—';
let syncState = 'IDLE'; // SYNCED | SYNCING | OFFLINE | REAUTH
let appHooks = null;
let activeAssistDraft = null;
let assistStatusTimer = null;

function fmtLocalClock() {
  const d = new Date();
  return d.toTimeString().slice(0, 8);
}

function accountShortLabel(accId) {
  if (accId === 'ACC_LIVE') return 'LIVE';
  if (accId === 'ACC_PAPER') return 'PAPER';
  if (accId === 'ACC_DEMO') return 'DEMO';
  return accId || 'DEMO';
}

export function renderSyncStatusPill(status = syncState, customMsg = null) {
  syncState = status;
  const pill = document.getElementById('v24SyncBadge');
  if (!pill) return;
  const label = accountShortLabel(syncAccountId);
  const auth = appHooks?.getAuth?.();
  const isOffline = typeof navigator !== 'undefined' && navigator.onLine === false;

  if (isOffline || status === 'OFFLINE') {
    pill.className = 'tag tag-warn';
    pill.textContent = customMsg || `離線 · 顯示上次資料（${lastSyncTimeStr}）`;
    document.querySelectorAll('[data-write-action="true"]').forEach((b) => { b.disabled = true; });
    return;
  }
  document.querySelectorAll('[data-write-action="true"]').forEach((b) => { b.disabled = status==='REAUTH'||status==='SYNCING'||(auth?.private_auth_enabled&&!auth.authenticated); });

  if (status === 'REAUTH') {
    pill.className = 'tag tag-danger';
    pill.textContent = '請重新登入';
  } else if (status === 'SYNCING') {
    pill.className = 'tag tag-info';
    pill.textContent = `${label} · 同步中…`;
  } else if (auth?.authenticated) {
    pill.className = 'tag tag-credit';
    const modeTag = syncTransportMode === 'poll' ? '·輪詢' : '';
    pill.textContent = `${label} · 已同步${modeTag}（v${syncCurrentVersion}｜${lastSyncTimeStr}）`;
  } else {
    pill.className = 'tag tag-neutral';
    pill.textContent = `${label} · 訪客示範（未登入）`;
  }
}

export function stopSyncStream() {
  syncEpoch++;
  if (syncEventSource) {
    try { syncEventSource.close(); } catch (_) {}
    syncEventSource = null;
  }
  clearTimeout(syncReconnectTimer);
  clearInterval(syncPollTimer);
  syncReconnectTimer = null;
  syncPollTimer = null;
}

let updating=Promise.resolve();
function catchUpTo(version,trigger,epoch=syncEpoch,change=null){
  const account=syncAccountId;
  updating=updating.catch(()=>{}).then(async()=>{
    if(epoch!==syncEpoch || !appHooks?.getAuth()?.authenticated)return;
    if(Number(version)>syncCurrentVersion) {
      renderSyncStatusPill('SYNCING');
      if(change?.session_id && change.session_id!==appHooks.getAuth().session_id){
        return handleSessionInvalidated('登入已變更，請重新核對');
      }
      const dashboard=trigger==='ledger_update' && change?.account_id===account &&
        change.session_id && change.session_id===appHooks.getAuth().session_id ? change.dashboard : null;
      const shown=await appHooks.onRemoteLedgerUpdate({account_id:account,version,trigger,dashboard});
      if(epoch!==syncEpoch)return;
      if(Number(shown)<Number(version))throw new Error('帳本未追上');
      syncCurrentVersion=Math.max(syncCurrentVersion,Number(shown));
    }
    lastSyncTimeStr=fmtLocalClock();
    renderSyncStatusPill('SYNCED');
  }).catch((e)=>syncError(e,epoch));
  return updating;
}
function isPageReallyHidden() {
  return pageHidden || document.visibilityState === 'hidden' || document.hidden === true;
}

function showRecoveryOverlay(mode, detailMsg = '') {
  const shield = document.getElementById('v24PrivacyShield');
  if (!shield) return;
  const titleEl = document.getElementById('v24ShieldTitle');
  const msgEl = document.getElementById('v24ShieldMsg');
  const retryBtn = document.getElementById('btnV24ShieldRetry');
  shield.classList.remove('hidden');
  if (mode === 'blank') {
    shield.classList.add('concealed-blank');
    return;
  }
  shield.classList.remove('concealed-blank');
  if (mode === 'checking') {
    if (titleEl) titleEl.textContent = '正在核對登入與最新帳本…';
    if (msgEl) msgEl.textContent = detailMsg || '為保護私人帳本，系統會在確認連線與最新版本後才恢復顯示。';
    if (retryBtn) retryBtn.disabled = true;
  } else {
    if (titleEl) titleEl.textContent = '暫時未能恢復私人畫面';
    if (msgEl) msgEl.textContent = detailMsg || '伺服器暫時未能回應，私人帳本已保持隱藏。請稍後重試。';
    if (retryBtn) retryBtn.disabled = false;
  }
}

export function clearPrivacyShield() {
  visibilityEpoch++;
  pageHidden = false;
  privacyConcealed = false;
  document.body.classList.remove('wb-privacy-concealed');
  document.body.style.visibility = '';
  const shield = document.getElementById('v24PrivacyShield');
  if (shield) {
    shield.classList.add('hidden');
    shield.classList.remove('concealed-blank');
  }
}

function concealPrivateView() {
  if (!appHooks?.getAuth?.()?.authenticated) return;
  visibilityEpoch++;
  pageHidden = true;
  privacyConcealed = true;
  stopSyncStream();
  document.body.classList.add('wb-privacy-concealed');
  document.body.style.visibility = '';
  showRecoveryOverlay('blank');
}

function recoverPrivateView(trigger = 'focus') {
  if (!appHooks?.getAuth?.()?.authenticated) {
    if (privacyConcealed || pageHidden) clearPrivacyShield();
    return;
  }
  if (document.visibilityState === 'hidden' || document.hidden === true) return;
  pageHidden = false;
  if (!privacyConcealed) {
    checkVersionCatchUp(trigger);
    return;
  }
  const visEpoch = ++visibilityEpoch;
  showRecoveryOverlay('checking');
  checkVersionCatchUp(trigger, { visEpoch, fromConceal: true });
}

function syncError(err,epoch){
  if(epoch!==syncEpoch)return;
  if(err?.status===401)return handleSessionInvalidated('裝置已撤銷或登入已失效');
  renderSyncStatusPill('OFFLINE','未同步 · 正在重試');
}
async function checkVersionCatchUp(trigger='manual', opts={}){
  const visEpoch = opts.visEpoch ?? visibilityEpoch;
  const fromConceal = Boolean(opts.fromConceal || privacyConcealed);
  const epoch = syncEpoch;
  const isStale = () => visEpoch !== visibilityEpoch || epoch !== syncEpoch || isPageReallyHidden();
  const auth=appHooks?.getAuth();
  if(!auth?.authenticated){
    if(fromConceal) clearPrivacyShield();
    return;
  }
  if(!navigator.onLine){
    renderSyncStatusPill('OFFLINE');
    if(fromConceal && !isStale()){
      showRecoveryOverlay('retry', '目前裝置離線，私人帳本保持隱藏以保護私隱。恢復連線後請按「重試恢復畫面」。');
    }
    return;
  }
  try{
    const current=await api('/api/auth/status');
    if(isStale()) return;
    if(!current.authenticated||current.session_id!==auth.session_id) return handleSessionInvalidated('登入狀態已更改，請重新登入');
    const v=await api('/api/sync/version?account_id='+encodeURIComponent(syncAccountId));
    if(isStale()) return;
    await catchUpTo(v.version,trigger,epoch);
    if(isStale()) return;
    if(document.getElementById('v24SyncBadge')?.classList.contains('tag-credit')){
      if(privacyConcealed){
        clearPrivacyShield();
      }
      if(!syncEventSource && !syncPollTimer && navigator.onLine && !isPageReallyHidden()){
        startSyncStream(syncAccountId, syncCurrentVersion);
      }
    } else if (fromConceal) {
      showRecoveryOverlay('retry', '尚未確認最新帳本同步完成，私人帳本保持隱藏。請按「重試恢復畫面」。');
    }
  }catch(e){
    if(isStale()) return;
    if(e?.status===401) return handleSessionInvalidated('裝置已撤銷或登入已失效');
    syncError(e,epoch);
    if(fromConceal){
      const codeLabel = e?.status ? `（HTTP ${e.status}）` : '（連線異常）';
      showRecoveryOverlay('retry', `伺服器暫時未能驗證登入狀態${codeLabel}，私人帳本已保持隱藏以保護私隱。請稍後按「重試恢復畫面」。`);
    }
  }
}
export function startSyncStream(accountId,initialVersion=0){
  stopSyncStream();
  syncAccountId=accountId||'ACC_DEMO';
  syncCurrentVersion=Number(initialVersion||0);
  const epoch=syncEpoch;
  if(!appHooks?.getAuth()?.authenticated)return renderSyncStatusPill('IDLE');
  if(!navigator.onLine)return renderSyncStatusPill('OFFLINE');
  const startPollingFallback=()=>{
    if(epoch!==syncEpoch || isPageReallyHidden() || privacyConcealed)return;
    syncEventSource?.close();syncEventSource=null;
    clearTimeout(syncReconnectTimer);syncReconnectTimer=null;
    syncTransportMode='poll';
    clearInterval(syncPollTimer);
    checkVersionCatchUp('poll_fallback');
    syncPollTimer=setInterval(()=>{
      if(epoch!==syncEpoch)return clearInterval(syncPollTimer);
      if(!isPageReallyHidden() && !privacyConcealed && navigator.onLine){
        checkVersionCatchUp('poll_fallback');
      }
    },2200);
  };
  if(syncTransportMode==='poll'){
    return startPollingFallback();
  }
  renderSyncStatusPill('SYNCING');
  const retry=()=>{
    if(epoch!==syncEpoch || isPageReallyHidden() || privacyConcealed)return;
    syncEventSource?.close();syncEventSource=null;
    sseConsecutiveFailures++;
    if(sseConsecutiveFailures>=2){
      return startPollingFallback();
    }
    renderSyncStatusPill('OFFLINE','未同步 · 正在重試');
    clearTimeout(syncReconnectTimer);
    syncReconnectTimer=setTimeout(async()=>{
      if(epoch!==syncEpoch || isPageReallyHidden() || privacyConcealed)return;
      await checkVersionCatchUp('sse_reconnect');
      if(epoch===syncEpoch && navigator.onLine && !isPageReallyHidden() && !privacyConcealed)startSyncStream(syncAccountId,syncCurrentVersion);
    },1800);
  };
  try{
    const es=new EventSource('/api/sync/stream?account_id='+encodeURIComponent(syncAccountId)+'&since_version='+syncCurrentVersion);
    syncEventSource=es;
    for(const name of ['connected','ledger_update'])es.addEventListener(name,e=>{
      if(es!==syncEventSource)return;
      sseConsecutiveFailures=0;
      syncTransportMode='sse';
      try{const change=JSON.parse(e.data);catchUpTo(change.version,name,epoch,change);}catch(_){retry();}
    });
    es.addEventListener('auth_revoked',()=>{if(epoch===syncEpoch)handleSessionInvalidated('此裝置已被撤銷，請重新登入');});
    es.addEventListener('unavailable',retry);
    es.onerror=retry;
  }catch(_){
    startPollingFallback();
  }
}
export function noteLocalCommitVersion(ver) {
  if (ver !== undefined && ver !== null) {
    syncCurrentVersion = Math.max(syncCurrentVersion, Number(ver));
    lastSyncTimeStr = fmtLocalClock();
    renderSyncStatusPill('SYNCED');
  }
}

function handleSessionInvalidated(msg) {
  stopSyncStream();
  setCsrfToken(null);
  invalidatePrivatePreview();
  clearOrderCheckSessionDraft('登出');
  if (appHooks?.onLoggedOut) {
    appHooks.onLoggedOut(msg).catch(err=>{
      if(err.name!=='AbortError')renderSyncStatusPill('REAUTH');
    });
  }
  renderSyncStatusPill('REAUTH');
  showToast(msg, true);
}

export function updateAuthHeaderUi(auth) {
  const btnAuth = document.getElementById('btnV24AuthModal');
  const btnMyLive = document.getElementById('btnV24MyLive');
  const btnReview = document.getElementById('btnV24AssistReview');
  if (btnAuth) {
    btnAuth.textContent = auth?.authenticated
      ? `👤 ${auth.user.email}（裝置／登出）`
      : '🔐 私人登入';
  }
  if (btnMyLive) {
    btnMyLive.classList.toggle('hidden', !auth?.authenticated);
  }
  if (btnReview) {
    btnReview.classList.toggle('hidden', !auth?.authenticated);
  }
  renderSyncStatusPill(auth?.authenticated ? 'SYNCING' : 'IDLE');
}

function fmtCountdown(sec) {
  const s = Math.max(0, Math.ceil(sec));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return m > 0 ? `${m} 分 ${String(r).padStart(2, '0')} 秒` : `${r} 秒`;
}

export async function openAuthAndDevicesModal() {
  clearInterval(otpModalTimer);
  otpModalTimer = null;
  const auth = await api('/api/auth/status');
  if (!auth.authenticated) {
    const linkMode = auth.magic_link === true;
    const otpDigits = Number(auth.otp_length) === 8 ? 8 : (auth.is_cloud_auth ? 8 : 6);
    const providerNote = linkMode
      ? '本機測試。請用同一部 Mac、同一個瀏覽器打開最新電郵，毋須輸入數字碼。'
      : auth.is_cloud_auth
      ? `使用 Supabase Auth ${otpDigits} 位一次性電郵驗證碼（邀請制，絕不自動公開建戶）。`
      : `目前為本機隔離測試驗證模式（local_test，${otpDigits} 位測試碼，非真實 Supabase 雲端發信）。`;
    openModal(linkMode ? '私人登入 · 電郵連結測試' : '🔐 私人帳戶登入（邀請制電郵驗證碼）', `
      <div class="pos-card" style="display:flex;flex-direction:column;gap:10px;">
        <div class="muted-note">${esc(providerNote)}</div>
        <label>
          <span>私人邀請電郵</span>
          <input id="v24LoginEmail" type="email" value="${esc(lastOtpEmail)}" placeholder="owner@example.com" autocomplete="email" />
        </label>
        <label>
          <span>裝置名稱（便於日後查看或撤銷）</span>
          <input id="v24DeviceLabel" type="text" value="${esc(navigator.userAgent.includes('iPhone') ? 'iPhone Safari' : 'Desktop Browser')}" />
        </label>
        <div class="btn-row">
          <button id="btnV24SendOtp" class="btn btn-secondary" type="button">${linkMode ? '發送登入連結' : '1. 發送一次性驗證碼'}</button>
          ${linkMode ? '' : '<button id="btnV24HaveOtp" class="btn btn-outline" type="button">已有驗證碼，直接輸入</button>'}
        </div>
        ${linkMode ? '' : `<div id="v24OtpMeta" class="muted-note">驗證碼有效期約 5 分鐘（同一電郵每 15 分鐘最多申請 5 次）；如已有有效 ${otpDigits} 位碼，可直接點「已有驗證碼，直接輸入」。</div>`}
        <div id="v24OtpStep2" class="hidden" style="display:flex;flex-direction:column;gap:8px;border-top:1px solid var(--border);padding-top:10px;">
          <label>
            <span>輸入 ${otpDigits} 位一次性驗證碼（於本瀏覽器／PWA 內輸入，切勿貼入聊天）</span>
            <input id="v24OtpCode" type="text" inputmode="numeric" pattern="[0-9]*" maxlength="12" autocomplete="one-time-code" placeholder="${otpDigits} 位數字驗證碼" />
          </label>
          <button id="btnV24VerifyOtp" class="btn btn-primary" type="button">2. 驗證並登入我的私人帳本</button>
        </div>
        <div id="v24AuthMsg" class="alert-item hidden"></div>
      </div>
    `);

    const emailInput = document.getElementById('v24LoginEmail');
    const msgEl = document.getElementById('v24AuthMsg');
    const metaEl = document.getElementById('v24OtpMeta');
    const step2El = document.getElementById('v24OtpStep2');
    const sendButton = document.getElementById('btnV24SendOtp');
    const haveOtpButton = document.getElementById('btnV24HaveOtp');
    const showMsg = (txt, isErr = false) => {
      if (!msgEl) return;
      msgEl.textContent = txt;
      msgEl.className = `alert-item ${isErr ? 'danger' : 'warn'}`;
      msgEl.classList.remove('hidden');
    };

    const revealOtpEntry = (focusCode = false) => {
      if (!step2El) return;
      step2El.classList.remove('hidden');
      if (focusCode) document.getElementById('v24OtpCode')?.focus();
    };

    if (linkMode) {
      step2El?.remove();
    }

    let sendInFlight = false;
    let verifyInFlight = false;

    const getEmailKey = () => (emailInput?.value || '').trim().toLowerCase();
    const syncOtpCountdownUi = () => {
      if (!sendButton?.isConnected || document.getElementById('modalBackdrop')?.classList.contains('hidden')) {
        clearInterval(otpModalTimer);
        otpModalTimer = null;
        return;
      }
      if (linkMode) return;
      const key = getEmailKey();
      const st = key ? otpUiStateByEmail.get(key) : null;
      const now = Date.now();
      const resendLeft = st?.resendUntilMs ? Math.max(0, Math.ceil((st.resendUntilMs - now) / 1000)) : 0;
      const ttlLeft = st?.otpExpiresAtMs ? Math.max(0, Math.ceil((st.otpExpiresAtMs - now) / 1000)) : 0;

      if (sendInFlight) {
        sendButton.disabled = true;
        sendButton.textContent = '發送中…';
      } else if (resendLeft > 0) {
        sendButton.disabled = true;
        sendButton.textContent = st?.rateLimited
          ? `申請受限（${fmtCountdown(resendLeft)}後重試）`
          : `重新申請倒數（${fmtCountdown(resendLeft)}）`;
      } else {
        sendButton.disabled = false;
        sendButton.textContent = st?.otpExpiresAtMs ? '1. 重新發送驗證碼' : '1. 發送一次性驗證碼';
      }

      if (metaEl) {
        const parts = [];
        if (st?.otpExpiresAtMs) {
          parts.push(ttlLeft > 0 ? `驗證碼有效期：剩餘 ${fmtCountdown(ttlLeft)}` : '上次申請的驗證碼已逾 5 分鐘，請重新申請');
        } else {
          parts.push('驗證碼有效期約 5 分鐘（以最新產生為準）');
        }
        if (resendLeft > 0) {
          parts.push(st?.rateLimited ? `重新申請冷卻：${fmtCountdown(resendLeft)}（期間仍可輸入已有有效驗證碼）` : `重新申請倒數：${fmtCountdown(resendLeft)}`);
        } else {
          parts.push('可重新申請（每 15 分鐘最多 5 次）');
        }
        metaEl.textContent = parts.join(' ｜ ');
      }
    };

    if (!linkMode) {
      otpModalTimer = setInterval(syncOtpCountdownUi, 1000);
      emailInput?.addEventListener('input', () => {
        lastOtpEmail = emailInput.value.trim();
        syncOtpCountdownUi();
      });
      // If this email already has an active OTP or active cooldown, keep OTP input visible right away
      const initKey = getEmailKey();
      const initSt = initKey ? otpUiStateByEmail.get(initKey) : null;
      if (initSt && ((initSt.otpExpiresAtMs && initSt.otpExpiresAtMs > Date.now()) || (initSt.resendUntilMs && initSt.resendUntilMs > Date.now()))) {
        revealOtpEntry(false);
      }
      syncOtpCountdownUi();
    }

    haveOtpButton?.addEventListener('click', () => {
      revealOtpEntry(true);
      showMsg(`請確認電郵地址正確，直接輸入你已收到的 ${otpDigits} 位一次性驗證碼並按驗證登入。`, false);
      syncOtpCountdownUi();
    });

    sendButton.addEventListener('click', async () => {
      if (sendInFlight || sendButton.disabled) return;
      const email = emailInput.value.trim();
      if (!email) return showMsg('請先輸入電郵地址', true);
      lastOtpEmail = email;
      const key = email.toLowerCase();
      sendInFlight = true;
      sendButton.disabled = true;
      sendButton.textContent = '發送中…';
      try {
        const device_label = document.getElementById('v24DeviceLabel').value.trim();
        const res = await api('/api/auth/request-otp', { method: 'POST', body: { email, device_label } });
        if (linkMode) return showMsg(res.message);
        const now = Date.now();
        const ttlSec = Number(res.expires_in_seconds || 300);
        const cooldownSec = Number(res.resend_cooldown_seconds || 60);
        otpUiStateByEmail.set(key, {
          resendUntilMs: now + cooldownSec * 1000,
          otpExpiresAtMs: now + ttlSec * 1000,
          rateLimited: false,
        });
        revealOtpEntry(true);
        showMsg(res.message || '驗證碼已發送');
      } catch (err) {
        if (!linkMode && (err.status === 429 || err.data?.can_enter_existing_otp)) {
          const retrySec = Number(err.data?.retry_after_seconds || 60);
          const prev = otpUiStateByEmail.get(key) || {};
          otpUiStateByEmail.set(key, {
            ...prev,
            resendUntilMs: Date.now() + retrySec * 1000,
            rateLimited: true,
          });
          revealOtpEntry(true);
          showMsg(`${err.message}（若你手上已有有效 ${otpDigits} 位驗證碼，請直接於下方輸入驗證登入）`, true);
        } else {
          showMsg(err.message, true);
        }
      } finally {
        sendInFlight = false;
        if (linkMode) {
          sendButton.disabled = false;
          sendButton.textContent = '發送登入連結';
        } else {
          syncOtpCountdownUi();
        }
      }
    });

    if (linkMode) return;
    const verifyBtn = document.getElementById('btnV24VerifyOtp');
    verifyBtn.addEventListener('click', async () => {
      if (verifyInFlight) return;
      const email = emailInput.value.trim();
      const code = document.getElementById('v24OtpCode').value.trim();
      const device_label = document.getElementById('v24DeviceLabel').value.trim() || 'Web Browser';
      if (!email) return showMsg('請先輸入電郵地址', true);
      if (!code || !/^\d+$/.test(code) || code.length !== otpDigits) return showMsg(`請輸入完整 ${otpDigits} 位數字一次性驗證碼`, true);
      verifyInFlight = true;
      verifyBtn.disabled = true;
      verifyBtn.textContent = '驗證登入中…';
      try {
        const res = await api('/api/auth/verify-otp', { method: 'POST', body: { email, code, device_label } });
        otpUiStateByEmail.delete(email.toLowerCase());
        clearInterval(otpModalTimer);
        otpModalTimer = null;
        setCsrfToken(res.csrf_token);
        closeModal();
        showToast(`已登入私人帳戶：${res.user.email}`);
        if (appHooks?.onLoggedIn) await appHooks.onLoggedIn(res);
      } catch (err) {
        showMsg(err.message, true);
      } finally {
        verifyInFlight = false;
        if (verifyBtn.isConnected) {
          verifyBtn.disabled = false;
          verifyBtn.textContent = '2. 驗證並登入我的私人帳本';
        }
      }
    });
    return;
  }

  // Logged in: show active sessions & revoke controls
  const sessRes = await api('/api/auth/sessions');
  const sessions = sessRes.sessions || [];
  openModal('👤 私人帳戶與已登入裝置管理', `
    <div class="pos-card" style="display:flex;flex-direction:column;gap:10px;">
      <div class="kv-row"><span>帳戶電郵 / 角色</span><strong>${esc(auth.user.email)}（${esc(auth.user.role)}）</strong></div>
      <div class="kv-row"><span>不可變 User ID</span><span class="mono">${esc(auth.user.id)}</span></div>
      <div class="kv-row"><span>驗證提供者</span><span>${auth.is_cloud_auth ? 'Supabase Auth（雲端）' : 'local_test（本機測試，非雲端）'}</span></div>
      <div class="kv-row"><span>目前裝置</span><span>${esc(auth.device_label || 'Web')}</span></div>
      <div class="btn-row">
        <button id="btnV24RevokeOthers" class="btn btn-secondary" type="button">撤銷其他登入裝置</button>
        <button id="btnV24Logout" class="btn btn-danger" type="button">登出此裝置</button>
      </div>
      <h4 style="margin-top:8px;">已授權裝置（${sessions.length}）</h4>
      <div style="display:flex;flex-direction:column;gap:6px;">
        ${sessions.map((s) => `
          <div class="closing-leg-row">
            <div>
              <strong>${esc(s.device_label)}</strong> ${s.is_current ? '<span class="tag tag-credit">目前裝置</span>' : ''}
              <div class="muted-note">最後活動：${esc(s.last_seen_at)}</div>
            </div>
            ${s.is_current ? '' : `<button class="btn btn-small btn-secondary" data-revoke-sid="${esc(s.session_id)}" type="button">撤銷</button>`}
          </div>
        `).join('')}
      </div>
    </div>
  `);

  document.getElementById('btnV24RevokeOthers').addEventListener('click', async () => {
    try {
      const r = await api('/api/auth/sessions/revoke-others', { method: 'POST' });
      showToast(`已撤銷 ${r.revoked_count} 部其他裝置`);
      openAuthAndDevicesModal();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById('btnV24Logout').addEventListener('click', async () => {
    try {
      await api('/api/auth/logout', { method: 'POST' });
    } catch (_) {handleSessionInvalidated('本機畫面已清除，未能確認伺服器登出');return;}
    closeModal();
    handleSessionInvalidated('已安全登出並清除本機暫存草稿與同步連線');
  });

  document.querySelectorAll('[data-revoke-sid]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      try {
        await api(`/api/auth/sessions/${encodeURIComponent(btn.dataset.revokeSid)}/revoke`, { method: 'POST' });
        showToast('已撤銷指定裝置');
        openAuthAndDevicesModal();
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });
}

// ---------- AI Assisted Entry: Unauthenticated Assistant Flow（「協助記帳」）----------

export function openAssistedEntryCreateModal() {
  clearInterval(assistStatusTimer);
  openModal('🤖 協助記帳（短效一次性配對｜無須登入／絕不分享密碼或帳本）', `
    <div class="pos-card" style="display:flex;flex-direction:column;gap:10px;">
      <p class="muted-note">
        此入口只建立單筆 5 分鐘短效待核對草稿，<strong>無權檢視任何私人持倉、匯出、刪除或修改舊紀錄</strong>；須由已登入擁有者在手機輸入配對碼、雙方核對短語一致並按下「確認記入 LIVE」後才寫入帳本。
      </p>
      <div class="btn-row" style="margin-top:0;">
        <button id="btnAssistLoadXspSample" class="btn btn-small btn-secondary" type="button">載入 XSP Iron Condor 4 組測試範例</button>
      </div>
      <label>
        <span>貼上去識別化的結構化成交文字或單筆 CSV（須含明確時區與全單費用，不可用未成交報價）</span>
        <textarea id="v24AssistRawText" rows="8" class="mono-textarea" placeholder="例：XSP Iron Condor&#10;開倉 2026-12-21T10:30:00-05:00&#10;時區 America/New_York&#10;到期 2027-02-05&#10;Buy 686P @4.29 ..."></textarea>
      </label>
      <div class="btn-row">
        <button id="btnAssistParseAndCreate" class="btn btn-primary" type="button">建立一次性配對草稿</button>
      </div>
      <div id="v24AssistErr" class="alert-item danger hidden"></div>
      <div id="v24AssistPairingBox" class="pos-card hidden" style="border-color:var(--accent);"></div>
    </div>
  `);

  document.getElementById('btnAssistLoadXspSample').addEventListener('click', () => {
    document.getElementById('v24AssistRawText').value = XSP_IC_SAMPLE_TEXT;
  });

  const renderPairingBox = (draft) => {
    const box = document.getElementById('v24AssistPairingBox');
    if (!box) return;
    box.classList.remove('hidden');
    const s = draft.preview_summary || {};
    const st = draft.status;
    let statusHtml = `<span class="tag tag-warn">待配對（${esc(st)}）</span>`;
    if (st === 'PAIRING_CLAIMED') statusHtml = `<span class="tag tag-info">擁有者已輸入配對碼，請核對短語並按確認</span>`;
    else if (st === 'ORIGIN_CONFIRMED') statusHtml = `<span class="tag tag-info">已確認短語相符，等待擁有者手機核對並按「確認記入 LIVE」…</span>`;
    else if (st === 'APPROVED_COMMITTED') statusHtml = `<span class="tag tag-credit">✅ 已入帳回執：交易編號 ${esc(draft.committed_trade_id)}｜已記 ${esc(draft.committed_qty)} 組｜${esc(draft.committed_at)}</span>`;
    else if (st === 'REJECTED') statusHtml = `<span class="tag tag-danger">已遭拒絕並清除草稿（零寫入）</span>`;
    else if (st === 'EXPIRED') statusHtml = `<span class="tag tag-danger">已逾時失效並清除草稿（零寫入）</span>`;

    box.innerHTML = `
      <div class="pos-top">
        <strong>配對狀態</strong>
        <div id="v24AssistStatusTag">${statusHtml}</div>
      </div>
      <div class="kv-row" style="margin-top:8px;"><span>一次性配對識別碼（手動輸入至 iPhone「核對代記」）</span><strong id="v24AssistCode" class="mono" style="font-size:18px;letter-spacing:2px;">${esc(draft.pairing_code)}</strong></div>
      <div class="kv-row"><span>核對短語（須與 iPhone 畫面完全相同）</span><strong id="v24AssistPhrase" style="font-size:16px;color:var(--accent);">${esc(draft.verification_phrase || '—')}</strong></div>
      <div class="kv-row"><span>草稿摘要</span><span class="mono">${esc(s.symbol || '')} ${esc(s.strategy_name || '')}｜${esc(s.sets || '')} 組｜淨現金流 ${fmtUsd(s.net_cashflow)}｜含費最大虧損 ${fmtUsd(s.max_net_loss)}</span></div>
      <div class="btn-row" style="margin-top:8px;">
        <button id="btnAssistConfirmOrigin" class="btn btn-primary" type="button" ${st !== 'PAIRING_CLAIMED' ? 'disabled' : ''}>確認配對短語相符（向擁有者開放預覽）</button>
        <button id="btnAssistRefreshStatus" class="btn btn-secondary" type="button">重新檢查狀態</button>
        <button id="btnAssistCancelDraft" class="btn btn-danger" type="button" ${['APPROVED_COMMITTED', 'REJECTED', 'EXPIRED'].includes(st) ? 'disabled' : ''}>作廢草稿</button>
      </div>
    `;

    document.getElementById('btnAssistConfirmOrigin')?.addEventListener('click', async () => {
      try {
        const res = await api(`/api/assisted/drafts/${encodeURIComponent(draft.request_id)}/confirm-origin`, { method: 'POST' });
        activeAssistDraft = { ...activeAssistDraft, status: res.status };
        renderPairingBox(activeAssistDraft);
        showToast('已確認短語相符！請於 iPhone 檢視完整明細並按「確認記入 LIVE」');
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById('btnAssistRefreshStatus')?.addEventListener('click', () => pollOriginStatus());
    document.getElementById('btnAssistCancelDraft')?.addEventListener('click', async () => {
      try {
        await api(`/api/assisted/drafts/${encodeURIComponent(draft.request_id)}/reject`, { method: 'POST' });
        activeAssistDraft = { ...activeAssistDraft, status: 'REJECTED' };
        clearInterval(assistStatusTimer);
        renderPairingBox(activeAssistDraft);
      } catch (err) {
        showToast(err.message, true);
      }
    });
  };

  const pollOriginStatus = async () => {
    if (!activeAssistDraft) return;
    try {
      const st = await api(`/api/assisted/drafts/${encodeURIComponent(activeAssistDraft.request_id)}/status`);
      if(st.request_id!==activeAssistDraft?.request_id)return;
      activeAssistDraft = { ...activeAssistDraft, ...st };
      renderPairingBox(activeAssistDraft);
      if (['APPROVED_COMMITTED', 'REJECTED', 'EXPIRED'].includes(st.status)) {
        clearInterval(assistStatusTimer);
      }
    } catch (_) {}
  };

  document.getElementById('btnAssistParseAndCreate').addEventListener('click', async () => {
    const errEl = document.getElementById('v24AssistErr');
    errEl.classList.add('hidden');
    const raw_text = document.getElementById('v24AssistRawText').value.trim();
    try {
      const draft = await api('/api/assisted/drafts', { method: 'POST', body: { raw_text } });
      activeAssistDraft = draft;
      renderPairingBox(draft);
      clearInterval(assistStatusTimer);
      assistStatusTimer = setInterval(pollOriginStatus, 1800);
      showToast('已產生一次性配對識別碼（5 分鐘有效）');
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove('hidden');
    }
  });
}

// ---------- AI Assisted Entry: Logged-in Owner Review Flow（「核對代記」）----------

export function openAssistedReviewModal() {
  openModal('📱 核對代記（僅限已登入擁有者批准入帳）', `
    <div class="pos-card" style="display:flex;flex-direction:column;gap:10px;">
      <div class="form-grid compact-grid">
        <label>
          <span>輸入一次性配對識別碼（如 ABCD-1234）</span>
          <input id="v24ClaimCode" type="text" placeholder="ABCD-1234" style="text-transform:uppercase;" />
        </label>
        <label>
          <span>目標記帳戶口（入帳前再次明示）</span>
          <select id="v24TargetAcc">
            <option value="ACC_LIVE" selected>LIVE 私人實盤帳本（ACC_LIVE）</option>
            <option value="ACC_PAPER">PAPER 模擬帳本（ACC_PAPER）</option>
            <option value="ACC_DEMO">DEMO 示範帳本（ACC_DEMO）</option>
          </select>
        </label>
      </div>
      <div class="btn-row">
        <button id="btnV24ClaimPair" class="btn btn-primary" type="button">1. 核對配對碼</button>
      </div>
      <div id="v24ClaimErr" class="alert-item danger hidden"></div>
      <div id="v24ClaimStage" class="hidden"></div>
    </div>
  `);

  let claimedReqId = null;
  clearInterval(previewPollTimer);

  const loadPreview = async () => {
    if (!claimedReqId || !document.getElementById('v24ClaimStage')?.isConnected ||
        document.getElementById('modalBackdrop').classList.contains('hidden')) {
      clearInterval(previewPollTimer);
      return;
    }
    const stage = document.getElementById('v24ClaimStage');
    const targetAcc = document.getElementById('v24TargetAcc').value;
    const seq=++previewSequence;
    try {
      const pv = await api(`/api/assisted/pair/${encodeURIComponent(claimedReqId)}/preview?target_account_id=${encodeURIComponent(targetAcc)}`);
      if (seq!==previewSequence || !stage.isConnected || document.getElementById('v24TargetAcc')?.value !== targetAcc) return;
      if (!pv.ready_for_approval) {
        stage.innerHTML = `
          <div class="alert-item warn">
            <div><strong>步驟 2：核對短語</strong></div>
            <div style="font-size:18px;font-weight:700;margin:6px 0;color:var(--accent);" id="v24OwnerPhrase">${esc(pv.verification_phrase)}</div>
            <div>請確認另一邊發起裝置顯示完全相同的核對短語，並於發起端按「確認配對短語相符」；完成後此處將自動載入完整明細。</div>
            <div class="btn-row" style="margin-top:8px;">
              <button id="btnV24PollPreview" class="btn btn-secondary btn-small" type="button">立即刷新預覽</button>
              <button id="btnV24RejectClaim" class="btn btn-danger btn-small" type="button">拒絕並作廢</button>
            </div>
          </div>
        `;
        document.getElementById('btnV24PollPreview')?.addEventListener('click', loadPreview);
        document.getElementById('btnV24RejectClaim')?.addEventListener('click', async () => {
          clearInterval(previewPollTimer);
          await api(`/api/assisted/pair/${encodeURIComponent(claimedReqId)}/reject`, { method: 'POST' });
          stage.innerHTML = `<div class="alert-item danger">已拒絕並清除此筆代記請求（零寫入）。</div>`;
        });
        return;
      }

      clearInterval(previewPollTimer);
      const p = pv.payload;
      const ec = p.economics || {};
      const dup = pv.duplicate_check || {};
      const hasDup = dup.classification && dup.classification !== 'NEW';
      const idemKey = makeIdempotencyKey('ast_approve');

      stage.innerHTML = `
        <div class="pos-card" style="border-color:var(--accent);display:flex;flex-direction:column;gap:8px;">
          <div class="pos-top">
            <strong>步驟 3：核對完整成交明細（目標：${esc(targetAcc)}）</strong>
            <span class="tag tag-info">${esc(p.strategy_code)}｜${esc(p.strategy_name)}</span>
          </div>
          <div class="kv-row"><span>核對短語</span><strong>${esc(pv.verification_phrase)}</strong></div>
          <div class="kv-row"><span>標的 / 動作 / 組數 / 乘數</span><strong class="mono">${esc(p.symbol)} · ${esc(p.action)} · ${esc(p.sets)} 組 · ×${esc(p.multiplier)}</strong></div>
          <div class="kv-row"><span>開平收付 / 成交價 / 毛收付</span><span class="mono">${esc(p.net_type)} $${esc(p.price)} ｜ ${fmtUsd(ec.gross_cashflow, true)}</span></div>
          <div class="kv-row"><span>全單費用 / 淨現金流 / 含費最大虧損</span><strong class="mono">費 ${fmtUsd(ec.total_fees)} ｜ 淨 ${fmtUsd(ec.net_cashflow, true)} ${p.action==='CLOSE'?'｜平倉損益按原倉分攤':'｜最壞虧損 '+fmtUsd(ec.max_net_loss)}</strong></div>
          <div class="kv-row"><span>成交時間（NY / UTC）</span><span class="mono">${esc(p.ny_display)} / ${esc(p.executed_at_utc)}</span></div>
          ${p.action==='CLOSE' ? `<label>選擇要平倉嘅原持倉
              <select id="v24CloseOriginal" required><option value="">請核對交易編號及剩餘組數</option>
              ${pv.open_positions_for_close.map(t=>`<option value="${esc(t.id)}">${esc(t.id)} · ${esc(t.symbol)} · ${esc(t.opened_at_utc)} · 餘 ${esc(t.remaining_sets)} 組</option>`).join('')}</select></label>` : ''}
          <div class="closing-legs-list">
            ${(p.legs || []).map((l, i) => `
              <div class="closing-leg-row">
                <span>第 ${i + 1} 腿：${esc(l.side)} ${esc(l.strike)}${l.right === 'PUT' ? 'P' : 'C'} (${esc(l.expiry)})</span>
                <span class="mono">${l.leg_price ? `@$${esc(l.leg_price)} ｜ ` : ''}× ${Number(l.ratio || 1) * Number(p.sets)} 張</span>
              </div>
            `).join('')}
          </div>
          ${hasDup ? `<div class="alert-item danger">⚠️ 防重複警告（${esc(dup.classification)}）：${esc(dup.reason)}</div>` : '<div class="alert-item">✅ 防重複檢查通過（未發現重複紀錄）</div>'}
          <div class="btn-row">
            <button id="btnV24ConfirmApprove" class="btn btn-primary" type="button" ${hasDup ? 'disabled' : ''}>確認記入 ${esc(accountShortLabel(targetAcc))}</button>
            <button id="btnV24RejectPreview" class="btn btn-danger" type="button">拒絕（零寫入）</button>
          </div>
        </div>
      `;

      const approve=document.getElementById('btnV24ConfirmApprove');
      const original=document.getElementById('v24CloseOriginal');
      if(original){
        approve.disabled=true;
        original.onchange=()=>{approve.disabled=hasDup||!original.value};
      }
      approve?.addEventListener('click', async () => {
        if(approve.disabled || !stage.isConnected || document.getElementById('v24TargetAcc')?.value!==targetAcc) return;
        approve.disabled=true;
        if(original)original.disabled=true;
        try {
          const res = await api(`/api/assisted/pair/${encodeURIComponent(claimedReqId)}/approve`, {
            method: 'POST',
            headers: { 'X-Idempotency-Key': idemKey },
            body: {
              close_trade_id: original?.value || null,
              expected_ledger_version: pv.ledger_version,
              payload_hash: pv.payload_hash,
              payload_version: pv.payload_version,
              target_account_id: targetAcc,
              idempotency_key: idemKey,
            },
          });
          if(targetAcc===syncAccountId) noteLocalCommitVersion(res.ledger_version);
          closeModal();
          showToast(`已批准並記入 ${accountShortLabel(targetAcc)}：${res.trade_id}（${res.committed_qty} 組）`);
          if (appHooks?.onRemoteLedgerUpdate) {
            await appHooks.onRemoteLedgerUpdate({ account_id: targetAcc, version: res.ledger_version, trigger: 'assisted_approved' });
          }
        } catch (err) {
          if(err.status===409)await loadPreview();
          else approve.disabled=false;
          showToast(err.status?err.message:'入帳結果未知，請先查回執。重試只限同一請求。',true);
        }
      });

      document.getElementById('btnV24RejectPreview')?.addEventListener('click', async () => {
        await api(`/api/assisted/pair/${encodeURIComponent(claimedReqId)}/reject`, { method: 'POST' });
        closeModal();
        showToast('已拒絕代記請求並清除草稿（零寫入）');
      });
    } catch (err) {
      if(seq!==previewSequence)return;
      stage.innerHTML = `<div class="alert-item danger">${esc(err.message)}</div>`;
    }
  };

  document.getElementById('v24TargetAcc').onchange=()=>{
    document.getElementById('v24ClaimStage')?.replaceChildren();
    if(claimedReqId)loadPreview();
  };
  document.getElementById('btnV24ClaimPair').addEventListener('click', async () => {
    const errEl = document.getElementById('v24ClaimErr');
    const stage = document.getElementById('v24ClaimStage');
    errEl.classList.add('hidden');
    const pairing_code = document.getElementById('v24ClaimCode').value.trim();
    try {
      const res = await api('/api/assisted/pair/claim', { method: 'POST', body: { pairing_code } });
      claimedReqId = res.request_id;
      document.getElementById('v24ClaimCode').disabled=true;
      document.getElementById('btnV24ClaimPair').disabled=true;
      stage.classList.remove('hidden');
      clearInterval(previewPollTimer);
      previewPollTimer = setInterval(loadPreview, 1800);
      await loadPreview();
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove('hidden');
    }
  });
}

export function bindV24CloudUi(hooks) {
  appHooks = hooks;

  document.getElementById('btnV24AuthModal')?.addEventListener('click', () => openAuthAndDevicesModal());
  document.getElementById('btnV24AssistCreate')?.addEventListener('click', () => openAssistedEntryCreateModal());
  document.getElementById('btnV24AssistReview')?.addEventListener('click', () => openAssistedReviewModal());
  document.getElementById('btnV24MyLive')?.addEventListener('click', async () => {
    if (appHooks?.switchToAccount) await appHooks.switchToAccount('ACC_LIVE');
  });

  // Encrypted backup & safe cloud migration buttons in Import/Export tab
  document.getElementById('btnDownloadEncBackup')?.addEventListener('click', async () => {
    const pass = document.getElementById('encBackupPass')?.value || '';
    if (pass.length < 8) return showToast('加密備份密碼最少需要 8 個字元', true);
    try {
      const bundle = await api('/api/backup/encrypted', { method: 'POST', body: { passphrase: pass } });
      downloadTextFile(`options_workbench_encrypted_${new Date().toISOString().slice(0, 10)}.wbenc.json`, JSON.stringify(bundle, null, 2), 'application/json');
      document.getElementById('encBackupPass').value='';
      showToast('已下載 AES-256-GCM 加密備份');
    } catch (err) {
      showToast(err.message, true);
    }
  });

  for (const id of ['migJsonText','encBackupPass']) document.getElementById(id)?.addEventListener('input',()=>{
    previewSequence++;pendingMigration=null;document.getElementById('migPreviewArea').replaceChildren();
  });
  document.getElementById('btnPreviewSafeMigration')?.addEventListener('click', async () => {
    const seq=++previewSequence; pendingMigration=null;
    const raw = document.getElementById('migJsonText')?.value?.trim();
    const out = document.getElementById('migPreviewArea');
    if (!raw) return showToast('請先貼上舊 JSON 備份或加密備份內容', true);
    try {
      let parsed = JSON.parse(raw);
      let pv;
      if (parsed.format === 'OPTIONS_WORKBENCH_ENCRYPTED_BACKUP') {
        const pass = document.getElementById('encBackupPass')?.value || '';
        const dec = await api('/api/backup/encrypted/decrypt-preview', { method: 'POST', body: { encrypted_bundle: parsed, passphrase: pass } });
        pv = dec.migration_preview;
        if(seq!==previewSequence)return; pendingMigration=dec.snapshot;
      } else {
        pv = await api('/api/migration/preview', { method: 'POST', body: { snapshot_payload: parsed } });
        if(seq!==previewSequence)return; pendingMigration=parsed;
      }
      out.innerHTML = `
        <div class="pos-card" style="margin-top:8px;">
          ${pv.demo_only_warning ? `<div class="alert-item danger" style="margin-bottom:6px;">${esc(pv.demo_only_warning)}</div>` : ''}
          <div><strong>遷移預覽（絕不覆蓋現有雲端帳本）：</strong>NEW ${pv.counts.NEW} ｜ EXISTING ${pv.counts.EXISTING} ｜ SUSPECT_DUP ${pv.counts.SUSPECT_DUPLICATE} ｜ CONFLICT ${pv.counts.CONFLICT}</div>
        </div>
      `;
    } catch (err) {
      out.innerHTML = `<div class="alert-item danger" style="margin-top:8px;">${esc(err.message)}</div>`;
    }
  });

  document.getElementById('btnCommitSafeMigration')?.addEventListener('click', async () => {
    const snap = pendingMigration;pendingMigration=null;
    if (!snap) return showToast('請先按「預覽非破壞合併」核對差異', true);
    try {
      const res = await api('/api/migration/merge', { method: 'POST', body: { snapshot_payload: snap } });
      if (res.ledger_version && res.changed_accounts?.length===1 && res.changed_accounts[0]===syncAccountId) noteLocalCommitVersion(res.ledger_version);
      showToast(`合併完成：新增 ${res.merged_count} 筆，略過 ${res.skipped_count} 筆（未覆蓋現有雲端資料）`);
      if (appHooks?.onRemoteLedgerUpdate) await appHooks.onRemoteLedgerUpdate({ trigger: 'migration_merge' });
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // Privacy shield manual recovery & safe guest reset buttons
  document.getElementById('btnV24ShieldRetry')?.addEventListener('click', () => {
    recoverPrivateView('manual_retry');
  });
  document.getElementById('btnV24ShieldResetGuest')?.addEventListener('click', () => {
    handleSessionInvalidated('已清除本機私人畫面並切換回訪客示範');
  });

  // Foreground / online / pageshow / focus automatic catch-up & privacy protection
  window.addEventListener('online', () => {
    sseConsecutiveFailures = 0;
    if (privacyConcealed || pageHidden) {
      recoverPrivateView('online');
      return;
    }
    checkVersionCatchUp('online').then(() => {
      if (!isPageReallyHidden() && !privacyConcealed && appHooks?.getAuth?.()?.authenticated) {
        startSyncStream(syncAccountId, syncCurrentVersion);
      }
    });
  });
  window.addEventListener('offline', () => {
    stopSyncStream();
    renderSyncStatusPill('OFFLINE');
  });
  window.addEventListener('pagehide', concealPrivateView);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') {
      concealPrivateView();
    } else {
      recoverPrivateView('visibility_visible');
    }
  });
  window.addEventListener('pageshow', () => {
    recoverPrivateView('pageshow');
  });
  window.addEventListener('focus', () => {
    recoverPrivateView('focus');
  });
  document.addEventListener('resume', () => {
    recoverPrivateView('resume');
  });
}
