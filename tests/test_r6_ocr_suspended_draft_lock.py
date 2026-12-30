"""V2.3.4 R6 Regression & Browser-DOM Test Suite on Actual `frontend/js/order_check.js`.

Tests R6 (draft locking + immutable snapshot + unified cancel/restore across both cancel buttons),
state matrix (unparsed, rejected, pending valid, sequential re-paste, price/strike/side/strategy
mutation attempts, post-cancel manual edit unlock, blank-price original draft, valid B apply,
originally-disabled control preservation), and R4 post-cancel late-arrival rejection (OCR + calc).

Runs against an isolated disposable DEMO workspace (zero trades written; never touches real DB).
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.db import resolve_workspace_db_path
from backend.main import app

PROJECT_ROOT = Path(__file__).resolve().parent.parent
JSC_BIN = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc")

TEXT_A = (
    "NVDA Dec31\u201926 155/145 Bull Put\n"
    "Sell 1 Dec31\u201926 155 Put (100) Symbol: NVDA\n"
    "Buy 1 Dec31\u201926 145 Put (100) Symbol: NVDA\n"
    "Quantity 1\n"
    "Average Price 2.00\n"
    "Net Credit"
)

TEXT_B_REJECTED = (
    "NVDA Dec31\u201926 150/145 Bull Put\n"
    "Sell 1 Dec31\u201926 150 Put (100)\n"
    "Buy 1 Dec31\u201926 145 Put (50)\n"
    "Quantity 1\n"
    "Average Price 2.00\n"
    "Net Credit"
)

TEXT_B_VALID = TEXT_B_REJECTED.replace("(50)", "(100)")

TEXT_D1_BLANK_PRICE = (
    "NVDA Dec31 155/145 Bull Put\n"
    "Legs\n"
    "1. Sell 1 Dec31'26 155 Put (100)\n"
    "2. Buy 1 Dec31'26 145 Put (100)"
)


class _ASGIHelper:
    def request(
        self,
        method: str,
        path: str,
        json_body: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        raw = json.dumps(json_body).encode("utf-8") if json_body is not None else b""
        hdrs = [(b"content-type", b"application/json")] if json_body is not None else []
        for k, v in (headers or {}).items():
            hdrs.append((k.lower().encode("utf-8"), v.encode("utf-8")))

        async def _run():
            status = 500
            chunks = []
            sent = False

            async def receive():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": raw, "more_body": False}
                return {"type": "http.disconnect"}

            async def send(msg):
                nonlocal status
                if msg["type"] == "http.response.start":
                    status = msg["status"]
                elif msg["type"] == "http.response.body":
                    chunks.append(msg.get("body", b""))

            qs = path.split("?", 1)[1].encode("utf-8") if "?" in path else b""
            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": method,
                "scheme": "http",
                "path": path.split("?", 1)[0],
                "query_string": qs,
                "headers": hdrs,
            }
            await app(scope, receive, send)
            body_text = b"".join(chunks).decode("utf-8")
            return {"status": status, "json": json.loads(body_text) if body_text else None}

        return asyncio.run(_run())

    def post(self, path: str, json_body: Dict[str, Any], headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        return self.request("POST", path, json_body, headers)

    def get(self, path: str, headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        return self.request("GET", path, None, headers)


def _build_r6_jsc_harness(real_payloads: Dict[str, Any]) -> str:
    src = (PROJECT_ROOT / "frontend" / "js" / "order_check.js").read_text(encoding="utf-8")
    lines = src.splitlines()
    stripped_lines: List[str] = []
    for ln in lines:
        if ln.startswith("import "):
            continue
        if ln.startswith("export async function "):
            stripped_lines.append(ln.replace("export async function ", "async function ", 1))
        elif ln.startswith("export function "):
            stripped_lines.append(ln.replace("export function ", "function ", 1))
        else:
            stripped_lines.append(ln)
    order_check_body = "\n".join(stripped_lines)

    html_src = (PROJECT_ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    all_html_ids = sorted(set(re.findall(r'\bid="([^"]+)"', html_src)))
    payload_json = json.dumps({**real_payloads, "all_html_ids": all_html_ids}, ensure_ascii=False)

    return f"""
const REAL = {payload_json};

const toasts = [];
let elements = {{}};
let dynamicLegControls = [];
let dynamicTpChips = [];
let dynamicLegIvInputs = [];

class FakeClassList {{
  constructor(el, initial = []) {{
    this._el = el;
    this._set = new Set(initial);
  }}
  add(...cls) {{ cls.forEach((c) => this._set.add(c)); }}
  remove(...cls) {{ cls.forEach((c) => this._set.delete(c)); }}
  toggle(c, force) {{
    if (force === undefined) {{
      if (this._set.has(c)) this._set.delete(c); else this._set.add(c);
    }} else if (force) {{
      this._set.add(c);
    }} else {{
      this._set.delete(c);
    }}
    return this._set.has(c);
  }}
  contains(c) {{ return this._set.has(c); }}
}}

