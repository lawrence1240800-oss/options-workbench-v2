from __future__ import annotations

import json
import sqlite3
import uuid
from decimal import Decimal, ROUND_FLOOR
from typing import Any, Callable, Dict, List, Optional

from . import pools241
from .ledger import compute_book_cash, compute_unrealized_summary
from .money import ZERO, current_ny_date, d, d_opt, format_utc, now_utc, ny_week_start_for_date, q2


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def create_capital_pool(
    conn: sqlite3.Connection,
    account_id: str,
    name: str,
    initial_capital: Decimal,
    pool_mode: str = "INDEPENDENT",
    basis_mode: str = "FIXED",
    cash_buffer: Decimal = ZERO,
    allocation_pct: Decimal = Decimal("1.0"),
    weekly_limit_pct: Optional[Decimal] = None,
    parent_pool_id: Optional[str] = None,
    template_code: str = "CUSTOM",
    max_single_trade_amount: Optional[Decimal] = None,
    max_single_trade_pct: Optional[Decimal] = None,
    max_symbol_concentration_pct: Optional[Decimal] = None,
    max_expiry_concentration_pct: Optional[Decimal] = None,
    assignment_reserve_target: Optional[Decimal] = None,
    min_shares_floor: Optional[Dict[str, int]] = None,
    allow_auto_bear_call: bool = False,
    is_demo_template: bool = False,
    pool_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Create a capital pool with strict guardrails against duplicate principal allocation."""
    if not getattr(conn, "raw", None) and isinstance(conn,sqlite3.Connection) and not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    name=pools241.check_name(conn,account_id,name)
    pools241.limits(max_single_trade_amount,max_single_trade_pct,weekly_limit_pct)
    pools241.number(initial_capital)
    pools241.number(cash_buffer)
    pools241.number(allocation_pct,6,maximum=1)
    if parent_pool_id:
        if pools241.pool(conn,account_id,parent_pool_id)["parent_pool_id"]:
            raise ValueError("不可建立多層共用子池")
    pm = pool_mode.upper()
    bm = basis_mode.upper()
    alloc_pct = d(allocation_pct)
    if alloc_pct <= ZERO or alloc_pct > Decimal("1"):
        raise ValueError("分配比例必須介乎 0 與 1（100%）之間")
    init_cap = q2(initial_capital)
    buf = q2(cash_buffer)
    if init_cap < ZERO or buf < ZERO:
        raise ValueError("本金及現金緩衝不可為負數")
    if buf > init_cap and not parent_pool_id:
        raise ValueError("固定現金緩衝不可超過本金")

    # Guard against shared parent pool over-allocation (T15: 同本金重複分池阻止)
    if parent_pool_id:
        parent = conn.execute("SELECT * FROM capital_pools WHERE id = ?", (parent_pool_id,)).fetchone()
        if not parent:
            raise ValueError(f"Parent pool not found: {parent_pool_id}")
        if pm != "SHARED":
            raise ValueError("子資金池必須設為 SHARED 共用模式")
        siblings = conn.execute(
            "SELECT allocation_pct, template_code FROM capital_pools WHERE parent_pool_id = ?",
            (parent_pool_id,),
        ).fetchall()
        existing_pct = sum((d(s["allocation_pct"]) for s in siblings if pools241.active(s)), ZERO)
        if existing_pct + alloc_pct > Decimal("1.0"):
            raise ValueError(
                f"重複分池阻止：母池「{parent['name']}」現已分配 {q2(existing_pct * 100)}%，"
                f"再分配 {q2(alloc_pct * 100)}% 將超過母池 100% 可分額！不可為同一筆本金建立兩個副本。"
            )
        # Child inherits parent's initial_capital & buffer reference (never duplicates principal!)
        init_cap = ZERO
        buf = ZERO
    else:
        # Also guard against creating duplicate SHARED top-level pools claiming >100% of same account principal if pool_mode == SHARED without parent
        if pm == "SHARED":
            existing_shared = conn.execute(
                "SELECT id, name, allocation_pct, template_code FROM capital_pools WHERE account_id = ? AND pool_mode = 'SHARED' AND parent_pool_id IS NULL",
                (account_id,),
            ).fetchall()
            if existing_shared:
                used_pct = sum((d(r["allocation_pct"]) for r in existing_shared if pools241.active(r)), ZERO)
                if used_pct + alloc_pct > Decimal("1.0"):
                    raise ValueError(
                        f"重複分池阻止：共用資金池累計比例 {q2((used_pct + alloc_pct) * 100)}% 超過 100%！"
                    )

    pid = pool_id or _uid("POOL")
    ts = format_utc(now_utc())
    conn.execute(
        """
        INSERT INTO capital_pools (
            id, account_id, name, template_code, parent_pool_id, pool_mode, basis_mode,
            initial_capital, cash_buffer, allocation_pct, weekly_limit_pct,
            max_single_trade_amount, max_single_trade_pct,
            max_symbol_concentration_pct, max_expiry_concentration_pct,
            assignment_reserve_target, min_shares_floor_json,
            allow_auto_bear_call, is_demo_template, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            pid,
            account_id,
            name,
            template_code,
            parent_pool_id,
            pm,
            bm,
            str(init_cap),
            str(buf),
            str(alloc_pct),
            str(d(weekly_limit_pct)) if weekly_limit_pct is not None else None,
            str(q2(max_single_trade_amount)) if max_single_trade_amount is not None else None,
            str(d(max_single_trade_pct)) if max_single_trade_pct is not None else None,
            str(d(max_symbol_concentration_pct)) if max_symbol_concentration_pct is not None else None,
            str(d(max_expiry_concentration_pct)) if max_expiry_concentration_pct is not None else None,
            str(q2(assignment_reserve_target)) if assignment_reserve_target is not None else None,
            json.dumps(min_shares_floor or {}, ensure_ascii=False),
            1 if allow_auto_bear_call else 0,
            1 if is_demo_template else 0,
            ts,
        ),
    )
    conn.commit()
    return dict(conn.execute("SELECT * FROM capital_pools WHERE id = ?", (pid,)).fetchone())


