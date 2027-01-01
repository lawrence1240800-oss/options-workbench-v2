import { api, esc, fmtUsd, openModal, pnlClass, showToast } from './api.js?v=2.4.2';
import { renderPayoffChart } from './charts.js?v=2.4.2';

let defaultExpiryNy = '2027-01-15';
let defaultFarExpiryNy = '2028-01-21';
let isNyMarketOpen = false;

let ocLegs = [
  { asset_class: 'OPTION', right: 'PUT', side: 'SELL', strike: '100', expiry: defaultExpiryNy, ratio: '1', multiplier: '100' },
  { asset_class: 'OPTION', right: 'PUT', side: 'BUY', strike: '95', expiry: defaultExpiryNy, ratio: '1', multiplier: '100' },
];
let cachedStrategies = [];
let onSendToTradeCallback = null;
let ocReqSeq = 0;
let ocDebounceTimer = null;
let legsEditorGen = 0;
let ocAbortCtrl = null;
let lastOcrParsed = null;
let ocrDraft = null;
let ocrParseGen = 0;
let ocrAbortCtrl = null;
let ocrImageSig = '';
let ocrMaskApplied = false;
let ocrResultSuspended = false;
let ocrSuspendedReason = '';
let ocrPrevDraftSnapshot = null;
let ocrLockedRecords = new Map();
let clearOcrImage=null;
let cancelOcrImportFn = null;
let ocDraftVersion = 0;
let ocActiveDraft = null;
let ocPartialRestoreBlocked = false;
let ocPartialRestoreReason = '';
let ocLifecycleBound = false;
const ocBoundTargets = new WeakSet();

const SIM_HTML_DEFAULTS = {
  ocIntent: 'S04',
  ocMode: 'NEW_TRADE',
  ocSymbol: 'XSP',
  ocNetType: 'CREDIT',
  ocPrice: '2.00',
  ocSets: '1',
  ocMult: '100',
  ocFees: '0',
};
const SIM_INTEGRITY_WATCH_IDS = ['ocIntent', 'ocMode', 'ocSymbol', 'ocNetType', 'ocPrice', 'ocSets', 'ocMult', 'ocFees'];

const SIM_VALUE_FIELD_IDS = [
  'ocTemplateSelect', 'ocIntent', 'ocMode', 'ocSymbol', 'ocNetType', 'ocPrice', 'ocSets', 'ocMult', 'ocFees',
  'ocCustomTpPct', 'ocTargetNetDollars', 'ocDebitMode', 'ocCollarCloseMode',
  'ocCollarCallEntryCredit', 'ocCollarPutEntryDebit', 'ocCollarPutClosePrice', 'ocCollarCallClosePrice',
  'ocTick', 'ocTickCustom', 'ocCurrentClosePrice', 'ocPriceSource',
  'ocVerifiedCash', 'ocVerifiedShares', 'ocReserveFloor', 'ocSettlementSession', 'ocSpotRef',
  'gkSpot', 'gkStrike', 'gkDte', 'gkIv', 'gkRate', 'gkDivNote',
];
const SIM_CHECKBOX_FIELD_IDS = ['ocIncludeFees'];
const SIM_ACTION_BTN_IDS = ['btnAddOcLeg', 'btnRunOrderCheck', 'btnPresetBug01', 'btnPresetMcMeal', 'btnPresetT10', 'btnSendToTrade'];

const FIELD_HELP = {
  intent: {
    title: '交易意圖（Pre-Trade Safety Check）',
    what: '你今次開倉／落單真正想達到嘅目的（例如收權利金、博升跌、願意接貨、保護正股定只想平倉）。',
    where: '這是你落單前自己喺心入面確認嘅方向，券商 App 唔會幫你檢查有冇做反。',
    unit: '揀選文字選項（唔使填數字）。',
    example: '想做牛市看跌價差收租 → 揀「Bull Put Spread（收權利金，不跌穿）」。',
    mistakes: '意圖係做 Bull Put Spread 收錢，但手快喺 IBKR/Futu 撳錯買高賣低變成 Bear Put Spread。',
  },
  mode: {
    title: '新倉模式 vs 歷史交易／覆盤模式',
    what: '按紐約交易日期（America/New_York）檢查合約係咪已經過期。',
    where: '對照 IBKR / Futu 期權鏈上方嘅到期日（Expiry Date）。',
    unit: '選擇模式；新倉模式會自動阻止已過期合約。',
    example: '準備落單 → 選「新倉模式」；覆盤舊交易 → 選「歷史交易／覆盤模式」。',
    mistakes: '用舊範本或過期日期計數，誤以為仲有時間值或忘記 0DTE 風險。',
  },
  symbol: {
    title: '標的代號 Symbol',
    what: '期權對應嘅美股、ETF 或指數代號。',
    where: 'IBKR 報價頁頂部代碼；Futu 富途牛牛期權鏈頂部英文代碼。',
    unit: '英文字母代號（如 XSP、SPY、NVDA、TQQQ）。',
    example: '迷你標普指數期權填 XSP；標普 ETF 填 SPY。',
    mistakes: '混淆 SPX（每點 $100、大多月結 AM 結算）同 XSP（細 10 倍、PM 結算），或者混淆歐式現金結算同美式實物交收。',
  },
  net_type: {
    title: '開倉收付方向（Net Credit / Net Debit）',
    what: '成個組合開倉時，你係淨收權利金（Credit）定淨付權利金（Debit）。',
    where: 'IBKR 組合單確認頁會顯示「Credit / Debit」或正負現金流；Futu 會顯示「淨收入 / 淨支出」。',
    unit: '揀選 CREDIT（收錢）或 DEBIT（畀錢）。',
    example: 'Sell 100P + Buy 95P（Bull Put Spread）正常係 Net Credit；Buy 100P + Sell 95P（Bear Put Spread）正常係 Net Debit。',
    mistakes: '揀咗 Bear Put 腿但仍留住 Net Credit，系統 V2.1 會立即出紅色警告並停算。',
  },
  price: {
    title: '每股組合淨報價 ($)',
    what: '每 1 股（即未乘 100 乘數前）嘅期權或價差組合淨價。',
    where: 'IBKR 組合報價頁嘅 Mid / Limit Price；Futu 組合落單頁嘅「價格」欄。',
    unit: '必須填「每股價格」，唔好填成張單總金額！系統會自動乘以乘數 100 及組數。',
    example: '收 $200 一組（乘數 100）→ 呢格應該填 2.00（唔係 200）。',
    mistakes: '最常見兩大錯誤：① 將總金額 $200 當每股價填咗 200；② 將正股股價（例如 $595）填咗入期權金欄。',
  },
  sets: {
    title: '組數 Sets（合約套數）',
    what: '你打算開幾多套完整組合（例如 2 組 Bull Put = 2 張短 Put + 2 張長 Put）。',
    where: 'IBKR 落單頁 Quantity；Futu 落單頁「數量（張）」。',
    unit: '正整數套數（不可為 0 或負數）。',
    example: '做 2 組 XSP Bull Put Spread → 填 2。',
    mistakes: '組合有 2 條腿，誤以為 1 組要填 2，令總風險重複計多一倍。',
  },
  multiplier: {
    title: '合約乘數 Multiplier',
    what: '每張期權合約代表嘅正股股數或指數倍數。',
    where: 'IBKR 合約詳情「Multiplier」；Futu 期權合約資料「合約乘數」。',
    unit: '數字（標準美股／ETF／XSP／SPX 期權通常係 100）。',
    example: '標準美股期權填 100；部分迷你合約（Mini）可能係 10。',
    mistakes: '遇到拆股後非標準合約（調整合約）仍照用 100，導致盈虧同接貨額計錯。',
  },
  fees: {
    title: '估計開平總費用 ($)',
    what: '開倉加平倉成個來回預計嘅總佣金、交易所費同平台費（美元總額）。',
    where: 'IBKR 落單預覽「Commission」× 2；Futu 落單頁費用明細 × 2。',
    unit: '成張單來回總美元金額（唔係每股）。',
    example: '2 組開倉 $2 + 平倉 $2 → 填 4.00。',
    mistakes: '忘記計雙邊（開倉＋平倉）費用，或細價期權手續費食晒大部分利潤。',
  },
  tp_mode: {
    title: '止賺／平倉計算機',
    what: '幫你計出目標盈利百分比對應嘅平倉限價單價格，並標示清楚逐腿係 Buy to Close 定 Sell to Close。',
    where: '計好後去 IBKR / Futu 現有持倉點「Close Position（平倉）」輸入限價（Limit）。',
    unit: '輸出的限價係「每股價格」，已按 Tick Size 取整（買回向下取整、賣出向上取整）。',
    example: 'Bull Put 收 $2.00，想賺 50% → 設 Buy to Close 限價 $1.00 買回。',
    mistakes: '唔係去「平倉」，反而自己重新開一張相反方向嘅新倉，結果鎖死資金或加倍風險。',
  },
  debit_mode: {
    title: 'Debit Spread 兩種止賺模式分別',
    what: '買方價差（如 Bull Call / Bear Put）有兩種常見止賺口徑：模式 A 以你付出嘅成本 D 計回報率；模式 B 以到期最大盈利 (W − D) 嘅比例計算。',
    where: '按個人交易習慣選擇；券商 App 通常顯示按成本計算嘅浮盈百分比（接近模式 A）。',
    unit: '百分比 %。',
    example: 'W=5, D=2（最大毛利 3）：50% 目標下，模式 A（成本回報 50%）= $3.00（賺 $1）；模式 B（最大盈利 50%）= $3.50（賺 $1.50）。',
    mistakes: '喺模式 A 填 200%（需要 $6.00），但價差闊度 W 只有 $5.00，根本冇可能喺到期收益範圍內達成。',
  },
  tick: {
    title: '價位單位 Tick Size',
    what: '交易所容許嘅最小報價跳動單位（例如 $0.01 或 $0.05）。',
    where: 'IBKR / Futu 落單頁調整價格時每次加減嘅最小格數。',
    unit: '每股美元單位（未知可揀「未知」，系統不會胡亂取整）。',
    example: 'SPY/XSP 多數 $0.01；部分低流動性或高價期權係 $0.05 或 $0.10。',
    mistakes: '買回平倉錯用四捨五入或向上取整，導致實際賺少過目標；本系統買回一律向下取整、賣出一律向上取整。',
  },
  current_close: {
    title: '目前平倉市價 ($)',
    what: '你依家如果想即刻平倉，市場報緊嘅組合每股價格（選填）。',
    where: 'IBKR / Futu 持倉頁對應期權組合嘅即時 Mid（Bid/Ask 中間價）。',
    unit: '每股價格（唔係總盈虧）。',
    example: '開倉收 $2.00，依家平倉報 $0.80 → 填 0.80，系統即時算出目前賺 $120（60%）及尚餘最大盈利 $80。',
    mistakes: '直接抄 Last Price（最後成交價），喺冷門期權 Last Price 可能係幾小時前嘅過時價。',
  },
  verified_cash: {
    title: '已核實接貨現金（Cash-Secured Put）',
    what: '你戶口入面確實預留好、隨時夠錢接貨嘅美元現金。',
    where: 'IBKR Account 頁「Settled Cash / Available Funds」；Futu「現金購買力」。',
    unit: '總美元金額（接貨需要 = 行使價 × 乘數 × 張數）。',
    example: 'Sell 1 張 $100 Put（乘數 100）需 $10,000 → 夠錢先填 10000。',
    mistakes: '戶口無夠現金但當自己做緊 Cash-Secured Put，其實係用緊保證金 Margin Short Put。',
  },
  verified_shares: {
    title: '戶口同標的已核實可交總股數（Covered Call）',
    what: '你戶口入面確實持有、且未被其他倉位鎖定嘅同標的總股數。這欄代表整個戶口可用總數，絕不會與上方正股腿相加，亦不會隨組數翻倍！',
    where: 'IBKR / Futu 持倉頁正股總數量（每 1 張標準股票 Short Call 需要 100 股）。',
    unit: '整個戶口可用總股數（整數，不按組數翻倍）。',
    example: '正股腿填 100 股、組數 2 組（共需 200 股），戶口實際只有 100 股 → 呢格填 100，系統會正確標示實際欠 100 股。',
    mistakes: '以為把同一批 50 股分別填喺正股腿同核實欄會變 100 股（V2.2 已杜絕重複相加），或忘記扣除其他已賣出 Call 鎖定嘅股數。',
  },
  settlement: {
    title: 'AM 結算 vs PM 結算',
    what: '期權到期日結算價嘅決定時間與最後交易截止時間。',
    where: 'IBKR 合約規格「Settlement」；CBOE / 交易所合約說明。',
    unit: 'AM（早上開市結算）、PM（收市結算）或未知。',
    example: '月結標準 SPX 多數係 AM 結算（通常週四收市就停交易！）；XSP、SPXW、SPY 屬 PM 結算。',
    mistakes: '以為所有 0DTE 期權都可以交易到美東 16:00，結果 AM 結算合約週五朝早已經停晒交易。',
  },
};

let getCurrentAccountIdFn = () => null;
let getCurrentUserScopeFn = () => 'anon';
let lastOrderCheckSymbol = 'XSP';

function draftStorageKey(userScope = null, accountId = null) {
  const u = (userScope !== null ? userScope : (getCurrentUserScopeFn ? getCurrentUserScopeFn() : 'anon')) || 'anon';
  const a = (accountId !== null ? accountId : (getCurrentAccountIdFn ? getCurrentAccountIdFn() : 'ACC_DEMO')) || 'ACC_DEMO';
  return `wb_oc_draft_v235:${u}:${a}`;
}

