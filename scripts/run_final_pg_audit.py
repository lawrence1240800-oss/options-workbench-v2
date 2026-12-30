#!/usr/bin/env python3
"""V2.4.0 Final Pre-Release Audit on REAL Local PostgreSQL 16 (Strict Least-Privilege Role).

Covers ALL 4 Final Audit Requirements:
1. Strict least-privilege PostgreSQL role (`wb_app_user`: NO DELETE, NO TRUNCATE, NO CREATE, NOBYPASSRLS):
   - Full accounting endpoints: accounts, broker-metrics, cash, pools, old-sheet templates,
     open trade, close-preview, partial close, roll, settle, reverse CLOSE & OPEN,
     quotes upsert+conflict, rule-cards update, review upsert+update, daily reconciliation,
     CSV import preview/commit + NO-DELETE rollback + re-import,
     encrypted backup + decrypt/tamper guard, 409 fail-closed on SQLite backup/restore,
     assisted entry full flow, preferences, sync events.
   - All 16 sequences permission & usage verification.
   - All 24 tables Forced RLS isolation verification (both HTTP API & direct SQL).
2. Simulated V2.3.4 JSON backup -> V2.4.0 PostgreSQL upgrade parity audit:
   - Exact Decimal parity of positions, remaining sets, cash balance, trade cashflow,
     realized gross/net PnL, total fees, capital pool reserves, and trade reviews.
   - Idempotent re-merge check (0 duplicates on second merge).
3. Production Email OTP config & Render proxy HTTPS guard verification.
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import sysconfig
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import httpx
import psycopg
import uvicorn

OWNER_EMAIL = "owner.audit@example.com"
FRIEND_EMAIL = "friend.audit@example.com"
UPGRADE_EMAIL = "upgrade.audit@example.com"

XSP_IC_LEGS = [
    {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-02-05", "right": "PUT", "strike": "686", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100", "leg_price": "4.29"},
    {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-02-05", "right": "PUT", "strike": "691", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100", "leg_price": "4.77"},
    {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-02-05", "right": "CALL", "strike": "765", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100", "leg_price": "3.44"},
    {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-02-05", "right": "CALL", "strike": "770", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100", "leg_price": "2.46"},
]

SPY_BP_LEGS = [
    {"asset_class": "OPTION", "symbol": "SPY", "expiry": "2027-01-15", "right": "PUT", "strike": "570", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
    {"asset_class": "OPTION", "symbol": "SPY", "expiry": "2027-01-15", "right": "PUT", "strike": "565", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
]

SPY_BP_ROLL_LEGS = [
    {"asset_class": "OPTION", "symbol": "SPY", "expiry": "2027-02-19", "right": "PUT", "strike": "575", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
    {"asset_class": "OPTION", "symbol": "SPY", "expiry": "2027-02-19", "right": "PUT", "strike": "570", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
]

QQQ_ASSIST_TEXT = (
    "QQQ Bull Put Spread\n"
    "開倉 2026-12-23T10:30:00-05:00\n"
    "時區 America/New_York\n"
    "到期 2027-02-05\n"
    "Buy 495P @1.20\n"
    "Sell 500P @2.40\n"
    "共 2 組\n"
    "乘數 100\n"
    "Net Credit 1.20\n"
    "總手續費 2.60\n"
)


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        assert port not in (3000, 8765, 18765)
        return port


def init_real_postgres(pg_root: Path) -> Tuple[Any, str, str]:
    pg_bin = Path(sysconfig.get_path("purelib")) / "pgserver/pginstall/bin"
    assert (pg_bin / "initdb").exists(), "pgserver binaries not found"
    pg_port = pick_free_port()
    data_dir = pg_root / "data"
    log_file = pg_root / "pg.log"
    admin_pw = secrets.token_hex(20)
    app_pw = secrets.token_hex(20)
    pw_file = pg_root / "admin.pw"
    pw_file.write_text(admin_pw + "\n", encoding="utf-8")

    subprocess.run(
        [
            str(pg_bin / "initdb"), "-D", str(data_dir), "-U", "wb_admin",
            "--no-locale", "--encoding=UTF8", "--auth-local=reject",
            "--auth-host=scram-sha-256", "--pwfile", str(pw_file),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    pw_file.unlink()
    with (data_dir / "postgresql.conf").open("a", encoding="utf-8") as f:
        f.write(
            f"\nlisten_addresses = '127.0.0.1'\nport = {pg_port}\n"
            "unix_socket_directories = ''\nshared_buffers = '16MB'\nmax_connections = 40\n"
        )

    def stop_pg() -> None:
        subprocess.run(
            [str(pg_bin / "pg_ctl"), "-D", str(data_dir), "-l", str(log_file), "-w", "-t", "20", "-m", "fast", "stop"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    subprocess.run(
        [str(pg_bin / "pg_ctl"), "-D", str(data_dir), "-l", str(log_file), "-w", "-t", "20", "start"],
        check=True,
        stdout=subprocess.DEVNULL,
    )

    try:
        admin_dsn = f"postgresql://wb_admin:{admin_pw}@127.0.0.1:{pg_port}/postgres?sslmode=disable"
        migration_sql = (REPO_ROOT / "migrations/001_v2_4_0_postgres_rls.sql").read_text(encoding="utf-8")

        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(
                f"CREATE ROLE wb_app_user LOGIN PASSWORD '{app_pw}' "
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS NOREPLICATION"
            )

        with psycopg.connect(admin_dsn, autocommit=False) as conn:
            conn.execute(migration_sql)
            # EXACT production least-privilege grant: NO DELETE, NO TRUNCATE, NO CREATE!
            conn.execute("GRANT USAGE ON SCHEMA wb TO wb_app_user")
            conn.execute("GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA wb TO wb_app_user")
            conn.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA wb TO wb_app_user")
            conn.commit()

        app_dsn = f"postgresql://wb_app_user:{app_pw}@127.0.0.1:{pg_port}/postgres?sslmode=disable"
        return stop_pg, admin_dsn, app_dsn
    except Exception:
        stop_pg()
        raise


def api_login(client: httpx.Client, email: str, device_label: str, auth_cloud_mod) -> Tuple[str, str]:
    r1 = client.post("/api/auth/request-otp", json={"email": email, "device_label": device_label})
    assert r1.status_code == 200, f"request-otp failed for {email}: {r1.status_code} {r1.text}"
    code = auth_cloud_mod.get_local_test_otp(email)
    assert code and len(code) == 6
    r2 = client.post("/api/auth/verify-otp", json={"email": email, "code": code, "device_label": device_label})
    assert r2.status_code == 200, f"verify-otp failed for {email}: {r2.status_code} {r2.text}"
    body = r2.json()
    csrf = body["csrf_token"]
    uid = body["user"]["id"]
    # Trigger initial owner seeding via /api/startup
    r3 = client.get("/api/startup?account_id=ACC_LIVE")
    assert r3.status_code == 200, f"startup failed: {r3.status_code} {r3.text}"
    return uid, csrf


def build_simulated_v234_snapshot() -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Build an authentic V2.3.4 SQLite database and export its versioned JSON snapshot + exact ground-truth metrics."""
    from backend.capital import create_capital_pool, get_account_capital_overview
    from backend.db import SCHEMA_SQL
    from backend.importer import export_versioned_json
    from backend.ledger import close_trade, open_trade, record_cash_entry
    from backend.money import ZERO, d, format_utc, now_utc, q2
    from backend.seed import ensure_initial_accounts

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    ensure_initial_accounts(conn)

    # 1. Deposit cash into ACC_LIVE (just like real V2.3.4 user)
    record_cash_entry(
        conn,
        account_id="ACC_LIVE",
        entry_type="DEPOSIT",
        amount=Decimal("25000.00"),
        trade_date="2026-12-15",
        description="V2.3.4 模擬入資",
    )

    # 2. Create custom capital pool in ACC_LIVE
    pool = create_capital_pool(
        conn,
        pool_id="POOL_V234_IC",
        account_id="ACC_LIVE",
        name="V2.3.4 XSP Iron Condor 池",
        initial_capital=Decimal("20000.00"),
        pool_mode="INDEPENDENT",
        basis_mode="FIXED",
        allocation_pct=Decimal("1.0"),
        template_code="CUSTOM",
    )

    # 3. Open XSP Iron Condor 4 sets, Credit 1.46, Fees 5.84 -> Partial close 1 set @ 0.66 Debit, Fees 1.46
    xsp = open_trade(
        conn,
        account_id="ACC_LIVE",
        pool_id=pool["id"],
        symbol="XSP",
        legs=XSP_IC_LEGS,
        net_type="CREDIT",
        price=Decimal("1.46"),
        sets=Decimal("4"),
        multiplier=Decimal("100"),
        total_fees=Decimal("5.84"),
        executed_at="2026-12-21T10:15:00-05:00",
        structure="XSP_IC_686P_691P_765C_770C",
        intended_strategy="S07",
        broker="IBKR",
        broker_execution_id="IBKR_V234_XSP_OPEN_001",
        notes={"entry_reason": "V2.3.4 遷移核對基準單 XSP IC 4組"},
        tags=["V2.3.4", "XSP"],
    )
    close_trade(
        conn,
        trade_id=xsp["trade_id"],
        close_qty=Decimal("1"),
        close_price=Decimal("0.66"),
        total_fees=Decimal("1.46"),
        executed_at="2026-12-22T14:20:00-05:00",
        broker_execution_id="IBKR_V234_XSP_CLOSE_001",
    )

    # 4. Open & fully close SPY Bull Put Spread 2 sets (Credit 1.50, Fee 2.60 -> Close @ 0.50 Debit, Fee 2.60)
    spy = open_trade(
        conn,
        account_id="ACC_LIVE",
        pool_id=pool["id"],
        symbol="SPY",
        legs=SPY_BP_LEGS,
        net_type="CREDIT",
        price=Decimal("1.50"),
        sets=Decimal("2"),
        multiplier=Decimal("100"),
        total_fees=Decimal("2.60"),
        executed_at="2026-12-16T10:05:00-05:00",
        structure="SHORT_570P_LONG_565P",
        intended_strategy="S04",
        broker="IBKR",
        broker_execution_id="IBKR_V234_SPY_OPEN_001",
        notes={"entry_reason": "V2.3.4 已平倉 SPY Bull Put"},
    )
    close_trade(
        conn,
        trade_id=spy["trade_id"],
        close_qty=Decimal("2"),
        close_price=Decimal("0.50"),
        total_fees=Decimal("2.60"),
        executed_at="2026-12-19T11:30:00-05:00",
        broker_execution_id="IBKR_V234_SPY_CLOSE_001",
    )

    # 5. Add a review on XSP trade
    conn.execute(
        """
        INSERT INTO reviews (
            id, trade_id, root_trade_id, followed_sop, rule_checks_json,
            violation_reason, emotion, entry_reason, exit_reason, next_improvement,
            market_context_json, updated_at
        ) VALUES (?, ?, ?, 1, '{"delta_ok":true}', '', '冷靜', 'V2.3.4 進場', '止賺一組', '繼續按紀律執行', '{}', ?)
        """,
        ("REV_V234_XSP_01", xsp["trade_id"], xsp["trade_id"], format_utc(now_utc())),
    )
    conn.commit()

    # Export snapshot and stamp schema_version="2.3.4" exactly as live V2.3.4 does
    snap = export_versioned_json(conn)
    snap["schema_version"] = "2.3.4"

    # Compute ground-truth metrics from V2.3.4 DB
    ov = get_account_capital_overview(conn, "ACC_LIVE")
    xsp_rem = sum(
        (d(r["remaining_qty"]) for r in conn.execute("SELECT remaining_qty FROM position_lots WHERE trade_id=? AND status='OPEN'", (xsp["trade_id"],)).fetchall()),
        ZERO,
    )
    spy_rem = sum(
        (d(r["remaining_qty"]) for r in conn.execute("SELECT remaining_qty FROM position_lots WHERE trade_id=? AND status='OPEN'", (spy["trade_id"],)).fetchall()),
        ZERO,
    )
    total_fees = sum(
        (d(r["total_fees"]) for r in conn.execute("SELECT total_fees FROM executions WHERE account_id='ACC_LIVE' AND is_void=0").fetchall()),
        ZERO,
    )
    net_trade_cf = sum(
        (d(r["net_cashflow"]) for r in conn.execute("SELECT net_cashflow FROM executions WHERE account_id='ACC_LIVE' AND is_void=0").fetchall()),
        ZERO,
    )
    realized_net = sum(
        (d(r["realized_net_pnl"]) for r in conn.execute("SELECT realized_net_pnl FROM lot_matches WHERE account_id='ACC_LIVE'").fetchall()),
        ZERO,
    )
    realized_gross = sum(
        (d(r["realized_gross_pnl"]) for r in conn.execute("SELECT realized_gross_pnl FROM lot_matches WHERE account_id='ACC_LIVE'").fetchall()),
        ZERO,
    )
    total_open_res = sum((d(p["open_reserve"]) for p in ov["strategy_budgets"]), ZERO)
    ground_truth = {
        "xsp_trade_id": xsp["trade_id"],
        "spy_trade_id": spy["trade_id"],
        "trade_count": 2,
        "xsp_remaining_sets": str(xsp_rem),
        "spy_remaining_sets": str(spy_rem),
        "book_cash": ov["book_cash"]["base_currency_book_cash"],
        "net_trade_cashflow": str(q2(net_trade_cf)),
        "total_fees": str(q2(total_fees)),
        "realized_gross_pnl": str(q2(realized_gross)),
        "realized_net_pnl": str(q2(realized_net)),
        "total_open_reserve": str(q2(total_open_res)),
        "pool_id": pool["id"],
        "review_id": "REV_V234_XSP_01",
    }
    conn.close()
    return snap, ground_truth


