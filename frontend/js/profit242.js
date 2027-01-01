// Display-only calculations. All quote prices are ten-thousandths, cash is in cents.
import { esc, fmtUsd, openModal, pnlClass } from './api.js?v=2.4.2';

const MAX_AGE = 15 * 60 * 1000;
const levels = [50, 70, 80];
const ny = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'America/New_York',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
});
const nyClock = new Intl.DateTimeFormat('zh-HK', {
  timeZone: 'America/New_York',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
});
export const todayNY = (now) => ny.format(now);
export function units(value, digits = 4) {
  const parts = String(value)
    .replace(/^\./, '0.')
    .match(/^(\d{1,9})(?:\.(\d+))?$/);
  if (!parts || (parts[2] || '').length > digits) return null;
  return Number(parts[1] + (parts[2] || '').padEnd(digits, '0'));
}
const px = (n) =>
  '$' +
  (n / 10000)
    .toFixed(4)
    .replace(/(\.\d\d)0{1,2}$/, '$1')
    .replace(/(\.\d{3})0$/, '$1');
const stamp = (it) => Date.parse(it?.quoted_at?.utc || it?.quoted_at_utc || '');
const dte = (t, today) => (Date.parse(t.primary_expiry) - Date.parse(today)) / 86400000;
function wing(legs, right) {
  const strike = (side) => units(legs.find((l) => l.right === right && l.side === side)?.strike);
  const buy = strike('BUY'),
    sell = strike('SELL');
  if (!buy || !sell) return 0;
  return right === 'PUT' ? sell - buy : buy - sell;
}

// Limit signals to standard, single-expiry credit verticals and iron condors.
export function spreadWidth(t) {
  const ls = t.legs || [];
  if (
    t.net_type !== 'CREDIT' ||
    t.currency !== 'USD' ||
    !t.primary_expiry ||
    !ls.every(
      (l) =>
        l.asset_class === 'OPTION' &&
        Number(l.multiplier) === 100 &&
        Number(l.is_standard) === 1 &&
        l.expiry === t.primary_expiry &&
        Number(l.ratio) === 1 &&
        l.symbol === t.symbol,
    )
  )
    return 0;
  const put = wing(ls, 'PUT'),
    call = wing(ls, 'CALL');
  if (ls.length === 2 && t.strategy_code === 'S04' && put > 0) return put;
  if (ls.length === 2 && t.strategy_code === 'S09' && call > 0) return call;
  if (ls.length === 4 && t.strategy_code === 'S10' && put > 0 && call > 0) {
    const short = (r) => Number(ls.find((l) => l.right === r && l.side === 'SELL').strike);
    if (short('PUT') < short('CALL')) return Math.max(put, call);
  }
  return 0;
}

export function displayQuotes(dashboard, now = Date.now()) {
  const today = todayNY(now),
    trades = new Map(dashboard.trades.map((t) => [t.id, t]));
  const byTrade = new Map();
  let total = 0,
    missing = 0,
    nextCheck = Infinity;
  const items = dashboard.kpis.unrealized_pnl.items.map((raw) => {
    const t = trades.get(raw.trade_id);
    const at = stamp(raw),
      age = now - at;
    let it = raw;
    if (it.status === 'VALID') {
      const width = t && spreadWidth(t),
        mark = units(it.mark_price);
      let note;
      if (t?.primary_expiry && dte(t, today) < 0) note = '已過到期日，請核對結算';
      else if (mark == null || (width && mark > width) || !Number.isFinite(at) || age < -60000)
        note = '報價待核對';
      else if (age >= MAX_AGE) note = '報價已過期';
      if (note) it = { ...it, status: 'EXCLUDED', note, unrealized_net_pnl: null };
      else nextCheck = Math.min(nextCheck, at + MAX_AGE);
    }
    if (it.status === 'VALID') total += Math.round(Number(it.unrealized_net_pnl) * 100);
    else missing++;
    if (!byTrade.has(it.trade_id)) byTrade.set(it.trade_id, []);
    byTrade.get(it.trade_id).push(it);
    return it;
  });
  const value = missing && missing === items.length ? null : total / 100;
  const formula = !items.length
    ? '暫無未平倉持倉'
    : missing
      ? value == null
        ? '未能估算，請核對報價'
        : `只計有效報價，${missing} 筆未計`
      : '已扣開倉費，未扣平倉費';
  return { byTrade, items, today, value, formula, nextCheck };
}