def create_old_sheet_templates(
    conn: sqlite3.Connection,
    account_id: str,
    lazy_capital: Decimal = Decimal("100000"),
    advanced_capital: Decimal = Decimal("100000"),
    basis_mode: str = "FIXED",
    is_demo_template: bool = True,
) -> Dict[str, Any]:
    """Create the Old Excel Sheet (Lawrence_Options_USD.xlsx「資金與SOP」) independent pool templates:
    - Lazy Version ($100,000 demo default, editable): Main 50% (weekly 12.5%) / Defense 50% (no auto Bear Call)
    - Advanced Version ($100,000 demo default, editable): Bull Put 60% / Bear Call 40%
    Two strategies are INDEPENDENT principals and NEVER borrow from each other!
    """
    lazy_parent = create_capital_pool(
        conn,
        account_id=account_id,
        name="懶人版母池（獨立本金｜示範可改）",
        initial_capital=lazy_capital,
        pool_mode="INDEPENDENT",
        basis_mode=basis_mode,
        allocation_pct=Decimal("1.0"),
        template_code="LAZY_PARENT",
        is_demo_template=is_demo_template,
    )
    lazy_main = create_capital_pool(
        conn,
        account_id=account_id,
        name="懶人版｜主池 Bull Put (50%)",
        initial_capital=ZERO,
        pool_mode="SHARED",
        basis_mode=basis_mode,
        allocation_pct=Decimal("0.50"),
        weekly_limit_pct=Decimal("0.125"),
        parent_pool_id=lazy_parent["id"],
        template_code="LAZY_MAIN",
        allow_auto_bear_call=False,
        is_demo_template=is_demo_template,
    )
    lazy_defense = create_capital_pool(
        conn,
        account_id=account_id,
        name="懶人版｜應對池 (50%｜不自動開 Bear Call)",
        initial_capital=ZERO,
        pool_mode="SHARED",
        basis_mode=basis_mode,
        allocation_pct=Decimal("0.50"),
        parent_pool_id=lazy_parent["id"],
        template_code="LAZY_DEFENSE",
        allow_auto_bear_call=False,
        is_demo_template=is_demo_template,
    )

    adv_parent = create_capital_pool(
        conn,
        account_id=account_id,
        name="進階版母池（獨立本金｜示範可改）",
        initial_capital=advanced_capital,
        pool_mode="INDEPENDENT",
        basis_mode=basis_mode,
        allocation_pct=Decimal("1.0"),
        template_code="ADV_PARENT",
        is_demo_template=is_demo_template,
    )
    adv_bp = create_capital_pool(
        conn,
        account_id=account_id,
        name="進階版｜Bull Put 池 (60%)",
        initial_capital=ZERO,
        pool_mode="SHARED",
        basis_mode=basis_mode,
        allocation_pct=Decimal("0.60"),
        parent_pool_id=adv_parent["id"],
        template_code="ADV_BULL_PUT",
        is_demo_template=is_demo_template,
    )
    adv_bc = create_capital_pool(
        conn,
        account_id=account_id,
        name="進階版｜Bear Call 池 (40%)",
        initial_capital=ZERO,
        pool_mode="SHARED",
        basis_mode=basis_mode,
        allocation_pct=Decimal("0.40"),
        parent_pool_id=adv_parent["id"],
        template_code="ADV_BEAR_CALL",
        allow_auto_bear_call=True,
        is_demo_template=is_demo_template,
    )

    return {
        "lazy_parent": lazy_parent,
        "lazy_main": lazy_main,
        "lazy_defense": lazy_defense,
        "adv_parent": adv_parent,
        "adv_bull_put": adv_bp,
        "adv_bear_call": adv_bc,
        "note": "舊表範本 US$100,000 僅為可修改示範值，不代表真倉資金；懶人版與進階版各自獨立核算，互不借用。",
    }