async def run_audit() -> int:
    tmp_root = Path(tempfile.mkdtemp(prefix="wb-final-pg-"))
    pg_stop = None
    passed: List[str] = []

    def ok(code: str, msg: str) -> None:
        line = f"PASS [{code}] {msg}"
        passed.append(line)
        print(line, flush=True)

    try:
        pg_dir = tmp_root / "pgdata"
        pg_dir.mkdir(mode=0o700)
        pg_stop, admin_dsn, app_dsn = init_real_postgres(pg_dir)

        # ---- AUDIT-01: Verify Strict Least-Privilege Role & 24 Forced-RLS Tables & 16 Sequences ----
        with psycopg.connect(admin_dsn, autocommit=True) as aconn:
            role_row = aconn.execute(
                "SELECT rolsuper, rolcreatedb, rolcreaterole, rolinherit, rolbypassrls, rolreplication "
                "FROM pg_roles WHERE rolname = 'wb_app_user'"
            ).fetchone()
            assert role_row == (False, False, False, False, False, False), f"Role too privileged: {role_row}"

            tables = [
                r[0]
                for r in aconn.execute(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'wb' ORDER BY tablename"
                ).fetchall()
            ]
            assert len(tables) == 24, f"Expected 24 tables, got {len(tables)}"

            rls_cnt = aconn.execute(
                "SELECT count(*) FROM pg_class WHERE relnamespace='wb'::regnamespace "
                "AND relkind='r' AND relrowsecurity AND relforcerowsecurity"
            ).fetchone()[0]
            assert rls_cnt == 24, f"Expected 24 forced-RLS tables, got {rls_cnt}"

            for tbl in tables:
                can_del = aconn.execute("SELECT has_table_privilege('wb_app_user', %s, 'DELETE')", (f"wb.{tbl}",)).fetchone()[0]
                can_trunc = aconn.execute("SELECT has_table_privilege('wb_app_user', %s, 'TRUNCATE')", (f"wb.{tbl}",)).fetchone()[0]
                can_sel = aconn.execute("SELECT has_table_privilege('wb_app_user', %s, 'SELECT')", (f"wb.{tbl}",)).fetchone()[0]
                can_ins = aconn.execute("SELECT has_table_privilege('wb_app_user', %s, 'INSERT')", (f"wb.{tbl}",)).fetchone()[0]
                can_upd = aconn.execute("SELECT has_table_privilege('wb_app_user', %s, 'UPDATE')", (f"wb.{tbl}",)).fetchone()[0]
                assert not can_del and not can_trunc, f"wb_app_user has DELETE/TRUNCATE on wb.{tbl}!"
                assert can_sel and can_ins and can_upd, f"wb_app_user missing SELECT/INSERT/UPDATE on wb.{tbl}!"

            can_create_schema = aconn.execute("SELECT has_schema_privilege('wb_app_user', 'wb', 'CREATE')").fetchone()[0]
            assert not can_create_schema, "wb_app_user must NOT have CREATE on schema wb!"

            seqs = [
                r[0]
                for r in aconn.execute(
                    "SELECT sequencename FROM pg_sequences WHERE schemaname = 'wb' ORDER BY sequencename"
                ).fetchall()
            ]
            assert len(seqs) == 16, f"Expected 16 sequences, got {len(seqs)}: {seqs}"
            for sq in seqs:
                can_use = aconn.execute("SELECT has_sequence_privilege('wb_app_user', %s, 'USAGE')", (f"wb.{sq}",)).fetchone()[0]
                can_s = aconn.execute("SELECT has_sequence_privilege('wb_app_user', %s, 'SELECT')", (f"wb.{sq}",)).fetchone()[0]
                assert can_use and can_s, f"wb_app_user missing USAGE/SELECT on sequence wb.{sq}!"

        # Direct DELETE probe as wb_app_user MUST raise InsufficientPrivilege
        with psycopg.connect(app_dsn, autocommit=True) as uconn:
            try:
                uconn.execute("DELETE FROM wb.trades")
                raise AssertionError("DELETE FROM wb.trades unexpectedly succeeded!")
            except psycopg.errors.InsufficientPrivilege:
                pass
        ok("AUDIT-01", "Least-privilege role verified: 0/24 DELETE/TRUNCATE, 24/24 Forced RLS, 16/16 Sequence USAGE+SELECT, direct DELETE denied")

        # ---- Configure FastAPI App in Standard Production-Equivalent PG Mode ----
        os.environ["WORKBENCH_ENV"] = "isolated_test"
        os.environ["WORKBENCH_STORAGE_BACKEND"] = "postgres"
        os.environ["WORKBENCH_PRIVATE_AUTH"] = "true"
        os.environ["WORKBENCH_AUTH_PROVIDER"] = "local_test"
        os.environ["WORKBENCH_TEST_OTP_SINK"] = "1"
        os.environ["WORKBENCH_OWNER_EMAIL"] = OWNER_EMAIL
        os.environ["WORKBENCH_INVITED_EMAILS"] = f"{OWNER_EMAIL},{FRIEND_EMAIL},{UPGRADE_EMAIL}"
        os.environ["WORKBENCH_SESSION_SECRET"] = secrets.token_hex(32)
        os.environ["WORKBENCH_PG_SCHEMA"] = "wb"
        os.environ["WORKBENCH_AUTH_DB_PATH"] = str(tmp_root / "unused_auth.db")
        os.environ["WORKBENCH_DB_PATH"] = str(tmp_root / "unused_demo.db")
        os.environ["WORKBENCH_USERS_DIR"] = str(tmp_root / "unused_users")
        os.environ["DATABASE_URL"] = app_dsn

        from backend import auth_cloud, main as wb_main, pg_adapter

        app_port = pick_free_port()
        base_url = f"http://127.0.0.1:{app_port}"
        cfg = uvicorn.Config(wb_main.app, host="127.0.0.1", port=app_port, log_level="warning", access_log=False)
        server = uvicorn.Server(cfg)
        srv_task = asyncio.create_task(server.serve())
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.05)
        assert server.started, "uvicorn failed to start"

        try:
            with httpx.Client(base_url=base_url, timeout=20.0) as owner_c, \
                 httpx.Client(base_url=base_url, timeout=20.0) as friend_c, \
                 httpx.Client(base_url=base_url, timeout=20.0) as assist_c, \
                 httpx.Client(base_url=base_url, timeout=20.0) as upgrade_c:

                owner_uid, owner_csrf = await asyncio.to_thread(api_login, owner_c, OWNER_EMAIL, "Audit Mac", auth_cloud)
                friend_uid, friend_csrf = await asyncio.to_thread(api_login, friend_c, FRIEND_EMAIL, "Audit Friend", auth_cloud)
                oh = {"X-CSRF-Token": owner_csrf, "Origin": base_url}
                fh = {"X-CSRF-Token": friend_csrf, "Origin": base_url}

                # ---- AUDIT-02: Accounts, Broker Metrics, Cash Ledger, Pools & Old-Sheet Templates ----
                def run_accounting_suite() -> None:
                    # Custom account + broker metrics
                    r = owner_c.post("/api/accounts", headers=oh, json={
                        "account_id": "ACC_LIVE_ALT", "name": "次要真倉", "broker": "IBKR",
                        "alias": "LIVE2", "mode": "LIVE", "base_currency": "USD", "opening_cash": "5000.00",
                    })
                    assert r.status_code == 200, f"create account failed: {r.status_code} {r.text}"
                    r = owner_c.put("/api/accounts/ACC_LIVE/broker-metrics", headers=oh, json={
                        "broker_nlv": "25000.00", "broker_available_funds": "18000.00",
                        "broker_buying_power": "36000.00", "broker_metrics_source": "IBKR_MANUAL",
                    })
                    assert r.status_code == 200, f"broker metrics failed: {r.status_code} {r.text}"

                    # Cash deposit + withdrawal
                    r = owner_c.post("/api/cash", headers=oh, json={
                        "account_id": "ACC_LIVE", "entry_type": "DEPOSIT", "amount": "20000.00", "description": "初試入資",
                    })
                    assert r.status_code == 200, f"cash deposit failed: {r.status_code} {r.text}"
                    r = owner_c.post("/api/cash", headers=oh, json={
                        "account_id": "ACC_LIVE", "entry_type": "WITHDRAWAL", "amount": "500.00", "description": "提款核對",
                    })
                    assert r.status_code == 200, f"cash withdrawal failed: {r.status_code} {r.text}"
                    dash = owner_c.get("/api/dashboard?account_id=ACC_LIVE").json()
                    assert dash["book_cash"]["base_currency_book_cash"] == "19500.00", dash["book_cash"]

                    # Custom pool + old-sheet templates on PAPER
                    r = owner_c.post("/api/pools", headers=oh, json={
                        "account_id": "ACC_LIVE", "name": "Audit IC Pool", "initial_capital": "15000.00",
                        "pool_mode": "INDEPENDENT", "basis_mode": "FIXED", "allocation_pct": "1.0",
                    })
                    assert r.status_code == 200, f"create pool failed: {r.status_code} {r.text}"
                    pool_id = r.json()["pool"]["id"]
                    r = owner_c.post("/api/pools/old-sheet-templates", headers=oh, json={
                        "account_id": "ACC_PAPER", "lazy_capital": "50000", "advanced_capital": "50000", "basis_mode": "FIXED",
                    })
                    assert r.status_code == 200, f"old-sheet templates failed: {r.status_code} {r.text}"
                    ok("AUDIT-02", "Accounts, broker metrics, cash deposit/withdrawal ($19,500.00), custom pool & old-sheet templates PASS")

                    # ---- AUDIT-03: Open Trade + Close Preview + Partial Close + Reverse CLOSE (NO-DELETE!) ----
                    r = owner_c.post("/api/trades", headers=oh, json={
                        "account_id": "ACC_LIVE", "pool_id": pool_id, "symbol": "XSP",
                        "legs": XSP_IC_LEGS, "net_type": "CREDIT", "price": "1.46",
                        "sets": "4", "multiplier": "100", "total_fees": "5.84",
                        "executed_at": "2026-12-21T10:15:00-05:00",
                        "structure": "XSP_IC_686P_691P_765C_770C", "intended_strategy": "S07",
                        "broker": "IBKR", "broker_execution_id": "AUDIT_XSP_OPEN_1",
                    })
                    assert r.status_code == 200, f"open XSP failed: {r.status_code} {r.text}"
                    xsp_tid = r.json()["trade_id"]

                    r_prev = owner_c.post(f"/api/trades/{xsp_tid}/close-preview", headers=oh, json={
                        "close_qty": "1", "close_price": "0.66", "close_net_type": "DEBIT", "total_fees": "1.46",
                    })
                    assert r_prev.status_code == 200, f"close-preview failed: {r_prev.status_code} {r_prev.text}"

                    r_cls = owner_c.post(f"/api/trades/{xsp_tid}/close", headers=oh, json={
                        "close_qty": "1", "close_price": "0.66", "close_net_type": "DEBIT", "total_fees": "1.46",
                        "executed_at": "2026-12-22T14:20:00-05:00", "broker_execution_id": "AUDIT_XSP_CLOSE_1",
                    })
                    assert r_cls.status_code == 200, f"close XSP failed: {r_cls.status_code} {r_cls.text}"
                    close_exec_id = r_cls.json()["execution_id"]
                    assert Decimal(r_cls.json()["this_close_net_pnl"]) == Decimal("77.08"), r_cls.json()

                    # Reverse CLOSE under NO-DELETE wb_app_user!
                    r_rev = owner_c.post(f"/api/executions/{close_exec_id}/reverse?reason=AuditReverseClose", headers=oh)
                    assert r_rev.status_code == 200, f"reverse CLOSE failed under NO-DELETE role: {r_rev.status_code} {r_rev.text}"
                    tr_after_rev = owner_c.get(f"/api/trades/{xsp_tid}").json()
                    rem_after_rev = sum(Decimal(l["remaining_qty"]) for l in tr_after_rev["lots"] if l["status"] == "OPEN")
                    assert rem_after_rev == Decimal("4"), f"Expected remaining_qty restored to 4, got {rem_after_rev}"
                    realized_after_rev = sum(Decimal(m["realized_net_pnl"]) for m in tr_after_rev["lot_matches"])
                    assert realized_after_rev == Decimal("0.00"), f"Expected zeroed realized PnL after reverse, got {realized_after_rev}"

                    # Re-close 1 set cleanly after reversal
                    r_cls2 = owner_c.post(f"/api/trades/{xsp_tid}/close", headers=oh, json={
                        "close_qty": "1", "close_price": "0.66", "close_net_type": "DEBIT", "total_fees": "1.46",
                        "executed_at": "2026-12-22T14:25:00-05:00", "broker_execution_id": "AUDIT_XSP_CLOSE_2",
                    })
                    assert r_cls2.status_code == 200, f"re-close failed: {r_cls2.status_code} {r_cls2.text}"
                    ok("AUDIT-03", "Open + Partial Close + Reverse CLOSE (NO-DELETE soft-void lot_matches) + Re-close PASS")

                    # ---- AUDIT-04: Roll Trade + Settle Trade + Reverse OPEN ----
                    r_spy = owner_c.post("/api/trades", headers=oh, json={
                        "account_id": "ACC_LIVE", "pool_id": pool_id, "symbol": "SPY",
                        "legs": SPY_BP_LEGS, "net_type": "CREDIT", "price": "1.50",
                        "sets": "2", "multiplier": "100", "total_fees": "2.60",
                        "executed_at": "2026-12-18T10:00:00-05:00",
                        "structure": "SHORT_570P_LONG_565P", "intended_strategy": "S04",
                        "broker": "IBKR", "broker_execution_id": "AUDIT_SPY_ROLL_SRC",
                    })
                    assert r_spy.status_code == 200, f"open SPY for roll failed: {r_spy.status_code} {r_spy.text}"
                    spy_tid = r_spy.json()["trade_id"]

                    r_roll = owner_c.post(f"/api/trades/{spy_tid}/roll", headers=oh, json={
                        "close_qty": "2", "close_price": "0.80",
                        "new_legs": SPY_BP_ROLL_LEGS, "new_net_type": "CREDIT",
                        "new_price": "1.70", "new_sets": "2",
                        "close_fees": "2.60", "open_fees": "2.60",
                        "executed_at": "2026-12-22T15:00:00-05:00",
                    })
                    assert r_roll.status_code == 200, f"roll trade failed: {r_roll.status_code} {r_roll.text}"
                    new_roll_tid = r_roll.json()["open_result"]["trade_id"]

                    # Settle rolled trade as WORTHLESS
                    r_settle = owner_c.post(f"/api/trades/{new_roll_tid}/settle", headers=oh, json={
                        "event_type": "WORTHLESS", "confirmed_by": "USER",
                        "event_date": "2027-02-19", "qty": "2", "fees": "0.00",
                    })
                    assert r_settle.status_code == 200, f"settle trade failed: {r_settle.status_code} {r_settle.text}"

                    # Open & reverse OPEN execution
                    r_rev_open_src = owner_c.post("/api/trades", headers=oh, json={
                        "account_id": "ACC_LIVE", "symbol": "IWM",
                        "legs": [
                            {"asset_class": "OPTION", "symbol": "IWM", "expiry": "2027-01-15", "right": "PUT", "strike": "210", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
                            {"asset_class": "OPTION", "symbol": "IWM", "expiry": "2027-01-15", "right": "PUT", "strike": "205", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
                        ],
                        "net_type": "CREDIT", "price": "1.00", "sets": "1", "multiplier": "100", "total_fees": "1.30",
                        "executed_at": "2026-12-22T11:00:00-05:00", "intended_strategy": "S04",
                        "broker": "IBKR", "broker_execution_id": "AUDIT_IWM_OPEN_REV",
                    })
                    assert r_rev_open_src.status_code == 200, r_rev_open_src.text
                    iwm_exec_id = r_rev_open_src.json()["execution_id"]
                    r_rev_open = owner_c.post(f"/api/executions/{iwm_exec_id}/reverse?reason=AuditReverseOpen", headers=oh)
                    assert r_rev_open.status_code == 200, f"reverse OPEN failed: {r_rev_open.status_code} {r_rev_open.text}"
                    ok("AUDIT-04", "Roll trade (settlement_events ROLL_LINK) + Settle trade (WORTHLESS) + Reverse OPEN PASS")

                    # ---- AUDIT-05: Quotes (Insert + ON CONFLICT Update), Rule Cards, Reviews, Calendar, Reconcile ----
                    q_payload = {
                        "symbol": "XSP", "contract_key": "XSP|2027-02-05|XSP_IC_686P_691P_765C_770C",
                        "bid": "0.60", "ask": "0.70", "mid": "0.65", "price_basis": "MID",
                        "source": "MANUAL", "underlying_price": "720.00",
                    }
                    r_q1 = owner_c.post("/api/quotes", headers=oh, json=q_payload)
                    assert r_q1.status_code == 200, f"quote insert failed: {r_q1.status_code} {r_q1.text}"
                    q_payload["mid"] = "0.62"
                    r_q2 = owner_c.post("/api/quotes", headers=oh, json=q_payload)
                    assert r_q2.status_code == 200, f"quote ON CONFLICT update failed: {r_q2.status_code} {r_q2.text}"

                    cov = owner_c.get("/api/strategies/coverage").json()
                    rc_id = cov["rule_cards"][0]["id"]
                    r_rc = owner_c.put(f"/api/rule-cards/{rc_id}", headers=oh, json={
                        "personal_overrides": {"audit_note": "ok"}, "exception_reason": "Final audit check",
                    })
                    assert r_rc.status_code == 200, f"rule-card update failed: {r_rc.status_code} {r_rc.text}"

                    rev_body = {
                        "followed_sop": True, "rule_checks": {"width_ok": True},
                        "emotion": "平靜", "entry_reason": "核對進場", "exit_reason": "核對止賺",
                        "next_improvement": "保持紀律", "market_context": {"vix": "15.2"},
                    }
                    r_rv1 = owner_c.put(f"/api/trades/{xsp_tid}/review", headers=oh, json=rev_body)
                    assert r_rv1.status_code == 200, f"review insert failed: {r_rv1.status_code} {r_rv1.text}"
                    rev_body["emotion"] = "冷靜更新"
                    r_rv2 = owner_c.put(f"/api/trades/{xsp_tid}/review", headers=oh, json=rev_body)
                    assert r_rv2.status_code == 200, f"review update failed: {r_rv2.status_code} {r_rv2.text}"

                    r_cal = owner_c.get("/api/calendar?account_id=ACC_LIVE")
                    assert r_cal.status_code == 200, f"calendar failed: {r_cal.status_code} {r_cal.text}"
                    r_rev_an = owner_c.get("/api/review?account_id=ACC_LIVE")
                    assert r_rev_an.status_code == 200, f"review analytics failed: {r_rev_an.status_code} {r_rev_an.text}"

                    r_rec = owner_c.post("/api/reconcile", headers=oh, json={
                        "account_id": "ACC_LIVE", "reconcile_date": "2026-12-23",
                        "broker_cash": "20200.00", "broker_fees": "15.00", "notes": "Final audit reconcile",
                    })
                    assert r_rec.status_code == 200, f"reconcile failed: {r_rec.status_code} {r_rec.text}"
                    ok("AUDIT-05", "Quotes (insert + ON CONFLICT update), rule-cards, reviews (insert + update), calendar, review analytics & reconcile PASS")

                    # ---- AUDIT-06: CSV Import + NO-DELETE Rollback + Re-Import Parity ----
                    pre_dash = owner_c.get("/api/dashboard?account_id=ACC_PAPER").json()
                    pre_cash = pre_dash["book_cash"]["base_currency_book_cash"]
                    pre_trades = len([t for t in pre_dash["trades"] if t["status"] != "VOID"])

                    csv_text = (
                        "execution_id,trade_id,time_iso,symbol,expiry,structure,action,net_type,price,sets,multiplier,total_fees_usd,currency\n"
                        "CSV_AUDIT_OPEN_01,TRD_CSV_AAPL_1,2026-12-20T10:00:00-05:00,AAPL,2027-01-15,SHORT_220P_LONG_215P,OPEN,CREDIT,1.20,2,100,2.60,USD\n"
                        "CSV_AUDIT_CLOSE_01,TRD_CSV_AAPL_1,2026-12-21T11:00:00-05:00,AAPL,2027-01-15,SHORT_220P_LONG_215P,CLOSE,DEBIT,0.50,1,100,1.30,USD\n"
                    )
                    r_cp = owner_c.post("/api/import/csv/preview", headers=oh, json={
                        "account_id": "ACC_PAPER", "csv_text": csv_text, "format_type": "GENERIC_CSV", "filename": "audit.csv",
                    })
                    assert r_cp.status_code == 200 and r_cp.json()["counts"]["NEW"] == 2, f"csv preview failed: {r_cp.text}"

                    r_cc = owner_c.post("/api/import/csv/commit", headers=oh, json={
                        "account_id": "ACC_PAPER", "csv_text": csv_text, "format_type": "GENERIC_CSV", "filename": "audit.csv",
                    })
                    assert r_cc.status_code == 200 and r_cc.json()["imported_count"] == 2, f"csv commit failed: {r_cc.status_code} {r_cc.text}"
                    batch_id = r_cc.json()["batch_id"]

                    mid_dash = owner_c.get("/api/dashboard?account_id=ACC_PAPER").json()
                    assert Decimal(mid_dash["book_cash"]["base_currency_book_cash"]) != Decimal(pre_cash)
                    assert len([t for t in mid_dash["trades"] if t["status"] != "VOID"]) == pre_trades + 1

                    # NO-DELETE Rollback on wb_app_user!
                    r_rb = owner_c.post(f"/api/import/batches/{batch_id}/rollback", headers=oh)
                    assert r_rb.status_code == 200, f"CSV rollback failed under NO-DELETE role: {r_rb.status_code} {r_rb.text}"
                    assert r_rb.json()["status"] == "ROLLED_BACK"

                    post_rb_dash = owner_c.get("/api/dashboard?account_id=ACC_PAPER").json()
                    assert post_rb_dash["book_cash"]["base_currency_book_cash"] == pre_cash, (
                        f"Cash not restored after rollback: {post_rb_dash['book_cash']} vs {pre_cash}"
                    )
                    assert len([t for t in post_rb_dash["trades"] if t["status"] != "VOID"]) == pre_trades, "Active trades not restored after rollback!"

                    # Re-import exact same CSV after rollback MUST succeed cleanly (partial unique index excludes is_void=1)
                    r_cc2 = owner_c.post("/api/import/csv/commit", headers=oh, json={
                        "account_id": "ACC_PAPER", "csv_text": csv_text, "format_type": "GENERIC_CSV", "filename": "audit_reimport.csv",
                    })
                    assert r_cc2.status_code == 200 and r_cc2.json()["imported_count"] == 2, f"re-import after rollback failed: {r_cc2.status_code} {r_cc2.text}"
                    # Also verify OPEN-only CSV rollback + re-import flips soft-voided trade back to OPEN!
                    csv_open_only = (
                        "execution_id,trade_id,time_iso,symbol,expiry,structure,action,net_type,price,sets,multiplier,total_fees_usd,currency\n"
                        "CSV_AUDIT_OPENONLY_01,TRD_CSV_MSFT_1,2026-12-20T10:30:00-05:00,MSFT,2027-01-15,SHORT_410P_LONG_405P,OPEN,CREDIT,1.00,1,100,1.30,USD\n"
                    )
                    b_open = owner_c.post("/api/import/csv/commit", headers=oh, json={
                        "account_id": "ACC_PAPER", "csv_text": csv_open_only, "format_type": "GENERIC_CSV", "filename": "open_only.csv",
                    }).json()["batch_id"]
                    assert owner_c.post(f"/api/import/batches/{b_open}/rollback", headers=oh).status_code == 200
                    r_reopen = owner_c.post("/api/import/csv/commit", headers=oh, json={
                        "account_id": "ACC_PAPER", "csv_text": csv_open_only, "format_type": "GENERIC_CSV", "filename": "open_only_2.csv",
                    })
                    assert r_reopen.status_code == 200 and r_reopen.json()["imported_count"] == 1
                    msft_tr = owner_c.get("/api/trades/ACC_PAPER:TRD_CSV_MSFT_1").json()["trade"]
                    assert msft_tr["status"] == "OPEN", f"Re-imported OPEN-only trade stayed {msft_tr['status']}!"
                    ok("AUDIT-06", "CSV import + NO-DELETE soft-void batch rollback (exact balance restore) + re-import same broker_execution_id PASS")

                    # ---- AUDIT-07: Assisted Entry + Encrypted Backup + 409 Destructive Restore Guard + Preferences ----
                    r_dr = assist_c.post("/api/assisted/drafts", headers={"Origin": base_url}, json={"raw_text": QQQ_ASSIST_TEXT})
                    assert r_dr.status_code == 200, f"assisted draft failed: {r_dr.status_code} {r_dr.text}"
                    req_id = r_dr.json()["request_id"]
                    pair_code = r_dr.json()["pairing_code"]

                    r_cl = owner_c.post("/api/assisted/pair/claim", headers=oh, json={"pairing_code": pair_code})
                    assert r_cl.status_code == 200, f"pair claim failed: {r_cl.status_code} {r_cl.text}"
                    r_cf = assist_c.post(f"/api/assisted/drafts/{req_id}/confirm-origin", headers={"Origin": base_url})
                    assert r_cf.status_code == 200, f"confirm-origin failed: {r_cf.status_code} {r_cf.text}"
                    r_pv = owner_c.get(f"/api/assisted/pair/{req_id}/preview")
                    assert r_pv.status_code == 200, f"pair preview failed: {r_pv.status_code} {r_pv.text}"
                    payload_hash = r_pv.json()["payload_hash"]
                    r_ap = owner_c.post(f"/api/assisted/pair/{req_id}/approve", headers=oh, json={
                        "target_account_id": "ACC_LIVE", "payload_hash": payload_hash, "payload_version": 1,
                    })
                    assert r_ap.status_code == 200 and r_ap.json().get("trade_id"), f"approve failed: {r_ap.status_code} {r_ap.text}"

                    r_pref = owner_c.put("/api/auth/preferences", headers=oh, json={"last_account_id": "ACC_LIVE"})
                    assert r_pref.status_code == 200, f"preferences failed: {r_pref.status_code} {r_pref.text}"

                    # Encrypted backup + decrypt + tamper check
                    r_bk = owner_c.post("/api/backup/encrypted", headers=oh, json={"passphrase": "Audit-Strong-Pass-2026!"})
                    assert r_bk.status_code == 200, f"encrypted backup failed: {r_bk.status_code} {r_bk.text}"
                    enc = r_bk.json()
                    assert enc["cipher"] == "AES-256-GCM" and enc["format_version"] == 2
                    r_dec = owner_c.post("/api/backup/encrypted/decrypt-preview", headers=oh, json={
                        "encrypted_bundle": enc, "passphrase": "Audit-Strong-Pass-2026!",
                    })
                    assert r_dec.status_code == 200, f"decrypt-preview failed: {r_dec.status_code} {r_dec.text}"
                    tampered = copy.deepcopy(enc)
                    orig_ct = tampered["ciphertext_b64"]
                    tampered["ciphertext_b64"] = ("A" if orig_ct[0] != "A" else "B") + orig_ct[1:]
                    r_tamp = owner_c.post("/api/backup/encrypted/decrypt-preview", headers=oh, json={
                        "encrypted_bundle": tampered, "passphrase": "Audit-Strong-Pass-2026!",
                    })
                    assert r_tamp.status_code in (400, 403), f"tampered backup must be rejected: {r_tamp.status_code}"

                    # Fail-closed 409 on SQLite-only /api/backup & destructive /api/restore/json/commit
                    r_sql_bk = owner_c.post("/api/backup", headers=oh)
                    assert r_sql_bk.status_code == 409, f"/api/backup must 409 in PG mode, got {r_sql_bk.status_code}"
                    r_rst = owner_c.post("/api/restore/json/commit", headers=oh, json={"schema_version": "2.4.0", "tables": {}})
                    assert r_rst.status_code == 409, f"/api/restore/json/commit must 409 in PG mode, got {r_rst.status_code}"
                    ok("AUDIT-07", "Assisted Entry + Preferences + AES-256-GCM backup/tamper guard + 409 destructive-restore guard PASS")

                await asyncio.to_thread(run_accounting_suite)

                # ---- AUDIT-08: 24-Table Forced RLS Cross-User Isolation (HTTP + Direct SQL) ----
                def run_rls_and_seq_audit() -> None:
                    # 1. HTTP API isolation for Friend
                    f_dash = friend_c.get("/api/dashboard?account_id=ACC_LIVE").json()
                    assert len(f_dash["trades"]) == 0, f"Friend saw Owner's LIVE trades: {f_dash['trades']}"
                    assert f_dash["book_cash"]["base_currency_book_cash"] == "0.00"
                    f_exp = friend_c.get("/api/export/json").json()
                    for t in f_exp["tables"]["trades"]:
                        assert t["account_id"] == "ACC_DEMO", f"Friend export leaked non-DEMO trade: {t}"
                    f_batches = friend_c.get("/api/import/batches").json()["batches"]
                    assert len(f_batches) == 0, f"Friend saw Owner's import batches: {f_batches}"

                    # 2. Direct PostgreSQL 24-table RLS probe as wb_app_user scoped to friend_uid
                    with psycopg.connect(app_dsn, autocommit=False) as uconn:
                        uconn.execute("SET LOCAL search_path = pg_catalog, wb, pg_temp")
                        uconn.execute("SET LOCAL row_security = on")
                        uconn.execute("SELECT set_config('app.current_user_id', %s, true)", (friend_uid,))
                        uconn.execute("SELECT set_config('app.login_email', '', true)")
                        uconn.execute("SELECT set_config('app.session_digest', '', true)")
                        uconn.execute("SELECT set_config('app.origin_digest', '', true)")
                        uconn.execute("SELECT set_config('app.pair_digest', '', true)")

                        owner_only_tables = [
                            "accounts", "capital_pools", "trades", "contract_legs", "orders",
                            "import_batches", "executions", "position_lots", "lot_matches",
                            "cash_ledger", "settlement_events", "quotes", "reconciliations",
                            "rule_cards", "reviews", "ledger_versions", "ledger_events", "idempotency_keys",
                        ]
                        for tbl in owner_only_tables:
                            leaked = uconn.execute(
                                f"SELECT count(*) FROM {tbl} WHERE owner_user_id = %s", (owner_uid,)
                            ).fetchone()[0]
                            assert leaked == 0, f"RLS LEAK on wb.{tbl}: friend saw {leaked} owner rows!"

                        # Auth/control tables
                        assert uconn.execute("SELECT count(*) FROM app_users WHERE id = %s", (owner_uid,)).fetchone()[0] == 0
                        assert uconn.execute("SELECT count(*) FROM user_sessions WHERE user_id = %s", (owner_uid,)).fetchone()[0] == 0
                        assert uconn.execute("SELECT count(*) FROM user_preferences WHERE user_id = %s", (owner_uid,)).fetchone()[0] == 0
                        assert uconn.execute("SELECT count(*) FROM otp_challenges WHERE email = %s", (OWNER_EMAIL,)).fetchone()[0] == 0
                        assert uconn.execute("SELECT count(*) FROM otp_rate_limits WHERE email = %s", (OWNER_EMAIL,)).fetchone()[0] == 0
                        assert uconn.execute("SELECT count(*) FROM assisted_entry_requests WHERE claimed_by_user_id = %s", (owner_uid,)).fetchone()[0] == 0

                        # Also verify wb_app_user can insert into orders (16th sequence orders_rowid_seq) cleanly under its own RLS scope,
                        # and CANNOT insert into orders with owner_uid (WITH CHECK violation)!
                        uconn.execute(
                            """
                            INSERT INTO orders (id, account_id, status, action, symbol, trade_date_ny, created_at_utc, updated_at_utc)
                            VALUES ('ORD_AUDIT_1', 'ACC_LIVE', 'PREVIEW', 'OPEN', 'XSP', '2026-12-23', '2026-12-23T15:00:00Z', '2026-12-23T15:00:00Z')
                            """
                        )
                        uconn.execute("SAVEPOINT sp_rls_ins")
                        try:
                            uconn.execute(
                                """
                                INSERT INTO orders (owner_user_id, id, account_id, status, action, symbol, trade_date_ny, created_at_utc, updated_at_utc)
                                VALUES (%s, 'ORD_FORGED_1', 'ACC_LIVE', 'PREVIEW', 'OPEN', 'XSP', '2026-12-23', '2026-12-23T15:00:00Z', '2026-12-23T15:00:00Z')
                                """,
                                (owner_uid,),
                            )
                            raise AssertionError("Cross-owner INSERT into orders unexpectedly succeeded!")
                        except psycopg.errors.InsufficientPrivilege:
                            uconn.execute("ROLLBACK TO SAVEPOINT sp_rls_ins")
                        uconn.commit()

                    # Verify ALL 16 sequences in wb have been exercised (last_value >= 1)!
                    with psycopg.connect(admin_dsn, autocommit=True) as aconn:
                        seq_rows = aconn.execute(
                            "SELECT sequencename, last_value FROM pg_sequences WHERE schemaname = 'wb' ORDER BY sequencename"
                        ).fetchall()
                        assert len(seq_rows) == 16
                        unexercised = [name for name, val in seq_rows if val is None or val < 1]
                        assert not unexercised, f"Unexercised sequences: {unexercised}"
                    ok("AUDIT-08", "24/24 tables Forced RLS zero-leakage (SELECT + WITH CHECK INSERT) & 16/16 sequences exercised (last_value >= 1) PASS")

                await asyncio.to_thread(run_rls_and_seq_audit)

                # ---- AUDIT-09: Simulated V2.3.4 JSON -> V2.4.0 PostgreSQL Upgrade Parity Audit ----
                def run_v234_upgrade_parity() -> None:
                    v234_snap, gt = build_simulated_v234_snapshot()
                    upg_uid, upg_csrf = api_login(upgrade_c, UPGRADE_EMAIL, "Upgrade Audit Mac", auth_cloud)
                    uh = {"X-CSRF-Token": upg_csrf, "Origin": base_url}

                    r_mp = upgrade_c.post("/api/migration/preview", headers=uh, json={
                        "snapshot_payload": v234_snap, "target_account_id": "ACC_LIVE",
                    })
                    assert r_mp.status_code == 200, f"V2.3.4 migration preview failed: {r_mp.status_code} {r_mp.text}"
                    mp = r_mp.json()
                    assert mp["counts"]["CONFLICT"] == 0 and mp["counts"]["MISSING"] == 0, mp
                    assert mp["counts"]["NEW"] == 2, mp

                    r_mm = upgrade_c.post("/api/migration/merge", headers=uh, json={
                        "snapshot_payload": v234_snap, "target_account_id": "ACC_LIVE",
                    })
                    assert r_mm.status_code == 200, f"V2.3.4 migration merge failed: {r_mm.status_code} {r_mm.text}"
                    mm = r_mm.json()
                    assert mm["merged_count"] == 2 and mm["skipped_count"] == 0, mm

                    # Verify exact penny-for-penny parity in V2.4.0 PostgreSQL!
                    dash = upgrade_c.get("/api/dashboard?account_id=ACC_LIVE").json()
                    exp = upgrade_c.get("/api/export/json").json()
                    live_trades = [t for t in exp["tables"]["trades"] if t["account_id"] == "ACC_LIVE" and t["status"] != "VOID"]
                    live_execs = [e for e in exp["tables"]["executions"] if e["account_id"] == "ACC_LIVE" and not e["is_void"]]
                    live_lots = [l for l in exp["tables"]["position_lots"] if l["account_id"] == "ACC_LIVE" and l["status"] == "OPEN"]
                    live_matches = [m for m in exp["tables"]["lot_matches"] if m["account_id"] == "ACC_LIVE"]
                    live_reviews = [r for r in exp["tables"]["reviews"] if r["trade_id"] in {gt["xsp_trade_id"], gt["spy_trade_id"]}]

                    pg_xsp_rem = sum((Decimal(l["remaining_qty"]) for l in live_lots if l["trade_id"] == gt["xsp_trade_id"]), Decimal("0"))
                    pg_spy_rem = sum((Decimal(l["remaining_qty"]) for l in live_lots if l["trade_id"] == gt["spy_trade_id"]), Decimal("0"))
                    pg_book_cash = dash["book_cash"]["base_currency_book_cash"]
                    pg_trade_cf = sum((Decimal(e["net_cashflow"]) for e in live_execs), Decimal("0.00"))
                    pg_fees = sum((Decimal(e["total_fees"]) for e in live_execs), Decimal("0.00"))
                    pg_realized_gross = sum((Decimal(m["realized_gross_pnl"]) for m in live_matches), Decimal("0.00"))
                    pg_realized_net = sum((Decimal(m["realized_net_pnl"]) for m in live_matches), Decimal("0.00"))
                    pg_open_res = sum((Decimal(p["open_reserve"]) for p in dash["pools"]), Decimal("0.00"))

                    assert len(live_trades) == gt["trade_count"], f"trade_count mismatch: {len(live_trades)} vs {gt['trade_count']}"
                    assert str(pg_xsp_rem) == gt["xsp_remaining_sets"], f"XSP rem mismatch: {pg_xsp_rem} vs {gt['xsp_remaining_sets']}"
                    assert str(pg_spy_rem) == gt["spy_remaining_sets"], f"SPY rem mismatch: {pg_spy_rem} vs {gt['spy_remaining_sets']}"
                    assert pg_book_cash == gt["book_cash"], f"book_cash mismatch: {pg_book_cash} vs {gt['book_cash']}"
                    assert f"{pg_trade_cf:.2f}" == gt["net_trade_cashflow"], f"cashflow mismatch: {pg_trade_cf} vs {gt['net_trade_cashflow']}"
                    assert f"{pg_fees:.2f}" == gt["total_fees"], f"fees mismatch: {pg_fees} vs {gt['total_fees']}"
                    assert f"{pg_realized_gross:.2f}" == gt["realized_gross_pnl"], f"gross PnL mismatch: {pg_realized_gross} vs {gt['realized_gross_pnl']}"
                    assert f"{pg_realized_net:.2f}" == gt["realized_net_pnl"], f"net PnL mismatch: {pg_realized_net} vs {gt['realized_net_pnl']}"
                    assert f"{pg_open_res:.2f}" == gt["total_open_reserve"], f"open_reserve mismatch: {pg_open_res} vs {gt['total_open_reserve']}"
                    assert any(r["id"] == gt["review_id"] for r in live_reviews), "V2.3.4 review not migrated!"

                    # Re-merging exact same V2.3.4 JSON MUST add 0 duplicates!
                    r_mm2 = upgrade_c.post("/api/migration/merge", headers=uh, json={
                        "snapshot_payload": v234_snap, "target_account_id": "ACC_LIVE",
                    })
                    assert r_mm2.status_code == 200 and r_mm2.json()["merged_count"] == 0, f"re-merge duplicated rows: {r_mm2.text}"
                    dash2 = upgrade_c.get("/api/dashboard?account_id=ACC_LIVE").json()
                    assert dash2["book_cash"]["base_currency_book_cash"] == gt["book_cash"]

                    # Also simulate a NEW trade added in V2.4.0 after upgrade, then verify read-only rollback recovery export!
                    r_new_v24 = upgrade_c.post("/api/trades", headers=uh, json={
                        "account_id": "ACC_LIVE", "pool_id": gt["pool_id"], "symbol": "QQQ",
                        "legs": [
                            {"asset_class": "OPTION", "symbol": "QQQ", "expiry": "2027-02-05", "right": "PUT", "strike": "500", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
                            {"asset_class": "OPTION", "symbol": "QQQ", "expiry": "2027-02-05", "right": "PUT", "strike": "495", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
                        ],
                        "net_type": "CREDIT", "price": "1.10", "sets": "1", "multiplier": "100", "total_fees": "1.30",
                        "executed_at": "2026-12-26T10:30:00-05:00", "intended_strategy": "S04",
                        "broker": "IBKR", "broker_execution_id": "V24_POST_UPGRADE_QQQ_01",
                    })
                    assert r_new_v24.status_code == 200, f"new V2.4 trade failed: {r_new_v24.text}"
                    expected_cash_with_new = str((Decimal(gt["book_cash"]) + Decimal("108.70")).quantize(Decimal("0.01")))

                    # Simulate program rollback recovery: export read-only directly from PostgreSQL wb_app_user & restore into fresh V2.3.4 SQLite!
                    from scripts.export_pg_owner_backup import export_owner_snapshot_from_pg
                    from backend.db import SCHEMA_SQL
                    from backend.importer import restore_versioned_json
                    from backend.capital import get_account_capital_overview

                    rec_snap = export_owner_snapshot_from_pg(UPGRADE_EMAIL, compat_v234=True)
                    assert rec_snap["schema_version"] == "2.3.4"
                    v234_rollback_db = sqlite3.connect(":memory:")
                    v234_rollback_db.row_factory = sqlite3.Row
                    v234_rollback_db.executescript(SCHEMA_SQL)
                    try:
                        restore_versioned_json(v234_rollback_db, rec_snap)
                        rb_ov = get_account_capital_overview(v234_rollback_db, "ACC_LIVE")
                        assert rb_ov["book_cash"]["base_currency_book_cash"] == expected_cash_with_new, (
                            f"Rollback recovery cash mismatch: {rb_ov['book_cash']} vs {expected_cash_with_new}"
                        )
                        rb_live_trades = v234_rollback_db.execute(
                            "SELECT symbol FROM trades WHERE account_id='ACC_LIVE' AND status!='VOID'"
                        ).fetchall()
                        assert {r["symbol"] for r in rb_live_trades} == {"XSP", "SPY", "QQQ"}, rb_live_trades
                    finally:
                        v234_rollback_db.close()

                    ok(
                        "AUDIT-09",
                        f"V2.3.4 -> V2.4.0 PostgreSQL 100% penny parity PASS + Post-Rollback Zero-Data-Loss Recovery PASS: "
                        f"trades=2(+1 new QQQ recovered), XSP_rem={pg_xsp_rem}, SPY_rem={pg_spy_rem}, "
                        f"cash=${pg_book_cash}->${expected_cash_with_new}, trade_cf=${pg_trade_cf:.2f}, "
                        f"realized_net=${pg_realized_net:.2f}, fees=${pg_fees:.2f}, open_reserve=${pg_open_res:.2f}, re-merge dupes=0",
                    )

                await asyncio.to_thread(run_v234_upgrade_parity)

            # ---- AUDIT-10: Production Email OTP Config & Render HTTPS Proxy Guard ----
            saved_env = dict(os.environ)
            try:
                os.environ["RENDER"] = "true"
                os.environ["WORKBENCH_ENV"] = "production"
                os.environ["WORKBENCH_AUTH_PROVIDER"] = "supabase"
                os.environ["WORKBENCH_AUTH_METHOD"] = "otp"
                os.environ["SUPABASE_URL"] = "https://abcdefghijklmno.supabase.co"
                os.environ["SUPABASE_ANON_KEY"] = "sb_publishable_test_key"
                os.environ["DATABASE_URL"] = "postgresql://wb_app_user:pw@aws-0-us-west-1.pooler.supabase.com:5432/postgres?sslmode=verify-full&sslrootcert=/etc/secrets/prod-ca-2021.crt"
                os.environ.pop("WORKBENCH_TEST_OTP_SINK", None)
                os.environ.pop("WORKBENCH_FIXED_OTP", None)
                pg_adapter.check_config()  # Must succeed

                # Must reject non-verify-full SSL in prod
                os.environ["DATABASE_URL"] = "postgresql://wb_app_user:pw@aws-0-us-west-1.pooler.supabase.com:5432/postgres?sslmode=require"
                try:
                    pg_adapter.check_config()
                    raise AssertionError("check_config allowed sslmode=require in prod!")
                except pg_adapter.CloudStorageUnavailableError:
                    pass

                # Must reject magic_link in prod
                os.environ["DATABASE_URL"] = "postgresql://wb_app_user:pw@aws-0-us-west-1.pooler.supabase.com:5432/postgres?sslmode=verify-full"
                os.environ["WORKBENCH_AUTH_METHOD"] = "magic_link"
                try:
                    pg_adapter.check_config()
                    raise AssertionError("check_config allowed magic_link in prod!")
                except pg_adapter.CloudStorageUnavailableError:
                    pass

                # Must reject WORKBENCH_TEST_OTP_SINK in prod
                os.environ["WORKBENCH_AUTH_METHOD"] = "otp"
                os.environ["WORKBENCH_TEST_OTP_SINK"] = "1"
                try:
                    pg_adapter.check_config()
                    raise AssertionError("check_config allowed WORKBENCH_TEST_OTP_SINK in prod!")
                except pg_adapter.CloudStorageUnavailableError:
                    pass
                os.environ.pop("WORKBENCH_TEST_OTP_SINK", None)

                # Test Render HTTPS edge-proxy middleware (using real app_dsn + RENDER=true with mocked verify-full check)
                # Switch back to local app_dsn + RENDER=true only for scheme check via TestClient-like direct call:
                os.environ.clear()
                os.environ.update(saved_env)
                os.environ["RENDER"] = "true"
                # Temporarily validate middleware scheme behavior with patched check_config
                orig_cc = pg_adapter.check_config
                pg_adapter.check_config = lambda: None
                try:
                    def check_render_proxy() -> None:
                        with httpx.Client(base_url=base_url, timeout=10.0) as rc:
                            # Internal Render health probe over HTTP (no X-Forwarded-Proto) MUST pass (200)
                            rh = rc.get("/api/health")
                            assert rh.status_code == 200, f"Render /api/health failed: {rh.status_code} {rh.text}"
                            # Non-health API over plain HTTP without X-Forwarded-Proto MUST be rejected (403)
                            r_http = rc.get("/api/auth/status")
                            assert r_http.status_code == 403, f"Plain HTTP API must 403 in prod, got {r_http.status_code}"
                            # Non-health API via Render HTTPS edge (X-Forwarded-Proto: https) MUST pass (200)
                            r_https = rc.get("/api/auth/status", headers={"X-Forwarded-Proto": "https"})
                            assert r_https.status_code == 200, f"Render X-Forwarded-Proto:https failed: {r_https.status_code} {r_https.text}"
                    await asyncio.to_thread(check_render_proxy)
                finally:
                    pg_adapter.check_config = orig_cc
            finally:
                os.environ.clear()
                os.environ.update(saved_env)
            ok("AUDIT-10", "Production Supabase Email OTP config guards & Render HTTPS X-Forwarded-Proto + /api/health probe PASS")

        finally:
            server.should_exit = True
            await srv_task

        print(f"\n=== FINAL PRE-RELEASE PG AUDIT SUMMARY: {len(passed)}/{len(passed)} PASS ===", flush=True)
        return 0
    finally:
        if pg_stop:
            pg_stop()
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_audit()))
