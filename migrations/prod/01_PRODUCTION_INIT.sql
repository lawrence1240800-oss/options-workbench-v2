-- ============================================================================
-- Options Workbench V2.4.0 — 01_PRODUCTION_INIT.sql
-- Official Production Database Initialization Script (Supabase / PostgreSQL 16)
--
-- SAFETY GUARANTEES:
-- 1. FAIL-CLOSED ON EXISTING DATA: Immediately aborts if schema `wb` or role
--    `wb_app_user` already exists. NEVER drops, truncates, or overwrites data.
-- 2. ZERO PASSWORDS IN SQL: Creates `wb_app_user` as `NOLOGIN` with NO password.
--    Password setup (hidden terminal prompt + SCRAM-SHA-256) and `LOGIN`
--    activation are performed atomically in a single transaction by
--    `03_SET_PASSWORD_AND_VERIFY.command` using `psql \password` over
--    `sslmode=verify-full`.
-- 3. LEAST-PRIVILEGE ROLE (`wb_app_user`):
--    - Initially NOLOGIN (activated to LOGIN only after SCRAM-SHA-256 password set)
--    - NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS NOREPLICATION
--    - Schema `wb`: USAGE only (NO CREATE)
--    - All 24 tables: SELECT, INSERT, UPDATE only (NO DELETE / TRUNCATE / TRIGGER / REFERENCES)
--    - All 16 sequences: USAGE, SELECT only (NO UPDATE)
--    - All 24 tables: ENABLE ROW LEVEL SECURITY + FORCE ROW LEVEL SECURITY
--    - PUBLIC, anon, authenticated: ALL privileges explicitly REVOKED
-- 4. PRODUCTION-ONLY: Contains ZERO QA harnesses, test users, or synthetic trades.
--    (Only the required `__demo__` anchor row with is_invited=0 for guest DEMO scope.)
--
-- INSTRUCTIONS (Supabase SQL Editor — options-workbench-prod-oregon):
--   Step 1: Paste and Run this entire file as-is (ZERO edits required).
--   Step 2: Run `02_PRODUCTION_VERIFY.sql` and confirm `PROD_VERIFY_OK (INIT_NOLOGIN)`.
--   Step 3: Double-click `03_SET_PASSWORD_AND_VERIFY.command` on Mac to set
--           `wb_app_user`'s SCRAM-SHA-256 password, enable LOGIN in one
--           transaction, and verify `sslmode=verify-full` connectivity.
-- ============================================================================

BEGIN;

-- [GUARD 1] Fail-closed pre-flight check + NOLOGIN least-privilege role creation (ZERO password in SQL)
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'wb') THEN
        RAISE EXCEPTION 'PROD_INIT_ABORT: Schema "wb" already exists. Refusing to overwrite existing production structure or data.';
    END IF;

    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'wb_app_user') THEN
        RAISE EXCEPTION 'PROD_INIT_ABORT: Role "wb_app_user" already exists. Refusing to overwrite existing production role.';
    END IF;
END $$;

CREATE ROLE wb_app_user NOLOGIN
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS NOREPLICATION;

-- [GUARD 2] Role-level defense-in-depth defaults (match backend/pg_adapter.py)
ALTER ROLE wb_app_user SET search_path = pg_catalog, wb, pg_temp;
ALTER ROLE wb_app_user SET row_security = on;
ALTER ROLE wb_app_user SET lock_timeout = '15s';
ALTER ROLE wb_app_user SET statement_timeout = '20s';