class FakeEl {{
  constructor(id, opts = {{}}) {{
    this.id = id || '';
    this.tagName = (opts.tagName || 'INPUT').toUpperCase();
    this._value = opts.value !== undefined ? String(opts.value) : '';
    this._innerHTML = '';
    this._textContent = '';
    this._disabled = Boolean(opts.disabled);
    this.checked = Boolean(opts.checked);
    this.className = opts.className || '';
    this.dataset = opts.dataset || {{}};
    this.options = opts.options || [];
    this.files = [];
    this.width = 640;
    this.height = 280;
    this.attrs = {{}};
    this.classList = new FakeClassList(this, opts.classes || []);
    this._listeners = {{}};
    this._children = [];
    this.parentContainer = opts.parentContainer || null;
  }}
  get value() {{ return this._value; }}
  set value(v) {{ this._value = String(v); }}
  get innerHTML() {{ return this._innerHTML; }}
  set innerHTML(v) {{
    this._innerHTML = String(v);
    if (this.id === 'ocLegsList') {{
      parseLegRowsFromHtml(this._innerHTML);
    }} else if (this.id === 'gkLegIvsList') {{
      parseLegIvsFromHtml(this._innerHTML);
    }} else if (this.id === 'ocResultArea') {{
      if (this._innerHTML.includes('btnResumePrevFromResult')) {{
        elements.btnResumePrevFromResult = new FakeEl('btnResumePrevFromResult', {{ tagName: 'BUTTON' }});
      }}
    }}
  }}
  get textContent() {{ return this._textContent; }}
  set textContent(v) {{ this._textContent = String(v); }}
  get disabled() {{ return this._disabled; }}
  set disabled(v) {{ this._disabled = Boolean(v); }}
  setAttribute(k, v) {{ this.attrs[k] = String(v); }}
  getAttribute(k) {{ return k in this.attrs ? this.attrs[k] : null; }}
  hasAttribute(k) {{ return k in this.attrs; }}
  removeAttribute(k) {{ delete this.attrs[k]; }}
  addEventListener(evt, fn) {{
    if (!this._listeners[evt]) this._listeners[evt] = [];
    this._listeners[evt].push(fn);
  }}
  dispatch(evt) {{
    const fns = this._listeners[evt] || [];
    const results = [];
    for (const fn of fns) {{
      results.push(fn({{ target: this, preventDefault() {{}}, stopPropagation() {{}} }}));
    }}
    return results;
  }}
  contains(node) {{
    if (node === this) return true;
    if (this.id === 'ocLegsList') return dynamicLegControls.includes(node) || this._children.includes(node);
    if (this.id === 'gkLegIvsList') return dynamicLegIvInputs.includes(node);
    return false;
  }}
  closest(sel) {{
    if (sel === '#advScreenshotDetails' && this.parentContainer === 'advScreenshotDetails') return elements.advScreenshotDetails;
    if (sel === '#ocLegsList' && this.parentContainer === 'ocLegsList') return elements.ocLegsList;
    return null;
  }}
  getContext() {{ return {{ clearRect() {{}}, fillRect() {{}}, drawImage() {{}}, fillText() {{}} }}; }}
  querySelectorAll(sel) {{
    if (this.id === 'ocLegsList') {{
      if (sel === '.leg-row') return this._children;
      if (sel === '.btn-del-leg') return dynamicLegControls.filter((c) => c.classList.contains('btn-del-leg'));
      if (sel === 'select, input, button') return dynamicLegControls;
      return dynamicLegControls;
    }}
    if (this.id === 'gkLegIvsList' && sel.includes('data-leg-iv')) return dynamicLegIvInputs;
    if (this._children && this._children.length) {{
      if (sel === 'select, input') return this._children.filter((c) => c.tagName === 'SELECT' || c.tagName === 'INPUT');
      return this._children;
    }}
    return [];
  }}
  querySelector(sel) {{
    const all = this.querySelectorAll(sel);
    return all.length ? all[0] : null;
  }}
  scrollIntoView() {{}}
  focus() {{}}
  blur() {{}}
}}

function parseLegRowsFromHtml(html) {{
  dynamicLegControls = [];
  const rows = [];
  const rowRegex = /<div class="leg-row" data-idx="(\\d+)" data-gen="(\\d+)">([\\s\\S]*?)<\\/div>/g;
  let m;
  while ((m = rowRegex.exec(html)) !== null) {{
    const idx = m[1];
    const rowHtml = m[3];
    const rowEl = new FakeEl('', {{ tagName: 'DIV', dataset: {{ idx }}, classes: ['leg-row'] }});
    const ctrls = [];
    const tagRe = /<(select|input|button)([^>]*)>/g;
    let tm;
    while ((tm = tagRe.exec(rowHtml)) !== null) {{
      const tag = tm[1].toUpperCase();
      const attrStr = tm[2];
      const fieldM = /data-field="([^"]+)"/.exec(attrStr);
      const valM = /value="([^"]*)"/.exec(attrStr);
      const isDis = /\\bdisabled\\b/.test(attrStr);
      const isDel = /btn-del-leg/.test(attrStr);
      const ctrl = new FakeEl('', {{
        tagName: tag,
        value: valM ? valM[1] : '',
        disabled: isDis,
        dataset: {{ field: fieldM ? fieldM[1] : '', idx }},
        classes: isDel ? ['btn-del-leg'] : [],
        parentContainer: 'ocLegsList',
      }});
      ctrls.push(ctrl);
      dynamicLegControls.push(ctrl);
    }}
    rowEl._children = ctrls;
    rows.push(rowEl);
  }}
  if (elements.ocLegsList) elements.ocLegsList._children = rows;
}}

function parseLegIvsFromHtml(html) {{
  dynamicLegIvInputs = [];
  const re = /data-leg-iv="(\\d+)"(?:[^>]*value="([^"]*)")?/g;
  let m;
  while ((m = re.exec(html)) !== null) {{
    dynamicLegIvInputs.push(new FakeEl('', {{
      tagName: 'INPUT',
      value: m[2] || '',
      dataset: {{ legIv: m[1] }},
    }}));
  }}
}}

const OCR_IDS = new Set([
  'advScreenshotDetails', 'ssBroker', 'ssFile', 'btnMaskTopBar', 'btnClearMask', 'ssCanvas',
  'ssOcrText', 'ssAfterHours', 'btnOcrSample', 'btnParseOcrLocal', 'ssVerifyBox', 'ssQuoteBadge',
  'ocrIncompleteAlert', 'ocrQtyModeBox', 'ocrLegsPreview', 'ocrSym', 'ocrExp', 'ocrStrike',
  'ocrRight', 'ocrSide', 'ocrQty', 'ocrAvg', 'ocrBidAsk', 'ocrNetType', 'ocrMult',
  'ocrEditDiffAlert', 'ocrConfirmBox', 'ocrConfirmManualEdits', 'ocrConfirmLabel',
  'btnApplyOcrToCheck', 'btnCancelOcrImport',
]);