def calculate_trade_reserve(
    trade: Any,
    legs: List[Dict[str, Any]],
    remaining_sets: Decimal,
    open_lots: List[Any],
    covered_stock_shares_available: Decimal = ZERO,
) -> Dict[str, Any]:
    """Conservative reserve rules (Section 4):
    - Credit Vertical Spread (S04/S09): full width * mult * remaining_sets (NO premium deduction).
    - Same-expiry Credit Iron Condor (S10): wider wing * mult * remaining_sets.
    - Debit Spread / Long Call / Long Put / Long Straddle: open net debit outlay (fees listed separately, not double-deducted).
    - Cash-Secured Put (S02/SHORT_PUT): strike * mult * remaining_sets.
    - Stock lot: unsold cost basis recorded once.
    - Covered Call: locks deliverable shares, does NOT deduct stock principal again.
    - Uncovered Short Call / multi-expiry / non-standard / split-leg: marks risk gap, requires broker margin check, NEVER shows 0 risk!
    """
    rem = d(remaining_sets)
    if rem <= ZERO:
        return {
            "reserve_amount": ZERO,
            "worst_loss_with_fees": ZERO,
            "risk_gap": False,
            "formula": "已全部平倉，預留 $0.00",
        }

    strat = trade["strategy_code"]
    opt_legs = [l for l in legs if l.get("asset_class", "OPTION") == "OPTION"]
    stk_legs = [l for l in legs if l.get("asset_class") == "STOCK" or l.get("right") == "STOCK"]

    # Check non-standard or multi-expiry
    non_standard = any(l.get("is_standard") == 0 or l.get("is_standard") is False for l in opt_legs)
    expiries = {l.get("expiry") for l in opt_legs if l.get("expiry")}

    # Compute remaining open signed cashflow & unallocated open fee from open lots
    rem_open_cf = ZERO
    rem_open_fee = ZERO
    for lot in open_lots:
        lq = d(lot["open_qty"])
        lr = d(lot["remaining_qty"])
        if lq > ZERO and lr > ZERO:
            rem_open_cf += q2(d(lot["open_signed_cashflow"]) * lr / lq)
            rem_open_fee += d(lot["unallocated_fee"])

    # Stock-only holding (e.g., Wheel assigned stock)
    if not opt_legs and stk_legs:
        basis = sum((d(lot["adjusted_cost_basis"] or abs(d(lot["open_signed_cashflow"]))) * d(lot["remaining_qty"]) / d(lot["open_qty"]) for lot in open_lots if d(lot["open_qty"]) > ZERO), ZERO)
        return {
            "reserve_amount": q2(basis),
            "worst_loss_with_fees": q2(basis + rem_open_fee),
            "risk_gap": False,
            "formula": f"持股未售成本（記一次）= ${q2(basis)}",
        }

    mult = d(opt_legs[0].get("multiplier", 100)) if opt_legs else Decimal("100")

    if non_standard:
        known = max(ZERO, -rem_open_cf)
        return {
            "reserve_amount": q2(known),
            "worst_loss_with_fees": None,
            "risk_gap": True,
            "gap_reason": "非標準／調整合約：僅列已知支出，須核對券商保證金，不可用普通價差推算。",
            "formula": f"非標準合約已知支出 ${q2(known)}＋券商保證金待核對",
        }

    # Credit Vertical Spread (S04 Bull Put, S09 Bear Call)
    if strat in ("S04", "S09") and len(opt_legs) == 2 and len(expiries) <= 1:
        W = abs(d(opt_legs[0]["strike"]) - d(opt_legs[1]["strike"]))
        reserve = q2(W * mult * rem)
        # Worst loss = (W - net_credit) * mult * rem + unallocated open fees = reserve - rem_open_cf + rem_open_fee
        worst_loss = q2(reserve - rem_open_cf + rem_open_fee)
        return {
            "reserve_amount": reserve,
            "worst_loss_with_fees": worst_loss,
            "risk_gap": False,
            "formula": f"完整闊度 {W} × 乘數 {mult} × {rem} 組 = ${reserve}（保守不扣權利金）；理論最壞虧損連開倉費 = ${worst_loss}",
        }

    # Same-expiry Credit Iron Condor (S10)
    if strat == "S10" and len(opt_legs) == 4 and len(expiries) <= 1:
        puts = sorted([d(l["strike"]) for l in opt_legs if l["right"] == "PUT"])
        calls = sorted([d(l["strike"]) for l in opt_legs if l["right"] == "CALL"])
        wider = max(puts[1] - puts[0], calls[1] - calls[0])
        reserve = q2(wider * mult * rem)
        worst_loss = q2(reserve - rem_open_cf + rem_open_fee)
        return {
            "reserve_amount": reserve,
            "worst_loss_with_fees": worst_loss,
            "risk_gap": False,
            "formula": f"鐵鷹較闊翼 {wider} × 乘數 {mult} × {rem} 組 = ${reserve}；理論最壞虧損連開倉費 = ${worst_loss}",
        }

    # Cash-Secured Put / Short Put
    if strat in ("S02", "SHORT_PUT", "S14") and len(opt_legs) == 1 and opt_legs[0]["right"] == "PUT" and opt_legs[0]["side"] == "SELL":
        K = d(opt_legs[0]["strike"])
        reserve = q2(K * mult * rem)
        worst_loss = q2(reserve - rem_open_cf + rem_open_fee)
        return {
            "reserve_amount": reserve,
            "worst_loss_with_fees": worst_loss,
            "risk_gap": False,
            "formula": f"接貨預留：行使價 {K} × {mult} × {rem} 張 = ${reserve}；跌至零最大損失 = ${worst_loss}",
        }

    # Debit strategies: S01 Long Call, S03 Bull Call, S06 Long Put, S08 Bear Put, S11 Long Straddle
    if strat in ("S01", "S03", "S06", "S08", "S11"):
        debit_outlay = q2(max(ZERO, -rem_open_cf))
        worst_loss = q2(debit_outlay + rem_open_fee)
        return {
            "reserve_amount": debit_outlay,
            "worst_loss_with_fees": worst_loss,
            "risk_gap": False,
            "formula": f"未平倉淨支出 ${debit_outlay}（已付開倉費 ${q2(rem_open_fee)} 另列不重扣）",
        }

    # Covered Call (locks shares, does NOT deduct stock principal again!)
    if strat == "L7_COVERED_CALL":
        return {
            "reserve_amount": ZERO,
            "worst_loss_with_fees": None,
            "risk_gap": False,
            "locks_shares": int(mult * rem),
            "formula": f"Covered Call 鎖定 {int(mult * rem)} 股可交正股，不重扣同一批股票本金",
        }

    # Protective Put / Long Collar (stock cost + protection debit)
    if strat in ("S12", "S13"):
        stk_cost = sum((d(l.get("strike", 0)) * d(l.get("ratio", 100)) * d(l.get("multiplier", 1)) * rem) for l in stk_legs)
        net_opt_debit = max(ZERO, -rem_open_cf)
        reserve = q2(stk_cost + net_opt_debit)
        return {
            "reserve_amount": reserve,
            "worst_loss_with_fees": None,
            "risk_gap": False,
            "formula": f"持股成本 ${q2(stk_cost)}＋保護淨支出 ${q2(net_opt_debit)} = ${reserve}",
        }

    # Multi-expiry (Calendar / Diagonal S05)
    if len(expiries) > 1 or strat in ("S05", "EXTRA_CALENDAR"):
        known_outlay = q2(max(ZERO, -rem_open_cf))
        return {
            "reserve_amount": known_outlay,
            "worst_loss_with_fees": None,
            "risk_gap": True,
            "gap_reason": "跨期組合（Diagonal／Calendar）：已列淨支出，短腿提前指派／波幅變化風險須核對券商保證金。",
            "formula": f"跨期已知淨支出 ${known_outlay}＋風險缺口待核對",
        }

    # Naked Short Call / Personal 2:1 / Custom with unbounded risk
    put_assign = sum(
        (d(l.get("strike", 0)) * d(l.get("ratio", 1)) * d(l.get("multiplier", 100)) * rem)
        for l in opt_legs
        if l.get("right") == "PUT" and l.get("side") == "SELL"
    )
    return {
        "reserve_amount": q2(put_assign + max(ZERO, -rem_open_cf)),
        "worst_loss_with_fees": None,
        "risk_gap": True,
        "gap_reason": "包含無足夠保障之裸賣／自訂多腿（上行風險可無上限）：已列已知接貨／支出部分，必須核對券商保證金！",
        "formula": f"已知預留 ${q2(put_assign + max(ZERO, -rem_open_cf))}（含風險缺口，須核對券商保證金）",
    }


