import { api, esc, fmtUsd, pnlClass, showToast } from './api.js';
import { renderPayoffChart } from './charts.js';

let ocLegs = [
  { asset_class: 'OPTION', right: 'PUT', side: 'SELL', strike: '100', expiry: '2026-11-20', ratio: '1', multiplier: '100' },
  { asset_class: 'OPTION', right: 'PUT', side: 'BUY', strike: '95', expiry: '2026-11-20', ratio: '1', multiplier: '100' },
];
let cachedStrategies = [];
let onSendToTradeCallback = null;

export function initOrderCheck(strategies, onSendToTrade) {
  cachedStrategies = strategies || [];
  onSendToTradeCallback = onSendToTrade;

  const tplSel = document.getElementById('ocTemplateSelect');
  tplSel.innerHTML = '<option value="">— 載入策略範本 (S01–S14 / 個人) —</option>' +
    cachedStrategies.map((s) => `<option value="${esc(s.id)}">${esc(s.id)}｜${esc(s.name_zh)} (${esc(s.excel_cell)})</option>`).join('');

  tplSel.addEventListener('change', () => {
    if (!tplSel.value) return;
    loadStrategyIntoOrderCheck(tplSel.value);
  });

  document.getElementById('btnAddOcLeg').addEventListener('click', () => {
    ocLegs.push({ asset_class: 'OPTION', right: 'PUT', side: 'BUY', strike: '95', expiry: '2026-11-20', ratio: '1', multiplier: '100' });
    renderLegsEditor();
    runOrderCheck();
  });

  document.getElementById('btnRunOrderCheck').addEventListener('click', runOrderCheck);

  document.getElementById('btnPresetT05').addEventListener('click', () => {
    document.getElementById('ocIntent').value = 'S04';
    document.getElementById('ocSymbol').value = 'TEST';
    document.getElementById('ocNetType').value = 'DEBIT';
    document.getElementById('ocPrice').value = '4.44';
    document.getElementById('ocSets').value = '1';
    document.getElementById('ocFees').value = '0';
    ocLegs = [
      { asset_class: 'OPTION', right: 'PUT', side: 'BUY', strike: '100', expiry: '2026-11-20', ratio: '1', multiplier: '100' },
      { asset_class: 'OPTION', right: 'PUT', side: 'SELL', strike: '95', expiry: '2026-11-20', ratio: '1', multiplier: '100' },
    ];
    renderLegsEditor();
    runOrderCheck();
    showToast('已載入 T05 方向倒轉示範：意圖 Bull Put，實際輸入 Bear Put');
  });

  document.getElementById('btnPresetT10').addEventListener('click', () => {
    loadStrategyIntoOrderCheck('PERSONAL_MC_2_1');
    showToast('已載入 麥記全餐（個人 2:1 NVDA 範本，無預填報價與持股）');
  });

  document.getElementById('btnSendToTrade').addEventListener('click', () => {
    if (onSendToTradeCallback) {
      onSendToTradeCallback(collectOrderCheckPayload());
    }
  });

  initScreenshotRedactor();
  renderLegsEditor();
  runOrderCheck();
}

export function loadStrategyIntoOrderCheck(strategyId) {
  const s = cachedStrategies.find((x) => x.id === strategyId);
  if (!s) return;
  document.getElementById('ocIntent').value = s.id === 'PERSONAL_MC_2_1' || s.id === 'EXTRA_CALENDAR' ? 'UNDECIDED' : s.id;
  document.getElementById('ocSymbol').value = s.default_symbol || 'TEST';
  document.getElementById('ocNetType').value = s.cashflow_type === 'CREDIT' ? 'CREDIT' : 'DEBIT';
  document.getElementById('ocPrice').value = s.id === 'PERSONAL_MC_2_1' ? '0.00' : (s.cashflow_type === 'CREDIT' ? '1.20' : '2.00');
  document.getElementById('ocSets').value = '1';
  document.getElementById('ocFees').value = '0';
  ocLegs = (s.default_legs || []).map((l) => ({
    asset_class: l.asset_class || 'OPTION',
    right: l.right || 'PUT',
    side: l.side || 'SELL',
    strike: l.strike || '100',
    expiry: l.asset_class === 'STOCK' ? '' : (l.expiry_role === 'FAR' ? '2028-01-21' : '2026-11-20'),
    ratio: l.ratio || '1',
    multiplier: l.multiplier || (l.asset_class === 'STOCK' ? '1' : '100'),
  }));
  renderLegsEditor();
  runOrderCheck();
}

