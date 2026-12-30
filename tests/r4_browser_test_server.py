"""Isolated Local-Only R4 Browser Acceptance Test Server (NO production edits, NO Node/Playwright needed).

Serves the REAL unmodified Options Workbench app (`backend.main.app`, real `frontend/index.html`, real CSS & real JS)
on `http://127.0.0.1:8766` backed by a disposable isolated DEMO SQLite DB, adding ONLY two test-only routes:
  - GET /__r4_test__?kind=ocr|calc  -> real index.html + <script src="/__r4_gate__.js?kind=...">
  - GET /__r4_gate__.js             -> buffered-Response fetch gate + real MutationObserver flash detector + test bar UI

NEVER imported by production code or deployed to Render.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from urllib.parse import parse_qs

# Force completely isolated disposable SQLite DB BEFORE importing backend.main
_TEMP_DB = Path(tempfile.gettempdir()) / "workbench_r4_browser_isolated_demo.db"
if _TEMP_DB.exists():
    _TEMP_DB.unlink()
os.environ["WORKBENCH_DB_PATH"] = str(_TEMP_DB)
os.environ["WORKBENCH_MULTI_USER"] = "false"

import uvicorn  # noqa: E402
from backend.main import FRONTEND_DIR, app as real_app  # noqa: E402

GATE_JS = r"""
(() => {
  const params = new URLSearchParams(window.location.search);
  const rawKind = params.get('kind') || 'ocr';
  const KIND = ['ocr', 'calc', 'ocr_after_cancel', 'calc_after_cancel'].includes(rawKind) ? rawKind : 'ocr';
  const TEXT_A = "NVDA Dec31\u201926 155/145 Bull Put\nSell 1 Dec31\u201926 155 Put (100) Symbol: NVDA\nBuy 1 Dec31\u201926 145 Put (100) Symbol: NVDA\nQuantity 1\nAverage Price 2.00\nNet Credit";
  const TEXT_B = "NVDA Dec31\u201926 150/145 Bull Put\nSell 1 Dec31\u201926 150 Put (100)\nBuy 1 Dec31\u201926 145 Put (50)\nQuantity 1\nAverage Price 2.00\nNet Credit";

  const state = {
    kind: KIND,
    startMs: performance.now(),
    seq: 0,
    events: [],
    takenA: false,
    releaseA: null,
    aStatus: null,
    aBytesVerified: false,
    aSignalAbortedAtRelease: null,
    bSeen: false,
    bBlockedLogged: false,
    armed: false,
    released: false,
    postVerified: false,
    violations: [],
    mutationChecks: 0,
    tradesBefore: null,
    tradesAfter: null,
  };
  window.__wbR4State = state;

  function logEvent(code, label, extra = '') {
    state.seq += 1;
    const relMs = Math.round((performance.now() - state.startMs) * 10) / 10;
    state.events.push({ seq: state.seq, code, label, relMs, extra });
    renderBar();
  }

  // 1. Wrap fetch BEFORE app.js executes — buffers FULL real HTTP response bytes before holding!
  const realFetch = window.fetch.bind(window);
  window.fetch = async function (resource, init) {
    const urlStr = typeof resource === 'string' ? resource : (resource && (resource.url || resource.href)) || '';
    const url = new URL(urlStr, window.location.origin);
    let bodyStr = '';
    if (init && init.body != null) {
      bodyStr = typeof init.body === 'string' ? init.body : String(init.body);
    } else if (resource && typeof resource.clone === 'function' && resource.body) {
      try { bodyStr = await resource.clone().text(); } catch (_) {}
    }

    const isCalc = /\/api\/order-check\/?$/.test(url.pathname);
    const isOcr = /\/api\/ocr\/parse-text\/?$/.test(url.pathname);
    let isHoldTarget = false;
    if (KIND === 'ocr') {
      isHoldTarget = isOcr && bodyStr.includes('155/145 Bull Put') && bodyStr.includes('155 Put');
    } else if (KIND === 'calc') {
      isHoldTarget = isCalc && bodyStr.includes('NVDA') && /\b155\b/.test(bodyStr);
    } else if (KIND === 'ocr_after_cancel') {
      // Hold B's OCR parse so user can cancel BEFORE B returns, then release B AFTER cancel!
      isHoldTarget = isOcr && bodyStr.includes('150/145 Bull Put') && bodyStr.includes('145 Put (50)');
    } else if (KIND === 'calc_after_cancel') {
      // Hold a stale 3-set order-check response so user can revert/suspend/cancel, then release stale 3-set calc AFTER cancel!
      isHoldTarget = isCalc && bodyStr.includes('NVDA') && /"sets"\s*:\s*"3"/.test(bodyStr);
    }
    const isB = (KIND !== 'ocr_after_cancel') && isOcr && bodyStr.includes('150/145 Bull Put') && bodyStr.includes('145 Put (50)');

    const shouldHold = isHoldTarget && !state.takenA;
    if (shouldHold) state.takenA = true;

    const res = await realFetch(resource, init);

    if (isB) {
      state.bSeen = true;
      logEvent('B-response', '② B 已返回', `HTTP ${res.status}`);
    }

    if (!shouldHold) return res;

    // Fully read real response bytes BEFORE holding (so transport abort CANNOT prevent delivery to caller!)
    const bytes = await res.arrayBuffer();
    const textA = new TextDecoder().decode(bytes);
    JSON.parse(textA);
    const sigOk = KIND === 'ocr_after_cancel'
      ? /\b150(?:\b|P)/i.test(textA)
      : (KIND === 'calc_after_cancel' ? /2400\.00/.test(textA) : /\b155(?:\b|P)/i.test(textA));
    if (!sigOk) {
      state.violations.push(`Held real JSON missing expected signature for ${KIND}`);
    } else {
      state.aBytesVerified = true;
    }
    state.aStatus = res.status;
    const savedResp = new Response(bytes, {
      status: res.status,
      statusText: res.statusText,
      headers: res.headers,
    });

    await new Promise((resolve) => {
      state.releaseA = () => {
        state.aSignalAbortedAtRelease = Boolean(init && init.signal && init.signal.aborted);
        resolve();
      };
      logEvent('A-held', '① 目標回應已暫停', `kind=${KIND}｜HTTP ${res.status}｜bytes=${bytes.byteLength}｜sigOk=${state.aBytesVerified}`);
    });

    // Deliver savedResp to fetch's caller; schedule step ④ in next task right after caller receives it!
    setTimeout(() => {
      logEvent('A-return', '④ A 已放行並交付', `HTTP ${res.status}｜signalAborted=${state.aSignalAbortedAtRelease}`);
      setTimeout(async () => {
        runSnapshotCheck('post-delivery');
        try {
          const dRes = await realFetch('/api/dashboard?account_id=ACC_DEMO');
          const dJson = await dRes.json();
          state.tradesAfter = Array.isArray(dJson.trades) ? dJson.trades.length : null;
        } catch (_) {}
        state.postVerified = true;
        logEvent('post-verify', '⑤ 交付後畫面複核完成', `mutations=${state.mutationChecks}｜violations=${state.violations.length}｜trades=${state.tradesBefore}->${state.tradesAfter}`);
      }, 1100);
    }, 0);

    return savedResp;
  };

  function isVisible(node) {
    if (!node) return false;
    const rects = node.getClientRects();
    if (!rects || !rects.length) return false;
    return window.getComputedStyle(node).visibility !== 'hidden' && window.getComputedStyle(node).display !== 'none';
  }

  function inspectScreen() {
    const one = (id) => document.getElementById(id);
    const input = one('ssOcrText');
    const box = one('ssVerifyBox');
    const card = one('ocOcrSuspendedCard');
    const result = one('ocResultArea');
    const chartWrap = one('payoffChartWrap');
    const applyBtn = one('btnApplyOcrToCheck');
    const sendBtn = one('btnSendToTrade');
    const setsEl = one('ocSets');

    if (KIND === 'ocr_after_cancel' || KIND === 'calc_after_cancel') {
      // Expected steady state AFTER cancel: Order A (1 set, $800, 153.00, GREEN, unlocked, no suspended card, no $2400)
      const resTxt = result ? result.innerText : '';
      const hasA = /800\.00/.test(resTxt) && /153\.00/.test(resTxt) && /×\s*1\s*張/.test(resTxt);
      const hasStale2400 = /2,?400\.00|×\s*3\s*張/.test(resTxt);
      const cardVis = isVisible(card);
      const boxVis = isVisible(box);
      const unlocked = Boolean(setsEl && !setsEl.disabled && setsEl.value === '1');
      const sendEnabled = Boolean(sendBtn && !sendBtn.disabled);
      return {
        rawOk: true, boxVis, conflictOk: !boxVis, cardVis, staleMatch: hasStale2400 || cardVis || boxVis,
        chartVis: isVisible(chartWrap), applyDisabled: Boolean(applyBtn && applyBtn.disabled), sendDisabled: !sendEnabled,
        allClean: hasA && !hasStale2400 && !cardVis && !boxVis && unlocked && sendEnabled,
      };
    }

    const rawOk = Boolean(input && input.value === TEXT_B);
    const boxVis = isVisible(box);
    const boxTxt = box ? box.innerText : '';
    const conflictOk = boxVis && /100\s*\/\s*50/.test(boxTxt) && /150\s*PUT/i.test(boxTxt);
    const cardVis = isVisible(card) && /新資料未套入/.test(card.innerText || '');
    const resTxt = result ? result.innerText : '';
    const staleMatch = isVisible(result) && /🟢|結構核對通過|800\.00|153\.00|155P|60\.00%/.test(resTxt);
    const chartVis = isVisible(chartWrap);
    const applyDisabled = Boolean(applyBtn && applyBtn.disabled);
    const sendDisabled = Boolean(sendBtn && sendBtn.disabled);

    return {
      rawOk, boxVis, conflictOk, cardVis, staleMatch, chartVis, applyDisabled, sendDisabled,
      allClean: rawOk && conflictOk && cardVis && !staleMatch && !chartVis && applyDisabled && sendDisabled,
    };
  }

  function runSnapshotCheck(phase) {
    const s = inspectScreen();
    state.mutationChecks += 1;
    const readyToArm = KIND === 'ocr_after_cancel'
      ? (state.takenA && s.allClean)
      : (KIND === 'calc_after_cancel' ? (state.takenA && state.bSeen && s.allClean) : (state.bSeen && s.allClean));
    if (!state.armed && readyToArm) {
      state.armed = true;
      if (!state.bBlockedLogged) {
        state.bBlockedLogged = true;
        logEvent(
          'B-blocked-on-screen',
          (KIND === 'ocr_after_cancel' || KIND === 'calc_after_cancel') ? '③ 已取消並恢復原單 A（可放行延遲舊回應）' : '③ 瀏覽器已顯示 B 拒絕',
          (KIND === 'ocr_after_cancel' || KIND === 'calc_after_cancel') ? '1組+$800+153+已解鎖' : '150PUT+100/50+暫停卡+套入/入帳停用',
        );
      }
      return;
    }
    if (!state.armed) return;
    if (!s.allClean) {
      const reasons = [];
      if (!s.rawOk) reasons.push('ssOcrText changed');
      if (!s.conflictOk) reasons.push('B conflict missing');
      if (!s.cardVis) reasons.push('suspended card missing');
      if (s.staleMatch) reasons.push('stale A result flashed');
      if (s.chartVis) reasons.push('payoffChartWrap became visible');
      if (!s.applyDisabled) reasons.push('btnApplyOcrToCheck enabled');
      if (!s.sendDisabled) reasons.push('btnSendToTrade enabled');
      const msg = `[${phase}] ${reasons.join('; ')}`;
      if (!state.violations.includes(msg)) {
        state.violations.push(msg);
        renderBar();
      }
    }
  }

  let isRenderingBar = false;
  function renderBar() {
    if (isRenderingBar) return;
    const bar = document.getElementById('r4TestBar');
    if (!bar) return;
    isRenderingBar = true;
    try {
      const statusEl = document.getElementById('r4StatusLine');
      const relBtn = document.getElementById('r4ReleaseBtn');
      const logEl = document.getElementById('r4EventLog');
      const snap = inspectScreen();
      const heldNow = Boolean(state.releaseA) && !state.released;
      if (statusEl) {
        statusEl.textContent =
          `[R4 測試頁｜路徑=${KIND.toUpperCase()}] ` +
          `狀態：${state.postVerified ? '⑤ 已完成複核' : (state.released ? '④ 已放行 A，觀察 1.1s 中…' : (state.bBlockedLogged ? '③ B 已顯示拒絕（可按「放行 A」）' : (heldNow ? '① A 已暫停（待貼 B 解析）' : '待開始')))} ｜ ` +
          `Mutation檢查=${state.mutationChecks} 次 ｜ 閃現/違規=${state.violations.length} ｜ 交易筆數=${state.tradesBefore ?? '?'}→${state.tradesAfter ?? '?'} ｜ ` +
          `套入停用=${snap.applyDisabled} 入帳停用=${snap.sendDisabled} 損益圖隱藏=${!snap.chartVis}`;
      }
      if (relBtn) {
        relBtn.disabled = !(heldNow && state.bBlockedLogged);
      }
      if (logEl) {
        const evLines = state.events.map((e) => `#${e.seq} [${e.relMs}ms] ${e.code}｜${e.label}${e.extra ? '（' + e.extra + '）' : ''}`);
        if (state.violations.length) {
          evLines.push('VIOLATIONS: ' + state.violations.join(' | '));
        }
        logEl.textContent = evLines.join('\n');
      }
    } finally {
      isRenderingBar = false;
    }
  }

  function mountBar() {
    if (document.getElementById('r4TestBar')) return;
    const bar = document.createElement('div');
    bar.id = 'r4TestBar';
    bar.style.cssText = 'position:sticky;top:0;z-index:9999;background:#1e1b4b;color:#f8fafc;border-bottom:2px solid #818cf8;padding:10px 14px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;';
    bar.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;">
        <div id="r4StatusLine" style="font-weight:700;">初始化 R4 測試控制列…</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <button type="button" id="r4ReleaseBtn" disabled style="padding:6px 12px;border-radius:6px;border:1px solid #a5b4fc;background:#4f46e5;color:#fff;font-weight:700;cursor:pointer;">放行 A（交付已暫緩真實回應）</button>
        </div>
      </div>
      <pre id="r4EventLog" style="margin:6px 0 0;padding:6px 8px;background:#0f172a;border-radius:6px;white-space:pre-wrap;max-height:140px;overflow:auto;color:#e2e8f0;"></pre>
    `;
    document.body.prepend(bar);

    document.getElementById('r4ReleaseBtn').addEventListener('click', () => {
      if (!state.releaseA || state.released) return;
      state.released = true;
      const fn = state.releaseA;
      state.releaseA = null;
      fn();
      renderBar();
    });

    const mo = new MutationObserver((records) => {
      if (isRenderingBar) return;
      const appMutated = records.some((r) => !bar.contains(r.target));
      if (!appMutated) return;
      runSnapshotCheck('mutation');
      renderBar();
    });
    mo.observe(document.body, { subtree: true, childList: true, attributes: true, characterData: true });

    realFetch('/api/dashboard?account_id=ACC_DEMO')
      .then((r) => r.json())
      .then((d) => {
        state.tradesBefore = Array.isArray(d.trades) ? d.trades.length : null;
        renderBar();
      })
      .catch(() => {});

    renderBar();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mountBar);
  } else {
    mountBar();
  }
})();
"""


async def r4_test_asgi(scope, receive, send):
    if scope["type"] == "http":
        path = scope.get("path", "")
        if path == "/__r4_gate__.js":
            body = GATE_JS.encode("utf-8")
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"application/javascript; charset=utf-8"),
                    (b"cache-control", b"no-store"),
                ],
            })
            await send({"type": "http.response.body", "body": body})
            return
        if path == "/__r4_test__":
            qs = parse_qs(scope.get("query_string", b"").decode("utf-8"))
            raw_k = (qs.get("kind") or ["ocr"])[0]
            kind = raw_k if raw_k in ("ocr", "calc", "ocr_after_cancel", "calc_after_cancel") else "ocr"
            html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
            inject = f'<script src="/__r4_gate__.js?kind={kind}"></script>\n  <script type="module"'
            assert '<script type="module"' in html
            out_html = html.replace('<script type="module"', inject, 1).encode("utf-8")
            await send({
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"text/html; charset=utf-8"),
                    (b"cache-control", b"no-store"),
                ],
            })
            await send({"type": "http.response.body", "body": out_html})
            return
    await real_app(scope, receive, send)


if __name__ == "__main__":
    uvicorn.run(r4_test_asgi, host="127.0.0.1", port=8766, log_level="warning")
