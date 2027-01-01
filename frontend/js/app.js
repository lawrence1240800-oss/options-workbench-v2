import { displayQuotes, todayNY, progressMarkup, modelFor, showEstimate, spreadWidth, units } from './profit242.js?v=2.4.2';
import { setupManage, pctRatio } from './manage241.js?v=2.4.2';
import { invalidateRequests, api, closeModal, downloadTextFile, esc, fmtUsd, makeIdempotencyKey, openModal, pnlClass, setCsrfToken, showToast } from './api.js?v=2.4.2';
import { clearOrderCheckSessionDraft, clearOrderCheckVerification, getDefaultExpiryNy, initOrderCheck, loadStrategyIntoOrderCheck, runOrderCheck } from './order_check.js?v=2.4.2';
import { clearPrivacyShield, invalidatePrivatePreview, bindV24CloudUi, noteLocalCommitVersion, startSyncStream, stopSyncStream, updateAuthHeaderUi } from './v24_cloud.js?v=2.4.2';

const LOCAL_AUTOSAVE_KEY = 'wb_local_autosave_v2_1';

const DEMO_T01_T03_CSV = `account,execution_id,trade_id,time_iso,symbol,expiry,structure,action,net_type,price,sets,multiplier,total_fees_usd
DEMO,E1,TR1,2026-10-05T10:10:00-04:00,TEST,2026-11-20,SHORT_100P_LONG_95P,OPEN,CREDIT,1.00,2,100,2.00
DEMO,E2,TR1,2026-10-07T11:15:00-04:00,TEST,2026-11-20,SHORT_100P_LONG_95P,CLOSE,DEBIT,0.40,1,100,1.00
DEMO,E3,TR1,2026-10-09T14:05:00-04:00,TEST,2026-11-20,SHORT_100P_LONG_95P,CLOSE,DEBIT,0.30,1,100,1.00`;

let dashboardSeq=0, sizingSeq=0;
function clearSizing(){
  sizingSeq++;
  document.getElementById('sizerOutput')?.replaceChildren();
}
function clearScope(){
  manage.reset();
  clearSizing();
  invalidateRequests();
  stopSyncStream();
  dashboardSeq++;
  invalidatePrivatePreview();
  state.poolId='';
  state.dashboard=null;
  for (const id of ['positionsContainer','alertsList','conceptBrokerBody','conceptCashBody','conceptBudgetBody',
    'poolsList','importBatchesList','monthlyStatementTable','firstOpenMonthTable','ruleCardsList','kpiUsed','kpiAvail',
    'kpiRealized','kpiUnrealized','kpiUnrealizedSub','calendarSummary','reviewTiers','reviewComparisons','strategyCoverageList','modalTitle','selPool','impPool','selParentPool','szPool','selAccount']){
      document.getElementById(id)?.replaceChildren();
  }
  for (const el of document.querySelectorAll('form'))el.reset();
  document.getElementById('fltSearch').value='';
  clearOrderCheckSessionDraft('登出');
}
const state = {
  accountId: 'ACC_DEMO',
  poolId: '',
  basisMode: '',
  period: 'ALL',
  dashboard: null,
  strategies: [],
  ruleCards: [],
  health: null,
  security: null,
  auth: null,
};

const manage = setupManage(state,refreshAllViews,noteLocalCommitVersion);

async function loadAuthStatus(startup = null) {
  try {
    const auth = startup?.auth ?? await api('/api/auth/status');
    state.auth = auth;
    setCsrfToken(auth.authenticated ? auth.csrf_token : null);
    updateAuthHeaderUi(auth);
    if (auth.authenticated && auth.last_account_id) {
      state.accountId = auth.last_account_id;
    } else if (auth.private_auth_enabled && !auth.authenticated) {
      state.accountId = 'ACC_DEMO';
    }
  } catch (_) {
    state.auth = { authenticated: false };
  }
}

async function bootstrap() {
  initDefaultUiPreferences();
  document.addEventListener('visibilitychange', checkQuoteAge);
  setInterval(checkQuoteAge, 15000);
  bindNavigation();
  bindGlobalControls();
  bindCapitalForms();
  bindImportExport();
  bindV24CloudUi({
    getAuth: () => state.auth,
    onLoggedIn: async (authRes) => {
      clearScope();
      state.auth = authRes;
      setCsrfToken(authRes.csrf_token);
      updateAuthHeaderUi(authRes);
      await loadStrategiesAndRules();
      await loadAccounts();
      const targetAcc = authRes.last_account_id || 'ACC_LIVE';
      const sel = document.getElementById('selAccount');
      if (sel && Array.from(sel.options).some((o) => o.value === targetAcc)) {
        state.accountId = targetAcc;
        sel.value = targetAcc;
      }
      await refreshAllViews();
      startSyncStream(state.accountId, state.dashboard?.ledger_version || 0);
    },
    onLoggedOut: async () => {
      clearScope();
      state.auth = { authenticated: false, private_auth_enabled: state.auth?.private_auth_enabled };
      state.accountId = 'ACC_DEMO';
      state.dashboard = null;
      const pc = document.getElementById('positionsContainer');
      if (pc) pc.innerHTML = '';
      updateAuthHeaderUi(state.auth);
      clearPrivacyShield();
      switchTab('dashboard');
      await loadAccounts();
      await loadStrategiesAndRules();
      await refreshAllViews();
      updateAuthHeaderUi(state.auth);
    },
    onRemoteLedgerUpdate: async (ev) => {
      if (ev && ev.account_id && ev.account_id !== state.accountId) return;
      const snap=ev?.dashboard;
      const useSnapshot=state.auth?.authenticated && ev?.trigger==='ledger_update' &&
        snap?.account?.id===state.accountId && snap.ledger_version===ev.version;
      await refreshDashboard(useSnapshot ? {initial:state.accountId,dashboard:snap,stream:true} : null);
      if (document.getElementById('tab-calendar')?.classList.contains('active')) {
        await refreshCalendarAndReview();
      }
      return state.dashboard?.ledger_version ?? -1;
    },
    switchToAccount: async (accId) => {
      const sel = document.getElementById('selAccount');
      if (!sel || !Array.from(sel.options).some((o) => o.value === accId)) return;
      if(accId===state.accountId)return;
      clearScope();
      state.accountId = accId;
      await loadAccounts();
      sel.value = accId;
      state.poolId = '';
      clearOrderCheckSessionDraft('戶口已切換');
      clearOrderCheckVerification('戶口已切換');
      if (state.auth?.authenticated) {
        api('/api/auth/preferences', { method: 'PUT', body: { last_account_id: accId } }).catch(() => {});
      }
      await refreshAllViews();
      startSyncStream(state.accountId, state.dashboard?.ledger_version || 0);
    },
  });

  const startup = await api('/api/startup');
  await refreshHealth(startup);
  await loadAuthStatus(startup);
  await loadSecurityStatus(startup);
  await loadAccounts(startup);
  await loadStrategiesAndRules(startup);
  await refreshDashboard(startup);
  // Calendar, review and imports are fetched on navigation to their respective tabs.
  startSyncStream(state.accountId, state.dashboard?.ledger_version || 0);
  await checkLocalAutosaveRecovery();
  document.documentElement.dataset.workbenchReady = "1";
}

function initDefaultUiPreferences() {
  // Default Simple Mode ON (user can toggle anytime)
  const savedSimple = localStorage.getItem('wb_simple_mode');
  const isSimple = savedSimple === null ? true : savedSimple === 'on';
  document.body.classList.toggle('simple-mode', isSimple);
  const btnS = document.getElementById('btnToggleSimple');
  if (btnS) {
    btnS.classList.toggle('active', isSimple);
    btnS.textContent = `簡易模式：${isSimple ? '開' : '關'}`;
  }
}