def _pool_net_deposits(conn: sqlite3.Connection, pool_id: str, snapshot=None) -> Decimal:
    if snapshot is not None:
        return sum((d(r["amount"]) for r in snapshot["cash"] if r["pool_id"]==pool_id
                    and r["entry_type"] in ("DEPOSIT","WITHDRAWAL","INTERNAL_TRANSFER")),ZERO)
    rows = conn.execute(
        "SELECT amount FROM cash_ledger WHERE pool_id = ? AND is_void = 0 AND entry_type IN ('DEPOSIT', 'WITHDRAWAL', 'INTERNAL_TRANSFER')",
        (pool_id,),
    ).fetchall()
    return sum((d(r["amount"]) for r in rows), ZERO)


def _pool_realized_pnl(conn: sqlite3.Connection, pool_ids: List[str], snapshot=None) -> Decimal:
    if snapshot is not None:
        return sum((d(m["realized_net_pnl"]) for t in snapshot["trades"] if t["pool_id"] in pool_ids
                    for m in (t["qa_matches"] or [])),ZERO)
    if not pool_ids:
        return ZERO
    ph = ",".join("?" for _ in pool_ids)
    rows = conn.execute(
        f"""
        SELECT lm.realized_net_pnl FROM lot_matches lm
        JOIN trades t ON t.id = lm.trade_id
        WHERE t.pool_id IN ({ph})
        """,
        pool_ids,
    ).fetchall()
    return sum((d(r["realized_net_pnl"]) for r in rows), ZERO)


def _weekly_new_used(conn: sqlite3.Connection, pool_id: str, as_of_ny_date: str) -> Dict[str, Any]:
    """NY Monday-resetting weekly new quota:
    - Counts ALL new OPEN executions (including Roll new legs) in the current NY week.
    - Closing a trade does NOT refund weekly quota!
    - Working OPEN/ROLL orders temporarily occupy weekly quota; cancelled orders release it.
    """
    week_start = ny_week_start_for_date(as_of_ny_date)
    execs = conn.execute(
        """
        SELECT e.*, t.strategy_code FROM executions e
        JOIN trades t ON t.id = e.trade_id
        WHERE e.pool_id = ? AND e.action = 'OPEN' AND e.is_void = 0
          AND e.trade_date_ny >= ? AND e.trade_date_ny <= ?
        """,
        (pool_id, week_start, as_of_ny_date),
    ).fetchall()

    executed_weekly = ZERO
    exec_details: List[Dict[str, Any]] = []
    for ex in execs:
        trade = conn.execute("SELECT * FROM trades WHERE id = ?", (ex["trade_id"],)).fetchone()
        legs = [dict(r) for r in conn.execute("SELECT * FROM contract_legs WHERE trade_id = ? ORDER BY leg_index", (ex["trade_id"],)).fetchall()]
        # Calculate reserve using ORIGINAL opened qty (even if already closed!)
        fake_lot = {
            "open_qty": ex["qty"],
            "remaining_qty": ex["qty"],
            "open_signed_cashflow": ex["gross_cashflow"],
            "unallocated_fee": ex["total_fees"],
            "adjusted_cost_basis": str(abs(d(ex["net_cashflow"]))),
        }
        res_info = calculate_trade_reserve(trade, legs, d(ex["qty"]), [fake_lot])
        executed_weekly += res_info["reserve_amount"]
        exec_details.append(
            {
                "execution_id": ex["id"],
                "trade_id": ex["trade_id"],
                "symbol": ex["symbol"],
                "trade_date_ny": ex["trade_date_ny"],
                "qty": ex["qty"],
                "weekly_reserve_used": str(q2(res_info["reserve_amount"])),
            }
        )

    # Working orders weekly reserve
    working_orders = conn.execute(
        """
        SELECT * FROM orders
        WHERE pool_id = ? AND status IN ('WORKING', 'PARTIAL_FILLED')
          AND action IN ('OPEN', 'ROLL') AND trade_date_ny >= ? AND trade_date_ny <= ?
        """,
        (pool_id, week_start, as_of_ny_date),
    ).fetchall()
    working_weekly = sum((d(o["weekly_reserved_amount"]) for o in working_orders), ZERO)

    return {
        "ny_week_start": week_start,
        "executed_weekly_used": q2(executed_weekly),
        "working_weekly_reserved": q2(working_weekly),
        "total_weekly_used": q2(executed_weekly + working_weekly),
        "details": exec_details,
    }