function renderLegsEditor() {
  const container = document.getElementById('ocLegsList');
  container.innerHTML = ocLegs.map((leg, idx) => `
    <div class="leg-row" data-idx="${idx}">
      <select data-field="asset_class">
        <option value="OPTION" ${leg.asset_class === 'OPTION' ? 'selected' : ''}>期權</option>
        <option value="STOCK" ${leg.asset_class === 'STOCK' ? 'selected' : ''}>正股</option>
      </select>
      <select data-field="side">
        <option value="SELL" ${leg.side === 'SELL' ? 'selected' : ''}>賣出 STO</option>
        <option value="BUY" ${leg.side === 'BUY' ? 'selected' : ''}>買入 BTO</option>
      </select>
      <select data-field="right" ${leg.asset_class === 'STOCK' ? 'disabled' : ''}>
        <option value="PUT" ${leg.right === 'PUT' ? 'selected' : ''}>Put</option>
        <option value="CALL" ${leg.right === 'CALL' ? 'selected' : ''}>Call</option>
        <option value="STOCK" ${leg.right === 'STOCK' ? 'selected' : ''}>Stock</option>
      </select>
      <input data-field="strike" type="number" step="0.5" value="${esc(leg.strike)}" title="行使價／持股成本" placeholder="行使價" />
      <input data-field="expiry" type="date" value="${esc(leg.expiry || '')}" ${leg.asset_class === 'STOCK' ? 'disabled' : ''} />
      <input data-field="ratio" type="number" min="1" step="1" value="${esc(leg.ratio || 1)}" title="比例／股數" />
      <button type="button" class="btn btn-small btn-del-leg" data-idx="${idx}">✕</button>
    </div>
  `).join('');

  container.querySelectorAll('.leg-row').forEach((row) => {
    const idx = Number(row.dataset.idx);
    row.querySelectorAll('select, input').forEach((el) => {
      el.addEventListener('change', () => {
        const f = el.dataset.field;
        ocLegs[idx][f] = el.value;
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
            ocLegs[idx].expiry = '2026-11-20';
          }
          renderLegsEditor();
        }
        runOrderCheck();
      });
    });
  });
  container.querySelectorAll('.btn-del-leg').forEach((btn) => {
    btn.addEventListener('click', () => {
      if (ocLegs.length <= 1) return;
      ocLegs.splice(Number(btn.dataset.idx), 1);
      renderLegsEditor();
      runOrderCheck();
    });
  });
}