export function modelFor(t, quotes) {
  const lots = quotes.byTrade.get(t.id) || [];
  const entry = units(t.remaining_entry),
    qty = Number(t.remaining_sets),
    width = spreadWidth(t);
  const fee = units(t.remaining_open_fee, 2),
    days = dte(t, quotes.today);
  if (
    !width ||
    t.open_price_includes_fees ||
    !entry ||
    entry >= width ||
    !Number.isInteger(days) ||
    t.needs_reconciliation ||
    !['OPEN', 'PARTIAL'].includes(t.status) ||
    !Number.isInteger(qty) ||
    qty < 1 ||
    qty > 100000 ||
    fee == null ||
    lots.length !== 1 ||
    Number(lots[0].remaining_qty) !== qty ||
    Number(t.lot_multiplier) !== 100 ||
    t.lot_side !== 'SHORT' ||
    t.contract_key !== lots[0].contract_key
  )
    return null;
  const it = lots[0],
    at = stamp(it);
  const mark = it.status === 'VALID' && days >= 0 ? units(it.mark_price) : null;
  // Use cents for ordinary quotes. Preserve sub-cent marks (e.g. midpoints)
  // for comparisons, keeping the preset buyback prices in whole cents.
  const tick = mark != null && mark % 100 ? 1 : 100;
  const targets = levels.map((level) => {
    const limit = Math.floor((entry * (100 - level)) / (100 * tick)) * tick;
    return { level, limit, cents: Math.floor(limit / 100), hit: mark != null && mark <= limit };
  });
  const pct = mark == null ? null : ((entry - mark) * 100) / entry;
  const status =
    days < 0
      ? '已到期，請核對結算'
      : it.status === 'MISSING_QUOTE'
        ? '待報價'
        : it.status === 'STALE_QUOTE'
          ? '報價已過期'
          : mark == null
            ? it.note || '待核對'
            : '';
  const basis = JSON.stringify([t.contract_key, entry, qty, fee, width, at]);
  return {
    id: t.id,
    basis,
    entry,
    qty,
    width,
    fee,
    days,
    targets,
    pct,
    mark,
    status,
    at,
    label: `${t.symbol} · ${t.primary_expiry} · ${qty} 組`,
  };
}

// A price unit of $0.0001 times 100 gives one cent per set.
export function estimate(m, price, closeFee) {
  if (price == null || price < 0 || price > m.width) return null;
  const gross = (m.entry - price) * m.qty;
  const afterOpen = gross - m.fee;
  return { gross, afterOpen, net: closeFee == null ? null : afterOpen - closeFee, left: price * m.qty };
}

export function progressMarkup(m) {
  if (!m) return '';
  const e = estimate(m, m.mark, null);
  const reached = m.targets.filter((t) => t.hit).at(-1);
  const state = !e ? m.status : m.pct < 0 ? '浮虧' : reached ? `已達 ${reached.level}%` : '未達 50%';
  const tone = !e ? 'wait' : e.afterOpen < 0 ? 'loss' : reached ? 'hit' : 'base';
  const caption =
    m.days < 0 ? '已過期' : m.days === 0 ? '今日到期' : `${m.days <= 21 ? '注意 · ' : ''}距到期 ${m.days} 日`;
  const time = Number.isFinite(m.at) ? `美東 ${nyClock.format(m.at)} 更新` : '未有組合價';
  const value = e ? `${m.pct.toFixed(2)}%` : '—';
  return `<section class="tp-view ${tone}" aria-label="止賺進度">
    <div class="tp-header">
      <span>止賺進度 · 未扣費</span>
      <span class="tp-days ${m.days <= 21 ? 'soon' : ''}">${caption}</span>
    </div>
    <div class="tp-main">
      <div class="tp-score"><strong>${value}</strong><span>${esc(state)}</span></div>
      <span>開倉收 ${px(m.entry)}　買回參考價 ${e ? px(m.mark) : '—'}</span>
    </div>
    ${e ? `<div class="tp-track" aria-hidden="true"><i style="width:${Math.max(0, Math.min(100, m.pct))}%"></i></div>` : ''}
    <div class="tp-grid">
      ${m.targets
        .map(
          (t) => `<div class="tp-goal ${t.hit ? 'reached' : ''}">
        <span>${t.hit ? '✓ ' : ''}${t.level}%</span><b>${'≤ ' + px(t.limit)}</b></div>`,
        )
        .join('')}
    </div>
    ${
      e
        ? `<div class="tp-money"><span>扣開倉費後 <b class="${pnlClass(e.afterOpen)}">${fmtUsd(e.afterOpen / 100, true)}</b></span>
      <span>剩餘最大毛利 <b>${fmtUsd(e.left / 100)}</b></span></div>`
        : ''
    }
    <div class="tp-foot"><span>${esc(time)} · 非即時</span>
      ${
        m.days < 0
          ? ''
          : `<div class="tp-buttons">
        <button type="button" class="btn btn-outline act-quote">更新報價</button>
        <button type="button" class="btn btn-primary act-estimate">試算平倉</button></div>`
      }
    </div>
  </section>`;
}

