"""V2.3.5-rc R7 Browser Partial Form Restoration Integrity Test Suite.

Tests the exact R7 scenarios on ACTUAL `frontend/js/order_check.js` with REAL backend FastAPI JSON
(fixed test clock 2026-12-21 -> default_expiry_ny = 2027-02-19, isolated DEMO workspace, zero trades written):
- R7a: Back/Forward full versioned restore, partial restore without valid envelope, BFCache pageshow,
       and silent post-pageshow browser autofill (NO input/change event!) -> NEVER sends mixed NVDA+100/95!
- R7b: Fresh init / reload vs explicit '另開新單' / '重新核對' (never overwrites manual edits with #ssOcrText).
- R7c: Legitimate manual edit 150/145 x 2 sets Credit $2.00 -> Max Loss $600, BE $148 ALLOWED; blank price stays blocked.
- R7d: R6 suspended state across pageshow/return (never auto-unlocks/applies), corrupted suspended snapshot -> safe stop,
       duplicate pageshow no duplicate handlers, logout/account-switch clears private draft cleanly.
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

TEXT_Q1_2SETS = (
    "NVDA Dec31\u201926 155/145 Bull Put\n"
    "Sell 2 Dec31\u201926 155 Put (100)\n"
    "Buy 2 Dec31\u201926 145 Put (100)\n"
    "Quantity 2\n"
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


def _build_r7_jsc_harness(real_payloads: Dict[str, Any]) -> str:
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

let elements = {{}};
let dynamicLegControls = [];
let dynamicTpChips = [];
let dynamicLegIvInputs = [];
let windowListeners = {{}};
let docListeners = {{}};
let sessionStore = new Map();
let navType = 'navigate';
let calcCalls = [];
let toasts = [];
let currentUserScope = 'user_owner_1';
let currentAccountId = 'ACC_DEMO';

const sessionStorage = {{
  getItem(k) {{ return sessionStore.has(k) ? sessionStore.get(k) : null; }},
  setItem(k, v) {{ sessionStore.set(String(k), String(v)); }},
  removeItem(k) {{ sessionStore.delete(String(k)); }},
  clear() {{ sessionStore.clear(); }},
  keys() {{ return Array.from(sessionStore.keys()); }},
}};

const performance = {{
  getEntriesByType(t) {{
    if (t === 'navigation') return [{{ type: navType }}];
    return [];
  }},
}};

let _rafQueue = [];
function requestAnimationFrame(fn) {{
  _rafQueue.push(fn);
  return _rafQueue.length;
}}
function flushRaf() {{
  const q = _rafQueue.splice(0);
  for (const fn of q) fn();
}}

const window = {{
  addEventListener(evt, fn) {{
    if (!windowListeners[evt]) windowListeners[evt] = [];
    windowListeners[evt].push(fn);
  }},
  dispatch(evt, evObj = {{}}) {{
    const fns = windowListeners[evt] || [];
    for (const fn of fns) fn(evObj);
  }},
  sessionStorage,
  performance,
  requestAnimationFrame,
}};

class FakeClassList {{
  constructor(el, initial = []) {{ this._el = el; this._set = new Set(initial); }}
  add(...cls) {{ cls.forEach((c) => this._set.add(c)); }}
  remove(...cls) {{ cls.forEach((c) => this._set.delete(c)); }}
  toggle(c, force) {{
    if (force === undefined) {{ if (this._set.has(c)) this._set.delete(c); else this._set.add(c); }}
    else if (force) this._set.add(c); else this._set.delete(c);
    return this._set.has(c);
  }}
  contains(c) {{ return this._set.has(c); }}
}}

class FakeEl {{
  constructor(id, opts = {{}}) {{
    this.id = id || '';
    this.tagName = (opts.tagName || 'INPUT').toUpperCase();
    this._value = opts.value !== undefined ? String(opts.value) : '';
    this.defaultValue = opts.defaultValue !== undefined ? String(opts.defaultValue) : this._value;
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
    if (this.id === 'ocLegsList') parseLegRowsFromHtml(this._innerHTML);
    else if (this.id === 'gkLegIvsList') parseLegIvsFromHtml(this._innerHTML);
    else if (this.id === 'ocResultArea') {{
      if (this._innerHTML.includes('btnResumePrevFromResult')) {{
        elements.btnResumePrevFromResult = new FakeEl('btnResumePrevFromResult', {{ tagName: 'BUTTON' }});
      }}
      if (this._innerHTML.includes('btnRecheckPartialDraft')) {{
        elements.btnRecheckPartialDraft = new FakeEl('btnRecheckPartialDraft', {{ tagName: 'BUTTON' }});
      }}
      if (this._innerHTML.includes('btnStartFreshDraft')) {{
        elements.btnStartFreshDraft = new FakeEl('btnStartFreshDraft', {{ tagName: 'BUTTON' }});
      }}
    }}
  }}
  get textContent() {{ return this._textContent; }}
  set textContent(v) {{ this._textContent = String(v); }}
  get disabled() {{ return this._disabled; }}
  set disabled(v) {{ this._disabled = Boolean(v); }}
  setAttribute(k, v) {{ this.attrs[k] = String(v); }}
  getAttribute(k) {{ return k in this.attrs ? this.attrs[k] : null; }}
  removeAttribute(k) {{ delete this.attrs[k]; }}
  addEventListener(evt, fn) {{
    if (!this._listeners[evt]) this._listeners[evt] = [];
    this._listeners[evt].push(fn);
  }}
  dispatch(evt) {{
    const fns = this._listeners[evt] || [];
    for (const fn of fns) fn({{ target: this, preventDefault() {{}}, stopPropagation() {{}} }});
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
      return dynamicLegControls;
    }}
    if (this.id === 'gkLegIvsList' && sel.includes('data-leg-iv')) return dynamicLegIvInputs;
    if (this._children && this._children.length) {{
      if (sel === 'select, input') return this._children.filter((c) => c.tagName === 'SELECT' || c.tagName === 'INPUT');
      return this._children;
    }}
    return [];
  }}
  querySelector(sel) {{ const a = this.querySelectorAll(sel); return a.length ? a[0] : null; }}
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
        tagName: tag, value: valM ? valM[1] : '', disabled: isDis,
        dataset: {{ field: fieldM ? fieldM[1] : '', idx }},
        classes: isDel ? ['btn-del-leg'] : [], parentContainer: 'ocLegsList',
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
    dynamicLegIvInputs.push(new FakeEl('', {{ tagName: 'INPUT', value: m[2] || '', dataset: {{ legIv: m[1] }} }}));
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

function resetDom(staticOverrides = {{}}, keepSession = false) {{
  elements = {{}};
  dynamicLegControls = [];
  dynamicLegIvInputs = [];
  windowListeners = {{}};
  docListeners = {{}};
  delete window.__wbOcLifecycleBound;
  calcCalls = [];
  toasts = [];
  _rafQueue = [];
  if (!keepSession) sessionStore.clear();

  for (const id of REAL.all_html_ids) {{
    elements[id] = new FakeEl(id, {{ parentContainer: OCR_IDS.has(id) ? 'advScreenshotDetails' : 'ocInputCard' }});
  }}
  const defs = [
    ['ocIntent', {{ value: 'S04', defaultValue: 'S04', options: [{{ value: 'S04' }}, {{ value: 'S08' }}, {{ value: 'S03' }}, {{ value: 'S09' }}, {{ value: 'S10' }}] }}],
    ['ocMode', {{ value: 'NEW_TRADE', defaultValue: 'NEW_TRADE' }}],
    ['ocSymbol', {{ value: 'XSP', defaultValue: 'XSP' }}],
    ['ocNetType', {{ value: 'CREDIT', defaultValue: 'CREDIT' }}],
    ['ocPrice', {{ value: '2.00', defaultValue: '2.00' }}],
    ['ocSets', {{ value: '1', defaultValue: '1' }}],
    ['ocMult', {{ value: '100', defaultValue: '100' }}],
    ['ocFees', {{ value: '0', defaultValue: '0' }}],
    ['ocTick', {{ value: '0.01', defaultValue: '0.01' }}],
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
    ['gkRate', {{ value: '0.045', defaultValue: '0.045' }}],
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
    ['ssOcrText', {{ value: '', defaultValue: '', parentContainer: 'advScreenshotDetails' }}],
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
  for (const [k, v] of Object.entries(staticOverrides)) {{
    if (elements[k]) elements[k]._value = String(v);
  }}
  dynamicTpChips = ['25', '30', '50', '60', '70', '80', '90'].map((pct) => new FakeEl('', {{
    tagName: 'BUTTON', dataset: {{ pct }}, classes: ['tp-chip', 'active'], parentContainer: 'ocInputCard',
  }}));
}}

const document = {{
  activeElement: null,
  visibilityState: 'visible',
  getElementById(id) {{ return elements[id] || null; }},
  querySelectorAll(sel) {{
    if (sel === '#tpQuickChips .tp-chip') return dynamicTpChips;
    if (sel === '#tpQuickChips .tp-chip.active') return dynamicTpChips.filter((c) => c.classList.contains('active'));
    if (sel === '#gkLegIvsList input[data-leg-iv]') return dynamicLegIvInputs;
    if (sel === '#ocLegsList select, #ocLegsList input, #ocLegsList button') return dynamicLegControls;
    return [];
  }},
  querySelector(sel) {{ const a = this.querySelectorAll(sel); return a.length ? a[0] : null; }},
  addEventListener(evt, fn) {{
    if (!docListeners[evt]) docListeners[evt] = [];
    docListeners[evt].push(fn);
  }},
}};

let _timerId = 1;
const _timers = new Map();
function setTimeout(fn, ms) {{ const id = _timerId++; _timers.set(id, fn); return id; }}
function clearTimeout(id) {{ _timers.delete(id); }}
function flushTimers() {{ const p = Array.from(_timers.entries()); _timers.clear(); for (const [, fn] of p) fn(); }}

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

function api(url, opts = {{}}) {{
  if (url === '/api/ocr/parse-text') {{
    const raw = opts.body?.raw_text || '';
    if (raw.includes('150 Put') && raw.includes('(50)')) return Promise.resolve(REAL.b_rejected_ocr);
    if (raw.includes('155 Put')) return Promise.resolve(REAL.q1_ocr);
  }}
  if (url === '/api/order-check') {{
    const p = opts.body || {{}};
    const s0 = p.legs && p.legs[0] ? String(p.legs[0].strike) : '';
    const e0 = p.legs && p.legs[0] ? String(p.legs[0].expiry) : '';
    calcCalls.push({{ symbol: p.symbol, sets: p.sets, price: p.price, s0, e0 }});
    if (!p.price) return Promise.resolve(REAL.blank_price_calc);
    if (p.symbol === 'NVDA' && s0 === '155' && String(p.sets) === '2') return Promise.resolve(REAL.nvda_155_2sets_calc);
    if (p.symbol === 'NVDA' && s0 === '150' && String(p.sets) === '2') return Promise.resolve(REAL.nvda_150_2sets_calc);
    if (p.symbol === 'NVDA' && s0 === '100' && String(p.sets) === '2') return Promise.resolve(REAL.mixed_bad_600_calc);
    return Promise.resolve(REAL.xsp_default_calc);
  }}
  return Promise.resolve({{}});
}}

// ---- Load ACTUAL frontend/js/order_check.js ----
{order_check_body}

async function flushMicrotasks(n = 12) {{ for (let i = 0; i < n; i++) await Promise.resolve(); }}

const HEALTH = {{ default_expiry_ny: '2027-02-19', default_far_expiry_ny: '2028-01-21', is_ny_market_open: false }};

async function runTests() {{
  // === R7a-1: Partial browser form restore (static NVDA + 2 sets, NO valid sessionStorage envelope) ===
  navType = 'back_forward';
  resetDom({{ ocSymbol: 'NVDA', ocSets: '2', ocPrice: '2.00', ssOcrText: REAL.text_q1 }}, false);
  initOrderCheck([], () => {{}}, HEALTH, () => currentAccountId, () => currentUserScope);
  flushTimers(); flushRaf(); await flushMicrotasks();

  const r7a_partial_no_env = {{
    mixedCalcSent: calcCalls.some((c) => c.symbol === 'NVDA' && c.s0 === '100'),
    hasPartialMsg: elements.ocResultArea.innerHTML.includes('草稿未完整還原，請重新核對'),
    hasGreenOr600: elements.ocResultArea.innerHTML.includes('綠色：結構核對通過') || elements.ocResultArea.innerHTML.includes('$600.00'),
    chartHidden: elements.payoffChartWrap.classList.contains('hidden'),
    sendDisabled: elements.btnSendToTrade.disabled,
    hasRecheckBtn: Boolean(elements.btnRecheckPartialDraft),
    hasFreshBtn: Boolean(elements.btnStartFreshDraft),
  }};

  // === R7a-2: Post-pageshow SILENT browser autofill (NO input/change event!) ===
  navType = 'navigate';
  resetDom({{}}, false);
  initOrderCheck([], () => {{}}, HEALTH, () => currentAccountId, () => currentUserScope);
  flushTimers(); flushRaf(); await flushMicrotasks();
  calcCalls = [];
  window.dispatch('pageshow', {{ persisted: true }});
  // Browser silently autofills static fields AFTER pageshow WITHOUT dispatching input/change!
  elements.ocSymbol._value = 'NVDA';
  elements.ocSets._value = '2';
  flushRaf();
  flushTimers();
  await flushMicrotasks();
  // Also attempt manual runOrderCheck / sendToTrade after silent autofill
  elements.btnRunOrderCheck.dispatch('click');
  await flushMicrotasks();

  const r7a_silent_post_pageshow = {{
    mixedCalcSent: calcCalls.some((c) => c.symbol === 'NVDA' && c.s0 === '100'),
    hasPartialMsg: elements.ocResultArea.innerHTML.includes('草稿未完整還原，請重新核對'),
    hasGreenOr600: elements.ocResultArea.innerHTML.includes('綠色：結構核對通過') || elements.ocResultArea.innerHTML.includes('$600.00'),
    sendDisabled: elements.btnSendToTrade.disabled,
    chartHidden: elements.payoffChartWrap.classList.contains('hidden'),
  }};

  // === R7a-3: Full versioned draft restore across Back/Forward (NVDA 155/145, 2 sets -> $400/$1,600/153) ===
  navType = 'navigate';
  resetDom({{}}, false);
  initOrderCheck([], () => {{}}, HEALTH, () => currentAccountId, () => currentUserScope);
  flushTimers(); await flushMicrotasks();
  elements.ssOcrText.value = REAL.text_q1;
  elements.ssOcrText.dispatch('input');
  elements.btnParseOcrLocal.dispatch('click');
  await flushMicrotasks();
  elements.btnApplyOcrToCheck.dispatch('click');
  flushTimers(); await flushMicrotasks();

  // Simulate navigating away & returning (DOM re-created with static NVDA + 2 sets, sessionStorage preserved!)
  navType = 'back_forward';
  resetDom({{ ocSymbol: 'NVDA', ocSets: '2', ocPrice: '2.00', ssOcrText: REAL.text_q1 }}, true);
  initOrderCheck([], () => {{}}, HEALTH, () => currentAccountId, () => currentUserScope);
  flushTimers(); flushRaf(); await flushMicrotasks();

  const r7a_full_restore = {{
    mixedCalcSent: calcCalls.some((c) => c.symbol === 'NVDA' && c.s0 === '100'),
    has1600: elements.ocResultArea.innerHTML.includes('$1600.00') || elements.ocResultArea.innerHTML.includes('$1,600.00'),
    has153: elements.ocResultArea.innerHTML.includes('153.00'),
    has240: elements.ocResultArea.innerHTML.includes('+$240.00'),
    sendDisabled: elements.btnSendToTrade.disabled,
  }};

  // === R7c: Legitimate manual edit 150/145 x 2 sets Credit $2.00 -> Max Loss $600, BE 148 ALLOWED! ===
  // Edit first leg strike 155 -> 150
  const strike0 = dynamicLegControls.find((c) => c.dataset.idx === '0' && c.dataset.field === 'strike');
  if (strike0) {{ strike0.value = '150'; strike0.dispatch('input'); }}
  flushTimers(); await flushMicrotasks();
  // Now simulate Back/Forward restore of this legitimately edited draft!
  navType = 'back_forward';
  resetDom({{ ocSymbol: 'NVDA', ocSets: '2', ocPrice: '2.00', ssOcrText: REAL.text_q1 }}, true);
  initOrderCheck([], () => {{}}, HEALTH, () => currentAccountId, () => currentUserScope);
  flushTimers(); flushRaf(); await flushMicrotasks();

  const r7c_legit_600 = {{
    has600: elements.ocResultArea.innerHTML.includes('$600.00'),
    has148: elements.ocResultArea.innerHTML.includes('148.00'),
    hasPartialMsg: elements.ocResultArea.innerHTML.includes('草稿未完整還原，請重新核對'),
    sendDisabled: elements.btnSendToTrade.disabled,
    ocrDidNotOverwriteStrike: dynamicLegControls.find((c) => c.dataset.idx === '0' && c.dataset.field === 'strike')?.value === '150',
  }};

  // === R7c-2: Blank-price original draft stays blocked after restore ===
  elements.ocPrice.value = '';
  elements.ocPrice.dispatch('input');
  flushTimers(); await flushMicrotasks();
  navType = 'back_forward';
  resetDom({{ ocSymbol: 'NVDA', ocSets: '2', ocPrice: '' }}, true);
  initOrderCheck([], () => {{}}, HEALTH, () => currentAccountId, () => currentUserScope);
  flushTimers(); flushRaf(); await flushMicrotasks();
  const r7c_blank_price = {{
    priceBlank: elements.ocPrice.value === '',
    blocked: elements.ocResultArea.innerHTML.includes('data-blocked="true"'),
    sendDisabled: elements.btnSendToTrade.disabled,
  }};

  // === R7d: R6 suspended state survives return (does NOT auto-unlock), AND logout clears private draft! ===
  navType = 'navigate';
  resetDom({{}}, false);
  initOrderCheck([], () => {{}}, HEALTH, () => currentAccountId, () => currentUserScope);
  flushTimers(); await flushMicrotasks();
  elements.ssOcrText.value = REAL.text_q1;
  elements.ssOcrText.dispatch('input');
  elements.btnParseOcrLocal.dispatch('click');
  await flushMicrotasks();
  elements.btnApplyOcrToCheck.dispatch('click');
  flushTimers(); await flushMicrotasks();
  // Enter R6 suspension
  elements.ssOcrText.value = REAL.text_b_rejected;
  elements.ssOcrText.dispatch('input');
  elements.btnParseOcrLocal.dispatch('click');
  await flushMicrotasks();
  // Return via Back/Forward while suspended!
  navType = 'back_forward';
  resetDom({{ ocSymbol: 'NVDA', ocSets: '2', ocPrice: '2.00', ssOcrText: REAL.text_b_rejected }}, true);
  initOrderCheck([], () => {{}}, HEALTH, () => currentAccountId, () => currentUserScope);
  flushTimers(); flushRaf(); await flushMicrotasks();
  const r7d_suspended_kept = {{
    stillLocked: elements.ocSets.disabled,
    suspendedCardVisible: elements.ocResultArea.innerHTML.includes('新資料未套入，已暫停顯示上一單結果'),
    sendDisabled: elements.btnSendToTrade.disabled,
  }};
  // Cancel restores original 2-set NVDA 155/145 ($1,600 / 153)
  elements.btnResumePrevFromResult.dispatch('click');
  flushTimers(); await flushMicrotasks();
  const r7d_cancel_restored = {{
    unlocked: !elements.ocSets.disabled,
    has1600: elements.ocResultArea.innerHTML.includes('$1600.00') || elements.ocResultArea.innerHTML.includes('$1,600.00'),
    has153: elements.ocResultArea.innerHTML.includes('153.00'),
  }};

  // Duplicate pageshow must NOT duplicate listeners
  const pageshowCountBefore = (windowListeners.pageshow || []).length;
  window.dispatch('pageshow', {{ persisted: true }});
  window.dispatch('pageshow', {{ persisted: true }});
  const pageshowCountAfter = (windowListeners.pageshow || []).length;

  // Logout clears private draft -> Back/Forward to different/anon user MUST NOT leak NVDA draft!
  if (typeof clearOrderCheckSessionDraft === 'function') {{
    clearOrderCheckSessionDraft('登出');
  }}
  currentUserScope = 'anon';
  navType = 'back_forward';
  resetDom({{ ocSymbol: 'NVDA', ocSets: '2', ocPrice: '2.00' }}, true);
  initOrderCheck([], () => {{}}, HEALTH, () => currentAccountId, () => currentUserScope);
  flushTimers(); flushRaf(); await flushMicrotasks();
  const r7d_logout_isolated = {{
    noLeakGreen: !elements.ocResultArea.innerHTML.includes('綠色：結構核對通過'),
    sendDisabled: elements.btnSendToTrade.disabled,
  }};

  return {{
    r7a_partial_no_env,
    r7a_silent_post_pageshow,
    r7a_full_restore,
    r7c_legit_600,
    r7c_blank_price,
    r7d_suspended_kept,
    r7d_cancel_restored,
    pageshowListenerStable: pageshowCountBefore === pageshowCountAfter && pageshowCountBefore <= 1,
    r7d_logout_isolated,
  }};
}}

(async () => {{
  try {{
    const out = await runTests();
    print(JSON.stringify({{ ok: true, out }}));
  }} catch (err) {{
    print(JSON.stringify({{ ok: false, error: String(err), stack: err && err.stack ? String(err.stack) : '' }}));
  }}
}})();
"""