function computeDraftHash(obj) {
  const raw = JSON.stringify(obj);
  let h = 2166136261;
  for (let i = 0; i < raw.length; i += 1) {
    h ^= raw.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return `h${(h >>> 0).toString(16)}`;
}

function persistDraftEnvelope(originKind = 'MANUAL_EDIT') {
  if (ocPartialRestoreBlocked) return;
  const userScope = (getCurrentUserScopeFn ? getCurrentUserScopeFn() : 'anon') || 'anon';
  const accountId = (getCurrentAccountIdFn ? getCurrentAccountIdFn() : 'ACC_DEMO') || 'ACC_DEMO';
  const snap = captureSimulatorDraftSnapshot();
  ocDraftVersion += 1;
  const body = {
    schema: 1,
    draftVersion: ocDraftVersion,
    userScope,
    accountId,
    originKind,
    values: snap.values,
    checks: snap.checks,
    activeTpChips: snap.activeTpChips,
    legIvs: snap.legIvs,
    legs: snap.legs,
    lastOrderCheckSymbol: snap.lastOrderCheckSymbol,
    ocrSuspended: Boolean(ocrResultSuspended),
    ocrSuspendedReason: ocrSuspendedReason || '',
    ocrPrevDraftSnapshot: ocrPrevDraftSnapshot ? JSON.parse(JSON.stringify(ocrPrevDraftSnapshot)) : null,
  };
  const envelope = { ...body, integrityHash: computeDraftHash(body) };
  ocActiveDraft = envelope;
  try {
    if (typeof sessionStorage !== 'undefined' && sessionStorage) {
      sessionStorage.setItem(draftStorageKey(userScope, accountId), JSON.stringify(envelope));
    }
  } catch (_) {}
}

function readVerifiedDraftEnvelope() {
  const userScope = (getCurrentUserScopeFn ? getCurrentUserScopeFn() : 'anon') || 'anon';
  const accountId = (getCurrentAccountIdFn ? getCurrentAccountIdFn() : 'ACC_DEMO') || 'ACC_DEMO';
  try {
    if (typeof sessionStorage === 'undefined' || !sessionStorage) return null;
    const raw = sessionStorage.getItem(draftStorageKey(userScope, accountId));
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (!parsed || parsed.schema !== 1) return { invalid: true, reason: '草稿版本不符' };
    if (parsed.userScope !== userScope || parsed.accountId !== accountId) {
      return { invalid: true, reason: '草稿所屬用戶或戶口不符' };
    }
    if (!Array.isArray(parsed.legs) || !parsed.legs.length) {
      return { invalid: true, reason: '草稿缺少完整期權腿資料' };
    }
    for (const l of parsed.legs) {
      if (!l || !l.asset_class || !l.side || !l.right || l.strike === undefined) {
        return { invalid: true, reason: '草稿逐腿結構不完整' };
      }
    }
    const { integrityHash, ...body } = parsed;
    if (!integrityHash || computeDraftHash(body) !== integrityHash) {
      return { invalid: true, reason: '草稿完整性校驗未通過' };
    }
    if (parsed.ocrSuspended) {
      const prev = parsed.ocrPrevDraftSnapshot;
      if (!prev || !prev.values || !Array.isArray(prev.legs) || !prev.legs.length) {
        return { invalid: true, reason: '匯入暫停狀態的原草稿快照不完整' };
      }
    }
    return { invalid: false, envelope: parsed };
  } catch (_) {
    return { invalid: true, reason: '草稿資料無法解析' };
  }
}

function hasNonDefaultStaticDomValues() {
  for (const [id, defVal] of Object.entries(SIM_HTML_DEFAULTS)) {
    const el = document.getElementById(id);
    if (!el) continue;
    // In real browsers, compare against the element's initial HTML defaultValue / defaultSelected when present
    if (el.tagName === 'SELECT' && Array.isArray(el.options) && el.options.length > 0) {
      const defOpt = el.options.find((o) => o && o.defaultSelected);
      const expected = defOpt ? defOpt.value : defVal;
      if (String(el.value) !== String(expected)) return true;
    } else if (id === 'ocMode' && el.tagName !== 'SELECT' && el.defaultValue === undefined) {
      // Minimal test mock without select options
      continue;
    } else {
      const expected = (el.defaultValue !== undefined && el.defaultValue !== null && el.defaultValue !== '') ? el.defaultValue : defVal;
      if (String(el.value) !== String(expected)) return true;
    }
  }
  const ocrRaw = (document.getElementById('ssOcrText')?.value || '').trim();
  if (ocrRaw !== '') return true;
  return false;
}

function domMatchesValues(expectedValues) {
  if (!expectedValues) return false;
  for (const id of SIM_INTEGRITY_WATCH_IDS) {
    const el = document.getElementById(id);
    if (!el) continue;
    if (Object.prototype.hasOwnProperty.call(expectedValues, id) && String(el.value) !== String(expectedValues[id])) {
      return false;
    }
  }
  return true;
}

function resetToFreshDemoDraft(runNow = true) {
  ocPartialRestoreBlocked = false;
  ocPartialRestoreReason = '';
  ocrResultSuspended = false;
  ocrSuspendedReason = '';
  ocrPrevDraftSnapshot = null;
  unlockSimulatorDraftForOcr();
  legsEditorGen += 1;
  Object.entries(SIM_HTML_DEFAULTS).forEach(([id, defVal]) => {
    const el = document.getElementById(id);
    if (el) el.value = defVal;
  });
  const tpl = document.getElementById('ocTemplateSelect');
  if (tpl) tpl.value = '';
  const ocrTxt = document.getElementById('ssOcrText');
  if (ocrTxt) ocrTxt.value = '';
  document.getElementById('ssVerifyBox')?.classList.add('hidden');
  clearOrderCheckVerification('', { allowDuringOcrSuspend: true });
  lastOrderCheckSymbol = 'XSP';
  syncXspSettlementHint();
  ocLegs = [
    { asset_class: 'OPTION', right: 'PUT', side: 'SELL', strike: '100', expiry: defaultExpiryNy, ratio: '1', multiplier: '100' },
    { asset_class: 'OPTION', right: 'PUT', side: 'BUY', strike: '95', expiry: defaultExpiryNy, ratio: '1', multiplier: '100' },
  ];
  renderLegsEditor();
  persistDraftEnvelope('DEMO_DEFAULT');
  if (runNow) {
    runOrderCheck(++ocReqSeq);
  }
}

function enterPartialRestoreBlockedState(reason = '草稿未完整還原，請重新核對') {
  ocPartialRestoreBlocked = true;
  ocPartialRestoreReason = reason;
  ocReqSeq += 1;
  clearTimeout(ocDebounceTimer);
  if (ocAbortCtrl) {
    try { ocAbortCtrl.abort(); } catch (_) {}
    ocAbortCtrl = null;
  }
  const sendBtn = document.getElementById('btnSendToTrade');
  if (sendBtn) sendBtn.disabled = true;
  const chartWrap = document.getElementById('payoffChartWrap');
  if (chartWrap) chartWrap.classList.add('hidden');
  clearPayoffCanvas('草稿未完整還原，請重新核對');
  const out = document.getElementById('ocResultArea');
  if (out) {
    out.innerHTML = `
      <div class="pos-card" id="ocPartialRestoreCard" data-partial-restore="true" data-blocked="true" style="border-color: var(--danger);">
        <div class="pos-top">
          <div><span class="tag tag-danger">已停止計算</span> <strong>⚠️ 草稿未完整還原，請重新核對</strong></div>
        </div>
        <p style="margin:8px 0;font-weight:600;">${esc(reason)}</p>
        <p class="muted-note">系統偵測到頁面還原後靜態欄位與動態期權腿來源不一致或快照不完整；為免混合舊標的／組數與預設期權腿輸出錯誤綠燈與盈虧，已隱藏所有計算結果與圖表並停用全部入帳入口。不會自動用截圖原文覆蓋你的手動修改。</p>
        <div class="btn-row" style="margin-top:10px;">
          <button type="button" class="btn btn-primary" id="btnRecheckPartialDraft">重新核對</button>
          <button type="button" class="btn btn-secondary" id="btnStartFreshDraft">另開新單</button>
        </div>
      </div>
    `;
    document.getElementById('btnRecheckPartialDraft')?.addEventListener('click', () => {
      ocPartialRestoreBlocked = false;
      ocPartialRestoreReason = '';
      if (sendBtn) sendBtn.disabled = true;
      persistDraftEnvelope('MANUAL_EDIT');
      if (out) {
        out.innerHTML = `<div class="alert-item warn" id="ocManualRecheckPrompt">請逐項核實上方標的、組數、成交價及每一條期權腿的到期日與行使價，確認無誤後按「即時核對與計算」（未自動覆蓋任何欄位）。</div>`;
      }
      showToast('已解鎖欄位檢視；請核實所有期權腿後按「即時核對與計算」');
    });
    document.getElementById('btnStartFreshDraft')?.addEventListener('click', () => {
      resetToFreshDemoDraft(true);
      showToast('已建立全新預設草稿並重新計算');
    });
  }
}

function verifyDomMatchesActiveDraft(trigger = 'check') {
  if (ocPartialRestoreBlocked) return false;
  if (ocrResultSuspended) {
    if (!ocrPrevDraftSnapshot || !Array.isArray(ocrPrevDraftSnapshot.legs) || !ocrPrevDraftSnapshot.legs.length) {
      enterPartialRestoreBlockedState('匯入暫停狀態無法驗證原草稿完整性，已安全停算');
      return false;
    }
    return true;
  }
  if (!ocActiveDraft || !ocActiveDraft.values) return true;
  if (!domMatchesValues(ocActiveDraft.values)) {
    enterPartialRestoreBlockedState(`偵測到瀏覽器於頁面還原後靜默改動表單欄位（${trigger}），與目前完整草稿版本不符，已停止計算以防混合舊資料與預設期權腿。`);
    return false;
  }
  return true;
}

export function clearOrderCheckSessionDraft(reason = '') {
  ocReqSeq += 1;
  ocrParseGen += 1;
  clearTimeout(ocDebounceTimer);
  if (ocAbortCtrl) {
    try { ocAbortCtrl.abort(); } catch (_) {}
    ocAbortCtrl = null;
  }
  if (ocrAbortCtrl) {
    try { ocrAbortCtrl.abort(); } catch (_) {}
    ocrAbortCtrl = null;
  }
  try {
    if (typeof sessionStorage !== 'undefined' && sessionStorage) {
      if (reason === '登出' || reason === 'LOGOUT') {
        const keys = typeof sessionStorage.keys === 'function'
          ? sessionStorage.keys()
          : Object.keys(sessionStorage);
        keys.filter((k) => String(k).startsWith('wb_oc_draft_v235:')).forEach((k) => sessionStorage.removeItem(k));
      } else {
        sessionStorage.removeItem(draftStorageKey());
      }
    }
  } catch (_) {}
  if (typeof document.querySelectorAll==='function' && typeof document.createElement==='function' && document.body?.nodeType===1){
    lastOcrParsed=null; ocrDraft=null; ocrImageSig='';ocrMaskApplied=false;
    clearOcrImage?.();
    resetToFreshDemoDraft(false);
    for(const id of SIM_VALUE_FIELD_IDS){
      const el=document.getElementById(id); if(!el||id in SIM_HTML_DEFAULTS)continue;
      if(el.tagName==='SELECT')el.selectedIndex=0;
      else el.value=el.defaultValue||'';
    }
    document.querySelectorAll('#ssVerifyBox input').forEach(el=>{if(el.type==='checkbox')el.checked=false;else el.value='';});
    document.getElementById('ocrLegsPreview')?.replaceChildren();
    const text=document.getElementById('ssOcrText');if(text)text.value='';
    if(reason==='登出')try{sessionStorage.removeItem(draftStorageKey());}catch(_){}
  }
  ocActiveDraft = null;
  ocPartialRestoreBlocked = false;
  ocPartialRestoreReason = '';
  ocrResultSuspended = false;
  ocrSuspendedReason = '';
  ocrPrevDraftSnapshot = null;
  unlockSimulatorDraftForOcr();
  const sendBtn = document.getElementById('btnSendToTrade');
  if (sendBtn) sendBtn.disabled = true;
  const chartWrap = document.getElementById('payoffChartWrap');
  if (chartWrap) chartWrap.classList.add('hidden');
  clearPayoffCanvas('狀態已切換');
  const out = document.getElementById('ocResultArea');
  if (out) out.innerHTML = '';
}

function syncXspSettlementHint() {
  const sym = (document.getElementById('ocSymbol')?.value || '').trim().toUpperCase();
  const hint = document.getElementById('ocSettlementHint');
  if (!hint) return;
  if (sym === 'XSP') {
    hint.textContent = '標準 XSP 固定採用 PM 收市現金結算（不可選 AM 或實物交股；如強選 AM 系統會紅燈阻止）。';
  } else {
    hint.textContent = '請按實際產品系列、時區、假期及交易所規格核對 AM/PM 結算，切勿憑代號猜測。';
  }
}

export function clearOrderCheckVerification(reason = '', opts = {}) {
  if (ocrResultSuspended && !opts.allowDuringOcrSuspend) return;
  const clearVer = opts.clearVerification !== false;
  const clearQuotes = opts.clearQuotes !== false;
  const clearAllGreeks = opts.clearAllGreeks !== false;
  let hadVal = false;

  if (clearVer) {
    ['ocVerifiedShares', 'ocVerifiedCash', 'ocReserveFloor'].forEach((id) => {
      const el = document.getElementById(id);
      if (el && el.value) {
        hadVal = true;
        el.value = '';
      }
    });
  }
  if (clearQuotes) {
    ['ocCurrentClosePrice', 'ocSpotRef', 'ocCollarCallEntryCredit', 'ocCollarPutEntryDebit', 'ocCollarPutClosePrice', 'ocCollarCallClosePrice'].forEach((id) => {
      const el = document.getElementById(id);
      if (el && el.value) {
        hadVal = true;
        el.value = '';
      }
    });
  }
  if (clearAllGreeks) {
    ['gkSpot', 'gkStrike', 'gkDte', 'gkIv'].forEach((id) => {
      const el = document.getElementById(id);
      if (el && el.value) {
        hadVal = true;
        el.value = '';
      }
    });
    document.querySelectorAll('#gkLegIvsList input[data-leg-iv]').forEach((inp) => {
      if (inp.value) {
        hadVal = true;
        inp.value = '';
      }
    });
  }
  if (hadVal && reason) {
    showToast(`已清除舊報價／核實數據（${reason}），避免沿用過時數值`);
  }
}

export function initOrderCheck(strategies, onSendToTrade, healthInfo = null, getAccountId = null, getUserScope = null) {
  cachedStrategies = strategies || [];
  onSendToTradeCallback = onSendToTrade;
  if (typeof getAccountId === 'function') getCurrentAccountIdFn = getAccountId;
  if (typeof getUserScope === 'function') getCurrentUserScopeFn = getUserScope;

  if (healthInfo) {
    if (healthInfo.default_expiry_ny) defaultExpiryNy = healthInfo.default_expiry_ny;
    if (healthInfo.default_far_expiry_ny) defaultFarExpiryNy = healthInfo.default_far_expiry_ny;
    isNyMarketOpen = Boolean(healthInfo.is_ny_market_open);
  }

  // Immediately hide any stale result & disable record-trade before integrity verification completes!
  ocReqSeq += 1;
  clearTimeout(ocDebounceTimer);
  if (ocAbortCtrl) {
    try { ocAbortCtrl.abort(); } catch (_) {}
    ocAbortCtrl = null;
  }
  const initSendBtn = document.getElementById('btnSendToTrade');
  if (initSendBtn) initSendBtn.disabled = true;
  const initChartWrap = document.getElementById('payoffChartWrap');
  if (initChartWrap) initChartWrap.classList.add('hidden');

  const staticDiffersFromHtmlDefault = hasNonDefaultStaticDomValues();
  let navType = 'navigate';
  try {
    const entries = typeof performance !== 'undefined' && performance.getEntriesByType
      ? performance.getEntriesByType('navigation')
      : [];
    if (entries && entries[0] && entries[0].type) navType = entries[0].type;
  } catch (_) {}

  // After-hours default checkbox for OCR
  const ssAfter = document.getElementById('ssAfterHours');
  if (ssAfter) ssAfter.checked = !isNyMarketOpen;

  const tplSel = document.getElementById('ocTemplateSelect');
  if (tplSel) {
    tplSel.innerHTML = '<option value="">— 載入策略範本 (S01–S14 / 進階) —</option>' +
      cachedStrategies.map((s) => `<option value="${esc(s.id)}">${esc(s.id)}｜${esc(s.name_zh)} (${esc(s.excel_cell)})</option>`).join('');
  }

  if (tplSel && !ocBoundTargets.has(tplSel)) {
    ocBoundTargets.add(tplSel);
    tplSel.addEventListener('change', () => {
      if (ocrResultSuspended) {
        tplSel.value = '';
        showToast('上一單已鎖定。想改組數，請先取消匯入。', true);
        return;
      }
      if (!tplSel.value) return;
      loadStrategyIntoOrderCheck(tplSel.value);
    });

    // Bind immediate stale-clearing + recalculation on ALL inputs & selects
    const watchedIds = [
      'ocIntent', 'ocMode', 'ocSymbol', 'ocNetType', 'ocPrice', 'ocSets', 'ocMult', 'ocFees',
      'ocCustomTpPct', 'ocTargetNetDollars', 'ocDebitMode', 'ocCollarCloseMode',
      'ocCollarCallEntryCredit', 'ocCollarPutEntryDebit', 'ocCollarPutClosePrice', 'ocCollarCallClosePrice',
      'ocTick', 'ocTickCustom', 'ocCurrentClosePrice', 'ocPriceSource', 'ocIncludeFees',
      'ocVerifiedCash', 'ocVerifiedShares', 'ocReserveFloor', 'ocSettlementSession', 'ocSpotRef',
      'gkSpot', 'gkStrike', 'gkDte', 'gkIv', 'gkRate',
    ];
    watchedIds.forEach((id) => {
      const el = document.getElementById(id);
      if (!el) return;
      const handler = () => {
        if (ocrResultSuspended) return;
        if (ocPartialRestoreBlocked) return;
        if (id === 'ocTick') {
          const wrap = document.getElementById('ocTickCustomWrap');
          if (wrap) wrap.classList.toggle('hidden', el.value !== 'CUSTOM');
        }
        if (id === 'ocSymbol') {
          const curSym = (el.value || '').trim().toUpperCase();
          syncXspSettlementHint();
          if (curSym !== lastOrderCheckSymbol) {
            const legSyms = new Set(ocLegs.map((l) => String(l.symbol || '').trim().toUpperCase()).filter(Boolean));
            if (legSyms.size <= 1) {
              ocLegs.forEach((l) => { l.symbol = curSym; });
            }
            lastOrderCheckSymbol = curSym;
            clearOrderCheckVerification('標的已切換');
          }
        }
        if (id === 'ocNetType') {
          const cc = document.getElementById('ocCurrentClosePrice');
          if (cc && cc.value) cc.value = '';
        }
        if (id === 'ocCollarCloseMode') {
          ['ocCurrentClosePrice', 'ocCollarPutClosePrice', 'ocCollarCallClosePrice'].forEach((cid) => {
            const cel = document.getElementById(cid);
            if (cel && cel.value) cel.value = '';
          });
          syncCollarSubFields(true);
        }
        if (id === 'ocMult') {
          const newM = (el.value || '').trim();
          const optM = new Set(ocLegs.filter((l) => l.asset_class !== 'STOCK').map((l) => String(l.multiplier || '100')));
          if (optM.size <= 1) {
            ocLegs.forEach((l) => {
              if (l.asset_class !== 'STOCK') l.multiplier = newM;
            });
          }
        }
        persistDraftEnvelope('MANUAL_EDIT');
        markDirtyAndSchedule();
      };
      el.addEventListener('input', handler);
      el.addEventListener('change', handler);
    });

    // Quick TP % chips
    document.querySelectorAll('#tpQuickChips .tp-chip').forEach((chip) => {
      chip.addEventListener('click', () => {
        if (ocrResultSuspended || ocPartialRestoreBlocked) return;
        chip.classList.toggle('active');
        persistDraftEnvelope('MANUAL_EDIT');
        markDirtyAndSchedule();
      });
    });

    // Inline '?' Help popovers
    document.querySelectorAll('.help-q').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        const info = FIELD_HELP[btn.dataset.help];
        if (!info) return;
        openModal(`❓ 教學說明：${info.title}`, `
          <div class="pos-card" style="display:flex;flex-direction:column;gap:8px;">
            <div><strong>1. 呢個數字／欄位係乜：</strong><br/>${esc(info.what)}</div>
            <div><strong>2. 喺 IBKR / Futu 邊度搵：</strong><br/>${esc(info.where)}</div>
            <div><strong>3. 應該填每股價格定總金額：</strong><br/>${esc(info.unit)}</div>
            <div><strong>4. 實際輸入例子：</strong><br/>${esc(info.example)}</div>
            <div class="alert-item warn"><strong>5. 常見錯誤：</strong>${esc(info.mistakes)}</div>
          </div>
        `);
      });
    });

    document.getElementById('btnAddOcLeg').addEventListener('click', () => {
      if (ocrResultSuspended) {
        showToast('上一單已鎖定。想改組數，請先取消匯入。', true);
        return;
      }
      if (ocPartialRestoreBlocked) return;
      ocLegs.push({ asset_class: 'OPTION', right: 'PUT', side: 'BUY', strike: '95', expiry: defaultExpiryNy, ratio: '1', multiplier: '100' });
      renderLegsEditor();
      persistDraftEnvelope('MANUAL_EDIT');
      markDirtyAndSchedule(true);
    });

    document.getElementById('btnRunOrderCheck').addEventListener('click', () => {
      if (ocrResultSuspended) {
        showToast('上一單已鎖定。想改組數，請先取消匯入。', true);
        return;
      }
      if (!verifyDomMatchesActiveDraft('manual_run')) return;
      clearTimeout(ocDebounceTimer);
      runOrderCheck(++ocReqSeq);
    });

    document.getElementById('btnJumpToResult').addEventListener('click', () => {
      document.getElementById('ocResultCard')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });

    document.getElementById('btnPresetBug01').addEventListener('click', () => {
      if (ocrResultSuspended) {
        showToast('上一單已鎖定。想改組數，請先取消匯入。', true);
        return;
      }
      ocPartialRestoreBlocked = false;
      ocPartialRestoreReason = '';
      legsEditorGen += 1;
      if (document.activeElement && document.activeElement.closest && document.activeElement.closest('#ocLegsList')) {
        document.activeElement.blur();
      }
      clearOrderCheckVerification('載入衝突測試範本');
      document.getElementById('ocMode').value = 'NEW_TRADE';
      document.getElementById('ocIntent').value = 'S04';
      document.getElementById('ocSymbol').value = 'TEST';
      lastOrderCheckSymbol = 'TEST';
      syncXspSettlementHint();
      document.getElementById('ocNetType').value = 'CREDIT';
      document.getElementById('ocPrice').value = '2.00';
      document.getElementById('ocSets').value = '1';
      document.getElementById('ocMult').value = '100';
      document.getElementById('ocFees').value = '0';
      ocLegs = [
        { asset_class: 'OPTION', right: 'PUT', side: 'SELL', strike: '95', expiry: defaultExpiryNy, ratio: '1', multiplier: '100' },
        { asset_class: 'OPTION', right: 'PUT', side: 'BUY', strike: '100', expiry: defaultExpiryNy, ratio: '1', multiplier: '100' },
      ];
      renderLegsEditor();
      persistDraftEnvelope('MANUAL_EDIT');
      markDirtyAndSchedule(true);
      showToast('已載入方向與收付衝突測試：意圖 Bull Put，實際 Sell 95P + Buy 100P 並輸入 Credit $2');
    });

    document.getElementById('btnPresetMcMeal')?.addEventListener('click', () => {
      if (ocrResultSuspended) {
        showToast('上一單已鎖定。想改組數，請先取消匯入。', true);
        return;
      }
      loadStrategyIntoOrderCheck('MC_FULL_MEAL');
      showToast('已載入 麥記全餐（200 股正股 + 1 張 Short Call + 預設 0 張 Put）');
    });

    document.getElementById('btnPresetT10').addEventListener('click', () => {
      if (ocrResultSuspended) {
        showToast('上一單已鎖定。想改組數，請先取消匯入。', true);
        return;
      }
      loadStrategyIntoOrderCheck('PERSONAL_MC_2_1');
      showToast('已載入 個人 2:1 雙賣（NVDA 2 Short Put + 1 Short Call）');
    });

    document.getElementById('btnSendToTrade').addEventListener('click', () => {
      if (ocrResultSuspended) {
        showToast('上一單已鎖定。想改組數，請先取消匯入。', true);
        return;
      }
      if (!verifyDomMatchesActiveDraft('send_to_trade')) {
        showToast('草稿未完整還原，請重新核對後先可記帳', true);
        return;
      }
      if (onSendToTradeCallback) {
        onSendToTradeCallback(collectOrderCheckPayload());
      }
    });

    initScreenshotAndOcr();
  }

  // Idempotent pageshow / visibilitychange integrity guards (covers BFCache & post-pageshow silent autofill!)
  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function' && !window.__wbOcLifecycleBound) {
    window.__wbOcLifecycleBound = true;
    const handleRestoreCheck = (evtName) => {
      verifyDomMatchesActiveDraft(evtName);
      if (typeof requestAnimationFrame === 'function') {
        requestAnimationFrame(() => verifyDomMatchesActiveDraft(`${evtName}_raf`));
      }
    };
    window.addEventListener('pageshow', (e) => {
      handleRestoreCheck(e && e.persisted ? 'pageshow_bfcache' : 'pageshow');
    });
    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'visible') handleRestoreCheck('visibility_resume');
      });
    }
  }

  syncXspSettlementHint();

  // R7 Atomic Restore vs Partial-Restore Detection
  const verified = readVerifiedDraftEnvelope();
  if (navType === 'reload' && !staticDiffersFromHtmlDefault) {
    resetToFreshDemoDraft(true);
  } else if (verified && !verified.invalid && verified.envelope) {
    const env = verified.envelope;
    const domIsHtmlDefault = !staticDiffersFromHtmlDefault;
    const domMatchesEnv = domMatchesValues(env.values);
    if (!domIsHtmlDefault && !domMatchesEnv) {
      ocLegs = [
        { asset_class: 'OPTION', right: 'PUT', side: 'SELL', strike: '100', expiry: defaultExpiryNy, ratio: '1', multiplier: '100' },
        { asset_class: 'OPTION', right: 'PUT', side: 'BUY', strike: '95', expiry: defaultExpiryNy, ratio: '1', multiplier: '100' },
      ];
      renderLegsEditor();
      enterPartialRestoreBlockedState('瀏覽器還原之表單值與已保存完整草稿不符，已停止計算以防混合錯誤資料。');
    } else {
      ocPartialRestoreBlocked = false;
      ocPartialRestoreReason = '';
      restoreSimulatorDraftSnapshot(env);
      ocActiveDraft = env;
      ocDraftVersion = Number(env.draftVersion || 1);
      if (env.ocrSuspended) {
        ocrPrevDraftSnapshot = JSON.parse(JSON.stringify(env.ocrPrevDraftSnapshot));
        ocrResultSuspended = true;
        ocrSuspendedReason = env.ocrSuspendedReason || '返回頁面時仍處於匯入暫停狀態';
        suspendPreviousResultForOcr(ocrSuspendedReason);
      } else {
        runOrderCheck(++ocReqSeq);
      }
    }
  } else if (staticDiffersFromHtmlDefault || (verified && verified.invalid)) {
    // Browser restored partial static fields (e.g., NVDA + 2 sets) WITHOUT a matching complete draft envelope!
    ocLegs = [
      { asset_class: 'OPTION', right: 'PUT', side: 'SELL', strike: '100', expiry: defaultExpiryNy, ratio: '1', multiplier: '100' },
      { asset_class: 'OPTION', right: 'PUT', side: 'BUY', strike: '95', expiry: defaultExpiryNy, ratio: '1', multiplier: '100' },
    ];
    renderLegsEditor();
    enterPartialRestoreBlockedState(
      verified && verified.invalid
        ? `草稿校驗失敗（${verified.reason}），無法安全重建完整期權腿。`
        : '瀏覽器僅還原部分靜態欄位（例如標的或組數），缺少完整期權腿版本紀錄，已停止計算並封鎖入帳。'
    );
  } else {
    resetToFreshDemoDraft(true);
  }

  if (typeof requestAnimationFrame === 'function') {
    requestAnimationFrame(() => verifyDomMatchesActiveDraft('post_init_raf'));
  }
}

