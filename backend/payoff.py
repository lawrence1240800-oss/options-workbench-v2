from __future__ import annotations

import math
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from .money import ZERO, current_ny_date, d, d_opt, q2, q4, round_to_tick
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
    nt = (net_type or "").upper()
    if nt == "CREDIT":
        initial_opt_cf = abs(d(net_option_price)) * mult * sets
    elif nt == "DEBIT":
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


def _blocked_payoff_response(
    recognized: Dict[str, Any],
    block_reason: str,
    *,
    is_multi_expiry: bool = False,
    direction_cashflow_conflict: bool = False,
    expired_contract_blocked: bool = False,
    physical_delivery_conflict: bool = False,
    is_0dte: bool = False,
    expiry_alerts: Optional[List[str]] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    res: Dict[str, Any] = {
        "recognized": recognized,
        "is_multi_expiry": is_multi_expiry,
        "same_expiry_formula_blocked": True,
        "calculation_blocked": True,
        "direction_cashflow_conflict": direction_cashflow_conflict,
        "expired_contract_blocked": expired_contract_blocked,
        "physical_delivery_conflict": physical_delivery_conflict,
        "stock_cost_missing_no_guess": False,
        "is_0dte": is_0dte,
        "expiry_alerts": expiry_alerts or [],
        "block_reason": block_reason,
        "has_unbounded_profit": False,
        "has_unbounded_loss": False,
        "max_gross_profit": None,
        "max_gross_loss": None,
        "max_net_profit": None,
        "max_net_loss": None,
        "breakevens_gross": [],
        "breakevens_net": [],
        "breakevens": [],
        "formula_check": {},
        "scenarios": [],
        "mc_breakdown": None,
        "actual_risk_summary": {
            "has_actual_shortfall": False,
            "verification_status": "BLOCKED",
            "shortfall_shares": None,
            "verified_shares": None,
            "actual_upside_unbounded": False,
            "headline": block_reason,
            "actual_max_loss_label": None,
        },
        "simulated_full_stock_assumption": None,
        "curve": [],
        "fee_exceeds_max_profit": False,
        "notes": [block_reason],
    }
    if extra:
        res.update(extra)
    return res


def _build_mc_breakdown(
    stk_legs: List[Dict[str, Any]],
    opt_legs: List[Dict[str, Any]],
    recognized: Dict[str, Any],
    price_d: Decimal,
    sets_d: Decimal,
    verified_cash: Optional[Decimal],
    reserve_shares_floor: Optional[Decimal],
) -> Optional[Dict[str, Any]]:
    if not stk_legs:
        return None
    cov = recognized.get("coverage") or {}
    sim_shares = d(cov.get("sim_combo_stock_shares", "0"), ZERO)
    call_needed = d(cov.get("short_call_shares_needed", "0"), ZERO)
    put_cash = d(cov.get("short_put_assignment_cash", "0"), ZERO)
    put_shares = d(cov.get("short_put_shares_if_assigned", "0"), ZERO)
    stk_cost = d(stk_legs[0].get("strike", stk_legs[0].get("cost_basis", 0)), ZERO)
    opt_mult = d(opt_legs[0].get("multiplier", 100), Decimal("100")) if opt_legs else Decimal("100")

    short_call_cts = sum((d(l.get("ratio", 1), ZERO) * sets_d) for l in opt_legs if l.get("right") == "CALL" and l.get("side") == "SELL")
    short_put_cts = sum((d(l.get("ratio", 1), ZERO) * sets_d) for l in opt_legs if l.get("right") == "PUT" and l.get("side") == "SELL")

    shares_after_call = max(ZERO, sim_shares - call_needed)
    shares_after_put_only = sim_shares + put_shares
    if put_cash == ZERO:
        cash_shortfall = ZERO
        cash_sufficient = True
    elif verified_cash is not None:
        cash_shortfall = max(ZERO, put_cash - verified_cash)
        cash_sufficient = verified_cash >= put_cash
    else:
        cash_shortfall = None
        cash_sufficient = False

    return {
        "total_stock_shares": str(sim_shares),
        "stock_cost_per_share": str(q2(stk_cost)),
        "stock_total_cost": str(q2(sim_shares * stk_cost)),
        "short_call_contracts": str(short_call_cts),
        "call_covered_shares": str(min(sim_shares, call_needed)),
        "free_stock_shares": str(shares_after_call),
        "shares_if_call_assigned": str(shares_after_call),
        "reserve_shares_floor": str(reserve_shares_floor) if reserve_shares_floor is not None else None,
        "breaches_reserve_floor": bool(reserve_shares_floor is not None and shares_after_call < reserve_shares_floor),
        "short_put_contracts": str(short_put_cts),
        "short_put_shares_if_assigned": str(put_shares),
        "short_put_assignment_cash": str(q2(put_cash)),
        "verified_cash": str(q2(verified_cash)) if verified_cash is not None else None,
        "cash_shortfall": str(q2(cash_shortfall)) if cash_shortfall is not None else None,
        "cash_sufficient": cash_sufficient,
        "shares_if_put_assigned_only": str(shares_after_put_only),
        "option_premium_total": str(q2(abs(price_d) * opt_mult * sets_d)),
        "textbook_reference_note": "教材參考（非強制條件）：賣 Call 可參考成本加 $3–5、約 10–25 日、不主動 Roll；仍須獨立留意提前指派風險，且不可用未來可能接到的 Put 股份覆蓋今日 Short Call。",
        "pnl_separation_note": "期權權利金不等於整體組合利潤；期權金、正股持股損益與整體組合損益已分開列示。",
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
    allow_expired: bool = True,
    evaluation_date_ny: Optional[str] = None,
    settlement_session: Optional[str] = None,
    intended_strategy: Optional[str] = None,
    already_pledged_shares: Optional[Decimal] = None,
    reserve_shares_floor: Optional[Decimal] = None,
) -> Dict[str, Any]:
    """Single Unified Financial Calculation Core (V2.2).
    Uses independent per-leg intrinsic verification, piecewise breakevens, unbounded tail detection,
    closed-form cross-check, direction/cashflow contradiction blocking, XSP cash-settled physical conflict
    blocking, stock coverage separation, and NY expiry/0DTE guards.
    """
    nt = (net_type or "").upper()
    sets_d = d(sets)
    price_d = d(net_option_price)
    fees_d = d(total_fees)

    recognized = recognize_strategy(
        legs,
        verified_cash=verified_cash,
        verified_stock_shares=verified_stock_shares,
        sets=max(sets_d, Decimal("1")),
        settlement_session=settlement_session,
        intended_strategy=intended_strategy,
        already_pledged_shares=already_pledged_shares,
        reserve_shares_floor=reserve_shares_floor,
    )
    opt_legs = [l for l in legs if l.get("asset_class", "OPTION") == "OPTION"]
    stk_legs = [l for l in legs if l.get("asset_class") == "STOCK" or l.get("right") == "STOCK"]

    # 0. P0 XSP / Cash-Settled Index Physical-Delivery Conflict HARD STOP (A06)
    if recognized.get("physical_delivery_conflict"):
        sym = (recognized.get("contract_spec") or {}).get("symbol") or "XSP"
        return _blocked_payoff_response(
            recognized,
            f"禁止實物交收流程：{sym} 屬歐式現金結算指數期權（無實體股票、無提前指派、不會接收或交付 100 股），不可配搭 Covered Call、正股腿、接股型 Wheel 或麥記全餐。請改用股票／ETF 標的（例如 NVDA），系統不會靜默修改標的。",
            physical_delivery_conflict=True,
        )

    # 1. Basic numeric sanity guards (sets, multiplier, strikes, ratios, fees, negative price)
    if sets_d <= ZERO:
        return _blocked_payoff_response(recognized, "合約組數（Sets）必須大於 0，已停止正常計算，請核對輸入。")
    if fees_d < ZERO:
        return _blocked_payoff_response(recognized, "手續費不可為負數，已停止正常計算，請核對輸入。")
    if price_d < ZERO:
        return _blocked_payoff_response(recognized, "期權淨報價不可為負數，已停止正常計算，請核對買賣方向與收付口徑。")
    for leg in opt_legs:
        if d(leg.get("multiplier", 100), ZERO) <= ZERO:
            return _blocked_payoff_response(recognized, "合約乘數（Multiplier）無效（須大於 0），已停止正常計算，請核對合約規格。")
        if d(leg.get("strike", 0), ZERO) <= ZERO:
            return _blocked_payoff_response(recognized, "期權行使價（Strike）必須大於 0，已停止正常計算，請核對行使價。")
        if d(leg.get("ratio", 1), ZERO) <= ZERO:
            return _blocked_payoff_response(recognized, "合約比例（Ratio）必須大於 0，已停止正常計算，請核對腿數比例。")

    # 2. Expiry & 0DTE checks using America/New_York trading date
    today_ny = evaluation_date_ny or current_ny_date()
    expiry_alerts: List[str] = []
    is_0dte = False
    expired_dates: List[str] = []
    for leg in opt_legs:
        exp = (leg.get("expiry") or "").strip()
        if not exp:
            continue
        if exp < today_ny:
            expired_dates.append(exp)
        elif exp == today_ny:
            is_0dte = True

    if expired_dates and not allow_expired:
        uniq_exp = ", ".join(sorted(set(expired_dates)))
        return _blocked_payoff_response(
            recognized,
            f"已阻止計算：偵測到已過期合約（到期日 {uniq_exp} 早於紐約交易日 {today_ny}）。新倉不可使用已過期合約；如作歷史覆盤請切換至「歷史交易／覆盤模式」。",
            expired_contract_blocked=True,
            expiry_alerts=[f"已過期合約：{uniq_exp} < 紐約日期 {today_ny}"],
        )
    if expired_dates and allow_expired:
        expiry_alerts.append(f"歷史／覆盤模式：包含過去到期日（{', '.join(sorted(set(expired_dates)))}），僅供覆盤參考，不可直接當作新倉落單。")

    if is_0dte:
        sess = recognized.get("settlement_session", "UNKNOWN")
        if sess == "AM":
            expiry_alerts.append(
                f"0DTE（AM 結算警告）：到期日即紐約今日（{today_ny}）。AM 結算期權通常於到期前一日收市已停止交易，並以今日開市結算價定價，請人工核對券商最後交易時間！"
            )
        elif sess == "PM":
            expiry_alerts.append(
                f"0DTE（PM 結算警告）：到期日即紐約今日（{today_ny}）。Gamma 與夾腿風險極高；請核對券商截單時間（美股／ETF 與 XSP／SPXW 停止交易時間未必相同）。"
            )
        else:
            expiry_alerts.append(
                f"0DTE（結算時間未確認 — 必須人工核對）：到期日即紐約今日（{today_ny}），未能確認屬 AM 還是 PM 結算，切勿假設所有期權在同一時間停止交易！"
            )
    elif opt_legs and recognized.get("settlement_session") == "UNKNOWN":
        expiry_alerts.append("未能自動確認 AM / PM 結算時段，請人工核對券商合約規格與最後交易時間。")

    # 3. BUG 01: Direction vs Credit / Debit contradiction HARD STOP
    expected_cf = recognized.get("cashflow_hint", "UNKNOWN")
    if expected_cf in ("CREDIT", "DEBIT") and nt in ("CREDIT", "DEBIT") and nt != expected_cf:
        actual_en = recognized.get("strategy_name_en") or recognized.get("strategy_name")
        exp_phrase = "正常開倉需要支付權利金 Net Debit" if expected_cf == "DEBIT" else "正常開倉應收取權利金 Net Credit"
        return _blocked_payoff_response(
            recognized,
            f"方向與收付矛盾：目前輸入的組合是 {actual_en}，{exp_phrase}，與你選擇的 Net {nt.title()} 衝突。已停止輸出最大盈利、最大虧損、Breakeven、止賺價及盈虧圖，請核對買賣方向及行使價。",
            direction_cashflow_conflict=True,
            is_0dte=is_0dte,
            expiry_alerts=expiry_alerts,
        )

    # 4. Equal-strike vertical spread guard (same right, opposite sides, same expiry, k1 == k2)
    if len(opt_legs) == 2 and len(stk_legs) == 0:
        l1, l2 = opt_legs[0], opt_legs[1]
        if (
            l1.get("right") == l2.get("right")
            and l1.get("side") != l2.get("side")
            and (l1.get("expiry") or "") == (l2.get("expiry") or "")
            and d(l1.get("strike", 0)) == d(l2.get("strike", 0))
        ):
            return _blocked_payoff_response(
                recognized,
                "兩腿行使價相同（價差闊度 W = 0），無法構成標準垂直價差，已停止正常計算，請核對行使價。",
                is_0dte=is_0dte,
                expiry_alerts=expiry_alerts,
            )

    # 5. Zero net premium guard (except zero-cost Collar S13)
    code = recognized.get("strategy_code")
    if price_d == ZERO and code != "S13":
        return _blocked_payoff_response(
            recognized,
            "淨權利金（Net Premium）必須大於 0，已停止正常計算，請核對每股報價（特殊零成本成交請另作獨立核對）。",
            is_0dte=is_0dte,
            expiry_alerts=expiry_alerts,
        )

    # 6. Standard Vertical Spread & Iron Condor / Iron Butterfly premium >= width guard
    if code in ("S03", "S04", "S08", "S09") and len(opt_legs) == 2:
        W = abs(d(opt_legs[0]["strike"]) - d(opt_legs[1]["strike"]))
        if W <= ZERO:
            return _blocked_payoff_response(recognized, "價差闊度無效（W ≤ 0），已停止正常計算。", is_0dte=is_0dte, expiry_alerts=expiry_alerts)
        if price_d >= W:
            return _blocked_payoff_response(
                recognized,
                f"標準垂直價差淨權利金（${price_d}）大於或等於價差闊度（${W}），已停止正常計算。請核對是否誤把總金額當作每股價，或核對行使價（特殊套利成交請獨立核對）。",
                is_0dte=is_0dte,
                expiry_alerts=expiry_alerts,
            )
    elif code in ("S10", "IRON_BUTTERFLY") and len(opt_legs) == 4:
        puts = sorted([d(l["strike"]) for l in opt_legs if l["right"] == "PUT"])
        calls = sorted([d(l["strike"]) for l in opt_legs if l["right"] == "CALL"])
        wider_w = max(puts[1] - puts[0], calls[1] - calls[0])
        if wider_w <= ZERO or price_d >= wider_w:
            return _blocked_payoff_response(
                recognized,
                f"組合淨權利金（${price_d}）大於或等於較闊翼闊度（${wider_w}），已停止正常計算，請核對報價及行使價。",
                is_0dte=is_0dte,
                expiry_alerts=expiry_alerts,
            )

    # 7. Check multi-expiry (Calendar / Diagonal / Multi-expiry McMeal) -> do NOT apply same-expiry formula!
    mc_breakdown = _build_mc_breakdown(stk_legs, opt_legs, recognized, price_d, sets_d, verified_cash, reserve_shares_floor)
    expiries = {l.get("expiry") for l in opt_legs if l.get("expiry")}
    if len(expiries) > 1 or recognized.get("is_multi_expiry"):
        mult = d(opt_legs[0].get("multiplier", 100)) if opt_legs else Decimal("100")
        net_cf = (abs(price_d) if nt == "CREDIT" else -abs(price_d)) * mult * sets_d
        assumption = far_leg_assumption or {}
        far_est_val = d_opt(assumption.get("far_leg_residual_value"))
        near_assumptions_ready = far_est_val is not None and bool(assumption.get("iv")) and bool(assumption.get("near_expiry"))
        return {
            "recognized": recognized,
            "is_multi_expiry": True,
            "same_expiry_formula_blocked": True,
            "calculation_blocked": False,
            "direction_cashflow_conflict": False,
            "expired_contract_blocked": False,
            "physical_delivery_conflict": False,
            "stock_cost_missing_no_guess": False,
            "is_0dte": is_0dte,
            "expiry_alerts": expiry_alerts,
            "block_reason": "不同到期日組合（跨期 Calendar / Diagonal 或 Call 與 Put 不同到期）不可硬套單一到期損益圖，請分腿檢視。",
            "initial_net_cashflow": str(q2(net_cf)),
            "total_fees": str(q2(fees_d)),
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
            "breakevens_gross": [],
            "breakevens_net": [],
            "breakevens": [],
            "mc_breakdown": mc_breakdown,
            "curve": [],
            "fee_exceeds_max_profit": False,
        }

    # 8. Check non-standard / adjusted contracts -> block standard spread inference & require manual deliverable verification
    if any(l.get("is_standard") is False for l in opt_legs):
        return _blocked_payoff_response(
            recognized,
            "包含非標準／調整合約（可能含現金成分或非 100 股交付），已阻止以普通公式推算覆蓋及損益，請按交易所調整條款人工核實。",
            is_0dte=is_0dte,
            expiry_alerts=expiry_alerts,
        )

    # 8b. Verified shares ONLY (no stock leg with cost basis) on Covered Call -> NEVER guess stock+option P&L!
    if len(stk_legs) == 0 and code == "L7_COVERED_CALL":
        opt_mult = d(opt_legs[0].get("multiplier", 100)) if opt_legs else Decimal("100")
        opt_prem = q2(abs(price_d) * opt_mult * sets_d)
        return {
            "recognized": recognized,
            "is_multi_expiry": False,
            "same_expiry_formula_blocked": True,
            "calculation_blocked": False,
            "direction_cashflow_conflict": False,
            "expired_contract_blocked": False,
            "physical_delivery_conflict": False,
            "stock_cost_missing_no_guess": True,
            "block_reason": f"僅填寫戶口已核實可交股數，未提供正股每股成本，系統不得猜測整體持股盈虧（本次 Short Call 期權金為 ${opt_prem}，不等於整體組合利潤）。如需計算整體備兌損益，請加入正股腿並填入每股成本。",
            "is_0dte": is_0dte,
            "expiry_alerts": expiry_alerts,
            "has_unbounded_profit": False,
            "has_unbounded_loss": False,
            "max_gross_profit": None,
            "max_gross_loss": None,
            "max_net_profit": None,
            "max_net_loss": None,
            "option_premium_only": str(opt_prem),
            "breakevens_gross": [],
            "breakevens_net": [],
            "formula_check": {},
            "scenarios": [],
            "mc_breakdown": None,
            "curve": [],
            "fee_exceeds_max_profit": False,
            "notes": ["未提供正股每股成本，系統不猜測整體持股損益。"],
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
            upside_slope += sign * ratio * mult * sets_d
        elif leg.get("right") == "CALL":
            upside_slope += sign * ratio * mult * sets_d

    has_unbounded_profit = upside_slope > ZERO
    has_unbounded_loss = upside_slope < ZERO

    # Evaluate at all kink points
    kink_evals = [
        evaluate_expiry_pnl(legs, s, price_d, nt, sets_d, fees_d)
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
    if upside_slope == ZERO:
        finite_evals = kink_evals

    max_gross_profit = None if has_unbounded_profit else max(e["gross_pnl"] for e in finite_evals)
    min_gross_pnl = None if has_unbounded_loss else min(e["gross_pnl"] for e in finite_evals)
    max_gross_loss = None if min_gross_pnl is None else max(ZERO, -min_gross_pnl)

    max_net_profit = None if has_unbounded_profit else max(e["net_pnl"] for e in finite_evals)
    min_net_pnl = None if has_unbounded_loss else min(e["net_pnl"] for e in finite_evals)
    max_net_loss = None if min_net_pnl is None else max(ZERO, -min_net_pnl)

    # Closed-form verification for standard credit/debit vertical spreads, Iron Condor & Iron Butterfly
    formula_check: Dict[str, Any] = {}
    mult = d(opt_legs[0].get("multiplier", 100)) if opt_legs else Decimal("100")
    N = mult * sets_d
    if code in ("S03", "S04", "S08", "S09") and len(opt_legs) == 2:
        W = abs(d(opt_legs[0]["strike"]) - d(opt_legs[1]["strike"]))
        if code in ("S04", "S09"):
            C = abs(price_d)
            formula_check = {
                "type": "CREDIT_SPREAD",
                "width": str(W),
                "N": str(N),
                "formula_max_gross_profit": str(q2(C * N)),
                "formula_max_gross_loss": str(q2((W - C) * N)),
                "formula_max_net_profit": str(q2(C * N - fees_d)),
                "formula_max_net_loss": str(q2((W - C) * N + fees_d)),
                "matches_intrinsic_engine": (
                    max_gross_profit == q2(C * N) and max_gross_loss == q2((W - C) * N)
                ),
            }
        else:
            D = abs(price_d)
            formula_check = {
                "type": "DEBIT_SPREAD",
                "width": str(W),
                "N": str(N),
                "formula_max_gross_profit": str(q2((W - D) * N)),
                "formula_max_gross_loss": str(q2(D * N)),
                "formula_max_net_profit": str(q2((W - D) * N - fees_d)),
                "formula_max_net_loss": str(q2(D * N + fees_d)),
                "matches_intrinsic_engine": (
                    max_gross_profit == q2((W - D) * N) and max_gross_loss == q2(D * N)
                ),
            }
    elif code in ("S10", "IRON_BUTTERFLY") and len(opt_legs) == 4:
        puts = sorted([d(l["strike"]) for l in opt_legs if l["right"] == "PUT"])
        calls = sorted([d(l["strike"]) for l in opt_legs if l["right"] == "CALL"])
        put_w = puts[1] - puts[0]
        call_w = calls[1] - calls[0]
        max_w = max(put_w, call_w)
        C = abs(price_d)
        formula_check = {
            "type": "IRON_CONDOR" if code == "S10" else "IRON_BUTTERFLY",
            "put_width": str(put_w),
            "call_width": str(call_w),
            "wider_wing": str(max_w),
            "N": str(N),
            "formula_max_gross_profit": str(q2(C * N)),
            "formula_max_gross_loss": str(q2((max_w - C) * N)),
            "formula_max_net_profit": str(q2(C * N - fees_d)),
            "formula_max_net_loss": str(q2((max_w - C) * N + fees_d)),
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
        for ev in (evaluate_expiry_pnl(legs, s, price_d, nt, sets_d, fees_d) for s in grid)
    ]

    # Scenario check for S12 Protective Put & S13 Collar
    scenarios: List[Dict[str, Any]] = []
    if code in ("S12", "S13"):
        s_low = max(ZERO, min_k - Decimal("10"))
        s_mid = q2((min_k + max_k) / Decimal("2")) if max_k > min_k else min_k
        s_high = max_k + Decimal("15")
        for label, s_val in (("跌穿保護價", s_low), ("區間內", s_mid), ("升穿上方", s_high)):
            ev = evaluate_expiry_pnl(legs, s_val, price_d, nt, sets_d, fees_d)
            scenarios.append({"label": label, "spot": str(ev["spot"]), "gross_pnl": str(ev["gross_pnl"]), "net_pnl": str(ev["net_pnl"])})

    fee_exceeds_max_profit = (max_gross_profit is not None and fees_d > ZERO and fees_d >= max_gross_profit)
    notes = ["理論最大虧損不等於券商保證金，亦不涵蓋提前指派後之裸露風險。"]
    if fee_exceeds_max_profit:
        notes.append(f"⚠️ 開平總費用（${q2(fees_d)}）高於或等於理論最大毛利（${q2(max_gross_profit)}），扣費後到期淨利為負或零！")

    # P0 V2.2.1: Strictly separate Actual Verified Risk vs Simulated Full-Stock Assumption!
    cov = recognized.get("coverage") or {}
    act_status = cov.get("actual_coverage_status", "UNVERIFIED")
    act_short_raw = cov.get("actual_shortfall_shares")
    act_short_d = d(act_short_raw, ZERO) if act_short_raw is not None else ZERO
    sim_short_d = d(cov.get("sim_shortfall_shares", "0"), ZERO)
    unpledged_raw = cov.get("unpledged_verified_shares")
    unpledged_d = d(unpledged_raw, ZERO) if unpledged_raw is not None else ZERO
    sim_stock_d = d(cov.get("sim_combo_stock_shares", "0"), ZERO)
    call_need_d = d(cov.get("short_call_shares_needed", "0"), ZERO)
    prot_long_c_d = d(cov.get("protective_long_call_shares", "0"), ZERO)
    has_unprotected_short_call = call_need_d > prot_long_c_d and recognized.get("settlement_style") != "CASH_EUROPEAN"

    has_actual_shortfall = has_unprotected_short_call and act_status == "INSUFFICIENT" and act_short_d > ZERO
    actual_risk_summary: Dict[str, Any] = {
        "has_actual_shortfall": has_actual_shortfall,
        "verification_status": act_status,
        "shortfall_shares": str(int(act_short_d)) if has_actual_shortfall else ("0" if act_status == "COVERED" else None),
        "verified_shares": str(int(unpledged_d)) if unpledged_raw is not None else None,
        "actual_upside_unbounded": bool(has_actual_shortfall or has_unbounded_loss),
        "headline": (
            f"實際欠 {int(act_short_d)} 股。假如只持有已核實嘅 {int(unpledged_d)} 股，股價愈升，未覆蓋部分虧損愈大，理論上無上限"
            if has_actual_shortfall
            else (
                "尚未填寫戶口已核實可交股數（屬未確認，系統不會當成 0 股）"
                if (has_unprotected_short_call and act_status == "UNVERIFIED" and sim_short_d == ZERO)
                else None
            )
        ),
        "actual_max_loss_label": (
            "理論上無上限（實際未覆蓋 Call 上行虧損無上限）"
            if (has_actual_shortfall or has_unbounded_loss)
            else (str(q2(max_gross_loss)) if max_gross_loss is not None else None)
        ),
        "no_actual_cost_note": "未有已核實正股實際成本時，不可推算實際組合整體盈虧。",
    }

    simulated_full_stock_assumption: Optional[Dict[str, Any]] = None
    if len(stk_legs) > 0 and has_unprotected_short_call and sim_short_d == ZERO and act_status in ("INSUFFICIENT", "UNVERIFIED"):
        simulated_full_stock_assumption = {
            "is_assumption": True,
            "assumed_stock_shares": str(int(sim_stock_d)),
            "label": f"假設持有足額正股嘅模擬結果（假設 {int(sim_stock_d)} 股，不等於實際最大虧損）",
            "max_gross_profit": str(q2(max_gross_profit)) if max_gross_profit is not None else None,
            "max_gross_loss": str(q2(max_gross_loss)) if max_gross_loss is not None else None,
            "max_net_profit": str(q2(max_net_profit)) if max_net_profit is not None else None,
            "max_net_loss": str(q2(max_net_loss)) if max_net_loss is not None else None,
            "breakevens_gross": [str(b) for b in sorted(breakevens_gross)],
            "breakevens_net": [str(b) for b in sorted(breakevens_net)],
        }

    return {
        "recognized": recognized,
        "is_multi_expiry": False,
        "same_expiry_formula_blocked": False,
        "calculation_blocked": False,
        "direction_cashflow_conflict": False,
        "expired_contract_blocked": False,
        "physical_delivery_conflict": False,
        "stock_cost_missing_no_guess": False,
        "is_0dte": is_0dte,
        "expiry_alerts": expiry_alerts,
        "has_unbounded_profit": has_unbounded_profit,
        "has_unbounded_loss": has_unbounded_loss,
        "has_actual_unbounded_loss": bool(has_actual_shortfall or has_unbounded_loss),
        "actual_risk_summary": actual_risk_summary,
        "simulated_full_stock_assumption": simulated_full_stock_assumption,
        "max_gross_profit": str(q2(max_gross_profit)) if max_gross_profit is not None else None,
        "max_gross_loss": str(q2(max_gross_loss)) if max_gross_loss is not None else None,
        "max_net_profit": str(q2(max_net_profit)) if max_net_profit is not None else None,
        "max_net_loss": str(q2(max_net_loss)) if max_net_loss is not None else None,
        "breakevens_gross": [str(b) for b in sorted(breakevens_gross)],
        "breakevens_net": [str(b) for b in sorted(breakevens_net)],
        "formula_check": formula_check,
        "scenarios": scenarios,
        "mc_breakdown": mc_breakdown,
        "curve": curve,
        "fee_exceeds_max_profit": fee_exceeds_max_profit,
        "notes": notes,
    }


def _compute_debit_rows(
    D: Decimal,
    W: Optional[Decimal],
    N: Decimal,
    F: Decimal,
    targets: List[Decimal],
    include_fees_in_target: bool,
    tick_size: Optional[Decimal],
    debit_mode: str,
) -> List[Dict[str, Any]]:
    tick_missing = tick_size is None or tick_size <= ZERO
    rows: List[Dict[str, Any]] = []
    for p in targets:
        p_d = d(p)
        if debit_mode == "COST_ROI":
            # Mode A: Target Close Credit = D * (1 + Target%)
            target_gross = D * p_d * N
            raw_limit = D * (Decimal("1") + p_d)
        else:
            # Mode B: Target Close Credit = D + (W - D) * Target%
            if W is None or W <= D:
                continue
            target_gross = (W - D) * p_d * N
            raw_limit = D + p_d * (W - D)

        if include_fees_in_target:
            raw_limit = raw_limit + (F / N)

        exceeds_max = (W is not None and W > ZERO and raw_limit > W)
        reachable = not exceeds_max
        if not reachable:
            limit_price = None
            rounded_note = "此目標無法在標準到期收益範圍內達成"
        elif tick_missing:
            limit_price = None
            rounded_note = "缺少核實價位單位，僅列未取整參考值"
        else:
            limit_price = round_to_tick(raw_limit, tick_size, "CEIL")
            if W is not None and W > ZERO and limit_price > W:
                reachable = False
                limit_price = None
                rounded_note = "此目標無法在標準到期收益範圍內達成"
            else:
                rounded_note = f"賣出平倉按價位 {tick_size} 向上取整"

        total_cf = (limit_price * N) if limit_price is not None else None
        est_net_pnl = ((limit_price - D) * N - F) if limit_price is not None else None
        rows.append(
            {
                "target_pct": str(q2(p_d * Decimal("100"))),
                "mode": debit_mode,
                "target_gross_profit": str(q2(target_gross)),
                "raw_limit_per_share": str(q4(raw_limit)),
                "limit_price_per_share": str(limit_price) if limit_price is not None else None,
                "total_close_cashflow": str(q2(total_cf)) if total_cf is not None else None,
                "est_net_pnl_at_limit": str(q2(est_net_pnl)) if est_net_pnl is not None else None,
                "reachable": reachable,
                "rounding_note": rounded_note,
            }
        )
    return rows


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
    debit_mode: str = "MAX_PROFIT_PCT",
    current_close_price: Optional[Decimal] = None,
    max_potential_loss: Optional[Decimal] = None,
) -> Dict[str, Any]:
    """Unified Take-Profit Calculator (V2.1).
    - Credit: Target Close Debit = C * (1 - p) [- F/N if include_fees], floored to tick_size.
    - Debit Mode A (COST_ROI): Target Close Credit = D * (1 + p) [+ F/N], ceiled to tick_size.
    - Debit Mode B (MAX_PROFIT_PCT): Target Close Credit = D + (W - D) * p [+ F/N], ceiled to tick_size.
    - If target exceeds theoretical max expiry profit (raw_limit > W), marks unreachable with explicit warning.
    - Supports live current close cost / current P&L / remaining max profit summary.
    """
    N = d(multiplier) * d(sets)
    if N <= ZERO:
        raise ValueError("Multiplier * sets must be positive")
    F = d(total_roundtrip_fees)
    nt = (net_type or "CREDIT").upper()
    dm = (debit_mode or "MAX_PROFIT_PCT").upper()
    if dm not in ("MAX_PROFIT_PCT", "COST_ROI"):
        dm = "MAX_PROFIT_PCT"

    targets = target_pcts if target_pcts is not None else [Decimal("0.50"), Decimal("0.60"), Decimal("0.70")]

    # Derive width from legs if not explicitly supplied
    opt_legs = [l for l in legs if l.get("asset_class", "OPTION") == "OPTION"]
    stk_legs = [l for l in legs if l.get("asset_class") == "STOCK" or l.get("right") == "STOCK"]

    # Explicit target scope label so option premium is NEVER confused with total stock+option profit!
    if stk_legs:
        short_c_cnt = sum(1 for l in opt_legs if l.get("right") == "CALL" and l.get("side") == "SELL")
        short_p_cnt = sum(1 for l in opt_legs if l.get("right") == "PUT" and l.get("side") == "SELL")
        if short_c_cnt > 0 and short_p_cnt == 0:
            target_scope_label = "計算對象：只平 Short Call（Buy to Close，僅計期權腿權利金，不含正股持股損益）"
        elif short_c_cnt > 0 and short_p_cnt > 0:
            target_scope_label = "計算對象：只平組合期權腿（Short Call＋Short Put Buy to Close，不含正股持股損益）"
        else:
            target_scope_label = "計算對象：只平期權腿（不含正股持股損益）"
    elif nt == "CREDIT":
        target_scope_label = "計算對象：買回平倉全部期權腿（Buy to Close / Net Debit）"
    else:
        target_scope_label = "計算對象：賣出平倉全部期權腿（Sell to Close / Net Credit）"
    if width is None and len(opt_legs) == 2 and opt_legs[0].get("right") == opt_legs[1].get("right") and opt_legs[0].get("side") != opt_legs[1].get("side"):
        width = abs(d(opt_legs[0]["strike"]) - d(opt_legs[1]["strike"]))
    elif width is None and len(opt_legs) == 4:
        puts = sorted([d(l["strike"]) for l in opt_legs if l.get("right") == "PUT"])
        calls = sorted([d(l["strike"]) for l in opt_legs if l.get("right") == "CALL"])
        if len(puts) == 2 and len(calls) == 2:
            width = max(puts[1] - puts[0], calls[1] - calls[0])

    # P1 V2.2.1: Closing leg instructions with exact total contracts (ratio * sets ONCE), symbol, expiry & direction
    sets_d = d(sets)
    closing_legs = []
    for leg in opt_legs:
        orig_side = leg.get("side")
        close_action = "BTC" if orig_side == "SELL" else "STC"
        close_action_zh = "買回平倉" if close_action == "BTC" else "賣出平倉"
        close_action_full = "Buy to Close (買回平倉)" if close_action == "BTC" else "Sell to Close (賣出平倉)"
        ratio_d = d(leg.get("ratio", 1))
        total_ct_d = ratio_d * sets_d
        total_ct = int(total_ct_d) if total_ct_d == total_ct_d.to_integral_value() else float(total_ct_d)
        sym = str(leg.get("symbol", "")).upper().strip()
        exp = leg.get("expiry") or "未填到期日"
        right = str(leg.get("right", "")).upper()
        strike_str = str(leg.get("strike"))
        closing_legs.append(
            {
                "symbol": sym,
                "right": right,
                "strike": strike_str,
                "expiry": exp,
                "ratio": str(ratio_d),
                "sets": str(sets_d),
                "total_contracts": total_ct,
                "close_action": close_action,
                "close_action_zh": close_action_zh,
                "close_action_full": close_action_full,
                "label": f"{close_action_zh} {close_action} {strike_str}{right[:1]} × {total_ct} 張",
                "full_line": f"{sym or '—'} {exp} {strike_str} {right}｜{close_action_zh} {close_action} × {total_ct} 張",
            }
        )

    retained_stock_shares = int(
        sum(
            (d(l.get("ratio", 1)) * d(l.get("multiplier", 1)) * sets_d)
            for l in stk_legs
            if l.get("side") == "BUY"
        )
    )
    entry_d = abs(d(entry_price))
    combo_close_summary = {
        "is_single_combo_order": len(opt_legs) > 1,
        "combo_order_note": (
            "同一張組合平倉單（Combo Order），毋須拆腿分別落單成交"
            if len(opt_legs) > 1
            else "單腿期權平倉單（直接平現有倉位）"
        ),
        "close_cashflow_direction": "淨付平倉（Net Debit）" if nt == "CREDIT" else "淨收平倉（Net Credit）",
        "sets": str(sets_d),
        "entry_per_share_quote": str(q2(entry_d)),
        "entry_per_set_amount": str(q2(entry_d * d(multiplier))),
        "entry_full_order_amount": str(q2(entry_d * N)),
        "retained_stock_shares": retained_stock_shares,
        "retained_stock_note": (
            f"只平期權腿，保留現有 {retained_stock_shares} 股正股，不產生賣股指示"
            if retained_stock_shares > 0
            else None
        ),
    }

    tick_missing = tick_size is None or tick_size <= ZERO
    cur_d = d_opt(current_close_price)

    def _build_live_summary(max_gross_opt: Optional[Decimal]) -> Dict[str, Any]:
        entry_cf = (entry_d * N) if nt == "CREDIT" else -(entry_d * N)
        pot_loss = max_potential_loss
        if pot_loss is None and width is not None and width > ZERO:
            pot_loss = ((width - entry_d) * N) if nt == "CREDIT" else (entry_d * N)
        elif pot_loss is None and nt == "DEBIT":
            pot_loss = entry_d * N

        # P0 V2.2.1 Req #3: For stock+option combos ("只平期權"), separate whole-combo simulated max loss from option-only risk!
        option_only_scope = len(stk_legs) > 0
        opt_max_pot_loss = None if option_only_scope else (str(q2(pot_loss)) if pot_loss is not None else None)
        stock_combo_sim_loss = str(q2(pot_loss)) if (option_only_scope and pot_loss is not None) else None

        if cur_d is None:
            return {
                "option_only_scope": option_only_scope,
                "entry_total_cashflow": str(q2(entry_cf)),
                "entry_direction": "開倉實收期權金（Net Credit）" if nt == "CREDIT" else "開倉實付期權金（Net Debit）",
                "current_close_price": None,
                "current_close_cost": None,
                "current_gross_pnl": None,
                "current_net_pnl": None,
                "current_profit_pct": None,
                "remaining_max_gross_profit": str(q2(max_gross_opt)) if max_gross_opt is not None else None,
                "max_potential_loss": opt_max_pot_loss,
                "stock_combo_simulated_max_loss": stock_combo_sim_loss,
                "stock_combo_loss_note": (
                    f"整體 {retained_stock_shares} 股持股組合模擬最大毛虧為 ${stock_combo_sim_loss}（另列參考，非單獨平期權風險）"
                    if stock_combo_sim_loss is not None
                    else None
                ),
            }
        if nt == "CREDIT":
            close_cost = cur_d * N
            cur_gross = (entry_d - cur_d) * N
            cur_net = cur_gross - F
        else:
            close_cost = cur_d * N
            cur_gross = (cur_d - entry_d) * N
            cur_net = cur_gross - F

        denom = max_gross_opt if (nt == "CREDIT" or dm == "MAX_PROFIT_PCT") else (entry_d * N)
        cur_pct = q2((cur_gross / denom) * Decimal("100")) if (denom is not None and denom > ZERO) else None
        rem_max = max(ZERO, max_gross_opt - cur_gross) if max_gross_opt is not None else None
        return {
            "option_only_scope": option_only_scope,
            "entry_total_cashflow": str(q2(entry_cf)),
            "entry_direction": "開倉實收期權金（Net Credit）" if nt == "CREDIT" else "開倉實付期權金（Net Debit）",
            "current_close_price": str(q2(cur_d)),
            "current_close_cost": str(q2(close_cost)),
            "current_gross_pnl": str(q2(cur_gross)),
            "current_net_pnl": str(q2(cur_net)),
            "current_profit_pct": str(cur_pct) if cur_pct is not None else None,
            "remaining_max_gross_profit": str(q2(rem_max)) if rem_max is not None else None,
            "max_potential_loss": opt_max_pot_loss,
            "stock_combo_simulated_max_loss": stock_combo_sim_loss,
            "stock_combo_loss_note": (
                f"整體 {retained_stock_shares} 股持股組合模擬最大毛虧為 ${stock_combo_sim_loss}（另列參考，非單獨平期權風險）"
                if stock_combo_sim_loss is not None
                else None
            ),
        }

    if nt == "CREDIT":
        C = entry_d
        max_gross = C * N
        rows: List[Dict[str, Any]] = []
        for p in targets:
            p_d = d(p)
            raw_limit = C * (Decimal("1") - p_d)
            if include_fees_in_target:
                raw_limit = raw_limit - (F / N)
            reachable = raw_limit >= ZERO and p_d <= Decimal("1")
            if not reachable:
                limit_price = None
                rounded_note = "此目標無法在標準到期收益範圍內達成（買返上限低於 0）"
            elif tick_missing:
                limit_price = None
                rounded_note = "缺少核實價位單位，僅列未取整參考值"
            else:
                limit_price = round_to_tick(raw_limit, tick_size, "FLOOR")
                rounded_note = f"買回平倉按價位 {tick_size} 向下取整"
            total_cf = -(limit_price * N) if limit_price is not None else None
            est_net_pnl = ((C - limit_price) * N - F) if limit_price is not None else None
            rows.append(
                {
                    "target_pct": str(q2(p_d * Decimal("100"))),
                    "mode": "CREDIT_PCT",
                    "target_gross_profit": str(q2(max_gross * p_d)),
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
            raw_lim = C - (d(target_net_profit_dollars) + F) / N
            reachable = raw_lim >= ZERO
            lim = round_to_tick(raw_lim, tick_size, "FLOOR") if (reachable and not tick_missing) else None
            custom_dollar_row = {
                "target_net_profit": str(q2(target_net_profit_dollars)),
                "raw_limit_per_share": str(q4(raw_lim)),
                "limit_price_per_share": str(lim) if lim is not None else None,
                "total_close_cashflow": str(q2(-(lim * N))) if lim is not None else None,
                "reachable": reachable,
                "note": "含開平費用扣減後" if reachable else "此目標無法在標準到期收益範圍內達成",
            }
        return {
            "blocked": False,
            "net_type": "CREDIT",
            "debit_mode": None,
            "target_scope_label": target_scope_label,
            "closing_action": "買返平倉（Buy to Close / Net Debit）",
            "closing_legs": closing_legs,
            "combo_close_summary": combo_close_summary,
            "tick_size": str(tick_size) if tick_size else None,
            "unbounded_or_no_width": False,
            "targets": rows,
            "custom_net_profit_target": custom_dollar_row,
            "live_summary": _build_live_summary(max_gross),
            "disclaimer": "限價單不保證成交；平倉先對現有倉位，不會新開反方向倉。",
        }

    # DEBIT branch (supports Mode A COST_ROI & Mode B MAX_PROFIT_PCT!)
    D = entry_d
    has_width = width is not None and width > ZERO
    if not has_width and dm == "MAX_PROFIT_PCT":
        # No fixed width (e.g., Long Call) -> cannot compute % of max expiry profit, but COST_ROI is still computable!
        roi_rows = _compute_debit_rows(D, None, N, F, targets, include_fees_in_target, tick_size, "COST_ROI")
        return {
            "blocked": False,
            "net_type": "DEBIT",
            "debit_mode": "MAX_PROFIT_PCT",
            "target_scope_label": target_scope_label,
            "closing_action": "賣出平倉（Sell to Close / Net Credit）",
            "closing_legs": closing_legs,
            "combo_close_summary": combo_close_summary,
            "tick_size": str(tick_size) if tick_size else None,
            "unbounded_or_no_width": True,
            "message": "此結構沒有固定最大毛利（或未提供價差闊度），無法以「到期最大盈利比例」推算止盈價；可切換至「模式 A：按開倉成本回報率」或輸入自訂目標金額。",
            "targets": [],
            "debit_modes_comparison": {"COST_ROI": roi_rows, "MAX_PROFIT_PCT": []},
            "mode_explanation": {
                "COST_ROI": "模式 A（按開倉成本回報率）：Target = D × (1 + 目標%)，以投入權利金 D 為分母。",
                "MAX_PROFIT_PCT": "模式 B（按到期最大盈利比例）：Target = D + (W − D) × 目標%，需有固定價差闊度 W。",
            },
            "live_summary": _build_live_summary(None),
            "disclaimer": "限價單不保證成交。",
        }

    W = d(width) if has_width else None
    max_gross = ((W - D) * N) if W is not None else None
    rows_max_profit = _compute_debit_rows(D, W, N, F, targets, include_fees_in_target, tick_size, "MAX_PROFIT_PCT") if has_width else []
    rows_cost_roi = _compute_debit_rows(D, W, N, F, targets, include_fees_in_target, tick_size, "COST_ROI")
    active_rows = rows_cost_roi if dm == "COST_ROI" else rows_max_profit

    custom_dollar_row = None
    if target_net_profit_dollars is not None:
        raw_lim = D + (d(target_net_profit_dollars) + F) / N
        reachable = (W is None) or (raw_lim <= W)
        lim = round_to_tick(raw_lim, tick_size, "CEIL") if (reachable and not tick_missing) else None
        if lim is not None and W is not None and lim > W:
            reachable = False
            lim = None
        custom_dollar_row = {
            "target_net_profit": str(q2(target_net_profit_dollars)),
            "raw_limit_per_share": str(q4(raw_lim)),
            "limit_price_per_share": str(lim) if lim is not None else None,
            "total_close_cashflow": str(q2(lim * N)) if lim is not None else None,
            "reachable": reachable,
            "note": "含開平費用扣減後" if reachable else "此目標無法在標準到期收益範圍內達成",
        }
    return {
        "blocked": False,
        "net_type": "DEBIT",
        "debit_mode": dm,
        "target_scope_label": target_scope_label,
        "closing_action": "賣出平倉（Sell to Close / Net Credit）",
        "closing_legs": closing_legs,
        "tick_size": str(tick_size) if tick_size else None,
        "unbounded_or_no_width": False,
        "targets": active_rows,
        "debit_modes_comparison": {
            "COST_ROI": rows_cost_roi,
            "MAX_PROFIT_PCT": rows_max_profit,
        },
        "mode_explanation": {
            "COST_ROI": "模式 A（按開倉成本回報率）：Target = D × (1 + 目標%)，即收回成本再賺成本的指定百分比；若超過價差闊度 W 會標示無法達成。",
            "MAX_PROFIT_PCT": "模式 B（按到期最大盈利比例）：Target = D + (W − D) × 目標%，即鎖定理論到期最大盈利的指定比例。",
        },
        "custom_net_profit_target": custom_dollar_row,
        "live_summary": _build_live_summary(max_gross),
        "disclaimer": "限價單不保證成交；平倉先對現有倉位，不會新開反方向倉。",
    }


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    if abs(x) > 38.0:
        return 0.0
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
    Never guesses missing inputs; handles extreme IV safely without overflow.
    """
    if spot is None or strike is None or dte is None or iv is None or spot <= 0 or strike <= 0 or dte <= 0 or iv <= 0:
        return {
            "available": False,
            "reason": "缺少完整模型輸入（需齊備正股價、行使價、DTE、IV，且須大於 0），系統不作猜測。",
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
    warning = None
    if sigma > 5.0:
        warning = f"極端 IV 警告（輸入 IV = {sigma}，即 {sigma * 100:.0f}%）：請確認是否把百分比直接填入（例如 22% 應填 0.22）；極端波幅下理論 Greeks 參考價值有限。"
    sqrt_t = math.sqrt(T)
    denom = sigma * sqrt_t
    if denom <= 1e-12:
        return {
            "available": False,
            "reason": "DTE 或 IV 過小導致模型分母趨近 0，無法穩定估算 Greeks。",
            "delta": None,
            "abs_delta": None,
            "gamma": None,
            "theta_daily": None,
            "vega_1pct": None,
            "rho_1pct": None,
        }
    d1 = (math.log(S / K) + (r + 0.5 * sigma * sigma) * T) / denom
    d2 = d1 - denom
    sign = 1.0 if side.upper() == "BUY" else -1.0

    if right.upper() == "CALL":
        raw_delta = _norm_cdf(d1)
        raw_theta = (-(S * _norm_pdf(d1) * sigma) / (2 * sqrt_t) - r * K * math.exp(-r * T) * _norm_cdf(d2)) / 365.0
        raw_rho = (K * T * math.exp(-r * T) * _norm_cdf(d2)) / 100.0
    else:
        raw_delta = _norm_cdf(d1) - 1.0
        raw_theta = (-(S * _norm_pdf(d1) * sigma) / (2 * sqrt_t) + r * K * math.exp(-r * T) * _norm_cdf(-d2)) / 365.0
        raw_rho = (-K * T * math.exp(-r * T) * _norm_cdf(-d2)) / 100.0

    raw_gamma = _norm_pdf(d1) / (S * denom)
    raw_vega = (S * _norm_pdf(d1) * sqrt_t) / 100.0

    return {
        "available": True,
        "extreme_iv_warning": warning,
        "note": "Black-Scholes 理論估算；Delta 保留持倉方向，條件參考以絕對值顯示，不可將 Delta 當作保證勝率。",
        "delta": round(sign * raw_delta, 4),
        "abs_delta": round(abs(raw_delta), 4),
        "gamma": round(sign * raw_gamma, 5),
        "theta_daily": round(sign * raw_theta, 4),
        "vega_1pct": round(sign * raw_vega, 4),
        "rho_1pct": round(sign * raw_rho, 4),
    }
