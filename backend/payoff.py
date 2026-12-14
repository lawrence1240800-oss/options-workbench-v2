from __future__ import annotations

import math
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from .money import ZERO, d, d_opt, q2, q4, round_to_tick
from .strategies import recognize_strategy


def _leg_intrinsic_at(leg: Dict[str, Any], spot: Decimal, sets: Decimal) -> Decimal:
    """Compute expiry intrinsic value (signed cashflow at expiration) of a single leg."""
    asset_class = leg.get("asset_class", "OPTION")
    side = leg.get("side", "BUY")
    ratio = d(leg.get("ratio", 1))
    mult = d(leg.get("multiplier", 100 if asset_class == "OPTION" else 1))
    qty = ratio * sets
    sign = Decimal("1") if side == "BUY" else Decimal("-1")

    if asset_class == "STOCK" or leg.get("right") == "STOCK":
        cost_basis = d(leg.get("strike", leg.get("cost_basis", 0)))
        return sign * (spot - cost_basis) * qty * mult

    strike = d(leg.get("strike", 0))
    right = leg.get("right")
    if right == "CALL":
        intrinsic = max(spot - strike, ZERO)
    elif right == "PUT":
        intrinsic = max(strike - spot, ZERO)
    else:
        intrinsic = ZERO
    return sign * intrinsic * qty * mult


def evaluate_expiry_pnl(
    legs: List[Dict[str, Any]],
    spot: Decimal,
    net_option_price: Decimal,
    net_type: str,
    sets: Decimal = Decimal("1"),
    total_fees: Decimal = ZERO,
    option_multiplier: Optional[Decimal] = None,
) -> Dict[str, Decimal]:
    """Independent per-leg expiry P&L calculation at underlying price S."""
    opt_legs = [l for l in legs if l.get("asset_class", "OPTION") == "OPTION"]
    mult = option_multiplier
    if mult is None:
        mult = d(opt_legs[0].get("multiplier", 100)) if opt_legs else Decimal("100")

    # Initial option cashflow (CREDIT = +, DEBIT = -)
    if net_type == "CREDIT":
        initial_opt_cf = abs(d(net_option_price)) * mult * sets
    elif net_type == "DEBIT":
        initial_opt_cf = -abs(d(net_option_price)) * mult * sets
    else:
        initial_opt_cf = ZERO

    expiry_intrinsic = sum((_leg_intrinsic_at(leg, spot, sets) for leg in legs), ZERO)
    gross_pnl = initial_opt_cf + expiry_intrinsic
    net_pnl = gross_pnl - d(total_fees)
    return {
        "spot": q2(spot),
        "initial_option_cashflow": q2(initial_opt_cf),
        "expiry_intrinsic": q2(expiry_intrinsic),
        "gross_pnl": q2(gross_pnl),
        "net_pnl": q2(net_pnl),
    }