export function getDefaultExpiryNy() {
  return defaultExpiryNy;
}

export function loadStrategyIntoOrderCheck(strategyId) {
  if (ocrResultSuspended) {
    showToast('上一單已鎖定。想改組數，請先取消匯入。', true);
    return;
  }
  const s = cachedStrategies.find((x) => x.id === strategyId);
  if (!s) return;
  // Issue 01 FIX: Bump generation BEFORE blurring any focused leg input so blur-triggered `change` cannot overwrite the new template's legs!
  legsEditorGen += 1;
  if (document.activeElement && document.activeElement.closest && document.activeElement.closest('#ocLegsList')) {
    document.activeElement.blur();
  }
  clearOrderCheckVerification('切換策略範本');
  const intentSel = document.getElementById('ocIntent');
  const hasOption = Array.from(intentSel.options).some((o) => o.value === s.id);
  intentSel.value = hasOption ? s.id : 'UNDECIDED';
  document.getElementById('ocMode').value = 'NEW_TRADE';
  const sym = s.default_symbol || 'NVDA';
  document.getElementById('ocSymbol').value = sym;
  lastOrderCheckSymbol = sym.toUpperCase();
  syncXspSettlementHint();
  const sessEl = document.getElementById('ocSettlementSession');
  if (sessEl) sessEl.value = sym.toUpperCase() === 'XSP' ? 'PM' : '';
  document.getElementById('ocNetType').value = s.cashflow_type === 'CREDIT' ? 'CREDIT' : 'DEBIT';
  document.getElementById('ocPrice').value = s.id === 'PERSONAL_MC_2_1' ? '5.00' : (s.cashflow_type === 'CREDIT' ? '2.00' : '2.00');
  document.getElementById('ocSets').value = '1';
  document.getElementById('ocMult').value = '100';
  document.getElementById('ocFees').value = '0';
  const collarSel = document.getElementById('ocCollarCloseMode');
  if (collarSel) collarSel.value = 'CLOSE_ALL_OPTIONS';
  ocLegs = (s.default_legs || []).map((l) => ({
    asset_class: l.asset_class || 'OPTION',
    right: l.right || 'PUT',
    side: l.side || 'SELL',
    strike: l.strike || '100',
    expiry: l.asset_class === 'STOCK' ? '' : (l.expiry_role === 'FAR' ? defaultFarExpiryNy : defaultExpiryNy),
    ratio: l.ratio || '1',
    multiplier: l.multiplier || (l.asset_class === 'STOCK' ? '1' : '100'),
  }));
  ocPartialRestoreBlocked = false;
  ocPartialRestoreReason = '';
  renderLegsEditor();
  persistDraftEnvelope('MANUAL_EDIT');
  markDirtyAndSchedule(true);
}

function getSimulatorLockableControls() {
  const controls = [];
  const seen = new Set();
  const addEl = (el) => {
    if (!el || seen.has(el)) return;
    if (typeof el.closest === 'function' && el.closest('#advScreenshotDetails')) return;
    seen.add(el);
    controls.push(el);
  };
  SIM_VALUE_FIELD_IDS.forEach((id) => addEl(document.getElementById(id)));
  SIM_CHECKBOX_FIELD_IDS.forEach((id) => addEl(document.getElementById(id)));
  SIM_ACTION_BTN_IDS.forEach((id) => addEl(document.getElementById(id)));
  document.querySelectorAll('#ocLegsList select, #ocLegsList input, #ocLegsList button').forEach(addEl);
  document.querySelectorAll('#tpQuickChips .tp-chip').forEach(addEl);
  document.querySelectorAll('#gkLegIvsList input[data-leg-iv]').forEach(addEl);
  return controls;
}

function captureSimulatorDraftSnapshot() {
  const values = {};
  SIM_VALUE_FIELD_IDS.forEach((id) => {
    const el = document.getElementById(id);
    if (el) values[id] = el.value;
  });
  const checks = {};
  SIM_CHECKBOX_FIELD_IDS.forEach((id) => {
    const el = document.getElementById(id);
    if (el) checks[id] = Boolean(el.checked);
  });
  const activeTpChips = Array.from(document.querySelectorAll('#tpQuickChips .tp-chip.active')).map((c) => c.dataset.pct);
  const legIvs = {};
  document.querySelectorAll('#gkLegIvsList input[data-leg-iv]').forEach((inp) => {
    legIvs[inp.dataset.legIv] = inp.value;
  });
  return {
    values,
    checks,
    activeTpChips,
    legIvs,
    legs: ocLegs.map((l) => ({ ...l })),
    lastOrderCheckSymbol,
  };
}

function restoreSimulatorDraftSnapshot(snap) {
  if (!snap) return;
  legsEditorGen += 1;
  SIM_VALUE_FIELD_IDS.forEach((id) => {
    const el = document.getElementById(id);
    if (el && Object.prototype.hasOwnProperty.call(snap.values, id)) {
      el.value = snap.values[id];
    }
  });
  SIM_CHECKBOX_FIELD_IDS.forEach((id) => {
    const el = document.getElementById(id);
    if (el && Object.prototype.hasOwnProperty.call(snap.checks, id)) {
      el.checked = Boolean(snap.checks[id]);
    }
  });
  const tickWrap = document.getElementById('ocTickCustomWrap');
  if (tickWrap) tickWrap.classList.toggle('hidden', document.getElementById('ocTick')?.value !== 'CUSTOM');
  const activeSet = new Set(snap.activeTpChips || []);
  document.querySelectorAll('#tpQuickChips .tp-chip').forEach((chip) => {
    chip.classList.toggle('active', activeSet.has(chip.dataset.pct));
  });
  ocLegs = (snap.legs || []).map((l) => ({ ...l }));
  lastOrderCheckSymbol = snap.lastOrderCheckSymbol || (document.getElementById('ocSymbol')?.value || '').trim().toUpperCase();
  syncXspSettlementHint();
  renderLegsEditor();
  document.querySelectorAll('#gkLegIvsList input[data-leg-iv]').forEach((inp) => {
    if (snap.legIvs && Object.prototype.hasOwnProperty.call(snap.legIvs, inp.dataset.legIv)) {
      inp.value = snap.legIvs[inp.dataset.legIv];
    }
  });
}

function lockSimulatorDraftForOcr() {
  const controls = getSimulatorLockableControls();
  controls.forEach((el) => {
    if (!ocrLockedRecords.has(el)) {
      const prevAria = typeof el.getAttribute === 'function' ? el.getAttribute('aria-disabled') : null;
      ocrLockedRecords.set(el, {
        prevDisabled: Boolean(el.disabled),
        prevAriaDisabled: prevAria,
      });
    }
    if (document.activeElement === el && typeof el.blur === 'function') {
      try { el.blur(); } catch (_) {}
    }
    el.disabled = true;
    if (typeof el.setAttribute === 'function') el.setAttribute('aria-disabled', 'true');
  });
  const banner = document.getElementById('ocDraftLockedBanner');
  if (banner) {
    banner.textContent = '🔒 上一單已鎖定。想改組數，請先取消匯入。';
    banner.classList.remove('hidden');
  }
}

function unlockSimulatorDraftForOcr() {
  ocrLockedRecords.forEach((rec, el) => {
    el.disabled = Boolean(rec.prevDisabled);
    if (typeof el.removeAttribute === 'function' && typeof el.setAttribute === 'function') {
      if (rec.prevAriaDisabled === null || rec.prevAriaDisabled === undefined) {
        el.removeAttribute('aria-disabled');
      } else {
        el.setAttribute('aria-disabled', rec.prevAriaDisabled);
      }
    }
  });
  ocrLockedRecords.clear();
  const banner = document.getElementById('ocDraftLockedBanner');
  if (banner) banner.classList.add('hidden');
}

function suspendPreviousResultForOcr(reason = '新預覽待核對或已被阻擋') {
  if (!ocrResultSuspended) {
    ocrPrevDraftSnapshot = captureSimulatorDraftSnapshot();
  }
  ocrResultSuspended = true;
  ocrSuspendedReason = reason;
  lockSimulatorDraftForOcr();
  persistDraftEnvelope('OCR_SUSPENDED');
  ocReqSeq += 1;
  clearTimeout(ocDebounceTimer);
  if (ocAbortCtrl) {
    try { ocAbortCtrl.abort(); } catch (_) {}
    ocAbortCtrl = null;
  }
  const sendBtn = document.getElementById('btnSendToTrade');
  if (sendBtn) sendBtn.disabled = true;
  const chartWrap = document.getElementById('payoffChartWrap');
  if (chartWrap) chartWrap.classList.add('hidden');
  clearPayoffCanvas('新資料未套入，已暫停顯示上一單結果');
  const out = document.getElementById('ocResultArea');
  if (out) {
    out.innerHTML = `
      <div class="pos-card" id="ocOcrSuspendedCard" data-ocr-suspended="true" style="border-color: var(--warn);">
        <div class="pos-top">
          <div><span class="tag tag-warn">已暫停顯示上一單</span> <strong>⏸️ 新資料未套入，已暫停顯示上一單結果</strong></div>
        </div>
        <p style="margin:8px 0;font-weight:600;">${esc(reason)}</p>
        <p style="margin:6px 0;font-weight:700;color:var(--warn);">🔒 上一單已鎖定。想改組數，請先取消匯入。</p>
        <p class="muted-note">原模擬器草稿已完整快照並暫時鎖定（未寫入任何交易）；為免誤將上一單（或預設範例）嘅綠燈、風險金額、止賺表及盈虧圖當成新匯入內容，系統已收起舊結果並停用入帳按鈕。</p>
        <div class="btn-row" style="margin-top:10px;">
          <button type="button" class="btn btn-secondary" id="btnResumePrevFromResult">取消匯入，返回上一單</button>
        </div>
      </div>
    `;
    document.getElementById('btnResumePrevFromResult')?.addEventListener('click', () => {
      if (typeof cancelOcrImportFn === 'function') cancelOcrImportFn();
    });
  }
}

function clearPayoffCanvas(msg = '資料已修改，正在重新計算…') {
  const canvas = document.getElementById('payoffCanvas');
  if (canvas) {
    const ctx = canvas.getContext('2d');
    ctx.clearRect(0, 0, canvas.width, canvas.height);
  }
  const readout = document.getElementById('chartHoverReadout');
  if (readout) readout.textContent = msg;
  const chartTitle = document.getElementById('payoffChartTitle');
  if (chartTitle) chartTitle.textContent = '互動到期損益圖（拖動或點擊檢視任意股價 S 之盈虧）';
}

function markDirtyAndSchedule(immediate = false) {
  if (ocrResultSuspended || ocPartialRestoreBlocked) return;
  const seq = ++ocReqSeq;
  if (ocAbortCtrl) {
    try { ocAbortCtrl.abort(); } catch (_) {}
    ocAbortCtrl = null;
  }
  const out = document.getElementById('ocResultArea');
  if (out) {
    out.innerHTML = `<div class="stale-banner" data-state="recalculating">⏳ 資料已修改，正在重新計算…（已清除舊結果，絕不混合顯示）</div>`;
  }
  const sendBtn = document.getElementById('btnSendToTrade');
  if (sendBtn) sendBtn.disabled = true;
  clearPayoffCanvas('資料已修改，正在重新計算…');
  clearTimeout(ocDebounceTimer);
  ocDebounceTimer = setTimeout(() => runOrderCheck(seq), immediate ? 20 : 180);
}

function renderGreeksLegIvs(preserveExisting = true) {
  const wrap = document.getElementById('gkLegIvsList');
  if (!wrap) return;
  const prevVals = {};
  if (preserveExisting) {
    wrap.querySelectorAll('input[data-leg-iv]').forEach((inp) => {
      prevVals[inp.dataset.legIv] = inp.value;
    });
  }
  const optLegs = ocLegs.filter((l) => l.asset_class !== 'STOCK');
  if (optLegs.length <= 1) {
    wrap.innerHTML = '<div class="muted-note">單腿策略可直接填上方現價、行使價、DTE 與 IV。</div>';
    return;
  }
  wrap.innerHTML = optLegs.map((l, i) => `
    <label>
      <span>第 ${i + 1} 條期權腿 IV（${esc(l.side === 'SELL' ? '賣' : '買')} ${esc(l.strike || '?')}${l.right === 'CALL' ? 'C' : 'P'}）</span>
      <input type="number" step="0.01" min="0.01" data-leg-iv="${i}" value="${esc(prevVals[String(i)] || '')}" placeholder="例 0.20" />
    </label>
  `).join('');
  wrap.querySelectorAll('input[data-leg-iv]').forEach((inp) => {
    inp.addEventListener('input', () => {
      if (ocrResultSuspended) return;
      markDirtyAndSchedule();
    });
    inp.addEventListener('change', () => {
      if (ocrResultSuspended) return;
      markDirtyAndSchedule();
    });
  });
}