function resetDom() {{
  elements = {{}};
  dynamicLegControls = [];
  dynamicLegIvInputs = [];
  toasts.length = 0;

  for (const id of REAL.all_html_ids) {{
    elements[id] = new FakeEl(id, {{ parentContainer: OCR_IDS.has(id) ? 'advScreenshotDetails' : 'ocInputCard' }});
  }}
  const defs = [
    ['ocIntent', {{ value: 'S04', options: [{{ value: 'S04' }}, {{ value: 'S08' }}, {{ value: 'S03' }}, {{ value: 'S09' }}, {{ value: 'S10' }}, {{ value: 'L7_COVERED_CALL' }}, {{ value: 'UNDECIDED' }}] }}],
    ['ocMode', {{ value: 'HISTORICAL_REVIEW' }}],
    ['ocSymbol', {{ value: 'XSP' }}],
    ['ocNetType', {{ value: 'CREDIT' }}],
    ['ocPrice', {{ value: '2.00' }}],
    ['ocSets', {{ value: '1' }}],
    ['ocMult', {{ value: '100' }}],
    ['ocFees', {{ value: '0' }}],
    ['ocTick', {{ value: '0.01' }}],
    ['ocTickCustom', {{ value: '' }}],
    ['ocTickCustomWrap', {{ classes: ['hidden'] }}],
    ['ocIncludeFees', {{ checked: false }}],
    ['ocCustomTpPct', {{ value: '' }}],
    ['ocTargetNetDollars', {{ value: '' }}],
    ['ocDebitMode', {{ value: 'MAX_PROFIT_PCT' }}],
    ['ocCollarCloseMode', {{ value: 'CLOSE_ALL_OPTIONS' }}],
    ['ocCollarCallEntryCredit', {{ value: '' }}],
    ['ocCollarPutEntryDebit', {{ value: '' }}],
    ['ocCollarPutClosePrice', {{ value: '' }}],
    ['ocCollarCallClosePrice', {{ value: '' }}],
    ['ocCurrentClosePrice', {{ value: '' }}],
    ['ocSpotRef', {{ value: '' }}],
    ['ocPriceSource', {{ value: 'MID' }}],
    ['ocVerifiedCash', {{ value: '' }}],
    ['ocVerifiedShares', {{ value: '' }}],
    ['ocReserveFloor', {{ value: '' }}],
    ['ocSettlementSession', {{ value: '' }}],
    ['ocSettlementHint', {{}}],
    ['gkSpot', {{ value: '' }}],
    ['gkStrike', {{ value: '' }}],
    ['gkDte', {{ value: '' }}],
    ['gkIv', {{ value: '' }}],
    ['gkRate', {{ value: '0.045' }}],
    ['gkDivNote', {{ value: '' }}],
    ['gkLegIvsList', {{}}],
    ['ocTemplateSelect', {{ tagName: 'SELECT', value: '' }}],
    ['ocLegsList', {{ tagName: 'DIV' }}],
    ['ocValidationInline', {{ classes: ['hidden'] }}],
    ['ocDraftLockedBanner', {{ classes: ['hidden'] }}],
    ['ocResultArea', {{}}],
    ['ocResultCard', {{}}],
    ['payoffChartWrap', {{}}],
    ['payoffCanvas', {{}}],
    ['payoffChartTitle', {{}}],
    ['chartHoverReadout', {{}}],
    ['btnAddOcLeg', {{ tagName: 'BUTTON' }}],
    ['btnRunOrderCheck', {{ tagName: 'BUTTON' }}],
    ['btnSendToTrade', {{ tagName: 'BUTTON', disabled: false }}],
    ['btnJumpToResult', {{ tagName: 'BUTTON' }}],
    ['btnPresetBug01', {{ tagName: 'BUTTON' }}],
    ['btnPresetMcMeal', {{ tagName: 'BUTTON' }}],
    ['btnPresetT10', {{ tagName: 'BUTTON' }}],
    ['ssFile', {{ parentContainer: 'advScreenshotDetails' }}],
    ['ssCanvas', {{ classes: ['hidden'], parentContainer: 'advScreenshotDetails' }}],
    ['ssOcrText', {{ value: '', parentContainer: 'advScreenshotDetails' }}],
    ['ssBroker', {{ value: 'AUTO', parentContainer: 'advScreenshotDetails' }}],
    ['ssAfterHours', {{ checked: false, parentContainer: 'advScreenshotDetails' }}],
    ['btnMaskTopBar', {{ tagName: 'BUTTON', parentContainer: 'advScreenshotDetails' }}],
    ['btnClearMask', {{ tagName: 'BUTTON', parentContainer: 'advScreenshotDetails' }}],
    ['btnOcrSample', {{ tagName: 'BUTTON', parentContainer: 'advScreenshotDetails' }}],
    ['btnParseOcrLocal', {{ tagName: 'BUTTON', parentContainer: 'advScreenshotDetails' }}],
    ['ssVerifyBox', {{ classes: ['hidden'], parentContainer: 'advScreenshotDetails' }}],
    ['ssQuoteBadge', {{ parentContainer: 'advScreenshotDetails' }}],
    ['ocrIncompleteAlert', {{ classes: ['hidden'], parentContainer: 'advScreenshotDetails' }}],
    ['ocrQtyModeBox', {{ classes: ['hidden'], parentContainer: 'advScreenshotDetails' }}],
    ['ocrLegsPreview', {{ parentContainer: 'advScreenshotDetails' }}],
    ['ocrSym', {{ value: '', parentContainer: 'advScreenshotDetails' }}],
    ['ocrExp', {{ value: '', parentContainer: 'advScreenshotDetails' }}],
    ['ocrStrike', {{ value: '', parentContainer: 'advScreenshotDetails' }}],
    ['ocrRight', {{ value: '', parentContainer: 'advScreenshotDetails' }}],
    ['ocrSide', {{ value: '', parentContainer: 'advScreenshotDetails' }}],
    ['ocrQty', {{ value: '', parentContainer: 'advScreenshotDetails' }}],
    ['ocrAvg', {{ value: '', parentContainer: 'advScreenshotDetails' }}],
    ['ocrBidAsk', {{ value: '', parentContainer: 'advScreenshotDetails' }}],
    ['ocrNetType', {{ value: '', parentContainer: 'advScreenshotDetails' }}],
    ['ocrMult', {{ value: '', parentContainer: 'advScreenshotDetails' }}],
    ['ocrEditDiffAlert', {{ classes: ['hidden'], parentContainer: 'advScreenshotDetails' }}],
    ['ocrConfirmBox', {{ classes: ['hidden'], parentContainer: 'advScreenshotDetails' }}],
    ['ocrConfirmManualEdits', {{ checked: false, parentContainer: 'advScreenshotDetails' }}],
    ['ocrConfirmLabel', {{ parentContainer: 'advScreenshotDetails' }}],
    ['btnApplyOcrToCheck', {{ tagName: 'BUTTON', disabled: true, parentContainer: 'advScreenshotDetails' }}],
    ['btnCancelOcrImport', {{ tagName: 'BUTTON', parentContainer: 'advScreenshotDetails' }}],
    ['btnResumePrevFromResult', {{ tagName: 'BUTTON' }}],
  ];
  for (const [id, opts] of defs) {{
    elements[id] = new FakeEl(id, {{ parentContainer: OCR_IDS.has(id) ? 'advScreenshotDetails' : 'ocInputCard', ...opts }});
  }}
  dynamicTpChips = ['25', '30', '50', '60', '70', '80', '90'].map((pct) => new FakeEl('', {{
    tagName: 'BUTTON',
    dataset: {{ pct }},
    classes: ['tp-chip', 'active'],
    parentContainer: 'ocInputCard',
  }}));
}}

