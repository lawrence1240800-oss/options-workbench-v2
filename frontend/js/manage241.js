import { api, esc, openModal, closeModal, showToast, fmtUsd } from './api.js?v=2.4.2';

const $ = (s) => document.querySelector(s);
const labels = {
  name: '資金池名稱',
  initial_capital: '期初本金',
  cash_buffer: '現金緩衝',
  allocation_pct: '分配比例',
  basis_mode: '配置基數',
  weekly_limit_pct: '每週上限',
  max_single_trade_amount: '單筆上限（USD）',
  max_single_trade_pct: '單筆上限（分配額 %）',
  state: '狀態',
  entry_reason: '交易備註',
  tags: '標籤',
  pool_id: '資金池',
  symbol: '標的',
  structure: '合約結構',
  expiry: '到期日',
  net_type: '收付',
  price: '每股淨價',
  qty: '組數',
  total_fees: '總費用',
  executed_at_utc: '成交時間（紐約）',
  allocated: '分配額',
  available: '可用餘額',
  loss_cap: '單筆上限',
  net_cash: '交易淨現金流',
  remaining: '剩餘組數',
  realized: '已實現淨盈虧',
  position: '倉位',
};
const words = {
  ACTIVE: '使用中',
  ARCHIVED: '已封存',
  REMOVED: '已移除',
  FIXED: '固定本金',
  REALIZED: '計入已實現盈虧',
  DYNAMIC: '動態基數',
  CREDIT: '收錢',
  DEBIT: '付款',
  EVEN: '零收付',
  CLOSED: '已平倉',
  OPEN: '持倉中',
  PARTIAL: '部分平倉',
};
const plain = (dict, key) => (Object.hasOwn(dict, key) ? dict[key] : key);
const pct = (n) => (n == null ? '' : Number((Number(n) * 100).toFixed(4)).toString());
export function pctRatio(n) {
  if (n === '' || n == null) return null;
  if (!/^\d{1,3}(?:\.\d{1,4})?$/.test(n) || Number(n) <= 0 || Number(n) > 100)
    throw Error('百分比須大於 0 及不超過 100');
  return (Number(n) / 100).toFixed(6);
}
const ny = (ts) => {
  const p = Object.fromEntries(
    new Intl.DateTimeFormat('en-CA', {
      timeZone: 'America/New_York',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hourCycle: 'h23',
    })
      .formatToParts(new Date(ts))
      .map((x) => [x.type, x.value]),
  );
  return p.year + '-' + p.month + '-' + p.day + 'T' + p.hour + ':' + p.minute + ':' + p.second;
};
const btn = (text, act, style = 'btn-outline') =>
  '<button type="button" class="btn ' + style + ' btn-small" data-wb="' + act + '">' + esc(text) + '</button>';
function field(key, val, attrs = '', title = labels[key]) {
  return (
    '<label><span>' +
    esc(title) +
    '</span><input name="' +
    key +
    '" value="' +
    esc(val) +
    '" ' +
    attrs +
    '></label>'
  );
}
function select(key, val, opts, title = labels[key]) {
  return (
    '<label><span>' +
    esc(title) +
    '</span><select name="' +
    key +
    '">' +
    opts
      .map(
        ([v, t]) =>
          '<option value="' + esc(v) + '" ' + (v === (val ?? '') ? 'selected' : '') + '>' + esc(t) + '</option>',
      )
      .join('') +
    '</select></label>'
  );
}
const names = (keys) => keys.map((k) => [k, words[k]]);
const metric = (k, v) =>
  v == null ? '未設定' : ['remaining', 'position'].includes(k) ? esc(plain(words, v)) : fmtUsd(v);
const reason =
  '<label class="wb-full"><span>修改原因（必填，會保留紀錄）</span><input required name="reason241" maxlength="300" placeholder="例如　按成交單更正費用"></label>';