def compute_payoff(
    legs: List[Dict[str, Any]],
    net_option_price: Decimal,
    net_type: str,
    sets: Decimal = Decimal("1"),
    total_fees: Decimal = ZERO,
    verified_cash: Optional[Decimal] = None,
    verified_stock_shares: Optional[Decimal] = None,
    far_leg_assumption: Optional[Dict[str, Any]] = None,
    spot_points: Optional[List[Decimal]] = None,
) -> Dict[str, Any]:
    """Full payoff analysis using independent per-leg intrinsic verification,
    piecewise breakevens, unbounded tail detection, and closed-form cross-check.
    """
    recognized = recognize_strategy(
        legs,
        verified_cash=verified_cash,
        verified_stock_shares=verified_stock_shares,
        sets=sets,
    )
    opt_legs = [l for l in legs if l.get("asset_class", "OPTION") == "OPTION"]
    stk_legs = [l for l in legs if l.get("asset_class") == "STOCK" or l.get("right") == "STOCK"]

    # Check multi-expiry (Calendar / Diagonal) -> do NOT apply same-expiry formula!
    expiries = {l.get("expiry") for l in opt_legs if l.get("expiry")}
    if len(expiries) > 1 or recognized.get("is_multi_expiry"):
        mult = d(opt_legs[0].get("multiplier", 100)) if opt_legs else Decimal("100")
        net_cf = (abs(d(net_option_price)) if net_type == "CREDIT" else -abs(d(net_option_price))) * mult * sets
        assumption = far_leg_assumption or {}
        far_est_val = d_opt(assumption.get("far_leg_residual_value"))
        near_assumptions_ready = far_est_val is not None and bool(assumption.get("iv")) and bool(assumption.get("near_expiry"))
        return {
            "recognized": recognized,
            "is_multi_expiry": True,
            "same_expiry_formula_blocked": True,
            "block_reason": "跨期組合（Calendar / Diagonal）不可硬套同到期日損益公式，須獨立管理遠月剩餘價值與波幅假設。",
            "initial_net_cashflow": str(q2(net_cf)),
            "total_fees": str(q2(total_fees)),
            "far_leg_assumption": {
                "far_leg_residual_value": str(q2(far_est_val)) if far_est_val is not None else None,
                "iv": assumption.get("iv"),
                "near_expiry": assumption.get("near_expiry"),
                "complete": near_assumptions_ready,
            },
            "max_gross_profit": None,
            "max_gross_loss": None,
            "max_net_profit": None,
            "max_net_loss": None,
            "breakevens": [],
            "curve": [],
        }

    # Check non-standard contracts -> block standard spread inference
    if any(l.get("is_standard") is False for l in opt_legs):
        return {
            "recognized": recognized,
            "is_multi_expiry": False,
            "same_expiry_formula_blocked": True,
            "block_reason": "包含非標準／調整合約，已阻止以普通價差公式推算損益及可開張數，請以券商合約規格為準。",
            "max_gross_profit": None,
            "max_gross_loss": None,
            "max_net_profit": None,
            "max_net_loss": None,
            "breakevens": [],
            "curve": [],
        }

    strikes = sorted({d(l.get("strike", 0)) for l in legs if l.get("strike") is not None and l.get("strike") != ""})
    if not strikes:
        strikes = [Decimal("100")]

    min_k = min(strikes)
    max_k = max(strikes)
    span = max(max_k - min_k, max_k * Decimal("0.25"), Decimal("20"))
    high_probe = max_k + span * Decimal("3")

    # Kink points for exact piecewise linear evaluation
    kinks: List[Decimal] = [ZERO] + [k for k in strikes if k > ZERO] + [high_probe]

    # Net slope for S > max_k (detects unbounded profit or unbounded loss!)
    upside_slope = ZERO
    for leg in legs:
        ac = leg.get("asset_class", "OPTION")
        sign = Decimal("1") if leg.get("side") == "BUY" else Decimal("-1")
        ratio = d(leg.get("ratio", 1))
        mult = d(leg.get("multiplier", 100 if ac == "OPTION" else 1))
        if ac == "STOCK" or leg.get("right") == "STOCK":
            upside_slope += sign * ratio * mult * sets
        elif leg.get("right") == "CALL":
            upside_slope += sign * ratio * mult * sets

    has_unbounded_profit = upside_slope > ZERO
    has_unbounded_loss = upside_slope < ZERO

    # Evaluate at all kink points
    kink_evals = [
        evaluate_expiry_pnl(legs, s, net_option_price, net_type, sets, total_fees)
        for s in kinks
    ]

    # Find exact piecewise breakevens (gross P&L == 0)
    breakevens_gross: List[Decimal] = []
    breakevens_net: List[Decimal] = []
    for i in range(len(kink_evals) - 1):
        p1, p2 = kink_evals[i], kink_evals[i + 1]
        s1, s2 = p1["spot"], p2["spot"]
        for key, out_list in (("gross_pnl", breakevens_gross), ("net_pnl", breakevens_net)):
            y1, y2 = p1[key], p2[key]
            if y1 == ZERO and s1 not in out_list:
                out_list.append(q2(s1))
            elif (y1 < ZERO < y2) or (y1 > ZERO > y2):
                be = s1 + (ZERO - y1) * (s2 - s1) / (y2 - y1)
                be_q = q2(be)
                if be_q not in out_list:
                    out_list.append(be_q)
    # Check last segment beyond high_probe if slope crosses zero to the right
    last = kink_evals[-1]
    if upside_slope != ZERO:
        for key, out_list in (("gross_pnl", breakevens_gross), ("net_pnl", breakevens_net)):
            y_last = last[key]
            if (y_last < ZERO and upside_slope > ZERO) or (y_last > ZERO and upside_slope < ZERO):
                be = last["spot"] + (ZERO - y_last) / upside_slope
                be_q = q2(be)
                if be_q > last["spot"] and be_q not in out_list:
                    out_list.append(be_q)

    # Max profit / max loss across finite kinks (excluding artificial high_probe if unbounded)
    finite_evals = kink_evals[:-1] if (has_unbounded_profit or has_unbounded_loss) else kink_evals
    # Still include one point slightly above max_k when bounded on upside (slope == 0)
    if upside_slope == ZERO:
        finite_evals = kink_evals

    max_gross_profit = None if has_unbounded_profit else max(e["gross_pnl"] for e in finite_evals)
    min_gross_pnl = None if has_unbounded_loss else min(e["gross_pnl"] for e in finite_evals)
    max_gross_loss = None if min_gross_pnl is None else max(ZERO, -min_gross_pnl)

    max_net_profit = None if has_unbounded_profit else max(e["net_pnl"] for e in finite_evals)
    min_net_pnl = None if has_unbounded_loss else min(e["net_pnl"] for e in finite_evals)
    max_net_loss = None if min_net_pnl is None else max(ZERO, -min_net_pnl)

    # Closed-form verification for standard credit/debit vertical spreads & Iron Condor
    formula_check: Dict[str, Any] = {}
    code = recognized.get("strategy_code")
    mult = d(opt_legs[0].get("multiplier", 100)) if opt_legs else Decimal("100")
    N = mult * sets
    if code in ("S03", "S04", "S08", "S09") and len(opt_legs) == 2:
        W = abs(d(opt_legs[0]["strike"]) - d(opt_legs[1]["strike"]))
        if code in ("S04", "S09"):
            C = abs(d(net_option_price)) if net_type == "CREDIT" else -abs(d(net_option_price))
            formula_check = {
                "type": "CREDIT_SPREAD",
                "width": str(W),
                "N": str(N),
                "formula_max_gross_profit": str(q2(C * N)),
                "formula_max_gross_loss": str(q2((W - C) * N)),
                "matches_intrinsic_engine": (
                    max_gross_profit == q2(C * N) and max_gross_loss == q2((W - C) * N)
                ),
            }
        else:
            D = abs(d(net_option_price)) if net_type == "DEBIT" else -abs(d(net_option_price))
            formula_check = {
                "type": "DEBIT_SPREAD",
                "width": str(W),
                "N": str(N),
                "formula_max_gross_profit": str(q2((W - D) * N)),
                "formula_max_gross_loss": str(q2(D * N)),
                "matches_intrinsic_engine": (
                    max_gross_profit == q2((W - D) * N) and max_gross_loss == q2(D * N)
                ),
            }
    elif code == "S10" and len(opt_legs) == 4:
        puts = sorted([d(l["strike"]) for l in opt_legs if l["right"] == "PUT"])
        calls = sorted([d(l["strike"]) for l in opt_legs if l["right"] == "CALL"])
        put_w = puts[1] - puts[0]
        call_w = calls[1] - calls[0]
        max_w = max(put_w, call_w)
        C = abs(d(net_option_price))
        formula_check = {
            "type": "IRON_CONDOR",
            "put_width": str(put_w),
            "call_width": str(call_w),
            "wider_wing": str(max_w),
            "N": str(N),
            "formula_max_gross_profit": str(q2(C * N)),
            "formula_max_gross_loss": str(q2((max_w - C) * N)),
            "matches_intrinsic_engine": (
                max_gross_profit == q2(C * N) and max_gross_loss == q2((max_w - C) * N)
            ),
        }

    # Build smooth interactive curve around strikes
    low_s = max(ZERO, min_k - span)
    high_s = max_k + span
    if spot_points:
        grid = sorted({q2(s) for s in spot_points})
    else:
        steps = 40
        step_sz = (high_s - low_s) / Decimal(steps) if high_s > low_s else Decimal("1")
        grid_set = {q2(low_s + step_sz * Decimal(i)) for i in range(steps + 1)}
        for k in strikes:
            grid_set.add(q2(k))
        for be in breakevens_gross:
            if low_s <= be <= high_s:
                grid_set.add(be)
        grid = sorted(grid_set)

    curve = [
        {
            "spot": str(ev["spot"]),
            "gross_pnl": str(ev["gross_pnl"]),
            "net_pnl": str(ev["net_pnl"]),
        }
        for ev in (evaluate_expiry_pnl(legs, s, net_option_price, net_type, sets, total_fees) for s in grid)
    ]

    # Scenario check for S12 Protective Put & S13 Collar (drop below put, middle range, rally above call/strike)
    scenarios: List[Dict[str, Any]] = []
    if code in ("S12", "S13"):
        s_low = max(ZERO, min_k - Decimal("10"))
        s_mid = q2((min_k + max_k) / Decimal("2")) if max_k > min_k else min_k
        s_high = max_k + Decimal("15")
        for label, s_val in (("跌穿保護價", s_low), ("區間內", s_mid), ("升穿上方", s_high)):
            ev = evaluate_expiry_pnl(legs, s_val, net_option_price, net_type, sets, total_fees)
            scenarios.append({"label": label, "spot": str(ev["spot"]), "gross_pnl": str(ev["gross_pnl"]), "net_pnl": str(ev["net_pnl"])})

    return {
        "recognized": recognized,
        "is_multi_expiry": False,
        "same_expiry_formula_blocked": False,
        "has_unbounded_profit": has_unbounded_profit,
        "has_unbounded_loss": has_unbounded_loss,
        "max_gross_profit": str(q2(max_gross_profit)) if max_gross_profit is not None else None,
        "max_gross_loss": str(q2(max_gross_loss)) if max_gross_loss is not None else None,
        "max_net_profit": str(q2(max_net_profit)) if max_net_profit is not None else None,
        "max_net_loss": str(q2(max_net_loss)) if max_net_loss is not None else None,
        "breakevens_gross": [str(b) for b in sorted(breakevens_gross)],
        "breakevens_net": [str(b) for b in sorted(breakevens_net)],
        "formula_check": formula_check,
        "scenarios": scenarios,
        "curve": curve,
        "notes": [
            "理論最大虧損不等於券商保證金，亦不涵蓋提前指派後之裸露風險。",
        ],
    }


