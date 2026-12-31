"""V2.3.3 R4 Out-of-Order Deferred-Promise Test on Actual `frontend/js/order_check.js` Handlers.

Executed when Node.js 20+ / Playwright Chromium (`workbench-r4.cjs --local`) is unavailable in the local
environment (per Step 6 fallback):
- Fetches REAL backend JSON from isolated local FastAPI ASGI workspace (DEMO only, zero trades written).
- Executes the ACTUAL `frontend/js/order_check.js` handlers in macOS built-in JavaScriptCore (`jsc`)
  with manually-releasable deferred Promises delivering A's real JSON AFTER B is blocked on screen
  (even after AbortController.abort() is invoked, independently verifying late-arrival rejection).
- Audits EVERY DOM mutation for zero transient flash of GREEN / $800 / $153 / 155P / take-profit / chart /
  enabled #btnSendToTrade.
- NOTE: Real Chromium/Playwright browser UI rendering remains explicitly marked NOT TESTED.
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

TEXT_B = (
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


def _build_jsc_harness(real_payloads: Dict[str, Any]) -> str:
    src = (PROJECT_ROOT / "frontend" / "js" / "order_check.js").read_text(encoding="utf-8")
    # Strip the two ES module import lines & `export ` keywords in memory ONLY (app file untouched!)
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

// Minimal deterministic DOM & timer shim with FULL mutation audit log
const mutations = [];
let auditActive = false;
function recordMutation(target, prop, value) {{
  if (!auditActive) return;
  mutations.push({{ t: Date.now(), target, prop, value: String(value) }});
}}

class FakeClassList {{
  constructor(el, initial = []) {{
    this._el = el;
    this._set = new Set(initial);
  }}
  add(...cls) {{
    cls.forEach((c) => this._set.add(c));
    recordMutation(this._el.id, 'classList', Array.from(this._set).join(' '));
  }}
  remove(...cls) {{
    cls.forEach((c) => this._set.delete(c));
    recordMutation(this._el.id, 'classList', Array.from(this._set).join(' '));
  }}
  toggle(c, force) {{
    if (force === undefined) {{
      if (this._set.has(c)) this._set.delete(c); else this._set.add(c);
    }} else if (force) {{
      this._set.add(c);
    }} else {{
      this._set.delete(c);
    }}
    recordMutation(this._el.id, 'classList', Array.from(this._set).join(' '));
    return this._set.has(c);
  }}
  contains(c) {{ return this._set.has(c); }}
}}

class FakeEl {{
  constructor(id, opts = {{}}) {{
    this.id = id;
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
    this.classList = new FakeClassList(this, opts.classes || []);
    this._listeners = {{}};
  }}
  get value() {{ return this._value; }}
  set value(v) {{
    this._value = String(v);
    recordMutation(this.id, 'value', this._value);
  }}
  get innerHTML() {{ return this._innerHTML; }}
  set innerHTML(v) {{
    this._innerHTML = String(v);
    recordMutation(this.id, 'innerHTML', this._innerHTML);
  }}
  get textContent() {{ return this._textContent; }}
  set textContent(v) {{
    this._textContent = String(v);
    recordMutation(this.id, 'textContent', this._textContent);
  }}
  get disabled() {{ return this._disabled; }}
  set disabled(v) {{
    this._disabled = Boolean(v);
    recordMutation(this.id, 'disabled', this._disabled);
  }}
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
  getContext() {{
    return {{ clearRect() {{}}, fillRect() {{}}, drawImage() {{}}, fillText() {{}} }};
  }}
  querySelectorAll() {{ return []; }}
  querySelector() {{ return null; }}
  scrollIntoView() {{}}
  focus() {{}}
  blur() {{}}
}}

let elements = {{}};
function resetDom() {{
  elements = {{}};
  mutations.length = 0;
  auditActive = false;
  const defs = [
    ['ocIntent', {{ value: 'S04', options: [{{ value: 'S04' }}, {{ value: 'S08' }}, {{ value: 'S03' }}, {{ value: 'S09' }}] }}],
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
    ['gkLegIvsList', {{}}],
    ['ocTemplateSelect', {{}}],
    ['ocLegsList', {{}}],
    ['ocValidationInline', {{ classes: ['hidden'] }}],
    ['ocResultArea', {{}}],
    ['ocResultCard', {{}}],
    ['payoffChartWrap', {{}}],
    ['payoffCanvas', {{}}],
    ['payoffChartTitle', {{}}],
    ['chartHoverReadout', {{}}],
    ['btnAddOcLeg', {{}}],
    ['btnSendToTrade', {{ disabled: false }}],
    ['btnJumpToResult', {{}}],
    ['btnPresetBug01', {{}}],
    ['btnPresetMcMeal', {{}}],
    ['ssFile', {{}}],
    ['ssCanvas', {{ classes: ['hidden'] }}],
    ['ssOcrText', {{ value: '' }}],
    ['ssBroker', {{ value: 'AUTO' }}],
    ['ssAfterHours', {{ checked: false }}],
    ['btnMaskTopBar', {{}}],
    ['btnClearMask', {{}}],
    ['btnOcrSample', {{}}],
    ['btnParseOcrLocal', {{}}],
    ['ssVerifyBox', {{ classes: ['hidden'] }}],
    ['ssQuoteBadge', {{}}],
    ['ocrIncompleteAlert', {{ classes: ['hidden'] }}],
    ['ocrQtyModeBox', {{ classes: ['hidden'] }}],
    ['ocrLegsPreview', {{}}],
    ['ocrSym', {{ value: '' }}],
    ['ocrExp', {{ value: '' }}],
    ['ocrStrike', {{ value: '' }}],
    ['ocrRight', {{ value: '' }}],
    ['ocrSide', {{ value: '' }}],
    ['ocrQty', {{ value: '' }}],
    ['ocrAvg', {{ value: '' }}],
    ['ocrBidAsk', {{ value: '' }}],
    ['ocrNetType', {{ value: '' }}],
    ['ocrMult', {{ value: '' }}],
    ['ocrEditDiffAlert', {{ classes: ['hidden'] }}],
    ['ocrConfirmBox', {{ classes: ['hidden'] }}],
    ['ocrConfirmManualEdits', {{ checked: false }}],
    ['ocrConfirmLabel', {{}}],
    ['btnApplyOcrToCheck', {{ disabled: true }}],
    ['btnCancelOcrImport', {{}}],
    ['btnResumePrevFromResult', {{}}],
  ];
  for (const id of REAL.all_html_ids) {{
    elements[id] = new FakeEl(id);
  }}
  for (const [id, opts] of defs) {{
    elements[id] = new FakeEl(id, opts);
  }}
}}

const document = {{
  activeElement: null,
  getElementById(id) {{ return elements[id] || null; }},
  querySelectorAll() {{ return []; }},
  querySelector() {{ return null; }},
}};

// Deterministic immediate/queued timer helpers for jsc
let _timerId = 1;
const _timers = new Map();
function setTimeout(fn, ms) {{
  const id = _timerId++;
  _timers.set(id, fn);
  return id;
}}
function clearTimeout(id) {{
  _timers.delete(id);
}}
function flushTimers() {{
  const pending = Array.from(_timers.entries());
  _timers.clear();
  for (const [, fn] of pending) {{
    fn();
  }}
}}

class AbortController {{
  constructor() {{
    this.signal = {{ aborted: false }};
  }}
  abort() {{
    this.signal.aborted = true;
  }}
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
const showToast = () => {{}};
const renderPayoffChart = () => {{}};

// Controllable deferred-Promise API router!
let apiHandler = null;
function api(url, opts = {{}}) {{
  return apiHandler(url, opts);
}}

// ---- Load ACTUAL frontend/js/order_check.js ----
{order_check_body}

// Helper to flush Promise microtask queue in jsc
async function flushMicrotasks(n = 8) {{
  for (let i = 0; i < n; i++) {{
    await Promise.resolve();
  }}
}}

function checkForbiddenResiduals(text) {{
  const forbidden = ['綠色：結構核對通過', '800.00', '153.00', '155P', 'ocTakeProfitCard', 'ocRiskSummaryCard'];
  return forbidden.filter((tok) => text.includes(tok));
}}

function auditMutationsForFlash() {{
  const flashes = [];
  for (const m of mutations) {{
    if (m.target === 'ocResultArea' && m.prop === 'innerHTML') {{
      const hit = checkForbiddenResiduals(m.value);
      if (hit.length) flashes.push({{ target: m.target, prop: m.prop, hit }});
    }}
    if (m.target === 'btnSendToTrade' && m.prop === 'disabled' && m.value === 'false') {{
      flashes.push({{ target: m.target, prop: m.prop, value: m.value }});
    }}
    if (m.target === 'btnApplyOcrToCheck' && m.prop === 'disabled' && m.value === 'false') {{
      flashes.push({{ target: m.target, prop: m.prop, value: m.value }});
    }}
    if (m.target === 'payoffChartWrap' && m.prop === 'classList' && !m.value.includes('hidden')) {{
      flashes.push({{ target: m.target, prop: m.prop, value: m.value }});
    }}
  }}
  return flashes;
}}

async function runSelfTest() {{
  // Prove our detector catches an unguarded handler that accepts late A!
  let stateHtml = 'B-blocked';
  let applyDisabled = true;
  let sendDisabled = true;
  let releaseA;
  const pA = new Promise((res) => {{ releaseA = res; }});
  pA.then(() => {{
    // Unguarded bug: late A overwrites B!
    stateHtml = '<div id="ocRiskSummaryCard">綠色：結構核對通過 800.00 153.00 155P ocTakeProfitCard</div>';
    applyDisabled = false;
    sendDisabled = false;
  }});
  releaseA(REAL.a_calc_json);
  await flushMicrotasks();
  const hits = checkForbiddenResiduals(stateHtml);
  return {{
    unguarded_detected: hits.length === 6 && !applyDisabled && !sendDisabled,
    detected_residuals: hits,
  }};
}}

async function runPathOcr() {{
  resetDom();
  const events = [];
  let evSeq = 0;
  const logEv = (name) => events.push({{ seq: ++evSeq, event: name, t: Date.now() }});
  let releaseA = null;
  let aSignalAborted = false;

  apiHandler = (url, opts) => {{
    if (url === '/api/ocr/parse-text') {{
      const raw = opts.body?.raw_text || '';
      if (raw.includes('155 Put')) {{
        return new Promise((resolve) => {{
          logEv('A-held');
          releaseA = () => {{
            aSignalAborted = Boolean(opts.signal?.aborted);
            // Deliberately deliver A's REAL JSON even if AbortController.abort() fired!
            resolve(REAL.a_ocr_json);
          }};
        }});
      }}
      if (raw.includes('150 Put')) {{
        logEv('B-response');
        return Promise.resolve(REAL.b_ocr_json);
      }}
    }}
    return Promise.resolve(REAL.a_calc_json);
  }};

  initOrderCheck([], () => {{}}, {{ default_expiry_ny: '2026-12-31', default_far_expiry_ny: '2027-01-15', is_ny_market_open: false }}, () => 'ACC_DEMO');

  // 1. Start A parse (held in deferred Promise!)
  elements.ssOcrText.value = REAL.text_a;
  elements.ssOcrText.dispatch('input');
  elements.btnParseOcrLocal.dispatch('click');
  await flushMicrotasks();

  // 2. Replace with B & parse B (returns immediately while A is still held!)
  elements.ssOcrText.value = REAL.text_b;
  elements.ssOcrText.dispatch('input');
  elements.btnParseOcrLocal.dispatch('click');
  await flushMicrotasks();

  // 3. Verify B-blocked-on-screen BEFORE releasing A
  const bSnap = {{
    ssOcrText_has_B: elements.ssOcrText.value.includes('150 Put') && elements.ssOcrText.value.includes('(50)'),
    legsPreview_has_150_PUT: elements.ocrLegsPreview.innerHTML.includes('150 PUT'),
    legsPreview_has_155_PUT: elements.ocrLegsPreview.innerHTML.includes('155 PUT'),
    incompleteAlert_has_100_50: elements.ocrIncompleteAlert.textContent.includes('100 / 50'),
    suspendedCard_visible: elements.ocResultArea.innerHTML.includes('新資料未套入，已暫停顯示上一單結果'),
    applyDisabled: elements.btnApplyOcrToCheck.disabled,
    sendDisabled: elements.btnSendToTrade.disabled,
    chartHidden: elements.payoffChartWrap.classList.contains('hidden'),
  }};
  logEv('B-blocked-on-screen');

  // 4. Enable mutation flash audit, release A's REAL JSON, flush microtasks & timers!
  mutations.length = 0;
  auditActive = true;
  releaseA();
  await flushMicrotasks(12);
  flushTimers();
  await flushMicrotasks(12);
  logEv('A-return');
  auditActive = false;

  const afterSnap = {{
    ssOcrText_has_B: elements.ssOcrText.value.includes('150 Put') && elements.ssOcrText.value.includes('(50)'),
    legsPreview_has_150_PUT: elements.ocrLegsPreview.innerHTML.includes('150 PUT'),
    legsPreview_has_155_PUT: elements.ocrLegsPreview.innerHTML.includes('155 PUT'),
    incompleteAlert_has_100_50: elements.ocrIncompleteAlert.textContent.includes('100 / 50'),
    suspendedCard_visible: elements.ocResultArea.innerHTML.includes('新資料未套入，已暫停顯示上一單結果'),
    applyDisabled: elements.btnApplyOcrToCheck.disabled,
    sendDisabled: elements.btnSendToTrade.disabled,
    chartHidden: elements.payoffChartWrap.classList.contains('hidden'),
    forbiddenInResult: checkForbiddenResiduals(elements.ocResultArea.innerHTML),
    transientFlashes: auditMutationsForFlash(),
    aSignalAborted,
  }};

  return {{ path: 'ocr', events, before_A_return: bSnap, after_A_return: afterSnap }};
}}

async function runPathCalc() {{
  resetDom();
  const events = [];
  let evSeq = 0;
  const logEv = (name) => events.push({{ seq: ++evSeq, event: name, t: Date.now() }});
  let releaseACalc = null;
  let aCalcAborted = false;

  apiHandler = (url, opts) => {{
    if (url === '/api/ocr/parse-text') {{
      const raw = opts.body?.raw_text || '';
      if (raw.includes('155 Put')) return Promise.resolve(REAL.a_ocr_json);
      if (raw.includes('150 Put')) {{
        logEv('B-response');
        return Promise.resolve(REAL.b_ocr_json);
      }}
    }}
    if (url === '/api/order-check') {{
      if (opts.body?.symbol !== 'NVDA') return Promise.resolve(REAL.a_calc_json);
      return new Promise((resolve) => {{
        events.push({{ event: 'A-held', t: Date.now() }});
        releaseACalc = () => {{
          aCalcAborted = Boolean(opts.signal?.aborted);
          // Deliberately deliver A's REAL GREEN $800 / $153 JSON even after AbortController.abort()!
          resolve(REAL.a_calc_json);
        }};
      }});
    }}
    return Promise.resolve({{}});
  }};

  initOrderCheck([], () => {{}}, {{ default_expiry_ny: '2026-12-31', default_far_expiry_ny: '2027-01-15', is_ny_market_open: false }}, () => 'ACC_DEMO');

  // 1. Parse A and click Apply -> triggers /api/order-check which is HELD in deferred Promise!
  elements.ssOcrText.value = REAL.text_a;
  elements.ssOcrText.dispatch('input');
  elements.btnParseOcrLocal.dispatch('click');
  await flushMicrotasks();
  elements.btnApplyOcrToCheck.dispatch('click');
  flushTimers(); // Triggers runOrderCheck() -> holds A-calc!
  await flushMicrotasks();

  // 2. Replace with B & parse B -> B conflict displays immediately while A's /api/order-check is still held!
  elements.ssOcrText.value = REAL.text_b;
  elements.ssOcrText.dispatch('input');
  elements.btnParseOcrLocal.dispatch('click');
  await flushMicrotasks();

  // 3. Snapshot B-blocked-on-screen BEFORE releasing A's /api/order-check
  const bSnap = {{
    ssOcrText_has_B: elements.ssOcrText.value.includes('150 Put') && elements.ssOcrText.value.includes('(50)'),
    legsPreview_has_150_PUT: elements.ocrLegsPreview.innerHTML.includes('150 PUT'),
    incompleteAlert_has_100_50: elements.ocrIncompleteAlert.textContent.includes('100 / 50'),
    suspendedCard_visible: elements.ocResultArea.innerHTML.includes('新資料未套入，已暫停顯示上一單結果'),
    applyDisabled: elements.btnApplyOcrToCheck.disabled,
    sendDisabled: elements.btnSendToTrade.disabled,
    chartHidden: elements.payoffChartWrap.classList.contains('hidden'),
    draftPreserved: {{ symbol: elements.ocSymbol.value, price: elements.ocPrice.value, sets: elements.ocSets.value }},
    forbiddenInResult: checkForbiddenResiduals(elements.ocResultArea.innerHTML),
  }};
  logEv('B-blocked-on-screen');

  // 4. Enable mutation flash audit, release A's REAL GREEN $800 /api/order-check JSON!
  mutations.length = 0;
  auditActive = true;
  releaseACalc();
  await flushMicrotasks(12);
  flushTimers();
  await flushMicrotasks(12);
  logEv('A-return');
  auditActive = false;

  const afterSnap = {{
    ssOcrText_has_B: elements.ssOcrText.value.includes('150 Put') && elements.ssOcrText.value.includes('(50)'),
    legsPreview_has_150_PUT: elements.ocrLegsPreview.innerHTML.includes('150 PUT'),
    incompleteAlert_has_100_50: elements.ocrIncompleteAlert.textContent.includes('100 / 50'),
    suspendedCard_visible: elements.ocResultArea.innerHTML.includes('新資料未套入，已暫停顯示上一單結果'),
    applyDisabled: elements.btnApplyOcrToCheck.disabled,
    sendDisabled: elements.btnSendToTrade.disabled,
    chartHidden: elements.payoffChartWrap.classList.contains('hidden'),
    draftPreserved: {{ symbol: elements.ocSymbol.value, price: elements.ocPrice.value, sets: elements.ocSets.value }},
    forbiddenInResult: checkForbiddenResiduals(elements.ocResultArea.innerHTML),
    transientFlashes: auditMutationsForFlash(),
    aCalcAborted,
  }};

  return {{ path: 'calc', events, before_A_return: bSnap, after_A_return: afterSnap }};
}}

(async () => {{
  try {{
    const selfTest = await runSelfTest();
    const ocrRes = await runPathOcr();
    const calcRes = await runPathCalc();
    print(JSON.stringify({{ ok: true, selfTest, ocr: ocrRes, calc: calcRes }}));
  }} catch (err) {{
    print(JSON.stringify({{ ok: false, error: String(err), stack: err && err.stack ? String(err.stack) : '' }}));
  }}
}})();
"""