function review(a, pools) {
  function display(k, v) {
    if (v == null || v === '') return '—';
    if (k.endsWith('_pct')) return pct(v) + '%';
    if (['initial_capital', 'cash_buffer', 'max_single_trade_amount', 'total_fees'].includes(k)) return fmtUsd(v);
    if (k === 'executed_at_utc') return ny(v).replace('T', ' ');
    if (k === 'pool_id') return esc(pools.find((x) => x.pool_id === v)?.name || v);
    if (k === 'tags') return esc(v.join('、'));
    return esc(['position', 'state', 'net_type', 'basis_mode'].includes(k) ? plain(words, v) : v);
  }
  const line = (key, b, n, prefix = '', money = false) => {
    if (JSON.stringify(b) === JSON.stringify(n)) return '';
    const render = money ? metric : display;
    return (
      '<div class="wb-row"><span>' +
      esc(prefix + plain(labels, key)) +
      '</span><span>' +
      render(key, b) +
      '</span><b>' +
      render(key, n) +
      '</b></div>'
    );
  };
  const diff = Object.keys(a.before)
    .map((k) =>
      k === 'fills'
        ? a.before.fills
            .map((f, i) =>
              Object.keys(f)
                .map((j) => line(j, f[j], a.after.fills[i][j], i ? '平倉 ' + i + ' · ' : '開倉 · '))
                .join(''),
            )
            .join('')
        : line(k, a.before[k], a.after[k]),
    )
    .join('');
  const impacts = Object.keys(a.new_metrics)
    .map((k) => line(k, a.old_metrics[k], a.new_metrics[k], '', true))
    .join('');
  return (
    '<section class="wb-diff"><div class="wb-row wb-th"><span>項目</span><span>修改前</span><span>修改後</span></div>' +
    diff +
    (impacts ? '<h4>帳本影響</h4>' + impacts : '<p>本次預覽嘅計算數值不變</p>') +
    '</section><p class="wb-note">原因　' +
    esc(a.reason) +
    '</p>'
  );
}
function poolForm(d) {
  const v = d.values,
    per = 'type="number" min="0.0001" max="100" step="0.0001"';
  const usd = 'type="number" min="0" step="0.01" required ' + (d.parent ? 'readonly' : '');
  return (
    '<p class="wb-note wb-full">' +
    (d.parent ? '子池沿用母池本金同緩衝。' : '修改期初本金只影響預算。實際出入金請另外記錄。') +
    ' 兩項單筆上限同時填寫時，以較低者為準。</p>' +
    field('name', v.name, 'required maxlength="80"') +
    select('basis_mode', v.basis_mode, names(['FIXED', 'REALIZED', 'DYNAMIC'])) +
    (d.parent
      ? ''
      : field('initial_capital', v.initial_capital, usd, '期初本金（USD）') +
        field('cash_buffer', v.cash_buffer, usd, '現金緩衝（USD）')) +
    field('allocation_pct', pct(v.allocation_pct), per + ' required', '分配比例（%）') +
    field(
      'weekly_limit_pct',
      pct(v.weekly_limit_pct),
      per + ' placeholder="不限"',
      '每週新增上限（基數扣緩衝後 %）',
    ) +
    field(
      'max_single_trade_amount',
      v.max_single_trade_amount,
      'type="number" min="0.01" step="0.01" placeholder="不限"',
    ) +
    field('max_single_trade_pct', pct(v.max_single_trade_pct), per + ' placeholder="例如 1 代表 1%"')
  );
}
function tradeForm(d, pools) {
  const v = d.values;
  let form =
    field('entry_reason', v.entry_reason, 'maxlength="500"') +
    field('tags', v.tags.join('，'), 'placeholder="用逗號分隔"');
  if (d.lock) return '<div class="wb-full wb-note">' + esc(d.lock) + '</div>' + form;
  const opts = [['', '不指定資金池'], ...pools.map((p) => [p.pool_id, p.name + ' · ' + p.pool_id.slice(-5)])];
  if (v.pool_id && !opts.some(([id]) => id === v.pool_id)) throw Error('資金池已有更新，請重新整理');
  form +=
    select('pool_id', v.pool_id, opts) +
    field('symbol', v.symbol, 'required maxlength="15"') +
    field('structure', v.structure, 'required maxlength="140"') +
    field('expiry', v.expiry, 'type="date" required');
  v.fills.forEach((f, i) => {
    const key = 'fill' + i + '_',
      inp = (k, val, attrs) => field(key + k, val, 'required ' + attrs, labels[k]);
    form +=
      '<h4 class="wb-full">' +
      (i ? '平倉 ' + i : '開倉') +
      ' · USD</h4>' +
      select(key + 'net_type', f.net_type, names(['CREDIT', 'DEBIT', 'EVEN']), labels.net_type) +
      inp('qty', f.qty, 'type="number" step="1" min="1"') +
      inp('price', f.price, 'type="number" step="0.0001" min="0"') +
      inp('total_fees', f.total_fees, 'type="number" step="0.01" min="0"') +
      inp('executed_at_utc', ny(f.executed_at_utc), 'type="datetime-local" step="1"');
  });
  return form;
}
function gather(kind, v, fd) {
  const newValues = {};
  for (const [k, x] of fd.entries()) {
    if (!Object.hasOwn(v, k)) continue;
    let y = x.trim();
    if (k === 'tags' && y !== v.tags.join('，'))
      y = y
        .split(/[,，、]/)
        .map((x) => x.trim())
        .filter(Boolean);
    else if (k === 'tags') continue;
    if (k.endsWith('_pct')) y = pctRatio(y);
    if ((k === 'pool_id' || k === 'max_single_trade_amount') && !y) y = null;
    const numeric =
      k.endsWith('_pct') || ['max_single_trade_amount', 'initial_capital', 'cash_buffer'].includes(k);
    if (numeric && y !== null && v[k] !== null && Number(y) === Number(v[k])) continue;
    if (JSON.stringify(y) !== JSON.stringify(v[k])) newValues[k] = y;
  }
  if (kind === 'trade' && v.fills) {
    const fills = v.fills.map((f, i) => {
      const copy = { ...f };
      for (const k of Object.keys(f)) {
        let val = fd.get('fill' + i + '_' + k);
        if (k === 'executed_at_utc') {
          if (val.length === 16) val += ':00';
          if (val === ny(f[k])) continue;
        }
        if (['price', 'qty', 'total_fees'].includes(k) && Number(val) === Number(f[k])) continue;
        copy[k] = val;
      }
      return copy;
    });
    if (JSON.stringify(fills) !== JSON.stringify(v.fills)) newValues.fills = fills;
  }
  return newValues;
}