function collectOrderCheckPayload() {
  const sym = (document.getElementById('ocSymbol').value || 'TEST').trim().toUpperCase();
  const mult = document.getElementById('ocMult').value || '100';
  const legs = ocLegs.map((l) => ({
    ...l,
    symbol: sym,
    multiplier: l.asset_class === 'STOCK' ? '1' : mult,
    open_action: l.asset_class === 'STOCK' ? l.side : (l.side === 'SELL' ? 'STO' : 'BTO'),
  }));
  const gkSpot = document.getElementById('gkSpot').value;
  const gkStrike = document.getElementById('gkStrike').value;
  const gkDte = document.getElementById('gkDte').value;
  const gkIv = document.getElementById('gkIv').value;
  const firstOpt = legs.find((l) => l.asset_class === 'OPTION');
  return {
    intended_strategy: document.getElementById('ocIntent').value,
    symbol: sym,
    legs,
    net_type: document.getElementById('ocNetType').value,
    price: document.getElementById('ocPrice').value || '0',
    sets: document.getElementById('ocSets').value || '1',
    multiplier: mult,
    total_fees: document.getElementById('ocFees').value || '0',
    tick_size: document.getElementById('ocTick').value || null,
    include_fees_in_tp: document.getElementById('ocIncludeFees').checked,
    target_net_profit_dollars: document.getElementById('ocTargetNetDollars').value || null,
    verified_cash: document.getElementById('ocVerifiedCash').value || null,
    verified_stock_shares: document.getElementById('ocVerifiedShares').value || null,
    greeks_input: (gkSpot || gkStrike || gkDte || gkIv) ? {
      right: firstOpt ? firstOpt.right : 'PUT',
      side: firstOpt ? firstOpt.side : 'SELL',
      spot: gkSpot || null,
      strike: gkStrike || null,
      dte: gkDte || null,
      iv: gkIv || null,
    } : null,
  };
}

