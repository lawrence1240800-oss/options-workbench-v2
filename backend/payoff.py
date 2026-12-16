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

    # Issue 02: Actual verified deliverable remaining shares & reserve floor check (STRICTLY separated from sim 200!)
    unpledged_raw = cov.get("unpledged_verified_shares")
    if unpledged_raw is not None:
        unpledged_d = d(unpledged_raw, ZERO)
        actual_after_call_d = max(ZERO, unpledged_d - call_needed)
        actual_shares_if_call_assigned: Optional[str] = str(int(actual_after_call_d)) if actual_after_call_d == actual_after_call_d.to_integral_value() else str(actual_after_call_d)
        if reserve_shares_floor is not None:
            shortfall_d = max(ZERO, reserve_shares_floor - actual_after_call_d)
            actual_floor_shortfall: Optional[str] = str(int(shortfall_d)) if shortfall_d == shortfall_d.to_integral_value() else str(shortfall_d)
            actual_breaches_reserve_floor = actual_after_call_d < reserve_shares_floor
        else:
            actual_floor_shortfall = "0"
            actual_breaches_reserve_floor = False
        actual_deliverable_str: Optional[str] = str(int(unpledged_d)) if unpledged_d == unpledged_d.to_integral_value() else str(unpledged_d)
    else:
        actual_deliverable_str = None
        actual_shares_if_call_assigned = None
        actual_floor_shortfall = None
        actual_breaches_reserve_floor = False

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
        "actual_deliverable_shares": actual_deliverable_str,
        "actual_shares_if_call_assigned": actual_shares_if_call_assigned,
        "actual_floor_shortfall": actual_floor_shortfall,
        "actual_breaches_reserve_floor": actual_breaches_reserve_floor,
        "reserve_shares_floor": str(int(reserve_shares_floor)) if (reserve_shares_floor is not None and reserve_shares_floor == reserve_shares_floor.to_integral_value()) else (str(reserve_shares_floor) if reserve_shares_floor is not None else None),
        "breaches_reserve_floor": bool((reserve_shares_floor is not None and shares_after_call < reserve_shares_floor) or actual_breaches_reserve_floor),
        "short_put_contracts": str(short_put_cts),
        "short_put_shares_if_assigned": str(put_shares),
        "short_put_assignment_cash": str(q2(put_cash)),
        "verified_cash": str(q2(verified_cash)) if verified_cash is not None else None,
        "cash_shortfall": str(q2(cash_shortfall)) if cash_shortfall is not None else None,
        "cash_sufficient": cash_sufficient,
        "shares_if_put_assigned_only": str(shares_after_put_only),
        "option_premium_total": str(q2(abs(price_d) * opt_mult * sets_d)),
        "textbook_reference_note": "教材參考（非強制條件）：賣 Call 可參考成本加 $3–5、約 10–25 日、不主動 Roll；仍須獨立留意提前指派風險，且不可用未來可能接到的 Put 股份覆蓋今日 Short Call。",
        "pnl_separation_note": "期權權利金不等於整體組合利潤；已核實可交股數僅用於核對交股與保留底線，不可用來推斷總持股或正股成本。",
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

    # 0b. Issue 06: Standard XSP is strictly PM cash-settled -> block AM settlement!
    if recognized.get("settlement_session_conflict"):
        return _blocked_payoff_response(
            recognized,
            "已阻止計算：標準 XSP（Cboe Mini-SPX）固定採用 PM 收市現金結算，不設 AM 開市結算或實物交股。請切換為 PM 結算（系統不會靜默更改）。",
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

    # Issue D: Mixed option leg multipliers (e.g. 100 vs 50) MUST hard-stop standard spread formula & GREEN light!
    opt_multipliers = {d(l.get("multiplier", 100), Decimal("100")) for l in opt_legs}
    if len(opt_multipliers) > 1:
        mult_list = " / ".join(str(m) for m in sorted(opt_multipliers))
        return _blocked_payoff_response(
            recognized,
            f"已阻止計算：各期權腿合約乘數不一致（{mult_list}），可能涉及非標準或調整合約（括號數字未必代表相同交割規格）；不可套用標準價差公式、固定上限或綠燈，請逐腿向券商核實合約規格。",
        )

    # V2.3.2 Issue 2: Cross-symbol legs MUST hard-stop single-underlying spread formulas & GREEN light!
    all_symbols = {str(l.get("symbol") or "").upper().strip() for l in legs if str(l.get("symbol") or "").strip()}
    if len(all_symbols) > 1:
        sym_list = " / ".join(sorted(all_symbols))
        return _blocked_payoff_response(
            recognized,
            f"已阻止計算：偵測到跨標的合約腿（{sym_list}），不可合併為單一標的標準價差或計算單一標的固定風險上限，請核對每條腿的標的代號。",
        )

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

    # 7. Check multi-expiry (Calendar / Diagonal / Protection Gap / Multi-expiry McMeal) -> do NOT apply same-expiry formula!
    mc_breakdown = _build_mc_breakdown(stk_legs, opt_legs, recognized, price_d, sets_d, verified_cash, reserve_shares_floor)
    expiries = {l.get("expiry") for l in opt_legs if l.get("expiry")}
    if len(expiries) > 1 or recognized.get("is_multi_expiry"):
        mult = d(opt_legs[0].get("multiplier", 100)) if opt_legs else Decimal("100")
        net_cf = (abs(price_d) if nt == "CREDIT" else -abs(price_d)) * mult * sets_d
        assumption = far_leg_assumption or {}
        far_est_val = d_opt(assumption.get("far_leg_residual_value"))
        near_assumptions_ready = far_est_val is not None and bool(assumption.get("iv")) and bool(assumption.get("near_expiry"))
        cov = recognized.get("coverage") or {}
        prot_gap = bool(recognized.get("protection_gap_warning") or cov.get("protection_gap_warning"))
        unbounded_after_gap = bool(prot_gap or recognized.get("has_unbounded_risk"))

        # Build chronological per-expiry timeline
        timeline = []
        for exp_date in sorted(expiries):
            exp_legs = [l for l in opt_legs if l.get("expiry") == exp_date]
            leg_descs = [
                f"{'賣出' if l.get('side') == 'SELL' else '買入'} {l.get('strike')}{str(l.get('right', ''))[:1]} × {int(d(l.get('ratio', 1)) * sets_d)} 張"
                for l in exp_legs
            ]
            remaining_after = [l for l in opt_legs if (l.get("expiry") or "") > exp_date]
            rem_short_calls = [l for l in remaining_after if l.get("right") == "CALL" and l.get("side") == "SELL"]
            rem_long_calls = [l for l in remaining_after if l.get("right") == "CALL" and l.get("side") == "BUY"]
            gap_note = None
            if rem_short_calls and not rem_long_calls:
                gap_note = "⚠️ 此到期日後仍留有未受保護 Short Call，若無足額可交正股覆蓋，上行風險理論上無上限！"
            elif remaining_after:
                gap_note = "此到期日後尚有遠月合約未到期，實際盈虧取決於遠月剩餘時間值與 IV 變化，不可套用同到期公式。"
            else:
                gap_note = "所有期權腿至此日全部到期結算。"
            timeline.append({
                "expiry": exp_date,
                "legs": leg_descs,
                "remaining_leg_count": len(remaining_after),
                "note": gap_note,
            })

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
            "block_reason": (
                "跨期保護空窗：保護性買入腿早於賣出腿到期，保護到期後如仍持有未覆蓋 Short Call，上行風險理論上無上限；已停用同到期公式、固定上限及百分比止賺表。"
                if prot_gap
                else "不同到期日組合（跨期 Calendar / Diagonal 或 Call 與 Put 不同到期）受剩餘時間值與 IV 影響，已停用同到期固定盈虧上限、損益圖及百分比止賺表。"
            ),
            "initial_net_cashflow": str(q2(net_cf)),
            "total_fees": str(q2(fees_d)),
            "multi_expiry_timeline": timeline,
            "protection_gap_warning": prot_gap,
            "has_unbounded_profit": False,
            "has_unbounded_loss": unbounded_after_gap,
            "has_actual_unbounded_loss": unbounded_after_gap,
            "actual_risk_summary": {
                "has_actual_shortfall": prot_gap,
                "verification_status": cov.get("actual_coverage_status", "UNVERIFIED"),
                "shortfall_shares": cov.get("net_naked_call_shares") if prot_gap else None,
                "verified_shares": cov.get("unpledged_verified_shares"),
                "actual_upside_unbounded": unbounded_after_gap,
                "headline": (
                    "保護腿早於 Short Call 到期：保護空窗後如仍有無覆蓋 Short Call，上行虧損理論上無上限！"
                    if prot_gap
                    else "跨到期日組合無單一到期固定上限，請按下方分到期日情境與剩餘時間值核對。"
                ),
                "actual_max_loss_label": "理論上無上限（保護空窗後未覆蓋 Short Call）" if prot_gap else None,
                "no_actual_cost_note": "跨到期日組合不可套用同到期公式或固定百分比止賺限價。",
            },
            "simulated_full_stock_assumption": None,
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
    is_multi_expiry: bool = False,
    collar_close_mode: str = "CLOSE_ALL_OPTIONS",
    verified_stock_shares: Optional[Decimal] = None,
    collar_short_call_entry_credit: Optional[Decimal] = None,
    collar_long_put_entry_debit: Optional[Decimal] = None,
    collar_put_close_price: Optional[Decimal] = None,
    collar_call_close_price: Optional[Decimal] = None,
) -> Dict[str, Any]:
    """Unified Take-Profit Calculator (V2.3).
    - Credit: Target Close Debit = C * (1 - p) [- F/N if include_fees], floored to tick_size.
    - Debit Mode A (COST_ROI): Target Close Credit = D * (1 + p) [+ F/N], ceiled to tick_size.
    - Debit Mode B (MAX_PROFIT_PCT): Target Close Credit = D + (W - D) * p [+ F/N], ceiled to tick_size.
    - Issue 07: Multi-expiry disables fixed same-expiry limits while keeping per-leg closing instructions.
    - Issue 08: Collar (S13) supports explicit BUY_BACK_CALL_ONLY vs CLOSE_ALL_OPTIONS with protection warning.
    - Issue 09: Custom net profit target recomputes est_net_pnl_at_limit strictly from tick-rounded limit.
    - Issue 10: Separates Gross % vs Net % and explicitly states denominator.
    - Issue 11: Custom net target works for Long Call in Mode B; Long Put uses finite W = K ($9,800 -> $51).
    - Issue 05: Out-of-width / negative current_close_price pauses live P&L and flags warning.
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

    opt_legs = [l for l in legs if l.get("asset_class", "OPTION") == "OPTION"]
    stk_legs = [l for l in legs if l.get("asset_class") == "STOCK" or l.get("right") == "STOCK"]

    # Detect S13 Collar (Stock + Long Put + Short Call)
    long_puts = [l for l in opt_legs if l.get("right") == "PUT" and l.get("side") == "BUY"]
    short_calls = [l for l in opt_legs if l.get("right") == "CALL" and l.get("side") == "SELL"]
    is_collar = (len(stk_legs) == 1 and len(opt_legs) == 2 and len(long_puts) == 1 and len(short_calls) == 1)
    cm = (collar_close_mode or "CLOSE_ALL_OPTIONS").upper()
    if cm not in ("CLOSE_ALL_OPTIONS", "BUY_BACK_CALL_ONLY"):
        cm = "CLOSE_ALL_OPTIONS"

    legs_to_close = opt_legs
    collar_protection_warning: Optional[str] = None
    if is_collar:
        if cm == "BUY_BACK_CALL_ONLY":
            legs_to_close = short_calls
            target_scope_label = "計算對象：只買回 Short Call（Buy to Close，保留現有正股及 Long Put 保護）"
        else:
            legs_to_close = opt_legs
            target_scope_label = "計算對象：平全部期權腿（STC Long Put ＋ BTC Short Call，保留正股；⚠️ 賣出 Put 將失去下方保護）"
            collar_protection_warning = "⚠️ 注意：平全部期權（賣出平倉 Long Put）後，保留的正股將失去下方保護！如想保留 Put 保護，請改選「只買回 Short Call」。"
    elif stk_legs:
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

    expiries = {l.get("expiry") for l in opt_legs if l.get("expiry")}
    multi_expiry_eff = bool(is_multi_expiry or len(expiries) > 1)

    # Derive width ONLY for same-expiry structures (NEVER for multi-expiry!)
    if not multi_expiry_eff and width is None:
        if len(opt_legs) == 1 and len(stk_legs) == 0 and opt_legs[0].get("right") == "PUT" and opt_legs[0].get("side") == "BUY":
            # Issue 11: S06 Long Put has finite max expiry value K (at S = 0) -> max gross profit = (K - D) * N!
            width = d(opt_legs[0]["strike"])
        elif len(opt_legs) == 2 and opt_legs[0].get("right") == opt_legs[1].get("right") and opt_legs[0].get("side") != opt_legs[1].get("side"):
            width = abs(d(opt_legs[0]["strike"]) - d(opt_legs[1]["strike"]))
        elif len(opt_legs) == 4:
            puts = sorted([d(l["strike"]) for l in opt_legs if l.get("right") == "PUT"])
            calls = sorted([d(l["strike"]) for l in opt_legs if l.get("right") == "CALL"])
            if len(puts) == 2 and len(calls) == 2:
                width = max(puts[1] - puts[0], calls[1] - calls[0])

    # P1: Closing leg instructions with exact total contracts (ratio * sets ONCE), symbol, expiry & direction
    sets_d = d(sets)
    closing_legs = []
    for leg in legs_to_close:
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
    # Issue 02 & Issue 08: Never falsely claim "保留現有 200 股" when verified shares are lower or blank!
    if retained_stock_shares > 0:
        if is_collar and cm == "BUY_BACK_CALL_ONLY":
            retained_stock_note: Optional[str] = "只買回 Short Call，保留正股及 Long Put 保護，不交股、不產生賣 Put 或賣股指示"
        elif verified_stock_shares is None:
            retained_stock_note = "只平期權腿，不交股、不產生賣股指示（戶口已核實可交股數未填／未知，不可假設實際持股等於模擬股數）"
        elif verified_stock_shares < Decimal(retained_stock_shares):
            v_int = int(verified_stock_shares) if verified_stock_shares == verified_stock_shares.to_integral_value() else float(verified_stock_shares)
            retained_stock_note = f"只平期權腿，不交股、不產生賣股指示（已核實可交股數為 {v_int} 股，與模擬正股分開計算）"
        else:
            retained_stock_note = f"只平期權腿，保留現有 {retained_stock_shares} 股正股，不產生賣股指示"
    else:
        retained_stock_note = None

    entry_d = abs(d(entry_price))
    combo_close_summary = {
        "is_single_combo_order": len(legs_to_close) > 1,
        "combo_order_note": (
            "同一張組合平倉單（Combo Order），毋須拆腿分別落單成交"
            if len(legs_to_close) > 1
            else "單腿期權平倉單（直接平現有倉位）"
        ),
        "close_cashflow_direction": "淨付平倉（Net Debit）" if nt == "CREDIT" else "淨收平倉（Net Credit）",
        "sets": str(sets_d),
        "entry_per_share_quote": str(q2(entry_d)),
        "entry_per_set_amount": str(q2(entry_d * d(multiplier))),
        "entry_full_order_amount": str(q2(entry_d * N)),
        "retained_stock_shares": retained_stock_shares,
        "retained_stock_note": retained_stock_note,
        "is_collar": is_collar,
        "collar_close_mode": cm if is_collar else None,
        "collar_protection_warning": collar_protection_warning,
    }

    # Issue 07: Multi-expiry disables fixed same-expiry max-profit & percentage limit table, while keeping closing_legs!
    if multi_expiry_eff:
        return {
            "blocked": True,
            "is_multi_expiry": True,
            "reason": "跨到期日組合（Calendar / Diagonal / 錯期價差）受遠近月剩餘時間值與 IV 影響，已停用同到期固定盈虧上限及百分比止賺限價表；請改以分到期日情境與下方逐腿平倉方向操作。",
            "net_type": nt,
            "debit_mode": None,
            "target_scope_label": target_scope_label,
            "closing_action": "買返平倉（Buy to Close / Net Debit）" if nt == "CREDIT" else "賣出平倉（Sell to Close / Net Credit）",
            "closing_legs": closing_legs,
            "combo_close_summary": combo_close_summary,
            "tick_size": str(tick_size) if tick_size else None,
            "unbounded_or_no_width": True,
            "targets": [],
            "custom_net_profit_target": None,
            "live_summary": None,
            "disclaimer": "跨期組合不可套用同到期公式或固定百分比止賺價。",
        }

    # Issue A: Unified Close Calculation Object for S13 Collar (BUY_BACK_CALL_ONLY vs CLOSE_ALL_OPTIONS)
    if is_collar and not multi_expiry_eff:
        tick_missing = tick_size is None or tick_size <= ZERO
        cur_d = d_opt(current_close_price)
        if cm == "BUY_BACK_CALL_ONLY":
            # Closing ONLY Short Call -> ALWAYS Buy to Close (BTC) / Net Debit!
            combo_close_summary["close_cashflow_direction"] = "淨付平倉（Net Debit｜只買回 Short Call）"
            call_entry_d = d_opt(collar_short_call_entry_credit)
            put_entry_d = d_opt(collar_long_put_entry_debit)
            entry_consistency_note: Optional[str] = None
            if call_entry_d is not None and put_entry_d is not None:
                expected_combo_signed = call_entry_d - put_entry_d  # + = Credit, - = Debit
                entered_combo_signed = entry_d if nt == "CREDIT" else -entry_d
                if abs(expected_combo_signed - entered_combo_signed) > Decimal("0.01"):
                    entry_consistency_note = (
                        f"⚠️ 核對提示：賣 Call 實收（${q2(call_entry_d)}）與買 Put 成本（${q2(put_entry_d)}）之淨差額"
                        f"與整組開倉淨價（{'淨收' if nt == 'CREDIT' else '淨付'} ${q2(entry_d)}）不一致，請核對單腿成交價。"
                    )

            if call_entry_d is None or call_entry_d <= ZERO:
                # Cannot infer single-leg Call credit from whole combo Net Debit -> STOP single-leg ROI/P&L/targets,
                # KEEP verifiable buyback cost, BTC action, Net Debit direction & retained stock+Put!
                buyback_cf = -(cur_d * N) if (cur_d is not None and cur_d >= ZERO) else None
                close_price_invalid = cur_d is not None and cur_d < ZERO
                return {
                    "blocked": False,
                    "net_type": "CREDIT",
                    "debit_mode": None,
                    "single_leg_entry_missing": True,
                    "target_scope_label": target_scope_label,
                    "closing_action": "買返平倉（Buy to Close / Net Debit）",
                    "closing_legs": closing_legs,
                    "combo_close_summary": {
                        **combo_close_summary,
                        "entry_per_share_quote": None,
                        "entry_per_set_amount": None,
                        "entry_full_order_amount": None,
                    },
                    "tick_size": str(tick_size) if tick_size else None,
                    "unbounded_or_no_width": True,
                    "message": (
                        f"整組領口開倉淨價（{'淨收' if nt == 'CREDIT' else '淨付'} ${q2(entry_d)}）無法反推單獨賣出 Short Call 原先實收幾多權利金；"
                        "未填入「單獨賣 Call 實收權利金」前，已停止計算單腿回報率、單腿盈虧與止賺目標價，僅保留可核對之買回成本與 BTC 逐腿指示。"
                    ),
                    "targets": [],
                    "custom_net_profit_target": None,
                    "live_summary": {
                        "option_only_scope": True,
                        "entry_total_cashflow": None,
                        "entry_direction": "單獨賣出 Short Call 實收權利金（未填寫，無法由整組淨價反推）",
                        "current_close_price": str(q2(cur_d)) if (cur_d is not None and not close_price_invalid) else None,
                        "current_close_price_invalid": close_price_invalid,
                        "current_close_price_warning": "目前買回市價不可為負數。" if close_price_invalid else None,
                        "current_close_cost": str(q2(cur_d * N)) if buyback_cf is not None else None,
                        "current_close_cashflow": str(q2(buyback_cf)) if buyback_cf is not None else None,
                        "current_gross_pnl": None,
                        "current_net_pnl": None,
                        "current_profit_pct": None,
                        "current_gross_profit_pct": None,
                        "current_net_profit_pct": None,
                        "profit_pct_denominator": None,
                        "profit_pct_denominator_label": None,
                        "remaining_max_gross_profit": None,
                        "remaining_max_gross_profit_label": (
                            f"未計算（未填單獨賣 Call 實收；若現價 ${q2(cur_d)} 跌至 $0，最多可再節省買回成本 ${q2(cur_d * N)}，不等於總盈利）"
                            if (cur_d is not None and not close_price_invalid)
                            else "未計算（未填單獨賣 Call 實收權利金，無法推算尚餘期權毛利）"
                        ),
                        "max_potential_loss": None,
                        "stock_combo_simulated_max_loss": str(q2(max_potential_loss)) if max_potential_loss is not None else None,
                        "stock_combo_loss_note": (
                            f"整體 {retained_stock_shares} 股領口組合模擬最大毛虧為 ${q2(max_potential_loss)}（另列參考，非單獨買回 Call 成本）"
                            if max_potential_loss is not None
                            else None
                        ),
                    },
                    "disclaimer": "只買回 Short Call 屬 Buy to Close（Net Debit）；請填入單獨賣 Call 實收權利金後方計算該腿止賺限價與盈虧。",
                }

            # Explicit Short Call entry credit provided -> compute exact single-leg CREDIT BTC targets & P&L!
            C = call_entry_d
            max_gross = C * N
            rows_c: List[Dict[str, Any]] = []
            for p in targets:
                p_d = d(p)
                raw_limit = C * (Decimal("1") - p_d)
                if include_fees_in_target:
                    raw_limit = raw_limit - (F / N)
                reachable = raw_limit >= ZERO and p_d <= Decimal("1")
                if not reachable:
                    limit_price = None
                    rounded_note = "此目標無法在單腿權利金範圍內達成（買返上限低於 0）"
                elif tick_missing:
                    limit_price = None
                    rounded_note = "缺少核實價位單位，僅列未取整參考值"
                else:
                    limit_price = round_to_tick(raw_limit, tick_size, "FLOOR")
                    rounded_note = f"買回 Call 平倉按價位 {tick_size} 向下取整"
                total_cf = -(limit_price * N) if limit_price is not None else None
                est_net_pnl = ((C - limit_price) * N - F) if limit_price is not None else None
                rows_c.append({
                    "target_pct": str(q2(p_d * Decimal("100"))),
                    "mode": "CREDIT_PCT",
                    "target_gross_profit": str(q2(max_gross * p_d)),
                    "raw_limit_per_share": str(q4(raw_limit)),
                    "limit_price_per_share": str(limit_price) if limit_price is not None else None,
                    "total_close_cashflow": str(q2(total_cf)) if total_cf is not None else None,
                    "est_net_pnl_at_limit": str(q2(est_net_pnl)) if est_net_pnl is not None else None,
                    "reachable": reachable,
                    "rounding_note": rounded_note,
                })
            custom_c = None
            if target_net_profit_dollars is not None:
                raw_lim = C - (d(target_net_profit_dollars) + F) / N
                reachable = raw_lim >= ZERO
                lim = round_to_tick(raw_lim, tick_size, "FLOOR") if (reachable and not tick_missing) else None
                est_net_at_lim = ((C - lim) * N - F) if lim is not None else None
                custom_c = {
                    "target_net_profit": str(q2(target_net_profit_dollars)),
                    "raw_limit_per_share": str(q4(raw_lim)),
                    "limit_price_per_share": str(lim) if lim is not None else None,
                    "total_close_cashflow": str(q2(-(lim * N))) if lim is not None else None,
                    "est_net_pnl_at_limit": str(q2(est_net_at_lim)) if est_net_at_lim is not None else None,
                    "reachable": reachable,
                    "note": (f"按價位 {tick_size} 向下取整後反算單腿淨賺" if (reachable and not tick_missing) else "此目標無法在單腿權利金範圍內達成"),
                }
            close_price_invalid = cur_d is not None and cur_d < ZERO
            if cur_d is not None and not close_price_invalid:
                buyback_cf = -(cur_d * N)
                cur_gross = (C - cur_d) * N
                cur_net = cur_gross - F
                cur_gpct = q2((cur_gross / max_gross) * Decimal("100")) if max_gross > ZERO else None
                cur_npct = q2((cur_net / max_gross) * Decimal("100")) if max_gross > ZERO else None
                rem_max = max(ZERO, max_gross - cur_gross)
            else:
                buyback_cf = None
                cur_gross = None
                cur_net = None
                cur_gpct = None
                cur_npct = None
                rem_max = max_gross
            return {
                "blocked": False,
                "net_type": "CREDIT",
                "debit_mode": None,
                "single_leg_entry_missing": False,
                "entry_consistency_note": entry_consistency_note,
                "target_scope_label": f"計算對象：只買回 Short Call（Buy to Close / Net Debit｜按單腿實收 ${q2(C)} 計，保留正股及 Put 保護）",
                "closing_action": "買返平倉（Buy to Close / Net Debit）",
                "closing_legs": closing_legs,
                "combo_close_summary": {
                    **combo_close_summary,
                    "entry_per_share_quote": str(q2(C)),
                    "entry_per_set_amount": str(q2(C * d(multiplier))),
                    "entry_full_order_amount": str(q2(C * N)),
                },
                "tick_size": str(tick_size) if tick_size else None,
                "unbounded_or_no_width": False,
                "targets": rows_c,
                "custom_net_profit_target": custom_c,
                "live_summary": {
                    "option_only_scope": True,
                    "entry_total_cashflow": str(q2(max_gross)),
                    "entry_direction": f"單獨賣出 Short Call 實收權利金（${q2(C)}/股）",
                    "current_close_price": str(q2(cur_d)) if (cur_d is not None and not close_price_invalid) else None,
                    "current_close_price_invalid": close_price_invalid,
                    "current_close_price_warning": "目前買回市價不可為負數。" if close_price_invalid else None,
                    "current_close_cost": str(q2(cur_d * N)) if buyback_cf is not None else None,
                    "current_close_cashflow": str(q2(buyback_cf)) if buyback_cf is not None else None,
                    "current_gross_pnl": str(q2(cur_gross)) if cur_gross is not None else None,
                    "current_net_pnl": str(q2(cur_net)) if cur_net is not None else None,
                    "current_profit_pct": str(cur_gpct) if cur_gpct is not None else None,
                    "current_gross_profit_pct": str(cur_gpct) if cur_gpct is not None else None,
                    "current_net_profit_pct": str(cur_npct) if cur_npct is not None else None,
                    "profit_pct_denominator": str(q2(max_gross)),
                    "profit_pct_denominator_label": f"以單獨賣出 Short Call 毛收入 ${q2(max_gross)} 為分母",
                    "remaining_max_gross_profit": str(q2(rem_max)),
                    "remaining_max_gross_profit_label": f"${q2(rem_max)}",
                    "max_potential_loss": None,
                    "stock_combo_simulated_max_loss": str(q2(max_potential_loss)) if max_potential_loss is not None else None,
                    "stock_combo_loss_note": (
                        f"整體 {retained_stock_shares} 股領口組合模擬最大毛虧為 ${q2(max_potential_loss)}（另列參考，非單獨買回 Call 風險）"
                        if max_potential_loss is not None
                        else None
                    ),
                },
                "disclaimer": "只買回 Short Call 屬 Buy to Close（Net Debit），限價單不保證成交；正股及 Long Put 維持不變。",
            }

        # CLOSE_ALL_OPTIONS on Collar: closing STC Put + BTC Call can flip between Net Credit and Net Debit!
        put_cl = d_opt(collar_put_close_price)
        call_cl = d_opt(collar_call_close_price)
        open_opt_cf = (entry_d * N) if nt == "CREDIT" else -(entry_d * N)
        if put_cl is not None and call_cl is not None:
            if put_cl < ZERO or call_cl < ZERO:
                close_dir_label = "報價無效（平倉價不可為負數）"
                close_action_label = "平全部期權（STC Put ＋ BTC Call｜報價無效）"
                close_net_cf = None
                cur_gross = None
                cur_net = None
            else:
                close_net_cf = (put_cl - call_cl) * N  # + = Net Credit, - = Net Debit
                if close_net_cf > ZERO:
                    close_dir_label = f"淨收平倉（Net Credit｜賣 Put ${q2(put_cl)} − 買回 Call ${q2(call_cl)} = +${q2(put_cl - call_cl)}/股）"
                    close_action_label = "平全部期權（STC Put ＋ BTC Call｜按兩腿實價淨收 Net Credit）"
                elif close_net_cf < ZERO:
                    close_dir_label = f"淨付平倉（Net Debit｜賣 Put ${q2(put_cl)} − 買回 Call ${q2(call_cl)} = -${q2(call_cl - put_cl)}/股）"
                    close_action_label = "平全部期權（STC Put ＋ BTC Call｜按兩腿實價淨付 Net Debit）"
                else:
                    close_dir_label = "零淨收付平倉（Even $0.00）"
                    close_action_label = "平全部期權（STC Put ＋ BTC Call｜淨收付 $0.00）"
                cur_gross = open_opt_cf + close_net_cf
                cur_net = cur_gross - F
            combo_close_summary["close_cashflow_direction"] = close_dir_label
            return {
                "blocked": False,
                "net_type": "CREDIT" if (close_net_cf is not None and close_net_cf < ZERO) else "DEBIT",
                "debit_mode": None,
                "single_leg_entry_missing": False,
                "collar_two_leg_mode": True,
                "target_scope_label": target_scope_label,
                "closing_action": close_action_label,
                "closing_legs": closing_legs,
                "combo_close_summary": combo_close_summary,
                "tick_size": str(tick_size) if tick_size else None,
                "unbounded_or_no_width": True,
                "message": "領口平全部期權（同時 STC Put 與 BTC Call）之淨收付方向取決於兩腿實時報價差額，可能由淨收翻轉為淨付；已按實際兩腿報價計算總現金流與期權腿損益，不套用單向百分比限價表。",
                "targets": [],
                "custom_net_profit_target": None,
                "live_summary": {
                    "option_only_scope": True,
                    "entry_total_cashflow": str(q2(open_opt_cf)),
                    "entry_direction": "開倉兩腿期權淨收（Net Credit）" if nt == "CREDIT" else "開倉兩腿期權淨付（Net Debit）",
                    "current_close_price": str(q2(put_cl - call_cl)) if close_net_cf is not None else None,
                    "current_close_price_invalid": close_net_cf is None,
                    "current_close_price_warning": "兩腿平倉價不可為負數。" if close_net_cf is None else None,
                    "current_close_cost": str(q2(abs(close_net_cf))) if close_net_cf is not None else None,
                    "current_close_cashflow": str(q2(close_net_cf)) if close_net_cf is not None else None,
                    "current_gross_pnl": str(q2(cur_gross)) if cur_gross is not None else None,
                    "current_net_pnl": str(q2(cur_net)) if cur_net is not None else None,
                    "current_profit_pct": None,
                    "current_gross_profit_pct": None,
                    "current_net_profit_pct": None,
                    "profit_pct_denominator": None,
                    "profit_pct_denominator_label": "領口兩腿平倉方向可翻轉，請直接核對兩腿實收實付金額",
                    "remaining_max_gross_profit": None,
                    "remaining_max_gross_profit_label": "未計算（領口全平兩腿淨價方向可翻轉，未建單向上限模型）",
                    "max_potential_loss": None,
                    "stock_combo_simulated_max_loss": str(q2(max_potential_loss)) if max_potential_loss is not None else None,
                    "stock_combo_loss_note": (
                        f"整體 {retained_stock_shares} 股領口組合模擬最大毛虧為 ${q2(max_potential_loss)}（另列參考，非單獨平期權風險）"
                        if max_potential_loss is not None
                        else None
                    ),
                },
                "disclaimer": "領口全平期權後保留正股將失去下方 Put 保護；實際成交以券商實時兩腿 Bid/Ask 為準。",
            }

        # CLOSE_ALL_OPTIONS without 2-leg prices -> do NOT guess closing net direction solely from opening net_type!
        combo_close_summary["close_cashflow_direction"] = "視乎賣出 Put 與買回 Call 之實際報價差額（淨收 Net Credit 或淨付 Net Debit 皆可能，不可只由開倉方向推斷）"
        return {
            "blocked": False,
            "net_type": nt,
            "debit_mode": None,
            "single_leg_entry_missing": False,
            "collar_two_leg_mode": True,
            "target_scope_label": target_scope_label,
            "closing_action": "平全部期權（STC Put ＋ BTC Call｜收付方向視兩腿實價而定）",
            "closing_legs": closing_legs,
            "combo_close_summary": combo_close_summary,
            "tick_size": str(tick_size) if tick_size else None,
            "unbounded_or_no_width": True,
            "message": "領口策略同時包含長 Put 與短 Call，全平兩腿期權時淨價可能跨過 $0 而在淨收與淨付之間翻轉，因此不套用單向百分比限價表。請於上方填入「賣出 Put 平倉價」與「買回 Call 平倉價」以按兩腿實價核對平倉淨收付。",
            "targets": [],
            "custom_net_profit_target": None,
            "live_summary": {
                "option_only_scope": True,
                "entry_total_cashflow": str(q2(open_opt_cf)),
                "entry_direction": "開倉兩腿期權淨收（Net Credit）" if nt == "CREDIT" else "開倉兩腿期權淨付（Net Debit）",
                "current_close_price": None,
                "current_close_price_invalid": False,
                "current_close_price_warning": None,
                "current_close_cost": None,
                "current_close_cashflow": None,
                "current_gross_pnl": None,
                "current_net_pnl": None,
                "current_profit_pct": None,
                "current_gross_profit_pct": None,
                "current_net_profit_pct": None,
                "profit_pct_denominator": None,
                "profit_pct_denominator_label": None,
                "remaining_max_gross_profit": None,
                "remaining_max_gross_profit_label": "未計算（領口全平兩腿淨價方向可翻轉，未建單向上限模型）",
                "max_potential_loss": None,
                "stock_combo_simulated_max_loss": str(q2(max_potential_loss)) if max_potential_loss is not None else None,
                "stock_combo_loss_note": (
                    f"整體 {retained_stock_shares} 股領口組合模擬最大毛虧為 ${q2(max_potential_loss)}（另列參考，非單獨平期權風險）"
                    if max_potential_loss is not None
                    else None
                ),
            },
            "disclaimer": "領口全平期權後保留正股將失去下方 Put 保護；請填寫兩腿平倉報價核對淨收付。",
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

        option_only_scope = len(stk_legs) > 0
        opt_max_pot_loss = None if option_only_scope else (str(q2(pot_loss)) if pot_loss is not None else None)
        stock_combo_sim_loss = str(q2(pot_loss)) if (option_only_scope and pot_loss is not None) else None

        # Denominator definition (Issue 10)
        if nt == "CREDIT":
            denom = entry_d * N
            denom_label = f"以開倉毛收入 ${q2(denom)} 為分母"
        elif dm == "MAX_PROFIT_PCT" and max_gross_opt is not None and max_gross_opt > ZERO:
            denom = max_gross_opt
            denom_label = f"以到期最大毛利 ${q2(denom)} 為分母"
        else:
            denom = entry_d * N
            denom_label = f"以開倉權利金成本 ${q2(denom)} 為分母"

        # Issue 05: Validate current_close_price against negative or > standard spread width
        close_price_invalid = False
        close_price_warning: Optional[str] = None
        if cur_d is not None:
            if cur_d < ZERO:
                close_price_invalid = True
                close_price_warning = f"目前平倉市價（${q2(cur_d)}）不可為負數，已暫停用作達標／浮盈依據。"
            elif width is not None and width > ZERO and cur_d > width:
                close_price_invalid = True
                close_price_warning = f"目前平倉市價（${q2(cur_d)}）超出標準價差／合約上限闊度（${q2(width)}），已暫停用作達標／浮盈判斷依據，請核對是否殘留舊報價或填錯單位！"

        is_genuinely_unbounded_long = (
            nt == "DEBIT"
            and len(stk_legs) == 0
            and any(l.get("right") == "CALL" and l.get("side") == "BUY" for l in opt_legs)
            and not any(l.get("right") == "CALL" and l.get("side") == "SELL" for l in opt_legs)
        )
        unbounded_or_uncomputed_label = (
            "理論無上限（買方看升上行無固定上限）"
            if is_genuinely_unbounded_long
            else "未計算（無固定同到期單向毛利上限）"
        )

        if cur_d is None or close_price_invalid:
            return {
                "option_only_scope": option_only_scope,
                "entry_total_cashflow": str(q2(entry_cf)),
                "entry_direction": "開倉實收期權金（Net Credit）" if nt == "CREDIT" else "開倉實付期權金（Net Debit）",
                "current_close_price": str(q2(cur_d)) if cur_d is not None else None,
                "current_close_price_invalid": close_price_invalid,
                "current_close_price_warning": close_price_warning,
                "current_close_cost": None,
                "current_gross_pnl": None,
                "current_net_pnl": None,
                "current_profit_pct": None,
                "current_gross_profit_pct": None,
                "current_net_profit_pct": None,
                "profit_pct_denominator": str(q2(denom)) if denom is not None else None,
                "profit_pct_denominator_label": denom_label,
                "remaining_max_gross_profit": str(q2(max_gross_opt)) if max_gross_opt is not None else None,
                "remaining_max_gross_profit_label": f"${q2(max_gross_opt)}" if max_gross_opt is not None else unbounded_or_uncomputed_label,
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

        cur_gross_pct = q2((cur_gross / denom) * Decimal("100")) if (denom is not None and denom > ZERO) else None
        cur_net_pct = q2((cur_net / denom) * Decimal("100")) if (denom is not None and denom > ZERO) else None
        rem_max = max(ZERO, max_gross_opt - cur_gross) if max_gross_opt is not None else None
        return {
            "option_only_scope": option_only_scope,
            "entry_total_cashflow": str(q2(entry_cf)),
            "entry_direction": "開倉實收期權金（Net Credit）" if nt == "CREDIT" else "開倉實付期權金（Net Debit）",
            "current_close_price": str(q2(cur_d)),
            "current_close_price_invalid": False,
            "current_close_price_warning": None,
            "current_close_cost": str(q2(close_cost)),
            "current_gross_pnl": str(q2(cur_gross)),
            "current_net_pnl": str(q2(cur_net)),
            "current_profit_pct": str(cur_gross_pct) if cur_gross_pct is not None else None,
            "current_gross_profit_pct": str(cur_gross_pct) if cur_gross_pct is not None else None,
            "current_net_profit_pct": str(cur_net_pct) if cur_net_pct is not None else None,
            "profit_pct_denominator": str(q2(denom)) if denom is not None else None,
            "profit_pct_denominator_label": denom_label,
            "remaining_max_gross_profit": str(q2(rem_max)) if rem_max is not None else None,
            "remaining_max_gross_profit_label": f"${q2(rem_max)}" if rem_max is not None else unbounded_or_uncomputed_label,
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
            est_net_at_lim = ((C - lim) * N - F) if lim is not None else None
            custom_dollar_row = {
                "target_net_profit": str(q2(target_net_profit_dollars)),
                "raw_limit_per_share": str(q4(raw_lim)),
                "limit_price_per_share": str(lim) if lim is not None else None,
                "total_close_cashflow": str(q2(-(lim * N))) if lim is not None else None,
                "est_net_pnl_at_limit": str(q2(est_net_at_lim)) if est_net_at_lim is not None else None,
                "reachable": reachable,
                "note": (f"按價位 {tick_size} 向下取整後反算淨賺" if (reachable and not tick_missing) else ("缺少核實價位單位，僅列未取整參考值" if reachable else "此目標無法在標準到期收益範圍內達成")),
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

    # DEBIT branch (supports Mode A COST_ROI & Mode B MAX_PROFIT_PCT, plus independent custom net dollar target!)
    D = entry_d
    has_width = width is not None and width > ZERO
    W = d(width) if has_width else None

    # Issue 09 & 11: Compute custom net dollar target INDEPENDENTLY of Mode A/B and recompute est_net from rounded limit!
    custom_dollar_row = None
    if target_net_profit_dollars is not None:
        raw_lim = D + (d(target_net_profit_dollars) + F) / N
        reachable = (W is None) or (raw_lim <= W)
        lim = round_to_tick(raw_lim, tick_size, "CEIL") if (reachable and not tick_missing) else None
        if lim is not None and W is not None and lim > W:
            reachable = False
            lim = None
        est_net_at_lim = ((lim - D) * N - F) if lim is not None else None
        custom_dollar_row = {
            "target_net_profit": str(q2(target_net_profit_dollars)),
            "raw_limit_per_share": str(q4(raw_lim)),
            "limit_price_per_share": str(lim) if lim is not None else None,
            "total_close_cashflow": str(q2(lim * N)) if lim is not None else None,
            "est_net_pnl_at_limit": str(q2(est_net_at_lim)) if est_net_at_lim is not None else None,
            "reachable": reachable,
            "note": (f"按價位 {tick_size} 向上取整後反算淨賺" if (reachable and not tick_missing) else ("缺少核實價位單位，僅列未取整參考值" if reachable else "此目標無法在標準到期收益範圍內達成")),
        }

    if not has_width and dm == "MAX_PROFIT_PCT":
        # No fixed width (e.g., Long Call) -> cannot compute % of max expiry profit,
        # BUT custom_net_profit_target & COST_ROI still work cleanly!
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
            "message": "此結構上行沒有固定最大毛利，無法以「到期最大盈利比例」推算百分比止盈價；可直接於上方「自訂目標淨賺 ($)」輸入金額（獨立於 A/B 模式）或切換至「模式 A：按開倉成本回報率」。",
            "targets": [],
            "custom_net_profit_target": custom_dollar_row,
            "debit_modes_comparison": {"COST_ROI": roi_rows, "MAX_PROFIT_PCT": []},
            "mode_explanation": {
                "COST_ROI": "模式 A（按開倉成本回報率）：Target = D × (1 + 目標%)，以投入權利金 D 為分母。",
                "MAX_PROFIT_PCT": "模式 B（按到期最大盈利比例）：Target = D + (W − D) × 目標%，需有固定到期上限 W（如垂直價差或 Long Put 之行使價 K）。",
            },
            "live_summary": _build_live_summary(None),
            "disclaimer": "限價單不保證成交。",
        }

    max_gross = ((W - D) * N) if W is not None else None
    rows_max_profit = _compute_debit_rows(D, W, N, F, targets, include_fees_in_target, tick_size, "MAX_PROFIT_PCT") if has_width else []
    rows_cost_roi = _compute_debit_rows(D, W, N, F, targets, include_fees_in_target, tick_size, "COST_ROI")
    active_rows = rows_cost_roi if dm == "COST_ROI" else rows_max_profit

    return {
        "blocked": False,
        "net_type": "DEBIT",
        "debit_mode": dm,
        "target_scope_label": target_scope_label,
        "closing_action": "賣出平倉（Sell to Close / Net Credit）",
        "closing_legs": closing_legs,
        "combo_close_summary": combo_close_summary,
        "tick_size": str(tick_size) if tick_size else None,
        "unbounded_or_no_width": False,
        "targets": active_rows,
        "debit_modes_comparison": {
            "COST_ROI": rows_cost_roi,
            "MAX_PROFIT_PCT": rows_max_profit,
        },
        "mode_explanation": {
            "COST_ROI": "模式 A（按開倉成本回報率）：Target = D × (1 + 目標%)，即收回成本再賺成本的指定百分比；若超過到期上限 W 會標示無法達成。",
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


def compute_portfolio_greeks(
    legs: List[Dict[str, Any]],
    sets: Decimal,
    greeks_input: Dict[str, Any],
) -> Dict[str, Any]:
    """Issue 12: Strictly distinguish Single-Leg Unit Model Value vs Full Multi-Leg Portfolio Delta.
    - Single-leg input on a multi-leg combo ONLY reports single-leg per-unit model value (`SINGLE_LEG_UNIT_ONLY`),
      NEVER pretends to be portfolio Delta, NEVER zeroes missing legs or copies leg 1.
    - Full portfolio Delta is computed ONLY when ALL option legs have complete Spot, Strike, DTE, and IV,
      summing side * unit_delta * ratio * multiplier * sets + stock shares.
    """
    opt_legs = [l for l in legs if l.get("asset_class", "OPTION") == "OPTION"]
    stk_legs = [l for l in legs if l.get("asset_class") == "STOCK" or l.get("right") == "STOCK"]
    sets_f = float(d(sets, Decimal("1")))

    spot = float(greeks_input["spot"]) if greeks_input.get("spot") not in (None, "") else None
    dte = float(greeks_input["dte"]) if greeks_input.get("dte") not in (None, "") else None
    rate = float(greeks_input["rate"]) if greeks_input.get("rate") not in (None, "") else 0.045
    leg_ivs = greeks_input.get("leg_ivs")
    leg_dtes = greeks_input.get("leg_dtes")

    # Path A: Explicit per-leg IVs supplied for full portfolio Delta calculation
    if isinstance(leg_ivs, list) and len(opt_legs) > 0:
        if len(leg_ivs) != len(opt_legs) or spot is None or spot <= 0:
            return {
                "available": False,
                "scope": "INCOMPLETE_PORTFOLIO",
                "portfolio_delta_available": False,
                "portfolio_delta": None,
                "reason": "組合逐腿 Greeks 輸入不完整（需齊備現價及每一條期權腿的 IV 與 DTE），系統不以 0 或第一腿代替組合 Delta。",
                "delta": None,
                "abs_delta": None,
                "gamma": None,
                "theta_daily": None,
                "vega_1pct": None,
                "rho_1pct": None,
            }
        breakdown = []
        tot_delta = 0.0
        tot_gamma = 0.0
        tot_theta = 0.0
        tot_vega = 0.0
        tot_rho = 0.0
        extreme_warn = None
        for idx, leg in enumerate(opt_legs):
            raw_iv = leg_ivs[idx]
            raw_dte = leg_dtes[idx] if (isinstance(leg_dtes, list) and idx < len(leg_dtes) and leg_dtes[idx] not in (None, "")) else dte
            if raw_iv in (None, "") or raw_dte in (None, ""):
                return {
                    "available": False,
                    "scope": "INCOMPLETE_PORTFOLIO",
                    "portfolio_delta_available": False,
                    "portfolio_delta": None,
                    "reason": f"第 {idx + 1} 條期權腿缺少 IV 或 DTE，系統不會當 0 或套用第一腿，暫不計算組合總 Delta。",
                    "delta": None,
                    "abs_delta": None,
                    "gamma": None,
                    "theta_daily": None,
                    "vega_1pct": None,
                    "rho_1pct": None,
                }
            g_leg = compute_greeks(
                right=str(leg.get("right", "PUT")),
                spot=spot,
                strike=float(d(leg.get("strike", 0))),
                dte=float(raw_dte),
                iv=float(raw_iv),
                rate=rate,
                side=str(leg.get("side", "BUY")),
            )
            if not g_leg["available"]:
                return {
                    **g_leg,
                    "scope": "INCOMPLETE_PORTFOLIO",
                    "portfolio_delta_available": False,
                    "portfolio_delta": None,
                }
            if g_leg.get("extreme_iv_warning") and not extreme_warn:
                extreme_warn = g_leg["extreme_iv_warning"]
            ratio_f = float(d(leg.get("ratio", 1)))
            mult_f = float(d(leg.get("multiplier", 100)))
            scale = ratio_f * mult_f * sets_f
            leg_pos_delta = round(g_leg["delta"] * scale, 2)
            tot_delta += g_leg["delta"] * scale
            tot_gamma += g_leg["gamma"] * scale
            tot_theta += g_leg["theta_daily"] * scale
            tot_vega += g_leg["vega_1pct"] * scale
            tot_rho += g_leg["rho_1pct"] * scale
            breakdown.append({
                "label": f"{'買入' if leg.get('side') == 'BUY' else '賣出'} {leg.get('strike')}{str(leg.get('right', ''))[:1]} × {int(ratio_f * sets_f)} 張",
                "unit_delta": g_leg["delta"],
                "position_delta": leg_pos_delta,
                "iv": float(raw_iv),
                "dte": float(raw_dte),
            })

        for stk in stk_legs:
            s_sign = 1.0 if stk.get("side", "BUY") == "BUY" else -1.0
            s_qty = float(d(stk.get("ratio", 100)) * d(stk.get("multiplier", 1))) * sets_f
            stk_delta = round(s_sign * s_qty, 2)
            tot_delta += s_sign * s_qty
            breakdown.append({
                "label": f"{'正股持有' if s_sign > 0 else '賣空正股'} {int(s_qty)} 股",
                "unit_delta": 1.0 if s_sign > 0 else -1.0,
                "position_delta": stk_delta,
                "iv": None,
                "dte": None,
            })

        return {
            "available": True,
            "scope": "FULL_PORTFOLIO",
            "scope_label": f"完整組合總 Greeks（已按全部 {len(legs)} 條腿方向、乘數、{int(sets_f) if sets_f == int(sets_f) else sets_f} 組及正股合計）",
            "portfolio_delta_available": True,
            "portfolio_delta": round(tot_delta, 2),
            "portfolio_gamma": round(tot_gamma, 4),
            "portfolio_theta_daily": round(tot_theta, 2),
            "portfolio_vega_1pct": round(tot_vega, 2),
            "portfolio_rho_1pct": round(tot_rho, 2),
            "leg_breakdown": breakdown,
            "extreme_iv_warning": extreme_warn,
            "delta": breakdown[0]["unit_delta"] if breakdown else None,
            "abs_delta": round(abs(breakdown[0]["unit_delta"]), 4) if breakdown else None,
            "gamma": round(tot_gamma, 4),
            "theta_daily": round(tot_theta, 2),
            "vega_1pct": round(tot_vega, 2),
            "rho_1pct": round(tot_rho, 2),
            "note": "組合總 Delta 以全倉股數當量計（已乘組數、比例及合約乘數，並計入正股）；屬 Black-Scholes 理論估算，不可當作保證勝率。",
        }

    # Path B: Single-leg reference inputs (`spot`, `strike`, `dte`, `iv`)
    strike = float(greeks_input["strike"]) if greeks_input.get("strike") not in (None, "") else None
    iv = float(greeks_input["iv"]) if greeks_input.get("iv") not in (None, "") else None
    base = compute_greeks(
        right=greeks_input.get("right", opt_legs[0].get("right", "PUT") if opt_legs else "PUT"),
        spot=spot,
        strike=strike,
        dte=dte,
        iv=iv,
        rate=rate,
        side=greeks_input.get("side", opt_legs[0].get("side", "BUY") if opt_legs else "BUY"),
    )
    if not base["available"]:
        return {
            **base,
            "scope": "UNAVAILABLE",
            "portfolio_delta_available": False,
            "portfolio_delta": None,
        }

    if len(legs) == 1 and len(opt_legs) == 1:
        l0 = opt_legs[0]
        scale = float(d(l0.get("ratio", 1)) * d(l0.get("multiplier", 100))) * sets_f
        pos_delta = round(base["delta"] * scale, 2)
        return {
            **base,
            "scope": "SINGLE_LEG_UNIT_AND_POSITION",
            "scope_label": "單腿每單位模型值 ＋ 單腿總持倉 Delta（買賣正負號已由程式按方向處理）",
            "portfolio_delta_available": True,
            "portfolio_delta": pos_delta,
            "leg_breakdown": [{
                "label": f"{'買入' if l0.get('side') == 'BUY' else '賣出'} {l0.get('strike')}{str(l0.get('right', ''))[:1]} × {int(float(d(l0.get('ratio', 1))) * sets_f)} 張",
                "unit_delta": base["delta"],
                "position_delta": pos_delta,
                "iv": iv,
                "dte": dte,
            }],
        }

    # Multi-leg strategy with ONLY single-leg input -> NEVER label as Portfolio Delta!
    return {
        **base,
        "scope": "SINGLE_LEG_UNIT_ONLY",
        "scope_label": f"僅單腿每單位模型值（非組合總 Delta；組合共 {len(legs)} 條腿，尚欠逐腿 IV 資料）",
        "portfolio_delta_available": False,
        "portfolio_delta": None,
        "portfolio_unavailable_reason": "尚欠完整逐腿 IV 資料，以下數值僅代表單腿每單位模型值，絕不代表整個組合的持倉 Delta（系統不會把缺失腿當 0 或直接套用第一腿）。",
    }