function bindNavigation() {
  document.querySelectorAll('.nav-tab').forEach((btn) => {
    btn.addEventListener('click', () => switchTab(btn.dataset.tab));
  });

  // Homepage 4 Priority Action Cards
  document.getElementById('qaNewTrade')?.addEventListener('click', () => {
    switchTab('ordercheck');
    document.getElementById('ocIntent')?.focus();
  });
  document.getElementById('qaManagePos')?.addEventListener('click', () => {
    switchTab('dashboard');
    document.getElementById('positionsSection')?.scrollIntoView({ behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth', block: 'start' });
  });
  document.getElementById('qaTakeProfit')?.addEventListener('click', () => {
    switchTab('ordercheck');
    document.getElementById('tpCalculatorBox')?.scrollIntoView({ behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth', block: 'start' });
  });
  document.getElementById('qaPickStrategy')?.addEventListener('click', () => switchTab('strategies'));

  // iPhone Fixed Bottom Navigation (首頁｜持倉｜模擬｜止賺｜更多)
  document.querySelectorAll('.mbn-item').forEach((btn) => {
    btn.addEventListener('click', () => {
      const target = btn.dataset.mbn;
      if (target === 'dashboard') {
        switchTab('dashboard');
        window.scrollTo({ top: 0, behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' });
      } else if (target === 'positions') {
        switchTab('dashboard');
        document.getElementById('positionsSection')?.scrollIntoView({ behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth', block: 'start' });
      } else if (target === 'ordercheck') {
        switchTab('ordercheck');
        window.scrollTo({ top: 0, behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' });
      } else if (target === 'takeprofit') {
        switchTab('ordercheck');
        document.getElementById('tpCalculatorBox')?.scrollIntoView({ behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth', block: 'start' });
      } else if (target === 'more') {
        openMoreMenuModal();
      }
      document.querySelectorAll('.mbn-item').forEach(b => b.classList.toggle('active',b === btn));
    });
  });

  document.getElementById('modalClose').addEventListener('click', closeModal);
  document.getElementById('modalBackdrop').addEventListener('click', (e) => {
    if (e.target.id === 'modalBackdrop') closeModal();
  });
  document.getElementById('btnQuickOpenTrade').addEventListener('click', () => openNewTradeModal());
  document.getElementById('btnQuickImport').addEventListener('click', () => switchTab('importexport'));

  document.getElementById('btnToggleSimple').addEventListener('click', (e) => {
    const on = document.body.classList.toggle('simple-mode');
    localStorage.setItem('wb_simple_mode', on ? 'on' : 'off');
    e.target.classList.toggle('active', on);
    e.target.textContent = `簡易模式：${on ? '開' : '關'}`;
  });
  document.getElementById('btnToggleTeach').addEventListener('click', (e) => {
    const hidden = document.body.classList.toggle('hide-teach');
    e.target.classList.toggle('active', !hidden);
    e.target.textContent = `教學提示：${hidden ? '關' : '開'}`;
  });
}

function openMoreMenuModal() {
  const ver = state.health?.version || '2.4.2';
  openModal(`更多功能（V${ver}）`, `
    <div style="display:flex;flex-direction:column;gap:10px;">
      <button type="button" class="btn btn-secondary" data-go-tab="strategies">📚 策略選擇庫（S01–S14 &amp; 課堂規則）</button>
      <button type="button" class="btn btn-secondary" data-go-tab="capital">💰 資金池與倉位試算機</button>
      <button type="button" class="btn btn-secondary" data-go-tab="calendar">📅 月曆、月結表與雙層覆盤</button>
      <button type="button" class="btn btn-secondary" data-go-tab="importexport">🔒 匯入、對帳、資料安全與 JSON 備份</button>
    </div>
  `);
  document.querySelectorAll('[data-go-tab]').forEach((b) => {
    b.addEventListener('click', () => {
      closeModal();
      switchTab(b.dataset.goTab);
      window.scrollTo({ top: 0, behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' });
    });
  });
}

function switchTab(tabId) {
  document.querySelectorAll('.nav-tab').forEach((b) => b.classList.toggle('active', b.dataset.tab === tabId));
  document.querySelectorAll('.tab-panel').forEach((p) => p.classList.toggle('active', p.id === `tab-${tabId}`));
  if (tabId === 'dashboard' || tabId === 'ordercheck') {
    document.querySelectorAll('.mbn-item').forEach((b) => {
      b.classList.toggle('active', b.dataset.mbn === tabId);
    });
  }
  if (tabId === 'calendar') refreshCalendarAndReview();
  if (tabId === 'importexport') {
    refreshImportBatches();
    loadSecurityStatus();
  }
  if (tabId === 'strategies') loadStrategiesAndRules();
}

function bindGlobalControls() {
  document.getElementById('selAccount').addEventListener('change', async (e) => {
    const next=e.target.value;
    clearScope();
    state.accountId = next;
    await loadAccounts();
    state.poolId = '';
    clearOrderCheckSessionDraft('戶口已切換');
    clearOrderCheckVerification('戶口已切換');
    if (state.auth?.authenticated) {
      api('/api/auth/preferences', { method: 'PUT', body: { last_account_id: state.accountId } }).catch(() => {});
    }
    await refreshAllViews();
    startSyncStream(state.accountId, state.dashboard?.ledger_version || 0);
    initOrderCheck(
      state.strategies,
      (prefill) => openNewTradeModal(prefill),
      state.health,
      () => state.accountId,
      () => (state.auth?.user?.id || localStorage.getItem('wb_workspace_id') || 'anon'),
    );
  });
  document.getElementById('selPool').addEventListener('change', async (e) => {
    state.poolId = e.target.value;
    await refreshAllViews();
  });
  document.getElementById('selBasis').addEventListener('change', async (e) => {
    state.basisMode = e.target.value;
    await refreshDashboard();
  });
  document.getElementById('selPeriod').addEventListener('change', async (e) => {
    state.period = e.target.value;
    await refreshDashboard();
  });

  ['fltSearch', 'fltStatus', 'fltSort'].forEach((id) => {
    document.getElementById(id).addEventListener('input', () => renderPositions());
    document.getElementById(id).addEventListener('change', () => renderPositions());
  });

  document.querySelectorAll('.kpi-card').forEach((card) => {
    card.addEventListener('click', () => showKpiFormulaModal(card.dataset.kpi));
  });
}

async function refreshHealth(startup = null) {
  const h = startup?.health ?? await api('/api/health');
  state.health = h;
  if(h.storage_backend==='postgres'){
    for(const id of ['btnManualBackup','btnPreviewRestore','btnCommitRestore','restoreJsonText'])document.getElementById(id)?.classList.add('hidden');
    document.getElementById('restoreOutput').textContent='私人帳本只接受下方預覽及非破壞合併。';
  }
  const ver = h.version || '2.4.2';
  document.title = `Lawrence 期權策略工作台 V${ver}`;
  document.querySelectorAll('.js-app-version').forEach((el) => {
    el.textContent = `V${ver}`;
  });
  document.getElementById('clockBar').textContent =
    `更新時間　紐約 ${h.times.ny.slice(5,16)}　拉斯維加斯 ${h.times.las_vegas.slice(5,16)}`;
}

async function loadSecurityStatus(startup = null) {
  try {
    const sec = startup?.security ?? await api('/api/security/status');
    state.security = sec;
    const badge = document.getElementById('secModeBadge');
    const body = document.getElementById('securityStatusBody');
    if (badge) {
      badge.textContent = sec.isolation_mode === 'PRIVATE_POSTGRES' ? '私人帳本 · PostgreSQL' : sec.isolation_mode === 'MULTI_USER_WORKSPACE' ? '多用戶獨立空間已啟用 ✓' : '本機單人＋支援多空間隔離 ✓';
    }
    if (body) {
      body.innerHTML = `
        <div class="kv-row"><span>版本 / 工作空間代碼</span><span class="mono">V${esc(sec.version)} ｜ ${esc(sec.workspace_id_masked)}</span></div>
        <div class="kv-row"><span>不同使用者／朋友開啟網址資料隔離</span><strong class="val-pos">${sec.isolation_mode === 'PRIVATE_POSTGRES' ? '訪客只看示範帳本，登入後按身份讀取私人帳本' : '每個瀏覽器使用獨立 SQLite 工作空間'}</strong></div>
        <div class="kv-row"><span>Demo / Paper / Live 帳戶分離</span><strong class="val-pos">完全獨立（實盤與模擬盤預設空白，絕不混帳）</strong></div>
        <div class="kv-row"><span>API Key / Token 暴露與自動落單</span><strong class="val-pos">零第三方金鑰暴露｜絕不連接券商自動下單</strong></div>
        <div class="kv-row"><span>資料庫 / LocalStorage / IndexedDB 用途</span><span>${esc(sec.storage_architecture.database)}。瀏覽器儲存 ${esc(sec.storage_architecture.localStorage)}</span></div>
        <div class="alert-item ${sec.render_ephemeral_filesystem ? 'warn' : ''}" style="margin-top:6px;">
          <strong>Render 重啟／重新部署說明：</strong>${esc(sec.storage_architecture.render_restart_impact)}
        </div>
      `;
    }
  } catch (_) {
    // Non-fatal
  }
}

async function saveLocalAutosaveSnapshot() {
  if(state.health?.private_auth_enabled || state.auth?.authenticated) return;
  try {
    const snap = await api('/api/export/json');
    localStorage.setItem(LOCAL_AUTOSAVE_KEY, JSON.stringify({
      saved_at: new Date().toISOString(),
      trade_count: (snap.tables?.trades || []).length,
      snapshot: snap,
    }));
  } catch (_) {
    // Ignore storage quota issues
  }
}

async function checkLocalAutosaveRecovery() {
  if(state.health?.private_auth_enabled || state.auth?.authenticated) return;
  try {
    const raw = localStorage.getItem(LOCAL_AUTOSAVE_KEY);
    if (!raw) return;
    const parsed = JSON.parse(raw);
    const snap = parsed?.snapshot;
    if (!snap || !snap.tables) return;
    const curSnap = await api('/api/export/json');
    const curTrades = (curSnap.tables?.trades || []).length;
    const savedTrades = (snap.tables?.trades || []).length;
    if (savedTrades > curTrades) {
      const banner = document.getElementById('autosaveRecoveryBanner');
      if (banner) banner.classList.remove('hidden');
      document.getElementById('btnOneClickRestoreLocal')?.addEventListener('click', async () => {
        try {
          await api('/api/restore/json/commit', { method: 'POST', body: snap });
          banner.classList.add('hidden');
          showToast('已從本機瀏覽器自動備份快照一鍵還原全部交易記錄！');
          await loadAccounts();
          await refreshAllViews();
        } catch (err) {
          showToast(err.message, true);
        }
      }, { once: true });
      document.getElementById('btnDismissLocalRestore')?.addEventListener('click', () => {
        banner.classList.add('hidden');
      }, { once: true });
    }
  } catch (_) {
    // Ignore malformed localStorage
  }
}

async function loadAccounts(startup = null) {
  const data = startup?.accounts ?? await api('/api/accounts');
  const sel = document.getElementById('selAccount');
  sel.innerHTML = data.accounts.map((a) =>
    `<option value="${esc(a.id)}">[${esc(a.mode)}] ${esc(a.name)} (${esc(a.base_currency)})</option>`
  ).join('');
  if (!data.accounts.some((a) => a.id === state.accountId) && data.accounts.length) {
    state.accountId = data.accounts[0].id;
  }
  sel.value = state.accountId;
}

async function refreshAllViews() {
  await refreshDashboard();
  // switchTab refreshes these panels on entry.
  if(document.getElementById('tab-calendar')?.classList.contains('active')) await refreshCalendarAndReview();
  if(document.getElementById('tab-importexport')?.classList.contains('active')) await refreshImportBatches();
}

async function refreshDashboard(startup = null) {
  const seq=++dashboardSeq; const account=state.accountId;
  const qs = new URLSearchParams({ account_id: state.accountId, period: state.period });
  if (state.poolId) qs.set('pool_id', state.poolId);
  if (state.basisMode) qs.set('basis_mode', state.basisMode);

  const preloaded = startup?.initial === account && state.period === 'ALL' && !state.poolId && !state.basisMode;
  const d = preloaded ? startup.dashboard : await api(`/api/dashboard?${qs.toString()}`);
  if(account!==state.accountId || seq!==dashboardSeq || (state.dashboard?.ledger_version || 0)>d.ledger_version)return;
  clearSizing();
  state.dashboard = d;

  // Populate pool dropdowns
  const poolOpts = '<option value="">全部資金池合計</option>' +
    d.pools.map((p) => `<option value="${esc(p.pool_id)}">${esc(p.name)} (${esc(p.basis_mode)})</option>`).join('');
  const selPool = document.getElementById('selPool');
  selPool.innerHTML = poolOpts;
  if(!d.pools.some(p=>p.pool_id===state.poolId)) state.poolId='';
  selPool.value = state.poolId;

  const poolOnlyOpts = d.pools.map((p) => `<option value="${esc(p.pool_id)}">${esc(p.name)}</option>`).join('');
  const sizingPool = document.getElementById('szPool'), selectedPool = sizingPool.value;
  sizingPool.innerHTML = poolOnlyOpts || '<option value="">尚未建立資金池</option>';
  if (d.pools.some(p=>p.pool_id===selectedPool)) sizingPool.value = selectedPool;
  document.getElementById('impPool').innerHTML = '<option value="">不指定池</option>' + poolOnlyOpts;
  document.getElementById('selParentPool').innerHTML = '<option value="">無（獨立母池）</option>' +
    d.pools.filter((p) => p.pool_mode === 'INDEPENDENT').map((p) => `<option value="${esc(p.pool_id)}">${esc(p.name)}</option>`).join('');

  // Render 4 KPIs
  document.getElementById('kpiUsed').textContent = fmtUsd(d.kpis.used_budget.value);
  const availEl = document.getElementById('kpiAvail');
  availEl.textContent = fmtUsd(d.kpis.available_budget.value);
  availEl.className = `kpi-value mono ${Number(d.kpis.available_budget.value) < 0 ? 'val-neg' : ''}`;

  const realEl = document.getElementById('kpiRealized');
  realEl.textContent = fmtUsd(d.kpis.realized_net_pnl.value, true);
  realEl.className = `kpi-value mono ${pnlClass(d.kpis.realized_net_pnl.value)}`;

  const snapshot = displayQuotes(d);
  renderUnrealized(snapshot);
  // Duplicate sync events should not throw away an in-progress estimate.
  const preview = document.querySelector('#modalBackdrop:not(.hidden) .tp-estimate');
  if (preview) {
    const row = d.trades.find(tr => tr.id === preview.dataset.trade);
    const latest = row && modelFor(row, snapshot);
    if (!latest || latest.days < 0 || latest.basis !== preview.dataset.basis) {
      closeModal();
      showToast('持倉已更新，請按最新資料重新試算。');
    }
  }

  // Render 3 Separated Financial Concepts
  const sp = d.selected_pool;
  document.getElementById('conceptBudgetBody').innerHTML = sp ? `
    <div class="kv-row"><span>所選池</span><strong>${esc(sp.name)}</strong></div>
    <div class="kv-row"><span>分配額（扣緩衝後）</span><span class="mono">${fmtUsd(sp.allocated_amount)}</span></div>
    <div class="kv-row"><span>未平倉預留 / 待成交</span><span class="mono">${fmtUsd(sp.open_reserve)} / ${fmtUsd(sp.working_order_reserve)}</span></div>
    <div class="kv-row"><span>池餘額（已用 ${esc(sp.used_pct)}%）</span><strong class="mono ${Number(sp.pool_balance) < 0 ? 'val-neg' : 'val-pos'}">${fmtUsd(sp.pool_balance)}</strong></div>
    ${sp.weekly_quota ? `<div class="kv-row"><span>每週新增餘額</span><span class="mono">${fmtUsd(sp.weekly_quota.weekly_remaining)} / ${fmtUsd(sp.weekly_quota.weekly_limit_amount)}</span></div>` : ''}
  ` : `
    <div class="kv-row"><span>有效資金池數量</span><span class="mono">${d.pools.length} 個</span></div>
    <div class="kv-row"><span>合計已用預留</span><span class="mono">${fmtUsd(d.kpis.used_budget.value)}</span></div>
    <div class="kv-row"><span>合計可分配餘額</span><strong class="mono">${fmtUsd(d.kpis.available_budget.value)}</strong></div>
    <div class="muted-note">提示：上方切換單一資金池即可檢視專屬週限與明細。</div>
  `;

  const bc = d.book_cash;
  document.getElementById('conceptCashBody').innerHTML = `
    <div class="kv-row"><span>基準幣別帳面現金 (${esc(bc.base_currency)})</span><strong class="mono">${fmtUsd(bc.base_currency_book_cash)}</strong></div>
    <div class="kv-row"><span>已交收 / 未交收現金</span><span class="mono">${fmtUsd(bc.base_currency_settled_cash)} / ${fmtUsd(bc.base_currency_unsettled_cash)}</span></div>
    ${bc.missing_fx_currencies.length ? `<div class="alert-item warn">外幣 ${esc(bc.missing_fx_currencies.join(', '))} 缺匯率，未強行合併</div>` : ''}
    <div class="muted-note">${esc(bc.note)}</div>
  `;

  const bm = d.broker_metrics;
  document.getElementById('conceptBrokerBody').innerHTML = `
    <div class="kv-row"><span>Net Liquidation Value</span><span class="mono">${esc(bm['Net Liquidation Value (NLV)'])}</span></div>
    <div class="kv-row"><span>Available Funds / Buying Power</span><span class="mono">${esc(bm['Available Funds'])} / ${esc(bm['Buying Power'])}</span></div>
    <div class="kv-row"><span>Excess Liquidity / Withdrawable</span><span class="mono">${esc(bm['Excess Liquidity'])} / ${esc(bm['Withdrawable Cash'])}</span></div>
    <div class="muted-note">來源：${esc(bm.source)}｜時間：${esc(bm.as_of)}</div>
  `;

  // Alerts
  const alertsEl = document.getElementById('alertsList');
  alertsEl.innerHTML = d.alerts.length
    ? d.alerts.map((a) => `<div class="alert-item ${esc(a.level)}">${esc(a.text)}</div>`).join('')
    : '<div class="muted-note">目前沒有即將到期、待核對或超額警示。</div>';

  renderPositions();
  renderPoolsPanel(d.pools);
  manage.pools(d.pools);
  const positions=document.getElementById('positionsContainer');
  positions.dataset.source=preloaded ? (startup.stream ? 'sse' : 'startup') : 'api';
  positions.dataset.version=String(d.ledger_version);
}

let quoteDeadline = Infinity, quoteDay = '';
function renderUnrealized(q) {
  quoteDeadline = q.nextCheck;
  quoteDay = q.today;
  const el = document.getElementById('kpiUnrealized');
  el.textContent = q.value == null ? '—' : fmtUsd(q.value, true);
  el.className = `kpi-value mono ${pnlClass(q.value)}`;
  document.getElementById('kpiUnrealizedSub').textContent = q.formula;
}

function checkQuoteAge() {
  if (document.hidden || !state.dashboard || document.body.classList.contains('wb-privacy-concealed')) return;
  const stamp = document.querySelector('#tpAssumption[data-until]');
  if (stamp && Number(stamp.dataset.until) <= Date.now()) {
    stamp.textContent = '原報價已過期，下方只保留假設價格。';
    stamp.className = 'tag-warn';
    delete stamp.dataset.until;
  }
  if (Date.now() < quoteDeadline && todayNY(Date.now()) === quoteDay) return;
  renderUnrealized(displayQuotes(state.dashboard));
  renderPositions();
  if (document.querySelector('#modalBody .quote-details') &&
      !document.getElementById('modalBackdrop').classList.contains('hidden')) showKpiFormulaModal('unrealized_pnl');
}

function showKpiFormulaModal(key) {
  if (!state.dashboard) return;
  const kpi = key === 'unrealized_pnl' ? displayQuotes(state.dashboard) : state.dashboard.kpis[key];
  const titles = {
    used_budget: '已用預算｜公式與明細',
    available_budget: '可分配餘額｜公式與明細',
    realized_net_pnl: '已實現淨盈虧｜公式與明細',
    unrealized_pnl: '未實現盈虧｜公式與明細',
  };
  let extra = '';
  if (key === 'unrealized_pnl' && kpi.items) {
    extra = `<table class="data-table quote-details"><thead><tr><th>標的</th><th>餘量</th><th>狀態／報價</th><th>未實現淨盈虧</th></tr></thead><tbody>` +
      kpi.items.map((it) => `<tr>
        <td>${esc(it.symbol)}</td>
        <td class="mono">${esc(it.remaining_qty)}</td>
        <td>${it.status === 'VALID' ? `${esc(it.mark_price)} (${esc(it.price_basis)})` : esc(it.note)}</td>
        <td class="mono">${it.unrealized_net_pnl !== null ? fmtUsd(it.unrealized_net_pnl, true) : '欠報價（不填 0）'}</td>
      </tr>`).join('') + '</tbody></table>';
  } else if (state.dashboard.selected_pool && (key === 'used_budget' || key === 'available_budget')) {
    const sp = state.dashboard.selected_pool;
    extra = `<p><strong>基數公式：</strong>${esc(sp.basis_formula)}</p>
      <p><strong>餘額公式：</strong>${esc(sp.balance_formula)}</p>
      ${sp.fixed_mode_realized_note ? `<p class="muted-note">${esc(sp.fixed_mode_realized_note)}</p>` : ''}`;
  }
  openModal(titles[key] || '指標明細', `<div class="pos-card"><p class="mono" style="font-size:20px;font-weight:800;">${kpi.value == null ? '—' : fmtUsd(kpi.value, key.includes('pnl'))}</p><p>${esc(kpi.formula)}</p></div>${extra}`);
}

function renderPositions() {
  if (!state.dashboard) return;
  const search = (document.getElementById('fltSearch').value || '').trim().toLowerCase();
  const statusFlt = document.getElementById('fltStatus').value;
  const sortBy = document.getElementById('fltSort').value;

  let list = [...state.dashboard.trades];
  if (search) {
    list = list.filter((t) =>
      `${t.symbol} ${t.strategy_code} ${t.strategy_name} ${(t.tags || []).join(' ')} ${t.id}`.toLowerCase().includes(search)
    );
  }
  if (statusFlt === 'OPEN_GROUP') list = list.filter((t) => ['OPEN', 'PARTIAL'].includes(t.status));
  if (statusFlt === 'CLOSED_GROUP') list = list.filter((t) => !['OPEN', 'PARTIAL'].includes(t.status));
  if (statusFlt === 'NEEDS_REC') list = list.filter((t) => t.needs_reconciliation);

  if (sortBy === 'PNL_DESC') list.sort((a, b) => Number(b.realized_net_pnl) - Number(a.realized_net_pnl));
  if (sortBy === 'PNL_ASC') list.sort((a, b) => Number(a.realized_net_pnl) - Number(b.realized_net_pnl));
  if (sortBy === 'EXPIRY') {
    const rank = t => Number(t.remaining_sets)>0 && t.primary_expiry ? t.primary_expiry : '9999-12-31';
    list.sort((a,b) => rank(a).localeCompare(rank(b)));
  }
  if (sortBy === 'SYMBOL') list.sort((a, b) => a.symbol.localeCompare(b.symbol));

  const container = document.getElementById('positionsContainer');
  if (!list.length) {
    container.innerHTML = '<div class="muted-note">此條件下沒有持倉或交易紀錄。可按「＋ 記一筆交易」或於「匯入／對帳」匯入測試 CSV。</div>';
    return;
  }

  const quotes = displayQuotes(state.dashboard);
  container.innerHTML = list.map((t) => {
    const m = modelFor(t,quotes), lots = quotes.byTrade.get(t.id) || [];
    const known = lots.length && lots.every(lot => lot.status === 'VALID');
    const unreal = known ? lots.reduce((v, lot) => v + Math.round(Number(lot.unrealized_net_pnl)*100), 0)/100 : null;
    const isOpen = Number(t.remaining_sets) > 0;
    const dirTag = t.net_type === 'CREDIT'
      ? `<span class="tag tag-credit">↓ 收錢 CREDIT</span>`
      : `<span class="tag tag-debit">↑ 畀錢 DEBIT</span>`;
    const stTag = isOpen
      ? `<span class="tag tag-info">${esc(t.status)}（餘 ${esc(t.remaining_sets)} 組）</span>`
      : `<span class="tag tag-neutral">${esc(t.status)}</span>`;
    const legsText = (t.legs || []).map((l) => l.asset_class === 'STOCK'
      ? `${l.side} ${l.ratio}股 @${l.strike}`
      : `${l.open_action} ${l.strike}${l.right[0]}${m ? '' : ' ' + (l.expiry || '')}`).join(' ／ ');

    return `
      <article class="pos-card" data-position="${esc(t.id)}">
        <div class="pos-top">
          <div class="pos-title-group">
            <span class="pos-symbol">${esc(t.symbol)}</span>
            ${dirTag}
            ${stTag}
            <span class="tag tag-neutral">${esc(t.strategy_code)}｜${esc(t.strategy_name)}</span>
            ${t.needs_reconciliation ? '<span class="tag tag-danger">⚠️ 待核對</span>' : ''}
          </div>
          <span class="muted-note">${m ? `<b>到期 ${esc(t.primary_expiry)}</b>　` : ''}開倉 ${esc(t.opened_times.trade_date_ny || '')}</span>
        </div>
        <div class="muted-note" style="margin-top:4px;">${esc(legsText)}｜${t.settlement_style === 'CASH_EUROPEAN' ? '歐式現金結算' : '美式實物交收'}</div>
        ${progressMarkup(m)}
        <div class="pos-metrics">
          <div><div class="pos-metric-label">開倉淨價</div><div class="pos-metric-val mono">$${esc(t.open_price)}</div></div>
          <div><div class="pos-metric-label">保守預留</div><div class="pos-metric-val mono">${fmtUsd(t.reserve_amount)}</div></div>
          <div><div class="pos-metric-label">已實現淨盈虧</div><div class="pos-metric-val mono ${pnlClass(t.realized_net_pnl)}">${fmtUsd(t.realized_net_pnl, true)}</div></div>
          <div><div class="pos-metric-label">未實現估算</div><div class="pos-metric-val mono ${pnlClass(unreal)}">${isOpen ? (known ? fmtUsd(unreal, true) : esc(lots.find(l => l.status !== 'VALID')?.note || '待報價')) : '—'}</div></div>
          <div><div class="pos-metric-label">最壞虧損（連開倉費）</div><div class="pos-metric-val mono">${t.worst_loss_with_fees !== null ? fmtUsd(t.worst_loss_with_fees) : '須核對券商'}</div></div>
        </div>
        <div class="pos-actions">
          ${isOpen ? `<button class="btn btn-primary btn-small act-close" data-id="${esc(t.id)}" type="button">部分／全部平倉</button>` : ''}
          ${isOpen ? `<button class="btn btn-secondary btn-small act-roll" data-id="${esc(t.id)}" type="button">Roll 換倉</button>` : ''}
          ${isOpen ? `<button class="btn btn-secondary btn-small act-settle" data-id="${esc(t.id)}" type="button">到期／指派／交貨</button>` : ''}
          ${isOpen && !m ? `<button class="btn btn-small act-quote" data-id="${esc(t.id)}" type="button">更新報價</button>` : ''}
          <button class="btn btn-outline btn-small act-timeline" data-id="${esc(t.id)}" type="button">時間線與覆盤</button>
        </div>
      </article>
    `;
  }).join('');

  container.querySelectorAll('.act-estimate').forEach(b => b.addEventListener('click', () => {
    const tr = state.dashboard?.trades.find(t => t.id === b.closest('[data-position]').dataset.position);
    if (tr) showEstimate(modelFor(tr,displayQuotes(state.dashboard)));
  }));
  container.querySelectorAll('.act-close').forEach((b) => b.addEventListener('click', () => openCloseModal(b.dataset.id)));
  container.querySelectorAll('.act-roll').forEach((b) => b.addEventListener('click', () => openRollModal(b.dataset.id)));
  container.querySelectorAll('.act-settle').forEach((b) => b.addEventListener('click', () => openSettleModal(b.dataset.id)));
  container.querySelectorAll('.act-quote').forEach((b) => b.addEventListener('click', () => openQuoteModal(b.closest('[data-position]').dataset.position)));
  manage.positions(container);
  container.querySelectorAll('.act-timeline').forEach((b) => b.addEventListener('click', () => openTimelineModal(b.dataset.id)));
}

/* ---------- Modals: Open Trade, Close Preview->Confirm, Roll, Settle, Quote, Timeline ---------- */

function openNewTradeModal(prefill = null) {
  const pools = (state.dashboard && state.dashboard.pools) || [];
  const pOpts = '<option value="">不指定池</option>' + pools.map((p) => `<option value="${esc(p.pool_id)}" ${p.pool_id === state.poolId ? 'selected' : ''}>${esc(p.name)}</option>`).join('');
  const sym = prefill ? prefill.symbol : (state.accountId==='ACC_DEMO'?'TEST':'');
  const nt = prefill ? prefill.net_type : 'CREDIT';
  const pr = prefill ? prefill.price : '1.00';
  const sets = prefill ? prefill.sets : '2';
  const fees = prefill ? prefill.total_fees : '2.00';
  const defaultStruct = prefill && prefill.legs
    ? prefill.legs.filter((l) => l.asset_class !== 'STOCK').map((l) => `${l.side === 'SELL' ? 'SHORT' : 'LONG'}_${l.strike}${l.right[0]}`).join('_')
    : 'SHORT_100P_LONG_95P';

  const defaultExp = (prefill && prefill.legs && prefill.legs.find((l) => l.expiry)?.expiry) || getDefaultExpiryNy();
  openModal('記一筆交易（真實／模擬成交入帳）', `
    <form id="frmOpenTrade" class="form-grid">
      <label><span>資金池</span><select name="pool_id">${pOpts}</select></label>
      <label><span>標的 Symbol</span><input name="symbol" value="${esc(sym)}" required /></label>
      <label><span>結構代碼（例 SHORT_100P_LONG_95P）</span><input name="structure" value="${esc(defaultStruct)}" required /></label>
      <label><span>到期日 Expiry（預設未來紐約合約日）</span><input name="expiry" type="date" value="${esc(defaultExp)}" required /></label>
      <label><span>開倉收付方向</span>
        <select name="net_type">
          <option value="CREDIT" ${nt === 'CREDIT' ? 'selected' : ''}>收錢 CREDIT</option>
          <option value="DEBIT" ${nt === 'DEBIT' ? 'selected' : ''}>畀錢 DEBIT</option>
        </select>
      </label>
      <label><span>每股成交淨價 ($)</span><input name="price" type="number" step="0.01" value="${esc(pr)}" required /></label>
      <label><span>組數 Sets</span><input name="sets" type="number" min="1" step="1" value="${esc(sets)}" required /></label>
      <label><span>開倉總費用 ($)</span><input name="total_fees" type="number" step="0.01" value="${esc(fees)}" /></label>
      <label><span>成交時間 (ISO，留空即現時)</span><input name="executed_at" placeholder="2026-10-05T10:10:00-04:00" /></label>
      <label><span>入場原因（選填，免寫長文）</span><input name="entry_reason" placeholder="例：週一符合 SMA250 SOP" /></label>
      <div class="btn-row" style="grid-column:1/-1;">
        <button class="btn btn-primary" type="submit">確認寫入帳本</button>
      </div>
    </form>
  `);

  const openIdemKey = makeIdempotencyKey('open');
  document.getElementById('frmOpenTrade').addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      if(prefill && (fd.get('symbol')!==sym || fd.get('expiry')!==defaultExp || fd.get('structure')!==defaultStruct))
        return showToast('組合已變更，請返回計算機重新核對。',true);
      const legsToSend = prefill && prefill.legs && fd.get('structure') === defaultStruct ? prefill.legs : [];
      const res = await api('/api/trades', {
        method: 'POST',
        headers: { 'X-Idempotency-Key': openIdemKey },
        body: {
          account_id: state.accountId,
          idempotency_key: openIdemKey,
          pool_id: fd.get('pool_id') || null,
          symbol: fd.get('symbol'),
          legs: legsToSend,
          expiry:fd.get('expiry'),
          structure: fd.get('structure'),
          net_type: fd.get('net_type'),
          price: fd.get('price'),
          sets: fd.get('sets'),
          total_fees: fd.get('total_fees') || '0',
          executed_at: fd.get('executed_at') || null,
          notes: { entry_reason: fd.get('entry_reason') || '' },
        },
      });
      if (res.ledger_version) noteLocalCommitVersion(res.ledger_version);
      closeModal();
      showToast(`已入帳 ${res.trade_id}｜開倉淨現金流 ${fmtUsd(res.net_cashflow, true)}`);
      await refreshAllViews();
      await saveLocalAutosaveSnapshot();
    } catch (err) {
      showToast(err.message, true);
    }
  });
}

function openCloseModal(tradeId) {
  const tr = state.dashboard.trades.find((t) => t.id === tradeId);
  if (!tr) return;
  openModal(`部分／全部平倉：${tr.symbol}（現餘 ${tr.remaining_sets} 組）`, `
    <form id="frmCloseTrade" class="form-grid">
      <label><span>平倉組數</span><input name="close_qty" type="number" min="1" max="${esc(tr.remaining_sets)}" step="1" value="1" required /></label>
      <label><span>平倉淨價 ($)</span><input name="close_price" type="number" min="0" step="0.0001" placeholder="按實際成交填寫" required /></label>
      <label><span>平倉費用 ($)</span><input name="total_fees" type="number" min="0" step="0.01" required placeholder="無費用請填 0" /></label>
      <label><span>成交時間 (ISO，留空即現時)</span><input name="executed_at" placeholder="2026-10-07T11:15:00-04:00" /></label>
      <label><span>配對方式</span>
        <select name="match_method">
          <option value="FIFO">預設 FIFO 先入先出</option>
          <option value="SPECIFIC_LOT">券商指定批次</option>
        </select>
      </label>
    </form>
    <div class="btn-row">
      <button id="btnPreviewClose" class="btn btn-secondary" type="button">1. 預覽平倉影響（不寫入）</button>
      <button id="btnConfirmClose" class="btn btn-primary" type="button" disabled>2. 確認寫入真實成交</button>
    </div>
    <div id="closePreviewBox" style="margin-top:12px;"></div>
  `);

  const readForm = () => {
    const fd = new FormData(document.getElementById('frmCloseTrade'));
    return {
      close_qty: fd.get('close_qty'),
      close_price: fd.get('close_price'),
      total_fees: fd.get('total_fees') || '0',
      executed_at: fd.get('executed_at') || null,
      match_method: fd.get('match_method'),
    };
  };

  let reviewed=null;
  const invalidate=()=>{reviewed=null;document.getElementById('btnConfirmClose').disabled=true;};
  document.getElementById('frmCloseTrade').addEventListener('input',invalidate);
  document.getElementById('btnPreviewClose').addEventListener('click', async () => {
    invalidate();
    if (!document.getElementById('frmCloseTrade').reportValidity()) return;
    const submitted=JSON.stringify(readForm());
    const box = document.getElementById('closePreviewBox');
    try {
      const p = await api(`/api/trades/${tradeId}/close-preview`, { method: 'POST', body: readForm() });
      const closeLegsHtml = (p.closing_legs || []).length ? `
        <div style="margin-top:8px;">
          <div style="font-size:12.5px;font-weight:700;margin-bottom:4px;">📋 本次平倉逐腿指示（按實際配對 ${esc(p.matched_qty)} 組計一次，不超過尚餘 ${esc(p.remaining_sets_before)} 組）</div>
          <div class="closing-legs-list">
            ${(p.closing_legs || []).map((l) => `
              <div class="closing-leg-row">
                <div class="closing-leg-main">
                  <strong>${esc(l.symbol)}</strong>
                  <span class="mono">${esc(l.expiry || '—')}</span>
                  <span class="tag tag-info">${esc(l.close_action_zh)} ${esc(l.close_action)}</span>
                  <span class="mono">${esc(l.strike)}${l.right === 'CALL' ? 'C' : (l.right === 'PUT' ? 'P' : '')}</span>
                </div>
                <span class="closing-leg-qty mono">× ${esc(l.total_contracts)} 張</span>
              </div>
            `).join('')}
          </div>
          ${p.combo_order_note ? `<div class="muted-note">${esc(p.combo_order_note)}</div>` : ''}
        </div>
      ` : '';
      box.innerHTML = `
        <div class="sim-banner">${esc(p.label)}</div>
        ${p.over_close_warning ? `<div class="alert-item danger">${esc(p.over_close_warning)}</div>` : ''}
        <div class="pos-card">
          <div class="kv-row"><span>今次毛利 / 淨賺蝕（已扣分攤開倉費 ${fmtUsd(p.allocated_open_fee)}＋平倉費 ${fmtUsd(p.close_fee)}）</span><strong class="mono ${pnlClass(p.this_close_net_pnl)}">${fmtUsd(p.this_close_gross_pnl, true)} ／ ${fmtUsd(p.this_close_net_pnl, true)}</strong></div>
          <div class="kv-row"><span>今次釋放預留額度</span><strong class="mono val-pos">${fmtUsd(p.reserve_released)}</strong></div>
          <div class="kv-row"><span>平倉後尚餘組數 / 剩餘預留</span><span class="mono">${esc(p.remaining_sets_after)} 組 ／ ${fmtUsd(p.reserve_after)}</span></div>
          <div class="kv-row"><span>全段累計已實現淨盈虧</span><strong class="mono ${pnlClass(p.chain_cumulative_realized_pnl)}">${fmtUsd(p.chain_cumulative_realized_pnl, true)}</strong></div>
          ${closeLegsHtml}
        </div>
      `;
      if(JSON.stringify(readForm())!==submitted)return;
      reviewed=submitted;
      document.getElementById('btnConfirmClose').disabled = Boolean(p.over_close_warning);
    } catch (err) {
      box.innerHTML = `<div class="alert-item danger">${esc(err.message)}</div>`;
    }
  });

  const closeIdemKey = makeIdempotencyKey('close');
  document.getElementById('btnConfirmClose').addEventListener('click', async () => {
    if(reviewed!==JSON.stringify(readForm()))return invalidate();
    invalidate();
    try {
      const res = await api(`/api/trades/${tradeId}/close`, {
        method: 'POST',
        headers: { 'X-Idempotency-Key': closeIdemKey },
        body: {
          ...readForm(),
          idempotency_key: closeIdemKey,
          expected_remaining_qty: tr.remaining_sets,
        },
      });
      if (res.ledger_version) noteLocalCommitVersion(res.ledger_version);
      closeModal();
      showToast(`已確認平倉！今次淨盈虧 ${fmtUsd(res.this_close_net_pnl, true)}，尚餘 ${res.remaining_sets_after} 組`);
      await refreshAllViews();
      await saveLocalAutosaveSnapshot();
    } catch (err) {
      showToast(err.message, true);
    }
  });
}

function openRollModal(tradeId) {
  const tr = state.dashboard.trades.find((t) => t.id === tradeId);
  if (!tr) return;
  openModal(`Roll 換倉（分開舊倉平倉與新倉開倉）：${tr.symbol}`, `
    <form id="frmRoll" class="form-grid">
      <label><span>平舊倉組數</span><input name="close_qty" type="number" min="1" value="${esc(tr.remaining_sets)}" required /></label>
      <label><span>舊倉平倉淨價 $（留空則用下方淨差額待分配）</span><input name="close_price" type="number" step="0.01" value="1.50" /></label>
      <label><span>新倉開倉淨價 $</span><input name="new_price" type="number" step="0.01" value="2.20" /></label>
      <label><span>新倉到期日</span><input name="new_expiry" type="date" value="2027-02-19" required /></label>
      <label><span>新倉行使價（單腿或第一短腿）</span><input name="new_strike" type="number" step="0.5" value="95" required /></label>
      <label><span>開平費用各 ($)</span><input name="fees_each" type="number" step="0.01" value="1.00" /></label>
      <div class="btn-row" style="grid-column:1/-1;"><button class="btn btn-primary" type="submit">確認執行 Roll 並串連整段 ID</button></div>
    </form>
  `);
  document.getElementById('frmRoll').addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const newExp = fd.get('new_expiry');
    const newK = fd.get('new_strike');
    const newLegs = (tr.legs || []).map((l, idx) => ({
      asset_class: l.asset_class,
      symbol: tr.symbol,
      expiry: l.asset_class === 'STOCK' ? null : newExp,
      right: l.right,
      strike: idx === 0 ? String(newK) : String(Number(newK) - 5),
      multiplier: l.multiplier,
      ratio: l.ratio,
      side: l.side,
      open_action: l.open_action,
    }));
    try {
      const r = await api(`/api/trades/${tradeId}/roll`, {
        method: 'POST',
        body: {
          close_qty: fd.get('close_qty'),
          close_price: fd.get('close_price') || null,
          new_legs: newLegs,
          new_net_type: tr.net_type,
          new_price: fd.get('new_price') || null,
          close_fees: fd.get('fees_each') || '0',
          open_fees: fd.get('fees_each') || '0',
        },
      });
      closeModal();
      showToast(`Roll 完成（${r.roll_classification}）｜舊倉已實現 ${fmtUsd(r.close_result.this_close_net_pnl, true)}｜整段累計現金流 ${fmtUsd(r.chain_summary.cumulative_net_cashflow, true)}`);
      await refreshAllViews();
    } catch (err) {
      showToast(err.message, true);
    }
  });
}

function openSettleModal(tradeId) {
  const tr = state.dashboard.trades.find((t) => t.id === tradeId);
  if (!tr) return;
  openModal(`結算／到期／接貨／交貨：${tr.symbol}`, `
    <p class="muted-note">交割口徑：<strong>${tr.settlement_style === 'CASH_EUROPEAN' ? '歐式現金結算（如 XSP，絕不新增正股）' : '美式實物交收（Put 被指派淨權利金扣入接貨成本；Call 被指派併入售股收入，權利金只計一次）'}</strong></p>
    <form id="frmSettle" class="form-grid">
      <label><span>結算事件類型</span>
        <select name="event_type">
          <option value="WORTHLESS">到期作廢（Worthless @ $0）</option>
          <option value="ASSIGNMENT">被指派（接貨／交貨）</option>
          <option value="CASH_SETTLEMENT">現金結算（指數期權）</option>
        </select>
      </label>
      <label><span>結算指數／正股價（現金結算必填）</span><input name="underlying_price" type="number" step="0.01" placeholder="選填" /></label>
      <label><span>事件日期 (NY)</span><input name="event_date" type="date" /></label>
      <label><span>確認來源</span>
        <select name="confirmed_by"><option value="USER">用戶確認</option><option value="BROKER">券商結算通知</option></select>
      </label>
      <div class="btn-row" style="grid-column:1/-1;"><button class="btn btn-primary" type="submit">確認結算</button></div>
    </form>
  `);
  document.getElementById('frmSettle').addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      const res = await api(`/api/trades/${tradeId}/settle`, {
        method: 'POST',
        body: {
          event_type: fd.get('event_type'),
          confirmed_by: fd.get('confirmed_by'),
          event_date: fd.get('event_date') || null,
          underlying_price: fd.get('underlying_price') || null,
        },
      });
      closeModal();
      showToast(`結算完成（${res.event_type}）：${res.note || '已更新帳本'}`);
      await refreshAllViews();
    } catch (err) {
      showToast(err.message, true);
    }
  });
}

function openQuoteModal(tradeId) {
  const t = state.dashboard?.trades.find(row => row.id === tradeId);
  if (!t) return;
  const {symbol, contract_key} = t;
  const width = spreadWidth(t);
  const combo = t.legs.length > 1;
  const desc = t.legs.map(l => l.asset_class === 'STOCK' ? `${l.side} ${l.ratio}股` :
    `${l.open_action} ${l.strike}${l.right?.[0] || ''}`).join(' / ');
  openModal(`更新報價 · ${symbol} ${t.primary_expiry || ''}`, `
    <p>${esc(desc)}</p>
    <p class="muted-note">${combo ? '請用整個組合嘅現價，唔好填單一腿、指數或總市值。' : '請用單位報價。'}只填最新報價，系統以輸入時間計，15 分鐘後停止顯示止賺進度。${modelFor(t,displayQuotes(state.dashboard))?.days >= 0 ? '舊價可用「試算平倉」。' : ''}</p>
    <form id="frmQuote" class="form-grid">
      <label class="wb-full"><span>報價方式</span><select name="price_basis">
        <option value="MARK">直接填${combo?'組合':''}參考價</option>
        <option value="MID">買賣中間價 MID</option><option value="BID">買價 BID</option><option value="ASK">賣價 ASK</option>
      </select></label>
      <label class="wb-full"><span>${combo?'組合':''}參考價（美元，填正數或 0）</span><input name="mark_price" type="number" inputmode="decimal" min="0" step="0.0001" required /></label>
      <label><span>買價 Bid</span><input name="bid" type="number" inputmode="decimal" min="0" step="0.0001" /></label>
      <label><span>賣價 Ask</span><input name="ask" type="number" inputmode="decimal" min="0" step="0.0001" /></label>
      <label class="wb-full"><span>來源</span><input name="source" value="手動更新" /></label>
      <div class="btn-row wb-full"><button class="btn btn-primary" type="submit">更新並重算未實現</button></div>
    </form>
  `);
  const form = document.getElementById('frmQuote');
  const {price_basis, mark_price, bid, ask} = form.elements;
  function mode() {
    for (const input of [mark_price, bid, ask]) {
      const visible = (input === mark_price) === (price_basis.value === 'MARK');
      input.required = visible;
      input.disabled = !visible;
      input.parentElement.classList.toggle('hidden', !visible);
    }
  }
  price_basis.onchange = mode;
  mode();
  form.addEventListener('submit', async e => {
    e.preventDefault();
    const current = state.dashboard?.trades.find(tr => tr.id === tradeId);
    if (current?.contract_key !== contract_key || !(Number(current.remaining_sets) > 0)) {
      closeModal();
      return showToast('持倉已變更，請重新核對。', true);
    }
    const fields = Object.fromEntries(new FormData(form));
    const prices = price_basis.value === 'MARK' ? [units(fields.mark_price)] : [units(fields.bid), units(fields.ask)];
    if (prices.some(n => n == null || (width && n > width))) {
      return showToast(width ? `請核對組合報價，價差闊度為 ${fmtUsd(width / 10000)}。` : '請核對報價。',true);
    }
    if (prices.length === 2 && prices[0] > prices[1]) return showToast('買價不可高過賣價。',true);
    const button = form.querySelector('button');
    button.disabled = true;
    try {
      await api('/api/quotes', {method:'POST', body:{symbol, contract_key, ...fields}});
      if (form.isConnected) closeModal();
      showToast('已更新參考價，未有任何成交');
      await refreshDashboard();
    } catch (err) {
      showToast(err.message, true);
    } finally { button.disabled = false; }
  });
}

async function openTimelineModal(tradeId) {
  const tl = await api(`/api/trades/${tradeId}`);
  const rev = tl.review || {};
  const execRows = tl.executions.map((e) => `
    <tr>
      <td>${esc(e.action)}</td>
      <td class="mono">${esc(e.times.ny)}</td>
      <td class="mono">${esc(e.qty)} @ $${esc(e.price)}</td>
      <td class="mono">${fmtUsd(e.net_cashflow, true)}</td>
      <td class="mono">${fmtUsd(e.total_fees)}</td>
    </tr>
  `).join('');

  openModal(`交易時間線與覆盤：${tl.trade.symbol} (${tl.trade.id})`, `
    <div class="pos-card" style="margin-bottom:10px;">
      <div class="kv-row"><span>整段鏈條 (${esc(tl.chain.chain_type)}｜${tl.chain.trade_count} 筆)</span><span class="mono">${esc(tl.chain.root_trade_id)}</span></div>
      <div class="kv-row"><span>整段累計淨現金流</span><span class="mono">${fmtUsd(tl.chain.cumulative_net_cashflow, true)}</span></div>
      <div class="kv-row"><span>整段累計已實現淨盈虧</span><strong class="mono ${pnlClass(tl.chain.cumulative_realized_net_pnl)}">${fmtUsd(tl.chain.cumulative_realized_net_pnl, true)}</strong></div>
      <p class="muted-note">${esc(tl.chain.note)}</p>
    </div>
    <h4>成交事件時間線</h4>
    <table class="data-table"><thead><tr><th>動作</th><th>紐約時間</th><th>量 @ 價</th><th>淨現金流</th><th>費用</th></tr></thead><tbody>${execRows}</tbody></table>
    <h4 style="margin-top:14px;">快速覆盤紀錄（選填，不迫寫長文）</h4>
    <form id="frmReview" class="form-grid compact-grid">
      <label><span>有否跟足課堂 SOP</span>
        <select name="followed_sop">
          <option value="">未填寫</option>
          <option value="true" ${rev.followed_sop === 1 ? 'selected' : ''}>是（跟足 SOP）</option>
          <option value="false" ${rev.followed_sop === 0 ? 'selected' : ''}>否（有違規／例外）</option>
        </select>
      </label>
      <label><span>情緒／狀態</span><input name="emotion" value="${esc(rev.emotion || '')}" placeholder="例：平靜／FOMO" /></label>
      <label><span>違規或例外原因</span><input name="violation_reason" value="${esc(rev.violation_reason || '')}" /></label>
      <label><span>離場原因／下次改善</span><input name="next_improvement" value="${esc(rev.next_improvement || '')}" /></label>
      <div class="btn-row" style="grid-column:1/-1;"><button class="btn btn-primary" type="submit">儲存覆盤</button></div>
    </form>
  `);
  document.getElementById('frmReview').addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const sopVal = fd.get('followed_sop');
    await api(`/api/trades/${tradeId}/review`, {
      method: 'PUT',
      body: {
        followed_sop: sopVal === '' ? null : sopVal === 'true',
        emotion: fd.get('emotion'),
        violation_reason: fd.get('violation_reason'),
        next_improvement: fd.get('next_improvement'),
      },
    });
    closeModal();
    showToast('已儲存覆盤紀錄');
    await refreshCalendarAndReview();
  });
}

/* ---------- Capital Pools & Position Sizer ---------- */

function renderPoolsPanel(pools) {
  const el = document.getElementById('poolsList');
  if (!pools.length) {
    el.innerHTML = '<div class="muted-note">此戶口尚未建立資金池；可按右上角「套用舊表範本」或於下方自訂新增。</div>';
    return;
  }
  el.innerHTML = pools.map((p) => `
    <div class="pool-card">
      <div class="pos-top">
        <strong>${esc(p.name)}</strong>
        <span class="tag ${p.is_overrun ? 'tag-danger' : 'tag-info'}">${esc(p.pool_mode)}｜${esc(p.basis_mode)}</span>
      </div>
      <div class="kv-row" style="margin-top:6px;"><span>分配額 (${esc(p.allocation_pct)}%)</span><span class="mono">${fmtUsd(p.allocated_amount)}</span></div>
      <div class="kv-row"><span>未平倉預留 / 待成交</span><span class="mono">${fmtUsd(p.open_reserve)} / ${fmtUsd(p.working_order_reserve)}</span></div>
      <div class="kv-row"><span>池餘額（已用 ${esc(p.used_pct)}%）</span><strong class="mono ${p.is_overrun ? 'val-neg' : 'val-pos'}">${fmtUsd(p.pool_balance)}</strong></div>
      ${p.weekly_quota ? `<div class="kv-row"><span>每週新增額（${esc(p.weekly_quota.weekly_limit_pct)}%）</span><span class="mono">餘 ${fmtUsd(p.weekly_quota.weekly_remaining)} / ${fmtUsd(p.weekly_quota.weekly_limit_amount)}</span></div>` : ''}
      ${p.overrun_warning ? `<div class="alert-item danger" style="margin-top:6px;">${esc(p.overrun_warning)}</div>` : ''}
      ${p.dynamic_sizing_paused ? `<div class="alert-item warn" style="margin-top:6px;">⚠️ 動態模式有欠報價，暫停新開套數結論</div>` : ''}
      <div class="muted-note" style="margin-top:6px;">${esc(p.basis_formula)}</div>
    </div>
  `).join('');
}

function bindCapitalForms() {
  document.getElementById('btnApplyOldSheet').addEventListener('click', async () => {
    try {
      const r = await api('/api/pools/old-sheet-templates', {
        method: 'POST',
        body: { account_id: state.accountId, lazy_capital: '100000', advanced_capital: '100000', basis_mode: 'FIXED' },
      });
      showToast(r.note);
      await refreshDashboard();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById('formCreatePool').addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      await api('/api/pools', {
        method: 'POST',
        body: {
          account_id: state.accountId,
          name: fd.get('name'),
          pool_mode: fd.get('pool_mode'),
          parent_pool_id: fd.get('parent_pool_id') || null,
          initial_capital: fd.get('initial_capital') || '0',
          cash_buffer: fd.get('cash_buffer') || '0',
          allocation_pct: pctRatio(fd.get('allocation_pct')) || '1.0',
          weekly_limit_pct: pctRatio(fd.get('weekly_limit_pct')),
          basis_mode: fd.get('basis_mode'),
          max_single_trade_amount: fd.get('cap_type') === 'pct' ? null : fd.get('max_single_trade_amount') || null,
          max_single_trade_pct: fd.get('cap_type') === 'pct' ? pctRatio(fd.get('max_single_trade_amount')) : null,
        },
      });
      e.target.reset();
      showToast('已建立資金池');
      await refreshDashboard();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById('formSizer').addEventListener('input', clearSizing);
  document.getElementById('formSizer').addEventListener('submit', async (e) => {
    const request = ++sizingSeq;
    e.preventDefault();
    const fd = new FormData(e.target);
    const out = document.getElementById('sizerOutput');
    try {
      const r = await api('/api/pools/size', {
        method: 'POST',
        body: {
          pool_id: fd.get('pool_id'),
          requested_sets: Number(fd.get('requested_sets')),
          reserve_per_set: fd.get('reserve_per_set'),
          worst_loss_per_set_ex_fees: fd.get('worst_loss_per_set_ex_fees'),
          fee_per_set: fd.get('fee_per_set') || '0',
          fixed_ticket_fee: fd.get('fixed_ticket_fee') || '0',
          symbol: fd.get('symbol') || 'XSP',
          is_non_standard_or_unbounded: fd.get('is_non_standard_or_unbounded') === 'on',
          basis_mode_override: state.basisMode || null,
        },
      });
      if (request !== sizingSeq) return;
      if (r.sizing_blocked) {
        out.innerHTML = `<div class="alert-item danger" style="margin-top:10px;"><strong>${esc(r.authority_label)}</strong><br/>${esc(r.block_reason)}</div>`;
        return;
      }
      out.innerHTML = `
        <div class="pos-card" style="margin-top:10px;">
          <div class="tag tag-warn" style="margin-bottom:6px;">${esc(r.authority_label)}</div>
          <div class="kv-row"><span>可開上限組數（各限制最小值）</span><strong class="mono" style="font-size:18px;color:var(--accent);">${r.max_allowed_sets} 組</strong></div>
          <div class="kv-row"><span>輸入 ${r.requested_sets} 組預留 / 連費最壞虧損</span><span class="mono">${fmtUsd(r.requested_reserve)} / ${fmtUsd(r.requested_worst_loss_with_fees)}</span></div>
          <div class="kv-row"><span>池餘額：交易前 → 交易後</span><span class="mono">${fmtUsd(r.pool_balance_before)} → ${fmtUsd(r.pool_balance_after)}</span></div>
          ${r.weekly_remaining_before !== null ? `<div class="kv-row"><span>週額度：交易前 → 交易後</span><span class="mono">${fmtUsd(r.weekly_remaining_before)} → ${fmtUsd(r.weekly_remaining_after)}</span></div>` : ''}
          ${(r.warnings || []).map((w) => `<div class="alert-item danger" style="margin-top:6px;">${esc(w)}</div>`).join('')}
          <table class="data-table"><thead><tr><th>限制項目</th><th>可用額</th><th>每組</th><th>上限</th></tr></thead><tbody>
            ${r.constraints.map((c) => `<tr><td>${esc(c.name)}</td><td class="mono">${fmtUsd(c.available)}</td><td class="mono">${fmtUsd(c.per_set)}</td><td class="mono"><strong>${c.max_sets}</strong></td></tr>`).join('')}
          </tbody></table>
        </div>
      `;
    } catch (err) {
      if (request !== sizingSeq) return;
      out.innerHTML = `<div class="alert-item danger">${esc(err.message)}</div>`;
    }
  });

  document.getElementById('formBrokerMetrics').addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      await api(`/api/accounts/${state.accountId}/broker-metrics`, {
        method: 'PUT',
        body: {
          nlv: fd.get('nlv') || null,
          available_funds: fd.get('available_funds') || null,
          buying_power: fd.get('buying_power') || null,
          excess_liquidity: fd.get('excess_liquidity') || null,
          source: fd.get('source') || '手動更新',
          as_of: new Date().toISOString(),
        },
      });
      showToast('已更新券商參考數字');
      await refreshDashboard();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById('formCashEntry').addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      await api('/api/cash', {
        method: 'POST',
        body: {
          account_id: state.accountId,
          entry_type: fd.get('entry_type'),
          amount: fd.get('amount'),
          currency: fd.get('currency') || 'USD',
          description: fd.get('description') || '',
        },
      });
      e.target.reset();
      showToast('已寫入帳面現金流水（與交易盈虧分列）');
      await refreshDashboard();
    } catch (err) {
      showToast(err.message, true);
    }
  });
}

/* ---------- Strategies Coverage S01-S14 & Rule Cards L1-L8 ---------- */

async function loadStrategiesAndRules(startup = null) {
  const data = startup?.coverage ?? await api('/api/strategies/coverage');
  state.strategies = data.strategies;
  state.ruleCards = data.rule_cards;

  if (!window._ocInited) {
    window._ocInited = true;
    initOrderCheck(
      state.strategies,
      (prefill) => openNewTradeModal(prefill),
      state.health,
      () => state.accountId,
      () => (state.auth?.user?.id || localStorage.getItem('wb_workspace_id') || 'anon'),
    );
  }

  document.getElementById('strategyCoverageList').innerHTML = data.strategies.map((s) => `
    <div class="coverage-card">
      <div class="pos-top">
        <div><span class="tag ${s.is_tutor_grid ? 'tag-info' : 'tag-warn'}">${esc(s.id)}</span> <strong>${esc(s.name_zh)}</strong></div>
        <span class="tag tag-neutral">${esc(s.excel_cell)}</span>
      </div>
      <div class="muted-note" style="margin:4px 0;">${esc(s.category)}｜${esc(s.iv_hint)}</div>
      <p style="margin:6px 0;"><strong>風險與結構：</strong>${esc(s.risk_summary)}</p>
      <p style="margin:4px 0;" class="muted-note"><strong>資金佔用：</strong>${esc(s.reserve_rule)}</p>
      <div class="pos-top" style="margin-top:8px;">
        <span class="muted-note mono">測試 ID：${esc((s.test_ids || []).join(', '))}｜已記 ${s.logged_trade_count} 筆｜教學/模擬/記帳/驗證：✓</span>
        <button class="btn btn-small btn-try-strat" data-id="${esc(s.id)}" type="button">載入模擬核對</button>
      </div>
    </div>
  `).join('');

  document.querySelectorAll('.btn-try-strat').forEach((btn) => {
    btn.addEventListener('click', () => {
      loadStrategyIntoOrderCheck(btn.dataset.id);
      switchTab('ordercheck');
    });
  });

  document.getElementById('ruleCardsList').innerHTML = data.rule_cards.map((c) => `
    <div class="rule-card">
      <div class="pos-top">
        <strong>${esc(c.title)}</strong>
        <span class="tag tag-neutral">${esc(c.version)}</span>
      </div>
      <div class="muted-note" style="margin:4px 0;">來源：${esc(c.source_ref)}</div>
      ${Object.entries(c.class_defaults || {}).map(([k, v]) => `
        <div class="kv-row"><span>${esc(k)}</span><span>${esc(Array.isArray(v) ? v.join(' / ') : v)}</span></div>
      `).join('')}
      <div class="muted-note" style="margin-top:6px;">個人改動：${esc(Object.keys(c.personal_overrides || {}).length ? JSON.stringify(c.personal_overrides) : '未覆寫（沿用課堂預設）')}</div>
    </div>
  `).join('');
}

/* ---------- Calendar & Dual-Tier Review ---------- */

async function refreshCalendarAndReview() {
  const yr = document.getElementById('calYear').value || '2026';
  const qs = new URLSearchParams({ account_id: state.accountId, year: yr });
  if (state.poolId) qs.set('pool_id', state.poolId);
  const [cal, rev] = await Promise.all([
    api(`/api/calendar?${qs.toString()}`),
    api(`/api/review?${qs.toString()}`),
  ]);

  document.getElementById('calendarSummary').innerHTML = `
    <div class="pos-card">
      <div class="kv-row"><span>期間已實現淨盈虧</span><strong class="mono ${pnlClass(cal.period_realized_net_pnl)}">${fmtUsd(cal.period_realized_net_pnl, true)}</strong></div>
      <div class="kv-row"><span>${esc(cal.year)} 年初至今 YTD</span><strong class="mono ${pnlClass(cal.ytd_realized_net_pnl)}">${fmtUsd(cal.ytd_realized_net_pnl, true)}</strong></div>
      <div class="kv-row"><span>期間已分攤開平總費用</span><span class="mono">${fmtUsd(cal.period_realized_fees)}</span></div>
    </div>
  `;

  document.getElementById('monthlyStatementTable').innerHTML = cal.monthly.length ? `
    <table class="data-table"><thead><tr><th>已實現月份</th><th>已實現淨盈虧</th></tr></thead><tbody>
      ${cal.monthly.map((m) => `<tr><td class="mono">${esc(m.month)}</td><td class="mono ${pnlClass(m.realized_net_pnl)}">${fmtUsd(m.realized_net_pnl, true)}</td></tr>`).join('')}
    </tbody></table>
    <h4 style="margin-top:12px;">每日已實現明細</h4>
    <table class="data-table"><thead><tr><th>交易日 (NY)</th><th>當日已實現淨盈虧</th></tr></thead><tbody>
      ${cal.daily.map((d) => `<tr><td class="mono">${esc(d.date)}</td><td class="mono ${pnlClass(d.realized_net_pnl)}">${fmtUsd(d.realized_net_pnl, true)}</td></tr>`).join('')}
    </tbody></table>
  ` : '<p class="muted-note">暫無已實現平倉月份紀錄。</p>';

  document.getElementById('firstOpenMonthTable').innerHTML = cal.by_first_open_month.length ? `
    <table class="data-table"><thead><tr><th>首次開倉月份</th><th>歸屬已實現淨盈虧</th></tr></thead><tbody>
      ${cal.by_first_open_month.map((m) => `<tr><td class="mono">${esc(m.first_open_month)}</td><td class="mono ${pnlClass(m.realized_net_pnl)}">${fmtUsd(m.realized_net_pnl, true)}</td></tr>`).join('')}
    </tbody></table>
  ` : '<p class="muted-note">暫無資料。</p>';

  const renderTier = (t) => `
    <div class="pos-card" style="margin-bottom:10px;">
      <strong>${esc(t.level)}</strong>
      <div class="kv-row" style="margin-top:6px;"><span>已完成樣本量 / 總筆數</span><span class="mono">${t.sample_size} / ${t.total_units_including_open}</span></div>
      <div class="kv-row"><span>勝率（勝 / 負 / 平）</span><span class="mono">${t.win_rate_pct !== null ? `${t.win_rate_pct}%` : '—'} (${t.win_count}/${t.loss_count}/${t.breakeven_count})</span></div>
      <div class="kv-row"><span>平均賺 / 平均蝕 / 盈虧比</span><span class="mono">${fmtUsd(t.avg_win, true)} / ${fmtUsd(t.avg_loss, true)} / ${esc(t.payoff_ratio ?? '—')}</span></div>
      <div class="kv-row"><span>Profit Factor / 每筆平均淨盈虧</span><span class="mono">${esc(t.profit_factor ?? '—')} / ${fmtUsd(t.avg_net_pnl, true)}</span></div>
      <div class="kv-row"><span>最長連蝕 / 已實現曲線回撤</span><span class="mono">${t.max_consecutive_losses} 次 / ${fmtUsd(t.max_realized_curve_drawdown)}</span></div>
      <div class="kv-row"><span>守 SOP 比例（分母 / 缺失）</span><span class="mono">${t.sop_adherence_pct !== null ? `${t.sop_adherence_pct}%` : '—'} (${t.sop_denominator} / 缺 ${t.sop_missing_count})</span></div>
      <div class="muted-note" style="margin-top:4px;">${esc(t.drawdown_label)}</div>
    </div>
  `;
  document.getElementById('reviewTiers').innerHTML = renderTier(rev.trade_level) + renderTier(rev.chain_level);

  const compEntries = [
    ['按資金池（懶人／進階）', rev.comparisons.by_pool_group],
    ['按標的（XSP／SPY 等）', rev.comparisons.by_symbol],
    ['按策略', rev.comparisons.by_strategy],
    ['按入場 |Delta|', rev.comparisons.by_entry_delta],
    ['按 DTE', rev.comparisons.by_entry_dte],
    ['按有否跟 SOP', rev.comparisons.by_sop_adherence],
  ];
  document.getElementById('reviewComparisons').innerHTML = compEntries.map(([title, rows]) => `
    <details style="margin-top:6px;"><summary style="cursor:pointer;font-size:13px;">${esc(title)} (${rows.length})</summary>
      <table class="data-table"><thead><tr><th>組別</th><th>已完成數</th><th>勝率</th><th>累計淨盈虧</th></tr></thead><tbody>
        ${rows.map((r) => `<tr><td>${esc(r.group)}</td><td class="mono">${r.sample_size}</td><td class="mono">${r.win_rate_pct !== null ? `${r.win_rate_pct}%` : '—'}</td><td class="mono ${pnlClass(r.total_realized_net_pnl)}">${fmtUsd(r.total_realized_net_pnl, true)}</td></tr>`).join('')}
      </tbody></table>
    </details>
  `).join('');
}

/* ---------- Import, Reconcile, Export & JSON Restore ---------- */

function bindImportExport() {
  document.getElementById('btnRefreshCal').addEventListener('click', refreshCalendarAndReview);

  document.getElementById('btnLoadDemoCsv').addEventListener('click', () => {
    document.getElementById('impFormat').value = 'GENERIC_CSV';
    document.getElementById('impCsvText').value = DEMO_T01_T03_CSV;
    const demoPool = (state.dashboard?.pools || []).find((p) => p.pool_id === 'POOL_DEMO_10K');
    if (demoPool) document.getElementById('impPool').value = demoPool.pool_id;
    showToast('已載入第 7 節 T01–T03 通用測試 CSV（TEST 示範代碼）');
  });

  document.getElementById('impFile').addEventListener('change', async (e) => {
    const f = e.target.files && e.target.files[0];
    if (!f) return;
    document.getElementById('impCsvText').value = await f.text();
  });

  document.getElementById('btnPreviewImport').addEventListener('click', async () => {
    const box = document.getElementById('importPreviewArea');
    try {
      const r = await api('/api/import/csv/preview', {
        method: 'POST',
        body: {
          account_id: state.accountId,
          format_type: document.getElementById('impFormat').value,
          csv_text: document.getElementById('impCsvText').value,
        },
      });
      box.innerHTML = `
        <div class="pos-card" style="margin-top:10px;">
          <div class="pos-top"><strong>匯入預覽結果</strong><span class="tag tag-neutral">${esc(r.note)}</span></div>
          <div style="margin:6px 0;display:flex;flex-wrap:wrap;gap:6px;">
            <span class="tag tag-credit">新增 ${r.counts.NEW}</span>
            <span class="tag tag-neutral">重複略過 ${r.counts.DUPLICATE}</span>
            <span class="tag tag-warn">疑似重複 ${r.counts.SUSPECT_DUPLICATE}</span>
            <span class="tag tag-danger">衝突 ${r.counts.CONFLICT}</span>
            <span class="tag tag-warn">待配對 ${r.counts.UNMATCHED}</span>
            <span class="tag tag-danger">錯誤 ${r.counts.ERROR}</span>
          </div>
          <table class="data-table"><thead><tr><th>行</th><th>狀態</th><th>標的／動作</th><th>說明</th></tr></thead><tbody>
            ${r.rows.map((row) => `<tr><td class="mono">${row.row_num}</td><td>${esc(row.status)}</td><td class="mono">${esc(row.normalized?.symbol || '')} ${esc(row.normalized?.action || '')}</td><td>${esc(row.reason)}</td></tr>`).join('')}
          </tbody></table>
        </div>
      `;
    } catch (err) {
      box.innerHTML = `<div class="alert-item danger">${esc(err.message)}</div>`;
    }
  });

  document.getElementById('btnCommitImport').addEventListener('click', async () => {
    try {
      const r = await api('/api/import/csv/commit', {
        method: 'POST',
        body: {
          account_id: state.accountId,
          pool_id: document.getElementById('impPool').value || null,
          format_type: document.getElementById('impFormat').value,
          csv_text: document.getElementById('impCsvText').value,
        },
      });
      showToast(`匯入完成（批次 ${r.batch_id}）：成功寫入 ${r.imported_count} 筆，略過 ${r.skipped_count} 筆`);
      await refreshAllViews();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById('formReconcile').addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const out = document.getElementById('reconcileOutput');
    try {
      const r = await api('/api/reconcile', {
        method: 'POST',
        body: {
          account_id: state.accountId,
          reconcile_date: fd.get('reconcile_date') || null,
          broker_cash: fd.get('broker_cash') || null,
          broker_fees: fd.get('broker_fees') || null,
          broker_realized_pnl: fd.get('broker_realized_pnl') || null,
        },
      });
      out.innerHTML = `
        <div class="pos-card" style="margin-top:10px;">
          <div class="pos-top"><strong>對帳結果（${esc(r.reconcile_date_ny)}）</strong><span class="tag ${r.status === 'MATCHED' ? 'tag-credit' : 'tag-danger'}">${esc(r.status)}</span></div>
          <div class="kv-row"><span>帳面現金 / 差異</span><span class="mono">${fmtUsd(r.app_cash)} ／ ${r.cash_diff !== null ? fmtUsd(r.cash_diff, true) : '未填券商數'}</span></div>
          <div class="kv-row"><span>帳面累計費用 / 已實現盈虧</span><span class="mono">${fmtUsd(r.app_fees)} ／ ${fmtUsd(r.app_realized_pnl, true)}</span></div>
          ${r.discrepancies.length ? r.discrepancies.map((d) => `<div class="alert-item danger">${esc(d)}</div>`).join('') : '<div class="alert-item">所有核對項目一致！</div>'}
          <p class="muted-note">${esc(r.note)}</p>
        </div>
      `;
    } catch (err) {
      out.innerHTML = `<div class="alert-item danger">${esc(err.message)}</div>`;
    }
  });

  document.getElementById('btnExportCsv').addEventListener('click', async () => {
    const csvText = await api(`/api/export/csv?account_id=${encodeURIComponent(state.accountId)}`);
    downloadTextFile(`options_workbench_${state.accountId}.csv`, csvText, 'text/csv;charset=utf-8');
    showToast('已匯出防公式注入之 UTF-8 CSV');
  });

  document.getElementById('btnExportJson').addEventListener('click', async () => {
    const snap = await api('/api/export/json');
    const txt = JSON.stringify(snap, null, 2);
    document.getElementById('restoreJsonText').value = txt;
    downloadTextFile(`options_workbench_backup_v2.json`, txt, 'application/json;charset=utf-8');
    showToast('已匯出版本化 JSON 備份（亦已載入下方還原區以便測試）');
  });

  document.getElementById('btnManualBackup').addEventListener('click', async () => {
    const r = await api('/api/backup', { method: 'POST' });
    showToast(`已建立本機 SQLite 備份：${r.backup_path}`);
  });

  document.getElementById('btnPreviewRestore').addEventListener('click', async () => {
    const box = document.getElementById('restoreOutput');
    try {
      const payload = JSON.parse(document.getElementById('restoreJsonText').value);
      const r = await api('/api/restore/json/preview', { method: 'POST', body: payload });
      box.innerHTML = `
        <div class="pos-card" style="margin-top:10px;">
          <div class="sim-banner">還原預覽（未寫入）｜備份版本 ${esc(r.backup_schema_version)}｜${esc(r.warning)}</div>
          <div class="kv-row"><span>匯入戶口數 / 交易數 / 成交數</span><span class="mono">${r.incoming_counts.accounts} / ${r.incoming_counts.trades} / ${r.incoming_counts.executions}</span></div>
          <div class="kv-row"><span>現有戶口數 / 交易數 / 成交數</span><span class="mono">${r.current_counts.accounts} / ${r.current_counts.trades} / ${r.current_counts.executions}</span></div>
        </div>
      `;
    } catch (err) {
      box.innerHTML = `<div class="alert-item danger">JSON 解析或預覽失敗：${esc(err.message)}</div>`;
    }
  });

  document.getElementById('btnCommitRestore').addEventListener('click', async () => {
    const box = document.getElementById('restoreOutput');
    try {
      const payload = JSON.parse(document.getElementById('restoreJsonText').value);
      const r = await api('/api/restore/json/commit', { method: 'POST', body: payload });
      box.innerHTML = `
        <div class="alert-item ${r.verification_passed ? '' : 'danger'}" style="margin-top:10px;">
          <strong>還原完成！</strong> 逐戶口比對（現金、持倉、交易數、已實現、預留）：<strong>${r.verification_passed ? '完全一致 ✓' : '出現差異 ✕'}</strong>
          <div class="muted-note">還原前自動備份：${esc(r.pre_restore_backup || '無')}</div>
        </div>
      `;
      showToast('版本化 JSON 還原及對帳驗證完成');
      await loadAccounts();
      await refreshAllViews();
    } catch (err) {
      box.innerHTML = `<div class="alert-item danger">${esc(err.message)}</div>`;
    }
  });
}

async function refreshImportBatches() {
  const data = await api(`/api/import/batches?account_id=${encodeURIComponent(state.accountId)}`);
  const el = document.getElementById('importBatchesList');
  if (!data.batches.length) {
    el.innerHTML = '<div class="muted-note">尚未有 CSV 匯入批次。</div>';
    return;
  }
  el.innerHTML = data.batches.map((b) => `
    <div class="pos-card" style="margin-top:8px;">
      <div class="pos-top">
        <span class="mono"><strong>${esc(b.id)}</strong> (${esc(b.format_type)})</span>
        <span class="tag ${b.status === 'IMPORTED' ? 'tag-credit' : 'tag-neutral'}">${esc(b.status)}</span>
      </div>
      <div class="muted-note" style="margin:4px 0;">${esc(b.created_at)}｜${esc(b.summary_json)}</div>
      ${b.status === 'IMPORTED' ? `<button class="btn btn-danger btn-small btn-rb-batch" data-id="${esc(b.id)}" type="button">整批撤銷（Rollback）</button>` : ''}
    </div>
  `).join('');
  el.querySelectorAll('.btn-rb-batch').forEach((btn) => {
    btn.addEventListener('click', async () => {
      try {
        const r = await api(`/api/import/batches/${btn.dataset.id}/rollback`, { method: 'POST' });
        showToast(`已撤銷批次 ${r.batch_id}（移除 ${r.removed_executions} 筆成交）`);
        await refreshAllViews();
      } catch (err) {
        showToast(err.message, true);
      }
    });
  });
}

bootstrap().catch(err=>{
  if(err.name==='AbortError')return;
  document.getElementById('v24SyncBadge').textContent='未同步 · 無法載入帳本，請重試';
  document.querySelectorAll('[data-write-action="true"]').forEach(el=>{el.disabled=true;});
});