class TestR4OutOfOrderDeferredPromises(unittest.TestCase):
    def test_r4_both_paths_strict_out_of_order_delivery_and_zero_flash(self) -> None:
        # Keep this control case away from its fixed 2026-12-31 expiry.
        from unittest.mock import patch
        from datetime import datetime, timezone
        clock = patch("backend.money.now_utc", return_value=datetime(2026, 12, 14, 18, tzinfo=timezone.utc))
        clock.start()
        self.addCleanup(clock.stop)
        self.assertTrue(JSC_BIN.exists(), "macOS JavaScriptCore (jsc) not found")
        client = _ASGIHelper()
        ws = "qa_r4_deferred_v233"
        db_path = resolve_workspace_db_path(ws)
        if db_path.exists():
            db_path.unlink()

        try:
            # 1. Record isolated DEMO trade count BEFORE
            dash_before = client.get("/api/dashboard?account_id=ACC_DEMO", headers={"X-Workspace-Id": ws})["json"]
            trades_before = len(dash_before["trades"])

            # 2. Fetch 100% REAL JSON responses from backend for A (ocr + calc) and B (ocr)
            a_ocr = client.post("/api/ocr/parse-text", {"raw_text": TEXT_A, "broker_hint": "AUTO"}, headers={"X-Workspace-Id": ws})["json"]
            b_ocr = client.post("/api/ocr/parse-text", {"raw_text": TEXT_B, "broker_hint": "AUTO"}, headers={"X-Workspace-Id": ws})["json"]
            self.assertTrue(a_ocr["can_apply"])
            self.assertEqual(a_ocr["legs"][0]["strike"], "155")
            self.assertFalse(b_ocr["can_apply"])
            self.assertTrue(b_ocr["multiplier_conflict"])
            self.assertEqual(b_ocr["legs"][0]["strike"], "150")

            a_calc = client.post(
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
                        for l in a_ocr["legs"]
                    ],
                    "net_type": "CREDIT",
                    "price": "2.00",
                    "sets": "1",
                    "multiplier": "100",
                    "total_fees": "0",
                    "tick_size": "0.01",
                    "target_pcts": ["50", "60", "70"],
                    "mode": "HISTORICAL_REVIEW",
                },
                headers={"X-Workspace-Id": ws},
            )["json"]
            self.assertEqual(a_calc["safety"]["level"], "GREEN")
            self.assertEqual(a_calc["payoff"]["max_gross_loss"], "800.00")
            self.assertEqual(a_calc["payoff"]["breakevens_gross"], ["153.00"])

            # 3. Execute ACTUAL `frontend/js/order_check.js` in jsc with deferred Promises
            script = _build_jsc_harness({
                "text_a": TEXT_A,
                "text_b": TEXT_B,
                "a_ocr_json": a_ocr,
                "b_ocr_json": b_ocr,
                "a_calc_json": a_calc,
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

            # Self-test control proves detector catches unguarded stale arrival
            self.assertTrue(res["selfTest"]["unguarded_detected"])

            # Verify strict event order on BOTH paths: A-held -> B-response -> B-blocked-on-screen -> A-return
            expected_seq = ["A-held", "B-response", "B-blocked-on-screen", "A-return"]
            for path_key in ("ocr", "calc"):
                pr = res[path_key]
                seq = [e["event"] for e in pr["events"]]
                self.assertEqual(seq, expected_seq, f"{path_key} event order mismatch: {seq}")
                for snap_name in ("before_A_return", "after_A_return"):
                    snap = pr[snap_name]
                    self.assertTrue(snap["ssOcrText_has_B"])
                    self.assertTrue(snap["legsPreview_has_150_PUT"])
                    self.assertTrue(snap["incompleteAlert_has_100_50"])
                    self.assertTrue(snap["suspendedCard_visible"])
                    self.assertTrue(snap["applyDisabled"])
                    self.assertTrue(snap["sendDisabled"])
                    self.assertTrue(snap["chartHidden"])
                after = pr["after_A_return"]
                self.assertEqual(after["forbiddenInResult"], [])
                self.assertEqual(after["transientFlashes"], [])

            # Path-specific assertions
            self.assertFalse(res["ocr"]["after_A_return"]["legsPreview_has_155_PUT"])
            self.assertEqual(res["calc"]["after_A_return"]["draftPreserved"], {"symbol": "NVDA", "price": "2.00", "sets": "1"})

            # 4. Verify isolated DEMO trade count AFTER == BEFORE
            dash_after = client.get("/api/dashboard?account_id=ACC_DEMO", headers={"X-Workspace-Id": ws})["json"]
            self.assertEqual(len(dash_after["trades"]), trades_before)

            if os.environ.get("R4_PRINT_REPORT") == "1":
                print("\nR4_DEFERRED_PROMISE_REPORT=" + json.dumps({
                    "trades_before": trades_before,
                    "trades_after": len(dash_after["trades"]),
                    "selfTest": res["selfTest"],
                    "ocr": res["ocr"],
                    "calc": res["calc"],
                }, ensure_ascii=False))
        finally:
            if db_path.exists():
                db_path.unlink()


if __name__ == "__main__":
    unittest.main()
