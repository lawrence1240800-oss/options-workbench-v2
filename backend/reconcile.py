from __future__ import annotations

import json
import sqlite3
import uuid
from decimal import Decimal
from typing import Any, Dict, Optional

from .ledger import compute_book_cash
from .money import ZERO, current_ny_date, d, format_utc, now_utc, q2


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def run_daily_reconciliation(
    conn: sqlite3.Connection,
    account_id: str,
    reconcile_date: Optional[str] = None,
    broker_cash: Optional[Decimal] = None,
    broker_shares: Optional[Dict[str, Decimal]] = None,
    broker_contracts: Optional[Dict[str, Decimal]] = None,
    broker_fees: Optional[Decimal] = None,
    broker_realized_pnl: Optional[Decimal] = None,
    notes: str = "",
) -> Dict[str, Any]:
    """Daily reconciliation comparing App ledger vs Broker statements for cash, shares, contracts, fees, and realized P&L."""
    rdate = reconcile_date or current_ny_date()
    cash_info = compute_book_cash(conn, account_id)
    app_cash = d(cash_info["base_currency_book_cash"])

    # App open shares by symbol
    app_shares: Dict[str, str] = {}
    for row in conn.execute(
        "SELECT symbol, remaining_qty FROM position_lots WHERE account_id = ? AND asset_class = 'STOCK' AND status = 'OPEN'",
        (account_id,),
    ).fetchall():
        sym = row["symbol"]
        app_shares[sym] = str(d(app_shares.get(sym, "0")) + d(row["remaining_qty"]))

    # App open option contracts by contract_key
    app_contracts: Dict[str, str] = {}
    for row in conn.execute(
        "SELECT contract_key, remaining_qty FROM position_lots WHERE account_id = ? AND asset_class != 'STOCK' AND status = 'OPEN'",
        (account_id,),
    ).fetchall():
        ck = row["contract_key"]
        app_contracts[ck] = str(d(app_contracts.get(ck, "0")) + d(row["remaining_qty"]))

    # App cumulative fees & realized P&L up to reconcile_date
    app_fees = sum(
        (
            d(r["total_fees"])
            for r in conn.execute(
                "SELECT total_fees FROM executions WHERE account_id = ? AND is_void = 0 AND trade_date_ny <= ?",
                (account_id, rdate),
            ).fetchall()
        ),
        ZERO,
    )
    app_realized = sum(
        (
            d(r["realized_net_pnl"])
            for r in conn.execute(
                "SELECT realized_net_pnl FROM lot_matches WHERE account_id = ? AND realized_date_ny <= ?",
                (account_id, rdate),
            ).fetchall()
        ),
        ZERO,
    )

    discrepancies = []
    cash_diff = None
    if broker_cash is not None:
        cash_diff = q2(d(broker_cash) - app_cash)
        if cash_diff != ZERO:
            discrepancies.append(f"現金差異：券商 ${q2(broker_cash)} vs 帳面 ${app_cash}（差額 ${cash_diff}）")

    fees_diff = None
    if broker_fees is not None:
        fees_diff = q2(d(broker_fees) - q2(app_fees))
        if fees_diff != ZERO:
            discrepancies.append(f"費用差異：券商 ${q2(broker_fees)} vs 帳面 ${q2(app_fees)}（差額 ${fees_diff}）")

    realized_diff = None
    if broker_realized_pnl is not None:
        realized_diff = q2(d(broker_realized_pnl) - q2(app_realized))
        if realized_diff != ZERO:
            discrepancies.append(f"已實現盈虧差異：券商 ${q2(broker_realized_pnl)} vs 帳面 ${q2(app_realized)}（差額 ${realized_diff}；請留意稅務口徑與管理口徑差異）")

    if broker_shares is not None:
        norm_bs = {k.upper(): str(d(v)) for k, v in broker_shares.items()}
        if norm_bs != app_shares:
            discrepancies.append(f"持股數量差異：券商 {norm_bs} vs 帳面 {app_shares}")
    else:
        norm_bs = {}

    if broker_contracts is not None:
        norm_bc = {k: str(d(v)) for k, v in broker_contracts.items()}
        if norm_bc != app_contracts:
            discrepancies.append(f"期權合約餘量差異：券商 {norm_bc} vs 帳面 {app_contracts}")
    else:
        norm_bc = {}

    status = "MATCHED" if not discrepancies else "DISCREPANCY"
    rid = _uid("REC")
    ts = format_utc(now_utc())
    conn.execute(
        """
        INSERT INTO reconciliations (
            id, account_id, reconcile_date_ny, broker_cash, app_cash, cash_diff,
            broker_shares_json, app_shares_json, broker_contracts_json, app_contracts_json,
            broker_fees, app_fees, broker_realized_pnl, app_realized_pnl, status, notes, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            rid,
            account_id,
            rdate,
            str(q2(broker_cash)) if broker_cash is not None else None,
            str(q2(app_cash)),
            str(cash_diff) if cash_diff is not None else None,
            json.dumps(norm_bs, ensure_ascii=False),
            json.dumps(app_shares, ensure_ascii=False),
            json.dumps(norm_bc, ensure_ascii=False),
            json.dumps(app_contracts, ensure_ascii=False),
            str(q2(broker_fees)) if broker_fees is not None else None,
            str(q2(app_fees)),
            str(q2(broker_realized_pnl)) if broker_realized_pnl is not None else None,
            str(q2(app_realized)),
            status,
            notes,
            ts,
        ),
    )
    conn.commit()
    return {
        "reconciliation_id": rid,
        "reconcile_date_ny": rdate,
        "status": status,
        "app_cash": str(q2(app_cash)),
        "broker_cash": str(q2(broker_cash)) if broker_cash is not None else None,
        "cash_diff": str(cash_diff) if cash_diff is not None else None,
        "app_shares": app_shares,
        "app_contracts": app_contracts,
        "app_fees": str(q2(app_fees)),
        "app_realized_pnl": str(q2(app_realized)),
        "discrepancies": discrepancies,
        "note": "本對帳表用於管理口徑核對及調節差異，不作稅務報表。",
    }
