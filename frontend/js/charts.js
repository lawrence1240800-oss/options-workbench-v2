import { fmtUsd } from './api.js';

let currentCurve = [];
let currentBreakevens = [];

export function renderPayoffChart(canvas, readoutEl, curve, breakevens = []) {
  currentCurve = (curve || []).map((pt) => ({
    spot: Number(pt.spot),
    gross: Number(pt.gross_pnl),
    net: Number(pt.net_pnl),
  }));
  currentBreakevens = (breakevens || []).map(Number);

  drawChart(canvas, null);
  if (readoutEl) {
    readoutEl.textContent = currentCurve.length
      ? '已完成更新 — 拖動或點擊圖表檢視任意股價 S 之盈虧'
      : '此結構無單一到期損益圖（跨期或計算已阻止）';
  }

  if (!canvas._bound) {
    canvas._bound = true;
    canvas.addEventListener('themechange', () => drawChart(canvas, null));
    const handlePointer = (ev) => {
      if (!currentCurve.length) return;
      const rect = canvas.getBoundingClientRect();
      const clientX = ev.touches ? ev.touches[0].clientX : ev.clientX;
      const xRatio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
      const padL = 56, padR = 18;
      const w = canvas.width;
      const plotX = xRatio * w;
      const norm = Math.max(0, Math.min(1, (plotX - padL) / (w - padL - padR)));
      const idx = Math.min(currentCurve.length - 1, Math.max(0, Math.round(norm * (currentCurve.length - 1))));
      const pt = currentCurve[idx];
      drawChart(canvas, idx);
      if (readoutEl && pt) {
        readoutEl.textContent = `到期股價 S = $${pt.spot.toFixed(2)}｜到期毛損益 ${fmtUsd(pt.gross, true)}｜扣費淨損益 ${fmtUsd(pt.net, true)}`;
      }
    };
    canvas.addEventListener('mousemove', handlePointer);
    canvas.addEventListener('click', handlePointer);
    canvas.addEventListener('touchmove', (e) => { e.preventDefault(); handlePointer(e); }, { passive: false });
  }
}

function drawChart(canvas, hoverIdx) {
  const ctx = canvas.getContext('2d');
  const style = getComputedStyle(canvas);
  const color = name => style.getPropertyValue('--' + name).trim();
  const w = canvas.width;
  const h = canvas.height;
  ctx.clearRect(0, 0, w, h);

  ctx.fillStyle = color('surface-2');
  ctx.fillRect(0, 0, w, h);

  if (!currentCurve.length) {
    ctx.fillStyle = color('muted');
    ctx.font = '13px -apple-system, sans-serif';
    ctx.fillText('此結構屬跨期或非標準合約，已阻止套用同到期日損益曲線。', 20, h / 2);
    return;
  }

  const padL = 58, padR = 20, padT = 20, padB = 34;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;

  const minS = Math.min(...currentCurve.map((p) => p.spot));
  const maxS = Math.max(...currentCurve.map((p) => p.spot));
  const ys = currentCurve.flatMap((p) => [p.gross, p.net, 0]);
  let minY = Math.min(...ys);
  let maxY = Math.max(...ys);
  if (maxY === minY) { maxY += 100; minY -= 100; }
  const marginY = (maxY - minY) * 0.12;
  minY -= marginY;
  maxY += marginY;

  const xOf = (s) => padL + ((s - minS) / (maxS - minS || 1)) * plotW;
  const yOf = (y) => padT + ((maxY - y) / (maxY - minY || 1)) * plotH;

  // Grid & Zero Line
  const zeroY = yOf(0);
  ctx.strokeStyle = 'rgba(147,164,195,0.22)';
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(padL, zeroY);
  ctx.lineTo(w - padR, zeroY);
  ctx.stroke();

  // Y labels
  ctx.fillStyle = color('muted');
  ctx.font = '11px ui-monospace, monospace';
  [maxY, 0, minY].forEach((val) => {
    const yy = yOf(val);
    ctx.fillText(fmtUsd(val, val !== 0), 4, yy + 4);
  });

  // X labels
  [minS, (minS + maxS) / 2, maxS].forEach((sVal) => {
    const xx = xOf(sVal);
    ctx.fillText(`$${sVal.toFixed(0)}`, xx - 14, h - 10);
  });

  // Shaded profit/loss areas
  for (let i = 0; i < currentCurve.length - 1; i++) {
    const a = currentCurve[i];
    const b = currentCurve[i + 1];
    ctx.fillStyle = (a.gross + b.gross) / 2 >= 0 ? 'rgba(16, 185, 129, 0.16)' : 'rgba(244, 63, 94, 0.16)';
    ctx.beginPath();
    ctx.moveTo(xOf(a.spot), zeroY);
    ctx.lineTo(xOf(a.spot), yOf(a.gross));
    ctx.lineTo(xOf(b.spot), yOf(b.gross));
    ctx.lineTo(xOf(b.spot), zeroY);
    ctx.closePath();
    ctx.fill();
  }

  // Gross Expiry Line
  ctx.strokeStyle = color('accent');
  ctx.lineWidth = 2.4;
  ctx.beginPath();
  currentCurve.forEach((p, idx) => {
    const x = xOf(p.spot), y = yOf(p.gross);
    if (idx === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.stroke();

  // Net (After Fees) Line dashed
  ctx.save();
  ctx.setLineDash([4, 4]);
  ctx.strokeStyle = color('debit');
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  currentCurve.forEach((p, idx) => {
    const x = xOf(p.spot), y = yOf(p.net);
    if (idx === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.stroke();
  ctx.restore();

  // Breakeven markers
  currentBreakevens.forEach((be) => {
    if (be >= minS && be <= maxS) {
      const bx = xOf(be);
      ctx.fillStyle = color('warning');
      ctx.beginPath();
      ctx.arc(bx, zeroY, 4.5, 0, Math.PI * 2);
      ctx.fill();
      ctx.font = '11px ui-monospace, monospace';
      ctx.fillText(`BE ${be.toFixed(2)}`, Math.min(w - 65, bx - 22), zeroY - 8);
    }
  });

  // Hover vertical guide
  if (hoverIdx !== null && currentCurve[hoverIdx]) {
    const pt = currentCurve[hoverIdx];
    const hx = xOf(pt.spot);
    const hy = yOf(pt.gross);
    ctx.strokeStyle = color('muted');
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(hx, padT);
    ctx.lineTo(hx, h - padB);
    ctx.stroke();

    ctx.fillStyle = color('text');
    ctx.beginPath();
    ctx.arc(hx, hy, 5, 0, Math.PI * 2);
    ctx.fill();
  }
}