function renderLegsEditor() {
  const myGen = ++legsEditorGen;
  const container = document.getElementById('ocLegsList');
  container.innerHTML = ocLegs.map((leg, idx) => `
    <div class="leg-row" data-idx="${idx}" data-gen="${myGen}">
      <select data-field="asset_class" aria-label="資產類型">
        <option value="OPTION" ${leg.asset_class === 'OPTION' ? 'selected' : ''}>期權</option>
        <option value="STOCK" ${leg.asset_class === 'STOCK' ? 'selected' : ''}>正股</option>
      </select>
      <select data-field="side" aria-label="買賣方向">
        <option value="SELL" ${leg.side === 'SELL' ? 'selected' : ''}>賣出 STO</option>
        <option value="BUY" ${leg.side === 'BUY' ? 'selected' : ''}>買入 BTO</option>
      </select>
      <select data-field="right" aria-label="Call或Put" ${leg.asset_class === 'STOCK' ? 'disabled' : ''}>
        <option value="PUT" ${leg.right === 'PUT' ? 'selected' : ''}>Put</option>
        <option value="CALL" ${leg.right === 'CALL' ? 'selected' : ''}>Call</option>
        <option value="STOCK" ${leg.right === 'STOCK' ? 'selected' : ''}>Stock</option>
      </select>
      <input data-field="strike" type="number" step="0.5" value="${esc(leg.strike)}" aria-label="行使價" placeholder="行使價" />
      <input data-field="expiry" type="date" value="${esc(leg.expiry || '')}" aria-label="到期日" ${leg.asset_class === 'STOCK' ? 'disabled' : ''} />
      <input data-field="ratio" type="number" min="1" step="1" value="${esc(leg.ratio ?? '')}" aria-label="比例" title="比例／股數" />
      <button type="button" class="btn btn-small btn-del-leg" data-idx="${idx}" aria-label="刪除此腿">✕</button>
    </div>
  `).join('');

  container.querySelectorAll('.leg-row').forEach((row) => {
    const idx = Number(row.dataset.idx);
    const myLegRef = ocLegs[idx];
    row.querySelectorAll('select, input').forEach((el) => {
      const updateField = () => {
        if (ocrResultSuspended) return;
        // Issue 01 FIX: Ignore stale blur/change events from detached or superseded leg editors!
        if (myGen !== legsEditorGen || !container.contains(el) || ocLegs[idx] !== myLegRef) return;
        const f = el.dataset.field;
        const prevVal = ocLegs[idx][f];
        if (prevVal === el.value) return;
        ocLegs[idx][f] = el.value;
        // Issue 05 FIX: Changing leg structure/expiry/strike invalidates old current close price & stale Greeks
        if (['asset_class', 'side', 'right', 'strike', 'expiry'].includes(f)) {
          clearOrderCheckVerification('', { clearVerification: false, clearQuotes: true, clearAllGreeks: true });
        }
        if (f === 'asset_class') {
          if (el.value === 'STOCK') {
            ocLegs[idx].right = 'STOCK';
            ocLegs[idx].multiplier = '1';
            ocLegs[idx].ratio = '100';
            ocLegs[idx].expiry = '';
          } else {
            ocLegs[idx].right = 'PUT';
            ocLegs[idx].multiplier = '100';
            ocLegs[idx].ratio = '1';
            ocLegs[idx].expiry = defaultExpiryNy;
          }
          renderLegsEditor();
        } else {
          renderGreeksLegIvs(true);
        }
        persistDraftEnvelope('MANUAL_EDIT');
        markDirtyAndSchedule();
      };
      el.addEventListener('input', updateField);
      el.addEventListener('change', updateField);
    });
  });
  container.querySelectorAll('.btn-del-leg').forEach((btn) => {
    btn.addEventListener('click', () => {
      if (ocrResultSuspended) return;
      if (myGen !== legsEditorGen || ocLegs.length <= 1) return;
      ocLegs.splice(Number(btn.dataset.idx), 1);
      clearOrderCheckVerification('', { clearVerification: false, clearQuotes: true, clearAllGreeks: true });
      renderLegsEditor();
      persistDraftEnvelope('MANUAL_EDIT');
      markDirtyAndSchedule(true);
    });
  });
  renderGreeksLegIvs(false);
}

function syncCollarSubFields(isCollar) {
  const modeWrap = document.getElementById('ocCollarModeWrap');
  const modeVal = document.getElementById('ocCollarCloseMode')?.value || 'CLOSE_ALL_OPTIONS';
  const isCallOnly = isCollar && modeVal === 'BUY_BACK_CALL_ONLY';
  const isAllOpts = isCollar && modeVal === 'CLOSE_ALL_OPTIONS';
  modeWrap?.classList.toggle('hidden', !isCollar);
  document.getElementById('ocCollarCallEntryWrap')?.classList.toggle('hidden', !isCallOnly);
  document.getElementById('ocCollarPutEntryWrap')?.classList.toggle('hidden', !isCallOnly);
  document.getElementById('ocCollarPutCloseWrap')?.classList.toggle('hidden', !isAllOpts);
  document.getElementById('ocCollarCallCloseWrap')?.classList.toggle('hidden', !isAllOpts);
}

function collectOrderCheckPayload() {
  // Issue 04 & Issue D FIX: NEVER silently default empty fields OR overwrite per-leg multipliers (e.g. 50 vs 100)!
  const sym = (document.getElementById('ocSymbol').value || '').trim().toUpperCase();
  const mult = (document.getElementById('ocMult').value || '').trim();
  const legs = ocLegs.map((l) => ({
    ...l,
    symbol: (l.symbol && String(l.symbol).trim()) ? String(l.symbol).trim().toUpperCase() : sym,
    multiplier: l.asset_class === 'STOCK' ? '1' : (l.multiplier !== undefined && l.multiplier !== null && String(l.multiplier).trim() !== '' ? String(l.multiplier).trim() : mult),
    open_action: l.asset_class === 'STOCK' ? l.side : (l.side === 'SELL' ? 'STO' : 'BTO'),
  }));

  const tickSel = document.getElementById('ocTick').value;
  let tickVal = null;
  if (tickSel === 'CUSTOM') {
    tickVal = document.getElementById('ocTickCustom').value || null;
  } else if (tickSel) {
    tickVal = tickSel;
  }

  const activeChips = Array.from(document.querySelectorAll('#tpQuickChips .tp-chip.active')).map((c) => c.dataset.pct);
  const gkSpot = document.getElementById('gkSpot').value;
  const gkStrike = document.getElementById('gkStrike').value;
  const gkDte = document.getElementById('gkDte').value;
  const gkIv = document.getElementById('gkIv').value;
  const gkRateRaw = document.getElementById('gkRate').value;
  const gkRate = gkRateRaw === '' ? 0.045 : gkRateRaw;
  const legIvInputs = Array.from(document.querySelectorAll('#gkLegIvsList input[data-leg-iv]')).map((inp) => inp.value.trim());
  const hasAnyLegIv = legIvInputs.some((v) => v !== '');
  const firstOpt = legs.find((l) => l.asset_class === 'OPTION');

  let greeksInput = null;
  if (hasAnyLegIv) {
    greeksInput = {
      spot: gkSpot || null,
      dte: gkDte || null,
      rate: gkRate,
      leg_ivs: legIvInputs.map((v) => (v === '' ? null : v)),
    };
  } else if (gkSpot || gkStrike || gkDte || gkIv) {
    greeksInput = {
      right: firstOpt ? firstOpt.right : 'PUT',
      side: firstOpt ? firstOpt.side : 'SELL',
      spot: gkSpot || null,
      strike: gkStrike || null,
      dte: gkDte || null,
      iv: gkIv || null,
      rate: gkRate,
    };
  }

  return {
    account_id: getCurrentAccountIdFn ? getCurrentAccountIdFn() : null,
    intended_strategy: document.getElementById('ocIntent').value,
    mode: document.getElementById('ocMode').value,
    settlement_session: document.getElementById('ocSettlementSession').value || null,
    symbol: sym,
    legs,
    net_type: document.getElementById('ocNetType').value,
    price: (document.getElementById('ocPrice').value || '').trim(),
    sets: (document.getElementById('ocSets').value || '').trim(),
    multiplier: mult,
    total_fees: (document.getElementById('ocFees').value || '').trim(),
    tick_size: tickVal,
    include_fees_in_tp: document.getElementById('ocIncludeFees').checked,
    target_pcts: activeChips.length ? activeChips : ['50', '60', '70'],
    custom_tp_pct: document.getElementById('ocCustomTpPct').value || null,
    debit_mode: document.getElementById('ocDebitMode').value,
    collar_close_mode: document.getElementById('ocCollarCloseMode')?.value || 'CLOSE_ALL_OPTIONS',
    collar_short_call_entry_credit: document.getElementById('ocCollarCallEntryCredit')?.value || null,
    collar_long_put_entry_debit: document.getElementById('ocCollarPutEntryDebit')?.value || null,
    collar_put_close_price: document.getElementById('ocCollarPutClosePrice')?.value || null,
    collar_call_close_price: document.getElementById('ocCollarCallClosePrice')?.value || null,
    current_close_price: document.getElementById('ocCurrentClosePrice').value || null,
    spot_price: document.getElementById('ocSpotRef').value || gkSpot || null,
    price_source: document.getElementById('ocPriceSource').value,
    target_net_profit_dollars: document.getElementById('ocTargetNetDollars').value || null,
    verified_cash: document.getElementById('ocVerifiedCash').value || null,
    verified_stock_shares: document.getElementById('ocVerifiedShares').value || null,
    reserve_shares_floor: document.getElementById('ocReserveFloor')?.value || null,
    greeks_input: greeksInput,
  };
}

function applyValidationHighlights(errors = []) {
  document.querySelectorAll('.field-invalid').forEach((el) => el.classList.remove('field-invalid'));
  const inlineBox = document.getElementById('ocValidationInline');
  if (!errors || !errors.length) {
    if (inlineBox) {
      inlineBox.innerHTML = '';
      inlineBox.classList.add('hidden');
    }
    return;
  }
  const fieldIdMap = {
    symbol: 'ocSymbol',
    sets: 'ocSets',
    multiplier: 'ocMult',
    price: 'ocPrice',
    total_fees: 'ocFees',
  };
  errors.forEach((err) => {
    if (err.leg_index !== null && err.leg_index !== undefined) {
      const row = document.querySelector(`#ocLegsList .leg-row[data-idx="${err.leg_index}"]`);
      const target = row?.querySelector(`[data-field="${err.field}"]`);
      if (target) target.classList.add('field-invalid');
    } else if (fieldIdMap[err.field]) {
      document.getElementById(fieldIdMap[err.field])?.classList.add('field-invalid');
    }
  });
  if (inlineBox) {
    inlineBox.innerHTML = errors.map((e) => `<div class="alert-item danger">⚠️ ${esc(e.message)}</div>`).join('');
    inlineBox.classList.remove('hidden');
  }
}

function renderSafetyBanner(safety) {
  if (!safety) return '';
  const cls = safety.level === 'RED' ? 'safety-red' : (safety.level === 'YELLOW' ? 'safety-yellow' : 'safety-green');
  const items = [
    ...(safety.red_items || []).map((x) => `<li><strong>[停止]</strong> ${esc(x)}</li>`),
    ...(safety.yellow_items || []).map((x) => `<li><strong>[核對]</strong> ${esc(x)}</li>`),
    ...(safety.info_items || []).map((x) => `<li>${esc(x)}</li>`),
  ];
  return `
    <div class="safety-banner ${cls}" data-safety-level="${esc(safety.level)}">
      <div class="safety-title">${esc(safety.title)}</div>
      <div class="safety-disclaimer">${esc(safety.disclaimer)}</div>
      ${items.length ? `<ul class="safety-list">${items.join('')}</ul>` : ''}
    </div>
  `;
}