def get_pool_status(
    conn: sqlite3.Connection,
    pool_id: str,
    as_of_ny_date: Optional[str] = None,
    basis_mode_override: Optional[str] = None, *, snapshot=None,
) -> Dict[str, Any]:
    """Compute complete real-time status of a capital pool with full drill-down formulas."""
    pool = (snapshot["pool_index"].get(pool_id) if snapshot is not None else
            conn.execute("SELECT * FROM capital_pools WHERE id = ?", (pool_id,)).fetchone())
    if not pool:
        raise ValueError(f"Capital pool not found: {pool_id}")

    as_of = as_of_ny_date or current_ny_date()
    bm = (basis_mode_override or pool["basis_mode"]).upper()

    # Resolve parent container if child of shared parent (cash buffer deducted ONCE before multiplying by allocation_pct!)
    if pool["parent_pool_id"]:
        parent = (snapshot["pool_index"][pool["parent_pool_id"]] if snapshot is not None else
                  conn.execute("SELECT * FROM capital_pools WHERE id = ?", (pool["parent_pool_id"],)).fetchone())
        base_init = d(parent["initial_capital"])
        base_buf = d(parent["cash_buffer"])
        sibling_ids = [p["id"] for p in snapshot["pools"] if p["parent_pool_id"]==parent["id"]
                       or p["id"]==parent["id"]] if snapshot is not None else [
            r["id"]
            for r in conn.execute("SELECT id FROM capital_pools WHERE parent_pool_id = ? OR id = ?", (parent["id"], parent["id"])).fetchall()
        ]
        net_dep = _pool_net_deposits(conn, parent["id"],snapshot) + _pool_net_deposits(conn, pool_id,snapshot)
        realized_for_basis = _pool_realized_pnl(conn, sibling_ids,snapshot)
        # Filter unrealized strictly to sibling pools
        unreal_val = ZERO
        missing_q = 0
        for pid_s in sibling_ids:
            u = compute_unrealized_summary(conn, pool["account_id"], pool_id=pid_s,snapshot=snapshot)
            unreal_val += d(u["known_unrealized_subtotal"])
            missing_q += u["missing_or_stale_count"]
    else:
        base_init = d(pool["initial_capital"])
        base_buf = d(pool["cash_buffer"])
        net_dep = _pool_net_deposits(conn, pool_id,snapshot)
        realized_for_basis = _pool_realized_pnl(conn, [pool_id],snapshot)
        u = compute_unrealized_summary(conn, pool["account_id"], pool_id=pool_id,snapshot=snapshot)
        unreal_val = d(u["known_unrealized_subtotal"])
        missing_q = u["missing_or_stale_count"]

    pool_own_realized = _pool_realized_pnl(conn, [pool_id],snapshot)
    alloc_pct = d(pool["allocation_pct"])

    # Basis calculation: buffer deducted ONCE before applying allocation_pct!
    dynamic_paused = False
    if bm == "FIXED":
        gross_basis = base_init + net_dep
        basis_formula = f"固定基數 = 期初本金 ${q2(base_init)} + 淨入金調撥 ${q2(net_dep)} = ${q2(gross_basis)}"
    elif bm == "REALIZED":
        gross_basis = base_init + net_dep + realized_for_basis
        basis_formula = f"已實現基數 = 期初本金 ${q2(base_init)} + 淨入金調撥 ${q2(net_dep)} + 累計已實現淨盈虧 ${q2(realized_for_basis)} = ${q2(gross_basis)}"
    else:  # DYNAMIC
        gross_basis = base_init + net_dep + realized_for_basis + unreal_val
        dynamic_paused = missing_q > 0
        basis_formula = (
            f"動態基數 = 期初 ${q2(base_init)} + 淨入金 ${q2(net_dep)} + 已實現 ${q2(realized_for_basis)} + 有效未實現 ${q2(unreal_val)} = ${q2(gross_basis)}"
            + (f"（⚠️ 欠/過期報價 {missing_q} 筆，部分估算，暫停新開套數結論）" if dynamic_paused else "")
        )

    distributable_after_buffer = max(ZERO, gross_basis - base_buf)
    allocated_amount = q2(distributable_after_buffer * alloc_pct)

    # Open position reserves for this pool
    open_trades = [tr for tr in snapshot["trades"] if tr["pool_id"]==pool_id and
                   tr["status"] in ("OPEN","PARTIAL")] if snapshot is not None else conn.execute(
        "SELECT * FROM trades WHERE pool_id = ? AND status IN ('OPEN', 'PARTIAL')",
        (pool_id,),
    ).fetchall()
    open_reserve = ZERO
    total_worst_loss = ZERO
    has_risk_gap = False
    reserve_breakdown: List[Dict[str, Any]] = []

    for tr in open_trades:
        lots = [lot for lot in (tr["qa_lots"] or []) if lot["status"]=="OPEN"] if snapshot is not None else conn.execute("SELECT * FROM position_lots WHERE trade_id = ? AND status = 'OPEN'", (tr["id"],)).fetchall()
        rem_sets = sum((d(l["remaining_qty"]) for l in lots), ZERO)
        if rem_sets <= ZERO:
            continue
        legs = (tr["qa_legs"] or []) if snapshot is not None else [dict(r) for r in conn.execute("SELECT * FROM contract_legs WHERE trade_id = ? ORDER BY leg_index", (tr["id"],)).fetchall()]
        res_info = calculate_trade_reserve(tr, legs, rem_sets, lots)
        open_reserve += res_info["reserve_amount"]
        if res_info["worst_loss_with_fees"] is not None:
            total_worst_loss += res_info["worst_loss_with_fees"]
        if res_info.get("risk_gap"):
            has_risk_gap = True
        reserve_breakdown.append(
            {
                "trade_id": tr["id"],
                "symbol": tr["symbol"],
                "strategy_code": tr["strategy_code"],
                "remaining_sets": str(rem_sets),
                "reserve_amount": str(q2(res_info["reserve_amount"])),
                "worst_loss_with_fees": str(q2(res_info["worst_loss_with_fees"])) if res_info["worst_loss_with_fees"] is not None else None,
                "risk_gap": res_info.get("risk_gap", False),
                "formula": res_info["formula"],
            }
        )

    # Working order reserves
    working_orders = [o for o in snapshot["orders"] if o["pool_id"]==pool_id] if snapshot is not None else conn.execute(
        "SELECT * FROM orders WHERE pool_id = ? AND status IN ('WORKING', 'PARTIAL_FILLED')",
        (pool_id,),
    ).fetchall()
    working_reserve = sum((d(o["reserved_amount"]) for o in working_orders), ZERO)

    # Pool Balance = allocated - open_reserve - working_reserve (can be negative if exceeded!)
    pool_balance = q2(allocated_amount - open_reserve - working_reserve)
    used_total = q2(open_reserve + working_reserve)
    used_pct = q2((used_total / allocated_amount) * Decimal("100")) if allocated_amount > ZERO else ZERO
    is_overrun = pool_balance < ZERO

    # Weekly quota (if configured)
    weekly_info = None
    if pool["weekly_limit_pct"] is not None:
        wk_pct = d(pool["weekly_limit_pct"])
        wk_limit = q2(distributable_after_buffer * wk_pct)
        wk_used = _weekly_new_used(conn, pool_id, as_of)
        wk_remaining = q2(wk_limit - wk_used["total_weekly_used"])
        weekly_info = {
            "ny_week_start": wk_used["ny_week_start"],
            "weekly_limit_pct": str(q2(wk_pct * Decimal("100"))),
            "weekly_limit_amount": str(wk_limit),
            "weekly_executed_used": str(wk_used["executed_weekly_used"]),
            "weekly_working_reserved": str(wk_used["working_weekly_reserved"]),
            "weekly_total_used": str(wk_used["total_weekly_used"]),
            "weekly_remaining": str(wk_remaining),
            "is_overrun": wk_remaining < ZERO,
            "details": wk_used["details"],
        }

    return {
        "pool_id": pool["id"],
        "account_id": pool["account_id"],
        "name": pool["name"],
        "template_code": pool["template_code"],
        "parent_pool_id": pool["parent_pool_id"],
        "effective_cap": pools241.cap(pool,allocated_amount),
        "cap_pct": pool["max_single_trade_pct"],
        "pool_mode": pool["pool_mode"],
        "basis_mode": bm,
        "is_demo_template": bool(pool["is_demo_template"]),
        "allow_auto_bear_call": bool(pool["allow_auto_bear_call"]),
        "gross_basis": str(q2(gross_basis)),
        "cash_buffer": str(q2(base_buf)),
        "distributable_after_buffer": str(q2(distributable_after_buffer)),
        "allocation_pct": str(q2(alloc_pct * Decimal("100"))),
        "allocated_amount": str(allocated_amount),
        "open_reserve": str(q2(open_reserve)),
        "working_order_reserve": str(q2(working_reserve)),
        "total_used": str(used_total),
        "used_pct": str(used_pct),
        "pool_balance": str(pool_balance),
        "is_overrun": is_overrun,
        "overrun_warning": f"⚠️ 資金池超額負數：超出 ${q2(-pool_balance)}" if is_overrun else None,
        "pool_realized_pnl": str(q2(pool_own_realized)),
        "fixed_mode_realized_note": "固定模式：已實現盈利另列，不會自動加回策略本金。" if bm == "FIXED" else None,
        "dynamic_sizing_paused": dynamic_paused,
        "missing_quote_count": missing_q,
        "has_risk_gap": has_risk_gap,
        "open_worst_loss_known": str(q2(total_worst_loss)),
        "weekly_quota": weekly_info,
        "basis_formula": basis_formula,
        "balance_formula": f"池餘額 = 分配額 ${allocated_amount} − 未平倉預留 ${q2(open_reserve)} − 尚未成交預留 ${q2(working_reserve)} = ${pool_balance}",
        "reserve_breakdown": reserve_breakdown,
    }


