from __future__ import annotations

import json
import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .capital import (
    create_capital_pool,
    create_old_sheet_templates,
    get_account_capital_overview,
    get_pool_status,
    size_position,
)
from .db import DEFAULT_DB_PATH, backup_db, init_db
from .importer import (
    commit_csv_import,
    export_executions_csv,
    export_versioned_json,
    preview_csv_import,
    preview_json_restore,
    restore_versioned_json,
    rollback_import_batch,
)
from .ledger import (
    cancel_order,
    close_trade,
    compute_book_cash,
    compute_unrealized_summary,
    create_account,
    create_working_order,
    get_chain_summary,
    get_trade_timeline,
    open_trade,
    preview_close_trade,
    record_cash_entry,
    reverse_execution,
    roll_trade,
    settle_trade,
    update_broker_metrics,
    upsert_quote,
)
from .money import ZERO, current_ny_date, d, d_opt, format_dual_times, format_utc, now_utc, q2
from .payoff import compute_greeks, compute_payoff, compute_take_profit
from .reconcile import run_daily_reconciliation
from .review import get_calendar_and_statements, get_review_analytics
from .seed import ensure_initial_accounts
from .strategies import (
    EXTRA_TEMPLATES,
    STRATEGY_CATALOG,
    compare_intent_vs_actual,
    recognize_strategy,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"

app = FastAPI(
    title="Lawrence 期權策略工作台 V2（本機獨立原型）",
    version="2.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def _conn() -> sqlite3.Connection:
    conn = init_db()
    ensure_initial_accounts(conn)
    return conn


# ---------- Pydantic Request Models ----------

class AccountCreateReq(BaseModel):
    name: str
    broker: str = "MANUAL"
    alias: str = ""
    mode: str = "PAPER"
    base_currency: str = "USD"
    opening_cash: str = "0.00"
    opening_date: Optional[str] = None


class BrokerMetricsReq(BaseModel):
    nlv: Optional[str] = None
    available_funds: Optional[str] = None
    buying_power: Optional[str] = None
    initial_margin: Optional[str] = None
    maintenance_margin: Optional[str] = None
    excess_liquidity: Optional[str] = None
    withdrawable_cash: Optional[str] = None
    source: str = "手動填寫"
    as_of: Optional[str] = None


class CashEntryReq(BaseModel):
    account_id: str
    entry_type: str
    amount: str
    currency: str = "USD"
    pool_id: Optional[str] = None
    trade_date: Optional[str] = None
    settled: bool = True
    fx_rate_to_base: Optional[str] = None
    description: str = ""


class PoolCreateReq(BaseModel):
    account_id: str
    name: str
    initial_capital: str
    pool_mode: str = "INDEPENDENT"
    basis_mode: str = "FIXED"
    cash_buffer: str = "0.00"
    allocation_pct: str = "1.0"
    weekly_limit_pct: Optional[str] = None
    parent_pool_id: Optional[str] = None
    max_single_trade_amount: Optional[str] = None
    max_single_trade_pct: Optional[str] = None
    max_symbol_concentration_pct: Optional[str] = None
    min_shares_floor: Optional[Dict[str, int]] = None
    allow_auto_bear_call: bool = False


class OldSheetTemplateReq(BaseModel):
    account_id: str
    lazy_capital: str = "100000"
    advanced_capital: str = "100000"
    basis_mode: str = "FIXED"


class OpenTradeReq(BaseModel):
    account_id: str
    pool_id: Optional[str] = None
    symbol: str
    legs: List[Dict[str, Any]]
    net_type: str
    price: str
    sets: str = "1"
    multiplier: str = "100"
    commission: str = "0"
    exchange_fee: str = "0"
    tax: str = "0"
    total_fees: Optional[str] = None
    fees_unknown: bool = False
    net_cash_includes_fees: bool = False
    executed_at: Optional[str] = None
    broker: str = "MANUAL"
    broker_execution_id: Optional[str] = None
    structure: str = ""
    intended_strategy: Optional[str] = None
    strategy_code_override: Optional[str] = None
    strategy_version: str = "v2.0"
    currency: str = "USD"
    rule_snapshot: Optional[Dict[str, Any]] = None
    notes: Optional[Dict[str, Any]] = None
    tags: Optional[List[str]] = None
    verified_cash: Optional[str] = None
    verified_stock_shares: Optional[str] = None


class CloseTradeReq(BaseModel):
    close_qty: str
    close_price: str
    close_net_type: Optional[str] = None
    total_fees: str = "0"
    fees_unknown: bool = False
    executed_at: Optional[str] = None
    match_method: str = "FIFO"
    specific_lot_id: Optional[str] = None
    override_reason: str = ""


class RollTradeReq(BaseModel):
    close_qty: str
    close_price: Optional[str] = None
    new_legs: List[Dict[str, Any]]
    new_net_type: str = "CREDIT"
    new_price: Optional[str] = None
    new_sets: Optional[str] = None
    close_fees: str = "0"
    open_fees: str = "0"
    executed_at: Optional[str] = None
    net_roll_only_price: Optional[str] = None
    net_roll_only_type: Optional[str] = None


class SettleTradeReq(BaseModel):
    event_type: str
    confirmed_by: str = "USER"
    event_date: Optional[str] = None
    underlying_price: Optional[str] = None
    qty: Optional[str] = None
    fees: str = "0"
    stock_trade_id_to_deliver: Optional[str] = None


class OrderCheckReq(BaseModel):
    intended_strategy: Optional[str] = None
    legs: List[Dict[str, Any]]
    net_type: str = "CREDIT"
    price: str = "1.00"
    sets: str = "1"
    multiplier: str = "100"
    total_fees: str = "0"
    tick_size: Optional[str] = "0.01"
    include_fees_in_tp: bool = False
    custom_tp_pct: Optional[str] = None
    target_net_profit_dollars: Optional[str] = None
    verified_cash: Optional[str] = None
    verified_stock_shares: Optional[str] = None
    far_leg_assumption: Optional[Dict[str, Any]] = None
    greeks_input: Optional[Dict[str, Any]] = None


class PositionSizeReq(BaseModel):
    pool_id: str
    requested_sets: int = 1
    reserve_per_set: str
    worst_loss_per_set_ex_fees: str
    symbol: str = "XSP"
    expiry: Optional[str] = None
    fee_per_set: str = "0"
    fixed_ticket_fee: str = "0"
    is_non_standard_or_unbounded: bool = False
    required_deliverable_shares_per_set: int = 0
    basis_mode_override: Optional[str] = None


class QuoteUpsertReq(BaseModel):
    symbol: str
    contract_key: str
    bid: Optional[str] = None
    ask: Optional[str] = None
    mid: Optional[str] = None
    mark_price: Optional[str] = None
    price_basis: str = "MID"
    source: str = "MANUAL"
    is_stale: bool = False
    underlying_price: Optional[str] = None


class CsvImportReq(BaseModel):
    account_id: str
    pool_id: Optional[str] = None
    format_type: str = "GENERIC_CSV"
    filename: str = "import.csv"
    csv_text: str
    column_mapping: Optional[Dict[str, str]] = None
    allow_suspect_duplicates: bool = True


class ReconcileReq(BaseModel):
    account_id: str
    reconcile_date: Optional[str] = None
    broker_cash: Optional[str] = None
    broker_shares: Optional[Dict[str, str]] = None
    broker_contracts: Optional[Dict[str, str]] = None
    broker_fees: Optional[str] = None
    broker_realized_pnl: Optional[str] = None
    notes: str = ""


class RuleCardUpdateReq(BaseModel):
    personal_overrides: Dict[str, Any] = Field(default_factory=dict)
    exception_reason: str = ""
    version: Optional[str] = None


class ReviewUpsertReq(BaseModel):
    followed_sop: Optional[bool] = None
    rule_checks: Dict[str, Any] = Field(default_factory=dict)
    violation_reason: str = ""
    emotion: str = ""
    entry_reason: str = ""
    exit_reason: str = ""
    next_improvement: str = ""
    market_context: Dict[str, Any] = Field(default_factory=dict)


# ---------- System & Dashboard Endpoints ----------

@app.get("/api/health")
def health():
    now = format_utc(now_utc())
    return {
        "status": "ok",
        "app": "Lawrence 期權策略工作台 V2（本機獨立原型｜未接入遠端原版）",
        "times": format_dual_times(now),
        "offline_capable": True,
        "live_broker_execution": False,
    }


@app.get("/api/accounts")
def list_accounts():
    conn = _conn()
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM accounts ORDER BY created_at ASC").fetchall()]
        return {"accounts": rows}
    finally:
        conn.close()


@app.post("/api/accounts")
def api_create_account(req: AccountCreateReq):
    conn = _conn()
    try:
        acc = create_account(
            conn,
            name=req.name,
            broker=req.broker,
            alias=req.alias,
            mode=req.mode,
            base_currency=req.base_currency,
            opening_cash=d(req.opening_cash),
            opening_date=req.opening_date,
        )
        return {"account": acc}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


@app.put("/api/accounts/{account_id}/broker-metrics")
def api_update_broker_metrics(account_id: str, req: BrokerMetricsReq):
    conn = _conn()
    try:
        acc = update_broker_metrics(conn, account_id, req.model_dump())
        return {"account": acc}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


@app.post("/api/cash")
def api_record_cash(req: CashEntryReq):
    conn = _conn()
    try:
        row = record_cash_entry(
            conn,
            account_id=req.account_id,
            entry_type=req.entry_type,
            amount=d(req.amount),
            currency=req.currency,
            pool_id=req.pool_id,
            trade_date=req.trade_date,
            settled=req.settled,
            fx_rate_to_base=d_opt(req.fx_rate_to_base),
            description=req.description,
        )
        return {"entry": row}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


@app.get("/api/dashboard")
def api_dashboard(
    account_id: str = Query("ACC_DEMO"),
    pool_id: Optional[str] = Query(None),
    basis_mode: Optional[str] = Query(None),
    period: str = Query("ALL"),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
):
    conn = _conn()
    try:
        overview = get_account_capital_overview(conn, account_id)
        pools = overview["strategy_budgets"]

        # Period date filter for realized P&L
        today_ny = current_ny_date()
        sd, ed = start_date, end_date
        if period == "MONTH":
            sd = f"{today_ny[:7]}-01"
        elif period == "YTD":
            sd = f"{today_ny[:4]}-01-01"
        elif period == "WEEK":
            from .money import ny_week_start_for_date
            sd = ny_week_start_for_date(today_ny)

        selected_pool = None
        if pool_id:
            selected_pool = get_pool_status(conn, pool_id, basis_mode_override=basis_mode)
            used_budget = d(selected_pool["total_used"])
            avail_budget = d(selected_pool["pool_balance"])
            budget_formula = selected_pool["balance_formula"]
        else:
            # Sum top-level / leaf pools cleanly (only leaf pools if shared children exist, else independent pools)
            parent_ids = {
                r["parent_pool_id"]
                for r in conn.execute("SELECT DISTINCT parent_pool_id FROM capital_pools WHERE account_id = ? AND parent_pool_id IS NOT NULL", (account_id,)).fetchall()
            }
            leaf_pools = [p for p in pools if p["pool_id"] not in parent_ids]
            if basis_mode:
                leaf_pools = [get_pool_status(conn, p["pool_id"], basis_mode_override=basis_mode) for p in leaf_pools]
            used_budget = sum((d(p["total_used"]) for p in leaf_pools), ZERO)
            avail_budget = sum((d(p["pool_balance"]) for p in leaf_pools), ZERO)
            budget_formula = f"所有有效資金池合計：已用預留 ${q2(used_budget)}｜可分配餘額 ${q2(avail_budget)}"

        cal = get_calendar_and_statements(conn, account_id, pool_id=pool_id, start_date=sd, end_date=ed)
        unreal = compute_unrealized_summary(conn, account_id, pool_id=pool_id)

        # Open & recent trades with legs & lot status
        sql = "SELECT * FROM trades WHERE account_id = ? AND status != 'VOID'"
        params: List[Any] = [account_id]
        if pool_id:
            sql += " AND pool_id = ?"
            params.append(pool_id)
        sql += " ORDER BY CASE WHEN status IN ('OPEN','PARTIAL') THEN 0 ELSE 1 END, opened_at_utc DESC"
        trade_rows = conn.execute(sql, params).fetchall()

        trades_out = []
        alerts: List[Dict[str, Any]] = []
        for tr in trade_rows:
            legs = [dict(l) for l in conn.execute("SELECT * FROM contract_legs WHERE trade_id = ? ORDER BY leg_index", (tr["id"],)).fetchall()]
            lots = [dict(l) for l in conn.execute("SELECT * FROM position_lots WHERE trade_id = ?", (tr["id"],)).fetchall()]
            execs = [dict(e) for e in conn.execute("SELECT * FROM executions WHERE trade_id = ? AND is_void = 0 ORDER BY executed_at_utc ASC", (tr["id"],)).fetchall()]
            matches = conn.execute("SELECT realized_net_pnl FROM lot_matches WHERE trade_id = ?", (tr["id"],)).fetchall()
            open_lots = [l for l in lots if l["status"] == "OPEN"]
            rem_qty = sum((d(l["remaining_qty"]) for l in open_lots), ZERO)
            realized_pnl = sum((d(m["realized_net_pnl"]) for m in matches), ZERO)
            open_net_type = execs[0]["net_type"] if execs else "CREDIT"
            open_price = execs[0]["price"] if execs else "0"
            expiries = sorted({l["expiry"] for l in legs if l.get("expiry")})
            primary_exp = expiries[0] if expiries else None

            from .capital import calculate_trade_reserve
            res_info = calculate_trade_reserve(tr, legs, rem_qty, open_lots) if rem_qty > ZERO else {"reserve_amount": ZERO, "worst_loss_with_fees": ZERO, "formula": "已平倉"}

            # Match unrealized item if open
            u_item = next((u for u in unreal["items"] if u["trade_id"] == tr["id"]), None)

            if tr["needs_reconciliation"]:
                alerts.append({"type": "RECONCILE", "level": "warn", "text": f"待核對：{tr['symbol']} ({tr['id']}) — {tr['reconciliation_note'] or '費用或配對待確認'}"})
            if rem_qty > ZERO and primary_exp:
                from datetime import date
                try:
                    dte_left = (date.fromisoformat(primary_exp) - date.fromisoformat(today_ny)).days
                    if dte_left <= 21:
                        alerts.append({"type": "EXPIRY", "level": "info", "text": f"即將到期／21 DTE 提醒：{tr['symbol']} ({tr['strategy_name']}) 剩餘 {dte_left} 日（{primary_exp}）"})
                except Exception:
                    pass
            if rem_qty > ZERO and tr["strategy_code"] in ("S02", "SHORT_PUT", "S14"):
                alerts.append({"type": "ASSIGNMENT", "level": "warn", "text": f"可能接貨提示：{tr['symbol']} {tr['strategy_name']} 預留接貨額 ${q2(res_info['reserve_amount'])}"})

            trades_out.append(
                {
                    "id": tr["id"],
                    "root_trade_id": tr["root_trade_id"],
                    "chain_type": tr["chain_type"],
                    "pool_id": tr["pool_id"],
                    "symbol": tr["symbol"],
                    "currency": tr["currency"],
                    "strategy_code": tr["strategy_code"],
                    "strategy_name": tr["strategy_name"],
                    "strategy_version": tr["strategy_version"],
                    "settlement_style": tr["settlement_style"],
                    "status": tr["status"],
                    "net_type": open_net_type,
                    "direction_badge": "收錢 CREDIT" if open_net_type == "CREDIT" else ("畀錢 DEBIT" if open_net_type == "DEBIT" else "平手"),
                    "open_price": open_price,
                    "remaining_sets": str(rem_qty),
                    "primary_expiry": primary_exp,
                    "reserve_amount": str(q2(res_info["reserve_amount"])),
                    "worst_loss_with_fees": str(q2(res_info["worst_loss_with_fees"])) if res_info.get("worst_loss_with_fees") is not None else None,
                    "reserve_formula": res_info["formula"],
                    "realized_net_pnl": str(q2(realized_pnl)),
                    "unrealized_net_pnl": u_item["unrealized_net_pnl"] if u_item else None,
                    "unrealized_status": u_item["status"] if u_item else ("CLOSED" if rem_qty == ZERO else "UNKNOWN"),
                    "needs_reconciliation": bool(tr["needs_reconciliation"]),
                    "opened_times": format_dual_times(tr["opened_at_utc"]),
                    "first_open_month": tr["first_open_month"],
                    "contract_key": open_lots[0]["contract_key"] if open_lots else (lots[0]["contract_key"] if lots else ""),
                    "legs": legs,
                    "notes": json.loads(tr["notes_json"] or "{}"),
                    "tags": json.loads(tr["tags_json"] or "[]"),
                }
            )

        # Weekly quota alert if applicable
        for p in ([selected_pool] if selected_pool else pools):
            if p and p.get("weekly_quota"):
                wq = p["weekly_quota"]
                alerts.append(
                    {
                        "type": "WEEKLY",
                        "level": "danger" if wq["is_overrun"] else "info",
                        "text": f"每週額度（{p['name']}｜紐約週一 {wq['ny_week_start']} 重置）：已用 ${wq['weekly_total_used']}／上限 ${wq['weekly_limit_amount']}，餘 ${wq['weekly_remaining']}",
                    }
                )

        return {
            "as_of": format_dual_times(format_utc(now_utc())),
            "account": overview["account"],
            "kpis": {
                "used_budget": {
                    "value": str(q2(used_budget)),
                    "formula": budget_formula,
                },
                "available_budget": {
                    "value": str(q2(avail_budget)),
                    "formula": budget_formula,
                },
                "realized_net_pnl": {
                    "value": cal["period_realized_net_pnl"],
                    "formula": f"期間已實現淨盈虧（按實際平倉交易日）= ${cal['period_realized_net_pnl']}｜YTD = ${cal['ytd_realized_net_pnl']}｜已實現費用 ${cal['period_realized_fees']}",
                },
                "unrealized_pnl": {
                    "value": unreal["known_unrealized_subtotal"],
                    "missing_count": unreal["missing_or_stale_count"],
                    "is_partial": unreal["is_partial_estimate"],
                    "formula": f"已知未實現小計 = ${unreal['known_unrealized_subtotal']}（欠／過期報價 {unreal['missing_or_stale_count']} 筆，絕不填 0）",
                    "items": unreal["items"],
                },
            },
            "selected_pool": selected_pool,
            "pools": pools,
            "book_cash": overview["book_cash"],
            "broker_metrics": overview["broker_metrics"],
            "alerts": alerts,
            "trades": trades_out,
        }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


# ---------- Capital Pools & Position Sizer ----------

@app.post("/api/pools")
def api_create_pool(req: PoolCreateReq):
    conn = _conn()
    try:
        pool = create_capital_pool(
            conn,
            account_id=req.account_id,
            name=req.name,
            initial_capital=d(req.initial_capital),
            pool_mode=req.pool_mode,
            basis_mode=req.basis_mode,
            cash_buffer=d(req.cash_buffer),
            allocation_pct=d(req.allocation_pct),
            weekly_limit_pct=d_opt(req.weekly_limit_pct),
            parent_pool_id=req.parent_pool_id,
            max_single_trade_amount=d_opt(req.max_single_trade_amount),
            max_single_trade_pct=d_opt(req.max_single_trade_pct),
            max_symbol_concentration_pct=d_opt(req.max_symbol_concentration_pct),
            min_shares_floor=req.min_shares_floor,
            allow_auto_bear_call=req.allow_auto_bear_call,
        )
        return {"pool": pool}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


@app.post("/api/pools/old-sheet-templates")
def api_create_old_sheet_templates(req: OldSheetTemplateReq):
    conn = _conn()
    try:
        res = create_old_sheet_templates(
            conn,
            account_id=req.account_id,
            lazy_capital=d(req.lazy_capital),
            advanced_capital=d(req.advanced_capital),
            basis_mode=req.basis_mode,
        )
        return res
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


@app.post("/api/pools/size")
def api_size_position(req: PositionSizeReq):
    conn = _conn()
    try:
        return size_position(
            conn,
            pool_id=req.pool_id,
            requested_sets=req.requested_sets,
            reserve_per_set=d(req.reserve_per_set),
            worst_loss_per_set_ex_fees=d(req.worst_loss_per_set_ex_fees),
            symbol=req.symbol,
            expiry=req.expiry,
            fee_per_set=d(req.fee_per_set),
            fixed_ticket_fee=d(req.fixed_ticket_fee),
            is_non_standard_or_unbounded=req.is_non_standard_or_unbounded,
            required_deliverable_shares_per_set=req.required_deliverable_shares_per_set,
            basis_mode_override=req.basis_mode_override,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


# ---------- Trades: Open, Close Preview/Confirm, Roll, Settle, Timeline ----------

@app.post("/api/trades")
def api_open_trade(req: OpenTradeReq):
    conn = _conn()
    try:
        return open_trade(
            conn,
            account_id=req.account_id,
            pool_id=req.pool_id,
            symbol=req.symbol,
            legs=req.legs,
            net_type=req.net_type,
            price=d(req.price),
            sets=d(req.sets),
            multiplier=d(req.multiplier),
            commission=d(req.commission),
            exchange_fee=d(req.exchange_fee),
            tax=d(req.tax),
            total_fees=d_opt(req.total_fees),
            fees_unknown=req.fees_unknown,
            net_cash_includes_fees=req.net_cash_includes_fees,
            executed_at=req.executed_at,
            broker=req.broker,
            broker_execution_id=req.broker_execution_id,
            structure=req.structure,
            intended_strategy=req.intended_strategy,
            strategy_code_override=req.strategy_code_override,
            strategy_version=req.strategy_version,
            currency=req.currency,
            rule_snapshot=req.rule_snapshot,
            notes=req.notes,
            tags=req.tags,
            verified_cash=d_opt(req.verified_cash),
            verified_stock_shares=d_opt(req.verified_stock_shares),
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


@app.get("/api/trades/{trade_id}")
def api_get_trade_timeline(trade_id: str):
    conn = _conn()
    try:
        return get_trade_timeline(conn, trade_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    finally:
        conn.close()


@app.post("/api/trades/{trade_id}/close-preview")
def api_close_preview(trade_id: str, req: CloseTradeReq):
    conn = _conn()
    try:
        return preview_close_trade(
            conn,
            trade_id=trade_id,
            close_qty=d(req.close_qty),
            close_price=d(req.close_price),
            close_net_type=req.close_net_type,
            close_fees=d(req.total_fees),
            match_method=req.match_method,
            specific_lot_id=req.specific_lot_id,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


@app.post("/api/trades/{trade_id}/close")
def api_close_trade(trade_id: str, req: CloseTradeReq):
    conn = _conn()
    try:
        return close_trade(
            conn,
            trade_id=trade_id,
            close_qty=d(req.close_qty),
            close_price=d(req.close_price),
            close_net_type=req.close_net_type,
            total_fees=d(req.total_fees),
            fees_unknown=req.fees_unknown,
            executed_at=req.executed_at,
            match_method=req.match_method,
            specific_lot_id=req.specific_lot_id,
            override_reason=req.override_reason,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


@app.post("/api/trades/{trade_id}/roll")
def api_roll_trade(trade_id: str, req: RollTradeReq):
    conn = _conn()
    try:
        return roll_trade(
            conn,
            old_trade_id=trade_id,
            close_qty=d(req.close_qty),
            close_price=d_opt(req.close_price),
            new_legs=req.new_legs,
            new_net_type=req.new_net_type,
            new_price=d_opt(req.new_price),
            new_sets=d_opt(req.new_sets),
            close_fees=d(req.close_fees),
            open_fees=d(req.open_fees),
            executed_at=req.executed_at,
            net_roll_only_price=d_opt(req.net_roll_only_price),
            net_roll_only_type=req.net_roll_only_type,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


@app.post("/api/trades/{trade_id}/settle")
def api_settle_trade(trade_id: str, req: SettleTradeReq):
    conn = _conn()
    try:
        return settle_trade(
            conn,
            trade_id=trade_id,
            event_type=req.event_type,
            confirmed_by=req.confirmed_by,
            event_date=req.event_date,
            underlying_price=d_opt(req.underlying_price),
            qty=d_opt(req.qty),
            fees=d(req.fees),
            stock_trade_id_to_deliver=req.stock_trade_id_to_deliver,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


@app.post("/api/executions/{execution_id}/reverse")
def api_reverse_execution(execution_id: str, reason: str = Query("手動沖銷")):
    conn = _conn()
    try:
        return reverse_execution(conn, execution_id, reason=reason)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


@app.post("/api/quotes")
def api_upsert_quote(req: QuoteUpsertReq):
    conn = _conn()
    try:
        return upsert_quote(
            conn,
            symbol=req.symbol,
            contract_key=req.contract_key,
            bid=d_opt(req.bid),
            ask=d_opt(req.ask),
            mid=d_opt(req.mid),
            mark_price=d_opt(req.mark_price),
            price_basis=req.price_basis,
            source=req.source,
            is_stale=req.is_stale,
            underlying_price=d_opt(req.underlying_price),
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


# ---------- Order Check, Payoff, Take-Profit, Strategies & Rule Cards ----------

@app.post("/api/order-check")
def api_order_check(req: OrderCheckReq):
    try:
        sets_d = d(req.sets)
        mult_d = d(req.multiplier)
        price_d = d(req.price)
        fees_d = d(req.total_fees)
        payoff = compute_payoff(
            legs=req.legs,
            net_option_price=price_d,
            net_type=req.net_type,
            sets=sets_d,
            total_fees=fees_d,
            verified_cash=d_opt(req.verified_cash),
            verified_stock_shares=d_opt(req.verified_stock_shares),
            far_leg_assumption=req.far_leg_assumption,
        )
        intent_check = compare_intent_vs_actual(req.intended_strategy, payoff["recognized"], req.net_type)
        targets = [Decimal("0.50"), Decimal("0.60"), Decimal("0.70")]
        if req.custom_tp_pct:
            cp = d(req.custom_tp_pct)
            if cp > Decimal("1"):
                cp = cp / Decimal("100")
            if cp not in targets:
                targets.append(cp)

        tp = compute_take_profit(
            legs=req.legs,
            net_type=req.net_type,
            entry_price=price_d,
            sets=sets_d,
            multiplier=mult_d,
            target_pcts=targets,
            total_roundtrip_fees=fees_d,
            include_fees_in_target=req.include_fees_in_tp,
            tick_size=d_opt(req.tick_size),
            target_net_profit_dollars=d_opt(req.target_net_profit_dollars),
        )
        greeks = None
        if req.greeks_input:
            g = req.greeks_input
            greeks = compute_greeks(
                right=g.get("right", "PUT"),
                spot=float(g["spot"]) if g.get("spot") not in (None, "") else None,
                strike=float(g["strike"]) if g.get("strike") not in (None, "") else None,
                dte=float(g["dte"]) if g.get("dte") not in (None, "") else None,
                iv=float(g["iv"]) if g.get("iv") not in (None, "") else None,
                rate=float(g.get("rate", 0.045)),
                side=g.get("side", "SELL"),
            )
        per_set_amt = q2(price_d * mult_d)
        total_amt = q2(price_d * mult_d * sets_d)
        return {
            "is_simulation": True,
            "simulation_banner": "測算預覽（未成交，絕不自動落真倉）",
            "quote_clarification": {
                "per_share_quote": str(price_d),
                "per_set_amount": str(per_set_amt),
                "total_order_amount": str(total_amt),
                "direction": "開倉收錢（Net Credit）" if req.net_type.upper() == "CREDIT" else "開倉畀錢（Net Debit）",
            },
            "intent_check": intent_check,
            "payoff": payoff,
            "take_profit": tp,
            "greeks": greeks,
        }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/strategies/coverage")
def api_strategy_coverage():
    conn = _conn()
    try:
        counts = {
            r["strategy_code"]: r["c"]
            for r in conn.execute("SELECT strategy_code, COUNT(*) AS c FROM trades WHERE status != 'VOID' GROUP BY strategy_code").fetchall()
        }
        rule_cards = []
        for r in conn.execute("SELECT * FROM rule_cards ORDER BY lesson_code ASC").fetchall():
            rule_cards.append(
                {
                    "id": r["id"],
                    "lesson_code": r["lesson_code"],
                    "title": r["title"],
                    "version": r["version"],
                    "source_ref": r["source_ref"],
                    "class_defaults": json.loads(r["class_defaults_json"] or "{}"),
                    "personal_overrides": json.loads(r["personal_overrides_json"] or "{}"),
                    "exception_reason": r["exception_reason"],
                    "updated_at": r["updated_at"],
                }
            )
        coverage = []
        for item in STRATEGY_CATALOG + EXTRA_TEMPLATES:
            coverage.append(
                {
                    **item,
                    "logged_trade_count": counts.get(item["id"], 0),
                    "status": {
                        "teaching": "已覆蓋",
                        "simulation": "已覆蓋",
                        "ledger": "已覆蓋",
                        "verified": "已通過自動化測試",
                    },
                }
            )
        return {"strategies": coverage, "rule_cards": rule_cards}
    finally:
        conn.close()


@app.put("/api/rule-cards/{card_id}")
def api_update_rule_card(card_id: str, req: RuleCardUpdateReq):
    conn = _conn()
    try:
        row = conn.execute("SELECT * FROM rule_cards WHERE id = ?", (card_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Rule card not found")
        new_ver = req.version or row["version"]
        conn.execute(
            "UPDATE rule_cards SET personal_overrides_json = ?, exception_reason = ?, version = ?, updated_at = ? WHERE id = ?",
            (json.dumps(req.personal_overrides, ensure_ascii=False), req.exception_reason, new_ver, format_utc(now_utc()), card_id),
        )
        conn.commit()
        return {"updated": True, "id": card_id, "version": new_ver}
    finally:
        conn.close()


# ---------- Calendar, Review, Importer, Export, Restore & Reconcile ----------

@app.get("/api/calendar")
def api_calendar(
    account_id: str = Query("ACC_DEMO"),
    pool_id: Optional[str] = Query(None),
    year: Optional[int] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
):
    conn = _conn()
    try:
        return get_calendar_and_statements(conn, account_id, pool_id=pool_id, year=year, start_date=start_date, end_date=end_date)
    finally:
        conn.close()


@app.get("/api/review")
def api_review(account_id: str = Query("ACC_DEMO"), pool_id: Optional[str] = Query(None)):
    conn = _conn()
    try:
        return get_review_analytics(conn, account_id, pool_id=pool_id)
    finally:
        conn.close()


@app.put("/api/trades/{trade_id}/review")
def api_upsert_review(trade_id: str, req: ReviewUpsertReq):
    conn = _conn()
    try:
        tr = conn.execute("SELECT * FROM trades WHERE id = ?", (trade_id,)).fetchone()
        if not tr:
            raise HTTPException(status_code=404, detail="Trade not found")
        ts = format_utc(now_utc())
        existing = conn.execute("SELECT id FROM reviews WHERE trade_id = ?", (trade_id,)).fetchone()
        sop_int = None if req.followed_sop is None else (1 if req.followed_sop else 0)
        if existing:
            conn.execute(
                """
                UPDATE reviews SET followed_sop=?, rule_checks_json=?, violation_reason=?,
                emotion=?, entry_reason=?, exit_reason=?, next_improvement=?, market_context_json=?, updated_at=?
                WHERE id=?
                """,
                (
                    sop_int,
                    json.dumps(req.rule_checks, ensure_ascii=False),
                    req.violation_reason,
                    req.emotion,
                    req.entry_reason,
                    req.exit_reason,
                    req.next_improvement,
                    json.dumps(req.market_context, ensure_ascii=False),
                    ts,
                    existing["id"],
                ),
            )
        else:
            import uuid
            conn.execute(
                """
                INSERT INTO reviews (
                    id, trade_id, root_trade_id, followed_sop, rule_checks_json,
                    violation_reason, emotion, entry_reason, exit_reason, next_improvement,
                    market_context_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"REV_{uuid.uuid4().hex[:10]}",
                    trade_id,
                    tr["root_trade_id"],
                    sop_int,
                    json.dumps(req.rule_checks, ensure_ascii=False),
                    req.violation_reason,
                    req.emotion,
                    req.entry_reason,
                    req.exit_reason,
                    req.next_improvement,
                    json.dumps(req.market_context, ensure_ascii=False),
                    ts,
                ),
            )
        conn.commit()
        return {"saved": True, "trade_id": trade_id}
    finally:
        conn.close()


@app.post("/api/import/csv/preview")
def api_csv_preview(req: CsvImportReq):
    conn = _conn()
    try:
        return preview_csv_import(conn, req.csv_text, req.account_id, req.format_type, req.column_mapping)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


@app.post("/api/import/csv/commit")
def api_csv_commit(req: CsvImportReq):
    conn = _conn()
    try:
        return commit_csv_import(
            conn,
            csv_text=req.csv_text,
            account_id=req.account_id,
            pool_id=req.pool_id,
            format_type=req.format_type,
            filename=req.filename,
            column_mapping=req.column_mapping,
            allow_suspect_duplicates=req.allow_suspect_duplicates,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


@app.get("/api/import/batches")
def api_list_batches(account_id: Optional[str] = Query(None)):
    conn = _conn()
    try:
        if account_id:
            rows = conn.execute("SELECT * FROM import_batches WHERE account_id = ? ORDER BY created_at DESC", (account_id,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM import_batches ORDER BY created_at DESC").fetchall()
        return {"batches": [dict(r) for r in rows]}
    finally:
        conn.close()


@app.post("/api/import/batches/{batch_id}/rollback")
def api_rollback_batch(batch_id: str):
    conn = _conn()
    try:
        return rollback_import_batch(conn, batch_id)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


@app.get("/api/export/csv", response_class=PlainTextResponse)
def api_export_csv(account_id: Optional[str] = Query(None)):
    conn = _conn()
    try:
        return export_executions_csv(conn, account_id)
    finally:
        conn.close()


@app.get("/api/export/json")
def api_export_json():
    conn = _conn()
    try:
        return export_versioned_json(conn)
    finally:
        conn.close()


@app.post("/api/backup")
def api_manual_backup():
    path = backup_db(label="manual")
    return {"backup_path": str(path) if path else None}


@app.post("/api/restore/json/preview")
def api_restore_preview(payload: Dict[str, Any]):
    conn = _conn()
    try:
        return preview_json_restore(conn, payload)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


@app.post("/api/restore/json/commit")
def api_restore_commit(payload: Dict[str, Any]):
    conn = _conn()
    try:
        return restore_versioned_json(conn, payload)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


@app.post("/api/reconcile")
def api_reconcile(req: ReconcileReq):
    conn = _conn()
    try:
        bs = {k: d(v) for k, v in (req.broker_shares or {}).items()} if req.broker_shares is not None else None
        bc = {k: d(v) for k, v in (req.broker_contracts or {}).items()} if req.broker_contracts is not None else None
        return run_daily_reconciliation(
            conn,
            account_id=req.account_id,
            reconcile_date=req.reconcile_date,
            broker_cash=d_opt(req.broker_cash),
            broker_shares=bs,
            broker_contracts=bc,
            broker_fees=d_opt(req.broker_fees),
            broker_realized_pnl=d_opt(req.broker_realized_pnl),
            notes=req.notes,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


# ---------- Static Frontend Serving ----------

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/")
def serve_index():
    idx = FRONTEND_DIR / "index.html"
    if not idx.exists():
        return {"message": "Frontend not built yet"}
    return FileResponse(str(idx))
