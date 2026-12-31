from __future__ import annotations

import json
import sqlite3
import uuid
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from .money import (
    ZERO,
    allocate_fee_to_cents,
    current_ny_date,
    d,
    d_opt,
    format_dual_times,
    format_utc,
    now_utc,
    ny_trade_date,
    parse_iso_to_utc,
    q2,
    q4,
)
from .strategies import (
    STRATEGY_BY_ID,
    classify_roll_direction,
    infer_settlement_style,
    parse_structure_code,
    recognize_strategy,
)


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def create_account(
    conn: sqlite3.Connection,
    name: str,
    broker: str = "MANUAL",
    alias: str = "",
    mode: str = "PAPER",
    base_currency: str = "USD",
    opening_cash: Decimal = ZERO,
    opening_date: Optional[str] = None,
    account_id: Optional[str] = None,
    broker_metrics: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    acc_id = account_id or _uid("ACC")
    ts = format_utc(now_utc())
    open_dt = opening_date or current_ny_date()
    bm = broker_metrics or {}

    conn.execute(
        """
        INSERT INTO accounts (
            id, name, broker, alias, mode, base_currency, opening_cash, opening_date,
            broker_nlv, broker_available_funds, broker_buying_power,
            broker_initial_margin, broker_maintenance_margin,
            broker_excess_liquidity, broker_withdrawable_cash,
            broker_metrics_source, broker_metrics_as_of, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            acc_id,
            name,
            broker,
            alias or name,
            mode.upper(),
            base_currency.upper(),
            str(q2(opening_cash)),
            open_dt,
            str(q2(bm["nlv"])) if bm.get("nlv") is not None else None,
            str(q2(bm["available_funds"])) if bm.get("available_funds") is not None else None,
            str(q2(bm["buying_power"])) if bm.get("buying_power") is not None else None,
            str(q2(bm["initial_margin"])) if bm.get("initial_margin") is not None else None,
            str(q2(bm["maintenance_margin"])) if bm.get("maintenance_margin") is not None else None,
            str(q2(bm["excess_liquidity"])) if bm.get("excess_liquidity") is not None else None,
            str(q2(bm["withdrawable_cash"])) if bm.get("withdrawable_cash") is not None else None,
            bm.get("source"),
            bm.get("as_of"),
            ts,
        ),
    )

    if d(opening_cash) != ZERO:
        conn.execute(
            """
            INSERT INTO cash_ledger (
                id, account_id, entry_type, currency, amount, settled,
                trade_date_ny, settle_date_ny, description, created_at
            ) VALUES (?, ?, 'OPENING_CASH', ?, ?, 1, ?, ?, '期初現金餘額', ?)
            """,
            (_uid("CASH"), acc_id, base_currency.upper(), str(q2(opening_cash)), open_dt, open_dt, ts),
        )
    conn.commit()
    return dict(conn.execute("SELECT * FROM accounts WHERE id = ?", (acc_id,)).fetchone())


def update_broker_metrics(conn: sqlite3.Connection, account_id: str, metrics: Dict[str, Any]) -> Dict[str, Any]:
    fields = {
        "broker_nlv": metrics.get("nlv"),
        "broker_available_funds": metrics.get("available_funds"),
        "broker_buying_power": metrics.get("buying_power"),
        "broker_initial_margin": metrics.get("initial_margin"),
        "broker_maintenance_margin": metrics.get("maintenance_margin"),
        "broker_excess_liquidity": metrics.get("excess_liquidity"),
        "broker_withdrawable_cash": metrics.get("withdrawable_cash"),
    }
    sets = []
    params: List[Any] = []
    for col, val in fields.items():
        if val is not None and val != "":
            sets.append(f"{col} = ?")
            params.append(str(q2(val)))
        elif col in metrics and metrics[col] is None:
            sets.append(f"{col} = NULL")
    if "source" in metrics:
        sets.append("broker_metrics_source = ?")
        params.append(metrics["source"])
    if "as_of" in metrics:
        sets.append("broker_metrics_as_of = ?")
        params.append(metrics["as_of"])
    if sets:
        params.append(account_id)
        conn.execute(f"UPDATE accounts SET {', '.join(sets)} WHERE id = ?", params)
        conn.commit()
    return dict(conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone())


def record_cash_entry(
    conn: sqlite3.Connection,
    account_id: str,
    entry_type: str,
    amount: Decimal,
    currency: str = "USD",
    pool_id: Optional[str] = None,
    trade_date: Optional[str] = None,
    settle_date: Optional[str] = None,
    settled: bool = True,
    fx_rate_to_base: Optional[Decimal] = None,
    description: str = "",
) -> Dict[str, Any]:
    """Record non-trading cash flows (DEPOSIT, WITHDRAWAL, INTERNAL_TRANSFER, INTEREST, DIVIDEND)."""
    if pool_id:
        from .pools241 import pool as _check_active_pool
        _check_active_pool(conn,account_id,pool_id)
    allowed = {"OPENING_CASH", "DEPOSIT", "WITHDRAWAL", "INTERNAL_TRANSFER", "INTEREST", "DIVIDEND"}
    et = entry_type.upper()
    if et not in allowed:
        raise ValueError(f"Invalid non-trade cash entry type: {entry_type}")
    amt = q2(amount)
    if et == "WITHDRAWAL" and amt > ZERO:
        amt = -amt
    td = trade_date or current_ny_date()
    sd = settle_date or td
    cid = _uid("CASH")
    ts = format_utc(now_utc())
    conn.execute(
        """
        INSERT INTO cash_ledger (
            id, account_id, pool_id, entry_type, currency, amount, fx_rate_to_base,
            settled, trade_date_ny, settle_date_ny, description, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            cid,
            account_id,
            pool_id,
            et,
            currency.upper(),
            str(amt),
            str(q4(fx_rate_to_base)) if fx_rate_to_base is not None else None,
            1 if settled else 0,
            td,
            sd,
            description,
            ts,
        ),
    )
    conn.commit()
    return dict(conn.execute("SELECT * FROM cash_ledger WHERE id = ?", (cid,)).fetchone())


def compute_book_cash(conn: sqlite3.Connection, account_id: str, *, snapshot=None) -> Dict[str, Any]:
    """Compute Book Cash strictly separated by currency (no merging without FX rate),
    separating settled vs unsettled cash and separating deposits/interest/dividends from trading cashflows.
    """
    acc = snapshot["acc"] if snapshot is not None else conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if not acc:
        raise ValueError(f"Account not found: {account_id}")
    base_ccy = acc["base_currency"]
    rows = snapshot["cash"] if snapshot is not None else conn.execute(
        "SELECT * FROM cash_ledger WHERE account_id = ? AND is_void = 0",
        (account_id,),
    ).fetchall()

    by_ccy: Dict[str, Dict[str, Decimal]] = {}
    missing_fx_ccys: List[str] = []
    base_converted_total: Optional[Decimal] = ZERO

    for r in rows:
        ccy = r["currency"]
        amt = d(r["amount"])
        if ccy not in by_ccy:
            by_ccy[ccy] = {
                "total": ZERO,
                "settled": ZERO,
                "unsettled": ZERO,
                "opening_cash": ZERO,
                "deposits_withdrawals": ZERO,
                "internal_transfers": ZERO,
                "trading_cashflow": ZERO,
                "fees": ZERO,
                "interest": ZERO,
                "dividends": ZERO,
            }
        bucket = by_ccy[ccy]
        bucket["total"] += amt
        if r["settled"]:
            bucket["settled"] += amt
        else:
            bucket["unsettled"] += amt

        et = r["entry_type"]
        if et == "OPENING_CASH":
            bucket["opening_cash"] += amt
        elif et in ("DEPOSIT", "WITHDRAWAL"):
            bucket["deposits_withdrawals"] += amt
        elif et == "INTERNAL_TRANSFER":
            bucket["internal_transfers"] += amt
        elif et in ("TRADE_CASHFLOW", "SETTLEMENT", "REVERSAL"):
            bucket["trading_cashflow"] += amt
        elif et == "FEE":
            bucket["fees"] += amt
        elif et == "INTEREST":
            bucket["interest"] += amt
        elif et == "DIVIDEND":
            bucket["dividends"] += amt

        if ccy == base_ccy:
            if base_converted_total is not None:
                base_converted_total += amt
        else:
            if r["fx_rate_to_base"] is not None and base_converted_total is not None:
                base_converted_total += amt * d(r["fx_rate_to_base"])
            else:
                if ccy not in missing_fx_ccys:
                    missing_fx_ccys.append(ccy)
                base_converted_total = None

    if base_ccy not in by_ccy:
        by_ccy[base_ccy] = {
            "total": ZERO,
            "settled": ZERO,
            "unsettled": ZERO,
            "opening_cash": ZERO,
            "deposits_withdrawals": ZERO,
            "internal_transfers": ZERO,
            "trading_cashflow": ZERO,
            "fees": ZERO,
            "interest": ZERO,
            "dividends": ZERO,
        }

    return {
        "base_currency": base_ccy,
        "by_currency": {
            ccy: {k: str(q2(v)) for k, v in vals.items()}
            for ccy, vals in by_ccy.items()
        },
        "base_currency_book_cash": str(q2(by_ccy[base_ccy]["total"])),
        "base_currency_settled_cash": str(q2(by_ccy[base_ccy]["settled"])),
        "base_currency_unsettled_cash": str(q2(by_ccy[base_ccy]["unsettled"])),
        "merged_base_total": str(q2(base_converted_total)) if base_converted_total is not None else None,
        "missing_fx_currencies": missing_fx_ccys,
        "note": "期權金入帳只代表現金流入，不等於已實現盈利；外幣缺匯率不強行合併。",
    }


def _contract_key(symbol: str, expiry: Optional[str], structure: str, legs: List[Dict[str, Any]]) -> str:
    if structure:
        return f"{symbol.upper()}|{expiry or 'MULTI'}|{structure.upper()}"
    leg_sig = "_".join(
        f"{l.get('side','BUY')[0]}{l.get('strike','')}{l.get('right','')[0]}@{l.get('expiry','')}"
        for l in legs
    )
    return f"{symbol.upper()}|{expiry or 'MULTI'}|{leg_sig}"


def get_pledged_short_call_shares(conn: sqlite3.Connection, account_id: str, symbol: str, *, _inputs=None) -> Decimal:
    """Calculate total equity shares already pledged to open uncovered Short Call legs in the same account & symbol.
    Standard Bear Call Spreads (paired with protective Long Call in the same trade) pledge 0 stock shares.
    """
    sym = (symbol or "").upper().strip()
    if not account_id or not sym:
        return ZERO
    rows = _inputs["pledges"] if _inputs is not None else conn.execute(
        "SELECT id FROM trades WHERE account_id = ? AND UPPER(symbol) = ? AND status IN ('OPEN', 'PARTIAL')",
        (account_id, sym),
    ).fetchall()
    total_pledged = ZERO
    for row in rows:
        tid = row["id"]
        rem_row = row if _inputs is not None else conn.execute(
            "SELECT COALESCE(SUM(CAST(remaining_qty AS REAL)), 0) AS q FROM position_lots WHERE trade_id = ? AND status = 'OPEN'",
            (tid,),
        ).fetchone()
        rem_qty = d(rem_row["q"], ZERO) if rem_row else ZERO
        if rem_qty <= ZERO:
            continue
        legs = (row["legs"] or []) if _inputs is not None else conn.execute("SELECT * FROM contract_legs WHERE trade_id = ?", (tid,)).fetchall()
        short_c = sum(
            (d(l["ratio"], ZERO) * d(l["multiplier"], Decimal("100")) * rem_qty)
            for l in legs
            if l["asset_class"] == "OPTION" and l["right"] == "CALL" and l["side"] == "SELL"
        )
        long_c = sum(
            (d(l["ratio"], ZERO) * d(l["multiplier"], Decimal("100")) * rem_qty)
            for l in legs
            if l["asset_class"] == "OPTION" and l["right"] == "CALL" and l["side"] == "BUY"
        )
        total_pledged += max(ZERO, short_c - long_c)
    return total_pledged


def open_trade(
    conn: sqlite3.Connection,
    account_id: str,
    symbol: str,
    legs: List[Dict[str, Any]],
    net_type: str,
    price: Decimal,
    sets: Decimal = Decimal("1"),
    multiplier: Decimal = Decimal("100"),
    commission: Decimal = ZERO,
    exchange_fee: Decimal = ZERO,
    tax: Decimal = ZERO,
    total_fees: Optional[Decimal] = None,
    fees_unknown: bool = False,
    net_cash_includes_fees: bool = False,
    pool_id: Optional[str] = None,
    executed_at: Optional[str] = None,
    broker: str = "MANUAL",
    broker_execution_id: Optional[str] = None,
    trade_id: Optional[str] = None,
    root_trade_id: Optional[str] = None,
    parent_trade_id: Optional[str] = None,
    chain_type: str = "SINGLE",
    structure: str = "",
    intended_strategy: Optional[str] = None,
    strategy_code_override: Optional[str] = None,
    strategy_version: str = "v2.0",
    currency: str = "USD",
    source: str = "MANUAL",
    import_batch_id: Optional[str] = None,
    order_id: Optional[str] = None,
    rule_snapshot: Optional[Dict[str, Any]] = None,
    notes: Optional[Dict[str, Any]] = None,
    tags: Optional[List[str]] = None,
    settled: bool = True,
    verified_cash: Optional[Decimal] = None,
    verified_stock_shares: Optional[Decimal] = None,
    _inputs=None,
) -> Dict[str, Any]:
    """Open a new trade (option single/multi-leg or stock) via an execution event.
    Reconstructs lots and cash ledger atomically using Decimal exact arithmetic.
    """
    if pool_id:
        from .pools241 import pool as _check_active_pool
        _check_active_pool(conn,account_id,pool_id)
    acc = _inputs["account"] if _inputs is not None else conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if not acc:
        raise ValueError(f"Account not found: {account_id}")

    sym = symbol.upper().strip()
    qty_d = d(sets)
    if qty_d <= ZERO:
        raise ValueError("Quantity / sets must be positive")
    mult_d = d(multiplier)
    price_d = d(price)
    if price_d < ZERO:
        raise ValueError("Price must be non-negative (direction is governed by net_type CREDIT/DEBIT)")

    # Parse legs from structure if legs omitted
    expiries = [l.get("expiry") for l in legs if l.get("expiry")]
    primary_expiry = expiries[0] if len(set(expiries)) == 1 else (expiries[0] if expiries else None)
    if not legs and structure:
        legs = parse_structure_code(structure, sym, primary_expiry, mult_d)

    # Check if stock-only trade
    is_stock_only = len(legs) == 1 and (legs[0].get("asset_class") == "STOCK" or legs[0].get("right") == "STOCK")
    if is_stock_only:
        mult_d = Decimal("1")

    # Compute cashflows & fees (avoid double deducting when net_cash_includes_fees=True)
    nt = net_type.upper()
    sign = Decimal("1") if nt == "CREDIT" else (Decimal("-1") if nt == "DEBIT" else ZERO)
    gross_cf = q2(sign * price_d * qty_d * mult_d)

    if total_fees is not None:
        fees_d = q2(total_fees)
    else:
        fees_d = q2(d(commission) + d(exchange_fee) + d(tax))

    if net_cash_includes_fees:
        net_cf = gross_cf
        cash_fee_entry = ZERO
    else:
        net_cf = q2(gross_cf - fees_d)
        cash_fee_entry = -fees_d

    # Recognize strategy independently (including already-pledged shares in same account + symbol)
    already_pledged = get_pledged_short_call_shares(conn, account_id, sym, _inputs=_inputs)
    recognized = recognize_strategy(
        legs,
        verified_cash=verified_cash,
        verified_stock_shares=verified_stock_shares,
        sets=qty_d,
        intended_strategy=intended_strategy,
        already_pledged_shares=already_pledged,
    )
    if recognized.get("physical_delivery_conflict"):
        raise ValueError(
            f"禁止入帳：{sym} 屬歐式現金結算指數期權，不可建立實物正股交收之 Covered Call／持股策略，請改用股票或 ETF 標的。"
        )
    opt_mults = {d(l.get("multiplier", multiplier), Decimal("100")) for l in legs if l.get("asset_class", "OPTION") == "OPTION"}
    if len(opt_mults) > 1:
        raise ValueError(
            f"禁止入帳：各期權腿合約乘數不一致（{', '.join(str(m) for m in sorted(opt_mults))}），不可當作標準單一乘數價差入帳，請分開核實合約規格。"
        )
    strat_code = strategy_code_override or recognized["strategy_code"]
    strat_name = STRATEGY_BY_ID.get(strat_code, {}).get("name_zh", recognized["strategy_name"])
    settlement_style = recognized.get("settlement_style") or infer_settlement_style(sym)

    # Timestamps
    exec_dt = parse_iso_to_utc(executed_at) if executed_at else now_utc()
    exec_utc = format_utc(exec_dt)
    td_ny = ny_trade_date(exec_utc)
    sd_ny = td_ny  # T+1 option / stock standard can be overridden on broker import
    first_open_month = td_ny[:7]
    created_at = format_utc(now_utc())

    # Check existing trade_id (e.g., adding execution to existing trade) vs new trade
    tid = trade_id or _uid("TRD")
    existing_trade = None if _inputs is not None and trade_id is None else conn.execute("SELECT * FROM trades WHERE id = ?", (tid,)).fetchone()
    if not existing_trade:
        rtid = root_trade_id or tid
        conn.execute(
            """
            INSERT INTO trades (
                id, account_id, pool_id, mode, root_trade_id, parent_trade_id, chain_type,
                symbol, currency, strategy_code, strategy_name, strategy_version,
                intended_strategy, settlement_style, status, opened_at_utc,
                first_open_month, source, needs_reconciliation, reconciliation_note,
                rule_snapshot_json, notes_json, tags_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tid,
                account_id,
                pool_id,
                acc["mode"],
                rtid,
                parent_trade_id,
                chain_type,
                sym,
                currency.upper(),
                strat_code,
                strat_name,
                strategy_version,
                intended_strategy,
                settlement_style,
                exec_utc,
                first_open_month,
                source,
                1 if fees_unknown else 0,
                "開倉費用未知（待核對）" if fees_unknown else "",
                json.dumps(rule_snapshot or {}, ensure_ascii=False),
                json.dumps(notes or {}, ensure_ascii=False),
                json.dumps(tags or [], ensure_ascii=False),
                created_at,
            ),
        )
        for idx, leg in enumerate(legs):
            ac = leg.get("asset_class", "OPTION")
            right = leg.get("right", "STOCK" if ac == "STOCK" else "PUT")
            side = leg.get("side", "BUY")
            oa = leg.get("open_action") or ("BUY" if ac == "STOCK" and side == "BUY" else ("SELL" if ac == "STOCK" else ("BTO" if side == "BUY" else "STO")))
            conn.execute(
                """
                INSERT INTO contract_legs (
                    id, trade_id, leg_index, contract_id, symbol, asset_class, expiry,
                    right, strike, multiplier, ratio, side, open_action,
                    settlement_style, is_standard, contract_spec_note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _uid("LEG"),
                    tid,
                    idx,
                    leg.get("contract_id", ""),
                    str(leg.get("symbol", sym)).upper(),
                    ac,
                    leg.get("expiry"),
                    right,
                    str(d(leg["strike"])) if leg.get("strike") is not None and leg.get("strike") != "" else None,
                    str(d(leg.get("multiplier", 1 if ac == "STOCK" else mult_d))),
                    str(d(leg.get("ratio", 1))),
                    side,
                    oa,
                    infer_settlement_style(str(leg.get("symbol", sym)), leg.get("settlement_style")),
                    0 if leg.get("is_standard") is False else 1,
                    leg.get("contract_spec_note", ""),
                ),
            )
    elif existing_trade["status"] == "VOID":
        conn.execute(
            "UPDATE trades SET status = 'OPEN', closed_at_utc = NULL, opened_at_utc = ?, first_open_month = ?, source = ? WHERE id = ?",
            (exec_utc, first_open_month, source, tid),
        )

    # Insert execution
    eid = _uid("EXE")
    ckey = _contract_key(sym, primary_expiry, structure, legs)
    conn.execute(
        """
        INSERT INTO executions (
            id, account_id, pool_id, trade_id, order_id, broker, broker_execution_id,
            import_batch_id, action, is_combo_net, symbol, expiry, structure,
            net_type, price, qty, multiplier, gross_cashflow,
            commission, exchange_fee, tax, total_fees, fees_unknown,
            net_cashflow, net_cash_includes_fees, currency,
            executed_at_utc, trade_date_ny, settle_date_ny,
            matched_qty, remaining_qty, unallocated_fee, source, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '0', ?, ?, ?, ?)
        """,
        (
            eid,
            account_id,
            pool_id,
            tid,
            order_id,
            broker,
            broker_execution_id,
            import_batch_id,
            sym,
            primary_expiry,
            structure or ckey,
            nt,
            str(q4(price_d)),
            str(qty_d),
            str(mult_d),
            str(gross_cf),
            str(q2(commission)),
            str(q2(exchange_fee)),
            str(q2(tax)),
            str(fees_d),
            1 if fees_unknown else 0,
            str(net_cf),
            1 if net_cash_includes_fees else 0,
            currency.upper(),
            exec_utc,
            td_ny,
            sd_ny,
            str(qty_d),
            str(fees_d),
            source,
            created_at,
        ),
    )

    # Create position lot (for FIFO / Specific Lot matching)
    lot_id = _uid("LOT")
    asset_cls = "STOCK" if is_stock_only else ("OPTION_LEG" if len(legs) == 1 else "OPTION_COMBO")
    leg0 = legs[0] if legs else {}
    conn.execute(
        """
        INSERT INTO position_lots (
            id, account_id, pool_id, trade_id, open_execution_id, asset_class,
            symbol, contract_key, expiry, right, strike, multiplier, side,
            open_qty, remaining_qty, open_price, open_signed_cashflow,
            open_total_fee, unallocated_fee, adjusted_cost_basis,
            status, opened_at_utc, trade_date_ny
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, ?)
        """,
        (
            lot_id,
            account_id,
            pool_id,
            tid,
            eid,
            asset_cls,
            sym,
            ckey,
            primary_expiry,
            leg0.get("right"),
            str(d(leg0["strike"])) if len(legs) == 1 and leg0.get("strike") is not None else None,
            str(mult_d),
            "SHORT" if nt == "CREDIT" else "LONG",
            str(qty_d),
            str(qty_d),
            str(q4(price_d)),
            str(gross_cf),
            str(fees_d),
            str(fees_d),
            str(q2(abs(net_cf))) if is_stock_only else None,
            exec_utc,
            td_ny,
        ),
    )

    # Record cash ledger entries
    conn.execute(
        """
        INSERT INTO cash_ledger (
            id, account_id, pool_id, trade_id, execution_id, import_batch_id,
            entry_type, currency, amount, settled, trade_date_ny, settle_date_ny, description, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, 'TRADE_CASHFLOW', ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            _uid("CASH"),
            account_id,
            pool_id,
            tid,
            eid,
            import_batch_id,
            currency.upper(),
            str(gross_cf),
            1 if settled else 0,
            td_ny,
            sd_ny,
            f"開倉 {sym} {structure or strat_name} ({qty_d} 組 @ {price_d})",
            created_at,
        ),
    )
    if cash_fee_entry != ZERO:
        conn.execute(
            """
            INSERT INTO cash_ledger (
                id, account_id, pool_id, trade_id, execution_id, import_batch_id,
                entry_type, currency, amount, settled, trade_date_ny, settle_date_ny, description, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'FEE', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _uid("CASH"),
                account_id,
                pool_id,
                tid,
                eid,
                import_batch_id,
                currency.upper(),
                str(cash_fee_entry),
                1 if settled else 0,
                td_ny,
                sd_ny,
                f"開倉費用 {sym}",
                created_at,
            ),
        )

    # If tied to a working order, transition order fill status and release filled reserve
    if order_id:
        _apply_order_fill(conn, order_id, qty_d)

    conn.commit()
    return {
        "trade_id": tid,
        "root_trade_id": root_trade_id or tid,
        "execution_id": eid,
        "lot_id": lot_id,
        "strategy_code": strat_code,
        "strategy_name": strat_name,
        "gross_cashflow": str(gross_cf),
        "total_fees": str(fees_d),
        "net_cashflow": str(net_cf),
        "times": format_dual_times(exec_utc),
        "recognized": recognized,
    }


def preview_close_trade(
    conn: sqlite3.Connection,
    trade_id: str,
    close_qty: Decimal,
    close_price: Decimal,
    close_net_type: Optional[str] = None,
    close_fees: Decimal = ZERO,
    match_method: str = "FIFO",
    specific_lot_id: Optional[str] = None,
    _inputs=None,
) -> Dict[str, Any]:
    """Preview partial or full close WITHOUT mutating the database.
    Returns: this-close gross/net P&L, reserve released, remaining sets, cumulative realized P&L across chain.
    """
    trade = _inputs["trade"] if _inputs is not None else conn.execute("SELECT * FROM trades WHERE id = ?", (trade_id,)).fetchone()
    if not trade:
        raise ValueError(f"Trade not found: {trade_id}")

    qty_to_close = d(close_qty)
    if qty_to_close <= ZERO:
        raise ValueError("Close quantity must be positive")
    price_d = d(close_price)
    fees_d = q2(close_fees)

    lots = _inputs["lots"] if _inputs is not None else conn.execute(
        """
        SELECT * FROM position_lots
        WHERE trade_id = ? AND status = 'OPEN' AND CAST(remaining_qty AS REAL) > 0
        ORDER BY opened_at_utc ASC, rowid ASC
        """,
        (trade_id,),
    ).fetchall()

    if specific_lot_id and match_method == "SPECIFIC_LOT":
        lots = [l for l in lots if l["id"] == specific_lot_id]
        if not lots:
            raise ValueError(f"Specified lot {specific_lot_id} not open for trade {trade_id}")

    total_open_remaining = sum((d(l["remaining_qty"]) for l in lots), ZERO)
    if total_open_remaining <= ZERO:
        raise ValueError("此交易已無未平倉餘量")

    over_close = qty_to_close > total_open_remaining
    actual_match_target = min(qty_to_close, total_open_remaining)

    # Determine close cashflow direction from lot side if not given
    lot_side = lots[0]["side"]
    if close_net_type:
        nt = close_net_type.upper()
    else:
        nt = "DEBIT" if lot_side == "SHORT" else "CREDIT"
    close_sign = Decimal("1") if nt == "CREDIT" else (Decimal("-1") if nt == "DEBIT" else ZERO)

    remaining_to_match = actual_match_target
    match_plan: List[Dict[str, Any]] = []
    total_gross_pnl = ZERO
    total_net_pnl = ZERO
    total_alloc_open_fee = ZERO
    total_close_cf = ZERO

    # Allocate close fee proportionally across matched lots if multiple lots touched
    for idx, lot in enumerate(lots):
        if remaining_to_match <= ZERO:
            break
        lot_rem = d(lot["remaining_qty"])
        lot_open_qty = d(lot["open_qty"])
        lot_mult = d(lot["multiplier"])
        take = min(lot_rem, remaining_to_match)
        is_final_for_lot = (lot_rem - take) == ZERO

        # Signed open cashflow allocated proportionally
        open_cf_total = d(lot["open_signed_cashflow"])
        alloc_open_cf = q2(open_cf_total * take / lot_open_qty)
        close_cf = q2(close_sign * price_d * take * lot_mult)

        alloc_open_fee = allocate_fee_to_cents(
            d(lot["open_total_fee"]),
            take,
            lot_open_qty,
            d(lot["unallocated_fee"]),
            is_final_close=is_final_for_lot,
        )
        # Close fee allocated to this lot match
        is_last_match = (remaining_to_match - take) == ZERO
        if is_last_match:
            prior_close_fees = sum((d(m["close_fee"]) for m in match_plan), ZERO)
            alloc_close_fee = q2(fees_d - prior_close_fees)
        else:
            alloc_close_fee = q2(fees_d * take / actual_match_target)

        gross_pnl = q2(alloc_open_cf + close_cf)
        net_pnl = q2(gross_pnl - alloc_open_fee - alloc_close_fee)

        match_plan.append(
            {
                "open_lot_id": lot["id"],
                "matched_qty": str(take),
                "lot_remaining_after": str(lot_rem - take),
                "allocated_open_cashflow": str(alloc_open_cf),
                "close_cashflow": str(close_cf),
                "allocated_open_fee": str(alloc_open_fee),
                "close_fee": str(alloc_close_fee),
                "realized_gross_pnl": str(gross_pnl),
                "realized_net_pnl": str(net_pnl),
            }
        )
        total_gross_pnl += gross_pnl
        total_net_pnl += net_pnl
        total_alloc_open_fee += alloc_open_fee
        total_close_cf += close_cf
        remaining_to_match -= take

    # Prior realized P&L across this trade and entire Roll/Wheel chain
    prior_trade_realized = sum(
        (d(r["realized_net_pnl"]) for r in (_inputs["prior"] if _inputs is not None else conn.execute("SELECT realized_net_pnl FROM lot_matches WHERE trade_id = ?", (trade_id,)).fetchall())),
        ZERO,
    )
    prior_chain_realized = sum(
        (
            d(r["realized_net_pnl"])
            for r in (_inputs["chain"] if _inputs is not None else conn.execute(
                """
                SELECT lm.realized_net_pnl FROM lot_matches lm
                JOIN trades t ON t.id = lm.trade_id
                WHERE t.root_trade_id = ?
                """,
                (trade["root_trade_id"],),
            ).fetchall())
        ),
        ZERO,
    )

    # Calculate reserve released via capital reserve helper
    from .capital import calculate_trade_reserve

    legs = [dict(r) for r in (_inputs["legs"] if _inputs is not None else conn.execute("SELECT * FROM contract_legs WHERE trade_id = ? ORDER BY leg_index", (trade_id,)).fetchall())]
    open_reserve_before = calculate_trade_reserve(trade, legs, total_open_remaining, lots)["reserve_amount"]
    rem_after = total_open_remaining - actual_match_target
    open_reserve_after = calculate_trade_reserve(trade, legs, rem_after, lots)["reserve_amount"] if rem_after > ZERO else ZERO
    reserve_released = q2(open_reserve_before - open_reserve_after)

    # P1 V2.2.1: Exact per-leg closing quantities capped at actual_match_target (never double-multiplied!)
    opt_legs_rec = [l for l in legs if l.get("asset_class") == "OPTION"]
    closing_legs = []
    for l in opt_legs_rec:
        ca = "BTC" if l.get("side") == "SELL" else "STC"
        ca_zh = "買回平倉" if ca == "BTC" else "賣出平倉"
        r_d = d(l.get("ratio", 1))
        tc_d = r_d * actual_match_target
        tc = int(tc_d) if tc_d == tc_d.to_integral_value() else float(tc_d)
        right = str(l.get("right", "")).upper()
        strike_str = str(l.get("strike"))
        closing_legs.append(
            {
                "symbol": str(l.get("symbol") or trade["symbol"]).upper(),
                "expiry": l.get("expiry") or "未填到期日",
                "strike": strike_str,
                "right": right,
                "close_action": ca,
                "close_action_zh": ca_zh,
                "total_contracts": tc,
                "label": f"{ca_zh} {ca} {strike_str}{right[:1]} × {tc} 張",
                "full_line": f"{str(l.get('symbol') or trade['symbol']).upper()} {l.get('expiry') or '未填到期日'} {strike_str} {right}｜{ca_zh} {ca} × {tc} 張",
            }
        )

    return {
        "is_preview": True,
        "label": "平倉預覽（測算，尚未寫入真實帳本）",
        "trade_id": trade_id,
        "root_trade_id": trade["root_trade_id"],
        "symbol": trade["symbol"],
        "close_net_type": nt,
        "requested_close_qty": str(qty_to_close),
        "matched_qty": str(actual_match_target),
        "remaining_sets_before": str(total_open_remaining),
        "closing_legs": closing_legs,
        "combo_order_note": "同一張組合平倉單（按實際選擇平倉組數計，不超出現有餘量）" if len(opt_legs_rec) > 1 else "單腿平倉單（不超出現有餘量）",
        "over_close_warning": f"超額平倉警告：輸入平倉量 {qty_to_close} 大於現有餘量 {total_open_remaining}！系統僅配對現有倉位，不會自動新開反方向倉。" if over_close else None,
        "remaining_sets_after": str(rem_after),
        "close_cashflow": str(q2(total_close_cf)),
        "allocated_open_fee": str(q2(total_alloc_open_fee)),
        "close_fee": str(q2(fees_d)),
        "this_close_gross_pnl": str(q2(total_gross_pnl)),
        "this_close_net_pnl": str(q2(total_net_pnl)),
        "reserve_before": str(q2(open_reserve_before)),
        "reserve_released": str(q2(reserve_released)),
        "reserve_after": str(q2(open_reserve_after)),
        "trade_cumulative_realized_pnl": str(q2(prior_trade_realized + total_net_pnl)),
        "chain_cumulative_realized_pnl": str(q2(prior_chain_realized + total_net_pnl)),
        "matches": match_plan,
        "match_method": match_method,
    }


def close_trade(
    conn: sqlite3.Connection,
    trade_id: str,
    close_qty: Decimal,
    close_price: Decimal,
    close_net_type: Optional[str] = None,
    commission: Decimal = ZERO,
    exchange_fee: Decimal = ZERO,
    tax: Decimal = ZERO,
    total_fees: Optional[Decimal] = None,
    fees_unknown: bool = False,
    executed_at: Optional[str] = None,
    match_method: str = "FIFO",
    specific_lot_id: Optional[str] = None,
    broker: str = "MANUAL",
    broker_execution_id: Optional[str] = None,
    import_batch_id: Optional[str] = None,
    source: str = "MANUAL",
    override_reason: str = "",
    settled: bool = True,
    is_pending_allocation: bool = False,
    _inputs=None,
) -> Dict[str, Any]:
    """Execute confirmed partial or full close, writing execution, lot_matches, cash_ledger, and updating lots/trade."""
    fees_d = q2(total_fees) if total_fees is not None else q2(d(commission) + d(exchange_fee) + d(tax))
    preview = preview_close_trade(
        conn,
        trade_id=trade_id,
        close_qty=close_qty,
        close_price=close_price,
        close_net_type=close_net_type,
        close_fees=fees_d,
        match_method=match_method,
        specific_lot_id=specific_lot_id,
        _inputs=_inputs,
    )
    if preview["over_close_warning"]:
        raise ValueError(preview["over_close_warning"])

    trade = _inputs["trade"] if _inputs is not None else conn.execute("SELECT * FROM trades WHERE id = ?", (trade_id,)).fetchone()
    exec_dt = parse_iso_to_utc(executed_at) if executed_at else now_utc()
    exec_utc = format_utc(exec_dt)
    td_ny = ny_trade_date(exec_utc)
    sd_ny = td_ny
    created_at = format_utc(now_utc())

    lots_first = _inputs["lot_index"][preview["matches"][0]["open_lot_id"]] if _inputs is not None else conn.execute("SELECT * FROM position_lots WHERE id = ?", (preview["matches"][0]["open_lot_id"],)).fetchone()
    mult_d = d(lots_first["multiplier"])
    nt = preview["close_net_type"]
    gross_cf = d(preview["close_cashflow"])
    net_cf = q2(gross_cf - fees_d)
    eid = _uid("EXE")

    conn.execute(
        """
        INSERT INTO executions (
            id, account_id, pool_id, trade_id, broker, broker_execution_id, import_batch_id,
            action, is_combo_net, symbol, expiry, structure, net_type, price, qty, multiplier,
            gross_cashflow, commission, exchange_fee, tax, total_fees, fees_unknown,
            net_cashflow, currency, executed_at_utc, trade_date_ny, settle_date_ny,
            matched_qty, remaining_qty, unallocated_fee, source, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'CLOSE', 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '0', '0.00', ?, ?)
        """,
        (
            eid,
            trade["account_id"],
            trade["pool_id"],
            trade_id,
            broker,
            broker_execution_id,
            import_batch_id,
            trade["symbol"],
            lots_first["expiry"],
            lots_first["contract_key"],
            nt,
            str(q4(close_price)),
            str(d(preview["matched_qty"])),
            str(mult_d),
            str(gross_cf),
            str(q2(commission)),
            str(q2(exchange_fee)),
            str(q2(tax)),
            str(fees_d),
            1 if fees_unknown else 0,
            str(net_cf),
            trade["currency"],
            exec_utc,
            td_ny,
            sd_ny,
            str(d(preview["matched_qty"])),
            source,
            created_at,
        ),
    )

    for m in preview["matches"]:
        lot = _inputs["lot_index"][m["open_lot_id"]] if _inputs is not None else conn.execute("SELECT * FROM position_lots WHERE id = ?", (m["open_lot_id"],)).fetchone()
        new_rem = d(m["lot_remaining_after"])
        new_unalloc_fee = q2(d(lot["unallocated_fee"]) - d(m["allocated_open_fee"]))
        new_status = "CLOSED" if new_rem == ZERO else "OPEN"
        conn.execute(
            "UPDATE position_lots SET remaining_qty = ?, unallocated_fee = ?, status = ? WHERE id = ?",
            (str(new_rem), str(max(ZERO, new_unalloc_fee)), new_status, lot["id"]),
        )
        # Also update open execution remaining/matched fields
        open_exec = _inputs["open_index"][lot["open_execution_id"]] if _inputs is not None else conn.execute("SELECT matched_qty, remaining_qty, unallocated_fee FROM executions WHERE id = ?", (lot["open_execution_id"],)).fetchone()
        if open_exec:
            updated = dict(
                matched_qty=str(d(open_exec["matched_qty"]) + d(m["matched_qty"])),
                remaining_qty=str(max(ZERO, d(open_exec["remaining_qty"]) - d(m["matched_qty"]))),
                unallocated_fee=str(max(ZERO, q2(d(open_exec["unallocated_fee"]) - d(m["allocated_open_fee"])))))
            if _inputs is not None:
                # Carry balances forward if another lot in this same batch uses that execution.
                _inputs["open_index"][lot["open_execution_id"]] = updated
            conn.execute(
                "UPDATE executions SET matched_qty = ?, remaining_qty = ?, unallocated_fee = ? WHERE id = ?",
                (updated["matched_qty"], updated["remaining_qty"], updated["unallocated_fee"], lot["open_execution_id"]),
            )
        conn.execute(
            """
            INSERT INTO lot_matches (
                id, account_id, trade_id, open_lot_id, close_execution_id,
                matched_qty, match_method, allocated_open_cashflow, close_cashflow,
                allocated_open_fee, close_fee, realized_gross_pnl, realized_net_pnl,
                realized_date_ny, is_pending_allocation, override_audit_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _uid("MAT"),
                trade["account_id"],
                trade_id,
                lot["id"],
                eid,
                m["matched_qty"],
                match_method,
                m["allocated_open_cashflow"],
                m["close_cashflow"],
                m["allocated_open_fee"],
                m["close_fee"],
                m["realized_gross_pnl"],
                m["realized_net_pnl"],
                td_ny,
                1 if is_pending_allocation else 0,
                json.dumps({"reason": override_reason} if override_reason else {}, ensure_ascii=False),
                created_at,
            ),
        )

    # Cash ledger entries
    conn.execute(
        """
        INSERT INTO cash_ledger (
            id, account_id, pool_id, trade_id, execution_id, import_batch_id,
            entry_type, currency, amount, settled, trade_date_ny, settle_date_ny, description, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, 'TRADE_CASHFLOW', ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            _uid("CASH"),
            trade["account_id"],
            trade["pool_id"],
            trade_id,
            eid,
            import_batch_id,
            trade["currency"],
            str(gross_cf),
            1 if settled else 0,
            td_ny,
            sd_ny,
            f"平倉 {trade['symbol']} ({preview['matched_qty']} 組 @ {close_price})",
            created_at,
        ),
    )
    if fees_d != ZERO:
        conn.execute(
            """
            INSERT INTO cash_ledger (
                id, account_id, pool_id, trade_id, execution_id, import_batch_id,
                entry_type, currency, amount, settled, trade_date_ny, settle_date_ny, description, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'FEE', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _uid("CASH"),
                trade["account_id"],
                trade["pool_id"],
                trade_id,
                eid,
                import_batch_id,
                trade["currency"],
                str(-fees_d),
                1 if settled else 0,
                td_ny,
                sd_ny,
                f"平倉費用 {trade['symbol']}",
                created_at,
            ),
        )

    # Update trade status
    rem_after = d(preview["remaining_sets_after"])
    new_trade_status = "CLOSED" if rem_after == ZERO else "PARTIAL"
    conn.execute(
        """
        UPDATE trades
        SET status = ?, closed_at_utc = CASE WHEN ? = 'CLOSED' THEN ? ELSE closed_at_utc END,
            needs_reconciliation = CASE WHEN ? = 1 THEN 1 ELSE needs_reconciliation END
        WHERE id = ?
        """,
        (new_trade_status, new_trade_status, exec_utc, 1 if (fees_unknown or is_pending_allocation) else 0, trade_id),
    )
    conn.commit()

    preview["is_preview"] = False
    preview["label"] = "已確認寫入真實成交紀錄"
    preview["execution_id"] = eid
    preview["trade_status"] = new_trade_status
    preview["times"] = format_dual_times(exec_utc)
    return preview


def roll_trade(
    conn: sqlite3.Connection,
    old_trade_id: str,
    close_qty: Decimal,
    close_price: Optional[Decimal],
    new_legs: List[Dict[str, Any]],
    new_net_type: str,
    new_price: Optional[Decimal],
    new_sets: Optional[Decimal] = None,
    close_fees: Decimal = ZERO,
    open_fees: Decimal = ZERO,
    executed_at: Optional[str] = None,
    net_roll_only_price: Optional[Decimal] = None,
    net_roll_only_type: Optional[str] = None,
) -> Dict[str, Any]:
    """Roll position: strictly separates closing old trade and opening new trade under same root_trade_id.
    When only net roll credit/debit is provided (no split prices), marks old trade P&L as '待分配' (pending allocation).
    """
    old_trade = conn.execute("SELECT * FROM trades WHERE id = ?", (old_trade_id,)).fetchone()
    if not old_trade:
        raise ValueError(f"Old trade not found: {old_trade_id}")
    old_legs = [dict(r) for r in conn.execute("SELECT * FROM contract_legs WHERE trade_id = ? ORDER BY leg_index", (old_trade_id,)).fetchall()]
    roll_classification = classify_roll_direction(old_legs, new_legs)

    is_net_only = close_price is None or new_price is None
    if is_net_only:
        if net_roll_only_price is None:
            raise ValueError("須提供舊倉平倉價與新倉開倉價，或提供 Roll 淨差額（將標記為待分配）")
        # Close at 0 placeholder with pending_allocation flag; open at net roll amount
        close_res = close_trade(
            conn,
            trade_id=old_trade_id,
            close_qty=close_qty,
            close_price=ZERO,
            total_fees=close_fees,
            executed_at=executed_at,
            is_pending_allocation=True,
        )
        open_res = open_trade(
            conn,
            account_id=old_trade["account_id"],
            pool_id=old_trade["pool_id"],
            symbol=old_trade["symbol"],
            legs=new_legs,
            net_type=net_roll_only_type or new_net_type,
            price=abs(d(net_roll_only_price)),
            sets=new_sets or close_qty,
            total_fees=open_fees,
            executed_at=executed_at,
            root_trade_id=old_trade["root_trade_id"],
            parent_trade_id=old_trade_id,
            chain_type="ROLL",
        )
        conn.execute(
            "UPDATE trades SET needs_reconciliation = 1, reconciliation_note = 'Roll 僅有淨差額，舊倉損益待分配' WHERE id IN (?, ?)",
            (old_trade_id, open_res["trade_id"]),
        )
    else:
        close_res = close_trade(
            conn,
            trade_id=old_trade_id,
            close_qty=close_qty,
            close_price=d(close_price),
            total_fees=close_fees,
            executed_at=executed_at,
        )
        open_res = open_trade(
            conn,
            account_id=old_trade["account_id"],
            pool_id=old_trade["pool_id"],
            symbol=old_trade["symbol"],
            legs=new_legs,
            net_type=new_net_type,
            price=d(new_price),
            sets=new_sets or close_qty,
            total_fees=open_fees,
            executed_at=executed_at,
            root_trade_id=old_trade["root_trade_id"],
            parent_trade_id=old_trade_id,
            chain_type="ROLL",
        )

    # Mark root trade chain_type = ROLL
    conn.execute("UPDATE trades SET chain_type = 'ROLL' WHERE root_trade_id = ? AND chain_type = 'SINGLE'", (old_trade["root_trade_id"],))
    conn.execute(
        """
        INSERT INTO settlement_events (
            id, account_id, trade_id, event_type, confirmed_by, event_date_ny, details_json, created_at
        ) VALUES (?, ?, ?, 'ROLL_LINK', 'USER', ?, ?, ?)
        """,
        (
            _uid("SET"),
            old_trade["account_id"],
            open_res["trade_id"],
            ny_trade_date(format_utc(parse_iso_to_utc(executed_at))) if executed_at else current_ny_date(),
            json.dumps({"old_trade_id": old_trade_id, "new_trade_id": open_res["trade_id"], "classification": roll_classification, "pending_allocation": is_net_only}, ensure_ascii=False),
            format_utc(now_utc()),
        ),
    )
    conn.commit()

    chain = get_chain_summary(conn, old_trade["root_trade_id"])
    return {
        "roll_classification": roll_classification,
        "pending_allocation": is_net_only,
        "close_result": close_res,
        "open_result": open_res,
        "chain_summary": chain,
    }


def settle_trade(
    conn: sqlite3.Connection,
    trade_id: str,
    event_type: str,
    confirmed_by: str = "USER",
    event_date: Optional[str] = None,
    underlying_price: Optional[Decimal] = None,
    qty: Optional[Decimal] = None,
    fees: Decimal = ZERO,
    stock_trade_id_to_deliver: Optional[str] = None,
) -> Dict[str, Any]:
    """Process broker/user-confirmed EXPIRATION, WORTHLESS, ASSIGNMENT, EXERCISE, or CASH_SETTLEMENT.
    Consistent management accounting basis (Section 3 & T08 & T15):
    - Short Put Assigned: option lot closes with realized_pnl = 0 (net premium rolled into stock cost basis = strike*100 - net_premium);
      cash decreases by strike * qty * mult; stock lot created with adjusted_cost_basis = strike*qty*mult - net_premium.
      Option premium is NEVER double-counted as a second profit!
    - Covered Call Assigned (delivering stock): option net premium added to stock sale proceeds; stock lot closes;
      realized P&L reflects full Wheel cycle accurately (premium counted ONCE).
    - Cash Settlement (e.g. XSP European): settles strictly in cash; NEVER creates stock!
    """
    trade = conn.execute("SELECT * FROM trades WHERE id = ?", (trade_id,)).fetchone()
    if not trade:
        raise ValueError(f"Trade not found: {trade_id}")
    lots = conn.execute(
        "SELECT * FROM position_lots WHERE trade_id = ? AND status = 'OPEN' ORDER BY opened_at_utc ASC",
        (trade_id,),
    ).fetchall()
    if not lots:
        raise ValueError("此交易沒有未平倉批次可供結算")

    legs = [dict(r) for r in conn.execute("SELECT * FROM contract_legs WHERE trade_id = ? ORDER BY leg_index", (trade_id,)).fetchall()]
    et = event_type.upper()
    ed = event_date or current_ny_date()
    ts = format_utc(now_utc())
    fees_d = q2(fees)
    settlement_style = trade["settlement_style"]

    # Guard: XSP / European Cash-Settled options can NEVER be physically assigned stock!
    if settlement_style == "CASH_EUROPEAN" and et in ("ASSIGNMENT", "EXERCISE"):
        et = "CASH_SETTLEMENT"

    # Worthless expiration -> simply close at price 0.00
    if et in ("WORTHLESS", "EXPIRATION") and (underlying_price is None or settlement_style != "CASH_EUROPEAN"):
        total_rem = sum((d(l["remaining_qty"]) for l in lots), ZERO)
        close_res = close_trade(
            conn,
            trade_id=trade_id,
            close_qty=qty or total_rem,
            close_price=ZERO,
            total_fees=fees_d,
            executed_at=f"{ed}T16:00:00-05:00",
            source=f"{confirmed_by}_{et}",
        )
        conn.execute("UPDATE trades SET status = 'EXPIRED' WHERE id = ? AND status = 'CLOSED'", (trade_id,))
        conn.execute(
            """
            INSERT INTO settlement_events (
                id, account_id, trade_id, execution_id, event_type, confirmed_by,
                event_date_ny, cash_delta, realized_pnl_delta, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _uid("SET"),
                trade["account_id"],
                trade_id,
                close_res["execution_id"],
                et,
                confirmed_by,
                ed,
                str(-fees_d),
                close_res["this_close_net_pnl"],
                ts,
            ),
        )
        conn.commit()
        return {"event_type": et, "stock_created": False, "close_result": close_res}

    # Cash Settlement (e.g. XSP / SPX European cash-settled) -> NEVER creates stock!
    if et == "CASH_SETTLEMENT":
        if underlying_price is None:
            raise ValueError("現金結算須提供結算指數價（underlying_price）")
        spot = d(underlying_price)
        total_rem = qty or sum((d(l["remaining_qty"]) for l in lots), ZERO)
        # Intrinsic payout per share from buyer/seller legs
        from .payoff import _leg_intrinsic_at

        intrinsic_total = sum((_leg_intrinsic_at(leg, spot, total_rem) for leg in legs), ZERO)
        mult_d = d(lots[0]["multiplier"])
        per_share_settle = abs(intrinsic_total) / (total_rem * mult_d)
        settle_net_type = "CREDIT" if intrinsic_total >= ZERO else "DEBIT"
        close_res = close_trade(
            conn,
            trade_id=trade_id,
            close_qty=total_rem,
            close_price=per_share_settle,
            close_net_type=settle_net_type,
            total_fees=fees_d,
            executed_at=f"{ed}T16:15:00-05:00",
            source=f"{confirmed_by}_CASH_SETTLEMENT",
        )
        conn.execute(
            """
            INSERT INTO settlement_events (
                id, account_id, trade_id, execution_id, event_type, confirmed_by,
                event_date_ny, underlying_price, cash_delta, realized_pnl_delta, details_json, created_at
            ) VALUES (?, ?, ?, ?, 'CASH_SETTLEMENT', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                _uid("SET"),
                trade["account_id"],
                trade_id,
                close_res["execution_id"],
                confirmed_by,
                ed,
                str(q2(spot)),
                close_res["close_cashflow"],
                close_res["this_close_net_pnl"],
                json.dumps({"settlement_style": settlement_style, "stock_created": False}, ensure_ascii=False),
                ts,
            ),
        )
        conn.commit()
        return {
            "event_type": "CASH_SETTLEMENT",
            "settlement_style": settlement_style,
            "stock_created": False,
            "note": f"{trade['symbol']} 採歐式現金結算，不新增或交收任何正股。",
            "close_result": close_res,
        }

    # Physical Assignment / Exercise (Single Short Put -> Buy Stock; Single Short Call -> Deliver Stock)
    if et in ("ASSIGNMENT", "EXERCISE"):
        if len(legs) != 1 or legs[0]["asset_class"] != "OPTION":
            raise ValueError("實物指派／行使請針對單腿期權（或多腿已拆出之單腿）執行")
        leg = legs[0]
        strike = d(leg["strike"])
        mult = d(leg["multiplier"])
        lot = lots[0]
        assign_qty = d(qty) if qty is not None else d(lot["remaining_qty"])
        if assign_qty > d(lot["remaining_qty"]):
            raise ValueError("指派張數大於未平倉餘量")
        shares = assign_qty * mult
        lot_open_qty = d(lot["open_qty"])
        is_final = (d(lot["remaining_qty"]) - assign_qty) == ZERO

        alloc_open_cf = q2(d(lot["open_signed_cashflow"]) * assign_qty / lot_open_qty)
        alloc_open_fee = allocate_fee_to_cents(d(lot["open_total_fee"]), assign_qty, lot_open_qty, d(lot["unallocated_fee"]), is_final)
        net_premium = q2(alloc_open_cf - alloc_open_fee - fees_d)

        # Close option lot with 0 realized P&L on option itself (premium rolled into stock basis/proceeds!)
        new_rem = d(lot["remaining_qty"]) - assign_qty
        conn.execute(
            "UPDATE position_lots SET remaining_qty = ?, unallocated_fee = ?, status = ? WHERE id = ?",
            (str(new_rem), str(max(ZERO, q2(d(lot["unallocated_fee"]) - alloc_open_fee))), "CLOSED" if new_rem == ZERO else "OPEN", lot["id"]),
        )
        conn.execute(
            "UPDATE trades SET status = ?, closed_at_utc = ?, chain_type = 'WHEEL' WHERE id = ?",
            ("ASSIGNED" if new_rem == ZERO else "PARTIAL", ts, trade_id),
        )
        # Ensure root chain marked WHEEL
        conn.execute("UPDATE trades SET chain_type = 'WHEEL' WHERE root_trade_id = ?", (trade["root_trade_id"],))

        # Short Put Assigned -> Buy Stock at strike, net premium deducted from stock adjusted cost basis
        if leg["right"] == "PUT" and leg["side"] == "SELL":
            gross_stock_cost = q2(strike * shares)
            adjusted_stock_basis = q2(gross_stock_cost - net_premium)
            # Record stock purchase execution & lot (cash outflow at strike price!)
            stock_tid = _uid("TRD")
            stock_eid = _uid("EXE")
            stock_lot_id = _uid("LOT")
            conn.execute(
                """
                INSERT INTO trades (
                    id, account_id, pool_id, mode, root_trade_id, parent_trade_id, chain_type,
                    symbol, currency, strategy_code, strategy_name, strategy_version,
                    settlement_style, status, opened_at_utc, first_open_month, source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'WHEEL', ?, ?, 'S14', 'Wheel 持股（Put 指派接貨）', 'v2.0', 'PHYSICAL', 'OPEN', ?, ?, ?, ?)
                """,
                (
                    stock_tid,
                    trade["account_id"],
                    trade["pool_id"],
                    trade["mode"],
                    trade["root_trade_id"],
                    trade_id,
                    trade["symbol"],
                    trade["currency"],
                    f"{ed}T16:00:00Z",
                    ed[:7],
                    f"{confirmed_by}_ASSIGNMENT",
                    ts,
                ),
            )
            conn.execute(
                """
                INSERT INTO contract_legs (
                    id, trade_id, leg_index, symbol, asset_class, right, strike, multiplier, ratio, side, open_action
                ) VALUES (?, ?, 0, ?, 'STOCK', 'STOCK', ?, '1', ?, 'BUY', 'BUY')
                """,
                (_uid("LEG"), stock_tid, trade["symbol"], str(strike), str(shares)),
            )
            conn.execute(
                """
                INSERT INTO executions (
                    id, account_id, pool_id, trade_id, broker, action, is_combo_net,
                    symbol, structure, net_type, price, qty, multiplier, gross_cashflow,
                    total_fees, net_cashflow, currency, executed_at_utc, trade_date_ny,
                    settle_date_ny, matched_qty, remaining_qty, unallocated_fee, source, created_at
                ) VALUES (?, ?, ?, ?, 'ASSIGNMENT', 'ASSIGNMENT', 1, ?, 'STOCK_ASSIGNED', 'DEBIT', ?, ?, '1', ?, ?, ?, ?, ?, ?, ?, '0', ?, '0.00', ?, ?)
                """,
                (
                    stock_eid,
                    trade["account_id"],
                    trade["pool_id"],
                    stock_tid,
                    trade["symbol"],
                    str(q4(strike)),
                    str(shares),
                    str(-gross_stock_cost),
                    str(fees_d),
                    str(q2(-gross_stock_cost - fees_d)),
                    trade["currency"],
                    f"{ed}T16:00:00Z",
                    ed,
                    ed,
                    str(shares),
                    f"{confirmed_by}_ASSIGNMENT",
                    ts,
                ),
            )
            # Store adjusted_cost_basis AND open_signed_cashflow = -adjusted_stock_basis so when stock is later sold,
            # P&L = sale_proceeds - adjusted_stock_basis (premium counted ONCE, not twice!)
            conn.execute(
                """
                INSERT INTO position_lots (
                    id, account_id, pool_id, trade_id, open_execution_id, asset_class,
                    symbol, contract_key, right, strike, multiplier, side,
                    open_qty, remaining_qty, open_price, open_signed_cashflow,
                    open_total_fee, unallocated_fee, adjusted_cost_basis,
                    status, opened_at_utc, trade_date_ny
                ) VALUES (?, ?, ?, ?, ?, 'STOCK', ?, ?, 'STOCK', ?, '1', 'LONG', ?, ?, ?, ?, '0.00', '0.00', ?, 'OPEN', ?, ?)
                """,
                (
                    stock_lot_id,
                    trade["account_id"],
                    trade["pool_id"],
                    stock_tid,
                    stock_eid,
                    trade["symbol"],
                    f"{trade['symbol']}|STOCK",
                    str(strike),
                    str(shares),
                    str(shares),
                    str(q4(strike)),
                    str(-adjusted_stock_basis),
                    str(adjusted_stock_basis),
                    f"{ed}T16:00:00Z",
                    ed,
                ),
            )
            # Cash settlement of stock purchase at strike (option premium cash was ALREADY received when Put opened!)
            conn.execute(
                """
                INSERT INTO cash_ledger (
                    id, account_id, pool_id, trade_id, execution_id, entry_type, currency,
                    amount, settled, trade_date_ny, settle_date_ny, description, created_at
                ) VALUES (?, ?, ?, ?, ?, 'SETTLEMENT', ?, ?, 1, ?, ?, ?, ?)
                """,
                (
                    _uid("CASH"),
                    trade["account_id"],
                    trade["pool_id"],
                    stock_tid,
                    stock_eid,
                    trade["currency"],
                    str(-gross_stock_cost),
                    ed,
                    ed,
                    f"Short Put 被指派接貨 {int(shares)} 股 {trade['symbol']} @ {strike}",
                    ts,
                ),
            )
            if fees_d != ZERO:
                conn.execute(
                    """
                    INSERT INTO cash_ledger (
                        id, account_id, pool_id, trade_id, execution_id, entry_type, currency,
                        amount, settled, trade_date_ny, settle_date_ny, description, created_at
                    ) VALUES (?, ?, ?, ?, ?, 'FEE', ?, ?, 1, ?, ?, '指派費用', ?)
                    """,
                    (_uid("CASH"), trade["account_id"], trade["pool_id"], stock_tid, stock_eid, trade["currency"], str(-fees_d), ed, ed, ts),
                )
            conn.execute(
                """
                INSERT INTO settlement_events (
                    id, account_id, trade_id, execution_id, event_type, confirmed_by, event_date_ny,
                    option_premium_rolled_into_stock, stock_qty, stock_strike, adjusted_stock_basis,
                    cash_delta, realized_pnl_delta, details_json, created_at
                ) VALUES (?, ?, ?, ?, 'ASSIGNMENT', ?, ?, ?, ?, ?, ?, ?, '0.00', ?, ?)
                """,
                (
                    _uid("SET"),
                    trade["account_id"],
                    trade_id,
                    stock_eid,
                    confirmed_by,
                    ed,
                    str(net_premium),
                    str(shares),
                    str(strike),
                    str(adjusted_stock_basis),
                    str(-gross_stock_cost),
                    json.dumps({"stock_trade_id": stock_tid, "stock_lot_id": stock_lot_id}, ensure_ascii=False),
                    ts,
                ),
            )
            conn.commit()
            return {
                "event_type": "ASSIGNMENT",
                "direction": "SHORT_PUT_ASSIGNED_BUY_STOCK",
                "stock_created": True,
                "stock_trade_id": stock_tid,
                "stock_lot_id": stock_lot_id,
                "shares_acquired": str(shares),
                "strike_cash_outflow": str(gross_stock_cost),
                "option_premium_rolled_into_basis": str(net_premium),
                "adjusted_stock_cost_basis": str(adjusted_stock_basis),
                "adjusted_cost_per_share": str(q4(adjusted_stock_basis / shares)),
                "realized_pnl_now": "0.00",
                "note": "Short Put 淨權利金已扣入接貨成本，權利金不會重複計為第二筆盈利。",
            }

        # Covered Call Assigned -> Deliver Stock at strike, add Call net premium into sale proceeds!
        if leg["right"] == "CALL" and leg["side"] == "SELL":
            # Locate open stock lots for same account + symbol (prefer same root_trade_id or specified stock_trade_id)
            if stock_trade_id_to_deliver:
                stk_lots = conn.execute(
                    "SELECT * FROM position_lots WHERE trade_id = ? AND asset_class = 'STOCK' AND status = 'OPEN' ORDER BY opened_at_utc ASC",
                    (stock_trade_id_to_deliver,),
                ).fetchall()
            else:
                stk_lots = conn.execute(
                    """
                    SELECT pl.* FROM position_lots pl
                    JOIN trades t ON t.id = pl.trade_id
                    WHERE pl.account_id = ? AND pl.symbol = ? AND pl.asset_class = 'STOCK' AND pl.status = 'OPEN'
                    ORDER BY CASE WHEN t.root_trade_id = ? THEN 0 ELSE 1 END, pl.opened_at_utc ASC
                    """,
                    (trade["account_id"], trade["symbol"], trade["root_trade_id"]),
                ).fetchall()

            avail_shares = sum((d(sl["remaining_qty"]) for sl in stk_lots), ZERO)
            if avail_shares < shares:
                raise ValueError(f"持股不足交貨：需要 {int(shares)} 股 {trade['symbol']}，但帳面僅有 {int(avail_shares)} 股（屬裸 Call 風險缺口）")

            gross_sale_cash = q2(strike * shares)
            effective_sale_proceeds = q2(gross_sale_cash + net_premium)  # Call net premium added to sale proceeds!
            deliv_eid = _uid("EXE")
            conn.execute(
                """
                INSERT INTO executions (
                    id, account_id, pool_id, trade_id, broker, action, is_combo_net,
                    symbol, structure, net_type, price, qty, multiplier, gross_cashflow,
                    total_fees, net_cashflow, currency, executed_at_utc, trade_date_ny,
                    settle_date_ny, matched_qty, remaining_qty, unallocated_fee, source, created_at
                ) VALUES (?, ?, ?, ?, 'ASSIGNMENT', 'ASSIGNMENT', 1, ?, 'STOCK_DELIVERED', 'CREDIT', ?, ?, '1', ?, ?, ?, ?, ?, ?, ?, ?, '0', '0.00', ?, ?)
                """,
                (
                    deliv_eid,
                    trade["account_id"],
                    trade["pool_id"],
                    trade_id,
                    trade["symbol"],
                    str(q4(strike)),
                    str(shares),
                    str(gross_sale_cash),
                    str(fees_d),
                    str(q2(gross_sale_cash - fees_d)),
                    trade["currency"],
                    f"{ed}T16:00:00Z",
                    ed,
                    ed,
                    str(shares),
                    f"{confirmed_by}_ASSIGNMENT",
                    ts,
                ),
            )

            # Match FIFO against stock lots
            rem_deliver = shares
            total_cycle_realized = ZERO
            for sl in stk_lots:
                if rem_deliver <= ZERO:
                    break
                sl_rem = d(sl["remaining_qty"])
                sl_open = d(sl["open_qty"])
                take = min(sl_rem, rem_deliver)
                # Stock lot's open_signed_cashflow ALREADY reflects -adjusted_cost_basis (including Put premium!)
                alloc_basis_cf = q2(d(sl["open_signed_cashflow"]) * take / sl_open)
                alloc_proceeds = q2(effective_sale_proceeds * take / shares)
                sl_pnl = q2(alloc_basis_cf + alloc_proceeds)
                total_cycle_realized += sl_pnl

                new_sl_rem = sl_rem - take
                conn.execute(
                    "UPDATE position_lots SET remaining_qty = ?, status = ? WHERE id = ?",
                    (str(new_sl_rem), "CLOSED" if new_sl_rem == ZERO else "OPEN", sl["id"]),
                )
                if new_sl_rem == ZERO:
                    conn.execute("UPDATE trades SET status = 'CLOSED', closed_at_utc = ? WHERE id = ?", (ts, sl["trade_id"]))

                conn.execute(
                    """
                    INSERT INTO lot_matches (
                        id, account_id, trade_id, open_lot_id, close_execution_id,
                        matched_qty, match_method, allocated_open_cashflow, close_cashflow,
                        allocated_open_fee, close_fee, realized_gross_pnl, realized_net_pnl,
                        realized_date_ny, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'FIFO', ?, ?, '0.00', '0.00', ?, ?, ?, ?)
                    """,
                    (
                        _uid("MAT"),
                        trade["account_id"],
                        sl["trade_id"],
                        sl["id"],
                        deliv_eid,
                        str(take),
                        str(alloc_basis_cf),
                        str(alloc_proceeds),
                        str(sl_pnl),
                        str(sl_pnl),
                        ed,
                        ts,
                    ),
                )
                rem_deliver -= take

            # Cash settlement of stock sale at strike (Call premium cash was ALREADY received when Call opened!)
            conn.execute(
                """
                INSERT INTO cash_ledger (
                    id, account_id, pool_id, trade_id, execution_id, entry_type, currency,
                    amount, settled, trade_date_ny, settle_date_ny, description, created_at
                ) VALUES (?, ?, ?, ?, ?, 'SETTLEMENT', ?, ?, 1, ?, ?, ?, ?)
                """,
                (
                    _uid("CASH"),
                    trade["account_id"],
                    trade["pool_id"],
                    trade_id,
                    deliv_eid,
                    trade["currency"],
                    str(gross_sale_cash),
                    ed,
                    ed,
                    f"Covered Call 被指派交貨 {int(shares)} 股 {trade['symbol']} @ {strike}",
                    ts,
                ),
            )
            conn.execute(
                """
                INSERT INTO settlement_events (
                    id, account_id, trade_id, execution_id, event_type, confirmed_by, event_date_ny,
                    option_premium_rolled_into_stock, stock_qty, stock_strike,
                    cash_delta, realized_pnl_delta, created_at
                ) VALUES (?, ?, ?, ?, 'ASSIGNMENT', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _uid("SET"),
                    trade["account_id"],
                    trade_id,
                    deliv_eid,
                    confirmed_by,
                    ed,
                    str(net_premium),
                    str(-shares),
                    str(strike),
                    str(gross_sale_cash),
                    str(q2(total_cycle_realized)),
                    ts,
                ),
            )
            conn.commit()
            return {
                "event_type": "ASSIGNMENT",
                "direction": "COVERED_CALL_ASSIGNED_DELIVER_STOCK",
                "shares_delivered": str(shares),
                "strike_cash_inflow": str(gross_sale_cash),
                "call_premium_added_to_proceeds": str(net_premium),
                "effective_sale_proceeds": str(effective_sale_proceeds),
                "wheel_realized_net_pnl": str(q2(total_cycle_realized)),
                "remaining_shares_for_symbol": str(avail_shares - shares),
                "note": "Covered Call 淨權利金已併入售股收入，整輪權利金只計一次。",
            }

    raise ValueError(f"Unsupported settlement event: {event_type}")


def create_working_order(
    conn: sqlite3.Connection,
    account_id: str,
    symbol: str,
    action: str,
    ordered_qty: Decimal,
    reserved_amount: Decimal,
    pool_id: Optional[str] = None,
    status: str = "WORKING",
    limit_price: Optional[Decimal] = None,
    net_type: str = "CREDIT",
    structure_code: str = "",
    legs: Optional[List[Dict[str, Any]]] = None,
    trade_date: Optional[str] = None,
) -> Dict[str, Any]:
    """Create a PREVIEW or WORKING order.
    PREVIEW does NOT reserve capital or weekly quota; WORKING reserves both until filled or cancelled.
    """
    if pool_id:
        from .pools241 import pool as _check_active_pool
        _check_active_pool(conn,account_id,pool_id)
    st = status.upper()
    if st not in ("PREVIEW", "WORKING"):
        raise ValueError("Initial order status must be PREVIEW or WORKING")
    oid = _uid("ORD")
    ts = format_utc(now_utc())
    td = trade_date or current_ny_date()
    res = q2(reserved_amount) if st == "WORKING" else ZERO
    wk_res = res if (st == "WORKING" and action.upper() in ("OPEN", "ROLL")) else ZERO
    conn.execute(
        """
        INSERT INTO orders (
            id, account_id, pool_id, status, action, symbol, structure_code,
            ordered_qty, filled_qty, limit_price, net_type,
            reserved_amount, weekly_reserved_amount, trade_date_ny,
            created_at_utc, updated_at_utc, legs_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '0', ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            oid,
            account_id,
            pool_id,
            st,
            action.upper(),
            symbol.upper(),
            structure_code,
            str(d(ordered_qty)),
            str(q4(limit_price)) if limit_price is not None else None,
            net_type.upper(),
            str(res),
            str(wk_res),
            td,
            ts,
            ts,
            json.dumps(legs or [], ensure_ascii=False),
        ),
    )
    conn.commit()
    return dict(conn.execute("SELECT * FROM orders WHERE id = ?", (oid,)).fetchone())


def cancel_order(conn: sqlite3.Connection, order_id: str) -> Dict[str, Any]:
    """Cancel a WORKING/PARTIAL_FILLED order and release all unfilled reserve & weekly quota."""
    ord_row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not ord_row:
        raise ValueError(f"Order not found: {order_id}")
    ts = format_utc(now_utc())
    conn.execute(
        "UPDATE orders SET status = 'CANCELLED', reserved_amount = '0.00', weekly_reserved_amount = '0.00', updated_at_utc = ? WHERE id = ?",
        (ts, order_id),
    )
    conn.commit()
    return dict(conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone())


def _apply_order_fill(conn: sqlite3.Connection, order_id: str, fill_qty: Decimal) -> None:
    ord_row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not ord_row:
        return
    ordered = d(ord_row["ordered_qty"])
    prev_filled = d(ord_row["filled_qty"])
    new_filled = min(ordered, prev_filled + fill_qty)
    unfilled_ratio = (ordered - new_filled) / ordered if ordered > ZERO else ZERO
    orig_res = d(ord_row["reserved_amount"])
    orig_wk = d(ord_row["weekly_reserved_amount"])
    prev_unfilled_ratio = (ordered - prev_filled) / ordered if ordered > ZERO else Decimal("1")
    scale = (unfilled_ratio / prev_unfilled_ratio) if prev_unfilled_ratio > ZERO else ZERO
    new_res = q2(orig_res * scale) if new_filled < ordered else ZERO
    new_wk = q2(orig_wk * scale) if new_filled < ordered else ZERO
    new_status = "FILLED" if new_filled >= ordered else "PARTIAL_FILLED"
    conn.execute(
        "UPDATE orders SET filled_qty = ?, status = ?, reserved_amount = ?, weekly_reserved_amount = ?, updated_at_utc = ? WHERE id = ?",
        (str(new_filled), new_status, str(new_res), str(new_wk), format_utc(now_utc()), order_id),
    )


def upsert_quote(
    conn: sqlite3.Connection,
    symbol: str,
    contract_key: str,
    bid: Optional[Decimal] = None,
    ask: Optional[Decimal] = None,
    mid: Optional[Decimal] = None,
    mark_price: Optional[Decimal] = None,
    price_basis: str = "MID",
    source: str = "MANUAL",
    quoted_at_utc: Optional[str] = None,
    is_stale: bool = False,
    underlying_price: Optional[Decimal] = None,
    iv: Optional[Decimal] = None,
    delta: Optional[Decimal] = None,
) -> Dict[str, Any]:
    if mid is None and bid is not None and ask is not None:
        mid = q4((d(bid) + d(ask)) / Decimal("2"))
    if mark_price is None:
        if price_basis == "BID" and bid is not None:
            mark_price = d(bid)
        elif price_basis == "ASK" and ask is not None:
            mark_price = d(ask)
        else:
            mark_price = mid
    ts = format_utc(parse_iso_to_utc(quoted_at_utc)) if quoted_at_utc else format_utc(now_utc())
    qid = _uid("QT")
    conn.execute(
        """
        INSERT INTO quotes (
            id, symbol, contract_key, bid, ask, mid, mark_price, price_basis,
            source, quoted_at_utc, is_stale, underlying_price, iv, delta
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(contract_key) DO UPDATE SET
            bid=excluded.bid, ask=excluded.ask, mid=excluded.mid,
            mark_price=excluded.mark_price, price_basis=excluded.price_basis,
            source=excluded.source, quoted_at_utc=excluded.quoted_at_utc,
            is_stale=excluded.is_stale, underlying_price=excluded.underlying_price,
            iv=excluded.iv, delta=excluded.delta
        """,
        (
            qid,
            symbol.upper(),
            contract_key,
            str(q4(bid)) if bid is not None else None,
            str(q4(ask)) if ask is not None else None,
            str(q4(mid)) if mid is not None else None,
            str(q4(mark_price)) if mark_price is not None else None,
            price_basis.upper(),
            source,
            ts,
            1 if is_stale else 0,
            str(q2(underlying_price)) if underlying_price is not None else None,
            str(q4(iv)) if iv is not None else None,
            str(q4(delta)) if delta is not None else None,
        ),
    )
    conn.commit()
    return dict(conn.execute("SELECT * FROM quotes WHERE contract_key = ?", (contract_key,)).fetchone())


def compute_unrealized_summary(
    conn: sqlite3.Connection,
    account_id: str,
    pool_id: Optional[str] = None, *, snapshot=None,
) -> Dict[str, Any]:
    """Compute unrealized P&L strictly from open lots & fresh quotes.
    Formula: remaining_open_signed_cashflow + hypothetical_close_signed_cashflow - unallocated_open_fee.
    Missing / stale quotes are NEVER filled as 0 — reports known subtotal + missing_count!
    """
    sql = "SELECT * FROM position_lots WHERE account_id = ? AND status = 'OPEN' AND CAST(remaining_qty AS REAL) > 0"
    params: List[Any] = [account_id]
    if pool_id:
        sql += " AND pool_id = ?"
        params.append(pool_id)
    from .pg_adapter import PgUnit
    if isinstance(conn,PgUnit):
        sql = """SELECT l.*,q.mark_price,q.is_stale,q.quoted_at_utc,q.price_basis,q.source
          FROM (""" + sql + """) l LEFT JOIN quotes q
            ON (l.owner_user_id,l.contract_key)=(q.owner_user_id,q.contract_key) ORDER BY l.rowid"""
    if snapshot is not None:
        lots = [l for l in snapshot["marked"] if not pool_id or l["pool_id"]==pool_id]
    else:
        lots = conn.execute(sql, params).fetchall()

    known_subtotal = ZERO
    missing_quote_count = 0
    stale_quote_count = 0
    items: List[Dict[str, Any]] = []

    for lot in lots:
        qrow = lot if isinstance(conn,PgUnit) else conn.execute(
            "SELECT * FROM quotes WHERE contract_key = ?", (lot["contract_key"],)).fetchone()
        rem_qty = d(lot["remaining_qty"])
        open_qty = d(lot["open_qty"])
        mult = d(lot["multiplier"])
        rem_open_cf = q2(d(lot["open_signed_cashflow"]) * rem_qty / open_qty)
        unalloc_fee = d(lot["unallocated_fee"])

        if not qrow or qrow["mark_price"] is None:
            missing_quote_count += 1
            items.append(
                {
                    "lot_id": lot["id"],
                    "trade_id": lot["trade_id"],
                    "symbol": lot["symbol"],
                    "contract_key": lot["contract_key"],
                    "remaining_qty": str(rem_qty),
                    "unrealized_net_pnl": None,
                    "status": "MISSING_QUOTE",
                    "note": "欠報價（不填 0）",
                }
            )
            continue

        if qrow["is_stale"]:
            stale_quote_count += 1
            items.append(
                {
                    "lot_id": lot["id"],
                    "trade_id": lot["trade_id"],
                    "symbol": lot["symbol"],
                    "contract_key": lot["contract_key"],
                    "remaining_qty": str(rem_qty),
                    "unrealized_net_pnl": None,
                    "status": "STALE_QUOTE",
                    "quoted_at_utc": qrow["quoted_at_utc"],
                    "note": "報價已過期（不填 0）",
                }
            )
            continue

        mark = d(qrow["mark_price"])
        # Hypothetical close cashflow: SHORT lot buys back (DEBIT = -), LONG lot sells (CREDIT = +)
        hyp_close_cf = q2((-mark if lot["side"] == "SHORT" else mark) * rem_qty * mult)
        unrealized = q2(rem_open_cf + hyp_close_cf - unalloc_fee)
        known_subtotal += unrealized
        items.append(
            {
                "lot_id": lot["id"],
                "trade_id": lot["trade_id"],
                "symbol": lot["symbol"],
                "contract_key": lot["contract_key"],
                "remaining_qty": str(rem_qty),
                "mark_price": str(mark),
                "price_basis": qrow["price_basis"],
                "quote_source": qrow["source"],
                "quoted_at": format_dual_times(qrow["quoted_at_utc"]),
                "remaining_open_cashflow": str(rem_open_cf),
                "hypothetical_close_cashflow": str(hyp_close_cf),
                "unallocated_open_fee": str(unalloc_fee),
                "estimated_close_fee": None,
                "unrealized_net_pnl": str(unrealized),
                "status": "VALID",
            }
        )

    missing_total = missing_quote_count + stale_quote_count
    return {
        "known_unrealized_subtotal": str(q2(known_subtotal)),
        "missing_quote_count": missing_quote_count,
        "stale_quote_count": stale_quote_count,
        "missing_or_stale_count": missing_total,
        "is_partial_estimate": missing_total > 0,
        "open_lot_count": len(lots),
        "items": items,
    }


def get_chain_summary(conn: sqlite3.Connection, root_trade_id: str) -> Dict[str, Any]:
    """Summarize an entire Roll or Wheel chain: net cashflow, realized P&L, open status, never conflating cashflow with realized profit!"""
    trades = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM trades WHERE root_trade_id = ? ORDER BY opened_at_utc ASC, rowid ASC",
            (root_trade_id,),
        ).fetchall()
    ]
    if not trades:
        raise ValueError(f"Chain not found: {root_trade_id}")

    tids = [t["id"] for t in trades]
    placeholders = ",".join("?" for _ in tids)
    execs = conn.execute(
        f"SELECT * FROM executions WHERE trade_id IN ({placeholders}) AND is_void = 0 ORDER BY executed_at_utc ASC",
        tids,
    ).fetchall()
    matches = conn.execute(
        f"SELECT * FROM lot_matches WHERE trade_id IN ({placeholders})",
        tids,
    ).fetchall()
    open_lots = conn.execute(
        f"SELECT * FROM position_lots WHERE trade_id IN ({placeholders}) AND status = 'OPEN'",
        tids,
    ).fetchall()

    cumulative_net_cashflow = sum((d(e["net_cashflow"]) for e in execs), ZERO)
    cumulative_realized_net_pnl = sum((d(m["realized_net_pnl"]) for m in matches), ZERO)
    total_fees = sum((d(e["total_fees"]) for e in execs), ZERO)
    has_open = len(open_lots) > 0

    return {
        "root_trade_id": root_trade_id,
        "chain_type": trades[0]["chain_type"],
        "symbol": trades[0]["symbol"],
        "trade_count": len(trades),
        "has_open_positions": has_open,
        "open_lot_count": len(open_lots),
        "cumulative_net_cashflow": str(q2(cumulative_net_cashflow)),
        "cumulative_realized_net_pnl": str(q2(cumulative_realized_net_pnl)),
        "total_fees": str(q2(total_fees)),
        "note": "整段累計現金流不等於已實現盈利；未平倉新倉仍承擔風險。" if has_open else "整段所有腿已完全平倉或結算。",
        "trades": trades,
    }


def get_trade_timeline(conn: sqlite3.Connection, trade_id: str) -> Dict[str, Any]:
    trade = conn.execute("SELECT * FROM trades WHERE id = ?", (trade_id,)).fetchone()
    if not trade:
        raise ValueError(f"Trade not found: {trade_id}")
    legs = [dict(r) for r in conn.execute("SELECT * FROM contract_legs WHERE trade_id = ? ORDER BY leg_index", (trade_id,)).fetchall()]
    execs = [dict(r) for r in conn.execute("SELECT * FROM executions WHERE trade_id = ? ORDER BY executed_at_utc ASC", (trade_id,)).fetchall()]
    lots = [dict(r) for r in conn.execute("SELECT * FROM position_lots WHERE trade_id = ? ORDER BY opened_at_utc ASC", (trade_id,)).fetchall()]
    matches = [dict(r) for r in conn.execute("SELECT * FROM lot_matches WHERE trade_id = ? ORDER BY created_at ASC", (trade_id,)).fetchall()]
    settlements = [dict(r) for r in conn.execute("SELECT * FROM settlement_events WHERE trade_id = ? ORDER BY created_at ASC", (trade_id,)).fetchall()]
    review_row = conn.execute("SELECT * FROM reviews WHERE trade_id = ?", (trade_id,)).fetchone()

    for e in execs:
        e["times"] = format_dual_times(e["executed_at_utc"])

    return {
        "trade": dict(trade),
        "legs": legs,
        "executions": execs,
        "lots": lots,
        "lot_matches": matches,
        "settlement_events": settlements,
        "review": dict(review_row) if review_row else None,
        "chain": get_chain_summary(conn, trade["root_trade_id"]),
    }


def reverse_execution(conn: sqlite3.Connection, execution_id: str, reason: str = "修正／作廢沖銷") -> Dict[str, Any]:
    """Void an execution via a reversal event (never silently deletes history!) and rebuild open lot state."""
    ex = conn.execute("SELECT * FROM executions WHERE id = ?", (execution_id,)).fetchone()
    if not ex:
        raise ValueError(f"Execution not found: {execution_id}")
    if ex["is_void"]:
        raise ValueError("此成交已經沖銷作廢")

    ts = format_utc(now_utc())
    rev_id = _uid("REV")
    conn.execute("UPDATE executions SET is_void = 1 WHERE id = ?", (execution_id,))
    # Insert audit reversal execution
    conn.execute(
        """
        INSERT INTO executions (
            id, account_id, pool_id, trade_id, broker, action, is_combo_net,
            symbol, expiry, structure, net_type, price, qty, multiplier,
            gross_cashflow, total_fees, net_cashflow, currency,
            executed_at_utc, trade_date_ny, settle_date_ny, is_void,
            reverses_execution_id, source, raw_json, created_at
        ) VALUES (?, ?, ?, ?, ?, 'REVERSAL', ?, ?, ?, ?, 'EVEN', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, 'REVERSAL', ?, ?)
        """,
        (
            rev_id,
            ex["account_id"],
            ex["pool_id"],
            ex["trade_id"],
            ex["broker"],
            ex["is_combo_net"],
            ex["symbol"],
            ex["expiry"],
            ex["structure"],
            ex["price"],
            ex["qty"],
            ex["multiplier"],
            str(-d(ex["gross_cashflow"])),
            str(-d(ex["total_fees"])),
            str(-d(ex["net_cashflow"])),
            ex["currency"],
            ts,
            ex["trade_date_ny"],
            ex["settle_date_ny"],
            execution_id,
            json.dumps({"reason": reason}, ensure_ascii=False),
            ts,
        ),
    )
    # Void related cash ledger rows and insert offsetting audit entry
    conn.execute("UPDATE cash_ledger SET is_void = 1 WHERE execution_id = ?", (execution_id,))
    # Void lots opened by this execution or unwind lot_matches closed by this execution
    if ex["action"] == "OPEN":
        conn.execute("UPDATE position_lots SET status = 'VOID', remaining_qty = '0' WHERE open_execution_id = ?", (execution_id,))
        conn.execute("UPDATE trades SET status = 'VOID' WHERE id = ?", (ex["trade_id"],))
    elif ex["action"] == "CLOSE":
        matches = conn.execute("SELECT * FROM lot_matches WHERE close_execution_id = ?", (execution_id,)).fetchall()
        for m in matches:
            lot = conn.execute("SELECT * FROM position_lots WHERE id = ?", (m["open_lot_id"],)).fetchone()
            if lot:
                restored_rem = d(lot["remaining_qty"]) + d(m["matched_qty"])
                restored_fee = q2(d(lot["unallocated_fee"]) + d(m["allocated_open_fee"]))
                conn.execute(
                    "UPDATE position_lots SET remaining_qty = ?, unallocated_fee = ?, status = 'OPEN' WHERE id = ?",
                    (str(restored_rem), str(restored_fee), lot["id"]),
                )
        from .pg_adapter import PgUnit
        if isinstance(conn, PgUnit):
            conn.execute(
                """
                UPDATE lot_matches
                SET matched_qty = '0', allocated_open_cashflow = '0.00', close_cashflow = '0.00',
                    allocated_open_fee = '0.00', close_fee = '0.00',
                    realized_gross_pnl = '0.00', realized_net_pnl = '0.00',
                    override_audit_json = '{"voided":true,"reason":"execution_reversed"}'
                WHERE close_execution_id = ?
                """,
                (execution_id,),
            )
        else:
            conn.execute("DELETE FROM lot_matches WHERE close_execution_id = ?", (execution_id,))
        # Re-evaluate trade status
        rem_sum = sum(
            (d(r["remaining_qty"]) for r in conn.execute("SELECT remaining_qty FROM position_lots WHERE trade_id = ? AND status = 'OPEN'", (ex["trade_id"],)).fetchall()),
            ZERO,
        )
        conn.execute("UPDATE trades SET status = ? WHERE id = ?", ("OPEN" if rem_sum > ZERO else "CLOSED", ex["trade_id"]))
    conn.commit()
    return {"reversed_execution_id": execution_id, "reversal_id": rev_id, "reason": reason}
