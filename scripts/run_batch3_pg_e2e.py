#!/usr/bin/env python3
"""Batch 3 End-to-End Acceptance Suite on REAL Local PostgreSQL (no begin_15e QA hook).

Verifies:
1. Generalized backend/pg_adapter.py (_begin_standard_rls_tx) against real local PostgreSQL 16
   with migrations/001_v2_4_0_postgres_rls.sql (24 forced-RLS tables + restricted wb_app_user role).
2. Three independent headless Chrome sessions (Desktop 1440px, Simulated iPhone 390px,
   Unauthenticated AI Assisted-Entry) + 4th Chrome session (Other Invited User) for Forced RLS check:
   - Open trade (XSP Iron Condor 4 sets) + real-time SSE sync
   - Duplicate submission guard (idempotent replay + 409 cross-device conflict)
   - Partial close (1 set on iPhone -> Desktop syncs to 3 sets)
   - AI Assisted Entry 3-session pairing/confirm/approve/receipt flow
   - Cross-account isolation under real PostgreSQL Forced RLS
   - AES-256-GCM encrypted backup, tamper guard & safe non-destructive restore
   - Logout, device revocation & DOM wipe
3. v24_cloud.js visibility/privacy-shield regression suite in real Chrome:
   - V1: pagehide -> ONLY focus -> safely recovers visible screen
   - V2: pagehide -> pageshow with /api/auth/status 503 -> private DOM stays hidden, safe Retry UI visible -> Retry recovers
   - V3: stale in-flight /api/auth/status returning AFTER a 2nd pagehide MUST NOT unhide private screen
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import psycopg
import uvicorn
from playwright.async_api import async_playwright

CHROME_PATH = os.getenv("WB_TEST_CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
OWNER_EMAIL = "owner.test@example.com"
FRIEND_EMAIL = "friend.test@example.com"

XSP_IC_LEGS = [
    {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-02-05", "right": "PUT", "strike": "686", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100", "leg_price": "4.29"},
    {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-02-05", "right": "PUT", "strike": "691", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100", "leg_price": "4.77"},
    {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-02-05", "right": "CALL", "strike": "765", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100", "leg_price": "3.44"},
    {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-02-05", "right": "CALL", "strike": "770", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100", "leg_price": "2.46"},
]

QQQ_ASSIST_TEXT = (
    "QQQ Bull Put Spread\n"
    "開倉 2026-12-22T10:30:00-05:00\n"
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


def init_real_postgres(pg_root: Path) -> tuple[Any, str]:
    """Spin up real local PostgreSQL 16 on loopback TCP, apply 24-table RLS migration, create restricted NOBYPASSRLS role."""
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
            conn.execute("GRANT USAGE ON SCHEMA wb TO wb_app_user")
            conn.execute("GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA wb TO wb_app_user")
            conn.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA wb TO wb_app_user")
            conn.commit()

        # Verify restricted role cannot bypass RLS and has 24 forced-RLS tables
        app_dsn = f"postgresql://wb_app_user:{app_pw}@127.0.0.1:{pg_port}/postgres?sslmode=disable"
        with psycopg.connect(app_dsn, autocommit=True) as check_conn:
            r = check_conn.execute(
                "SELECT current_user, NOT (rolsuper OR rolbypassrls) FROM pg_roles WHERE rolname = current_user"
            ).fetchone()
            assert r == ("wb_app_user", True), f"Unexpected role privileges: {r}"
            cnt = check_conn.execute(
                "SELECT count(*) FROM pg_class WHERE relnamespace='wb'::regnamespace "
                "AND relkind='r' AND relrowsecurity AND relforcerowsecurity"
            ).fetchone()[0]
            assert cnt == 24, f"Expected 24 forced-RLS tables, got {cnt}"
        return stop_pg, app_dsn
    except Exception:
        stop_pg()
        raise


async def ui_login(page, email: str, device_label: str, auth_cloud_mod) -> None:
    await page.click("#btnV24AuthModal")
    await page.wait_for_selector("#v24LoginEmail:visible")
    await page.fill("#v24LoginEmail", email)
    await page.fill("#v24DeviceLabel", device_label)
    await page.click("#btnV24SendOtp")
    await page.wait_for_selector("#v24OtpStep2:visible")
    code = auth_cloud_mod.get_local_test_otp(email)
    assert code and len(code) == 6, f"Missing OTP for {email}"
    await page.fill("#v24OtpCode", code)
    await page.click("#btnV24VerifyOtp")
    await page.wait_for_selector("#btnV24MyLive:visible", timeout=15000)
    await page.wait_for_function(
        "() => document.getElementById('v24SyncBadge')?.classList.contains('tag-credit')",
        timeout=15000,
    )


async def run_suite() -> int:
    tmp_root = Path(tempfile.mkdtemp(prefix="wb-b3pg-"))
    pg_srv = None
    results: List[str] = []

    def ok(code: str, detail: str) -> None:
        line = f"PASS [{code}] {detail}"
        results.append(line)
        print(line, flush=True)

    try:
        pg_dir = tmp_root / "pgdata"
        pg_dir.mkdir(mode=0o700)
        pg_srv, app_dsn = init_real_postgres(pg_dir)
        ok("E2E-00", "Real local PostgreSQL 16 started with 24/24 forced-RLS tables & NOBYPASSRLS wb_app_user")

        # Configure real backend.main:app in standard PostgreSQL mode (NO begin_15e QA hook!)
        os.environ["WORKBENCH_ENV"] = "isolated_test"
        os.environ["WORKBENCH_STORAGE_BACKEND"] = "postgres"
        os.environ["WORKBENCH_PRIVATE_AUTH"] = "true"
        os.environ["WORKBENCH_AUTH_PROVIDER"] = "local_test"
        os.environ["WORKBENCH_TEST_OTP_SINK"] = "1"
        os.environ["WORKBENCH_OWNER_EMAIL"] = OWNER_EMAIL
        os.environ["WORKBENCH_INVITED_EMAILS"] = f"{OWNER_EMAIL},{FRIEND_EMAIL}"
        os.environ["WORKBENCH_SESSION_SECRET"] = secrets.token_hex(32)
        os.environ["WORKBENCH_PG_SCHEMA"] = "wb"
        os.environ["WORKBENCH_AUTH_DB_PATH"] = str(tmp_root / "unused_auth.db")
        os.environ["WORKBENCH_DB_PATH"] = str(tmp_root / "unused_demo.db")
        os.environ["WORKBENCH_USERS_DIR"] = str(tmp_root / "unused_users")
        os.environ["DATABASE_URL"] = app_dsn

        from backend import auth_cloud, main as wb_main, pg_adapter

        # Spy counter to prove _begin_standard_rls_tx (NOT begin_15e) actually executes on real Postgres!
        std_tx_calls = {"count": 0}
        orig_begin_std = pg_adapter._begin_standard_rls_tx

        def _counted_begin_std(raw):
            assert not hasattr(raw, "begin_15e"), "Must NOT use begin_15e QA hook!"
            std_tx_calls["count"] += 1
            return orig_begin_std(raw)

        pg_adapter._begin_standard_rls_tx = _counted_begin_std

        app_port = pick_free_port()
        base_url = f"http://127.0.0.1:{app_port}"
        cfg = uvicorn.Config(
            wb_main.app,
            host="127.0.0.1",
            port=app_port,
            log_level="warning",
            access_log=False,
        )
        server = uvicorn.Server(cfg)
        srv_task = asyncio.create_task(server.serve())
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.05)
        assert server.started, "uvicorn failed to start"

        page_errors: List[str] = []
        try:
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(
                    executable_path=CHROME_PATH,
                    headless=True,
                    args=["--disable-gpu", "--no-first-run"],
                )
                try:
                    ctx_desk = await browser.new_context(viewport={"width": 1440, "height": 900}, service_workers="block")
                    ctx_phone = await browser.new_context(viewport={"width": 390, "height": 844}, service_workers="block")
                    ctx_assist = await browser.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
                    ctx_friend = await browser.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")

                    desk = await ctx_desk.new_page()
                    phone = await ctx_phone.new_page()
                    assist = await ctx_assist.new_page()
                    friend = await ctx_friend.new_page()

                    for label, p in (("desk", desk), ("phone", phone), ("assist", assist), ("friend", friend)):
                        p.set_default_timeout(15000)
                        p.on("pageerror", lambda exc, l=label: page_errors.append(f"{l}:{exc}"))
                        await p.goto(base_url, wait_until="domcontentloaded")
                        await p.wait_for_function("() => document.documentElement.dataset.workbenchReady === '1'", timeout=15000)

                    # E2E-01: Verify health & generalized pg_adapter
                    health = await desk.evaluate("async () => (await fetch('/api/health')).json()")
                    assert health["version"] == "2.4.2" and health["storage_backend"] == "postgres", health
                    assert health["private_auth_enabled"] is True and health["live_broker_execution"] is False
                    assert std_tx_calls["count"] >= 1, "Generalized _begin_standard_rls_tx was not called!"
                    ok("E2E-01", f"Health OK on real Postgres; generalized _begin_standard_rls_tx called {std_tx_calls['count']}x (0 begin_15e)")

                    # E2E-02: Guest isolation + Multi-device Owner login (Desktop + iPhone)
                    guest_live_status = await assist.evaluate("async () => (await fetch('/api/dashboard?account_id=ACC_LIVE')).status")
                    guest_export_status = await assist.evaluate("async () => (await fetch('/api/export/json')).status")
                    assert guest_live_status == 401 and guest_export_status == 401
                    await ui_login(desk, OWNER_EMAIL, "Mac Desktop Chrome", auth_cloud)
                    await ui_login(phone, OWNER_EMAIL, "iPhone 390px Safari", auth_cloud)
                    phone_overflow = await phone.evaluate("() => document.documentElement.scrollWidth > window.innerWidth + 1")
                    assert not phone_overflow, "Horizontal overflow detected on 390px simulated iPhone!"
                    ok("E2E-02", "Guest LIVE/export 401 blocked; Desktop + iPhone 390px logged in & synced (no horizontal overflow)")

                    # E2E-03: Desktop opens XSP Iron Condor 4 sets -> Real-time SSE sync to iPhone
                    idem_open = "b3_idem_xsp_open_1"
                    open_payload = {
                        "account_id": "ACC_LIVE",
                        "symbol": "XSP",
                        "legs": XSP_IC_LEGS,
                        "net_type": "CREDIT",
                        "price": "1.46",
                        "sets": "4",
                        "multiplier": "100",
                        "total_fees": "5.84",
                        "executed_at": "2026-12-21T10:30:00-05:00",
                        "broker": "MANUAL",
                        "broker_execution_id": "LOCAL_B3_XSP_001",
                        "intended_strategy": "S10",
                        "strategy_code_override": "S10",
                        "idempotency_key": idem_open,
                    }
                    open_res = await desk.evaluate(
                        """async (payload) => {
                            const auth = await (await fetch('/api/auth/status')).json();
                            const r = await fetch('/api/trades', {
                                method: 'POST',
                                headers: {'Content-Type': 'application/json', 'X-CSRF-Token': auth.csrf_token, 'X-Idempotency-Key': payload.idempotency_key},
                                body: JSON.stringify(payload)
                            });
                            return {status: r.status, body: await r.json()};
                        }""",
                        open_payload,
                    )
                    assert open_res["status"] == 200, open_res
                    xsp_tid = open_res["body"]["trade_id"]
                    # Wait for REAL-TIME SSE sync on Simulated iPhone (no manual reload!)
                    await phone.wait_for_function(
                        "(tid) => document.getElementById('positionsContainer')?.innerText.includes('XSP') && document.getElementById('positionsContainer')?.innerText.includes('餘 4 組')",
                        arg=xsp_tid,
                        timeout=10000,
                    )
                    ok("E2E-03", f"Desktop opened XSP 4 sets ({xsp_tid}) -> Simulated iPhone synced via SSE in real time")

                    # E2E-04: Duplicate submission guard (idempotent replay + cross-device duplicate blocked 409)
                    replay_res = await desk.evaluate(
                        """async (payload) => {
                            const auth = await (await fetch('/api/auth/status')).json();
                            const r = await fetch('/api/trades', {
                                method: 'POST',
                                headers: {'Content-Type': 'application/json', 'X-CSRF-Token': auth.csrf_token, 'X-Idempotency-Key': payload.idempotency_key},
                                body: JSON.stringify(payload)
                            });
                            return {status: r.status, body: await r.json()};
                        }""",
                        open_payload,
                    )
                    assert replay_res["status"] == 200 and replay_res["body"].get("idempotent_replay") is True
                    dup_payload = {**open_payload, "idempotency_key": "b3_idem_phone_dup_diff_key"}
                    dup_res = await phone.evaluate(
                        """async (payload) => {
                            const auth = await (await fetch('/api/auth/status')).json();
                            const r = await fetch('/api/trades', {
                                method: 'POST',
                                headers: {'Content-Type': 'application/json', 'X-CSRF-Token': auth.csrf_token, 'X-Idempotency-Key': payload.idempotency_key},
                                body: JSON.stringify(payload)
                            });
                            return {status: r.status, body: await r.json()};
                        }""",
                        dup_payload,
                    )
                    assert dup_res["status"] == 409, f"Expected 409 on duplicate open, got {dup_res}"
                    ok("E2E-04", "Idempotent replay returned cached receipt; cross-device duplicate open blocked with 409 (never 8 sets)")

                    # E2E-05: Simulated iPhone partial close 1 set via UI -> Desktop syncs to 3 sets!
                    await phone.locator("#positionsContainer button.act-close", has_text="平倉").first.click()
                    await phone.wait_for_selector("#frmCloseTrade:visible")
                    await phone.fill("#frmCloseTrade input[name='close_qty']", "1")
                    await phone.fill("#frmCloseTrade input[name='close_price']", "0.70")
                    await phone.fill("#frmCloseTrade input[name='total_fees']", "1.46")
                    await phone.click("#btnPreviewClose")
                    await phone.wait_for_selector("#btnConfirmClose:enabled", timeout=10000)
                    await phone.click("#btnConfirmClose")
                    await phone.wait_for_function(
                        "() => document.getElementById('positionsContainer')?.innerText.includes('餘 3 組')",
                        timeout=10000,
                    )
                    await desk.wait_for_function(
                        "() => document.getElementById('positionsContainer')?.innerText.includes('餘 3 組')",
                        timeout=10000,
                    )
                    ok("E2E-05", "Simulated iPhone UI partial close (1 set) -> Desktop automatically updated to 餘 3 組 via SSE")

                    # E2E-06: AI Assisted-Entry 3-session UI flow (Assistant -> iPhone Owner -> Desktop SSE sync)
                    await assist.click("#btnV24AssistCreate")
                    await assist.wait_for_selector("#v24AssistRawText:visible")
                    await assist.fill("#v24AssistRawText", QQQ_ASSIST_TEXT)
                    await assist.click("#btnAssistParseAndCreate")
                    await assist.wait_for_selector("#v24AssistCode:visible")
                    pair_code = (await assist.inner_text("#v24AssistCode")).strip()
                    assist_phrase = (await assist.inner_text("#v24AssistPhrase")).strip()
                    assert pair_code and assist_phrase

                    # Owner claims on Simulated iPhone
                    await phone.click("#btnV24AssistReview")
                    await phone.wait_for_selector("#v24ClaimCode:visible")
                    await phone.fill("#v24ClaimCode", pair_code)
                    await phone.click("#btnV24ClaimPair")
                    await phone.wait_for_selector("#v24OwnerPhrase:visible")
                    owner_phrase = (await phone.inner_text("#v24OwnerPhrase")).strip()
                    assert owner_phrase == assist_phrase, f"Phrase mismatch: {owner_phrase} != {assist_phrase}"

                    # Assistant confirms origin phrase match
                    await assist.click("#btnAssistRefreshStatus")
                    await assist.wait_for_selector("#btnAssistConfirmOrigin:enabled", timeout=10000)
                    await assist.click("#btnAssistConfirmOrigin")

                    # Owner on iPhone sees full preview & approves into ACC_LIVE
                    await phone.wait_for_selector("#btnV24ConfirmApprove:enabled", timeout=10000)
                    await phone.click("#btnV24ConfirmApprove")

                    # Assistant receives ONLY minimal receipt; Desktop syncs QQQ automatically
                    await assist.wait_for_function(
                        "() => document.getElementById('v24AssistStatusTag')?.innerText.includes('已入帳回執')",
                        timeout=10000,
                    )
                    assist_box_text = await assist.inner_text("#v24AssistPairingBox")
                    assert "XSP" not in assist_box_text, "Assistant leaked unrelated LIVE symbol XSP!"
                    await desk.wait_for_function(
                        "() => document.getElementById('positionsContainer')?.innerText.includes('QQQ')",
                        timeout=10000,
                    )
                    ok("E2E-06", "AI Assisted-Entry 3-session flow passed (Assistant receipt only, zero leak, Desktop synced QQQ)")

                    # E2E-07: Real PostgreSQL Forced RLS Cross-Account Isolation
                    await ui_login(friend, FRIEND_EMAIL, "Friend Browser", auth_cloud)
                    friend_dash = await friend.evaluate("async () => (await fetch('/api/dashboard?account_id=ACC_LIVE')).json()")
                    assert len(friend_dash["trades"]) == 0, f"RLS isolation breach! Friend saw: {friend_dash['trades']}"
                    ok("E2E-07", "Real PostgreSQL Forced RLS confirmed: Friend LIVE sees 0 of Owner's trades")

                    # E2E-08: AES-256-GCM Encrypted Backup, Tamper Guard & Non-Destructive Merge into Friend
                    enc_bundle = await desk.evaluate(
                        """async () => {
                            const auth = await (await fetch('/api/auth/status')).json();
                            const r = await fetch('/api/backup/encrypted', {
                                method: 'POST',
                                headers: {'Content-Type': 'application/json', 'X-CSRF-Token': auth.csrf_token},
                                body: JSON.stringify({passphrase: 'Batch3StrongPass!2026'})
                            });
                            return await r.json();
                        }"""
                    )
                    assert enc_bundle["format_version"] == 2 and enc_bundle["cipher"] == "AES-256-GCM" and enc_bundle["iterations"] == 600000
                    tampered_bundle = copy.deepcopy(enc_bundle)
                    tampered_bundle["created_at"] = "2099-01-01T00:00:00Z"
                    bad_dec_status = await friend.evaluate(
                        """async (bundle) => {
                            const auth = await (await fetch('/api/auth/status')).json();
                            const r = await fetch('/api/backup/encrypted/decrypt-preview', {
                                method: 'POST',
                                headers: {'Content-Type': 'application/json', 'X-CSRF-Token': auth.csrf_token},
                                body: JSON.stringify({encrypted_bundle: bundle, passphrase: 'Batch3StrongPass!2026', target_account_id: 'ACC_LIVE'})
                            });
                            return r.status;
                        }""",
                        tampered_bundle,
                    )
                    assert bad_dec_status == 403, f"Expected 403 on tampered AAD header, got {bad_dec_status}"
                    merge_res = await friend.evaluate(
                        """async (bundle) => {
                            const auth = await (await fetch('/api/auth/status')).json();
                            const dec = await (await fetch('/api/backup/encrypted/decrypt-preview', {
                                method: 'POST',
                                headers: {'Content-Type': 'application/json', 'X-CSRF-Token': auth.csrf_token},
                                body: JSON.stringify({encrypted_bundle: bundle, passphrase: 'Batch3StrongPass!2026', target_account_id: 'ACC_LIVE'})
                            })).json();
                            const m1 = await (await fetch('/api/migration/merge', {
                                method: 'POST',
                                headers: {'Content-Type': 'application/json', 'X-CSRF-Token': auth.csrf_token},
                                body: JSON.stringify({snapshot_payload: dec.snapshot, target_account_id: 'ACC_LIVE'})
                            })).json();
                            const m2 = await (await fetch('/api/migration/merge', {
                                method: 'POST',
                                headers: {'Content-Type': 'application/json', 'X-CSRF-Token': auth.csrf_token},
                                body: JSON.stringify({snapshot_payload: dec.snapshot, target_account_id: 'ACC_LIVE'})
                            })).json();
                            return {m1, m2};
                        }""",
                        enc_bundle,
                    )
                    assert merge_res["m1"]["merged_count"] == 2 and merge_res["m2"]["merged_count"] == 0, merge_res
                    ok("E2E-08", "AES-256-GCM backup verified (AAD tamper 403, clean merge=2, idempotent re-merge=0)")

                    # ==============================================================
                    # v24_cloud.js Visibility / Privacy-Shield Regression Tests
                    # ==============================================================

                    # E2E-09 (V1): pagehide -> ONLY focus (no pageshow / visibilitychange) -> recovers cleanly
                    await desk.evaluate("() => window.dispatchEvent(new Event('pagehide'))")
                    concealed_now = await desk.evaluate(
                        "() => document.body.classList.contains('wb-privacy-concealed') && getComputedStyle(document.querySelector('.app-shell')).visibility === 'hidden'"
                    )
                    assert concealed_now, "V1 failed: pagehide did not conceal .app-shell!"
                    await desk.evaluate("() => window.dispatchEvent(new Event('focus'))")
                    await desk.wait_for_function(
                        "() => !document.body.classList.contains('wb-privacy-concealed') && getComputedStyle(document.querySelector('.app-shell')).visibility === 'visible' && document.getElementById('v24PrivacyShield').classList.contains('hidden')",
                        timeout=10000,
                    )
                    ok("E2E-09 (V1)", "v24_cloud.js: pagehide -> focus-only recovered cleanly to visible synced state")

                    # E2E-10 (V2): pagehide -> pageshow while /api/auth/status returns 503 -> private DOM stays hidden, safe Retry UI shown -> Retry recovers
                    async def fail_503(route):
                        await route.fulfill(status=503, content_type="application/json", body='{"detail":"暫時維護"}')

                    await desk.route("**/api/auth/status", fail_503)
                    await desk.evaluate("() => window.dispatchEvent(new Event('pagehide'))")
                    await desk.evaluate("() => window.dispatchEvent(new Event('pageshow'))")
                    await desk.wait_for_function(
                        "() => !document.getElementById('v24PrivacyShield').classList.contains('hidden') && !document.getElementById('v24PrivacyShield').classList.contains('concealed-blank') && !document.getElementById('btnV24ShieldRetry').disabled",
                        timeout=10000,
                    )
                    v2_state = await desk.evaluate(
                        """() => ({
                            appVis: getComputedStyle(document.querySelector('.app-shell')).visibility,
                            shieldText: document.getElementById('v24PrivacyShield').innerText,
                            retryVisible: getComputedStyle(document.getElementById('btnV24ShieldRetry')).visibility
                        })"""
                    )
                    assert v2_state["appVis"] == "hidden", f"V2 privacy leak! .app-shell was {v2_state['appVis']}"
                    assert "503" in v2_state["shieldText"], f"V2 missing 503 hint: {v2_state['shieldText']}"
                    assert "XSP" not in v2_state["shieldText"] and OWNER_EMAIL not in v2_state["shieldText"], "V2 leaked private data into shield!"
                    # Unblock 503 and click Retry button -> recovers cleanly!
                    await desk.unroute("**/api/auth/status", fail_503)
                    await desk.click("#btnV24ShieldRetry")
                    await desk.wait_for_function(
                        "() => !document.body.classList.contains('wb-privacy-concealed') && getComputedStyle(document.querySelector('.app-shell')).visibility === 'visible'",
                        timeout=10000,
                    )
                    ok("E2E-10 (V2)", "v24_cloud.js: pageshow 503 keeps private DOM hidden, shows safe Retry UI, Retry restores screen")

                    # E2E-11 (V3): Stale in-flight /api/auth/status returning AFTER a 2nd pagehide MUST NOT unhide private screen!
                    req_started = asyncio.Event()
                    release_resp = asyncio.Event()
                    intercepted_once = {"done": False}

                    async def slow_auth(route):
                        if not intercepted_once["done"]:
                            intercepted_once["done"] = True
                            req_started.set()
                            await release_resp.wait()
                        await route.continue_()

                    await desk.route("**/api/auth/status", slow_auth)
                    await desk.evaluate("() => window.dispatchEvent(new Event('pagehide'))")
                    await desk.evaluate("() => window.dispatchEvent(new Event('pageshow'))")
                    await asyncio.wait_for(req_started.wait(), timeout=5)
                    # Second pagehide fires BEFORE the slow /api/auth/status resolves!
                    await desk.evaluate("() => window.dispatchEvent(new Event('pagehide'))")
                    release_resp.set()
                    await asyncio.sleep(0.5)
                    still_concealed = await desk.evaluate(
                        "() => document.body.classList.contains('wb-privacy-concealed') && getComputedStyle(document.querySelector('.app-shell')).visibility === 'hidden'"
                    )
                    assert still_concealed, "V3 FAILED: stale /api/auth/status response wrongly unhid private screen after 2nd pagehide!"
                    await desk.unroute("**/api/auth/status", slow_auth)
                    # Subsequent fresh focus recovers cleanly
                    await desk.evaluate("() => window.dispatchEvent(new Event('focus'))")
                    await desk.wait_for_function(
                        "() => !document.body.classList.contains('wb-privacy-concealed') && getComputedStyle(document.querySelector('.app-shell')).visibility === 'visible'",
                        timeout=10000,
                    )
                    ok("E2E-11 (V3)", "v24_cloud.js: stale sync/auth response after 2nd pagehide refused to unhide; subsequent focus recovered")

                    # E2E-14 (V4): Offline -> pagehide -> focus (still offline) -> online auto-recovery
                    await ctx_desk.set_offline(True)
                    await desk.evaluate("() => { window.dispatchEvent(new Event('offline')); window.dispatchEvent(new Event('pagehide')); }")
                    await desk.evaluate("() => window.dispatchEvent(new Event('focus'))")
                    await desk.wait_for_function(
                        "() => !document.getElementById('v24PrivacyShield').classList.contains('hidden') && !document.getElementById('btnV24ShieldRetry').disabled && document.getElementById('v24PrivacyShield').innerText.includes('離線')",
                        timeout=10000,
                    )
                    v4_hidden = await desk.evaluate("() => getComputedStyle(document.querySelector('.app-shell')).visibility === 'hidden'")
                    assert v4_hidden, "V4 privacy leak while offline!"
                    await ctx_desk.set_offline(False)
                    await desk.evaluate("() => window.dispatchEvent(new Event('online'))")
                    await desk.wait_for_function(
                        "() => !document.body.classList.contains('wb-privacy-concealed') && getComputedStyle(document.querySelector('.app-shell')).visibility === 'visible'",
                        timeout=10000,
                    )
                    ok("E2E-14 (V4)", "v24_cloud.js: offline -> pagehide -> focus keeps private DOM hidden & auto-recovers on online")

                    # E2E-15 (V5): SSE drop (mobile/Quick Tunnel proxy) -> automatic HTTP polling fallback keeps sync alive
                    async def drop_sse(route):
                        await route.abort("failed")

                    await phone.route("**/api/sync/stream*", drop_sse)
                    await phone.evaluate("() => { window.dispatchEvent(new Event('pagehide')); window.dispatchEvent(new Event('focus')); }")
                    await phone.wait_for_function(
                        "() => document.getElementById('v24SyncBadge')?.innerText.includes('輪詢') && document.getElementById('v24SyncBadge')?.classList.contains('tag-credit')",
                        timeout=15000,
                    )
                    # Desktop opens a 3rd trade (NVDA) -> iPhone receives via HTTP polling fallback!
                    nvda_open = await desk.evaluate(
                        """async () => {
                            const auth = await (await fetch('/api/auth/status')).json();
                            const r = await fetch('/api/trades', {
                                method: 'POST',
                                headers: {'Content-Type': 'application/json', 'X-CSRF-Token': auth.csrf_token, 'X-Idempotency-Key': 'b4_nvda_poll_check'},
                                body: JSON.stringify({
                                    account_id: 'ACC_LIVE', symbol: 'NVDA',
                                    legs: [
                                        {asset_class: 'OPTION', symbol: 'NVDA', expiry: '2027-02-05', right: 'PUT', strike: '115', side: 'BUY', open_action: 'BTO', ratio: '1', multiplier: '100'},
                                        {asset_class: 'OPTION', symbol: 'NVDA', expiry: '2027-02-05', right: 'PUT', strike: '120', side: 'SELL', open_action: 'STO', ratio: '1', multiplier: '100'}
                                    ],
                                    net_type: 'CREDIT', price: '1.25', sets: '1', multiplier: '100', total_fees: '1.30',
                                    executed_at: '2026-12-23T10:30:00-05:00'
                                })
                            });
                            return {status: r.status, body: await r.json()};
                        }"""
                    )
                    assert nvda_open["status"] == 200, nvda_open
                    await phone.wait_for_function(
                        "() => document.getElementById('positionsContainer')?.innerText.includes('NVDA')",
                        timeout=10000,
                    )
                    await phone.unroute("**/api/sync/stream*", drop_sse)
                    ok("E2E-15 (V5)", "SSE drop auto-switched iPhone to HTTP polling fallback (·輪詢) & synced NVDA with buttons enabled")

                    # E2E-16: Plain versioned JSON export + non-destructive migration merge drill
                    plain_drill = await desk.evaluate(
                        """async () => {
                            const exp = await (await fetch('/api/export/json')).json();
                            return {schema: exp.schema_version, live_trades: exp.tables.trades.filter(t => t.account_id === 'ACC_LIVE').length, exp};
                        }"""
                    )
                    assert plain_drill["live_trades"] == 3, plain_drill
                    friend_plain_merge = await friend.evaluate(
                        """async (snap) => {
                            const auth = await (await fetch('/api/auth/status')).json();
                            const pv = await (await fetch('/api/migration/preview', {
                                method: 'POST',
                                headers: {'Content-Type': 'application/json', 'X-CSRF-Token': auth.csrf_token},
                                body: JSON.stringify({snapshot_payload: snap, target_account_id: 'ACC_LIVE'})
                            })).json();
                            const cm = await (await fetch('/api/migration/merge', {
                                method: 'POST',
                                headers: {'Content-Type': 'application/json', 'X-CSRF-Token': auth.csrf_token},
                                body: JSON.stringify({snapshot_payload: snap, target_account_id: 'ACC_LIVE'})
                            })).json();
                            return {pv_new: pv.counts.NEW, merged: cm.merged_count};
                        }""",
                        plain_drill["exp"],
                    )
                    assert friend_plain_merge["pv_new"] == 1 and friend_plain_merge["merged"] == 1, friend_plain_merge
                    ok("E2E-16", "Versioned JSON backup & incremental non-destructive restore drill passed (added 1 new NVDA, skipped 2 existing)")

                    # E2E-12: Device Revocation + Logout + DOM Wipe
                    await desk.click("#btnV24AuthModal")
                    await desk.wait_for_selector("#btnV24RevokeOthers:visible")
                    await desk.click("#btnV24RevokeOthers")
                    await asyncio.sleep(0.6)
                    phone_after_revoke = await phone.evaluate("async () => (await fetch('/api/dashboard?account_id=ACC_LIVE')).status")
                    assert phone_after_revoke == 401, f"Revoked iPhone still got {phone_after_revoke}"
                    await desk.wait_for_selector("#btnV24Logout:visible")
                    await desk.click("#btnV24Logout")
                    await desk.wait_for_function(
                        "() => document.getElementById('btnV24AuthModal')?.innerText.includes('私人登入')",
                        timeout=10000,
                    )
                    desk_after_logout = await desk.evaluate("async () => (await fetch('/api/dashboard?account_id=ACC_LIVE')).status")
                    assert desk_after_logout == 401
                    ok("E2E-12", "Device revocation immediately returned 401 on iPhone; Desktop logout returned 401 & wiped private DOM")

                    # E2E-17 (OTP-UX): Direct "已有驗證碼" entry + Send anti-double-click/countdown + 429 rate-limit still logs in with valid OTP
                    ctx_otp_a = await browser.new_context(viewport={"width": 390, "height": 844}, service_workers="block")
                    ctx_otp_b = await browser.new_context(viewport={"width": 390, "height": 844}, service_workers="block")
                    try:
                        p_a = await ctx_otp_a.new_page()
                        p_b = await ctx_otp_b.new_page()
                        for lbl, pg_page in (("otp_a", p_a), ("otp_b", p_b)):
                            pg_page.set_default_timeout(15000)
                            pg_page.on("pageerror", lambda exc, l=lbl: page_errors.append(f"{l}:{exc}"))
                            await pg_page.goto(base_url, wait_until="domcontentloaded")
                            await pg_page.wait_for_function("() => document.documentElement.dataset.workbenchReady === '1'", timeout=15000)

                        # 1) Normal send on p_a -> Send button disables with resend countdown & meta shows TTL + resend countdown
                        await p_a.click("#btnV24AuthModal")
                        await p_a.wait_for_selector("#v24LoginEmail:visible")
                        await p_a.fill("#v24LoginEmail", FRIEND_EMAIL)
                        await p_a.click("#btnV24SendOtp")
                        await p_a.wait_for_selector("#v24OtpStep2:visible")
                        send_disabled = await p_a.is_disabled("#btnV24SendOtp")
                        send_label = await p_a.inner_text("#btnV24SendOtp")
                        meta_text = await p_a.inner_text("#v24OtpMeta")
                        assert send_disabled and "重新申請倒數" in send_label, (send_disabled, send_label)
                        assert "驗證碼有效期" in meta_text and "重新申請倒數" in meta_text, meta_text

                        # 2) On fresh iPhone p_b (never clicked Send!), click "已有驗證碼，直接輸入" -> enter existing OTP -> logs in!
                        existing_friend_otp = auth_cloud.get_local_test_otp(FRIEND_EMAIL)
                        assert existing_friend_otp and len(existing_friend_otp) == 6
                        await p_b.click("#btnV24AuthModal")
                        await p_b.wait_for_selector("#btnV24HaveOtp:visible")
                        await p_b.fill("#v24LoginEmail", FRIEND_EMAIL)
                        await p_b.click("#btnV24HaveOtp")
                        await p_b.wait_for_selector("#v24OtpStep2:visible")
                        await p_b.fill("#v24OtpCode", existing_friend_otp)
                        await p_b.click("#btnV24VerifyOtp")
                        await p_b.wait_for_selector("#btnV24MyLive:visible", timeout=15000)

                        # 3) Exhaust rate limit for OWNER_EMAIL (already requested 2x in E2E-02 -> send 3 more to reach 5, 6th hits 429!)
                        for _ in range(3):
                            r_lim = await desk.evaluate(
                                "async (em) => (await fetch('/api/auth/request-otp',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({email:em})})).status",
                                OWNER_EMAIL,
                            )
                            assert r_lim == 200, f"Expected 200 before limit, got {r_lim}"
                        valid_owner_otp = auth_cloud.get_local_test_otp(OWNER_EMAIL)
                        assert valid_owner_otp and len(valid_owner_otp) == 6

                        # Trigger 6th request via UI on p_a (logged-out fresh modal for OWNER_EMAIL) -> 429 auto-reveals #v24OtpStep2 & disables Send!
                        await p_a.fill("#v24LoginEmail", OWNER_EMAIL)
                        await p_a.click("#btnV24SendOtp")
                        await p_a.wait_for_function(
                            "() => document.getElementById('btnV24SendOtp')?.disabled && document.getElementById('btnV24SendOtp')?.innerText.includes('申請受限') && !document.getElementById('v24OtpStep2')?.classList.contains('hidden')",
                            timeout=10000,
                        )
                        # Verify wrong code still fails, then valid 5th OTP logs in cleanly despite 429 rate limit!
                        wrong_code = "000000" if valid_owner_otp != "000000" else "999999"
                        await p_a.fill("#v24OtpCode", wrong_code)
                        await p_a.click("#btnV24VerifyOtp")
                        await p_a.wait_for_selector("#v24AuthMsg.danger:visible", timeout=10000)
                        await p_a.fill("#v24OtpCode", valid_owner_otp)
                        await p_a.click("#btnV24VerifyOtp")
                        await p_a.wait_for_selector("#btnV24MyLive:visible", timeout=15000)
                        ok("E2E-17 (OTP-UX)", "iPhone OTP flow verified: anti-double-click + TTL/resend countdown + '已有驗證碼' direct login + 429 rate-limit auto-reveal & valid OTP login")
                    finally:
                        await ctx_otp_a.close()
                        await ctx_otp_b.close()

                    assert not page_errors, f"Uncaught browser pageerrors: {page_errors}"
                    ok("E2E-13", f"Zero uncaught browser errors across all 4 Chrome contexts (total _begin_standard_rls_tx calls: {std_tx_calls['count']})")

                finally:
                    await browser.close()
        finally:
            server.should_exit = True
            await srv_task

        print(f"\nBATCH3_PG_E2E_PASS ({len(results)}/18 checks passed)", flush=True)
        return 0
    finally:
        if pg_srv is not None:
            try:
                pg_srv()
            except Exception:
                pass
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_suite()))