const document = {{
  activeElement: null,
  getElementById(id) {{ return elements[id] || null; }},
  querySelectorAll(sel) {{
    if (sel === '#tpQuickChips .tp-chip') return dynamicTpChips;
    if (sel === '#tpQuickChips .tp-chip.active') return dynamicTpChips.filter((c) => c.classList.contains('active'));
    if (sel === '#gkLegIvsList input[data-leg-iv]') return dynamicLegIvInputs;
    if (sel === '#ocLegsList select, #ocLegsList input, #ocLegsList button') return dynamicLegControls;
    return [];
  }},
  querySelector(sel) {{
    const all = this.querySelectorAll(sel);
    return all.length ? all[0] : null;
  }},
}};

let _timerId = 1;
const _timers = new Map();
function setTimeout(fn, ms) {{
  const id = _timerId++;
  _timers.set(id, fn);
  return id;
}}
function clearTimeout(id) {{ _timers.delete(id); }}
function flushTimers() {{
  const pending = Array.from(_timers.entries());
  _timers.clear();
  for (const [, fn] of pending) fn();
}}

class AbortController {{
  constructor() {{ this.signal = {{ aborted: false }}; }}
  abort() {{ this.signal.aborted = true; }}
}}

const esc = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const fmtUsd = (v, signed = false) => {{
  const n = Number(v);
  if (Number.isNaN(n)) return String(v ?? '—');
  const abs = Math.abs(n).toFixed(2);
  if (n < 0) return `-$${{abs}}`;
  return signed && n > 0 ? `+$${{abs}}` : `$${{abs}}`;
}};
const pnlClass = (v) => (Number(v) >= 0 ? 'val-pos' : 'val-neg');
const openModal = () => {{}};
const showToast = (msg, isErr = false) => {{ toasts.push({{ msg, isErr }}); }};
const renderPayoffChart = () => {{}};

let apiHandler = null;
function api(url, opts = {{}}) {{ return apiHandler(url, opts); }}

// ---- Load ACTUAL frontend/js/order_check.js ----
{order_check_body}

async function flushMicrotasks(n = 10) {{
  for (let i = 0; i < n; i++) await Promise.resolve();
}}

function defaultRouter(url, opts) {{
  if (url === '/api/ocr/parse-text') {{
    const raw = opts.body?.raw_text || '';
    if (raw.includes('150 Put') && raw.includes('(50)')) return Promise.resolve(REAL.b_rejected_ocr);
    if (raw.includes('150 Put') && raw.includes('(100)')) return Promise.resolve(REAL.b_valid_ocr);
    if (raw.includes('NVDA Dec31 155/145')) return Promise.resolve(REAL.d1_ocr);
    if (raw.includes('155 Put')) return Promise.resolve(REAL.a_ocr);
  }}
  if (url === '/api/order-check') {{
    const p = opts.body || {{}};
    if (!p.price) return Promise.resolve(REAL.d1_blocked_calc);
    const s0 = p.legs && p.legs[0] ? String(p.legs[0].strike) : '';
    if (s0 === '150') return Promise.resolve(REAL.b_valid_calc);
    if (String(p.sets) === '3') return Promise.resolve(REAL.a_3sets_calc);
    return Promise.resolve(REAL.a_1set_calc);
  }}
  return Promise.resolve({{}});
}}

const TEST_STRATEGIES = [
  {{
    id: 'L7_COVERED_CALL',
    name_zh: '備兌認購 Covered Call',
    excel_cell: 'L7',
    default_symbol: 'NVDA',
    cashflow_type: 'CREDIT',
    default_legs: [
      {{ asset_class: 'STOCK', right: 'STOCK', side: 'BUY', strike: '100', ratio: '100', multiplier: '1' }},
      {{ asset_class: 'OPTION', right: 'CALL', side: 'SELL', strike: '110', ratio: '1', multiplier: '100' }},
    ],
  }},
  {{
    id: 'S08',
    name_zh: '熊市看跌價差 Bear Put Spread',
    excel_cell: 'S08',
    default_symbol: 'NVDA',
    cashflow_type: 'DEBIT',
    default_legs: [
      {{ asset_class: 'OPTION', right: 'PUT', side: 'BUY', strike: '100', ratio: '1', multiplier: '100' }},
      {{ asset_class: 'OPTION', right: 'PUT', side: 'SELL', strike: '95', ratio: '1', multiplier: '100' }},
    ],
  }},
];

