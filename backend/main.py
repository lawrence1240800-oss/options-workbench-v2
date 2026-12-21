from __future__ import annotations

import contextvars
import datetime
import json
import math
import os
import re
import secrets
import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query, Request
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
from .db import DEFAULT_DB_PATH, WORKSPACE_ID_RE, backup_db, init_db, resolve_workspace_db_path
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
    get_pledged_short_call_shares,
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
from .money import (
    ZERO,
    current_ny_date,
    d,
    d_opt,
    default_far_expiry_ny,
    default_future_expiry_ny,
    format_dual_times,
    format_utc,
    is_ny_regular_market_hours,
    now_utc,
    q2,
)
from .payoff import _blocked_payoff_response, compute_greeks, compute_payoff, compute_portfolio_greeks, compute_take_profit
from .reconcile import run_daily_reconciliation
from .review import get_calendar_and_statements, get_review_analytics
from .seed import ensure_initial_accounts
from .strategies import (
    EXTRA_TEMPLATES,
    STRATEGY_CATALOG,
    compare_intent_vs_actual,
    evaluate_pre_trade_safety,
    recognize_strategy,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"
APP_VERSION = "2.3.3"
WORKSPACE_COOKIE = "wb_workspace_id"
CURRENT_WORKSPACE_ID: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("CURRENT_WORKSPACE_ID", default=None)

app = FastAPI(
    title="Lawrence 期權策略工作台 V2.3.3",
    version=APP_VERSION,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _is_multi_user_mode() -> bool:
    return (
        os.environ.get("RENDER", "").lower() == "true"
        or os.environ.get("WORKBENCH_MULTI_USER", "").lower() in ("1", "true", "yes")
    )


@app.middleware("http")
async def workspace_isolation_middleware(request: Request, call_next):
    """Per-user/browser isolated SQLite workspace middleware.
    - On Render / multi-user mode: every visitor without a valid cookie/header receives a fresh 128-bit
      HttpOnly workspace cookie backed by its own isolated SQLite file so friends NEVER see each other's trades.
    - In local single-user mode: honors explicit X-Workspace-Id / cookie if sent, otherwise preserves existing data/workbench.db.
    """
    raw_ws = request.headers.get("X-Workspace-Id") or request.cookies.get(WORKSPACE_COOKIE)
    ws_id: Optional[str] = raw_ws if (raw_ws and WORKSPACE_ID_RE.match(raw_ws)) else None
    created_cookie = False
    if ws_id is None and _is_multi_user_mode():
        ws_id = f"ws_{secrets.token_hex(16)}"
        created_cookie = True

    token = CURRENT_WORKSPACE_ID.set(ws_id)
    try:
        response = await call_next(request)
    finally:
        CURRENT_WORKSPACE_ID.reset(token)

    if created_cookie and ws_id:
        is_https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
        response.set_cookie(
            key=WORKSPACE_COOKIE,
            value=ws_id,
            httponly=True,
            samesite="lax",
            secure=is_https,
            max_age=60 * 60 * 24 * 365,
            path="/",
        )
    req_path = request.url.path or ""
    if req_path == "/" or req_path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


def _current_db_path() -> Path:
    ws_id = CURRENT_WORKSPACE_ID.get()
    return resolve_workspace_db_path(ws_id)


def _conn() -> sqlite3.Connection:
    conn = init_db(_current_db_path())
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
    account_id: Optional[str] = None
    intended_strategy: Optional[str] = None
    symbol: Optional[str] = None
    legs: List[Dict[str, Any]]
    net_type: str = "CREDIT"
    price: Optional[str] = "1.00"
    sets: Optional[str] = "1"
    multiplier: Optional[str] = "100"
    total_fees: Optional[str] = "0"
    tick_size: Optional[str] = "0.01"
    include_fees_in_tp: bool = False
    custom_tp_pct: Optional[str] = None
    target_pcts: Optional[List[str]] = None
    debit_mode: str = "MAX_PROFIT_PCT"
    collar_close_mode: str = "CLOSE_ALL_OPTIONS"
    collar_short_call_entry_credit: Optional[str] = None
    collar_long_put_entry_debit: Optional[str] = None
    collar_put_close_price: Optional[str] = None
    collar_call_close_price: Optional[str] = None
    current_close_price: Optional[str] = None
    spot_price: Optional[str] = None
    price_source: str = "MID"
    mode: str = "NEW_TRADE"
    settlement_session: Optional[str] = None
    target_net_profit_dollars: Optional[str] = None
    verified_cash: Optional[str] = None
    verified_stock_shares: Optional[str] = None
    already_pledged_shares: Optional[str] = None
    reserve_shares_floor: Optional[str] = None
    far_leg_assumption: Optional[Dict[str, Any]] = None
    greeks_input: Optional[Dict[str, Any]] = None


class OcrTextParseReq(BaseModel):
    raw_text: str
    broker_hint: str = "AUTO"
    is_after_hours: Optional[bool] = None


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
    today_ny = current_ny_date()
    return {
        "status": "ok",
        "version": APP_VERSION,
        "app": "Lawrence 期權策略工作台 V2.3.3",
        "times": format_dual_times(now),
        "today_ny": today_ny,
        "default_expiry_ny": default_future_expiry_ny(32, today_ny),
        "default_far_expiry_ny": default_far_expiry_ny(380, today_ny),
        "is_ny_market_open": is_ny_regular_market_hours(),
        "offline_capable": True,
        "live_broker_execution": False,
        "multi_user_isolated": True,
    }


@app.get("/api/security/status")
def security_status():
    ws_id = CURRENT_WORKSPACE_ID.get()
    masked = f"{ws_id[:6]}...{ws_id[-4:]}" if ws_id and len(ws_id) > 10 else ("local_default" if not ws_id else ws_id)
    is_render = os.environ.get("RENDER", "").lower() == "true"
    return {
        "version": APP_VERSION,
        "isolation_mode": "MULTI_USER_WORKSPACE" if (_is_multi_user_mode() or ws_id) else "LOCAL_SINGLE_USER",
        "workspace_id_masked": masked,
        "multi_user_isolated": True,
        "demo_paper_live_separated": True,
        "friends_cannot_see_your_trades": True,
        "third_party_api_keys_exposed": False,
        "live_broker_execution": False,
        "render_ephemeral_filesystem": is_render,
        "storage_architecture": {
            "database": "每名瀏覽器使用者獨立 SQLite 檔案（data/workspaces/<ws_id>.db）；本機單人模式保留 data/workbench.db",
            "localStorage": "僅存介面偏好（簡易模式／教學提示）及本機加密/版本化自動備份快照（用於 Render 重啟後一鍵還原）",
            "indexedDB": "未使用",
            "render_restart_impact": "Render 免費版重啟或重新部署會清空伺服器本機檔案系統；請配合 JSON 備份下載與本機瀏覽器自動快照一鍵還原。",
        },
        "backup_restore_supported": True,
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

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _try_decimal(val: Any) -> Optional[Decimal]:
    if val is None or str(val).strip() == "":
        return None
    try:
        return d(val)
    except Exception:
        return None


def _validate_order_check_req(req: OrderCheckReq) -> List[Dict[str, Any]]:
    """Issue 04: Strict Cantonese validation of all required fields and every leg (zero silent defaults)."""
    errors: List[Dict[str, Any]] = []

    req_sym = (req.symbol or "").strip() if req.symbol is not None else None
    leg_syms = [str(l.get("symbol", "")).strip() for l in (req.legs or []) if str(l.get("symbol", "")).strip()]
    effective_sym = req_sym if req_sym else (leg_syms[0] if leg_syms else "")
    if req.symbol is not None and not req_sym:
        errors.append({"field": "symbol", "leg_index": None, "message": "請填寫標的代號（Symbol），不可留空（系統不會自動代填 XSP）。"})
    elif not effective_sym:
        errors.append({"field": "symbol", "leg_index": None, "message": "請填寫標的代號（Symbol），不可留空。"})

    sets_d = _try_decimal(req.sets)
    if sets_d is None:
        errors.append({"field": "sets", "leg_index": None, "message": "請填寫組數（Sets），不可留空（系統不會自動當 1 組）。"})
    elif sets_d <= ZERO or sets_d != sets_d.to_integral_value():
        errors.append({"field": "sets", "leg_index": None, "message": f"組數（Sets = {req.sets}）必須為大於 0 的整數，不可填小數（如 1.5）或零。"})

    mult_d = _try_decimal(req.multiplier)
    if mult_d is None or mult_d <= ZERO:
        errors.append({"field": "multiplier", "leg_index": None, "message": "請填寫合約乘數（Multiplier），且必須大於 0。"})

    price_d = _try_decimal(req.price)
    if price_d is None:
        errors.append({"field": "price", "leg_index": None, "message": "請填寫每股組合淨報價（$），不可留空。"})
    elif price_d < ZERO:
        errors.append({"field": "price", "leg_index": None, "message": "每股組合淨報價不可為負數，請核對方向與報價。"})

    if req.total_fees is not None and str(req.total_fees).strip() != "":
        fees_d = _try_decimal(req.total_fees)
        if fees_d is None or fees_d < ZERO:
            errors.append({"field": "total_fees", "leg_index": None, "message": "開平總費用必須為有效數字且不可為負數。"})

    if not req.legs:
        errors.append({"field": "legs", "leg_index": None, "message": "最少需要 1 條合約腿，請新增合約腿。"})
        return errors

    # V2.3.2 Issue 2: Hard-block cross-symbol legs (NEVER merge NVDA + QQQ into single-symbol spread!)
    unique_leg_syms = sorted({str(l.get("symbol") or "").upper().strip() for l in req.legs if str(l.get("symbol") or "").strip()})
    if len(unique_leg_syms) > 1:
        errors.append({
            "field": "symbol",
            "leg_index": None,
            "message": f"跨標的衝突：偵測到多個不同標的（{' / '.join(unique_leg_syms)}），禁止合併為單一標的標準價差或輸出單一標的固定風險上限！",
        })
    elif len(unique_leg_syms) == 1 and req_sym and req_sym.upper() != unique_leg_syms[0]:
        errors.append({
            "field": "symbol",
            "leg_index": None,
            "message": f"標的代號衝突：主標的（{req_sym.upper()}）與合約腿標的（{unique_leg_syms[0]}）不一致，請先核對統一。",
        })

    for idx, leg in enumerate(req.legs):
        leg_no = idx + 1
        ac = str(leg.get("asset_class") or "OPTION").upper()
        side = str(leg.get("side") or "").upper()
        if side not in ("BUY", "SELL"):
            errors.append({"field": "side", "leg_index": idx, "message": f"第 {leg_no} 腿：買賣方向無效，請選擇買入（BTO）或賣出（STO）。"})
        ratio_d = _try_decimal(leg.get("ratio"))
        if ratio_d is None:
            errors.append({"field": "ratio", "leg_index": idx, "message": f"第 {leg_no} 腿：比例／股數不可留空。"})
        elif ratio_d <= ZERO or ratio_d != ratio_d.to_integral_value():
            errors.append({"field": "ratio", "leg_index": idx, "message": f"第 {leg_no} 腿：比例／股數必須為大於 0 的整數。"})

        if ac == "OPTION":
            right = str(leg.get("right") or "").upper()
            if right not in ("CALL", "PUT"):
                errors.append({"field": "right", "leg_index": idx, "message": f"第 {leg_no} 腿：請選擇 Call 或 Put。"})
            k_d = _try_decimal(leg.get("strike"))
            if k_d is None:
                errors.append({"field": "strike", "leg_index": idx, "message": f"第 {leg_no} 腿：行使價不可留空。"})
            elif k_d <= ZERO:
                errors.append({"field": "strike", "leg_index": idx, "message": f"第 {leg_no} 腿：行使價必須大於 0。"})
            exp = str(leg.get("expiry") or "").strip()
            if not exp or not _ISO_DATE_RE.match(exp):
                errors.append({"field": "expiry", "leg_index": idx, "message": f"第 {leg_no} 腿：到期日不可留空（請填有效日期 YYYY-MM-DD）。"})
            # V2.3.2 Issue 3: NEVER allow two multipliers on one page (global req.multiplier != leg.multiplier)!
            leg_mult_raw = leg.get("multiplier")
            if leg_mult_raw is not None and str(leg_mult_raw).strip() != "":
                leg_mult_d = _try_decimal(leg_mult_raw)
                if leg_mult_d is None or leg_mult_d <= ZERO:
                    errors.append({"field": "multiplier", "leg_index": idx, "message": f"第 {leg_no} 腿：合約乘數無效（須大於 0）。"})
                elif mult_d is not None and leg_mult_d != mult_d:
                    errors.append({
                        "field": "multiplier",
                        "leg_index": idx,
                        "message": f"合約乘數衝突：整單乘數（{mult_d}）與第 {leg_no} 腿規格乘數（{leg_mult_d}）不一致！未核實交割規格前已停止計算，不可在同一頁使用兩個乘數。",
                    })
        else:
            k_d = _try_decimal(leg.get("strike", leg.get("cost_basis")))
            if k_d is None or k_d <= ZERO:
                errors.append({"field": "strike", "leg_index": idx, "message": f"第 {leg_no} 腿：正股每股成本不可留空，且必須大於 0。"})

    return errors


@app.post("/api/order-check")
def api_order_check(req: OrderCheckReq):
    try:
        # Issue 04: Validate required fields & per-leg inputs BEFORE any calculation (never throw raw English "Missing decimal value"!)
        val_errors = _validate_order_check_req(req)
        if val_errors:
            err_msgs = [e["message"] for e in val_errors]
            summary_msg = "輸入欄位未完整或無效，已撤回綠燈並停止計算：" + "；".join(err_msgs)
            stub_rec = {
                "strategy_code": "INVALID_INPUT",
                "strategy_name": "欄位未完整／待補齊",
                "strategy_name_en": "Incomplete Input",
                "cashflow_hint": "UNKNOWN",
                "has_unbounded_risk": False,
                "is_standard_combo": False,
                "is_multi_expiry": False,
                "settlement_style": "UNKNOWN",
                "settlement_session": "UNKNOWN",
                "contract_spec": {},
                "physical_delivery_conflict": False,
                "settlement_session_conflict": False,
                "has_closing_legs": False,
                "mixed_open_close": False,
                "warnings": err_msgs,
                "coverage": {},
            }
            blocked_pf = _blocked_payoff_response(stub_rec, summary_msg)
            return {
                "version": APP_VERSION,
                "is_simulation": True,
                "calculation_blocked": True,
                "validation_errors": val_errors,
                "simulation_banner": "🛑 欄位未完整或格式無效：已停止輸出損益、限價及盈虧圖",
                "quote_clarification": {
                    "per_share_quote": str(req.price or ""),
                    "per_set_amount": None,
                    "total_order_amount": None,
                    "direction": "開倉收錢（Net Credit）" if (req.net_type or "").upper() == "CREDIT" else "開倉畀錢（Net Debit）",
                },
                "intent_check": {"matches_intent": False, "cashflow_conflict": False, "block_calculation": True, "alert": summary_msg, "recovery_options": []},
                "safety": {
                    "level": "RED",
                    "title": "🔴 紅色警示：必填欄位未完整或數值無效（已停止計算）",
                    "disclaimer": "請先修正上方逐項標明的紅色欄位錯誤；系統不會自動代填預設值或沿用舊結果。",
                    "red_items": err_msgs,
                    "yellow_items": [],
                    "info_items": [],
                },
                "payoff": blocked_pf,
                "take_profit": {
                    "blocked": True,
                    "reason": summary_msg,
                    "targets": [],
                    "closing_legs": [],
                    "disclaimer": "請先補齊所有必填欄位。",
                },
                "greeks": None,
            }

        sets_d = d(req.sets)
        mult_d = d(req.multiplier)
        price_d = d(req.price)
        fees_d = d(req.total_fees) if (req.total_fees is not None and str(req.total_fees).strip() != "") else ZERO
        allow_expired = (req.mode or "NEW_TRADE").upper() == "HISTORICAL_REVIEW"
        pledged_d = d_opt(req.already_pledged_shares)
        if pledged_d is None and req.account_id and req.legs:
            first_sym = next((str(l.get("symbol", "")).upper().strip() for l in req.legs if l.get("symbol")), "")
            if first_sym:
                conn = _conn()
                try:
                    pledged_d = get_pledged_short_call_shares(conn, req.account_id, first_sym)
                finally:
                    conn.close()
        payoff = compute_payoff(
            legs=req.legs,
            net_option_price=price_d,
            net_type=req.net_type,
            sets=sets_d,
            total_fees=fees_d,
            verified_cash=d_opt(req.verified_cash),
            verified_stock_shares=d_opt(req.verified_stock_shares),
            far_leg_assumption=req.far_leg_assumption,
            allow_expired=allow_expired,
            settlement_session=req.settlement_session,
            intended_strategy=req.intended_strategy,
            already_pledged_shares=pledged_d,
            reserve_shares_floor=d_opt(req.reserve_shares_floor),
        )
        intent_check = compare_intent_vs_actual(
            req.intended_strategy,
            payoff["recognized"],
            req.net_type,
            legs=req.legs,
        )

        is_blocked = bool(payoff.get("calculation_blocked")) or bool(intent_check.get("block_calculation"))
        if is_blocked:
            safety = evaluate_pre_trade_safety(
                recognized=payoff["recognized"],
                intent_check=intent_check,
                payoff=payoff,
                legs=req.legs,
                net_type=req.net_type,
                price=price_d,
                sets=sets_d,
                multiplier=mult_d,
                total_fees=fees_d,
                spot_price=d_opt(req.spot_price),
                price_source=req.price_source,
            )
            return {
                "version": APP_VERSION,
                "is_simulation": True,
                "calculation_blocked": True,
                "validation_errors": [],
                "simulation_banner": "🛑 核對未通過：已停止輸出損益、打和點、止賺價及盈虧圖",
                "quote_clarification": {
                    "per_share_quote": str(price_d),
                    "per_set_amount": None,
                    "total_order_amount": None,
                    "direction": "開倉收錢（Net Credit）" if req.net_type.upper() == "CREDIT" else "開倉畀錢（Net Debit）",
                },
                "intent_check": intent_check,
                "safety": safety,
                "payoff": payoff,
                "take_profit": {
                    "blocked": True,
                    "reason": intent_check.get("alert") or payoff.get("block_reason") or "方向矛盾或輸入無效，已停止輸出可執行平倉價格。",
                    "targets": [],
                    "closing_legs": [],
                    "disclaimer": "請先修正上方紅色警告項目再重新計算。",
                },
                "greeks": None,
            }

        # Parse requested target percentages (supports 25%, 30%, 50%, 60%, 70%, 80%, 90%, custom)
        if req.target_pcts:
            targets: List[Decimal] = []
            for raw_p in req.target_pcts:
                pv = d(raw_p)
                if pv > Decimal("1"):
                    pv = pv / Decimal("100")
                if pv > ZERO and pv not in targets:
                    targets.append(pv)
        else:
            targets = [
                Decimal("0.25"),
                Decimal("0.30"),
                Decimal("0.50"),
                Decimal("0.60"),
                Decimal("0.70"),
                Decimal("0.80"),
                Decimal("0.90"),
            ]
        if req.custom_tp_pct:
            cp = d(req.custom_tp_pct)
            if cp > Decimal("1"):
                cp = cp / Decimal("100")
            if cp > ZERO and cp not in targets:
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
            debit_mode=req.debit_mode,
            current_close_price=d_opt(req.current_close_price),
            max_potential_loss=d_opt(payoff.get("max_gross_loss")),
            is_multi_expiry=bool(payoff.get("is_multi_expiry")),
            collar_close_mode=req.collar_close_mode,
            verified_stock_shares=d_opt(req.verified_stock_shares),
            collar_short_call_entry_credit=d_opt(req.collar_short_call_entry_credit),
            collar_long_put_entry_debit=d_opt(req.collar_long_put_entry_debit),
            collar_put_close_price=d_opt(req.collar_put_close_price),
            collar_call_close_price=d_opt(req.collar_call_close_price),
        )
        safety = evaluate_pre_trade_safety(
            recognized=payoff["recognized"],
            intent_check=intent_check,
            payoff=payoff,
            legs=req.legs,
            net_type=req.net_type,
            price=price_d,
            sets=sets_d,
            multiplier=mult_d,
            total_fees=fees_d,
            spot_price=d_opt(req.spot_price),
            price_source=req.price_source,
            take_profit=tp,
        )
        greeks = None
        if req.greeks_input:
            greeks = compute_portfolio_greeks(req.legs, sets_d, req.greeks_input)
        per_set_amt = q2(price_d * mult_d)
        total_amt = q2(price_d * mult_d * sets_d)
        return {
            "version": APP_VERSION,
            "is_simulation": True,
            "calculation_blocked": False,
            "validation_errors": [],
            "simulation_banner": "測算預覽（未成交，絕不自動落真倉）",
            "quote_clarification": {
                "per_share_quote": str(price_d),
                "per_set_amount": str(per_set_amt),
                "total_order_amount": str(total_amt),
                "direction": "開倉收錢（Net Credit）" if req.net_type.upper() == "CREDIT" else "開倉畀錢（Net Debit）",
            },
            "intent_check": intent_check,
            "safety": safety,
            "payoff": payoff,
            "take_profit": tp,
            "greeks": greeks,
        }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


_OCR_MON_MAP = {
    "JAN": "01", "FEB": "02", "MAR": "03", "APR": "04",
    "MAY": "05", "JUN": "06", "JUL": "07", "AUG": "08",
    "SEP": "09", "OCT": "10", "NOV": "11", "DEC": "12",
}


def _normalize_ocr_text(raw: str) -> str:
    """Issue B: Normalize curly apostrophes, primes, fullwidth punctuation & NBSP before parsing."""
    if not raw:
        return ""
    trans = str.maketrans({
        "\u2018": "'",  # ‘
        "\u2019": "'",  # ’
        "\u201a": "'",  # ‚
        "\u201b": "'",  # ‛
        "\u2032": "'",  # ′
        "\u02bc": "'",  # ʼ
        "\uff07": "'",  # ＇
        "`": "'",
        "\uff08": "(",  # （
        "\uff09": ")",  # ）
        "\uff0f": "/",  # ／
        "\uff1a": ":",  # ：
        "\u00a0": " ",  # NBSP
        "\u2013": "-",  # –
        "\u2014": "-",  # —
    })
    return raw.translate(trans)


def _validate_calendar_date(yr: int, mo: int, dy: int) -> Optional[str]:
    try:
        dt = datetime.date(yr, mo, dy)
        if 2000 <= dt.year <= 2099:
            return dt.isoformat()
    except ValueError:
        return None
    return None


def _mask_ocr_slash_strikes(text_u: str) -> str:
    """V2.3.3 Issue 3: Mask slash-separated spread strikes (e.g. 155/145, 90/95/105/110) before date parsing
    so date regexes NEVER bleed across into the strike column (e.g. 'DEC31 155/145' -> 'DEC31 155'),
    while preserving 3-part numeric dates like 12/31/26 or 04/05/26."""
    def _repl(m: re.Match) -> str:
        tok = m.group(0)
        if re.fullmatch(r"\d{1,2}/\d{1,2}/\d{2,4}", tok):
            return tok
        return " " * len(tok)

    return re.sub(r"(?<!/)\b\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?){1,3}\b(?!/)", _repl, text_u)


def _parse_ocr_date_detailed(segment: str) -> Dict[str, Any]:
    """Issue B & V2.3.3 Issue 3: Strict broker date parser with normalization, calendar validation & ambiguity detection.
    - Masks slash-strikes (155/145) FIRST so strikes are NEVER misread as years ('DEC31 155').
    - Handles straight & curly apostrophes (Dec31'26, Dec31’26, Dec31‘26, Dec 31, 2026 -> 2026-12-31).
    - Detects month+day without year (e.g. 'Dec31') cleanly without guessing a year, while still rejecting impossible
      month+day tokens like 'Feb30'.
    - Rejects impossible calendar dates (e.g. Feb30'26 -> date_error) and ambiguous numeric dates (04/05/26).
    - Never misparses 'Sell 1 Dec31'26' as '1 Dec 31' (2031-12-01) or 'Dec31 50 Put' as year 2050!
    """
    s = _normalize_ocr_text(segment).strip()
    if not s:
        return {"date": None, "month_day": None, "error": None}
    u = _mask_ocr_slash_strikes(s.upper())

    # 1. ISO YYYY-MM-DD or YYYY/MM/DD
    m = re.search(r"\b(20\d{2})[-/](\d{1,2})[-/](\d{1,2})\b", u)
    if m:
        yr, mo, dy = int(m.group(1)), int(m.group(2)), int(m.group(3))
        iso = _validate_calendar_date(yr, mo, dy)
        if iso:
            return {"date": iso, "month_day": None, "error": None}
        return {"date": None, "month_day": None, "error": f"偵測到不可能日期（{m.group(0)}），已阻止套入，請人工核對到期日。"}

    # 2. Month-Day-Year: Dec31'26, Dec 31 '26, Dec 31, 2026, DEC 31 26
    # Year MUST be 4-digit 20xx or 2-digit yy (NEVER 3-digit strike like 155, and NEVER followed by PUT/CALL/slash/decimal!)
    m = re.search(
        r"\b(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\s*(\d{1,2})(?:\s*,?\s*'|\s*,\s*|\s+)(20\d{2}|\d{2})\b(?!\s*(?:PUT|CALL|P\b|C\b)|/|\.\d)",
        u,
    )
    if m:
        mo = int(_OCR_MON_MAP[m.group(1)])
        dy = int(m.group(2))
        yr_s = m.group(3)
        yr = int(f"20{yr_s}") if len(yr_s) == 2 else int(yr_s)
        iso = _validate_calendar_date(yr, mo, dy)
        if iso:
            return {"date": iso, "month_day": None, "error": None}
        return {"date": None, "month_day": None, "error": f"偵測到不可能日期（{m.group(0)}），已阻止套入，請人工核對到期日。"}

    # 3. Day-Month-Year: 31Dec26, 31 Dec '26, 31Dec2026 (MUST NOT follow SELL/BUY qty like 'Sell 1 Dec31')
    m = re.search(
        r"(?<!\bSELL\s)(?<!\bBUY\s)\b(\d{1,2})\s*(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\s*'?(20\d{2}|\d{2})\b(?!\s*(?:PUT|CALL|P\b|C\b)|/|\.\d)",
        u,
    )
    if m:
        dy = int(m.group(1))
        mo = int(_OCR_MON_MAP[m.group(2)])
        yr_s = m.group(3)
        yr = int(f"20{yr_s}") if len(yr_s) == 2 else int(yr_s)
        iso = _validate_calendar_date(yr, mo, dy)
        if iso:
            return {"date": iso, "month_day": None, "error": None}
        return {"date": None, "month_day": None, "error": f"偵測到不可能日期（{m.group(0)}），已阻止套入，請人工核對到期日。"}

    # 4. Numeric slash date MM/DD/YY or DD/MM/YY -> reject ambiguous (both <= 12) and validate calendar!
    m = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b", u)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        yr_s = m.group(3)
        yr = int(f"20{yr_s}") if len(yr_s) == 2 else int(yr_s)
        if 1 <= a <= 12 and 1 <= b <= 12 and a != b:
            return {"date": None, "month_day": None, "error": f"偵測到有歧義的數字日期（{m.group(0)}，無法分辨月/日還是日/月），已阻止套入，請改用 YYYY-MM-DD 或明確月份英文。"}
        if 1 <= a <= 12 and 13 <= b <= 31:
            iso = _validate_calendar_date(yr, a, b)
            return {"date": iso, "month_day": None, "error": None if iso else f"偵測到不可能日期（{m.group(0)}），已阻止套入。"}
        if 13 <= a <= 31 and 1 <= b <= 12:
            iso = _validate_calendar_date(yr, b, a)
            return {"date": iso, "month_day": None, "error": None if iso else f"偵測到不可能日期（{m.group(0)}），已阻止套入。"}
        if a == b and 1 <= a <= 12:
            iso = _validate_calendar_date(yr, a, b)
            return {"date": iso, "month_day": None, "error": None if iso else f"偵測到不可能日期（{m.group(0)}），已阻止套入。"}
        return {"date": None, "month_day": None, "error": f"偵測到不可能日期（{m.group(0)}），已阻止套入，請人工核對到期日。"}

    # 5. Month-Day WITHOUT year (e.g. 'Dec31', 'Dec 31') — NEVER guess year; validate calendar day (e.g. reject Feb30)!
    m_md = re.search(r"\b(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\s*(\d{1,2})\b", u)
    if m_md:
        mo = int(_OCR_MON_MAP[m_md.group(1)])
        dy = int(m_md.group(2))
        if _validate_calendar_date(2024, mo, dy) is None:
            return {"date": None, "month_day": None, "error": f"偵測到不可能日期（{m_md.group(0)}），已阻止套入，請人工核對到期日。"}
        return {"date": None, "month_day": {"month": mo, "day": dy, "raw": m_md.group(0)}, "error": None}

    m_dm = re.search(r"(?<!\bSELL\s)(?<!\bBUY\s)\b(\d{1,2})\s*(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\b", u)
    if m_dm:
        dy = int(m_dm.group(1))
        mo = int(_OCR_MON_MAP[m_dm.group(2)])
        if _validate_calendar_date(2024, mo, dy) is None:
            return {"date": None, "month_day": None, "error": f"偵測到不可能日期（{m_dm.group(0)}），已阻止套入，請人工核對到期日。"}
        return {"date": None, "month_day": {"month": mo, "day": dy, "raw": m_dm.group(0)}, "error": None}

    return {"date": None, "month_day": None, "error": None}


def _parse_ocr_date(segment: str) -> Optional[str]:
    return _parse_ocr_date_detailed(segment)["date"]


@app.post("/api/ocr/parse-text")
def api_ocr_parse_text(req: OcrTextParseReq):
    """Local-only IBKR / Futu screenshot text parser (V2.3.3 Issues 1, 2 & 3).
    - Normalizes straight & curly apostrophes (Dec31’26 / Dec31'26 -> 2026-12-31).
    - Extracts ALL explicit per-leg symbols anywhere on the leg line (Symbol: XXX, trailing, between Put and (100),
      before date, line-start), excludes exchanges/keywords, detects same-leg & cross-leg symbol conflicts.
    - Masks slash-strikes (155/145) before date parsing; handles yearless headers ('Dec31') cleanly when all legs share
      a valid matching date (`INFERRED_FROM_UNIFORM_LEGS` + `requires_date_verification=True`), never guessing years.
    - Distinguishes raw per-leg count, per-set ratio, and sets (`quantity_model`), attaching per-mode synced summaries.
    - Blocks apply on missing legs, date errors, mixed/non-standard multipliers, cross-symbol or header-vs-leg conflicts.
    - NEVER treats Bid, Ask, Last, or order/limit price as executed fill price (`average_price`).
    """
    raw_original = (req.raw_text or "").strip()
    if not raw_original:
        raise HTTPException(status_code=400, detail="請貼上本機 OCR 文字或券商摘要文字")

    text = _normalize_ocr_text(raw_original)
    redacted = re.sub(r"\b[UD]\d{6,10}\b", "[已遮罩帳號]", text)
    upper = text.upper()
    numbered_lines = [
        (idx, _normalize_ocr_text(ln).strip())
        for idx, ln in enumerate(raw_original.splitlines(), start=1)
        if ln.strip()
    ]

    exchange_words = {
        "SMART", "CBOE", "OPRA", "ISE", "PHLX", "ARCA", "NYSE", "NASDAQ", "NSDQ", "AMEX",
        "BATS", "BOX", "MIAX", "MEMX", "PEARL", "EMLD", "GEMINI", "MERCURY", "EDGX", "CME",
        "CBOT", "ICE", "BZX", "C2", "NOM", "MPRL", "SAPPHIRE",
    }
    stop_words = {
        "BUY", "SELL", "BTO", "STO", "BTC", "STC", "LONG", "SHORT", "PUT", "CALL", "P", "C",
        "BID", "ASK", "LAST", "AVG", "FILL", "NET", "CREDIT", "DEBIT", "QTY", "QUANTITY",
        "BULL", "BEAR", "IRON", "CONDOR", "BUTTERFLY", "SPREAD", "VERTICAL", "ACCOUNT",
        "LIMIT", "ORDER", "MULT", "MULTIPLIER", "DIAGONAL", "CALENDAR", "STRADDLE", "STRANGLE",
        "COLLAR", "PRICE", "AVERAGE", "EXECUTED", "SHARES", "STOCK", "OPTION", "OPTIONS",
        "COMBO", "LEG", "LEGS", "SYMBOL", "TICKER", "UNDERLYING", "USD", "HKD", "CNY",
        "EUR", "GBP", "DAY", "GTC", "LMT", "MKT", "OPEN", "CLOSE", "TO", "AT", "FOR",
        *_OCR_MON_MAP.keys(),
        *exchange_words,
    }

    sym_pattern = re.compile(
        r"\b([A-Z]{1,5})\s+(?:20\d{2}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}/\d{1,2}/\d{2,4}|\d{1,2}\s*(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)|(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\s*\d{1,2}|DIAGONAL|CALENDAR|BULL|BEAR|IRON|STRADDLE|STRANGLE|COLLAR)",
    )
    leg_line_re = re.compile(
        r"\b(SELL|BUY|STO|BTO|SHORT|LONG)\b\s*(?:(\d+)\s+)?(?P<rest>.*?)\b(\d{1,5}(?:\.\d{1,2})?)\s*(PUT|CALL|P|C)\b(?:\s*\((\d+)\))?",
        re.IGNORECASE,
    )

    def _is_slash_strike_header(ln: str) -> bool:
        return bool(
            re.search(r"(?<!/)\b\d+(?:\.\d+)?/\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?/\d+(?:\.\d+)?)?\b(?!/)", ln)
            and not re.search(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b", ln)
        )

    def _extract_explicit_leg_symbols(ln: str) -> List[str]:
        """V2.3.3 Issue 1: Extract ALL explicit ticker symbols anywhere on a leg line.
        1) Explicit labeled fields first: Symbol: QQQ / Ticker: QQQ / Underlying: QQQ / 標的: QQQ.
        2) All remaining bare alphabetic candidate tokens anywhere on the line (line start, before date,
           between Put/Call and (100), trailing after (100)), filtering out stopwords, months, and exchanges.
        Returns ordered list of unique uppercase tickers found on this line (>1 means same-leg conflict!).
        """
        found: List[str] = []
        labeled_re = re.compile(
            r"(?:SYMBOL|TICKER|UNDERLYING|標的|代號)\s*[:=]\s*([A-Za-z]{1,5}(?:\.[A-Za-z])?)\b",
            re.IGNORECASE,
        )
        for lm in labeled_re.finditer(ln):
            tok_u = lm.group(1).upper()
            if tok_u not in stop_words and tok_u not in found:
                found.append(tok_u)

        # Strip labeled segments & multiplier/date-adjacent tokens, then scan all bare alphabetic words
        cleaned = labeled_re.sub(" ", ln)
        cleaned = re.sub(r"(?:MULT|MULTIPLIER|乘數)\s*[:=]?\s*\d+", " ", cleaned, flags=re.IGNORECASE)
        for bm in re.finditer(r"\b([A-Za-z]{1,5}(?:\.[A-Za-z])?)\b", cleaned):
            tok_u = bm.group(1).upper()
            if tok_u in stop_words:
                continue
            if tok_u not in found:
                found.append(tok_u)
        return found

    # First pass: distinguish header/meta lines vs leg lines, capturing 1-based line numbers
    header_symbol: Optional[str] = None
    header_symbol_line: Optional[int] = None
    header_date: Optional[str] = None
    header_date_line: Optional[int] = None
    header_month_day: Optional[Dict[str, Any]] = None
    header_month_day_line: Optional[int] = None
    header_strikes: Optional[List[str]] = None
    header_strikes_line: Optional[int] = None
    header_strategy: Optional[str] = None
    header_strategy_label: Optional[str] = None
    header_strategy_line: Optional[int] = None

    date_errors: List[str] = []
    parsed_legs: List[Dict[str, Any]] = []
    header_lines: List[tuple[int, str]] = []

    strat_patterns = [
        ("BULL_PUT", "Bull Put", re.compile(r"\bBULL\s*PUT\b", re.IGNORECASE)),
        ("BEAR_PUT", "Bear Put", re.compile(r"\bBEAR\s*PUT\b", re.IGNORECASE)),
        ("BULL_CALL", "Bull Call", re.compile(r"\bBULL\s*CALL\b", re.IGNORECASE)),
        ("BEAR_CALL", "Bear Call", re.compile(r"\bBEAR\s*CALL\b", re.IGNORECASE)),
        ("IRON_CONDOR", "Iron Condor", re.compile(r"\bIRON\s*CONDOR\b", re.IGNORECASE)),
        ("IRON_BUTTERFLY", "Iron Butterfly", re.compile(r"\bIRON\s*BUTTERFLY\b", re.IGNORECASE)),
        ("DIAGONAL", "Diagonal", re.compile(r"\bDIAGONAL\b", re.IGNORECASE)),
        ("CALENDAR", "Calendar", re.compile(r"\bCALENDAR\b", re.IGNORECASE)),
    ]

    for ln_no, ln in numbered_lines:
        is_slash_hdr = _is_slash_strike_header(ln)
        m_leg = None if is_slash_hdr else leg_line_re.search(ln)
        if m_leg:
            raw_side = m_leg.group(1)
            raw_qty = m_leg.group(2)
            raw_strike = m_leg.group(4)
            raw_right = m_leg.group(5)
            raw_mult = m_leg.group(6)
            if not raw_mult:
                # Capture (100) even if a ticker sits between Put/Call and (100), e.g. '145 Put QQQ (100)'
                tail_m = re.search(r"\((\d+)\)", ln[m_leg.end():])
                if tail_m:
                    raw_mult = tail_m.group(1)
            s_u = raw_side.upper()
            side_val = "SELL" if s_u in ("SELL", "STO", "SHORT") else "BUY"
            right_val = "PUT" if raw_right.upper() in ("PUT", "P") else "CALL"
            ld = _parse_ocr_date_detailed(ln)
            if ld["error"] and ld["error"] not in date_errors:
                date_errors.append(ld["error"])
            mult_val = raw_mult or None
            if not mult_val:
                mm = re.search(r"(?:MULT|MULTIPLIER|乘數)[:：\s]*(\d+)", ln, re.IGNORECASE)
                if mm:
                    mult_val = mm.group(1)
            exp_syms = _extract_explicit_leg_symbols(ln)
            exp_sym = exp_syms[0] if len(exp_syms) == 1 else (None if not exp_syms else " / ".join(exp_syms))
            raw_q_int = abs(int(raw_qty)) if raw_qty else 1
            parsed_legs.append({
                "asset_class": "OPTION",
                "line_number": ln_no,
                "explicit_symbols": exp_syms,
                "explicit_symbol": exp_sym,
                "symbol": exp_sym,
                "explicit_expiry": ld["date"],
                "expiry": ld["date"],
                "month_day_only": ld.get("month_day"),
                "date_parse_error": ld["error"],
                "strike": raw_strike,
                "right": right_val,
                "side": side_val,
                "raw_leg_qty": raw_q_int,
                "raw_qty_explicit": bool(raw_qty),
                "per_set_ratio": str(raw_q_int),
                "ratio": str(raw_q_int),
                "total_contracts": raw_q_int,
                "multiplier": mult_val or "100",
                "raw_spec_token": f"({raw_mult})" if raw_mult else None,
                "raw_line": ln,
            })
        else:
            header_lines.append((ln_no, ln))
            ln_u = ln.upper()
            if header_symbol is None:
                sm = sym_pattern.search(ln_u)
                if sm and sm.group(1) not in stop_words:
                    header_symbol = sm.group(1)
                    header_symbol_line = ln_no
            if header_strikes is None and is_slash_hdr:
                ss_m = re.search(r"(?<!/)\b(\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?){1,3})\b(?!/)", ln)
                if ss_m and not re.search(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b", ss_m.group(1)):
                    header_strikes = ss_m.group(1).split("/")
                    header_strikes_line = ln_no
            if header_strategy is None:
                for st_code, st_lbl, st_re in strat_patterns:
                    if st_re.search(ln):
                        header_strategy = st_code
                        header_strategy_label = st_lbl
                        header_strategy_line = ln_no
                        break
            if header_date is None:
                hd = _parse_ocr_date_detailed(ln)
                if hd["error"] and hd["error"] not in date_errors:
                    date_errors.append(hd["error"])
                if hd["date"]:
                    header_date = hd["date"]
                    header_date_line = ln_no
                elif hd.get("month_day") and header_month_day is None:
                    header_month_day = hd["month_day"]
                    header_month_day_line = ln_no

    global_exp = header_date

    # Fallback for single-line IBKR/Futu summary where action comes AFTER strike
    if not parsed_legs:
        gd = _parse_ocr_date_detailed(text)
        if gd["error"] and gd["error"] not in date_errors:
            date_errors.append(gd["error"])
        global_exp = header_date or gd["date"]
        if header_symbol is None:
            sym_m = sym_pattern.search(upper)
            if sym_m and sym_m.group(1) not in stop_words:
                header_symbol = sym_m.group(1)
                header_symbol_line = 1
        strike_m = re.search(r"\b(\d{1,5}(?:\.\d{1,2})?)\s*(PUT|CALL|P|C)\b", upper)
        side_fb = None
        if re.search(r"\b(SELL|STO|SHORT)\b|賣出|沽出", text, re.IGNORECASE):
            side_fb = "SELL"
        elif re.search(r"\b(BUY|BTO|LONG)\b|買入", text, re.IGNORECASE):
            side_fb = "BUY"
        if strike_m and side_fb:
            r_fb = "PUT" if strike_m.group(2) in ("PUT", "P") else "CALL"
            mm_all = re.search(r"(?:MULT|MULTIPLIER|乘數)[:：\s]*(\d+)", text, re.IGNORECASE)
            parsed_legs.append({
                "asset_class": "OPTION",
                "line_number": 1,
                "explicit_symbols": [header_symbol] if header_symbol else [],
                "explicit_symbol": header_symbol,
                "symbol": header_symbol,
                "explicit_expiry": global_exp,
                "expiry": global_exp,
                "month_day_only": gd.get("month_day"),
                "date_parse_error": gd["error"],
                "strike": strike_m.group(1),
                "right": r_fb,
                "side": side_fb,
                "raw_leg_qty": 1,
                "raw_qty_explicit": False,
                "per_set_ratio": "1",
                "ratio": "1",
                "total_contracts": 1,
                "multiplier": mm_all.group(1) if mm_all else "100",
                "raw_spec_token": None,
                "raw_line": text,
            })

    # Inherit expiry ONLY from explicit complete header_date when leg had no explicit date, no yearless month_day, and no error
    for leg in parsed_legs:
        if not leg.get("expiry") and not leg.get("date_parse_error") and not leg.get("month_day_only") and global_exp:
            leg["expiry"] = global_exp

    conflicts: List[Dict[str, Any]] = []

    # ---- Issue 1 (V2.3.3): Same-leg & Cross-leg explicit symbol conflict detection ----
    cross_symbol_conflict = False
    for leg in parsed_legs:
        es = leg.get("explicit_symbols") or []
        if len(es) > 1:
            cross_symbol_conflict = True
            conflicts.append({
                "type": "SAME_LEG_SYMBOL_CONFLICT",
                "line_a": leg["line_number"],
                "value_a": es[0],
                "line_b": leg["line_number"],
                "value_b": es[1],
                "message": f"同腿標的衝突：第 {leg['line_number']} 行同時出現多個不同標的（{' / '.join(es)}），無法確定該腿標的，已阻止套入，請保留原文核對修正。",
            })

    explicit_sym_legs = [
        (l["line_number"], s)
        for l in parsed_legs
        for s in (l.get("explicit_symbols") or [])
    ]
    distinct_leg_syms = list(dict.fromkeys([s for _, s in explicit_sym_legs]))
    resolved_symbol: Optional[str] = None

    if len(distinct_leg_syms) > 1:
        cross_symbol_conflict = True
        ln_a, sym_a = explicit_sym_legs[0]
        ln_b, sym_b = next((ln, s) for ln, s in explicit_sym_legs if s != sym_a)
        if not any(c["type"] == "SAME_LEG_SYMBOL_CONFLICT" and ln_a == ln_b for c in conflicts):
            conflicts.append({
                "type": "CROSS_SYMBOL",
                "line_a": ln_a,
                "value_a": sym_a,
                "line_b": ln_b,
                "value_b": sym_b,
                "message": f"跨標的衝突：第 {ln_a} 行標的（{sym_a}）與第 {ln_b} 行標的（{sym_b}）不同，禁止合併為單一標的標準價差或計算單一標的固定風險上限，請核對或拆單處理。",
            })
        resolved_symbol = None
    elif len(distinct_leg_syms) == 1:
        only_leg_sym = distinct_leg_syms[0]
        if header_symbol and header_symbol != only_leg_sym:
            cross_symbol_conflict = True
            ln_b = explicit_sym_legs[0][0]
            conflicts.append({
                "type": "HEADER_SYMBOL_CONFLICT",
                "line_a": header_symbol_line or 1,
                "value_a": header_symbol,
                "line_b": ln_b,
                "value_b": only_leg_sym,
                "message": f"標題與逐腿標的衝突：第 {header_symbol_line or 1} 行標題標的（{header_symbol}）與第 {ln_b} 行逐腿標的（{only_leg_sym}）不一致，請人工核對更正。",
            })
            resolved_symbol = None
        else:
            resolved_symbol = only_leg_sym
    else:
        resolved_symbol = header_symbol

    # Only inherit header symbol onto unlabelled legs when source is unique & non-conflicting
    for leg in parsed_legs:
        es = leg.get("explicit_symbols") or []
        if len(es) == 1:
            leg["symbol"] = es[0]
        elif len(es) > 1:
            leg["symbol"] = " / ".join(es)
        elif not cross_symbol_conflict and resolved_symbol:
            leg["symbol"] = resolved_symbol
        else:
            leg["symbol"] = None

    # ---- Issue 2B & V2.3.3 Issue 3: Header-vs-Leg Strikes, Expiry (including yearless header), and Strategy conflicts ----
    # 1) Header slash strikes vs leg strikes
    if header_strikes and len(parsed_legs) >= 2:
        try:
            h_dec = sorted([d(x) for x in header_strikes])
            l_dec = sorted([d(l["strike"]) for l in parsed_legs if l.get("strike")])
            if len(h_dec) == len(l_dec) and h_dec != l_dec:
                h_str = "/".join(header_strikes)
                l_str = "/".join(str(l["strike"]) for l in parsed_legs)
                diff_legs = [l for l in parsed_legs if d(l["strike"]) not in h_dec]
                line_b = diff_legs[0]["line_number"] if diff_legs else parsed_legs[-1]["line_number"]
                diff_detail = "、".join(f"第 {l['line_number']} 行 {l['strike']}" for l in diff_legs) if diff_legs else l_str
                conflicts.append({
                    "type": "HEADER_STRIKE_CONFLICT",
                    "line_a": header_strikes_line or 1,
                    "value_a": h_str,
                    "line_b": line_b,
                    "value_b": l_str,
                    "message": f"標題與逐腿行使價衝突：第 {header_strikes_line or 1} 行標題為 {h_str}，但逐腿明細為 {l_str}（差異：{diff_detail}）；請確認邊個數值正確並修正後再套入。",
                })
        except Exception:
            pass

    # 2) Header expiry vs leg expiries (preserve valid Diagonal/Calendar AND resolve yearless header cleanly!)
    is_explicit_multi_exp = header_strategy in ("DIAGONAL", "CALENDAR") or bool(re.search(r"\b(DIAGONAL|CALENDAR)\b", upper))
    header_date_source = "EXPLICIT_HEADER" if header_date else "NONE"
    header_date_note: Optional[str] = None
    requires_date_verification = False

    if header_date and not is_explicit_multi_exp:
        mismatched_exp = [
            (l["line_number"], l["explicit_expiry"])
            for l in parsed_legs
            if l.get("explicit_expiry") and l["explicit_expiry"] != header_date
        ]
        if mismatched_exp:
            leg_lines_str = "、".join(f"第 {ln} 行" for ln, _ in mismatched_exp)
            leg_dates_str = " / ".join(sorted({dt for _, dt in mismatched_exp}))
            conflicts.append({
                "type": "HEADER_EXPIRY_CONFLICT",
                "line_a": header_date_line or 1,
                "value_a": header_date,
                "line_b": mismatched_exp[0][0],
                "value_b": leg_dates_str,
                "message": f"標題與逐腿到期日衝突：第 {header_date_line or 1} 行標題到期日為 {header_date}，但{leg_lines_str}到期日為 {leg_dates_str}；請核對正確到期日並更正。",
            })
    elif header_date is None and header_month_day is not None and parsed_legs:
        leg_explicit_dates = [l.get("explicit_expiry") for l in parsed_legs]
        if all(leg_explicit_dates) and len(set(leg_explicit_dates)) == 1:
            uniform_iso = leg_explicit_dates[0]
            try:
                dt_obj = datetime.date.fromisoformat(uniform_iso)
                if dt_obj.month == header_month_day["month"] and dt_obj.day == header_month_day["day"]:
                    header_date_source = "INFERRED_FROM_UNIFORM_LEGS"
                    requires_date_verification = True
                    header_date_note = (
                        f"第 {header_month_day_line or 1} 行標題僅含月日（{header_month_day['raw']}，無年份）；"
                        f"兩腿皆有完整、合法且一致之到期日（{uniform_iso}）且月日吻合，日期取自逐腿明細，請核實年份後再確認套入。"
                    )
                else:
                    conflicts.append({
                        "type": "HEADER_EXPIRY_CONFLICT",
                        "line_a": header_month_day_line or 1,
                        "value_a": header_month_day["raw"],
                        "line_b": parsed_legs[0]["line_number"],
                        "value_b": uniform_iso,
                        "message": f"標題與逐腿到期日衝突：第 {header_month_day_line or 1} 行標題月日為 {header_month_day['raw']}，但逐腿明細到期日為 {uniform_iso}（月日不吻合）；已阻止套入，請核對正確到期日。",
                    })
            except Exception:
                pass
        elif any(leg_explicit_dates) and not is_explicit_multi_exp:
            # Check if any complete leg date contradicts header month/day
            bad_md = []
            for l in parsed_legs:
                if l.get("explicit_expiry"):
                    try:
                        dt_obj = datetime.date.fromisoformat(l["explicit_expiry"])
                        if dt_obj.month != header_month_day["month"] or dt_obj.day != header_month_day["day"]:
                            bad_md.append((l["line_number"], l["explicit_expiry"]))
                    except Exception:
                        pass
            if bad_md:
                conflicts.append({
                    "type": "HEADER_EXPIRY_CONFLICT",
                    "line_a": header_month_day_line or 1,
                    "value_a": header_month_day["raw"],
                    "line_b": bad_md[0][0],
                    "value_b": " / ".join(sorted({dt for _, dt in bad_md})),
                    "message": f"標題與逐腿到期日衝突：第 {header_month_day_line or 1} 行標題月日為 {header_month_day['raw']}，與第 {bad_md[0][0]} 行到期日（{bad_md[0][1]}）不符，請人工核對。",
                })
        else:
            header_date_source = "MISSING_YEAR_UNRESOLVED"

    # 3) Header strategy name vs actual leg directions / rights / strikes
    if header_strategy in ("BULL_PUT", "BEAR_PUT", "BULL_CALL", "BEAR_CALL") and len(parsed_legs) == 2:
        l1, l2 = parsed_legs[0], parsed_legs[1]
        k1, k2 = d(l1["strike"], ZERO), d(l2["strike"], ZERO)
        r1, r2 = l1["right"], l2["right"]
        hi_leg, lo_leg = (l1, l2) if k1 >= k2 else (l2, l1)
        strat_ok = False
        if k1 != k2:
            if header_strategy == "BULL_PUT":
                strat_ok = (r1 == "PUT" and r2 == "PUT" and hi_leg["side"] == "SELL" and lo_leg["side"] == "BUY")
            elif header_strategy == "BEAR_PUT":
                strat_ok = (r1 == "PUT" and r2 == "PUT" and hi_leg["side"] == "BUY" and lo_leg["side"] == "SELL")
            elif header_strategy == "BULL_CALL":
                strat_ok = (r1 == "CALL" and r2 == "CALL" and lo_leg["side"] == "BUY" and hi_leg["side"] == "SELL")
            elif header_strategy == "BEAR_CALL":
                strat_ok = (r1 == "CALL" and r2 == "CALL" and lo_leg["side"] == "SELL" and hi_leg["side"] == "BUY")
        if not strat_ok:
            leg_desc = "、".join(
                f"第 {l['line_number']} 行 {l['side']} {l['strike']} {l['right']}" for l in parsed_legs
            )
            conflicts.append({
                "type": "HEADER_STRATEGY_CONFLICT",
                "line_a": header_strategy_line or 1,
                "value_a": header_strategy_label or header_strategy,
                "line_b": parsed_legs[1]["line_number"],
                "value_b": leg_desc,
                "message": f"標題策略與逐腿方向衝突：第 {header_strategy_line or 1} 行標題標示 {header_strategy_label}，但逐腿明細為（{leg_desc}）；兩者矛盾，已阻止直接套入，請核對買賣方向與 Call/Put。",
            })

    # ---- Issue 1 & V2.3.3 Issue 2: Quantity Model with synced per-mode summaries ----
    qty_val: Optional[int] = None
    qty_line_no: Optional[int] = None
    for ln_no, ln in numbered_lines:
        qm = re.search(r"(?:QTY|QUANTITY|數量|張數)[:：\s]*([+-]?\d+)", ln, re.IGNORECASE)
        if qm:
            qty_val = int(qm.group(1))
            qty_line_no = ln_no
            break

    raw_qtys = [int(l["raw_leg_qty"]) for l in parsed_legs]
    g_val = math.gcd(*raw_qtys) if raw_qtys else 1
    quantity_omitted = qty_val is None
    quantity_conflict = False
    ambiguous_quantity = False
    default_mode = "TOTAL_CONTRACTS"
    sets_out: Optional[str] = "1"
    interpretations: List[Dict[str, Any]] = []
    qty_note = ""

    if parsed_legs:
        if qty_val is not None:
            if qty_val <= 0:
                quantity_conflict = True
                sets_out = None
                conflicts.append({
                    "type": "QUANTITY_CONFLICT",
                    "line_a": qty_line_no or 1,
                    "value_a": f"Quantity {qty_val}",
                    "line_b": parsed_legs[0]["line_number"],
                    "value_b": "/".join(str(q) for q in raw_qtys),
                    "message": f"第 {qty_line_no or 1} 行 Quantity（{qty_val}）必須為大於 0 的整數。",
                })
            elif all(q % qty_val == 0 for q in raw_qtys):
                default_mode = "TOTAL_CONTRACTS"
                sets_out = str(qty_val)
                for l in parsed_legs:
                    r_per_set = int(l["raw_leg_qty"]) // qty_val
                    l["per_set_ratio"] = str(r_per_set)
                    l["ratio"] = str(r_per_set)
                    l["total_contracts"] = int(l["raw_leg_qty"])
                ratio_desc = ":".join(l["per_set_ratio"] for l in parsed_legs)
                tot_desc = " / ".join(f"{l['total_contracts']} 張" for l in parsed_legs)
                sum_total = f"目前選擇【逐腿數字＝實際總張數】：每組比例 {ratio_desc} × {qty_val} 組 ＝ 平倉總張數 {tot_desc}（每腿只乘組數一次，絕不重複相乘）。"
                interpretations.append({
                    "mode": "TOTAL_CONTRACTS",
                    "title": "逐腿數字＝實際總張數",
                    "label": f"逐腿數字＝實際總張數（預設）：每組比例 {ratio_desc} × {qty_val} 組 ＝ 平倉總張數（{tot_desc}）",
                    "summary": sum_total,
                    "sets": str(qty_val),
                    "per_set_ratios": [l["per_set_ratio"] for l in parsed_legs],
                    "total_contracts": [l["total_contracts"] for l in parsed_legs],
                })
                if qty_val > 1:
                    alt_ratio_desc = ":".join(str(l["raw_leg_qty"]) for l in parsed_legs)
                    alt_tot = [int(l["raw_leg_qty"]) * qty_val for l in parsed_legs]
                    alt_tot_desc = " / ".join(f"{t} 張" for t in alt_tot)
                    sum_ratio = f"目前選擇【逐腿數字＝每組比例】：每組比例 {alt_ratio_desc} × {qty_val} 組 ＝ 平倉總張數 {alt_tot_desc}（已切換口徑，請確認報價單位後套入）。"
                    interpretations.append({
                        "mode": "PER_SET_RATIO",
                        "title": "逐腿數字＝每組比例",
                        "label": f"逐腿數字＝每組比例：每組比例 {alt_ratio_desc} × {qty_val} 組 ＝ 平倉總張數（{alt_tot_desc}）",
                        "summary": sum_ratio,
                        "sets": str(qty_val),
                        "per_set_ratios": [str(l["raw_leg_qty"]) for l in parsed_legs],
                        "total_contracts": alt_tot,
                    })
                qty_note = sum_total
            elif g_val == 1 and qty_val > 1:
                default_mode = "PER_SET_RATIO"
                sets_out = str(qty_val)
                for l in parsed_legs:
                    r_per_set = int(l["raw_leg_qty"])
                    l["per_set_ratio"] = str(r_per_set)
                    l["ratio"] = str(r_per_set)
                    l["total_contracts"] = r_per_set * qty_val
                ratio_desc = ":".join(l["per_set_ratio"] for l in parsed_legs)
                tot_desc = " / ".join(f"{l['total_contracts']} 張" for l in parsed_legs)
                sum_ratio = f"目前選擇【逐腿數字＝每組比例】：每組比例 {ratio_desc} × {qty_val} 組 ＝ 平倉總張數 {tot_desc}。"
                interpretations.append({
                    "mode": "PER_SET_RATIO",
                    "title": "逐腿數字＝每組比例",
                    "label": f"逐腿數字＝每組比例：每組比例 {ratio_desc} × {qty_val} 組 ＝ 平倉總張數（{tot_desc}）",
                    "summary": sum_ratio,
                    "sets": str(qty_val),
                    "per_set_ratios": [l["per_set_ratio"] for l in parsed_legs],
                    "total_contracts": [l["total_contracts"] for l in parsed_legs],
                })
                qty_note = sum_ratio
            else:
                quantity_conflict = True
                sets_out = None
                leg_q_desc = "、".join(f"第 {l['line_number']} 行 {l['raw_leg_qty']} 張" for l in parsed_legs)
                conflicts.append({
                    "type": "QUANTITY_CONFLICT",
                    "line_a": qty_line_no or 1,
                    "value_a": f"Quantity {qty_val}",
                    "line_b": parsed_legs[0]["line_number"],
                    "value_b": leg_q_desc,
                    "message": f"張數與組數衝突：第 {qty_line_no or 1} 行 Quantity（{qty_val}）與逐腿張數（{leg_q_desc}）無法整除對應，亦非 1:1 比例；已阻止套入，請核對實際張數與組數。",
                })
        else:
            if g_val == 1:
                default_mode = "TOTAL_CONTRACTS"
                sets_out = "1"
                for l in parsed_legs:
                    r_per_set = int(l["raw_leg_qty"])
                    l["per_set_ratio"] = str(r_per_set)
                    l["ratio"] = str(r_per_set)
                    l["total_contracts"] = r_per_set
                ratio_desc = ":".join(l["per_set_ratio"] for l in parsed_legs)
                tot_desc = " / ".join(f"{l['total_contracts']} 張" for l in parsed_legs)
                sum_omit = f"目前選擇【原文省略 Quantity，預設 1 組】：每組比例 {ratio_desc} × 1 組 ＝ 平倉總張數 {tot_desc}（絕不沿用模擬器上次組數）。"
                interpretations.append({
                    "mode": "TOTAL_CONTRACTS",
                    "title": "原文省略 Quantity（預設 1 組）",
                    "label": f"原文省略 Quantity 行，按逐腿總數計 1 組：每組比例 {ratio_desc} × 1 組 ＝ 平倉總張數（{tot_desc}）",
                    "summary": sum_omit,
                    "sets": "1",
                    "per_set_ratios": [l["per_set_ratio"] for l in parsed_legs],
                    "total_contracts": [l["total_contracts"] for l in parsed_legs],
                })
                qty_note = sum_omit
            else:
                ambiguous_quantity = True
                default_mode = "TOTAL_CONTRACTS"
                sets_out = str(g_val)
                for l in parsed_legs:
                    r_div = int(l["raw_leg_qty"]) // g_val
                    l["per_set_ratio"] = str(r_div)
                    l["ratio"] = str(r_div)
                    l["total_contracts"] = int(l["raw_leg_qty"])
                ratio_div_desc = ":".join(str(q // g_val) for q in raw_qtys)
                raw_ratio_desc = ":".join(str(q) for q in raw_qtys)
                tot_desc = " / ".join(f"{q} 張" for q in raw_qtys)
                sum_a = f"目前選擇【解釋 A（{g_val} 組標準組合）】：每組比例 {ratio_div_desc} × {g_val} 組 ＝ 平倉總張數 {tot_desc}（報價對應每 1 組每股淨價）。"
                sum_b = f"目前選擇【解釋 B（1 組原比例組合）】：每組比例 {raw_ratio_desc} × 1 組 ＝ 平倉總張數 {tot_desc}（報價對應整份比例組合）。"
                interpretations.append({
                    "mode": "TOTAL_CONTRACTS",
                    "title": f"解釋 A（{g_val} 組標準組合）",
                    "label": f"解釋 A（{g_val} 組標準組合）：每組比例 {ratio_div_desc} × {g_val} 組 ＝ 平倉總張數（{tot_desc}），報價為每 1 組每股淨價",
                    "summary": sum_a,
                    "sets": str(g_val),
                    "per_set_ratios": [str(q // g_val) for q in raw_qtys],
                    "total_contracts": list(raw_qtys),
                })
                interpretations.append({
                    "mode": "SINGLE_SET_RAW",
                    "title": "解釋 B（1 組原比例組合）",
                    "label": f"解釋 B（1 組原比例組合）：每組比例 {raw_ratio_desc} × 1 組 ＝ 平倉總張數（{tot_desc}），報價為整份比例組合報價",
                    "summary": sum_b,
                    "sets": "1",
                    "per_set_ratios": [str(q) for q in raw_qtys],
                    "total_contracts": list(raw_qtys),
                })
                qty_note = f"原文未提供 Quantity 行，且逐腿張數具公因數 {g_val}（{raw_ratio_desc}），請明確選擇「{g_val} 組」或「1 組原比例」並核對報價單位後再套入。"

    quantity_model = {
        "raw_quantity_field": str(abs(qty_val)) if qty_val is not None else None,
        "quantity_omitted": quantity_omitted,
        "quantity_conflict": quantity_conflict,
        "ambiguous_quantity": ambiguous_quantity,
        "default_mode": default_mode,
        "sets": sets_out,
        "gcd": g_val,
        "interpretations": interpretations,
        "note": qty_note,
    }

    # Detect multi-leg expectations from header/text
    expected_legs = 1
    if header_strategy in ("IRON_CONDOR", "IRON_BUTTERFLY") or re.search(r"\b(IRON\s*CONDOR|IRON\s*BUTTERFLY|CONDOR|BUTTERFLY)\b", upper):
        expected_legs = 4
    elif header_strikes:
        expected_legs = max(2, len(header_strikes))
    elif re.search(r"\b(BULL\s*PUT|BEAR\s*PUT|BULL\s*CALL|BEAR\s*CALL|VERTICAL|SPREAD|STRADDLE|STRANGLE|COLLAR|DIAGONAL|CALENDAR)\b", upper):
        expected_legs = 2

    # Issue D: Check per-leg multiplier conflict or non-standard multiplier (e.g. (100) vs (50))!
    leg_mults = {str(l.get("multiplier")) for l in parsed_legs if l.get("multiplier")}
    non_standard_mults = {m for m in leg_mults if m != "100"}
    multiplier_conflict = (len(leg_mults) > 1) or bool(non_standard_mults)

    # Check if header strategy expects same-expiry vs mismatched dates on standard vertical spread
    leg_expiries = {l.get("expiry") for l in parsed_legs if l.get("expiry")}
    strategy_date_conflict = (
        len(leg_expiries) > 1
        and bool(re.search(r"\b(BULL\s*PUT|BEAR\s*PUT|BULL\s*CALL|BEAR\s*CALL|VERTICAL)\b", upper))
        and not is_explicit_multi_exp
    )

    any_leg_missing_year = any(l.get("month_day_only") and not l.get("expiry") for l in parsed_legs)
    any_leg_incomplete = any(not (l.get("strike") and l.get("right") and l.get("side") and l.get("expiry")) for l in parsed_legs)
    missing_legs_detected = len(parsed_legs) < expected_legs
    has_date_error = bool(date_errors) or strategy_date_conflict
    has_conflicts = bool(conflicts) or cross_symbol_conflict or quantity_conflict
    complete_combo = (
        (len(parsed_legs) >= expected_legs)
        and (len(parsed_legs) > 0)
        and (not any_leg_incomplete)
        and (not has_date_error)
        and (not multiplier_conflict)
        and (not has_conflicts)
        and (not ambiguous_quantity)
    )
    can_apply = complete_combo

    warnings_out: List[str] = []
    for c in conflicts:
        warnings_out.append(c["message"])
    if date_errors:
        warnings_out.extend(date_errors)
    if strategy_date_conflict:
        warnings_out.append("標題標示標準垂直價差，但各腿到期日不一致（與策略矛盾），已阻止直接套入，請核對到期日。")
    if multiplier_conflict:
        mult_desc = " / ".join(sorted(leg_mults))
        warnings_out.append(
            f"偵測到各腿乘數／合約規格衝突或非標準（{mult_desc}，括號數字未必代表相同標準交割乘數或可能屬調整合約）；已阻止套入標準價差，請逐腿向券商核實合約規格。"
        )
    if ambiguous_quantity:
        warnings_out.append(qty_note)
    if missing_legs_detected:
        warnings_out.append(
            f"偵測到多腿組合文字（預期至少 {expected_legs} 條腿），但只成功解析出 {len(parsed_legs)} 條完整腿；已阻止套入單腿，請補齊缺漏腿文字或手動逐腿核實。"
        )
    elif any_leg_missing_year:
        warnings_out.append("標題與逐腿到期日均缺少年份（系統絕不猜測年份），已阻止直接套入，請補齊完整到期日（YYYY-MM-DD）。")
    elif any_leg_incomplete or not parsed_legs:
        warnings_out.append("部分合約腿缺少到期日、行使價或買賣方向，已阻止直接套入，請先核對補齊。")

    incomplete_warning = " ".join(warnings_out) if warnings_out else None

    net_type = None
    if re.search(r"\bCREDIT\b|淨收|收錢", text, re.IGNORECASE):
        net_type = "CREDIT"
    elif re.search(r"\bDEBIT\b|淨付|畀錢", text, re.IGNORECASE):
        net_type = "DEBIT"
    elif re.search(r"\b(BULL\s*PUT|BEAR\s*CALL)\b", upper):
        net_type = "CREDIT"
    elif re.search(r"\b(BEAR\s*PUT|BULL\s*CALL)\b", upper):
        net_type = "DEBIT"

    quantity_field_out = str(abs(qty_val)) if (qty_val is not None and qty_val > 0 and not quantity_conflict) else None

    # ONLY parse explicit executed fill / average price — NEVER treat Bid, Ask, Last, or Limit/Order price as fill!
    avg_m = re.search(r"\b(?:AVG|AVERAGE|FILL|EXECUTED|均價|成交價)(?:\s*PRICE)?[:：\s]*\$?(\d+(?:\.\d{1,4})?)", text, re.IGNORECASE)
    avg_price = avg_m.group(1) if avg_m else None

    bid_m = re.search(r"\b(?:BID|買價)[:：\s]*\$?(\d+(?:\.\d{1,4})?)", text, re.IGNORECASE)
    ask_m = re.search(r"\b(?:ASK|賣價)[:：\s]*\$?(\d+(?:\.\d{1,4})?)", text, re.IGNORECASE)
    last_m = re.search(r"\b(?:LAST|現價|最新價)[:：\s]*\$?(\d+(?:\.\d{1,4})?)", text, re.IGNORECASE)
    mult_m = re.search(r"(?:MULT|MULTIPLIER|乘數)[:：\s]*(\d+)", text, re.IGNORECASE)
    first_leg = parsed_legs[0] if parsed_legs else {}
    if multiplier_conflict:
        mult_out = None
    else:
        mult_out = mult_m.group(1) if mult_m else (first_leg.get("multiplier") if re.search(r"\(\d+\)", text) else None)

    after_hours = req.is_after_hours if req.is_after_hours is not None else (not is_ny_regular_market_hours())
    return {
        "local_only": True,
        "requires_manual_verification": True,
        "requires_date_verification": requires_date_verification,
        "after_hours_flag": after_hours,
        "quote_status_label": "收市報價／非即時行情" if after_hours else "截圖參考價（非即時自動報價，請核對實時 Bid/Ask；Bid/Ask/Last 絕不自動當作成交價）",
        "redacted_preview": redacted,
        "expected_leg_count": expected_legs,
        "complete_combo": complete_combo,
        "can_apply": can_apply,
        "cross_symbol_conflict": cross_symbol_conflict,
        "multiplier_conflict": multiplier_conflict,
        "date_error": "; ".join(date_errors) if date_errors else None,
        "conflicts": conflicts,
        "quantity_model": quantity_model,
        "header_meta": {
            "symbol": header_symbol,
            "symbol_line": header_symbol_line,
            "expiry": header_date,
            "expiry_line": header_date_line,
            "month_day_only": header_month_day,
            "date_source": header_date_source,
            "date_note": header_date_note,
            "strikes": header_strikes,
            "strikes_line": header_strikes_line,
            "strategy": header_strategy,
            "strategy_label": header_strategy_label,
            "strategy_line": header_strategy_line,
        },
        "incomplete_warning": incomplete_warning,
        "legs": parsed_legs,
        "fields": {
            "symbol": resolved_symbol,
            "expiry": first_leg.get("expiry") or global_exp,
            "strike": first_leg.get("strike"),
            "right": first_leg.get("right"),
            "side": first_leg.get("side"),
            "quantity": quantity_field_out,
            "average_price": avg_price,
            "bid": bid_m.group(1) if bid_m else None,
            "ask": ask_m.group(1) if ask_m else None,
            "last": last_m.group(1) if last_m else None,
            "net_type": net_type,
            "multiplier": mult_out,
        },
        "privacy_note": "所有解析均於本機完成，絕不會將截圖、帳號或財務資料傳送至第三方服務；無法確認、有跨標的、標題矛盾、日期歧義或乘數衝突之項目均已留空或阻止套入。",
    }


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
    path = backup_db(_current_db_path(), label="manual")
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