export function setupManage(state, refresh, noteVersion) {
  const can = () =>
    state.dashboard &&
    Boolean(
      state.auth?.authenticated ||
      (!state.auth?.private_auth_enabled &&
        !state.health?.private_auth_enabled &&
        state.health?.storage_backend !== 'postgres'),
    );
  let epoch = 0;
  function guard(a, token) {
    if (a !== state.accountId || token !== epoch || !can()) throw new DOMException('戶口已切換', 'AbortError');
  }
  function notice(e) {
    if (e.name !== 'AbortError') showToast(e.status === 422 ? '輸入格式有誤' : e.message, true);
  }
  function panel(title, html) {
    $('#toast')?.classList.add('hidden');
    openModal(title, '<div class="wb-panel">' + html + '<div class="wb-error" role="alert"></div></div>');
    $('.modal-dialog').scrollTop = 0;
  }
  function bind(parent, action, fn) {
    const el = parent.querySelector('[data-wb="' + action + '"]');
    if (el)
      el.onclick = async () => {
        el.disabled = true;
        try {
          await fn();
        } catch (e) {
          notice(e);
        } finally {
          el.disabled = false;
        }
      };
  }
  function editor(title, fields, req, token, collect) {
    panel(
      title,
      '<div class="wb-chip">' +
        esc(
          plain({ ACC_LIVE: 'LIVE 真實紀錄', ACC_PAPER: 'PAPER 模擬帳戶', ACC_DEMO: 'DEMO 示範' }, req.account_id),
        ) +
        '　·　v' +
        req.expected_version +
        '</div><form class="wb-form">' +
        fields +
        reason +
        '<div class="wb-full wb-actions">' +
        btn('取消', 'cancel') +
        '<button class="btn btn-primary" type="submit">預覽更改</button></div></form><div class="wb-review" hidden></div>',
    );
    const root = $('.wb-panel'),
      form = root.querySelector('form'),
      box = root.querySelector('.wb-review'),
      err = root.querySelector('.wb-error');
    const ok = () => {
      guard(req.account_id, token);
      if (!root.isConnected || $('#modalBackdrop').classList.contains('hidden'))
        throw new DOMException('已關閉', 'AbortError');
    };
    const error = (e) => {
      if (e.name !== 'AbortError') err.textContent = e.status === 422 ? '請核對輸入格式' : e.message;
    };
    bind(root, 'cancel', closeModal);
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      err.textContent = '';
      const send = form.querySelector('[type=submit]');
      send.disabled = true;
      try {
        ok();
        const fd = new FormData(form);
        const body = { ...req, reason: fd.get('reason241').trim(), changes: collect(fd) };
        if (!body.reason) throw Error('請填寫修改原因');
        if (!navigator.onLine) throw Error('離線中，請連線後再試');
        const result = await api('/api/manage241/change', { method: 'POST', body });
        ok();
        const removal = body.changes.state === 'REMOVED' || result.after.state === 'REMOVED';
        form.hidden = true;
        box.hidden = false;
        box.innerHTML =
          review(result, state.dashboard.pools) +
          '<p class="wb-note">只更改本 App 嘅紀錄，唔會向券商落單。' +
          (req.kind === 'trade' ? '如已做每日對帳，更正後請重新對帳。' : '') +
          '</p><div class="wb-actions">' +
          btn('返回修改', 'back') +
          btn(removal ? '確認移除空池' : '確認儲存', 'apply', removal ? 'wb-remove' : 'btn-primary') +
          '</div>';
        $('.modal-dialog').scrollTop = 0;
        bind(box, 'back', () => {
          box.replaceChildren();
          box.hidden = true;
          form.hidden = false;
          err.textContent = '';
        });
        bind(box, 'apply', async () => {
          const buttons = box.querySelectorAll('button');
          buttons.forEach((b) => (b.disabled = true));
          try {
            ok();
            if (!navigator.onLine) throw Error('離線中，請連線後再試');
            const res = await api('/api/manage241/change', {
              method: 'POST',
              body: { ...body, preview_id: result.preview_id },
            });
            guard(req.account_id, token);
            noteVersion(res.ledger_version);
            if (root.isConnected) closeModal();
            try {
              await refresh();
              showToast('已儲存 · v' + res.ledger_version + '　可於更正紀錄查看');
            } catch {
              showToast('已儲存，畫面未能更新，請重新整理。', true);
            }
          } catch (e) {
            if (e.status) error(e);
            else if (e.name !== 'AbortError') err.textContent = '未確認儲存結果，請重新整理及檢查更正紀錄。';
            box.querySelector('[data-wb=back]').disabled = false;
          }
        });
      } catch (e) {
        error(e);
      } finally {
        send.disabled = false;
      }
    };
  }
  async function open(kind, id) {
    const a = state.accountId,
      t = ++epoch;
    const d = await api('/api/manage241/detail?' + new URLSearchParams({ account_id: a, kind, target_id: id }));
    guard(a, t);
    if (d.version !== state.dashboard.ledger_version) {
      await refresh();
      throw Error('已同步其他裝置嘅改動，請重新開啟');
    }
    const req = { kind, target_id: id, account_id: a, expected_version: d.version };
    const fields = kind === 'trade' ? tradeForm(d, state.dashboard.pools) : poolForm(d);
    const options =
      kind === 'trade'
        ? ''
        : d.busy
          ? '<p class="wb-note">有持倉、訂單或子池，暫不可移除或封存。</p>'
          : '<div class="wb-actions">' +
            btn('封存', 'archive') +
            (d.used ? '' : btn('移除空池', 'remove', 'wb-remove')) +
            '</div>';
    editor(
      (kind === 'trade' ? '編輯交易' : '編輯資金池') + ' · ' + d.label,
      fields + '<div class="wb-full">' + options + '</div>',
      req,
      t,
      (fd) => gather(kind, d.values, fd),
    );
    const lifecycle = (goal) =>
      editor(
        words[goal] + ' · ' + d.label,
        '<p class="wb-full">只會停用呢個資金池，保留紀錄，可喺「封存與更正紀錄」恢復。未儲存嘅修改唔會套用。</p>',
        req,
        t,
        () => ({ state: goal }),
      );
    bind($('.wb-panel'), 'archive', () => lifecycle('ARCHIVED'));
    bind($('.wb-panel'), 'remove', () => lifecycle('REMOVED'));
  }
  async function history() {
    const a = state.accountId,
      t = ++epoch;
    const h = await api('/api/manage241/history?' + new URLSearchParams({ account_id: a }));
    guard(a, t);
    const req = { account_id: a, expected_version: h.version };
    panel(
      '封存與更正紀錄 · ' + a,
      h.hidden
        .map(
          (p, i) =>
            '<div class="wb-actions"><span>' +
            esc(p.name) +
            ' · ' +
            words[p.state] +
            '</span>' +
            btn('恢復', 'restore' + i) +
            '</div>',
        )
        .join('') +
        '<p class="wb-note">最近 50 次更改 · 紐約時間</p>' +
        (h.events
          .map(
            (e, i) =>
              '<details><summary>' +
              esc(e.label) +
              ' · v' +
              e.version +
              '　' +
              ny(e.time).replace('T', ' ') +
              '</summary>' +
              review(e, state.dashboard.pools) +
              btn('還原呢次更改', 'undo' + i) +
              '</details>',
          )
          .join('') || '<p>暫時未有更正紀錄</p>'),
    );
    const root = $('.wb-panel');
    h.hidden.forEach((p, i) =>
      bind(root, 'restore' + i, () =>
        editor('恢復 · ' + p.name, '', { ...req, kind: 'pool', target_id: p.id }, t, () => ({ state: 'ACTIVE' })),
      ),
    );
    h.events.forEach((e, i) =>
      bind(root, 'undo' + i, () =>
        editor(
          '還原 · ' + e.label + ' · v' + e.version,
          '',
          { ...req, kind: e.kind, target_id: e.target_id, undo_version: e.version },
          t,
          () => ({}),
        ),
      ),
    );
  }
  return {
    reset() {
      epoch++;
      if ($('.wb-panel')) {
        closeModal();
        $('#modalBody').replaceChildren();
      }
      document.querySelectorAll('.wb-history').forEach((e) => (e.hidden = true));
    },
    pools(list) {
      if (!$('#wbVault'))
        $('#poolsList').insertAdjacentHTML(
          'afterend',
          '<button id="wbVault" class="btn btn-outline btn-small wb-history" hidden>封存與更正紀錄</button>',
        );
      document.querySelectorAll('.wb-history').forEach((e) => {
        e.hidden = !can();
        e.onclick = () => history().catch(notice);
      });
      if (!can()) return;
      document.querySelectorAll('#poolsList .pool-card').forEach((card, i) => {
        const p = list[i];
        card.insertAdjacentHTML(
          'beforeend',
          '<div class="wb-actions"><span class="wb-note">單筆上限　' +
            (p.effective_cap == null
              ? '未設定'
              : fmtUsd(p.effective_cap) + (p.cap_pct ? ' · ' + pct(p.cap_pct) + '%' : '')) +
            '</span>' +
            btn('編輯資金池', 'pool') +
            '</div>',
        );
        bind(card, 'pool', () => open('pool', p.pool_id));
      });
    },
    positions(el) {
      if (!can()) return;
      el.querySelectorAll('.act-timeline').forEach((b) => {
        b.insertAdjacentHTML('afterend', btn('編輯／更正', 'trade'));
        bind(b.parentElement, 'trade', () => open('trade', b.dataset.id));
      });
    },
  };
}