async function applyOrderA() {{
  elements.ssOcrText.value = REAL.text_a;
  elements.ssOcrText.dispatch('input');
  elements.btnParseOcrLocal.dispatch('click');
  await flushMicrotasks();
  elements.btnApplyOcrToCheck.dispatch('click');
  flushTimers();
  await flushMicrotasks();
}}

async function testR6BothCancelButtons(cancelBtnId) {{
  resetDom();
  apiHandler = defaultRouter;
  initOrderCheck(TEST_STRATEGIES, () => {{}}, {{ default_expiry_ny: '2026-12-31', default_far_expiry_ny: '2027-01-15', is_ny_market_open: false }}, () => 'ACC_DEMO');
  await flushMicrotasks();

  await applyOrderA();
  const afterA = {{
    sets: elements.ocSets.value,
    has800: elements.ocResultArea.innerHTML.includes('$800.00'),
    has120: elements.ocResultArea.innerHTML.includes('+$120.00'),
    sendDisabled: elements.btnSendToTrade.disabled,
  }};

  // Paste & parse rejected B
  elements.ssOcrText.value = REAL.text_b_rejected;
  elements.ssOcrText.dispatch('input');
  elements.btnParseOcrLocal.dispatch('click');
  await flushMicrotasks();

  const duringSuspend = {{
    setsDisabled: elements.ocSets.disabled,
    priceDisabled: elements.ocPrice.disabled,
    netTypeDisabled: elements.ocNetType.disabled,
    templateDisabled: elements.ocTemplateSelect.disabled,
    addLegDisabled: elements.btnAddOcLeg.disabled,
    presetDisabled: elements.btnPresetBug01.disabled,
    ocrTextDisabled: elements.ssOcrText.disabled,
    ocrParseDisabled: elements.btnParseOcrLocal.disabled,
    cancelBtnDisabled: elements.btnCancelOcrImport.disabled,
    resumeBtnDisabled: elements.btnResumePrevFromResult.disabled,
    hasLockMsgInCard: elements.ocResultArea.innerHTML.includes('上一單已鎖定。想改組數，請先取消匯入。'),
    hasLockBanner: !elements.ocDraftLockedBanner.classList.contains('hidden') && elements.ocDraftLockedBanner.textContent.includes('上一單已鎖定。想改組數，請先取消匯入。'),
  }};

  // Even if something programmatically mutates #ocSets, #ocPrice, or calls loadStrategyIntoOrderCheck while suspended:
  elements.ocSets.value = '3';
  elements.ocSets.dispatch('input');
  elements.ocPrice.value = '9.99';
  elements.ocPrice.dispatch('input');
  loadStrategyIntoOrderCheck('S08');

  // Cancel via specified button
  elements[cancelBtnId].dispatch('click');
  flushTimers();
  await flushMicrotasks();

  return {{
    cancelBtnId,
    afterA,
    duringSuspend,
    afterCancel: {{
      sets: elements.ocSets.value,
      price: elements.ocPrice.value,
      setsDisabled: elements.ocSets.disabled,
      priceDisabled: elements.ocPrice.disabled,
      lockBannerHidden: elements.ocDraftLockedBanner.classList.contains('hidden'),
      has800: elements.ocResultArea.innerHTML.includes('$800.00'),
      has2400: elements.ocResultArea.innerHTML.includes('$2400.00') || elements.ocResultArea.innerHTML.includes('$2,400.00'),
      has120: elements.ocResultArea.innerHTML.includes('+$120.00'),
      has360: elements.ocResultArea.innerHTML.includes('+$360.00'),
      has153: elements.ocResultArea.innerHTML.includes('153.00'),
      has1Contract: elements.ocResultArea.innerHTML.includes('× 1 張'),
      has3Contracts: elements.ocResultArea.innerHTML.includes('× 3 張'),
      sendDisabled: elements.btnSendToTrade.disabled,
    }},
  }};
}}

async function testUnparsedAndRepasteAndPostCancelEdit() {{
  resetDom();
  apiHandler = defaultRouter;
  initOrderCheck(TEST_STRATEGIES, () => {{}}, {{ default_expiry_ny: '2026-12-31', default_far_expiry_ny: '2027-01-15', is_ny_market_open: false }}, () => 'ACC_DEMO');
  await flushMicrotasks();
  await applyOrderA();

  // 1. Unparsed paste -> MUST already lock old draft!
  elements.ssOcrText.value = REAL.text_b_rejected;
  elements.ssOcrText.dispatch('input');
  const lockedOnUnparsed = elements.ocSets.disabled && elements.ocPrice.disabled;

  // 2. Parse rejected B -> re-paste valid B -> parse pending valid B -> do NOT overwrite original A snapshot
  elements.btnParseOcrLocal.dispatch('click');
  await flushMicrotasks();
  elements.ssOcrText.value = REAL.text_b_valid;
  elements.ssOcrText.dispatch('input');
  elements.btnParseOcrLocal.dispatch('click');
  await flushMicrotasks();
  const lockedOnPendingValid = elements.ocSets.disabled && elements.ocTemplateSelect.disabled;

  // Mutate attempt during pending valid
  elements.ocSets.value = '3';
  elements.ocSets.dispatch('input');

  // Cancel -> must restore A (1 set)
  elements.btnCancelOcrImport.dispatch('click');
  flushTimers();
  await flushMicrotasks();
  const restoredSets = elements.ocSets.value;
  const restoredHas800 = elements.ocResultArea.innerHTML.includes('$800.00');

  // 3. Post-cancel manual edit MUST work normally (unlocked!)
  const unlockedAfterCancel = !elements.ocSets.disabled && !elements.ocPrice.disabled;
  elements.ocSets.value = '3';
  elements.ocSets.dispatch('input');
  flushTimers();
  await flushMicrotasks();
  const manual3SetsWorked = elements.ocSets.value === '3' && (elements.ocResultArea.innerHTML.includes('$2400.00') || elements.ocResultArea.innerHTML.includes('$2,400.00'));

  return {{ lockedOnUnparsed, lockedOnPendingValid, restoredSets, restoredHas800, unlockedAfterCancel, manual3SetsWorked }};
}}