export async function runOrderCheck() {
  const out = document.getElementById('ocResultArea');
  try {
    const payload = collectOrderCheckPayload();
    const res = await api('/api/order-check', { method: 'POST', body: payload });
    const pf = res.payoff;
    const rec = pf.recognized;
    const qc = res.quote_clarification;
    const tp = res.take_profit;

    let html = '';
    if (res.intent_check && !res.intent_check.matches_intent) {
      html += `<div class="alert-item danger" style="margin-bottom:10px;"><strong>${esc(res.intent_check.alert)}</strong></div>`;
    }

    const dirBadge = payload.net_type === 'CREDIT'
      ? '<span class="tag tag-credit">↓ 開倉收錢 CREDIT</span>'
      : '<span class="tag tag-debit">↑ 開倉畀錢 DEBIT</span>';

    html += `
      <div class="pos-card" style="margin-bottom:10px;">
        <div class="pos-top">
          <div>
            <span class="tag tag-info">${esc(rec.strategy_code)}</span>
            <strong>${esc(rec.strategy_name)}</strong>
          </div>
          ${dirBadge}
        </div>
        <div class="kv-row" style="margin-top:8px;"><span>每股報價 / 每組金額 / 成張單總額</span><span class="mono">$${esc(qc.per_share_quote)} ／ $${esc(qc.per_set_amount)} ／ <strong>$${esc(qc.total_order_amount)}</strong></span></div>
        <div class="kv-row"><span>到期最大毛利 / 扣費淨利</span><span class="mono val-pos">${pf.has_unbounded_profit ? '理論無上限' : `${fmtUsd(pf.max_gross_profit)} ／ ${fmtUsd(pf.max_net_profit)}`}</span></div>
        <div class="kv-row"><span>理論最大毛虧 / 連費最壞虧損</span><span class="mono val-neg">${pf.has_unbounded_loss ? '⚠️ 無上限（須核對券商保證金）' : `${fmtUsd(pf.max_gross_loss)} ／ ${fmtUsd(pf.max_net_loss)}`}</span></div>
        <div class="kv-row"><span>打和點 Breakeven（毛）</span><span class="mono">${(pf.breakevens_gross || []).length ? pf.breakevens_gross.join(' / ') : '見跨期／無固定點'}</span></div>
        <div class="kv-row"><span>交割口徑</span><span>${rec.settlement_style === 'CASH_EUROPEAN' ? '歐式現金結算（不接貨／不交股）' : '美式實物交收（留意指派與除息）'}</span></div>
      </div>
    `;

    if (pf.same_expiry_formula_blocked) {
      html += `<div class="alert-item warn" style="margin-bottom:10px;">⚠️ ${esc(pf.block_reason)}</div>`;
    }
    if (rec.warnings && rec.warnings.length) {
      html += `<div class="alerts-list" style="margin-bottom:10px;">${rec.warnings.map((w) => `<div class="alert-item ${w.includes('裸賣') || w.includes('警告') ? 'danger' : 'warn'}">${esc(w)}</div>`).join('')}</div>`;
    }

    // Take Profit Table
    html += `<div class="pos-card" style="margin-bottom:10px;">
      <div class="pos-top"><strong>止盈平倉限價建議（${esc(tp.closing_action)}）</strong><span class="tag tag-neutral">價位 ${esc(tp.tick_size || '未知')}</span></div>
      <div class="muted-note" style="margin:4px 0;">平倉逐腿方向（先對現倉，絕不反開新倉）：${(tp.closing_legs || []).map((l) => `<span class="tag tag-info">${esc(l.label)}</span>`).join(' ')}</div>
    `;
    if (tp.unbounded_or_no_width) {
      html += `<p class="muted-note">${esc(tp.message)}</p>`;
    } else {
      html += `<table class="data-table"><thead><tr><th>目標毛利</th><th>未取整</th><th>限價/股</th><th>平倉總收付</th><th>備註</th></tr></thead><tbody>`;
      (tp.targets || []).forEach((t) => {
        html += `<tr>
          <td class="mono">${esc(t.target_pct)}% (${fmtUsd(t.target_gross_profit)})</td>
          <td class="mono">${esc(t.raw_limit_per_share)}</td>
          <td class="mono"><strong>${t.limit_price_per_share !== null ? `$${esc(t.limit_price_per_share)}` : '不可達／未取整'}</strong></td>
          <td class="mono">${t.total_close_cashflow !== null ? fmtUsd(t.total_close_cashflow, true) : '—'}</td>
          <td>${esc(t.rounding_note)}</td>
        </tr>`;
      });
      if (tp.custom_net_profit_target) {
        const c = tp.custom_net_profit_target;
        html += `<tr>
          <td class="mono"><strong>自訂淨賺 ${fmtUsd(c.target_net_profit)}</strong></td>
          <td class="mono">${esc(c.raw_limit_per_share)}</td>
          <td class="mono"><strong>${c.limit_price_per_share !== null ? `$${esc(c.limit_price_per_share)}` : '不可達'}</strong></td>
          <td class="mono">${c.total_close_cashflow !== null ? fmtUsd(c.total_close_cashflow, true) : '—'}</td>
          <td>含開平費用扣減後</td>
        </tr>`;
      }
      html += `</tbody></table><p class="muted-note" style="margin-top:6px;">${esc(tp.disclaimer)}</p>`;
    }
    html += `</div>`;

    // Greeks block if provided
    if (res.greeks) {
      const g = res.greeks;
      html += `<div class="pos-card"><strong>Greeks 估算</strong>`;
      if (!g.available) {
        html += `<p class="muted-note">${esc(g.reason)}</p>`;
      } else {
        html += `<div class="kv-row"><span>持倉 Delta（保留方向） / 條件參考 |Delta|</span><span class="mono">${g.delta} ／ |${g.abs_delta}|</span></div>
          <div class="kv-row"><span>Gamma / Theta(日) / Vega(1%) / Rho</span><span class="mono">${g.gamma} / ${g.theta_daily} / ${g.vega_1pct} / ${g.rho_1pct}</span></div>
          <p class="muted-note">${esc(g.note)}</p>`;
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
    out.innerHTML = `<div class="alert-item danger">${esc(err.message)}</div>`;
  }
}

function initScreenshotRedactor() {
  const fileEl = document.getElementById('ssFile');
  const canvas = document.getElementById('ssCanvas');
  let loadedImg = null;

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
    if (!f) return;
    const img = new Image();
    img.onload = () => { loadedImg = img; drawBase(); showToast('已於本機載入截圖（絕不上傳），可按一鍵遮罩敏感資料'); };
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
  });

  document.getElementById('btnClearMask').addEventListener('click', drawBase);
}