export function showEstimate(m) {
  if (!m || m.days < 0) return;
  openModal(
    '平倉試算',
    `<section class="tp-estimate" data-trade="${esc(m.id)}" data-basis="${esc(m.basis)}">
    <strong>${esc(m.label)}</strong>
    <p>只作試算，唔會落單或改帳本。組合價愈低，買回成本愈少。</p>
    ${m.mark == null ? '' : `<p id="tpAssumption" data-until="${m.at + MAX_AGE}">參考價於美東 ${nyClock.format(m.at)} 更新，非即時成交價。</p>`}
    <div class="form-grid">
      <label>假設買回價（每組報價）<input id="tpCost" type="text" inputmode="decimal" placeholder="輸入組合價" value="${m.mark == null ? '' : m.mark / 10000}"></label>
      <label>預計平倉總費用（美元）<input id="tpFee" type="text" inputmode="decimal" placeholder="未填時只扣開倉費"></label>
    </div>
    <div class="tp-presets">${m.targets
      .filter((t) => t.cents)
      .map(
        (t) =>
          `<button type="button" class="btn btn-secondary" data-cents="${t.cents}">${t.level}% · ${fmtUsd(t.cents / 100)}</button>`,
      )
      .join('')}</div>
    <div id="tpResult" aria-live="polite"></div>
    <details><summary>點樣計？</summary>
      <p>止賺進度 ＝（開倉收取價 − 買回價）÷ 開倉收取價。100% 代表保留全部開倉期權金，未計費用。</p>
      <p>淨盈虧 ＝（${px(m.entry)} − 買回價）× 100 × ${m.qty} − 餘倉開倉費 − 平倉總費用。只計未平倉部分。</p>
      <p>試算快捷鍵嘅買回價向下取整至美仙。實際成交價、最小報價單位同費用以券商為準。</p>
    </details></section>`,
  );
  const cost = document.getElementById('tpCost'),
    fee = document.getElementById('tpFee');
  const result = document.getElementById('tpResult');
  function draw() {
    const value = units(cost.value),
      feeCents = units(fee.value, 2);
    const e = estimate(m, value, feeCents);
    if (!e || (fee.value && feeCents == null)) {
      result.textContent = !e
        ? `請填 0 至 ${px(m.width)} 嘅組合價，最多 4 位小數。`
        : '請填非負費用，最多 2 位小數。';
      return;
    }
    const pnl = e.net ?? e.afterOpen;
    result.innerHTML = `<div class="kv-row">毛盈虧 <b>${fmtUsd(e.gross / 100, true)}</b></div>
      <div class="kv-row">餘倉開倉費 <b>${fmtUsd(m.fee / 100)}</b></div>
      <div class="kv-row">平倉總費用 <b>${e.net == null ? '待填' : fmtUsd(feeCents / 100)}</b></div>
      <div class="tp-total">${e.net == null ? '未扣平倉費' : '預計淨盈虧'}<strong class="${pnlClass(pnl)}">${fmtUsd(pnl / 100, true)}</strong></div>`;
  }
  cost.oninput = fee.oninput = draw;
  document.querySelectorAll('.tp-presets button').forEach(
    (b) =>
      (b.onclick = () => {
        cost.value = (Number(b.dataset.cents) / 100).toFixed(2);
        draw();
      }),
  );
  draw();
}