class TestR7DraftRestoreIntegrity(unittest.TestCase):
    def test_r7_partial_restore_silent_autofill_legit_600_and_logout_isolation(self) -> None:
        self.assertTrue(JSC_BIN.exists(), "macOS JavaScriptCore (jsc) not found")
        client = _ASGIHelper()
        ws = "qa_r7_draft_restore_v235"
        db_path = resolve_workspace_db_path(ws)
        if db_path.exists():
            db_path.unlink()

        try:
            q1_ocr = client.post("/api/ocr/parse-text", {"raw_text": TEXT_Q1_2SETS, "broker_hint": "AUTO"}, headers={"X-Workspace-Id": ws})["json"]
            b_rej_ocr = client.post("/api/ocr/parse-text", {"raw_text": TEXT_B_REJECTED, "broker_hint": "AUTO"}, headers={"X-Workspace-Id": ws})["json"]

            def _calc(sym, s0, s1, exp, sets_str, price_str):
                return client.post(
                    "/api/order-check",
                    {
                        "intended_strategy": "S04",
                        "symbol": sym,
                        "legs": [
                            {"asset_class": "OPTION", "symbol": sym, "expiry": exp, "right": "PUT", "side": "SELL", "open_action": "STO", "strike": s0, "ratio": "1", "multiplier": "100"},
                            {"asset_class": "OPTION", "symbol": sym, "expiry": exp, "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": s1, "ratio": "1", "multiplier": "100"},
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

            nvda_155_2 = _calc("NVDA", "155", "145", "2026-12-31", "2", "2.00")
            nvda_150_2 = _calc("NVDA", "150", "145", "2026-12-31", "2", "2.00")
            mixed_600 = _calc("NVDA", "100", "95", "2027-02-19", "2", "2.00")
            xsp_def = _calc("XSP", "100", "95", "2027-02-19", "1", "2.00")
            blank_calc = _calc("NVDA", "150", "145", "2026-12-31", "2", "")

            self.assertEqual(nvda_155_2["payoff"]["max_gross_loss"], "1600.00")
            self.assertEqual(nvda_150_2["payoff"]["max_gross_loss"], "600.00")
            self.assertEqual(nvda_150_2["payoff"]["breakevens_gross"], ["148.00"])
            self.assertEqual(mixed_600["payoff"]["max_gross_loss"], "600.00")
            self.assertEqual(mixed_600["payoff"]["breakevens_gross"], ["98.00"])

            script = _build_r7_jsc_harness({
                "text_q1": TEXT_Q1_2SETS,
                "text_b_rejected": TEXT_B_REJECTED,
                "q1_ocr": q1_ocr,
                "b_rejected_ocr": b_rej_ocr,
                "nvda_155_2sets_calc": nvda_155_2,
                "nvda_150_2sets_calc": nvda_150_2,
                "mixed_bad_600_calc": mixed_600,
                "xsp_default_calc": xsp_def,
                "blank_price_calc": blank_calc,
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
            out = res["out"]

            # R7a-1: partial restore without valid envelope MUST NOT fire mixed NVDA+100/95 calc!
            self.assertFalse(out["r7a_partial_no_env"]["mixedCalcSent"])
            self.assertTrue(out["r7a_partial_no_env"]["hasPartialMsg"])
            self.assertFalse(out["r7a_partial_no_env"]["hasGreenOr600"])
            self.assertTrue(out["r7a_partial_no_env"]["chartHidden"])
            self.assertTrue(out["r7a_partial_no_env"]["sendDisabled"])
            self.assertTrue(out["r7a_partial_no_env"]["hasRecheckBtn"])
            self.assertTrue(out["r7a_partial_no_env"]["hasFreshBtn"])

            # R7a-2: silent post-pageshow autofill (no input/change event!) MUST be caught & stopped!
            self.assertFalse(out["r7a_silent_post_pageshow"]["mixedCalcSent"])
            self.assertTrue(out["r7a_silent_post_pageshow"]["hasPartialMsg"])
            self.assertFalse(out["r7a_silent_post_pageshow"]["hasGreenOr600"])
            self.assertTrue(out["r7a_silent_post_pageshow"]["sendDisabled"])
            self.assertTrue(out["r7a_silent_post_pageshow"]["chartHidden"])

            # R7a-3: full versioned restore across Back/Forward works cleanly ($1,600 / 153 / +$240)
            self.assertFalse(out["r7a_full_restore"]["mixedCalcSent"])
            self.assertTrue(out["r7a_full_restore"]["has1600"])
            self.assertTrue(out["r7a_full_restore"]["has153"])
            self.assertTrue(out["r7a_full_restore"]["has240"])
            self.assertFalse(out["r7a_full_restore"]["sendDisabled"])

            # R7c: legitimate 150/145 x 2 sets -> $600 / 148 ALLOWED; blank price stays blocked
            self.assertTrue(out["r7c_legit_600"]["has600"])
            self.assertTrue(out["r7c_legit_600"]["has148"])
            self.assertFalse(out["r7c_legit_600"]["hasPartialMsg"])
            self.assertFalse(out["r7c_legit_600"]["sendDisabled"])
            self.assertTrue(out["r7c_legit_600"]["ocrDidNotOverwriteStrike"])
            self.assertTrue(out["r7c_blank_price"]["priceBlank"])
            self.assertTrue(out["r7c_blank_price"]["blocked"])
            self.assertTrue(out["r7c_blank_price"]["sendDisabled"])

            # R7d: R6 suspended state preserved across return, duplicate pageshow stable, logout clears draft
            self.assertTrue(out["r7d_suspended_kept"]["stillLocked"])
            self.assertTrue(out["r7d_suspended_kept"]["suspendedCardVisible"])
            self.assertTrue(out["r7d_suspended_kept"]["sendDisabled"])
            self.assertTrue(out["r7d_cancel_restored"]["unlocked"])
            self.assertTrue(out["r7d_cancel_restored"]["has1600"])
            self.assertTrue(out["r7d_cancel_restored"]["has153"])
            self.assertTrue(out["pageshowListenerStable"])
            self.assertTrue(out["r7d_logout_isolated"]["noLeakGreen"])
            self.assertTrue(out["r7d_logout_isolated"]["sendDisabled"])
        finally:
            if db_path.exists():
                db_path.unlink()


if __name__ == "__main__":
    unittest.main()