def compute_take_profit(
    legs: List[Dict[str, Any]],
    net_type: str,
    entry_price: Decimal,
    sets: Decimal = Decimal("1"),
    multiplier: Decimal = Decimal("100"),
    target_pcts: Optional[List[Decimal]] = None,
    total_roundtrip_fees: Decimal = ZERO,
    include_fees_in_target: bool = False,
    tick_size: Optional[Decimal] = Decimal("0.01"),
    width: Optional[Decimal] = None,
    target_net_profit_dollars: Optional[Decimal] = None,
) -> Dict[str, Any]:
    """Compute take-profit limit prices for Credit / Debit spreads & standard strategies.
    - Credit: buyback cap = C*(1-p) [- F/N if include_fees], floored to tick_size.
    - Debit: sell floor = D + p*(W-D) [+ F/N if include_fees], ceiled to tick_size.
    - Also supports explicit target_net_profit_dollars (e.g. T06: $120 net profit on 2 sets with $4 fees -> 0.38).
    """
    N = d(multiplier) * d(sets)
    if N <= ZERO:
        raise ValueError("Multiplier * sets must be positive")
    F = d(total_roundtrip_fees)
    targets = target_pcts if target_pcts is not None else [Decimal("0.50"), Decimal("0.60"), Decimal("0.70")]

    # Derive width from legs if not explicitly supplied
    opt_legs = [l for l in legs if l.get("asset_class", "OPTION") == "OPTION"]
    if width is None and len(opt_legs) == 2 and opt_legs[0].get("right") == opt_legs[1].get("right"):
        width = abs(d(opt_legs[0]["strike"]) - d(opt_legs[1]["strike"]))

    # Closing leg instructions (NEVER open reverse spread: STO->BTC, BTO->STC)
    closing_legs = []
    for leg in opt_legs:
        orig_side = leg.get("side")
        close_action = "BTC" if orig_side == "SELL" else "STC"
        closing_legs.append(
            {
                "right": leg.get("right"),
                "strike": str(leg.get("strike")),
                "expiry": leg.get("expiry"),
                "ratio": str(leg.get("ratio", 1)),
                "close_action": close_action,
                "label": f"{close_action} {leg.get('strike')}{leg.get('right', '')[:1]}",
            }
        )

    rows: List[Dict[str, Any]] = []
    # Check unbounded profit on debit single-leg (e.g. Long Call)
    if net_type == "DEBIT" and (width is None or width <= ZERO):
        return {
            "net_type": net_type,
            "closing_action": "STC（賣出平倉）",
            "closing_legs": closing_legs,
            "tick_size": str(tick_size) if tick_size else None,
            "unbounded_or_no_width": True,
            "message": "此結構沒有固定最大毛利（或未提供價差闊度），無法以最大毛利百分比推算止盈價；請改以自訂目標金額或回報倍數計算。",
            "targets": [],
            "disclaimer": "限價單不保證成交。",
        }

    if tick_size is None or tick_size <= ZERO:
        tick_missing = True
    else:
        tick_missing = False

    if net_type == "CREDIT":
        C = abs(d(entry_price))
        max_gross = C * N
        for p in targets:
            raw_limit = C * (Decimal("1") - d(p))
            if include_fees_in_target:
                raw_limit = raw_limit - (F / N)
            reachable = raw_limit >= ZERO
            if tick_missing:
                limit_price = None
                rounded_note = "缺少核實價位單位，僅列未取整參考值"
            elif not reachable:
                limit_price = None
                rounded_note = "不可達（含費後買返上限低於 0）"
            else:
                limit_price = round_to_tick(raw_limit, tick_size, "FLOOR")
                rounded_note = f"按價位 {tick_size} 向下取整"
            total_cf = -(limit_price * N) if limit_price is not None else None
            est_net_pnl = ((C - limit_price) * N - F) if limit_price is not None else None
            rows.append(
                {
                    "target_pct": str(q2(d(p) * Decimal("100"))),
                    "target_gross_profit": str(q2(max_gross * d(p))),
                    "raw_limit_per_share": str(q4(raw_limit)),
                    "limit_price_per_share": str(limit_price) if limit_price is not None else None,
                    "total_close_cashflow": str(q2(total_cf)) if total_cf is not None else None,
                    "est_net_pnl_at_limit": str(q2(est_net_pnl)) if est_net_pnl is not None else None,
                    "reachable": reachable,
                    "rounding_note": rounded_note,
                }
            )
        custom_dollar_row = None
        if target_net_profit_dollars is not None:
            # Want (C - limit) * N - F >= target_net_profit_dollars => limit <= C - (target + F) / N
            raw_lim = C - (d(target_net_profit_dollars) + F) / N
            reachable = raw_lim >= ZERO
            lim = round_to_tick(raw_lim, tick_size, "FLOOR") if (reachable and not tick_missing) else None
            custom_dollar_row = {
                "target_net_profit": str(q2(target_net_profit_dollars)),
                "raw_limit_per_share": str(q4(raw_lim)),
                "limit_price_per_share": str(lim) if lim is not None else None,
                "total_close_cashflow": str(q2(-(lim * N))) if lim is not None else None,
                "reachable": reachable,
            }
        return {
            "net_type": "CREDIT",
            "closing_action": "買返平倉（Net Debit）",
            "closing_legs": closing_legs,
            "tick_size": str(tick_size) if tick_size else None,
            "unbounded_or_no_width": False,
            "targets": rows,
            "custom_net_profit_target": custom_dollar_row,
            "disclaimer": "限價單不保證成交；平倉先對現有倉位，不會新開反方向倉。",
        }
    else:
        D = abs(d(entry_price))
        W = d(width)
        max_gross = (W - D) * N
        for p in targets:
            raw_limit = D + d(p) * (W - D)
            if include_fees_in_target:
                raw_limit = raw_limit + (F / N)
            reachable = raw_limit <= W
            if tick_missing:
                limit_price = None
                rounded_note = "缺少核實價位單位，僅列未取整參考值"
            elif not reachable:
                limit_price = None
                rounded_note = f"不可達（含費後賣出下限高於價差闊度 {W}）"
            else:
                limit_price = round_to_tick(raw_limit, tick_size, "CEIL")
                rounded_note = f"按價位 {tick_size} 向上取整"
            total_cf = (limit_price * N) if limit_price is not None else None
            est_net_pnl = ((limit_price - D) * N - F) if limit_price is not None else None
            rows.append(
                {
                    "target_pct": str(q2(d(p) * Decimal("100"))),
                    "target_gross_profit": str(q2(max_gross * d(p))),
                    "raw_limit_per_share": str(q4(raw_limit)),
                    "limit_price_per_share": str(limit_price) if limit_price is not None else None,
                    "total_close_cashflow": str(q2(total_cf)) if total_cf is not None else None,
                    "est_net_pnl_at_limit": str(q2(est_net_pnl)) if est_net_pnl is not None else None,
                    "reachable": reachable,
                    "rounding_note": rounded_note,
                }
            )
        custom_dollar_row = None
        if target_net_profit_dollars is not None:
            raw_lim = D + (d(target_net_profit_dollars) + F) / N
            reachable = raw_lim <= W
            lim = round_to_tick(raw_lim, tick_size, "CEIL") if (reachable and not tick_missing) else None
            custom_dollar_row = {
                "target_net_profit": str(q2(target_net_profit_dollars)),
                "raw_limit_per_share": str(q4(raw_lim)),
                "limit_price_per_share": str(lim) if lim is not None else None,
                "total_close_cashflow": str(q2(lim * N)) if lim is not None else None,
                "reachable": reachable,
            }
        return {
            "net_type": "DEBIT",
            "closing_action": "賣出平倉（Net Credit）",
            "closing_legs": closing_legs,
            "tick_size": str(tick_size) if tick_size else None,
            "unbounded_or_no_width": False,
            "targets": rows,
            "custom_net_profit_target": custom_dollar_row,
            "disclaimer": "限價單不保證成交；平倉先對現有倉位，不會新開反方向倉。",
        }


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def compute_greeks(
    right: str,
    spot: Optional[float],
    strike: Optional[float],
    dte: Optional[float],
    iv: Optional[float],
    rate: Optional[float] = 0.045,
    side: str = "BUY",
) -> Dict[str, Any]:
    """Compute Black-Scholes Greeks ONLY when all required inputs exist.
    Never guesses missing inputs; never equates |Delta| with guaranteed win rate.
    """
    if spot is None or strike is None or dte is None or iv is None or spot <= 0 or strike <= 0 or dte <= 0 or iv <= 0:
        return {
            "available": False,
            "reason": "缺少完整模型輸入（需齊備正股價、行使價、DTE、IV），系統不作猜測。",
            "delta": None,
            "abs_delta": None,
            "gamma": None,
            "theta_daily": None,
            "vega_1pct": None,
            "rho_1pct": None,
        }
    T = float(dte) / 365.0
    S = float(spot)
    K = float(strike)
    sigma = float(iv)
    r = float(rate or 0.0)
    sqrt_t = math.sqrt(T)
    d1 = (math.log(S / K) + (r + 0.5 * sigma * sigma) * T) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    sign = 1.0 if side.upper() == "BUY" else -1.0

    if right.upper() == "CALL":
        raw_delta = _norm_cdf(d1)
        raw_theta = (-(S * _norm_pdf(d1) * sigma) / (2 * sqrt_t) - r * K * math.exp(-r * T) * _norm_cdf(d2)) / 365.0
        raw_rho = (K * T * math.exp(-r * T) * _norm_cdf(d2)) / 100.0
    else:
        raw_delta = _norm_cdf(d1) - 1.0
        raw_theta = (-(S * _norm_pdf(d1) * sigma) / (2 * sqrt_t) + r * K * math.exp(-r * T) * _norm_cdf(-d2)) / 365.0
        raw_rho = (-K * T * math.exp(-r * T) * _norm_cdf(-d2)) / 100.0

    raw_gamma = _norm_pdf(d1) / (S * sigma * sqrt_t)
    raw_vega = (S * _norm_pdf(d1) * sqrt_t) / 100.0

    return {
        "available": True,
        "note": "Black-Scholes 理論估算；Delta 保留持倉方向，條件參考以絕對值顯示，不可將 Delta 當作保證勝率。",
        "delta": round(sign * raw_delta, 4),
        "abs_delta": round(abs(raw_delta), 4),
        "gamma": round(sign * raw_gamma, 5),
        "theta_daily": round(sign * raw_theta, 4),
        "vega_1pct": round(sign * raw_vega, 4),
        "rho_1pct": round(sign * raw_rho, 4),
    }