def size_position(
    conn: sqlite3.Connection,
    pool_id: str,
    requested_sets: int,
    reserve_per_set: Decimal,
    worst_loss_per_set_ex_fees: Decimal,
    symbol: str = "XSP",
    expiry: Optional[str] = None,
    fee_per_set: Decimal = ZERO,
    fixed_ticket_fee: Decimal = ZERO,
    fee_schedule_fn: Optional[Callable[[int], Decimal]] = None,
    is_non_standard_or_unbounded: bool = False,
    required_deliverable_shares_per_set: int = 0,
    as_of_ny_date: Optional[str] = None,
    basis_mode_override: Optional[str] = None,
) -> Dict[str, Any]:
    """Position sizer (Section 4 & T04 & T15):
    - Computes before/after pool & weekly balances for requested_sets.
    - Computes max_allowed_sets = max(0, min(...all applicable limits...)), iterating set-by-set for non-linear fees.
    - Blocks sizing conclusion if dynamic basis has missing quotes OR contract is non-standard/unbounded.
    - Without broker metrics -> explicitly labels '按自訂預算上限（非券商批准）'!
    """
    pool = conn.execute("SELECT * FROM capital_pools WHERE id = ?", (pool_id,)).fetchone()
    if not pool:
        raise ValueError(f"Pool not found: {pool_id}")
    acc = conn.execute("SELECT * FROM accounts WHERE id = ?", (pool["account_id"],)).fetchone()
    if not pools241.active(pool):
        raise ValueError("資金池已停用")
    status = get_pool_status(conn, pool_id, as_of_ny_date=as_of_ny_date, basis_mode_override=basis_mode_override)

    has_broker_metrics = acc["broker_available_funds"] is not None or acc["broker_buying_power"] is not None
    authority_label = (
        "已核對券商可用資金（僅作參考，實際以券商下單前試算為準）"
        if has_broker_metrics
        else "按自訂預算上限（未連結券商保證金資料，絕非券商批准）"
    )

    if is_non_standard_or_unbounded:
        return {
            "pool_id": pool_id,
            "authority_label": authority_label,
            "sizing_blocked": True,
            "block_reason": "非標準合約／跨期／裸賣上行無限風險：已阻止以普通價差推算可開張數，必須核對券商保證金。",
            "max_allowed_sets": None,
            "constraints": [],
        }

    if status["dynamic_sizing_paused"]:
        return {
            "pool_id": pool_id,
            "authority_label": authority_label,
            "sizing_blocked": True,
            "block_reason": f"動態模式存在 {status['missing_quote_count']} 筆欠報價／過期報價，已標示部分估算並暫停此池新開套數結論。",
            "max_allowed_sets": None,
            "constraints": [],
        }

    res_ps = d(reserve_per_set)
    wl_ps = d(worst_loss_per_set_ex_fees)
    if res_ps <= ZERO:
        raise ValueError("每組預留金額必須大於 0")

    def total_fee_for(n: int) -> Decimal:
        if n <= 0:
            return ZERO
        if fee_schedule_fn is not None:
            return d(fee_schedule_fn(n))
        return q2(d(fixed_ticket_fee) + d(fee_per_set) * Decimal(n))

    constraints: List[Dict[str, Any]] = []
    caps: List[int] = []

    # 1. Pool balance constraint
    pool_bal = d(status["pool_balance"])
    cap_pool = max(0, int((pool_bal / res_ps).to_integral_value(rounding=ROUND_FLOOR)))
    constraints.append({"name": "資金池餘額", "available": str(pool_bal), "per_set": str(res_ps), "max_sets": cap_pool})
    caps.append(cap_pool)

    # 2. Weekly quota constraint (if configured)
    wk_before = None
    wk_after = None
    if status["weekly_quota"] is not None:
        wk_rem = d(status["weekly_quota"]["weekly_remaining"])
        cap_wk = max(0, int((wk_rem / res_ps).to_integral_value(rounding=ROUND_FLOOR)))
        constraints.append({"name": "每週新增額度（紐約週一重置）", "available": str(wk_rem), "per_set": str(res_ps), "max_sets": cap_wk})
        caps.append(cap_wk)
        wk_before = wk_rem
        wk_after = q2(wk_rem - res_ps * Decimal(requested_sets))

    # 3. Max single trade loss (iterate set-by-set for non-linear fees!)
    max_single_loss: Optional[Decimal] = None
    if pool["max_single_trade_amount"] is not None:
        max_single_loss = d(pool["max_single_trade_amount"])
    if pool["max_single_trade_pct"] is not None:
        pct_amt = q2(d(status["allocated_amount"]) * d(pool["max_single_trade_pct"]))
        max_single_loss = min(max_single_loss, pct_amt) if max_single_loss is not None else pct_amt

    if max_single_loss is not None and wl_ps > ZERO:
        n_ok = 0
        # Iterative exact check handles non-linear / tiered / fixed ticket fees
        upper_bound = max(caps) if caps else 1000
        for n in range(1, min(upper_bound + 5, 10000)):
            loss_n = wl_ps * Decimal(n) + total_fee_for(n)
            if loss_n <= max_single_loss:
                n_ok = n
            else:
                break
        constraints.append({"name": "單筆最大可承擔虧損（含費逐組試算）", "available": str(max_single_loss), "per_set": str(wl_ps), "max_sets": n_ok})
        caps.append(n_ok)

    # 4. Symbol concentration
    if pool["max_symbol_concentration_pct"] is not None:
        max_sym_amt = q2(d(status["allocated_amount"]) * d(pool["max_symbol_concentration_pct"]))
        cur_sym = sum((d(b["reserve_amount"]) for b in status["reserve_breakdown"] if b["symbol"].upper() == symbol.upper()), ZERO)
        rem_sym = max(ZERO, max_sym_amt - cur_sym)
        cap_sym = max(0, int((rem_sym / res_ps).to_integral_value(rounding=ROUND_FLOOR)))
        constraints.append({"name": f"單一標的集中度 ({symbol.upper()})", "available": str(rem_sym), "per_set": str(res_ps), "max_sets": cap_sym})
        caps.append(cap_sym)

    # 5. Deliverable shares check (for Covered Call)
    if required_deliverable_shares_per_set > 0:
        stk_lots = conn.execute(
            "SELECT remaining_qty FROM position_lots WHERE account_id = ? AND symbol = ? AND asset_class = 'STOCK' AND status = 'OPEN'",
            (pool["account_id"], symbol.upper()),
        ).fetchall()
        avail_sh = sum((d(r["remaining_qty"]) for r in stk_lots), ZERO)
        min_floor = json.loads(pool["min_shares_floor_json"] or "{}").get(symbol.upper(), 0)
        usable_sh = max(ZERO, avail_sh - Decimal(min_floor))
        cap_sh = max(0, int((usable_sh / Decimal(required_deliverable_shares_per_set)).to_integral_value(rounding=ROUND_FLOOR)))
        constraints.append({"name": f"可交股數（扣除持股底線 {min_floor} 股）", "available": str(usable_sh), "per_set": str(required_deliverable_shares_per_set), "max_sets": cap_sh})
        caps.append(cap_sh)

    # 6. Broker Available Funds (if provided)
    if acc["broker_available_funds"] is not None:
        baf = d(acc["broker_available_funds"])
        cap_broker = max(0, int((baf / res_ps).to_integral_value(rounding=ROUND_FLOOR)))
        constraints.append({"name": "券商 Available Funds", "available": str(baf), "per_set": str(res_ps), "max_sets": cap_broker})
        caps.append(cap_broker)

    max_allowed = max(0, min(caps)) if caps else 0
    req_reserve = q2(res_ps * Decimal(requested_sets))
    req_fees = total_fee_for(requested_sets)
    req_worst_loss = q2(wl_ps * Decimal(requested_sets) + req_fees)
    pool_after = q2(pool_bal - req_reserve)

    warnings: List[str] = []
    if requested_sets > max_allowed:
        warnings.append(f"⚠️ 輸入組數 {requested_sets} 超過上限 {max_allowed} 組（如屬實際已成交違規單仍可記錄並留存警示）。")
    if pool_after < ZERO:
        warnings.append(f"⚠️ 交易後資金池將超額負數 ${pool_after}。")
    if wk_after is not None and wk_after < ZERO:
        warnings.append(f"⚠️ 交易後本週新增額度將超額負數 ${wk_after}。")

    return {
        "pool_id": pool_id,
        "pool_name": status["name"],
        "authority_label": authority_label,
        "sizing_blocked": False,
        "requested_sets": requested_sets,
        "max_allowed_sets": max_allowed,
        "requested_reserve": str(req_reserve),
        "requested_fees": str(req_fees),
        "requested_worst_loss_with_fees": str(req_worst_loss),
        "pool_balance_before": str(pool_bal),
        "pool_balance_after": str(pool_after),
        "weekly_remaining_before": str(wk_before) if wk_before is not None else None,
        "weekly_remaining_after": str(wk_after) if wk_after is not None else None,
        "constraints": constraints,
        "warnings": warnings,
    }


