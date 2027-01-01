import test from 'node:test';
import assert from 'node:assert/strict';
import {
  displayQuotes,
  estimate,
  modelFor,
  progressMarkup,
  units,
  spreadWidth,
} from '../frontend/js/profit242.js';
const now = Date.parse('2028-01-03T19:00:00Z');
function fixture(mark = '0.45', minutes = 2, expiry = '2028-01-24') {
  const legs = [
    ['BUY', 'PUT', 45],
    ['SELL', 'PUT', 50],
    ['SELL', 'CALL', 60],
    ['BUY', 'CALL', 65],
  ].map(([side, right, strike]) => ({
    symbol: 'XYZ',
    side,
    right,
    strike,
    expiry,
    asset_class: 'OPTION',
    multiplier: 100,
    is_standard: 1,
    ratio: 1,
  }));
  const trade = {
    id: 'a',
    symbol: 'XYZ',
    currency: 'USD',
    contract_key: 'example',
    primary_expiry: expiry,
    strategy_code: 'S10',
    net_type: 'CREDIT',
    legs,
    remaining_entry: '1.5000',
    remaining_sets: '2',
    remaining_open_fee: '2.39',
    lot_multiplier: '100',
    lot_side: 'SHORT',
    status: 'OPEN',
  };
  const item = {
    trade_id: trade.id,
    remaining_qty: '2',
    contract_key: 'example',
    mark_price: mark,
    quoted_at: { utc: new Date(now - minutes * 60000).toISOString() },
    status: 'VALID',
    unrealized_net_pnl: '207.61',
  };
  const d = { trades: [trade], kpis: { unrealized_pnl: { items: [item] } } };
  const quotes = () => displayQuotes(d, now);
  const model = () => modelFor(trade, quotes());
  return { trade, item, d, quotes, model };
}
test('whole-cent targets and exact level', () => {
  const m = fixture().model();
  assert.deepEqual(
    m.targets.map((t) => t.cents),
    [75, 45, 30],
  );
  assert.equal(m.pct, 70);
  assert.match(progressMarkup(m), /已達 70%/);
  assert.equal(fixture('0.4501').model().targets[1].hit, false);
  assert.equal(fixture('0.00').model().pct, 100);
});
test('fractional quotes and whole-cent buyback shortcuts', () => {
  const { model, trade } = fixture('0.455');
  trade.remaining_entry = '1.52';
  assert.equal(model().targets[1].cents, 45);
  assert.match(progressMarkup(model()), /≤ \$0.456/);
  assert.equal(model().targets[1].hit, true);
});
test('remaining quantity and both fees in cents, including explicit zero', () => {
  const { trade, model } = fixture();
  trade.status = 'PARTIAL';
  const m = model();
  assert.deepEqual(estimate(m, m.mark, null), { gross: 21000, afterOpen: 20761, net: null, left: 9000 });
  assert.equal(estimate(m, m.mark, 0).net, 20761);
  assert.equal(estimate(m, m.mark, 299).net, 20462);
  assert.equal(estimate(m, 50001, 0), null);
  assert.equal(estimate(m, -1, 0), null);
  assert.equal(estimate(m, null, 0), null);
});
test('invalid prices do not imply zero or a hit', () => {
  for (const mark of ['', '5.01', 'NaN', '-1', '1e-1', null]) {
    const { quotes, model } = fixture(mark);
    assert.equal(quotes().value, null);
    assert.equal(model().pct, null);
    assert.doesNotMatch(progressMarkup(model()), /已達/);
  }
  assert.equal(units('.1'), 1000);
  assert.equal(units('.123', 2), null);
});
test('15-minute boundary, timestamp sanity, missing and stale flags', () => {
  assert.equal(fixture('0.45', 14.999).quotes().value, 207.61);
  for (const minutes of [15, 17, -2]) {
    const { quotes, model } = fixture('0.45', minutes);
    assert.equal(quotes().value, null);
    assert.equal(model().mark, null);
  }
  const { model, item, quotes } = fixture();
  item.quoted_at = null;
  assert.equal(model().mark, null);
  item.status = 'MISSING_QUOTE';
  assert.match(progressMarkup(model()), /待報價/);
  item.status = 'STALE_QUOTE';
  assert.match(progressMarkup(model()), /報價已過期/);
  assert.equal(quotes().value, null);
});
test('only include available marks in mixed KPI', () => {
  const { d, item, quotes } = fixture();
  d.kpis.unrealized_pnl.items.push({ ...item, trade_id: 'b', status: 'MISSING_QUOTE' });
  assert.equal(quotes().value, 207.61);
  assert.match(quotes().formula, /1 筆未計/);
});
test('21 days, expiry, past expiry and negative progress', () => {
  assert.match(progressMarkup(fixture('1.70').model()), /浮虧/);
  assert.match(progressMarkup(fixture().model()), /注意 · 距到期 21 日/);
  assert.match(progressMarkup(fixture('0.5', 2, '2028-01-03').model()), /今日到期/);
  const past = fixture('0.01', 2, '2028-01-02');
  assert.equal(past.quotes().value, null);
  assert.doesNotMatch(progressMarkup(past.model()), /已達|act-estimate/);
});
test('unsupported and ambiguous lots are suppressed', () => {
  for (const delta of [
    { net_type: 'DEBIT' },
    { lot_side: 'LONG' },
    { open_price_includes_fees: true },
    { needs_reconciliation: true },
    { remaining_sets: 3 },
    { lot_multiplier: 10 },
    { status: 'CLOSED' },
    { contract_key: 'other' },
    { remaining_open_fee: null },
  ]) {
    const { trade, model } = fixture();
    Object.assign(trade, delta);
    assert.equal(model(), null);
  }
  const { d, model, item } = fixture();
  d.kpis.unrealized_pnl.items.push({ ...item });
  assert.equal(model(), null);
});
test('same expiry verticals and contract validation', () => {
  const { trade } = fixture();
  const legs = trade.legs;
  trade.legs = legs.slice(0, 2);
  trade.strategy_code = 'S04';
  assert.equal(spreadWidth(trade), 50000);
  trade.legs = legs.slice(2);
  trade.strategy_code = 'S09';
  assert.equal(spreadWidth(trade), 50000);
  trade.legs[1].expiry = '2028-01-25';
  assert.equal(spreadWidth(trade), 0);
});