async function testBlankPriceOriginalRemainsBlockedAfterCancel() {{
  resetDom();
  apiHandler = defaultRouter;
  initOrderCheck(TEST_STRATEGIES, () => {{}}, {{ default_expiry_ny: '2026-12-31', default_far_expiry_ny: '2027-01-15', is_ny_market_open: false }}, () => 'ACC_DEMO');
  await flushMicrotasks();

  // Apply D1 (blank price -> calculation blocked!)
  elements.ssOcrText.value = REAL.text_d1;
  elements.ssOcrText.dispatch('input');
  elements.btnParseOcrLocal.dispatch('click');
  await flushMicrotasks();
  elements.ocrConfirmManualEdits.checked = true;
  elements.ocrConfirmManualEdits.dispatch('change');
  elements.btnApplyOcrToCheck.dispatch('click');
  flushTimers();
  await flushMicrotasks();
  const blockedBefore = elements.ocResultArea.innerHTML.includes('data-blocked="true"') && elements.btnSendToTrade.disabled;

  // Enter suspension with rejected B, then cancel -> MUST stay blocked!
  elements.ssOcrText.value = REAL.text_b_rejected;
  elements.ssOcrText.dispatch('input');
  elements.btnParseOcrLocal.dispatch('click');
  await flushMicrotasks();
  elements.btnResumePrevFromResult.dispatch('click');
  flushTimers();
  await flushMicrotasks();
  const blockedAfter = elements.ocResultArea.innerHTML.includes('data-blocked="true"') && elements.btnSendToTrade.disabled && elements.ocPrice.value === '';

  return {{ blockedBefore, blockedAfter }};
}}

async function testValidBApplyDoesNotResurrectA() {{
  resetDom();
  apiHandler = defaultRouter;
  initOrderCheck(TEST_STRATEGIES, () => {{}}, {{ default_expiry_ny: '2026-12-31', default_far_expiry_ny: '2027-01-15', is_ny_market_open: false }}, () => 'ACC_DEMO');
  await flushMicrotasks();
  await applyOrderA();

  elements.ssOcrText.value = REAL.text_b_valid;
  elements.ssOcrText.dispatch('input');
  elements.btnParseOcrLocal.dispatch('click');
  await flushMicrotasks();
  elements.btnApplyOcrToCheck.dispatch('click');
  flushTimers();
  await flushMicrotasks();

  return {{
    unlocked: !elements.ocSets.disabled,
    has300: elements.ocResultArea.innerHTML.includes('$300.00'),
    has148: elements.ocResultArea.innerHTML.includes('148.00'),
    has800: elements.ocResultArea.innerHTML.includes('$800.00'),
    has153: elements.ocResultArea.innerHTML.includes('153.00'),
  }};
}}

async function testOriginallyDisabledStockLegPreserved() {{
  resetDom();
  apiHandler = defaultRouter;
  initOrderCheck(TEST_STRATEGIES, () => {{}}, {{ default_expiry_ny: '2026-12-31', default_far_expiry_ny: '2027-01-15', is_ny_market_open: false }}, () => 'ACC_DEMO');
  await flushMicrotasks();

  loadStrategyIntoOrderCheck('L7_COVERED_CALL');
  flushTimers();
  await flushMicrotasks();
  const stockRightBefore = dynamicLegControls.find((c) => c.dataset.idx === '0' && c.dataset.field === 'right')?.disabled;
  const stockExpBefore = dynamicLegControls.find((c) => c.dataset.idx === '0' && c.dataset.field === 'expiry')?.disabled;
  const optStrikeBefore = dynamicLegControls.find((c) => c.dataset.idx === '1' && c.dataset.field === 'strike')?.disabled;

  elements.ssOcrText.value = REAL.text_b_rejected;
  elements.ssOcrText.dispatch('input');
  elements.btnParseOcrLocal.dispatch('click');
  await flushMicrotasks();
  const optStrikeLocked = dynamicLegControls.find((c) => c.dataset.idx === '1' && c.dataset.field === 'strike')?.disabled;

  elements.btnCancelOcrImport.dispatch('click');
  flushTimers();
  await flushMicrotasks();
  const stockRightAfter = dynamicLegControls.find((c) => c.dataset.idx === '0' && c.dataset.field === 'right')?.disabled;
  const stockExpAfter = dynamicLegControls.find((c) => c.dataset.idx === '0' && c.dataset.field === 'expiry')?.disabled;
  const optStrikeAfter = dynamicLegControls.find((c) => c.dataset.idx === '1' && c.dataset.field === 'strike')?.disabled;

  return {{ stockRightBefore, stockExpBefore, optStrikeBefore, optStrikeLocked, stockRightAfter, stockExpAfter, optStrikeAfter }};
}}