def get_account_capital_overview(conn: sqlite3.Connection, account_id: str, as_of_ny_date: Optional[str] = None, *, snapshot=None) -> Dict[str, Any]:
    """Three strictly separated concepts on the homepage:
    1. Strategy Budget (Capital Pools)
    2. Book Cash (Settled vs Unsettled, by Currency)
    3. Broker Metrics (Original names, source & timestamp, or '未知')
    """
    acc = snapshot["acc"] if snapshot is not None else conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if not acc:
        raise ValueError(f"Account not found: {account_id}")
    pools = snapshot["pools"] if snapshot is not None else conn.execute("SELECT * FROM capital_pools WHERE account_id = ? ORDER BY created_at ASC", (account_id,)).fetchall()
    pools=[p for p in pools if pools241.active(p)]
    pool_statuses = [get_pool_status(conn, p["id"], as_of_ny_date=as_of_ny_date,snapshot=snapshot) for p in pools]
    book_cash = compute_book_cash(conn, account_id,snapshot=snapshot)

    broker_metrics = {
        "Net Liquidation Value (NLV)": acc["broker_nlv"] or "未知",
        "Available Funds": acc["broker_available_funds"] or "未知",
        "Buying Power": acc["broker_buying_power"] or "未知",
        "Initial Margin": acc["broker_initial_margin"] or "未知",
        "Maintenance Margin": acc["broker_maintenance_margin"] or "未知",
        "Excess Liquidity": acc["broker_excess_liquidity"] or "未知",
        "Withdrawable Cash": acc["broker_withdrawable_cash"] or "未知",
        "source": acc["broker_metrics_source"] or "尚未填寫／未連線",
        "as_of": acc["broker_metrics_as_of"] or "未知",
        "has_any_verified": any(
            acc[k] is not None
            for k in (
                "broker_nlv",
                "broker_available_funds",
                "broker_buying_power",
                "broker_initial_margin",
                "broker_maintenance_margin",
                "broker_excess_liquidity",
                "broker_withdrawable_cash",
            )
        ),
    }

    return {
        "account": dict(acc),
        "strategy_budgets": pool_statuses,
        "book_cash": book_cash,
        "broker_metrics": broker_metrics,
    }