-- [SCHEMA] Official 24-table schema, indexes, and 24/24 ENABLE + FORCE RLS policies
CREATE SCHEMA wb;
REVOKE ALL ON SCHEMA wb FROM PUBLIC;
SET LOCAL search_path = pg_catalog, wb;
SET LOCAL search_path = wb, pg_catalog;
CREATE TABLE app_users (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('owner', 'member')),
    is_invited INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE otp_challenges (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    code_hash TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    expires_at TEXT NOT NULL,
    consumed_at TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE otp_rate_limits (
    email TEXT PRIMARY KEY,
    request_count INTEGER NOT NULL DEFAULT 0,
    window_start TEXT NOT NULL,
    locked_until TEXT
);
CREATE TABLE user_sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    csrf_token TEXT NOT NULL,
    device_label TEXT NOT NULL DEFAULT 'Unknown Device',
    user_agent_hash TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    idle_expires_at TEXT NOT NULL,
    absolute_expires_at TEXT NOT NULL,
    revoked_at TEXT
);
CREATE TABLE user_preferences (
    user_id TEXT PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
    last_account_id TEXT NOT NULL DEFAULT 'ACC_LIVE',
    updated_at TEXT NOT NULL
);
CREATE TABLE ledger_versions (
    owner_user_id TEXT NOT NULL REFERENCES app_users(id),
    account_id TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 0,
    last_event_id BIGINT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_user_id, account_id)
);
CREATE TABLE ledger_events (
    id BIGSERIAL PRIMARY KEY,
    owner_user_id TEXT NOT NULL REFERENCES app_users(id),
    account_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    trade_id TEXT,
    summary_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    UNIQUE(owner_user_id,account_id,version)
);
CREATE TABLE idempotency_keys (
    owner_user_id TEXT NOT NULL REFERENCES app_users(id),
    account_id TEXT NOT NULL,
    idem_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'COMMITTED',
    trade_id TEXT,
    response_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner_user_id, account_id, idem_key)
);
CREATE TABLE assisted_entry_requests (
    id TEXT PRIMARY KEY,
    pairing_code_hash TEXT NOT NULL UNIQUE,
    origin_session_hash TEXT NOT NULL,
    verification_phrase TEXT NOT NULL,
    payload_json TEXT,
    payload_hash TEXT NOT NULL,
    payload_version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL CHECK (
        status IN ('DRAFT_PENDING', 'PAIRING_CLAIMED', 'ORIGIN_CONFIRMED', 'APPROVED_COMMITTED', 'REJECTED', 'EXPIRED')
    ),
    claimed_by_user_id TEXT,
    target_account_id TEXT,
    committed_trade_id TEXT,
    committed_qty TEXT,
    committed_at TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE accounts (
    owner_user_id TEXT NOT NULL DEFAULT NULLIF(current_setting('app.current_user_id',true),'') REFERENCES app_users(id),
    rowid BIGSERIAL UNIQUE,
    id TEXT NOT NULL,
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
    created_at TEXT NOT NULL,
    PRIMARY KEY(owner_user_id,id)
);
CREATE TABLE capital_pools (
    owner_user_id TEXT NOT NULL DEFAULT NULLIF(current_setting('app.current_user_id',true),'') REFERENCES app_users(id),
    rowid BIGSERIAL UNIQUE,
    id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    name TEXT NOT NULL,
    template_code TEXT NOT NULL DEFAULT 'CUSTOM',
    parent_pool_id TEXT,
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
    created_at TEXT NOT NULL,
    PRIMARY KEY(owner_user_id,id),
    FOREIGN KEY (owner_user_id,account_id) REFERENCES accounts(owner_user_id,id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_user_id,parent_pool_id) REFERENCES capital_pools(owner_user_id,id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED
);
CREATE TABLE trades (
    owner_user_id TEXT NOT NULL DEFAULT NULLIF(current_setting('app.current_user_id',true),'') REFERENCES app_users(id),
    rowid BIGSERIAL UNIQUE,
    id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    pool_id TEXT,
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
    created_at TEXT NOT NULL,
    PRIMARY KEY(owner_user_id,id),
    FOREIGN KEY (owner_user_id,account_id) REFERENCES accounts(owner_user_id,id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_user_id,pool_id) REFERENCES capital_pools(owner_user_id,id) ON DELETE SET NULL (pool_id) DEFERRABLE INITIALLY DEFERRED
);
CREATE TABLE contract_legs (
    owner_user_id TEXT NOT NULL DEFAULT NULLIF(current_setting('app.current_user_id',true),'') REFERENCES app_users(id),
    rowid BIGSERIAL UNIQUE,
    id TEXT NOT NULL,
    trade_id TEXT NOT NULL,
    leg_index INTEGER NOT NULL,
    contract_id TEXT NOT NULL DEFAULT '',
    symbol TEXT NOT NULL,
    asset_class TEXT NOT NULL DEFAULT 'OPTION' CHECK (asset_class IN ('OPTION', 'STOCK')),
    expiry TEXT,
    "right" TEXT NOT NULL CHECK ("right" IN ('CALL', 'PUT', 'STOCK')),
    strike TEXT,
    multiplier TEXT NOT NULL DEFAULT '100',
    ratio TEXT NOT NULL DEFAULT '1',
    side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    open_action TEXT NOT NULL CHECK (open_action IN ('BTO', 'STO', 'BTC', 'STC', 'BUY', 'SELL')),
    settlement_style TEXT NOT NULL DEFAULT 'PHYSICAL',
    is_standard INTEGER NOT NULL DEFAULT 1,
    contract_spec_note TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(owner_user_id,id),
    FOREIGN KEY (owner_user_id,trade_id) REFERENCES trades(owner_user_id,id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED
);
CREATE TABLE orders (
    owner_user_id TEXT NOT NULL DEFAULT NULLIF(current_setting('app.current_user_id',true),'') REFERENCES app_users(id),
    rowid BIGSERIAL UNIQUE,
    id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    pool_id TEXT,
    trade_id TEXT,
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
    legs_json TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY(owner_user_id,id),
    FOREIGN KEY (owner_user_id,account_id) REFERENCES accounts(owner_user_id,id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_user_id,pool_id) REFERENCES capital_pools(owner_user_id,id) ON DELETE SET NULL (pool_id) DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_user_id,trade_id) REFERENCES trades(owner_user_id,id) ON DELETE SET NULL (trade_id) DEFERRABLE INITIALLY DEFERRED
);
CREATE TABLE import_batches (
    owner_user_id TEXT NOT NULL DEFAULT NULLIF(current_setting('app.current_user_id',true),'') REFERENCES app_users(id),
    rowid BIGSERIAL UNIQUE,
    id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    format_type TEXT NOT NULL,
    filename TEXT NOT NULL DEFAULT '',
    file_hash TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'IMPORTED' CHECK (status IN ('IMPORTED', 'ROLLED_BACK')),
    summary_json TEXT NOT NULL DEFAULT '{}',
    raw_mapping_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    PRIMARY KEY(owner_user_id,id),
    FOREIGN KEY (owner_user_id,account_id) REFERENCES accounts(owner_user_id,id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED
);
CREATE TABLE executions (
    owner_user_id TEXT NOT NULL DEFAULT NULLIF(current_setting('app.current_user_id',true),'') REFERENCES app_users(id),
    rowid BIGSERIAL UNIQUE,
    id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    pool_id TEXT,
    trade_id TEXT,
    order_id TEXT,
    broker TEXT NOT NULL DEFAULT 'MANUAL',
    broker_execution_id TEXT,
    import_batch_id TEXT,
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
    created_at TEXT NOT NULL,
    PRIMARY KEY(owner_user_id,id),
    FOREIGN KEY (owner_user_id,account_id) REFERENCES accounts(owner_user_id,id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_user_id,pool_id) REFERENCES capital_pools(owner_user_id,id) ON DELETE SET NULL (pool_id) DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_user_id,trade_id) REFERENCES trades(owner_user_id,id) ON DELETE SET NULL (trade_id) DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_user_id,order_id) REFERENCES orders(owner_user_id,id) ON DELETE SET NULL (order_id) DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_user_id,import_batch_id) REFERENCES import_batches(owner_user_id,id) ON DELETE SET NULL (import_batch_id) DEFERRABLE INITIALLY DEFERRED
);
CREATE TABLE position_lots (
    owner_user_id TEXT NOT NULL DEFAULT NULLIF(current_setting('app.current_user_id',true),'') REFERENCES app_users(id),
    rowid BIGSERIAL UNIQUE,
    id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    pool_id TEXT,
    trade_id TEXT NOT NULL,
    open_execution_id TEXT NOT NULL,
    asset_class TEXT NOT NULL DEFAULT 'OPTION_COMBO' CHECK (asset_class IN ('OPTION_COMBO', 'OPTION_LEG', 'STOCK')),
    symbol TEXT NOT NULL,
    contract_key TEXT NOT NULL,
    expiry TEXT,
    "right" TEXT,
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
    trade_date_ny TEXT NOT NULL,
    PRIMARY KEY(owner_user_id,id),
    FOREIGN KEY (owner_user_id,account_id) REFERENCES accounts(owner_user_id,id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_user_id,pool_id) REFERENCES capital_pools(owner_user_id,id) ON DELETE SET NULL (pool_id) DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_user_id,trade_id) REFERENCES trades(owner_user_id,id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_user_id,open_execution_id) REFERENCES executions(owner_user_id,id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED
);
CREATE TABLE lot_matches (
    owner_user_id TEXT NOT NULL DEFAULT NULLIF(current_setting('app.current_user_id',true),'') REFERENCES app_users(id),
    rowid BIGSERIAL UNIQUE,
    id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    trade_id TEXT NOT NULL,
    open_lot_id TEXT NOT NULL,
    close_execution_id TEXT NOT NULL,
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
    created_at TEXT NOT NULL,
    PRIMARY KEY(owner_user_id,id),
    FOREIGN KEY (owner_user_id,account_id) REFERENCES accounts(owner_user_id,id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_user_id,trade_id) REFERENCES trades(owner_user_id,id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_user_id,open_lot_id) REFERENCES position_lots(owner_user_id,id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_user_id,close_execution_id) REFERENCES executions(owner_user_id,id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED
);
CREATE TABLE cash_ledger (
    owner_user_id TEXT NOT NULL DEFAULT NULLIF(current_setting('app.current_user_id',true),'') REFERENCES app_users(id),
    rowid BIGSERIAL UNIQUE,
    id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    pool_id TEXT,
    trade_id TEXT,
    execution_id TEXT,
    import_batch_id TEXT,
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
    created_at TEXT NOT NULL,
    PRIMARY KEY(owner_user_id,id),
    FOREIGN KEY (owner_user_id,account_id) REFERENCES accounts(owner_user_id,id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_user_id,pool_id) REFERENCES capital_pools(owner_user_id,id) ON DELETE SET NULL (pool_id) DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_user_id,trade_id) REFERENCES trades(owner_user_id,id) ON DELETE SET NULL (trade_id) DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_user_id,execution_id) REFERENCES executions(owner_user_id,id) ON DELETE SET NULL (execution_id) DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_user_id,import_batch_id) REFERENCES import_batches(owner_user_id,id) ON DELETE SET NULL (import_batch_id) DEFERRABLE INITIALLY DEFERRED
);
CREATE TABLE settlement_events (
    owner_user_id TEXT NOT NULL DEFAULT NULLIF(current_setting('app.current_user_id',true),'') REFERENCES app_users(id),
    rowid BIGSERIAL UNIQUE,
    id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    trade_id TEXT NOT NULL,
    execution_id TEXT,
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
    created_at TEXT NOT NULL,
    PRIMARY KEY(owner_user_id,id),
    FOREIGN KEY (owner_user_id,account_id) REFERENCES accounts(owner_user_id,id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_user_id,trade_id) REFERENCES trades(owner_user_id,id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (owner_user_id,execution_id) REFERENCES executions(owner_user_id,id) ON DELETE SET NULL (execution_id) DEFERRABLE INITIALLY DEFERRED
);
CREATE TABLE quotes (
    owner_user_id TEXT NOT NULL DEFAULT NULLIF(current_setting('app.current_user_id',true),'') REFERENCES app_users(id),
    rowid BIGSERIAL UNIQUE,
    id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    contract_key TEXT NOT NULL,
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
    rho TEXT,
    PRIMARY KEY(owner_user_id,id),
    UNIQUE(owner_user_id,contract_key)
);
CREATE TABLE reconciliations (
    owner_user_id TEXT NOT NULL DEFAULT NULLIF(current_setting('app.current_user_id',true),'') REFERENCES app_users(id),
    rowid BIGSERIAL UNIQUE,
    id TEXT NOT NULL,
    account_id TEXT NOT NULL,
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
    created_at TEXT NOT NULL,
    PRIMARY KEY(owner_user_id,id),
    FOREIGN KEY (owner_user_id,account_id) REFERENCES accounts(owner_user_id,id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED
);
CREATE TABLE rule_cards (
    owner_user_id TEXT NOT NULL DEFAULT NULLIF(current_setting('app.current_user_id',true),'') REFERENCES app_users(id),
    rowid BIGSERIAL UNIQUE,
    id TEXT NOT NULL,
    lesson_code TEXT NOT NULL,
    title TEXT NOT NULL,
    version TEXT NOT NULL DEFAULT 'v1.0',
    class_defaults_json TEXT NOT NULL DEFAULT '{}',
    personal_overrides_json TEXT NOT NULL DEFAULT '{}',
    source_ref TEXT NOT NULL DEFAULT '',
    exception_reason TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY(owner_user_id,id)
);
CREATE TABLE reviews (
    owner_user_id TEXT NOT NULL DEFAULT NULLIF(current_setting('app.current_user_id',true),'') REFERENCES app_users(id),
    rowid BIGSERIAL UNIQUE,
    id TEXT NOT NULL,
    trade_id TEXT NOT NULL,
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
    updated_at TEXT NOT NULL,
    PRIMARY KEY(owner_user_id,id),
    FOREIGN KEY (owner_user_id,trade_id) REFERENCES trades(owner_user_id,id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED
);

CREATE UNIQUE INDEX idx_exec_unique ON executions(owner_user_id,account_id,broker,broker_execution_id)
 WHERE broker_execution_id IS NOT NULL AND broker_execution_id <> '' AND is_void = 0
 AND UPPER(broker_execution_id) NOT LIKE 'LOCAL_%' AND UPPER(broker_execution_id) NOT LIKE 'SYNTH_%'
 AND UPPER(broker_execution_id) NOT LIKE 'MANUAL_%';
CREATE INDEX idx_sessions_user ON user_sessions(user_id);
CREATE INDEX idx_legs_trade ON contract_legs(owner_user_id,trade_id);
CREATE INDEX idx_ex_trade ON executions(owner_user_id,trade_id);
CREATE INDEX idx_lot_trade ON position_lots(owner_user_id,trade_id);
CREATE INDEX idx_matches_trade ON lot_matches(owner_user_id,trade_id);
INSERT INTO app_users(id,email,role,is_invited,created_at) VALUES ('__demo__','fixture@example.invalid','member',0,'2026-01-01T00:00:00Z');
ALTER TABLE app_users ENABLE ROW LEVEL SECURITY;
ALTER TABLE app_users FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON app_users USING (id=nullif(current_setting('app.current_user_id',true),'') OR email=nullif(current_setting('app.login_email',true),'')) WITH CHECK (id=nullif(current_setting('app.current_user_id',true),'') OR email=nullif(current_setting('app.login_email',true),''));
ALTER TABLE otp_challenges ENABLE ROW LEVEL SECURITY;
ALTER TABLE otp_challenges FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON otp_challenges USING (email=nullif(current_setting('app.login_email',true),'')) WITH CHECK (email=nullif(current_setting('app.login_email',true),''));
ALTER TABLE otp_rate_limits ENABLE ROW LEVEL SECURITY;
ALTER TABLE otp_rate_limits FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON otp_rate_limits USING (email=nullif(current_setting('app.login_email',true),'')) WITH CHECK (email=nullif(current_setting('app.login_email',true),''));
ALTER TABLE user_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE user_sessions FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON user_sessions USING (user_id=nullif(current_setting('app.current_user_id',true),'') OR token_hash=nullif(current_setting('app.session_digest',true),'')) WITH CHECK (user_id=nullif(current_setting('app.current_user_id',true),'') OR token_hash=nullif(current_setting('app.session_digest',true),''));
ALTER TABLE user_preferences ENABLE ROW LEVEL SECURITY;
ALTER TABLE user_preferences FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON user_preferences USING (user_id=nullif(current_setting('app.current_user_id',true),'')) WITH CHECK (user_id=nullif(current_setting('app.current_user_id',true),''));
ALTER TABLE ledger_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE ledger_versions FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON ledger_versions USING (owner_user_id=nullif(current_setting('app.current_user_id',true),'')) WITH CHECK (owner_user_id=nullif(current_setting('app.current_user_id',true),''));
ALTER TABLE ledger_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE ledger_events FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON ledger_events USING (owner_user_id=nullif(current_setting('app.current_user_id',true),'')) WITH CHECK (owner_user_id=nullif(current_setting('app.current_user_id',true),''));
ALTER TABLE idempotency_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE idempotency_keys FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON idempotency_keys USING (owner_user_id=nullif(current_setting('app.current_user_id',true),'')) WITH CHECK (owner_user_id=nullif(current_setting('app.current_user_id',true),''));
ALTER TABLE assisted_entry_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE assisted_entry_requests FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON assisted_entry_requests USING (claimed_by_user_id=nullif(current_setting('app.current_user_id',true),'') OR origin_session_hash=nullif(current_setting('app.origin_digest',true),'')
 OR (claimed_by_user_id IS NULL AND pairing_code_hash=nullif(current_setting('app.pair_digest',true),''))) WITH CHECK (claimed_by_user_id=nullif(current_setting('app.current_user_id',true),'') OR origin_session_hash=nullif(current_setting('app.origin_digest',true),'')
 OR (claimed_by_user_id IS NULL AND pairing_code_hash=nullif(current_setting('app.pair_digest',true),'')));
ALTER TABLE accounts ENABLE ROW LEVEL SECURITY;
ALTER TABLE accounts FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON accounts USING (owner_user_id=nullif(current_setting('app.current_user_id',true),'')) WITH CHECK (owner_user_id=nullif(current_setting('app.current_user_id',true),''));
ALTER TABLE capital_pools ENABLE ROW LEVEL SECURITY;
ALTER TABLE capital_pools FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON capital_pools USING (owner_user_id=nullif(current_setting('app.current_user_id',true),'')) WITH CHECK (owner_user_id=nullif(current_setting('app.current_user_id',true),''));
ALTER TABLE trades ENABLE ROW LEVEL SECURITY;
ALTER TABLE trades FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON trades USING (owner_user_id=nullif(current_setting('app.current_user_id',true),'')) WITH CHECK (owner_user_id=nullif(current_setting('app.current_user_id',true),''));
ALTER TABLE contract_legs ENABLE ROW LEVEL SECURITY;
ALTER TABLE contract_legs FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON contract_legs USING (owner_user_id=nullif(current_setting('app.current_user_id',true),'')) WITH CHECK (owner_user_id=nullif(current_setting('app.current_user_id',true),''));
ALTER TABLE orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE orders FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON orders USING (owner_user_id=nullif(current_setting('app.current_user_id',true),'')) WITH CHECK (owner_user_id=nullif(current_setting('app.current_user_id',true),''));
ALTER TABLE import_batches ENABLE ROW LEVEL SECURITY;
ALTER TABLE import_batches FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON import_batches USING (owner_user_id=nullif(current_setting('app.current_user_id',true),'')) WITH CHECK (owner_user_id=nullif(current_setting('app.current_user_id',true),''));
ALTER TABLE executions ENABLE ROW LEVEL SECURITY;
ALTER TABLE executions FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON executions USING (owner_user_id=nullif(current_setting('app.current_user_id',true),'')) WITH CHECK (owner_user_id=nullif(current_setting('app.current_user_id',true),''));
ALTER TABLE position_lots ENABLE ROW LEVEL SECURITY;
ALTER TABLE position_lots FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON position_lots USING (owner_user_id=nullif(current_setting('app.current_user_id',true),'')) WITH CHECK (owner_user_id=nullif(current_setting('app.current_user_id',true),''));
ALTER TABLE lot_matches ENABLE ROW LEVEL SECURITY;
ALTER TABLE lot_matches FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON lot_matches USING (owner_user_id=nullif(current_setting('app.current_user_id',true),'')) WITH CHECK (owner_user_id=nullif(current_setting('app.current_user_id',true),''));
ALTER TABLE cash_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE cash_ledger FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON cash_ledger USING (owner_user_id=nullif(current_setting('app.current_user_id',true),'')) WITH CHECK (owner_user_id=nullif(current_setting('app.current_user_id',true),''));
ALTER TABLE settlement_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE settlement_events FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON settlement_events USING (owner_user_id=nullif(current_setting('app.current_user_id',true),'')) WITH CHECK (owner_user_id=nullif(current_setting('app.current_user_id',true),''));
ALTER TABLE quotes ENABLE ROW LEVEL SECURITY;
ALTER TABLE quotes FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON quotes USING (owner_user_id=nullif(current_setting('app.current_user_id',true),'')) WITH CHECK (owner_user_id=nullif(current_setting('app.current_user_id',true),''));
ALTER TABLE reconciliations ENABLE ROW LEVEL SECURITY;
ALTER TABLE reconciliations FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON reconciliations USING (owner_user_id=nullif(current_setting('app.current_user_id',true),'')) WITH CHECK (owner_user_id=nullif(current_setting('app.current_user_id',true),''));
ALTER TABLE rule_cards ENABLE ROW LEVEL SECURITY;
ALTER TABLE rule_cards FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON rule_cards USING (owner_user_id=nullif(current_setting('app.current_user_id',true),'')) WITH CHECK (owner_user_id=nullif(current_setting('app.current_user_id',true),''));
ALTER TABLE reviews ENABLE ROW LEVEL SECURITY;
ALTER TABLE reviews FORCE ROW LEVEL SECURITY;
CREATE POLICY wb_scope ON reviews USING (owner_user_id=nullif(current_setting('app.current_user_id',true),'')) WITH CHECK (owner_user_id=nullif(current_setting('app.current_user_id',true),''));
REVOKE ALL ON ALL TABLES IN SCHEMA wb FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA wb FROM PUBLIC;

-- [PRIVILEGES] Explicit least-privilege grants & Supabase public/anon/authenticated lockdown
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA wb FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA wb REVOKE ALL ON TABLES FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA wb REVOKE ALL ON SEQUENCES FROM PUBLIC;
ALTER DEFAULT PRIVILEGES IN SCHEMA wb REVOKE ALL ON FUNCTIONS FROM PUBLIC;

DO $$
DECLARE
    r TEXT;
BEGIN
    FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
            EXECUTE format('REVOKE ALL ON SCHEMA wb FROM %I', r);
            EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA wb FROM %I', r);
            EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA wb FROM %I', r);
            EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA wb FROM %I', r);
        END IF;
    END LOOP;
END $$;

GRANT USAGE ON SCHEMA wb TO wb_app_user;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA wb TO wb_app_user;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA wb TO wb_app_user;

COMMIT;