async function testR4PostCancelLateResponses() {{
  // 1. Late OCR parse response arriving AFTER cancel must NOT re-suspend or re-lock A
  resetDom();
  let releaseLateOcr = null;
  apiHandler = (url, opts) => {{
    if (url === '/api/ocr/parse-text' && (opts.body?.raw_text || '').includes('150 Put')) {{
      return new Promise((resolve) => {{ releaseLateOcr = () => resolve(REAL.b_rejected_ocr); }});
    }}
    return defaultRouter(url, opts);
  }};
  initOrderCheck(TEST_STRATEGIES, () => {{}}, {{ default_expiry_ny: '2026-12-31', default_far_expiry_ny: '2027-01-15', is_ny_market_open: false }}, () => 'ACC_DEMO');
  await flushMicrotasks();
  await applyOrderA();

  elements.ssOcrText.value = REAL.text_b_rejected;
  elements.ssOcrText.dispatch('input');
  elements.btnParseOcrLocal.dispatch('click');
  await flushMicrotasks();
  // Cancel BEFORE B parse resolves!
  elements.btnResumePrevFromResult.dispatch('click');
  flushTimers();
  await flushMicrotasks();
  // Now deliver delayed B OCR response!
  releaseLateOcr();
  await flushMicrotasks();
  const lateOcrIgnored = !elements.ocSets.disabled
    && elements.ocResultArea.innerHTML.includes('$800.00')
    && !elements.ocResultArea.innerHTML.includes('新資料未套入')
    && elements.ssVerifyBox.classList.contains('hidden');

  // 2. Late /api/order-check (stale 3-set response) arriving AFTER cancel must NOT overwrite restored 1-set A
  resetDom();
  let releaseLateCalc = null;
  let calcCalls = 0;
  apiHandler = (url, opts) => {{
    if (url === '/api/order-check') {{
      calcCalls += 1;
      // Hold the 3rd order-check call (from manual sets=3 right before OCR import) and release it AFTER cancel!
      if (String(opts.body?.sets) === '3' && !releaseLateCalc) {{
        return new Promise((resolve) => {{ releaseLateCalc = () => resolve(REAL.a_3sets_calc); }});
      }}
    }}
    return defaultRouter(url, opts);
  }};
  initOrderCheck(TEST_STRATEGIES, () => {{}}, {{ default_expiry_ny: '2026-12-31', default_far_expiry_ny: '2027-01-15', is_ny_market_open: false }}, () => 'ACC_DEMO');
  await flushMicrotasks();
  await applyOrderA();

  // Trigger a slow calc for sets=3, then revert to 1 and suspend/cancel so late 3-set calc arrives after 1-set restore
  elements.ocSets.value = '3';
  elements.ocSets.dispatch('input');
  flushTimers();
  await flushMicrotasks();
  // Revert sets to 1 before OCR import
  elements.ocSets.value = '1';
  elements.ocSets.dispatch('input');
  flushTimers();
  await flushMicrotasks();
  // Enter OCR suspension & cancel
  elements.ssOcrText.value = REAL.text_b_rejected;
  elements.ssOcrText.dispatch('input');
  elements.btnParseOcrLocal.dispatch('click');
  await flushMicrotasks();
  elements.btnCancelOcrImport.dispatch('click');
  flushTimers();
  await flushMicrotasks();
  // Deliver delayed 3-set calc response AFTER cancel finished!
  releaseLateCalc();
  await flushMicrotasks();
  const lateCalcIgnored = elements.ocSets.value === '1'
    && elements.ocResultArea.innerHTML.includes('$800.00')
    && !elements.ocResultArea.innerHTML.includes('$2400.00')
    && !elements.ocResultArea.innerHTML.includes('$2,400.00');

  return {{ lateOcrIgnored, lateCalcIgnored }};
}}