export async function runOrderCheck(seq = ocReqSeq) {
  if (ocrResultSuspended || ocPartialRestoreBlocked) return;
  if (!verifyDomMatchesActiveDraft('pre_calc')) return;
  const out = document.getElementById('ocResultArea');
  const chartWrap = document.getElementById('payoffChartWrap');
  const sendBtn = document.getElementById('btnSendToTrade');
  try {
    if (ocAbortCtrl) {
      try { ocAbortCtrl.abort(); } catch (_) {}
    }
    ocAbortCtrl = new AbortController();
    const payload = collectOrderCheckPayload();
    const draftVerAtRequest = ocDraftVersion;
    const res = await api('/api/order-check', { method: 'POST', body: payload, signal: ocAbortCtrl.signal });
    if (seq !== ocReqSeq || ocrResultSuspended || ocPartialRestoreBlocked || draftVerAtRequest !== ocDraftVersion) return;
    if (!verifyDomMatchesActiveDraft('post_calc')) return;

    applyValidationHighlights(res.validation_errors || []);

    const pf = res.payoff;
    const rec = pf.recognized;
    const qc = res.quote_clarification;
    const tp = res.take_profit;
    const ic = res.intent_check || {};
    const safety = res.safety;

    // Show/hide S13 Collar close-scope selector & contextual sub-fields
    const isCollar = rec.strategy_code === 'S13' || Boolean(tp?.combo_close_summary?.is_collar);
    syncCollarSubFields(isCollar);

    let html = renderSafetyBanner(safety);

    // BUG 01 / P0 / Issue 04 HARD STOP: NEVER display max profit, max loss, breakeven, profit targets, chart, or executable close prices!
    if (res.calculation_blocked) {
      if (chartWrap) chartWrap.classList.add('hidden');
      if (sendBtn) sendBtn.disabled = true;
      clearPayoffCanvas('計算已阻止：請先修正方向或輸入矛盾');

      const opts = ic.recovery_options || [];
      html += `
        <div class="pos-card" data-blocked="true" style="border-color: var(--danger);">
          <div class="pos-top">
            <div><span class="tag tag-danger">已停止計算</span> <strong>實際識別結構：${esc(rec.strategy_name)}</strong></div>
            <span class="tag tag-neutral">原輸入：Net ${esc(payload.net_type)}</span>
          </div>
          <p style="margin:8px 0;font-weight:700;color:var(--negative);">${esc(pf.physical_delivery_conflict ? pf.block_reason : (ic.alert || pf.block_reason))}</p>
          <p class="muted-note">系統已立即停止輸出最大盈利、最大虧損、Breakeven、止賺平倉價及盈虧圖，亦已停用「以此組合記一筆交易」按鈕，不會靜默代填預設值、交換 Long / Short 或修改真實交易紀錄。</p>
          ${pf.physical_delivery_conflict ? `
            <div class="btn-row">
              <button type="button" class="btn btn-primary" id="btnSwitchToNvdaExample">改用股票示例 NVDA（手動確認，不靜默更改）</button>
            </div>
          ` : ''}
          ${(!pf.physical_delivery_conflict && opts.length) ? `
            <div class="btn-row" id="recoveryBtns">
              <button type="button" class="btn btn-primary" id="btnRecoverFixSim">按原本意圖建立修正模擬副本</button>
              <button type="button" class="btn btn-secondary" id="btnRecoverKeepActual">保留實際方向重新核對收付</button>
            </div>
          ` : ''}
        </div>
      `;
      out.innerHTML = html;

      document.getElementById('btnSwitchToNvdaExample')?.addEventListener('click', () => {
        document.getElementById('ocSymbol').value = 'NVDA';
        ocLegs.forEach((l) => { l.symbol = 'NVDA'; });
        lastOrderCheckSymbol = 'NVDA';
        syncXspSettlementHint();
        clearOrderCheckVerification('改用股票示例 NVDA');
        showToast('已手動切換標的至 NVDA 並清除舊核實資料');
        markDirtyAndSchedule(true);
      });

      const fixOpt = opts.find((o) => o.action === 'FIX_TO_INTENT_SIM');
      const keepOpt = opts.find((o) => o.action === 'KEEP_ACTUAL_RECHECK_CASHFLOW');
      const btnFix = document.getElementById('btnRecoverFixSim');
      if (btnFix) {
        btnFix.addEventListener('click', () => {
          if (fixOpt && fixOpt.sim_copy) {
            legsEditorGen += 1;
            ocLegs = fixOpt.sim_copy.legs.map((l) => ({ ...l }));
            document.getElementById('ocNetType').value = fixOpt.sim_copy.net_type;
            clearOrderCheckVerification('建立修正模擬副本', { clearVerification: false, clearQuotes: true, clearAllGreeks: true });
            renderLegsEditor();
            showToast('已按原本意圖建立修正模擬副本（原有真實紀錄完全不變）');
            markDirtyAndSchedule(true);
          } else {
            loadStrategyIntoOrderCheck(document.getElementById('ocIntent').value);
            showToast('已按原本意圖建立修正模擬副本');
          }
        });
      }
      const btnKeep = document.getElementById('btnRecoverKeepActual');
      if (btnKeep) {
        btnKeep.addEventListener('click', () => {
          if (keepOpt && keepOpt.expected_net_type) {
            document.getElementById('ocNetType').value = keepOpt.expected_net_type;
            clearOrderCheckVerification('', { clearVerification: false, clearQuotes: true, clearAllGreeks: false });
            showToast(`已保留實際合約腿方向，並將收付方向改為 Net ${keepOpt.expected_net_type} 重新核對`);
            markDirtyAndSchedule(true);
          } else {
            document.getElementById('ocNetType').focus();
            showToast('請重新核對上方開倉收付方向（Credit / Debit）');
          }
        });
      }
      return;
    }

    // Passed hard guards -> enable SendToTrade and show chart if curve exists
    if (sendBtn) sendBtn.disabled = false;
    if (chartWrap) chartWrap.classList.toggle('hidden', !(pf.curve && pf.curve.length));

    const dirBadge = payload.net_type === 'CREDIT'
      ? '<span class="tag tag-credit">↓ 開倉收錢 CREDIT</span>'
      : '<span class="tag tag-debit">↑ 開倉畀錢 DEBIT</span>';

    const settleLabel = rec.settlement_style === 'CASH_EUROPEAN'
      ? '歐式現金結算（無實體股票／無提前指派）'
      : (rec.settlement_style === 'UNKNOWN' ? '未確認（請人工核對券商規格）' : '美式實物交收（留意提前指派與除息）');

    const cov = rec.coverage || {};
    const ars = pf.actual_risk_summary || {};
    const simAssump = pf.simulated_full_stock_assumption || null;
    const isUnverifiedSimOnly = Boolean(
      !ars.has_actual_shortfall && ars.verification_status === 'UNVERIFIED' && simAssump
    );
    const chartTitleEl = document.getElementById('payoffChartTitle');
    if (chartTitleEl) {
      if (ars.has_actual_shortfall) {
        chartTitleEl.textContent = `互動到期損益圖 — ⚠️ 僅代表假設持有足額正股之模擬曲線（實際欠 ${ars.shortfall_shares} 股，未覆蓋上行虧損理論無上限）`;
      } else if (isUnverifiedSimOnly) {
        chartTitleEl.textContent = '互動到期損益圖 — ⚠️ 僅代表假設持有足額正股之模擬曲線（實際持股未確認）';
      } else {
        chartTitleEl.textContent = '互動到期損益圖（拖動或點擊檢視任意股價 S 之盈虧）';
      }
    }

    html += `
      <div class="pos-card" id="ocRiskSummaryCard" data-blocked="false" style="margin-bottom:10px;">
        <div class="pos-top">
          <div>
            <span class="tag tag-info">${esc(rec.strategy_code)}</span>
            <strong>${esc(rec.strategy_name)}</strong>
          </div>
          ${dirBadge}
        </div>
        ${ars.has_actual_shortfall ? `
          <div class="actual-risk-box" id="actualShortfallRiskBox">
            <div class="actual-risk-headline">🚨 ${esc(ars.headline)}</div>
            <div class="kv-row" style="border-bottom-color:rgba(244,63,94,0.3);"><span>實際最大虧損（依已核實持股／保護期限）</span><strong class="mono val-neg">⚠️ 理論上無上限（未覆蓋空頭 Call）</strong></div>
            <div class="muted-note" style="color:var(--negative);margin-top:4px;">${esc(ars.no_actual_cost_note || '')}</div>
          </div>
        ` : (isUnverifiedSimOnly ? `
          <div class="actual-risk-box unverified-box" id="actualUnverifiedRiskBox">
            <div class="actual-risk-headline">⚠️ ${esc(ars.headline)}</div>
            <div class="muted-note" style="color:var(--warning);margin-top:4px;">${esc(ars.no_actual_cost_note || '')}</div>
          </div>
        ` : '')}
        <div class="kv-row" style="margin-top:8px;"><span>每股報價 / 每組金額 / 成張單總額</span><span class="mono">$${esc(qc.per_share_quote)} ／ $${esc(qc.per_set_amount)} ／ <strong>$${esc(qc.total_order_amount)}</strong></span></div>
        ${pf.stock_cost_missing_no_guess ? `
          <div class="alert-item warn" style="margin:8px 0;">⚠️ ${esc(pf.block_reason)}</div>
        ` : (pf.is_multi_expiry ? `
          <div class="alert-item ${pf.protection_gap_warning ? 'danger' : 'warn'}" style="margin:8px 0;">⚠️ ${esc(pf.block_reason)}</div>
          <div class="kv-row"><span>同到期固定最大盈利 / 最大虧損</span><span class="mono">${pf.protection_gap_warning ? '<strong class="val-neg">保護空窗後上行風險理論無上限</strong>' : '不適用（跨到期日取決於剩餘時間值與 IV）'}</span></div>
        ` : ((ars.has_actual_shortfall || isUnverifiedSimOnly) && simAssump ? `
          <div class="kv-row"><span>實際最大虧損（未覆蓋／未核實口徑）</span><strong class="mono val-neg">${ars.has_actual_shortfall ? '⚠️ 理論上無上限（見上方第 1 行警告）' : '未確認（請先填寫戶口已核實可交總股數）'}</strong></div>
          <div class="muted-note" style="margin-top:4px;">若需參考「假設持有足額正股」嘅到期模擬盈虧，請見下方獨立模擬區塊（絕不等於目前實際最大虧損）。</div>
        ` : `
          <div class="kv-row"><span>到期最大毛利 / 扣費後淨利</span><span class="mono val-pos">${pf.has_unbounded_profit ? '理論無上限' : `${fmtUsd(pf.max_gross_profit)} ／ ${fmtUsd(pf.max_net_profit)}`}</span></div>
          <div class="kv-row"><span>理論最大毛虧 / 連費最壞虧損</span><span class="mono val-neg">${pf.has_unbounded_loss ? '⚠️ 無上限（須核對券商保證金）' : `${fmtUsd(pf.max_gross_loss)} ／ ${fmtUsd(pf.max_net_loss)}`}</span></div>
          <div class="kv-row"><span>打和點 Breakeven（毛 / 扣費淨）</span><span class="mono">${(pf.breakevens_gross || []).length ? `${pf.breakevens_gross.join(' / ')}${(pf.breakevens_net || []).length ? ` （淨：${pf.breakevens_net.join(' / ')}）` : ''}` : '見跨期／無固定點'}</span></div>
        `))}
        <div class="kv-row"><span>交割口徑 / 結算時段</span><span>${esc(settleLabel)} ｜ <strong>${esc(rec.settlement_session === 'AM' ? 'AM 開市結算' : (rec.settlement_session === 'PM' ? 'PM 收市結算' : '未知（請人工核對）'))}</strong></span></div>
      </div>
    `;

    // Issue 07: Multi-Expiry Timeline & Protection Gap Card
    if (pf.is_multi_expiry && (pf.multi_expiry_timeline || []).length) {
      html += `
        <div class="pos-card" id="multiExpiryTimelineCard" style="margin-bottom:10px;border-color:${pf.protection_gap_warning ? 'var(--danger)' : 'var(--debit)'};">
          <div class="pos-top" style="margin-bottom:6px;">
            <strong>🗓️ 分到期日情境與保護空窗（跨期組合已停用同到期上限）</strong>
            <span class="tag ${pf.protection_gap_warning ? 'tag-danger' : 'tag-warn'}">${pf.protection_gap_warning ? '保護空窗：上行無上限' : '跨期剩餘時間值'}</span>
          </div>
          <div class="closing-legs-list">
            ${pf.multi_expiry_timeline.map((step, i) => `
              <div class="closing-leg-row" style="flex-direction:column;align-items:flex-start;">
                <div><strong>階段 ${i + 1}｜到期日 ${esc(step.expiry)}：</strong><span class="mono">${esc(step.legs.join(' ＋ '))}</span></div>
                <div class="muted-note" style="color:${step.note.includes('無上限') ? 'var(--negative)' : 'var(--muted)'};">${esc(step.note)}</div>
              </div>
            `).join('')}
          </div>
        </div>
      `;
    }

    // V2.2.1 Separated Simulated Full-Stock Assumption Box (NEVER mixed into actual max loss!)
    if ((ars.has_actual_shortfall || isUnverifiedSimOnly) && simAssump) {
      html += `
        <div class="sim-assumption-box" id="simFullStockCard">
          <div class="pos-top" style="margin-bottom:6px;">
            <strong>🧪 ${esc(simAssump.label)}</strong>
            <span class="tag tag-warn">模擬假設 ≠ 實際最大虧損</span>
          </div>
          <div class="muted-note" style="margin-bottom:6px;">以下數字僅代表假設你實際持有足額 ${esc(simAssump.assumed_stock_shares)} 股正股時嘅到期模擬盈虧，絕不代表目前實際未覆蓋風險。</div>
          <div class="kv-row"><span>模擬到期最大毛利 / 扣費後淨利（假設足額正股）</span><span class="mono val-pos">${simAssump.max_gross_profit !== null ? `${fmtUsd(simAssump.max_gross_profit)} ／ ${fmtUsd(simAssump.max_net_profit)}` : '理論無上限'}</span></div>
          <div class="kv-row"><span>模擬最大毛虧 / 連費最壞虧損（假設足額正股）</span><span class="mono val-neg">${simAssump.max_gross_loss !== null ? `${fmtUsd(simAssump.max_gross_loss)} ／ ${fmtUsd(simAssump.max_net_loss)}` : '⚠️ 理論無上限'}</span></div>
          <div class="kv-row"><span>模擬打和點 Breakeven（毛 / 扣費淨）</span><span class="mono">${(simAssump.breakevens_gross || []).length ? `${simAssump.breakevens_gross.join(' / ')}${(simAssump.breakevens_net || []).length ? ` （淨：${simAssump.breakevens_net.join(' / ')}）` : ''}` : '—'}</span></div>
        </div>
      `;
    }

    // Dedicated Separated Stock Coverage Card (Simulation vs Actual Account — NEVER added together!)
    const needShares = Number(cov.short_call_shares_needed || 0);
    const hasStk = Number(cov.sim_combo_stock_shares || 0) > 0;
    if ((needShares > 0 || hasStk) && rec.settlement_style !== 'CASH_EUROPEAN') {
      const simShort = Number(cov.sim_shortfall_shares || 0);
      const actStatus = cov.actual_coverage_status || 'UNVERIFIED';
      const actShort = cov.actual_shortfall_shares !== null && cov.actual_shortfall_shares !== undefined ? Number(cov.actual_shortfall_shares) : null;
      html += `
        <div class="pos-card" id="coverageDetailCard" style="margin-bottom:10px;">
          <div class="pos-top">
            <strong>📊 持股覆蓋獨立核對（模擬與實際分離，絕不相加）</strong>
            ${cov.protection_gap_warning ? '<span class="tag tag-danger">保護先到期：空窗無覆蓋</span>' : (cov.sim_only_assumption ? '<span class="tag tag-warn">模擬假設（未確認實際覆蓋）</span>' : (actShort === 0 && simShort === 0 && needShares > 0 ? '<span class="tag tag-credit">實際已覆蓋</span>' : '<span class="tag tag-danger">股數不足／未核實</span>'))}
          </div>
          <div class="kv-row" style="margin-top:6px;"><span>賣出 Call 所需總股數（共 ${esc(cov.sets || '1')} 組，同到期或較遠期保護長 Call ${esc(cov.protective_long_call_shares || '0')} 股）</span><strong class="mono">${esc(cov.short_call_shares_needed)} 股</strong></div>
          <div class="kv-row"><span>① 組合模擬正股數（每組 ${esc(cov.sim_stock_per_set || '0')} × ${esc(cov.sets || '1')} 組）</span><span class="mono">${esc(cov.sim_combo_stock_shares || '0')} 股 ｜ ${simShort > 0 ? `<strong class="val-neg">模擬欠 ${simShort} 股</strong>` : '模擬足夠'}</span></div>
          <div class="kv-row"><span>② 戶口已核實可交總股數（不跟組數翻倍；已抵押 ${esc(cov.already_pledged_shares || '0')} 股）</span><span class="mono">${cov.verified_account_shares !== null ? `${esc(cov.verified_account_shares)} 股（可用 ${esc(cov.unpledged_verified_shares)} 股）` : '未填寫（未確認，不等於 0 股）'} ｜ ${actStatus === 'COVERED' ? '<strong class="val-pos">實際足夠</strong>' : (actStatus === 'INSUFFICIENT' ? `<strong class="val-neg">實際欠 ${actShort} 股</strong>` : '<strong class="tag tag-warn">未確認</strong>')}</span></div>
        </div>
      `;
    }

    // Issue 02: Authentic 麥記全餐 / Stock+Option Breakdown Card (Actual deliverable remaining & reserve floor SEPARATED from sim 200!)
    if (pf.mc_breakdown) {
      const mc = pf.mc_breakdown;
      const putShortfallNum = mc.cash_shortfall !== null ? Number(mc.cash_shortfall) : null;
      const mcIsSimOnly = Boolean(ars.has_actual_shortfall || isUnverifiedSimOnly || cov.sim_only_assumption);
      const actRem = mc.actual_shares_if_call_assigned;
      const actFloorHtml = actRem === null || actRem === undefined
        ? '<strong class="tag tag-warn">未知（尚未填寫戶口已核實可交股數）</strong>'
        : `<strong class="mono ${mc.actual_breaches_reserve_floor ? 'val-neg' : 'val-pos'}">${esc(actRem)} 股${mc.reserve_shares_floor ? `（保留底線 ${esc(mc.reserve_shares_floor)} 股${mc.actual_breaches_reserve_floor ? ` — ⚠️ 低過底線 ${esc(mc.actual_floor_shortfall)} 股` : ' ✓'}）` : ''}</strong>`;

      html += `
        <div class="pos-card" id="mcBreakdownCard" style="margin-bottom:10px;">
          <div class="pos-top">
            <strong>🍔 麥記全餐／持股組合分拆明細${mcIsSimOnly ? '（⚠️ 模擬正股 ≠ 實際核實股數）' : '（期權金 ≠ 整體利潤）'}</strong>
            <span class="tag ${mc.actual_breaches_reserve_floor ? 'tag-danger' : (mcIsSimOnly ? 'tag-warn' : 'tag-info')}">${mc.actual_breaches_reserve_floor ? `低過保留底線 ${esc(mc.actual_floor_shortfall)} 股` : (mcIsSimOnly ? '僅模擬正股假設' : `期權金 ${fmtUsd(mc.option_premium_total)}`)}</span>
          </div>
          <div class="kv-row" style="margin-top:6px;"><span>模擬正股持股與成本（僅供模擬）</span><span class="mono">${esc(mc.total_stock_shares)} 股 @ $${esc(mc.stock_cost_per_share)}（模擬總成本 ${fmtUsd(mc.stock_total_cost)}）</span></div>
          <div class="kv-row"><span>模擬覆蓋 Short Call / 模擬 Call 指派後餘股</span><span class="mono">${esc(mc.call_covered_shares)} 股覆蓋 ${esc(mc.short_call_contracts)} 張 Call ／ 模擬餘 ${esc(mc.shares_if_call_assigned)} 股</span></div>
          <div class="kv-row" id="mcActualFloorRow"><span><strong>按戶口已核實可交股數計：Call 被指派後可用餘股</strong></span>${actFloorHtml}</div>
          <div class="kv-row"><span>可選 Short Put（${esc(mc.short_put_contracts)} 張）接貨所需現金</span><span class="mono">${fmtUsd(mc.short_put_assignment_cash)}${Number(mc.short_put_contracts) === 0 ? '（無 Put 接貨責任）' : ''}</span></div>
          ${Number(mc.short_put_contracts) > 0 ? `
            <div class="kv-row"><span>已核實可用現金 / 現金缺口</span><strong class="mono ${mc.cash_sufficient ? 'val-pos' : 'val-neg'}">${mc.verified_cash !== null ? fmtUsd(mc.verified_cash) : '未填寫'} ／ ${mc.cash_sufficient ? '現金充足 ✓' : (putShortfallNum !== null ? `⚠️ 現金不足，缺 ${fmtUsd(mc.cash_shortfall)}` : '⚠️ 現金未確認')}</strong></div>
            <div class="kv-row"><span>只計 Put 被指派時模擬持股數（不覆蓋今日 Call）</span><strong class="mono">${esc(mc.shares_if_put_assigned_only)} 股（增持 ${esc(mc.short_put_shares_if_assigned)} 股）</strong></div>
          ` : ''}
          <div class="muted-note" style="margin-top:6px;">• ${esc(mc.pnl_separation_note)}<br/>• ${esc(mc.textbook_reference_note)}</div>
        </div>
      `;
    }

    // Expiry / 0DTE / Multi-expiry alerts
    const allNotes = [...(pf.expiry_alerts || []), ...(pf.same_expiry_formula_blocked && !pf.is_multi_expiry && pf.block_reason ? [pf.block_reason] : []), ...(rec.warnings || [])];
    if (allNotes.length) {
      html += `<div class="alerts-list" style="margin-bottom:10px;">${allNotes.map((w) => `<div class="alert-item ${w.includes('裸賣') || w.includes('警告') || w.includes('0DTE') || w.includes('空窗') ? 'danger' : 'warn'}">${esc(w)}</div>`).join('')}</div>`;
    }

    // Helper for rendering per-leg closing list & combo summary
    const renderClosingBlock = (tpObj) => {
      const cs = tpObj.combo_close_summary || {};
      const refTarget = (tpObj.targets || []).find((t) => String(t.target_pct) === '50.00' || String(t.target_pct) === '50') || (tpObj.targets || [])[0] || null;
      const closingLegsRows = (tpObj.closing_legs || []).map((l) => `
        <div class="closing-leg-row">
          <div class="closing-leg-main">
            <strong>${esc(l.symbol)}</strong>
            <span class="mono">${esc(l.expiry || '—')}</span>
            <span class="tag tag-info">${esc(l.close_action_zh || '')} ${esc(l.close_action)}</span>
            <span class="mono">${esc(l.strike)}${l.right === 'CALL' ? 'C' : (l.right === 'PUT' ? 'P' : '')}</span>
          </div>
          <span class="closing-leg-qty mono">× ${esc(l.total_contracts)} 張</span>
        </div>
      `).join('');
      return `
        <div style="margin:8px 0;">
          <div style="font-size:12.5px;font-weight:700;margin-bottom:4px;">📋 平倉逐腿指示（每腿獨立一行｜已按 ${esc(cs.sets || payload.sets)} 組計算總張數，絕不開反方向新倉）</div>
          <div class="closing-legs-list" id="ocClosingLegsList">${closingLegsRows}</div>
          <div class="combo-close-summary" id="ocComboCloseSummary">
            <div><strong>組合平倉收付方向：</strong>${esc(cs.close_cashflow_direction || tpObj.closing_action)}</div>
            ${cs.entry_per_share_quote !== null && cs.entry_per_share_quote !== undefined ? `
              <div><strong>對應開倉報價（每組 / 全單 ${esc(cs.sets || payload.sets)} 組）：</strong><span class="mono">每股 $${esc(cs.entry_per_share_quote)}｜每組 ${fmtUsd(cs.entry_per_set_amount)}｜全單 ${fmtUsd(cs.entry_full_order_amount)}</span></div>
            ` : `
              <div class="muted-note">單腿開倉實收未填寫（無法從整組領口淨價反推），已暫停單腿目標價與盈虧推算。</div>
            `}
            ${refTarget && refTarget.limit_price_per_share !== null ? `
              <div><strong>組合參考平倉價（${esc(refTarget.target_pct)}% 止賺）：</strong><span class="mono">每股 $${esc(refTarget.limit_price_per_share)}｜全單平倉總收付 ${fmtUsd(refTarget.total_close_cashflow, true)}</span></div>
            ` : ''}
            ${cs.collar_protection_warning ? `<div class="alert-item warn" style="margin:4px 0;">${esc(cs.collar_protection_warning)}</div>` : ''}
            ${cs.retained_stock_note ? `<div class="val-pos"><strong>📌 正股與保護說明：</strong>${esc(cs.retained_stock_note)}</div>` : ''}
            <div class="muted-note">🛡️ ${esc(cs.combo_order_note || '請以同一張組合平倉單落單，切勿拆腿分開處理。')}</div>
          </div>
        </div>
      `;
    };

    // Issue 07: Multi-expiry blocked Take-Profit card (NO fake limits, YES per-leg closing instructions!)
    if (tp && tp.blocked && tp.is_multi_expiry) {
      html += `
        <div class="pos-card" id="ocTakeProfitCard" style="margin-bottom:10px;">
          <div class="pos-top">
            <strong>🎯 止賺平倉指示（跨到期日組合）</strong>
            <span class="tag tag-warn">已停用同到期固定上限及百分比限價</span>
          </div>
          <div class="alert-item warn" style="margin:6px 0;">⚠️ ${esc(tp.reason)}</div>
          ${renderClosingBlock(tp)}
        </div>
      `;
    } else if (tp && !tp.blocked) {
      const ls = tp.live_summary || {};
      html += `<div class="pos-card" id="ocTakeProfitCard" style="margin-bottom:10px;">
        <div class="pos-top">
          <strong>🎯 止賺平倉限價表（${esc(tp.closing_action)}）</strong>
          <span class="tag tag-neutral">價位 Tick: ${esc(tp.tick_size || '未知')}</span>
        </div>
        ${tp.target_scope_label ? `<div class="alert-item" style="margin:6px 0;font-size:12.5px;"><strong>${esc(tp.target_scope_label)}</strong></div>` : ''}
        ${tp.entry_consistency_note ? `<div class="alert-item warn" style="margin:6px 0;font-size:12.5px;">${esc(tp.entry_consistency_note)}</div>` : ''}
        <div style="margin:6px 0;">
          <div class="kv-row"><span>${esc(ls.entry_direction || '開倉實收／實付')}</span><strong class="mono">${ls.entry_total_cashflow !== null && ls.entry_total_cashflow !== undefined ? fmtUsd(ls.entry_total_cashflow, true) : '未填寫（不反推）'}</strong></div>
          ${ls.current_close_price_invalid ? `
            <div class="alert-item danger" id="invalidClosePriceAlert" style="margin:6px 0;">⚠️ ${esc(ls.current_close_price_warning)}</div>
          ` : `
            <div class="kv-row"><span>目前平倉成本 / 現金流</span><span class="mono">${ls.current_close_cashflow !== null && ls.current_close_cashflow !== undefined ? `<strong>${fmtUsd(ls.current_close_cashflow, true)}</strong>（每股 $${esc(ls.current_close_price)}）` : (ls.current_close_cost !== null && ls.current_close_cost !== undefined ? `${fmtUsd(ls.current_close_cost)}（每股 $${esc(ls.current_close_price)}）` : '未輸入目前平倉市價')}</span></div>
            ${ls.current_gross_pnl !== null && ls.current_gross_pnl !== undefined ? `
              <div class="kv-row"><span>目前未扣費毛利${ls.current_gross_profit_pct ? '（毛利率）' : ''}</span><strong class="mono ${pnlClass(ls.current_gross_pnl)}">毛利 ${fmtUsd(ls.current_gross_pnl, true)}${ls.current_gross_profit_pct ? `（毛利率 ${esc(ls.current_gross_profit_pct)}%）` : ''}</strong></div>
              <div class="kv-row"><span>目前扣費後淨利${ls.current_net_profit_pct ? '（淨利率）' : ''}</span><strong class="mono ${pnlClass(ls.current_net_pnl)}">淨利 ${fmtUsd(ls.current_net_pnl, true)}${ls.current_net_profit_pct ? `（淨利率 ${esc(ls.current_net_profit_pct)}%）` : ''}</strong></div>
              ${ls.profit_pct_denominator_label ? `<div class="muted-note" style="margin-bottom:4px;">百分比計算分母：${esc(ls.profit_pct_denominator_label)}</div>` : ''}
            ` : ''}
          `}
          ${ls.option_only_scope ? `
            <div class="kv-row"><span>尚餘期權最大毛利（只計期權腿）</span><span class="mono">${ls.remaining_max_gross_profit_label ? esc(ls.remaining_max_gross_profit_label) : (ls.remaining_max_gross_profit !== null && ls.remaining_max_gross_profit !== undefined ? fmtUsd(ls.remaining_max_gross_profit) : '未計算')}</span></div>
            <div class="kv-row"><span>只平期權風險口徑</span><span class="mono">只計買回／平倉期權腿成本（不混入正股組合模擬虧損）</span></div>
            ${ls.stock_combo_loss_note ? `<div class="muted-note" style="margin-top:4px;">ℹ️ ${esc(ls.stock_combo_loss_note)}</div>` : ''}
          ` : `
            <div class="kv-row"><span>尚餘最大毛利 / 最大潛在虧損</span><span class="mono">${ls.remaining_max_gross_profit_label ? esc(ls.remaining_max_gross_profit_label) : (ls.remaining_max_gross_profit !== null && ls.remaining_max_gross_profit !== undefined ? fmtUsd(ls.remaining_max_gross_profit) : '未計算')} ／ ${ars.has_actual_shortfall ? '⚠️ 理論無上限（未覆蓋空頭 Call）' : (ls.max_potential_loss !== null && ls.max_potential_loss !== undefined ? fmtUsd(ls.max_potential_loss) : '須核對券商')}</span></div>
          `}
        </div>
        ${renderClosingBlock(tp)}
      `;

      if (tp.mode_explanation) {
        html += `<div class="alert-item" style="margin:6px 0;font-size:12px;">
          <div><strong>目前模式：${tp.debit_mode === 'COST_ROI' ? '模式 A（按開倉成本回報率）' : '模式 B（按到期最大盈利比例）'}</strong></div>
          <div>• ${esc(tp.mode_explanation.COST_ROI)}</div>
          <div>• ${esc(tp.mode_explanation.MAX_PROFIT_PCT)}</div>
        </div>`;
      }

      const renderCustomRow = (c) => `<tr>
        <td class="mono"><strong>自訂目標淨賺 ${fmtUsd(c.target_net_profit)}</strong></td>
        <td class="mono">${esc(c.raw_limit_per_share)}</td>
        <td class="mono"><strong>${c.limit_price_per_share !== null ? `$${esc(c.limit_price_per_share)}` : '無法達成'}</strong></td>
        <td class="mono">${c.total_close_cashflow !== null ? fmtUsd(c.total_close_cashflow, true) : '—'}</td>
        <td class="mono ${pnlClass(c.est_net_pnl_at_limit)}"><strong>${c.est_net_pnl_at_limit !== null && c.est_net_pnl_at_limit !== undefined ? fmtUsd(c.est_net_pnl_at_limit, true) : '—'}</strong></td>
        <td>${esc(c.note || '按取整限價反算淨賺')}</td>
      </tr>`;

      if (tp.unbounded_or_no_width) {
        html += `<p class="muted-note">${esc(tp.message)}</p>`;
        // Issue 11: Even when Long Call has no finite W in Mode B, STILL render custom dollar target row!
        if (tp.custom_net_profit_target) {
          html += `<div class="table-scroll"><table class="data-table"><thead><tr><th>目標（自訂目標淨額）</th><th>未取整</th><th>平倉限價/股</th><th>全單平倉收付</th><th>按限價反算預計淨賺</th><th>備註</th></tr></thead><tbody>${renderCustomRow(tp.custom_net_profit_target)}</tbody></table></div>`;
        }
      } else {
        html += `<div class="table-scroll"><table class="data-table"><thead><tr><th>目標（%／自訂目標淨額）</th><th>未取整</th><th>平倉限價/股</th><th>全單平倉收付</th><th>按限價反算預計淨賺</th><th>備註</th></tr></thead><tbody>`;
        (tp.targets || []).forEach((t) => {
          html += `<tr>
            <td class="mono">${esc(t.target_pct)}% (${fmtUsd(t.target_gross_profit)})</td>
            <td class="mono">${esc(t.raw_limit_per_share)}</td>
            <td class="mono"><strong>${t.limit_price_per_share !== null ? `$${esc(t.limit_price_per_share)}` : '無法達成'}</strong></td>
            <td class="mono">${t.total_close_cashflow !== null ? fmtUsd(t.total_close_cashflow, true) : '—'}</td>
            <td class="mono ${pnlClass(t.est_net_pnl_at_limit)}">${t.est_net_pnl_at_limit !== null ? fmtUsd(t.est_net_pnl_at_limit, true) : '—'}</td>
            <td>${esc(t.rounding_note)}</td>
          </tr>`;
        });
        if (tp.custom_net_profit_target) {
          html += renderCustomRow(tp.custom_net_profit_target);
        }
        html += `</tbody></table></div><p class="muted-note" style="margin-top:6px;">${esc(tp.disclaimer)}</p>`;
      }
      html += `</div>`;
    }

    // Issue 12: Greeks block strictly separating Single-Leg Per-Unit Model Value vs Full Multi-Leg Portfolio Delta!
    if (res.greeks) {
      const g = res.greeks;
      html += `<div class="pos-card" id="ocGreeksCard"><div class="pos-top"><strong>Greeks 理論估算</strong>${g.scope_label ? `<span class="tag ${g.portfolio_delta_available ? 'tag-info' : 'tag-warn'}">${esc(g.scope_label)}</span>` : ''}</div>`;
      if (!g.available) {
        html += `<p class="muted-note" style="margin-top:6px;">${esc(g.reason)}</p>`;
      } else {
        if (g.extreme_iv_warning) {
          html += `<div class="alert-item warn" style="margin:6px 0;">⚠️ ${esc(g.extreme_iv_warning)}</div>`;
        }
        if (g.scope === 'FULL_PORTFOLIO') {
          html += `
            <div class="kv-row" style="margin-top:6px;"><span><strong>組合總 Delta（全倉股數當量）</strong></span><strong class="mono">${g.portfolio_delta > 0 ? `+${g.portfolio_delta}` : g.portfolio_delta}</strong></div>
            <div class="kv-row"><span>組合總 Gamma / Theta(日) / Vega(1%) / Rho</span><span class="mono">${g.portfolio_gamma} / ${g.portfolio_theta_daily} / ${g.portfolio_vega_1pct} / ${g.portfolio_rho_1pct}</span></div>
            ${(g.leg_breakdown || []).map((lb) => `<div class="kv-row"><span>• ${esc(lb.label)}（單腿模型值 ${lb.unit_delta}）</span><span class="mono">持倉 Delta ${lb.position_delta > 0 ? `+${lb.position_delta}` : lb.position_delta}</span></div>`).join('')}
          `;
        } else if (g.scope === 'SINGLE_LEG_UNIT_AND_POSITION') {
          html += `
            <div class="kv-row" style="margin-top:6px;"><span>單腿每單位模型 Delta（按方向） / |Delta|</span><span class="mono">${g.delta > 0 ? `+${g.delta}` : g.delta} ／ |${g.abs_delta}|</span></div>
            <div class="kv-row"><span>單腿總持倉 Delta（已乘組數與乘數）</span><strong class="mono">${g.portfolio_delta > 0 ? `+${g.portfolio_delta}` : g.portfolio_delta}</strong></div>
            <div class="kv-row"><span>單腿每單位 Gamma / Theta(日) / Vega(1%) / Rho</span><span class="mono">${g.gamma} / ${g.theta_daily} / ${g.vega_1pct} / ${g.rho_1pct}</span></div>
          `;
        } else {
          // SINGLE_LEG_UNIT_ONLY on multi-leg strategy -> NEVER label as Portfolio Delta!
          html += `
            <div class="alert-item warn" style="margin:6px 0;">⚠️ ${esc(g.portfolio_unavailable_reason || '僅單腿每單位模型值，非組合總 Delta。')}</div>
            <div class="kv-row"><span>單腿每單位模型 Delta（非組合總數） / |Delta|</span><span class="mono">${g.delta > 0 ? `+${g.delta}` : g.delta} ／ |${g.abs_delta}|</span></div>
            <div class="kv-row"><span>單腿每單位 Gamma / Theta(日) / Vega(1%) / Rho</span><span class="mono">${g.gamma} / ${g.theta_daily} / ${g.vega_1pct} / ${g.rho_1pct}</span></div>
          `;
        }
        html += `<p class="muted-note">${esc(g.note)}</p>`;
      }
      html += `</div>`;
    }

    out.innerHTML = html;
    renderPayoffChart(
      document.getElementById('payoffCanvas'),
      document.getElementById('chartHoverReadout'),
      pf.curve || [],
      pf.breakevens_gross || [],
    );
  } catch (err) {
    if (err && err.name === 'AbortError') return;
    if (seq !== ocReqSeq) return;
    if (chartWrap) chartWrap.classList.add('hidden');
    if (sendBtn) sendBtn.disabled = true;
    clearPayoffCanvas('計算錯誤');
    out.innerHTML = `<div class="alert-item danger">${esc(err.message)}</div>`;
  }
}

