from __future__ import annotations

import os
import re
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "workbench.db"
WORKSPACES_DIR = PROJECT_ROOT / "data" / "workspaces"
BACKUP_DIR = PROJECT_ROOT / "backups"
SCHEMA_VERSION = "2.3.0"
WORKSPACE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{8,64}$")


def resolve_workspace_db_path(workspace_id: Optional[str] = None) -> Path:
    """Resolve an isolated SQLite DB path for a validated workspace_id, or default local DB."""
    if not workspace_id:
        return Path(os.environ.get("WORKBENCH_DB_PATH", str(DEFAULT_DB_PATH)))
    if not WORKSPACE_ID_RE.match(workspace_id):
        raise ValueError("Invalid workspace_id format")
    WORKSPACES_DIR.mkdir(parents=True, exist_ok=True)
    return WORKSPACES_DIR / f"{workspace_id}.db"

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    broker TEXT NOT NULL DEFAULT 'MANUAL',
    alias TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'PAPER' CHECK (mode IN ('LIVE', 'PAPER', 'DEMO')),
    base_currency TEXT NOT NULL DEFAULT 'USD',
    opening_cash TEXT NOT NULL DEFAULT '0.00',
    opening_date TEXT,
    broker_nlv TEXT,
    broker_available_funds TEXT,
    broker_buying_power TEXT,
    broker_initial_margin TEXT,
    broker_maintenance_margin TEXT,
    broker_excess_liquidity TEXT,
    broker_withdrawable_cash TEXT,
    broker_metrics_source TEXT,
    broker_metrics_as_of TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS capital_pools (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    template_code TEXT NOT NULL DEFAULT 'CUSTOM',
    parent_pool_id TEXT REFERENCES capital_pools(id) ON DELETE CASCADE,
    pool_mode TEXT NOT NULL DEFAULT 'INDEPENDENT' CHECK (pool_mode IN ('INDEPENDENT', 'SHARED')),
    basis_mode TEXT NOT NULL DEFAULT 'FIXED' CHECK (basis_mode IN ('FIXED', 'REALIZED', 'DYNAMIC')),
    initial_capital TEXT NOT NULL DEFAULT '0.00',
    cash_buffer TEXT NOT NULL DEFAULT '0.00',
    allocation_pct TEXT NOT NULL DEFAULT '1.0000',
    weekly_limit_pct TEXT,
    max_single_trade_amount TEXT,
    max_single_trade_pct TEXT,
    max_symbol_concentration_pct TEXT,
    max_expiry_concentration_pct TEXT,
    assignment_reserve_target TEXT,
    min_shares_floor_json TEXT NOT NULL DEFAULT '{}',
    allow_auto_bear_call INTEGER NOT NULL DEFAULT 0,
    is_demo_template INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trades (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    pool_id TEXT REFERENCES capital_pools(id) ON DELETE SET NULL,
    mode TEXT NOT NULL DEFAULT 'PAPER' CHECK (mode IN ('LIVE', 'PAPER', 'DEMO')),
    root_trade_id TEXT NOT NULL,
    parent_trade_id TEXT,
    chain_type TEXT NOT NULL DEFAULT 'SINGLE' CHECK (chain_type IN ('SINGLE', 'ROLL', 'WHEEL')),
    symbol TEXT NOT NULL,
    currency TEXT NOT NULL DEFAULT 'USD',
    strategy_code TEXT NOT NULL DEFAULT 'CUSTOM',
    strategy_name TEXT NOT NULL DEFAULT '自訂策略',
    strategy_version TEXT NOT NULL DEFAULT 'v2.0',
    intended_strategy TEXT,
    settlement_style TEXT NOT NULL DEFAULT 'PHYSICAL',
    status TEXT NOT NULL DEFAULT 'OPEN',
    opened_at_utc TEXT NOT NULL,
    closed_at_utc TEXT,
    first_open_month TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'MANUAL',
    needs_reconciliation INTEGER NOT NULL DEFAULT 0,
    reconciliation_note TEXT NOT NULL DEFAULT '',
    rule_snapshot_json TEXT NOT NULL DEFAULT '{}',
    notes_json TEXT NOT NULL DEFAULT '{}',
    tags_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contract_legs (
    id TEXT PRIMARY KEY,
    trade_id TEXT NOT NULL REFERENCES trades(id) ON DELETE CASCADE,
    leg_index INTEGER NOT NULL,
    contract_id TEXT NOT NULL DEFAULT '',
    symbol TEXT NOT NULL,
    asset_class TEXT NOT NULL DEFAULT 'OPTION' CHECK (asset_class IN ('OPTION', 'STOCK')),
    expiry TEXT,
    right TEXT NOT NULL CHECK (right IN ('CALL', 'PUT', 'STOCK')),
    strike TEXT,
    multiplier TEXT NOT NULL DEFAULT '100',
    ratio TEXT NOT NULL DEFAULT '1',
    side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    open_action TEXT NOT NULL CHECK (open_action IN ('BTO', 'STO', 'BTC', 'STC', 'BUY', 'SELL')),
    settlement_style TEXT NOT NULL DEFAULT 'PHYSICAL',
    is_standard INTEGER NOT NULL DEFAULT 1,
    contract_spec_note TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    pool_id TEXT REFERENCES capital_pools(id) ON DELETE SET NULL,
    trade_id TEXT REFERENCES trades(id) ON DELETE SET NULL,
    broker_order_id TEXT,
    status TEXT NOT NULL CHECK (status IN ('PREVIEW', 'WORKING', 'PARTIAL_FILLED', 'FILLED', 'CANCELLED')),
    action TEXT NOT NULL CHECK (action IN ('OPEN', 'CLOSE', 'ROLL')),
    symbol TEXT NOT NULL,
    structure_code TEXT NOT NULL DEFAULT '',
    ordered_qty TEXT NOT NULL DEFAULT '0',
    filled_qty TEXT NOT NULL DEFAULT '0',
    limit_price TEXT,
    net_type TEXT NOT NULL DEFAULT 'CREDIT',
    reserved_amount TEXT NOT NULL DEFAULT '0.00',
    weekly_reserved_amount TEXT NOT NULL DEFAULT '0.00',
    trade_date_ny TEXT NOT NULL,
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL,
    legs_json TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS import_batches (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    format_type TEXT NOT NULL,
    filename TEXT NOT NULL DEFAULT '',
    file_hash TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'IMPORTED' CHECK (status IN ('IMPORTED', 'ROLLED_BACK')),
    summary_json TEXT NOT NULL DEFAULT '{}',
    raw_mapping_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS executions (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    pool_id TEXT REFERENCES capital_pools(id) ON DELETE SET NULL,
    trade_id TEXT REFERENCES trades(id) ON DELETE SET NULL,
    order_id TEXT REFERENCES orders(id) ON DELETE SET NULL,
    broker TEXT NOT NULL DEFAULT 'MANUAL',
    broker_execution_id TEXT,
    import_batch_id TEXT REFERENCES import_batches(id) ON DELETE SET NULL,
    action TEXT NOT NULL CHECK (action IN ('OPEN', 'CLOSE', 'ASSIGNMENT', 'EXERCISE', 'EXPIRATION', 'CASH_SETTLE', 'REVERSAL')),
    is_combo_net INTEGER NOT NULL DEFAULT 1,
    leg_id TEXT,
    symbol TEXT NOT NULL,
    expiry TEXT,
    structure TEXT NOT NULL DEFAULT '',
    net_type TEXT NOT NULL DEFAULT 'CREDIT' CHECK (net_type IN ('CREDIT', 'DEBIT', 'EVEN')),
    price TEXT NOT NULL DEFAULT '0',
    qty TEXT NOT NULL DEFAULT '0',
    multiplier TEXT NOT NULL DEFAULT '100',
    gross_cashflow TEXT NOT NULL DEFAULT '0.00',
    commission TEXT NOT NULL DEFAULT '0.00',
    exchange_fee TEXT NOT NULL DEFAULT '0.00',
    tax TEXT NOT NULL DEFAULT '0.00',
    total_fees TEXT NOT NULL DEFAULT '0.00',
    fees_unknown INTEGER NOT NULL DEFAULT 0,
    net_cashflow TEXT NOT NULL DEFAULT '0.00',
    net_cash_includes_fees INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'USD',
    executed_at_utc TEXT NOT NULL,
    executed_tz TEXT NOT NULL DEFAULT 'America/New_York',
    trade_date_ny TEXT NOT NULL,
    settle_date_ny TEXT NOT NULL,
    matched_qty TEXT NOT NULL DEFAULT '0',
    remaining_qty TEXT NOT NULL DEFAULT '0',
    unallocated_fee TEXT NOT NULL DEFAULT '0.00',
    is_void INTEGER NOT NULL DEFAULT 0,
    reverses_execution_id TEXT,
    source TEXT NOT NULL DEFAULT 'MANUAL',
    raw_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_exec_broker_dedup
ON executions(broker, account_id, broker_execution_id)
WHERE broker_execution_id IS NOT NULL AND broker_execution_id != '' AND is_void = 0;

CREATE TABLE IF NOT EXISTS position_lots (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    pool_id TEXT REFERENCES capital_pools(id) ON DELETE SET NULL,
    trade_id TEXT NOT NULL REFERENCES trades(id) ON DELETE CASCADE,
    open_execution_id TEXT NOT NULL REFERENCES executions(id) ON DELETE CASCADE,
    asset_class TEXT NOT NULL DEFAULT 'OPTION_COMBO' CHECK (asset_class IN ('OPTION_COMBO', 'OPTION_LEG', 'STOCK')),
    symbol TEXT NOT NULL,
    contract_key TEXT NOT NULL,
    expiry TEXT,
    right TEXT,
    strike TEXT,
    multiplier TEXT NOT NULL DEFAULT '100',
    side TEXT NOT NULL DEFAULT 'SHORT',
    open_qty TEXT NOT NULL,
    remaining_qty TEXT NOT NULL,
    open_price TEXT NOT NULL,
    open_signed_cashflow TEXT NOT NULL,
    open_total_fee TEXT NOT NULL,
    unallocated_fee TEXT NOT NULL,
    adjusted_cost_basis TEXT,
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'CLOSED', 'VOID')),
    opened_at_utc TEXT NOT NULL,
    trade_date_ny TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lot_matches (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    trade_id TEXT NOT NULL REFERENCES trades(id) ON DELETE CASCADE,
    open_lot_id TEXT NOT NULL REFERENCES position_lots(id) ON DELETE CASCADE,
    close_execution_id TEXT NOT NULL REFERENCES executions(id) ON DELETE CASCADE,
    matched_qty TEXT NOT NULL,
    match_method TEXT NOT NULL DEFAULT 'FIFO' CHECK (match_method IN ('FIFO', 'SPECIFIC_LOT')),
    allocated_open_cashflow TEXT NOT NULL,
    close_cashflow TEXT NOT NULL,
    allocated_open_fee TEXT NOT NULL,
    close_fee TEXT NOT NULL,
    realized_gross_pnl TEXT NOT NULL,
    realized_net_pnl TEXT NOT NULL,
    realized_date_ny TEXT NOT NULL,
    is_pending_allocation INTEGER NOT NULL DEFAULT 0,
    override_audit_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cash_ledger (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    pool_id TEXT REFERENCES capital_pools(id) ON DELETE SET NULL,
    trade_id TEXT REFERENCES trades(id) ON DELETE SET NULL,
    execution_id TEXT REFERENCES executions(id) ON DELETE SET NULL,
    import_batch_id TEXT REFERENCES import_batches(id) ON DELETE SET NULL,
    entry_type TEXT NOT NULL CHECK (entry_type IN (
        'OPENING_CASH', 'DEPOSIT', 'WITHDRAWAL', 'INTERNAL_TRANSFER',
        'TRADE_CASHFLOW', 'FEE', 'SETTLEMENT', 'INTEREST', 'DIVIDEND', 'REVERSAL'
    )),
    currency TEXT NOT NULL DEFAULT 'USD',
    amount TEXT NOT NULL,
    fx_rate_to_base TEXT,
    settled INTEGER NOT NULL DEFAULT 1,
    trade_date_ny TEXT NOT NULL,
    settle_date_ny TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    is_void INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settlement_events (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    trade_id TEXT NOT NULL REFERENCES trades(id) ON DELETE CASCADE,
    execution_id TEXT REFERENCES executions(id) ON DELETE SET NULL,
    event_type TEXT NOT NULL CHECK (event_type IN (
        'EXPIRATION', 'WORTHLESS', 'ASSIGNMENT', 'EXERCISE', 'CASH_SETTLEMENT', 'ROLL_LINK'
    )),
    confirmed_by TEXT NOT NULL DEFAULT 'USER' CHECK (confirmed_by IN ('BROKER', 'USER')),
    event_date_ny TEXT NOT NULL,
    underlying_price TEXT,
    option_premium_rolled_into_stock TEXT,
    stock_qty TEXT,
    stock_strike TEXT,
    adjusted_stock_basis TEXT,
    cash_delta TEXT NOT NULL DEFAULT '0.00',
    realized_pnl_delta TEXT NOT NULL DEFAULT '0.00',
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS quotes (
    id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    contract_key TEXT NOT NULL UNIQUE,
    bid TEXT,
    ask TEXT,
    mid TEXT,
    mark_price TEXT,
    price_basis TEXT NOT NULL DEFAULT 'MID',
    source TEXT NOT NULL DEFAULT 'MANUAL',
    quoted_at_utc TEXT NOT NULL,
    is_stale INTEGER NOT NULL DEFAULT 0,
    underlying_price TEXT,
    iv TEXT,
    delta TEXT,
    gamma TEXT,
    theta TEXT,
    vega TEXT,
    rho TEXT
);

CREATE TABLE IF NOT EXISTS reconciliations (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    reconcile_date_ny TEXT NOT NULL,
    broker_cash TEXT,
    app_cash TEXT NOT NULL,
    cash_diff TEXT,
    broker_shares_json TEXT NOT NULL DEFAULT '{}',
    app_shares_json TEXT NOT NULL DEFAULT '{}',
    broker_contracts_json TEXT NOT NULL DEFAULT '{}',
    app_contracts_json TEXT NOT NULL DEFAULT '{}',
    broker_fees TEXT,
    app_fees TEXT NOT NULL DEFAULT '0.00',
    broker_realized_pnl TEXT,
    app_realized_pnl TEXT NOT NULL DEFAULT '0.00',
    status TEXT NOT NULL DEFAULT 'PENDING',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rule_cards (
    id TEXT PRIMARY KEY,
    lesson_code TEXT NOT NULL,
    title TEXT NOT NULL,
    version TEXT NOT NULL DEFAULT 'v1.0',
    class_defaults_json TEXT NOT NULL DEFAULT '{}',
    personal_overrides_json TEXT NOT NULL DEFAULT '{}',
    source_ref TEXT NOT NULL DEFAULT '',
    exception_reason TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reviews (
    id TEXT PRIMARY KEY,
    trade_id TEXT NOT NULL REFERENCES trades(id) ON DELETE CASCADE,
    root_trade_id TEXT NOT NULL,
    followed_sop INTEGER,
    rule_checks_json TEXT NOT NULL DEFAULT '{}',
    violation_reason TEXT NOT NULL DEFAULT '',
    emotion TEXT NOT NULL DEFAULT '',
    entry_reason TEXT NOT NULL DEFAULT '',
    exit_reason TEXT NOT NULL DEFAULT '',
    next_improvement TEXT NOT NULL DEFAULT '',
    market_context_json TEXT NOT NULL DEFAULT '{}',
    screenshot_meta_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);
"""


def get_connection(db_path: Optional[Path] = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path else Path(os.environ.get("WORKBENCH_DB_PATH", str(DEFAULT_DB_PATH)))
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(db_path: Optional[Path] = None) -> sqlite3.Connection:
    conn = get_connection(db_path)
    conn.executescript(SCHEMA_SQL)
    conn.execute(
        "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)",
        (SCHEMA_VERSION,),
    )
    conn.commit()
    return conn


def backup_db(db_path: Optional[Path] = None, label: str = "auto") -> Optional[Path]:
    path = Path(db_path) if db_path else Path(os.environ.get("WORKBENCH_DB_PATH", str(DEFAULT_DB_PATH)))
    if not path.exists():
        return None
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    dest = BACKUP_DIR / f"{path.stem}_{label}_{ts}.db"
    # Use SQLite online backup API for atomic consistent snapshot
    src_conn = sqlite3.connect(str(path))
    dst_conn = sqlite3.connect(str(dest))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()
    return dest


def restore_db_file(backup_file: Path, target_db_path: Optional[Path] = None) -> Path:
    dest = Path(target_db_path) if target_db_path else Path(os.environ.get("WORKBENCH_DB_PATH", str(DEFAULT_DB_PATH)))
    if not backup_file.exists():
        raise FileNotFoundError(f"Backup not found: {backup_file}")
    if dest.exists():
        backup_db(dest, label="pre_restore")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(backup_file, dest)
    return dest