(async () => {{
  try {{
    const r6_bar = await testR6BothCancelButtons('btnCancelOcrImport');
    const r6_card = await testR6BothCancelButtons('btnResumePrevFromResult');
    const matrix = await testUnparsedAndRepasteAndPostCancelEdit();
    const blankOrig = await testBlankPriceOriginalRemainsBlockedAfterCancel();
    const applyB = await testValidBApplyDoesNotResurrectA();
    const origDisabled = await testOriginallyDisabledStockLegPreserved();
    const r4PostCancel = await testR4PostCancelLateResponses();
    print(JSON.stringify({{ ok: true, r6_bar, r6_card, matrix, blankOrig, applyB, origDisabled, r4PostCancel }}));
  }} catch (err) {{
    print(JSON.stringify({{ ok: false, error: String(err), stack: err && err.stack ? String(err.stack) : '' }}));
  }}
}})();
"""


class TestR6OcrSuspendedDraftLock(unittest.TestCase):
    def test_r6_lock_snapshot_restore_and_post_cancel_r4(self) -> None:
        self.assertTrue(JSC_BIN.exists(), "macOS JavaScriptCore (jsc) not found")
        client = _ASGIHelper()
        ws = "qa_r6_draft_lock_v234"
        db_path = resolve_workspace_db_path(ws)
        if db_path.exists():
            db_path.unlink()

        try:
            dash_before = client.get("/api/dashboard?account_id=ACC_DEMO", headers={"X-Workspace-Id": ws})["json"]
            trades_before = len(dash_before["trades"])

            a_ocr = client.post("/api/ocr/parse-text", {"raw_text": TEXT_A, "broker_hint": "AUTO"}, headers={"X-Workspace-Id": ws})["json"]
            b_rej_ocr = client.post("/api/ocr/parse-text", {"raw_text": TEXT_B_REJECTED, "broker_hint": "AUTO"}, headers={"X-Workspace-Id": ws})["json"]
            b_val_ocr = client.post("/api/ocr/parse-text", {"raw_text": TEXT_B_VALID, "broker_hint": "AUTO"}, headers={"X-Workspace-Id": ws})["json"]
            d1_ocr = client.post("/api/ocr/parse-text", {"raw_text": TEXT_D1_BLANK_PRICE, "broker_hint": "AUTO"}, headers={"X-Workspace-Id": ws})["json"]

            def _calc(legs_src, sets_str, price_str):
                return client.post(
                    "/api/order-check",
                    {
                        "intended_strategy": "S04",
                        "symbol": "NVDA",
                        "legs": [
                            {
                                "asset_class": "OPTION",
                                "symbol": l["symbol"],
                                "expiry": l["expiry"],
                                "right": l["right"],
                                "side": l["side"],
                                "open_action": "STO" if l["side"] == "SELL" else "BTO",
                                "strike": l["strike"],
                                "ratio": l["per_set_ratio"],
                                "multiplier": l["multiplier"],
                            }
                            for l in legs_src
                        ],
                        "net_type": "CREDIT",
                        "price": price_str,
                        "sets": sets_str,
                        "multiplier": "100",
                        "total_fees": "0",
                        "tick_size": "0.01",
                        "target_pcts": ["50", "60", "70"],
                        "mode": "HISTORICAL_REVIEW",
                    },
                    headers={"X-Workspace-Id": ws},
                )["json"]

            a_1set_calc = _calc(a_ocr["legs"], "1", "2.00")
            a_3sets_calc = _calc(a_ocr["legs"], "3", "2.00")
            b_valid_calc = _calc(b_val_ocr["legs"], "1", "2.00")
            d1_blocked_calc = _calc(d1_ocr["legs"], "1", "")

            script = _build_r6_jsc_harness({
                "text_a": TEXT_A,
                "text_b_rejected": TEXT_B_REJECTED,
                "text_b_valid": TEXT_B_VALID,
                "text_d1": TEXT_D1_BLANK_PRICE,
                "a_ocr": a_ocr,
                "b_rejected_ocr": b_rej_ocr,
                "b_valid_ocr": b_val_ocr,
                "d1_ocr": d1_ocr,
                "a_1set_calc": a_1set_calc,
                "a_3sets_calc": a_3sets_calc,
                "b_valid_calc": b_valid_calc,
                "d1_blocked_calc": d1_blocked_calc,
            })

            with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
                tf.write(script)
                tf_path = tf.name
            try:
                proc = subprocess.run([str(JSC_BIN), tf_path], capture_output=True, text=True, check=True, timeout=15)
            finally:
                os.unlink(tf_path)

            res = json.loads(proc.stdout.strip())
            self.assertTrue(res["ok"], f"jsc harness error: {res}")

            # 1. R6 both cancel entrypoints
            for key in ("r6_bar", "r6_card"):
                r = res[key]
                ds = r["duringSuspend"]
                self.assertTrue(ds["setsDisabled"], f"{key}: #ocSets must be locked while suspended")
                self.assertTrue(ds["priceDisabled"], f"{key}: #ocPrice must be locked while suspended")
                self.assertTrue(ds["netTypeDisabled"], f"{key}: #ocNetType must be locked while suspended")
                self.assertTrue(ds["templateDisabled"], f"{key}: #ocTemplateSelect must be locked while suspended")
                self.assertTrue(ds["addLegDisabled"], f"{key}: #btnAddOcLeg must be locked while suspended")
                self.assertTrue(ds["presetDisabled"], f"{key}: preset button must be locked while suspended")
                self.assertFalse(ds["ocrTextDisabled"], f"{key}: #ssOcrText must stay enabled")
                self.assertFalse(ds["ocrParseDisabled"], f"{key}: #btnParseOcrLocal must stay enabled")
                self.assertFalse(ds["cancelBtnDisabled"], f"{key}: #btnCancelOcrImport must stay enabled")
                self.assertFalse(ds["resumeBtnDisabled"], f"{key}: #btnResumePrevFromResult must stay enabled")
                self.assertTrue(ds["hasLockMsgInCard"], f"{key}: suspended card must state lock message")
                self.assertTrue(ds["hasLockBanner"], f"{key}: draft locked banner must be visible")

                ac = r["afterCancel"]
                self.assertEqual(ac["sets"], "1", f"{key}: must restore #ocSets to 1")
                self.assertEqual(ac["price"], "2.00", f"{key}: must restore #ocPrice to 2.00")
                self.assertFalse(ac["setsDisabled"], f"{key}: #ocSets must unlock after cancel")
                self.assertTrue(ac["lockBannerHidden"], f"{key}: lock banner must hide after cancel")
                self.assertTrue(ac["has800"], f"{key}: must show $800.00 max loss")
                self.assertFalse(ac["has2400"], f"{key}: must NOT show $2,400.00")
                self.assertTrue(ac["has120"], f"{key}: must show +$120.00 60% profit")
                self.assertFalse(ac["has360"], f"{key}: must NOT show +$360.00")
                self.assertTrue(ac["has153"], f"{key}: must show 153.00 BE")
                self.assertTrue(ac["has1Contract"], f"{key}: must show 1 contract/leg")
                self.assertFalse(ac["has3Contracts"], f"{key}: must NOT show 3 contracts/leg")
                self.assertFalse(ac["sendDisabled"], f"{key}: valid restored A must enable #btnSendToTrade")

            # 2. Unparsed / pending / sequential re-paste / post-cancel manual edit
            mx = res["matrix"]
            self.assertTrue(mx["lockedOnUnparsed"])
            self.assertTrue(mx["lockedOnPendingValid"])
            self.assertEqual(mx["restoredSets"], "1")
            self.assertTrue(mx["restoredHas800"])
            self.assertTrue(mx["unlockedAfterCancel"])
            self.assertTrue(mx["manual3SetsWorked"])

            # 3. Blank-price original stays blocked after cancel
            self.assertTrue(res["blankOrig"]["blockedBefore"])
            self.assertTrue(res["blankOrig"]["blockedAfter"])

            # 4. Valid B apply does NOT resurrect A
            ab = res["applyB"]
            self.assertTrue(ab["unlocked"])
            self.assertTrue(ab["has300"])
            self.assertTrue(ab["has148"])
            self.assertFalse(ab["has800"])
            self.assertFalse(ab["has153"])

            # 5. Originally-disabled stock leg fields stay disabled after unlock
            od = res["origDisabled"]
            self.assertTrue(od["stockRightBefore"])
            self.assertTrue(od["stockExpBefore"])
            self.assertFalse(od["optStrikeBefore"])
            self.assertTrue(od["optStrikeLocked"])
            self.assertTrue(od["stockRightAfter"])
            self.assertTrue(od["stockExpAfter"])
            self.assertFalse(od["optStrikeAfter"])

            # 6. R4 post-cancel late responses discarded
            self.assertTrue(res["r4PostCancel"]["lateOcrIgnored"])
            self.assertTrue(res["r4PostCancel"]["lateCalcIgnored"])

            # 7. Zero DEMO trade mutations
            dash_after = client.get("/api/dashboard?account_id=ACC_DEMO", headers={"X-Workspace-Id": ws})["json"]
            self.assertEqual(len(dash_after["trades"]), trades_before)
        finally:
            if db_path.exists():
                db_path.unlink()


if __name__ == "__main__":
    unittest.main()