function initScreenshotAndOcr() {
  const fileEl = document.getElementById('ssFile');
  const canvas = document.getElementById('ssCanvas');
  const ocrTextEl = document.getElementById('ssOcrText');
  const brokerEl = document.getElementById('ssBroker');
  const afterHoursEl = document.getElementById('ssAfterHours');
  const applyBtn = document.getElementById('btnApplyOcrToCheck');
  const confirmCb = document.getElementById('ocrConfirmManualEdits');
  const confirmBox = document.getElementById('ocrConfirmBox');
  const confirmLabel = document.getElementById('ocrConfirmLabel');
  const editDiffAlert = document.getElementById('ocrEditDiffAlert');
  const qtyModeBox = document.getElementById('ocrQtyModeBox');
  let loadedImg = null;
  let imageGeneration=0;
  clearOcrImage=()=>{
    imageGeneration++;loadedImg=null;
    if(fileEl)fileEl.value='';
    if(canvas){canvas.width=0;canvas.height=0;canvas.classList.add('hidden');}
  };

  const currentOcrInputSig = () => JSON.stringify({
    raw: (ocrTextEl?.value || '').trim(),
    broker: brokerEl?.value || 'AUTO',
    afterHours: Boolean(afterHoursEl?.checked),
    imageSig: ocrImageSig,
    maskApplied: ocrMaskApplied,
  });

  const buildDraftFromResponse = (res) => {
    const f = res.fields || {};
    const qm = res.quantity_model || {};
    const hm = res.header_meta || {};
    const rawLegs = Array.isArray(res.legs) ? res.legs : [];
    const origExps = rawLegs.map((l) => l.expiry || '').filter(Boolean);
    const sameOrigExpiry = origExps.length > 0 && new Set(origExps).size === 1;
    const origSpecMults = rawLegs.map((l) => (l.raw_spec_token ? String(l.multiplier) : null)).filter(Boolean);

    return {
      symbol: f.symbol || '',
      origSymbol: f.symbol || '',
      expiry: f.expiry || '',
      origExpiry: f.expiry || '',
      sameOrigExpiry,
      expiryEditScope: sameOrigExpiry ? 'ALL_SAME_EXPIRY_LEGS' : 'FIRST_LEG_ONLY',
      net_type: f.net_type || '',
      origNetType: f.net_type || '',
      average_price: f.average_price || '',
      origAvg: f.average_price || '',
      multiplier: f.multiplier || '',
      origMult: f.multiplier || '',
      origSpecMults: Array.from(new Set(origSpecMults)),
      qtyMode: qm.default_mode || 'TOTAL_CONTRACTS',
      origQtyMode: qm.default_mode || 'TOTAL_CONTRACTS',
      qtyModeEverToggled: false,
      sets: qm.sets || f.quantity || '',
      origSets: qm.sets || f.quantity || '',
      rawQtyField: f.quantity || '',
      quantityOmitted: Boolean(qm.quantity_omitted),
      quantityConflict: Boolean(qm.quantity_conflict),
      ambiguousQuantity: Boolean(qm.ambiguous_quantity),
      requiresDateVerification: Boolean(res.requires_date_verification),
      headerDateNote: hm.date_note || '',
      interpretations: Array.isArray(qm.interpretations) ? qm.interpretations : [],
      userConfirmed: false,
      legs: rawLegs.map((l) => ({
        asset_class: 'OPTION',
        line_number: l.line_number || null,
        explicit_symbols: Array.isArray(l.explicit_symbols) ? [...l.explicit_symbols] : [],
        symbol: l.symbol || (res.cross_symbol_conflict ? '' : (f.symbol || '')),
        origSymbol: l.symbol || (res.cross_symbol_conflict ? '' : (f.symbol || '')),
        expiry: l.expiry || f.expiry || '',
        origExpiry: l.expiry || f.expiry || '',
        strike: l.strike || '',
        origStrike: l.strike || '',
        right: l.right || '',
        origRight: l.right || '',
        side: l.side || '',
        origSide: l.side || '',
        raw_leg_qty: Number(l.raw_leg_qty || 1),
        per_set_ratio: String(l.per_set_ratio || l.ratio || '1'),
        origPerSetRatio: String(l.per_set_ratio || l.ratio || '1'),
        total_contracts: Number(l.total_contracts || l.raw_leg_qty || 1),
        origTotalContracts: Number(l.total_contracts || l.raw_leg_qty || 1),
        multiplier: String(l.multiplier || f.multiplier || '100'),
        origMultiplier: String(l.multiplier || f.multiplier || '100'),
        raw_spec_token: l.raw_spec_token || null,
      })),
    };
  };

  const computeLiveQtySummary = () => {
    if (!ocrDraft || !ocrDraft.legs.length) return '';
    const interps = ocrDraft.interpretations || [];
    const activeInterp = interps.find((it) => it.mode === ocrDraft.qtyMode) || null;
    const effSets = Number(ocrDraft.sets) > 0 ? Number(ocrDraft.sets) : null;
    const ratioDesc = ocrDraft.legs.map((l) => l.per_set_ratio || '1').join(':');
    const totDesc = ocrDraft.legs
      .map((l) => (effSets !== null ? `${Number(l.per_set_ratio || 1) * effSets} 張` : '? 張'))
      .join(' / ');
    const title = activeInterp?.title
      || (ocrDraft.qtyMode === 'PER_SET_RATIO'
        ? '逐腿數字＝每組比例'
        : (ocrDraft.qtyMode === 'SINGLE_SET_RAW' ? '1 組原比例組合' : '逐腿數字＝實際總張數'));
    const setsLabel = effSets !== null ? `${effSets} 組` : '未確認組數';
    return `目前選擇【${title}】：每組比例 ${ratioDesc} × ${setsLabel} ＝ 平倉總張數 ${totDesc}（與下方逐腿預覽、套入及平倉明細使用同一份資料）。`;
  };

  const evaluateDraftState = () => {
    const hardBlocks = [];
    const diffs = [];
    if (!lastOcrParsed || !ocrDraft) {
      return { hardBlocks: ['尚未完成本機解析'], diffs, needsConfirm: false, canApplyNow: false };
    }

    // 1. Original backend hard conflicts & V2.3.3 per-leg symbol identity verification
    const origConflicts = Array.isArray(lastOcrParsed.conflicts) ? lastOcrParsed.conflicts : [];
    const legSymsDistinct = Array.from(new Set(
      ocrDraft.legs.map((l) => String(l.symbol || '').trim().toUpperCase()).filter(Boolean),
    ));
    const anySameLegConflict = ocrDraft.legs.some((l) => (l.explicit_symbols || []).length > 1);
    if (lastOcrParsed.cross_symbol_conflict || legSymsDistinct.length > 1 || anySameLegConflict) {
      hardBlocks.push('原文包含跨標的或同腿標的衝突，禁止合併為單一標的標準價差；請保留原文核對並修正後重新解析。');
    }
    if (origConflicts.length > 0) {
      origConflicts.forEach((c) => {
        if (!hardBlocks.includes(c.message)) hardBlocks.push(c.message);
      });
    }
    if (lastOcrParsed.date_error) {
      hardBlocks.push(`日期錯誤／歧義：${lastOcrParsed.date_error}`);
    }
    if (lastOcrParsed.multiplier_conflict) {
      hardBlocks.push('原文各腿乘數／規格不一致或屬非標準合約，已阻止套入標準價差，請逐腿向券商核實。');
    }
    if (ocrDraft.quantityConflict) {
      hardBlocks.push('原文 Quantity 與逐腿張數存在矛盾，請先核對並修正原文再重新解析。');
    }
    if (!lastOcrParsed.complete_combo && !ocrDraft.ambiguousQuantity && origConflicts.length === 0 && !lastOcrParsed.date_error && !lastOcrParsed.multiplier_conflict) {
      hardBlocks.push(lastOcrParsed.incomplete_warning || '解析結果不完整，已阻止套入。');
    }

    // 2. Multiplier edit vs raw (100) contract spec token check (Issue 3C: NEVER allow 50 vs (100)!)
    const curMult = String(ocrDraft.multiplier || '').trim();
    const multNum = Number(curMult);
    if (curMult !== '' && (!Number.isInteger(multNum) || multNum <= 0)) {
      hardBlocks.push(`合約乘數（${curMult}）無效，必須為大於 0 的整數。`);
    } else if (curMult !== '' && ocrDraft.origSpecMults.length > 0 && !ocrDraft.origSpecMults.includes(curMult)) {
      hardBlocks.push(
        `乘數與原文規格衝突：原文合約腿標示 (${ocrDraft.origSpecMults.join(' / ')})，但核對欄位改為 ${curMult}！未核實實際交割規格前已停止計算與套入（絕不在同一頁混用兩個乘數）。`
      );
    } else if (curMult === '' && ocrDraft.origMult) {
      hardBlocks.push('合約乘數不可留空，請填寫經核實之統一乘數。');
    }

    // 3. Required draft fields validation
    const setsNum = Number(ocrDraft.sets);
    if (!ocrDraft.symbol) {
      hardBlocks.push('標的代號（Symbol）不可留空。');
    }
    if (!ocrDraft.sets || !Number.isInteger(setsNum) || setsNum <= 0) {
      hardBlocks.push('組數（Quantity / Sets）必須為大於 0 的整數。');
    }
    if (!ocrDraft.legs.length) {
      hardBlocks.push('缺少完整合約腿，無法套入。');
    } else {
      ocrDraft.legs.forEach((l, i) => {
        if (!l.symbol) hardBlocks.push(`第 ${i + 1} 腿缺少有效標的代號。`);
        if (!l.strike || Number(l.strike) <= 0) hardBlocks.push(`第 ${i + 1} 腿行使價無效或留空。`);
        if (!l.expiry) hardBlocks.push(`第 ${i + 1} 腿到期日不可留空。`);
        if (!l.right) hardBlocks.push(`第 ${i + 1} 腿缺少 Call / Put。`);
        if (!l.side) hardBlocks.push(`第 ${i + 1} 腿缺少 Buy / Sell。`);
      });
    }

    // 4. Compute exact source-vs-edit diffs (V2.3.2 Issue 3 + V2.3.3 Issue 2 quote-unit gate & Issue 3 date-source notice)
    const origRatioStr = ocrDraft.legs.map((l) => l.origPerSetRatio).join(':');
    const curRatioStr = ocrDraft.legs.map((l) => l.per_set_ratio).join(':');
    const origTotStr = ocrDraft.legs.map((l) => `${l.origTotalContracts} 張`).join(' / ');
    const curTotStr = ocrDraft.legs.map((l) => `${Number(l.per_set_ratio || 1) * (Number.isInteger(setsNum) && setsNum > 0 ? setsNum : 0)} 張`).join(' / ');
    const qtyInterpretationChanged = (ocrDraft.qtyMode !== ocrDraft.origQtyMode) || (curRatioStr !== origRatioStr);
    if (qtyInterpretationChanged) {
      const priceDesc = ocrDraft.average_price ? `$${ocrDraft.average_price}` : '（未填報價）';
      diffs.push(
        `張數解讀口徑已切換（${origRatioStr} × ${ocrDraft.origSets} 組 ＝ ${origTotStr} → ${curRatioStr} × ${ocrDraft.sets} 組 ＝ ${curTotStr}）：總張數／每組比例已變動，請確認原文報價 ${priceDesc} 適用於目前選擇之每組組合（${curRatioStr} 比例），勾選確認後方可套入。`
      );
    } else if (ocrDraft.qtyModeEverToggled) {
      const priceDesc = ocrDraft.average_price ? `$${ocrDraft.average_price}` : '（未填報價）';
      diffs.push(
        `你曾切換張數口徑，目前已切回【逐腿數字＝實際總張數】（${curRatioStr} × ${ocrDraft.sets} 組 ＝ ${curTotStr}）：請重新核實張數與報價 ${priceDesc} 適用單位並勾選確認後再套入。`
      );
    }
    if (ocrDraft.symbol !== ocrDraft.origSymbol) {
      diffs.push(`標的 Symbol：原文「${ocrDraft.origSymbol || '未識別'}」→ 核對值「${ocrDraft.symbol}」（套用至全部 ${ocrDraft.legs.length} 條腿）`);
    }
    if (ocrDraft.expiry !== ocrDraft.origExpiry) {
      const scopeTxt = ocrDraft.sameOrigExpiry && ocrDraft.legs.length > 1
        ? `已同步更新全部 ${ocrDraft.legs.length} 條同到期腿`
        : '只更新第 1 腿';
      diffs.push(`到期日 Expiration（${scopeTxt}）：原文「${ocrDraft.origExpiry || '未識別'}」→ 核對值「${ocrDraft.expiry}」`);
    }
    if (ocrDraft.legs[0]) {
      const l0 = ocrDraft.legs[0];
      if (String(l0.strike) !== String(l0.origStrike)) {
        diffs.push(`第 1 腿 Strike（原文第 ${l0.line_number || 2} 行）：原文「${l0.origStrike}」→ 核對值「${l0.strike}」（與原標題／明細不同，請確認）`);
      }
      if (l0.right !== l0.origRight) {
        diffs.push(`第 1 腿 Call / Put：原文「${l0.origRight}」→ 核對值「${l0.right}」`);
      }
      if (l0.side !== l0.origSide) {
        diffs.push(`第 1 腿 Buy / Sell：原文「${l0.origSide}」→ 核對值「${l0.side}」`);
      }
    }
    if (!qtyInterpretationChanged && String(ocrDraft.sets) !== String(ocrDraft.origSets)) {
      const priceDesc = ocrDraft.average_price ? `$${ocrDraft.average_price}` : '（未填報價）';
      diffs.push(`組數 Quantity：原文預設「${ocrDraft.origSets || '未填'}」→ 核對值「${ocrDraft.sets}」（總張數 ${curTotStr}，請確認報價 ${priceDesc} 適用單位）`);
    }
    if (String(ocrDraft.average_price || '') !== String(ocrDraft.origAvg || '')) {
      diffs.push(`成交均價 Average Price：原文「${ocrDraft.origAvg || '未填'}」→ 核對值「${ocrDraft.average_price || '清空'}」`);
    }
    if (ocrDraft.net_type !== ocrDraft.origNetType) {
      diffs.push(`收付方向 Net Type：原文「${ocrDraft.origNetType || '未識別'}」→ 核對值「${ocrDraft.net_type}」`);
    }
    if (curMult !== String(ocrDraft.origMult || '') && ocrDraft.origSpecMults.length === 0) {
      diffs.push(`合約乘數 Multiplier：原文「${ocrDraft.origMult || '未識別'}」→ 核對值「${curMult}」`);
    }

    const needsConfirm = (hardBlocks.length === 0) && (
      diffs.length > 0
      || ocrDraft.quantityOmitted
      || ocrDraft.ambiguousQuantity
      || ocrDraft.requiresDateVerification
    );
    const canApplyNow = (hardBlocks.length === 0) && (!needsConfirm || Boolean(ocrDraft.userConfirmed));
    return { hardBlocks, diffs, needsConfirm, canApplyNow, qtyInterpretationChanged };
  };

  const renderOcrDraftUi = () => {
    const legsBox = document.getElementById('ocrLegsPreview');
    const incAlert = document.getElementById('ocrIncompleteAlert');
    if (!lastOcrParsed || !ocrDraft) return;

    const { hardBlocks, diffs, needsConfirm, canApplyNow, qtyInterpretationChanged } = evaluateDraftState();

    // 1. Original backend warnings / conflicts banner
    if (incAlert) {
      const origConflicts = Array.isArray(lastOcrParsed.conflicts) ? lastOcrParsed.conflicts : [];
      if (origConflicts.length > 0) {
        incAlert.innerHTML = origConflicts.map((c) => `<div>🛑 ${esc(c.message)}</div>`).join('');
        incAlert.classList.remove('hidden');
      } else if (lastOcrParsed.incomplete_warning) {
        incAlert.textContent = `🛑 ${lastOcrParsed.incomplete_warning}`;
        incAlert.classList.remove('hidden');
      } else {
        incAlert.textContent = '';
        incAlert.classList.add('hidden');
      }
    }

    // 2. Single-source Quantity interpretation box (ONLY ONE active "目前選擇" summary, synced live on toggle!)
    if (qtyModeBox) {
      const interps = ocrDraft.interpretations || [];
      if (interps.length > 0 || ocrDraft.quantityOmitted) {
        const liveSummary = computeLiveQtySummary();
        let qHtml = `<div><strong>📐 張數與組數拆解（每組比例 × 組數 ＝ 平倉總張數，單一資料來源）：</strong></div>`;
        qHtml += `<div id="ocrActiveQtySummary" style="margin:6px 0;padding:6px 8px;border-radius:6px;background:rgba(56,189,248,0.12);border:1px solid rgba(56,189,248,0.35);font-weight:600;color:var(--text);">${esc(liveSummary)}</div>`;
        if (interps.length > 1) {
          qHtml += `<div class="muted-note" style="margin:4px 0;">以下兩個選項供對照，只會有一個「目前選擇」；切換口徑後上方摘要與下方逐腿預覽會同步更新：</div>`;
          qHtml += `<div style="display:flex;flex-direction:column;gap:4px;margin-top:4px;">` +
            interps.map((it) => {
              const isSel = ocrDraft.qtyMode === it.mode;
              return `
                <label class="checkbox-row" style="font-size:12.5px;${isSel ? 'font-weight:700;color:var(--text);' : 'opacity:0.85;'}">
                  <input type="radio" name="ocrQtyModeRadio" value="${esc(it.mode)}" ${isSel ? 'checked' : ''} />
                  <span>${isSel ? '<span class="tag tag-info" style="margin-right:4px;">目前選擇</span>' : '<span class="tag tag-neutral" style="margin-right:4px;">對照選項</span>'}${esc(it.label)}</span>
                </label>
              `;
            }).join('') + `</div>`;
        } else if (interps.length === 1) {
          qHtml += `<div class="mono muted-note" style="margin-top:4px;">• ${esc(interps[0].label)}</div>`;
        }
        qtyModeBox.innerHTML = qHtml;
        qtyModeBox.className = `alert-item ${ocrDraft.ambiguousQuantity || ocrDraft.quantityOmitted || qtyInterpretationChanged ? 'warn' : ''}`;
        qtyModeBox.classList.remove('hidden');

        qtyModeBox.querySelectorAll('input[name="ocrQtyModeRadio"]').forEach((radio) => {
          radio.addEventListener('change', () => {
            if (!radio.checked || !ocrDraft) return;
            const chosen = (ocrDraft.interpretations || []).find((it) => it.mode === radio.value);
            if (!chosen) return;
            ocrDraft.qtyMode = chosen.mode;
            ocrDraft.qtyModeEverToggled = true;
            ocrDraft.sets = String(chosen.sets);
            ocrDraft.legs.forEach((l, idx) => {
              l.per_set_ratio = String(chosen.per_set_ratios[idx] || '1');
              l.total_contracts = Number(chosen.total_contracts[idx] || (Number(l.per_set_ratio) * Number(ocrDraft.sets)));
            });
            document.getElementById('ocrQty').value = ocrDraft.sets;
            ocrDraft.userConfirmed = false;
            if (confirmCb) confirmCb.checked = false;
            renderOcrDraftUi();
          });
        });
      } else {
        qtyModeBox.innerHTML = '';
        qtyModeBox.classList.add('hidden');
      }
    }

    // 3. Per-leg preview cards directly from unified ocrDraft
    if (legsBox) {
      const multConflictNow = Boolean(lastOcrParsed.multiplier_conflict)
        || (ocrDraft.multiplier && ocrDraft.origSpecMults.length > 0 && !ocrDraft.origSpecMults.includes(String(ocrDraft.multiplier).trim()));
      const effSets = Number(ocrDraft.sets) > 0 ? Number(ocrDraft.sets) : '?';
      legsBox.innerHTML = ocrDraft.legs.length
        ? ocrDraft.legs.map((l, i) => {
            const editedBadges = [];
            if (String(l.strike) !== String(l.origStrike)) editedBadges.push(`Strike ${l.origStrike}→${l.strike}`);
            if (l.expiry !== l.origExpiry) editedBadges.push(`到期 ${l.origExpiry}→${l.expiry}`);
            if (l.side !== l.origSide) editedBadges.push(`方向 ${l.origSide}→${l.side}`);
            if (l.right !== l.origRight) editedBadges.push(`類型 ${l.origRight}→${l.right}`);
            if (l.symbol !== l.origSymbol) editedBadges.push(`標的 ${l.origSymbol || '?'}→${l.symbol}`);
            if (String(l.per_set_ratio) !== String(l.origPerSetRatio)) editedBadges.push(`比例 ${l.origPerSetRatio}→${l.per_set_ratio}`);
            const multFlag = multConflictNow || (l.multiplier && l.multiplier !== '100');
            const symFlag = Boolean(lastOcrParsed.cross_symbol_conflict) || (l.explicit_symbols || []).length > 1;
            const effMult = ocrDraft.multiplier || l.multiplier || '?';
            const totCts = (typeof effSets === 'number') ? Number(l.per_set_ratio || 1) * effSets : '?';
            return `
              <div class="closing-leg-row" data-ocr-leg-idx="${i}" style="${multFlag || symFlag ? 'border-color:var(--danger);' : (editedBadges.length ? 'border-color:var(--warn);' : '')}">
                <div class="closing-leg-main">
                  <strong>第 ${i + 1} 腿${l.line_number ? `（第 ${l.line_number} 行）` : ''}</strong>
                  <span class="${symFlag ? 'tag tag-danger' : ''}">${esc(l.symbol || '?')}</span>
                  <span class="mono">${esc(l.expiry || '未識別／無效日期')}</span>
                  <span class="tag ${l.side === 'SELL' ? 'tag-credit' : 'tag-debit'}">${esc(l.side === 'SELL' ? 'SELL 賣出' : 'BUY 買入')}</span>
                  <span class="mono">${esc(l.strike || '?')} ${esc(l.right || '?')}</span>
                  ${editedBadges.length ? `<span class="tag tag-warn">已改：${esc(editedBadges.join('｜'))}</span>` : ''}
                </div>
                <span class="${multFlag ? 'tag tag-danger' : 'closing-leg-qty'} mono">每組 ${esc(l.per_set_ratio)} × ${esc(effSets)} 組 ＝ 平倉 ${esc(totCts)} 張 (${esc(effMult)})</span>
              </div>
            `;
          }).join('')
        : '<div class="alert-item danger">未能解析出任何完整期權腿，請檢查文字格式。</div>';
    }

    // 4. Edit diff / date-source verification / hard block alert + confirmation checkbox
    if (editDiffAlert) {
      const editOnlyHardBlocks = hardBlocks.filter((m) => !(lastOcrParsed.incomplete_warning || '').includes(m));
      const notices = [];
      if (ocrDraft.requiresDateVerification && ocrDraft.headerDateNote) {
        notices.push(`📅 日期來源核實：${ocrDraft.headerDateNote}`);
      }
      if (diffs.length > 0) {
        diffs.forEach((dTxt) => notices.push(`• ${dTxt}`));
      }
      if (ocrDraft.quantityOmitted || ocrDraft.ambiguousQuantity) {
        notices.push(`• 原文省略 Quantity 行；目前按核對值 ${ocrDraft.sets || '?'} 組計算（絕不沿用模擬器上次組數）。`);
      }

      if (editOnlyHardBlocks.length > 0) {
        editDiffAlert.className = 'alert-item danger';
        editDiffAlert.innerHTML = editOnlyHardBlocks.map((m) => `<div>🛑 ${esc(m)}</div>`).join('');
        editDiffAlert.classList.remove('hidden');
      } else if (notices.length > 0) {
        editDiffAlert.className = 'alert-item warn';
        editDiffAlert.innerHTML = `<div><strong>⚠️ 請核實以下項目後勾選確認先可套入：</strong></div>` +
          notices.map((nTxt) => `<div>${esc(nTxt)}</div>`).join('');
        editDiffAlert.classList.remove('hidden');
      } else {
        editDiffAlert.innerHTML = '';
        editDiffAlert.classList.add('hidden');
      }
    }

    if (confirmBox) {
      confirmBox.classList.toggle('hidden', !needsConfirm);
      if (confirmLabel && needsConfirm) {
        if (qtyInterpretationChanged) {
          const priceDesc = ocrDraft.average_price ? `$${ocrDraft.average_price}` : '所填報價';
          confirmLabel.textContent = `我已核實切換後之張數口徑（每組 ${ocrDraft.legs.map((l) => l.per_set_ratio).join(':')} × ${ocrDraft.sets} 組），並確認報價 ${priceDesc} 適用於目前選擇之組合單位（再改任何欄位會即時撤銷確認）`;
        } else if (diffs.length > 0) {
          confirmLabel.textContent = '我已核對上述修改與原文差異，確認以核對後數值套入模擬器（再改任何欄位會即時撤銷此確認）';
        } else if (ocrDraft.requiresDateVerification) {
          confirmLabel.textContent = `我已核實到期日 ${ocrDraft.expiry} 來自逐腿明細（標題無年份）及組數 ${ocrDraft.sets} 組，確認套入模擬器`;
        } else {
          confirmLabel.textContent = `我已核實原文省略 Quantity，確認以 ${ocrDraft.sets} 組（每組比例 × 組數 ＝ 平倉總張數）套入模擬器`;
        }
      }
    }
    if (applyBtn) {
      applyBtn.disabled = !canApplyNow;
    }
  };

  const cancelOcrImportAndRestorePrevious = () => {
    ocrParseGen += 1;
    if (ocrAbortCtrl) {
      try { ocrAbortCtrl.abort(); } catch (_) {}
      ocrAbortCtrl = null;
    }
    ocReqSeq += 1;
    clearTimeout(ocDebounceTimer);
    if (ocAbortCtrl) {
      try { ocAbortCtrl.abort(); } catch (_) {}
      ocAbortCtrl = null;
    }
    lastOcrParsed = null;
    ocrDraft = null;
    if (ocrTextEl) ocrTextEl.value = '';
    if (applyBtn) applyBtn.disabled = true;
    if (confirmCb) confirmCb.checked = false;
    if (confirmBox) confirmBox.classList.add('hidden');
    if (editDiffAlert) { editDiffAlert.innerHTML = ''; editDiffAlert.classList.add('hidden'); }
    if (qtyModeBox) { qtyModeBox.innerHTML = ''; qtyModeBox.classList.add('hidden'); }
    ['ocrSym', 'ocrExp', 'ocrStrike', 'ocrRight', 'ocrSide', 'ocrQty', 'ocrAvg', 'ocrBidAsk', 'ocrNetType', 'ocrMult'].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.value = '';
    });
    const legsBox = document.getElementById('ocrLegsPreview');
    if (legsBox) legsBox.innerHTML = '';
    const incAlert = document.getElementById('ocrIncompleteAlert');
    if (incAlert) { incAlert.textContent = ''; incAlert.classList.add('hidden'); }
    document.getElementById('ssVerifyBox')?.classList.add('hidden');

    const snapToRestore = ocrPrevDraftSnapshot;
    ocrPrevDraftSnapshot = null;
    unlockSimulatorDraftForOcr();
    ocrResultSuspended = false;
    ocrSuspendedReason = '';
    if (snapToRestore) {
      restoreSimulatorDraftSnapshot(snapToRestore);
    }
    persistDraftEnvelope('CONFIRMED_DRAFT');
    markDirtyAndSchedule(true);
    showToast('已取消匯入並恢復上一單模擬結果（未寫入任何交易）');
  };
  cancelOcrImportFn = cancelOcrImportAndRestorePrevious;
  document.getElementById('btnCancelOcrImport')?.addEventListener('click', cancelOcrImportAndRestorePrevious);

  const invalidateOcrPreview = (reason = '輸入已修改', opts = {}) => {
    ocrParseGen += 1;
    if (ocrAbortCtrl) {
      try { ocrAbortCtrl.abort(); } catch (_) {}
      ocrAbortCtrl = null;
    }
    const hadPreview = Boolean(lastOcrParsed) || !document.getElementById('ssVerifyBox')?.classList.contains('hidden');
    const hasRawText = Boolean((ocrTextEl?.value || '').trim());
    lastOcrParsed = null;
    ocrDraft = null;
    if (applyBtn) applyBtn.disabled = true;
    if (confirmCb) confirmCb.checked = false;
    if (confirmBox) confirmBox.classList.add('hidden');
    if (editDiffAlert) { editDiffAlert.innerHTML = ''; editDiffAlert.classList.add('hidden'); }
    if (qtyModeBox) { qtyModeBox.innerHTML = ''; qtyModeBox.classList.add('hidden'); }

    ['ocrSym', 'ocrExp', 'ocrStrike', 'ocrRight', 'ocrSide', 'ocrQty', 'ocrAvg', 'ocrBidAsk', 'ocrNetType', 'ocrMult'].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.value = '';
    });
    const legsBox = document.getElementById('ocrLegsPreview');
    if (legsBox) legsBox.innerHTML = '';
    const incAlert = document.getElementById('ocrIncompleteAlert');
    if (incAlert && hadPreview) {
      incAlert.textContent = `⏳ ${reason}：舊預覽已即時作廢，請重新按「本機解析至核對畫面」再逐腿確認。`;
      incAlert.classList.remove('hidden');
    }
    if (!opts.skipSuspend && (hasRawText || hadPreview || ocrResultSuspended)) {
      suspendPreviousResultForOcr(`${reason}：新資料尚未解析套入，已暫停顯示上一單結果（可按「取消匯入，返回上一單」恢復）`);
    }
  };

  if (applyBtn) applyBtn.disabled = true;

  // Bind live edits on ALL editable verification fields -> single ocrDraft source of truth + invalidate prior confirmation!
  const onVerifyFieldEdited = (id) => {
    if (!ocrDraft || !lastOcrParsed) return;
    // Any edit immediately invalidates previous confirmation!
    ocrDraft.userConfirmed = false;
    if (confirmCb) confirmCb.checked = false;

    const val = (document.getElementById(id)?.value || '').trim();
    if (id === 'ocrSym') {
      const symU = val.toUpperCase();
      ocrDraft.symbol = symU;
      ocrDraft.legs.forEach((l) => { l.symbol = symU; });
    } else if (id === 'ocrExp') {
      ocrDraft.expiry = val;
      if (ocrDraft.sameOrigExpiry) {
        ocrDraft.legs.forEach((l) => { l.expiry = val; });
      } else if (ocrDraft.legs[0]) {
        ocrDraft.legs[0].expiry = val;
      }
    } else if (id === 'ocrStrike') {
      if (ocrDraft.legs[0]) ocrDraft.legs[0].strike = val;
    } else if (id === 'ocrRight') {
      if (ocrDraft.legs[0]) ocrDraft.legs[0].right = val;
    } else if (id === 'ocrSide') {
      if (ocrDraft.legs[0]) ocrDraft.legs[0].side = val;
    } else if (id === 'ocrQty') {
      ocrDraft.sets = val;
      const qNum = Number(val);
      if (Number.isInteger(qNum) && qNum > 0) {
        ocrDraft.legs.forEach((l) => {
          l.total_contracts = Number(l.per_set_ratio || 1) * qNum;
        });
      }
    } else if (id === 'ocrAvg') {
      ocrDraft.average_price = val;
    } else if (id === 'ocrNetType') {
      ocrDraft.net_type = val;
    } else if (id === 'ocrMult') {
      ocrDraft.multiplier = val;
      ocrDraft.legs.forEach((l) => { l.multiplier = val; });
    }
    renderOcrDraftUi();
  };

  ['ocrSym', 'ocrExp', 'ocrStrike', 'ocrRight', 'ocrSide', 'ocrQty', 'ocrAvg', 'ocrNetType', 'ocrMult'].forEach((id) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener('input', () => onVerifyFieldEdited(id));
    el.addEventListener('change', () => onVerifyFieldEdited(id));
  });

  confirmCb?.addEventListener('change', () => {
    if (!ocrDraft) return;
    ocrDraft.userConfirmed = Boolean(confirmCb.checked);
    renderOcrDraftUi();
  });

  // Issue C: Any change to source text, paste, broker format, after-hours flag, image, or mask IMMEDIATELY invalidates old preview!
  ['input', 'change', 'paste'].forEach((evt) => {
    ocrTextEl?.addEventListener(evt, () => invalidateOcrPreview('截圖文字已修改'));
  });
  brokerEl?.addEventListener('change', () => invalidateOcrPreview('券商格式已切換'));
  afterHoursEl?.addEventListener('change', () => invalidateOcrPreview('行情口徑已修改'));

  const drawBase = () => {
    if (!loadedImg) return;
    canvas.width = loadedImg.width;
    canvas.height = loadedImg.height;
    const ctx = canvas.getContext('2d');
    ctx.drawImage(loadedImg, 0, 0);
    canvas.classList.remove('hidden');
  };

  fileEl.addEventListener('change', () => {
    const f = fileEl.files && fileEl.files[0];
    ocrImageSig = f ? `${f.name}:${f.size}:${f.lastModified}` : '';
    ocrMaskApplied = false;
    invalidateOcrPreview('已切換截圖圖片');
    if (!f) {
      loadedImg = null;
      canvas.classList.add('hidden');
      return;
    }
    const img = new Image();
    const gen=++imageGeneration;
    img.onload = () => {
      URL.revokeObjectURL(img.src);if(gen!==imageGeneration)return;
      loadedImg = img;
      drawBase();
      showToast('已於本機載入截圖（絕不外傳第三方），舊預覽已清空，請重新解析');
    };
    img.src = URL.createObjectURL(f);
  });

  document.getElementById('btnMaskTopBar').addEventListener('click', () => {
    if (!loadedImg) return showToast('請先選擇截圖', true);
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#0b111e';
    ctx.fillRect(0, 0, canvas.width, Math.max(60, canvas.height * 0.14));
    ctx.fillStyle = '#38bdf8';
    ctx.font = 'bold 20px sans-serif';
    ctx.fillText('已遮罩帳號與敏感資訊（僅本機預覽）', 18, 36);
    ocrMaskApplied = true;
    invalidateOcrPreview('圖片遮罩狀態已更新');
  });

  document.getElementById('btnClearMask').addEventListener('click', () => {
    drawBase();
    ocrMaskApplied = false;
    invalidateOcrPreview('圖片遮罩已重設');
  });

  document.getElementById('btnOcrSample')?.addEventListener('click', () => {
    ocrTextEl.value = [
      'NVDA Dec31\u201926 155/145 Bull Put',
      'Sell 1 Dec31\u201926 155 Put (100)',
      'Buy 1 Dec31\u201926 145 Put (100)',
      'Quantity 1',
      'Bid 8.00 Ask 11.95 Last 8.70',
    ].join('\n');
    invalidateOcrPreview('已載入新範例文字');
    showToast('已填入多腿範例文字（含 iPhone Live Text 彎撇號），請按「本機解析至核對畫面」');
  });

  document.getElementById('btnParseOcrLocal').addEventListener('click', async () => {
    const raw = (ocrTextEl.value || '').trim();
    if (!raw) {
      invalidateOcrPreview('文字已清空');
      return showToast('請先貼上截圖文字或 iPhone Live Text 複製文字', true);
    }
    const reqGen = ++ocrParseGen;
    const reqSig = currentOcrInputSig();
    if (ocrAbortCtrl) {
      try { ocrAbortCtrl.abort(); } catch (_) {}
    }
    ocrAbortCtrl = new AbortController();
    if (applyBtn) applyBtn.disabled = true;
    suspendPreviousResultForOcr('正在本機解析新截圖文字，尚未套入模擬器');

    try {
      const res = await api('/api/ocr/parse-text', {
        method: 'POST',
        signal: ocrAbortCtrl.signal,
        body: {
          raw_text: raw,
          broker_hint: brokerEl.value,
          is_after_hours: afterHoursEl.checked,
        },
      });
      // Issue C & R4: Reject slow/stale async response if input or generation changed in the meantime!
      if (reqGen !== ocrParseGen || currentOcrInputSig() !== reqSig) return;

      lastOcrParsed = { ...res, _gen: reqGen, _sig: reqSig };
      ocrDraft = buildDraftFromResponse(res);
      if (confirmCb) confirmCb.checked = false;

      const f = res.fields || {};
      document.getElementById('ocrSym').value = f.symbol || '';
      document.getElementById('ocrExp').value = f.expiry || '';
      document.getElementById('ocrStrike').value = f.strike || '';
      document.getElementById('ocrRight').value = f.right || '';
      document.getElementById('ocrSide').value = f.side || '';
      // Keep Quantity input faithfully reflecting raw source (blank if omitted in raw text!)
      document.getElementById('ocrQty').value = f.quantity || '';
      document.getElementById('ocrAvg').value = f.average_price || '';
      const qParts = [f.bid ? `Bid ${f.bid}` : null, f.ask ? `Ask ${f.ask}` : null, f.last ? `Last ${f.last}` : null].filter(Boolean);
      document.getElementById('ocrBidAsk').value = qParts.join(' / ');
      document.getElementById('ocrNetType').value = f.net_type || '';
      document.getElementById('ocrMult').value = f.multiplier || '';
      document.getElementById('ssQuoteBadge').textContent = res.quote_status_label;

      renderOcrDraftUi();
      document.getElementById('ssVerifyBox').classList.remove('hidden');
      const { hardBlocks } = evaluateDraftState();
      suspendPreviousResultForOcr(
        hardBlocks.length > 0
          ? '新預覽已被阻擋（存在跨標的、乘數、日期或標題衝突），原草稿未修改'
          : '新預覽待核對確認，尚未套入模擬器（核對並按「套入完整組合至模擬器」後先顯示新結果）',
      );
      showToast(hardBlocks.length === 0
        ? `本機解析完成（共 ${ocrDraft.legs.length} 條腿）！請核對「每組比例 × 組數 ＝ 平倉總張數」後再套入`
        : '偵測到跨標的、標題衝突、日期錯誤或乘數衝突，已阻止套入，請檢查紅字提示', hardBlocks.length > 0);
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      if (reqGen !== ocrParseGen) return;
      suspendPreviousResultForOcr(`解析失敗（${err.message}），原草稿未修改`);
      showToast(err.message, true);
    }
  });

  applyBtn.addEventListener('click', () => {
    // Issue C: Double-verify generation & live source match before applying!
    if (!lastOcrParsed || !ocrDraft || lastOcrParsed._gen !== ocrParseGen || lastOcrParsed._sig !== currentOcrInputSig()) {
      invalidateOcrPreview('來源內容已變動');
      return showToast('輸入文字／設定已修改，舊預覽已作廢，請先重新解析再套入！', true);
    }
    const { hardBlocks, needsConfirm, canApplyNow } = evaluateDraftState();
    if (!canApplyNow) {
      if (hardBlocks.length > 0) return showToast(hardBlocks[0], true);
      if (needsConfirm && !ocrDraft.userConfirmed) return showToast('請先勾選確認核對差異／組數口徑後再套入！', true);
      return showToast('未能確認完整組合，已阻止套入！', true);
    }

    // Issue 1 & 3 & R6 & R7: Unlock & discard old snapshot, clear any partial-restore block, start from CLEAN DRAFT!
    ocPartialRestoreBlocked = false;
    ocPartialRestoreReason = '';
    ocrPrevDraftSnapshot = null;
    unlockSimulatorDraftForOcr();
    ocrResultSuspended = false;
    ocrSuspendedReason = '';
    legsEditorGen += 1;
    clearOrderCheckVerification('套入 OCR 核對組合', { allowDuringOcrSuspend: true });
    document.getElementById('ocFees').value = '0';
    const tgtNetEl = document.getElementById('ocTargetNetDollars');
    if (tgtNetEl) tgtNetEl.value = '';
    const custPctEl = document.getElementById('ocCustomTpPct');
    if (custPctEl) custPctEl.value = '';

    const sym = ocrDraft.symbol;
    const appliedAvg = ocrDraft.average_price;
    const effSets = String(ocrDraft.sets);
    const effMult = String(ocrDraft.multiplier || '100');

    document.getElementById('ocSymbol').value = sym;
    lastOrderCheckSymbol = sym;
    syncXspSettlementHint();
    if (ocrDraft.net_type) document.getElementById('ocNetType').value = ocrDraft.net_type;
    // NEVER fabricate fill price from Bid/Ask/Last! Leave ocPrice blank if no actual fill price!
    document.getElementById('ocPrice').value = ocrDraft.average_price || '';
    // ALWAYS overwrite ocSets from verified ocrDraft (NEVER leave previous simulator sets like 3!)
    document.getElementById('ocSets').value = effSets;
    document.getElementById('ocMult').value = effMult;

    // Sync ocIntent to recognized header strategy when clean & matching
    const stratMap = {
      BULL_PUT: 'S04',
      BEAR_PUT: 'S08',
      BULL_CALL: 'S03',
      BEAR_CALL: 'S09',
      IRON_CONDOR: 'S10',
      DIAGONAL: 'DIAGONAL_SPREAD',
      CALENDAR: 'CALENDAR_SPREAD',
    };
    const hdrStrat = lastOcrParsed.header_meta?.strategy;
    const intentEl = document.getElementById('ocIntent');
    if (hdrStrat && stratMap[hdrStrat] && intentEl && Array.from(intentEl.options).some((o) => o.value === stratMap[hdrStrat])) {
      intentEl.value = stratMap[hdrStrat];
    }

    // Single source of truth: build simulator legs strictly from verified ocrDraft.legs using per_set_ratio (NEVER raw total!)
    ocLegs = ocrDraft.legs.map((l) => ({
      asset_class: 'OPTION',
      symbol: l.symbol || sym,
      right: l.right,
      side: l.side,
      strike: String(l.strike),
      expiry: l.expiry,
      ratio: String(l.per_set_ratio || '1'),
      multiplier: effMult,
    }));

    // R3: Only clear suspension and render new result once Apply succeeds!
    ocrResultSuspended = false;
    ocrSuspendedReason = '';
    lastOcrParsed = null;
    ocrDraft = null;
    if (applyBtn) applyBtn.disabled = true;
    document.getElementById('ssVerifyBox')?.classList.add('hidden');

    renderLegsEditor();
    persistDraftEnvelope('OCR_APPLIED');
    markDirtyAndSchedule(true);
    showToast(`已由 OCR 核對畫面套入 ${ocLegs.length} 條腿（${effSets} 組，乘數 ${effMult}）至模擬器${appliedAvg ? '' : '（未有成交價，請手動輸入實際淨價）'}`);
  });
}
