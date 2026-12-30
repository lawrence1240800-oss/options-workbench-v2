"""Regression & security tests for V2.4.0 hardened modules merged from Step 13/16C3.

Covers:
1. pg_adapter._begin_standard_rls_tx() & begin_15e() dispatch (schema guard, forced RLS check, GUC reset).
2. sync_dedup AES-256-GCM v2 encrypted backup (AAD header tamper guard) + legacy v1 read-only compatibility.
3. merge_history atomic append-only migration & accounting invariant rollback (lots, cashflow, fees, roll chain).
4. magic_link PKCE guard (loopback-only, disabled by default, Fernet token box).
5. trade_io PostgreSQL pipeline lock & strict rowcount==1 verification.
6. migrations/001_v2_4_0_postgres_rls.sql 24-table ENABLE + FORCE RLS audit.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import unittest
from contextlib import contextmanager
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

from backend import magic_link, pg_adapter as pg, trade_io
from backend.db import SCHEMA_SQL, SCHEMA_VERSION
from backend.importer import export_versioned_json
from backend.ledger import close_trade, open_trade
from backend.merge_history import merge_history
from backend.seed import ensure_initial_accounts
from backend.sync_dedup import (
    _derive_keys,
    _xor_keystream,
    create_encrypted_backup,
    decrypt_and_verify_backup,
    preview_safe_migration,
)


def _new_memory_ledger() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    ensure_initial_accounts(conn)
    return conn


XSP_LEGS = [
    {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-02-05", "right": "PUT", "strike": "686", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
    {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-02-05", "right": "PUT", "strike": "691", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
    {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-02-05", "right": "CALL", "strike": "765", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
    {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-02-05", "right": "CALL", "strike": "770", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
]


class _FakeCursor:
    def __init__(self, row, rowcount: int = 1) -> None:
        self._row = row
        self.rowcount = rowcount

    def nextset(self) -> bool:
        return False

    def fetchone(self):
        return self._row


class _FakeRawConn:
    def __init__(self, ok: bool = True, with_begin_15e: bool = False) -> None:
        self.ok = ok
        self.queries = []
        self.committed = False
        self.rolled_back = False
        self.closed = False
        self.begin_15e_called = False
        if with_begin_15e:
            self.begin_15e = self._begin_15e  # type: ignore[attr-defined]

    def _begin_15e(self) -> None:
        self.begin_15e_called = True

    def execute(self, query, params=(), prepare=True):
        self.queries.append((str(query), params, prepare))
        return _FakeCursor({"ok": self.ok})

    @contextmanager
    def pipeline(self):
        yield

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        self.closed = True


class TestV240HardenedModules(unittest.TestCase):
    def test_pg_adapter_standard_rls_tx_and_invalid_schema_guard(self) -> None:
        raw = _FakeRawConn(ok=True)
        with patch.dict(os.environ, {"WORKBENCH_PG_SCHEMA": "wb"}, clear=False):
            pg._begin_standard_rls_tx(raw)
        self.assertEqual(len(raw.queries), 1)
        sql_text, _, prepare_flag = raw.queries[0]
        self.assertFalse(prepare_flag)
        self.assertIn("SET LOCAL search_path = pg_catalog, wb, pg_temp;", sql_text)
        self.assertIn("SET LOCAL row_security = on;", sql_text)
        self.assertIn("SET LOCAL lock_timeout = '15s';", sql_text)
        self.assertIn("SET LOCAL statement_timeout = '20s';", sql_text)
        self.assertIn("app.current_user_id", sql_text)
        self.assertIn("NOT (r.rolsuper OR r.rolbypassrls)", sql_text)

        # SQL injection / invalid schema identifier MUST fail closed
        for bad_schema in ("wb; DROP TABLE trades", "123bad", "WB_UPPER", "../etc"):
            with patch.dict(os.environ, {"WORKBENCH_PG_SCHEMA": bad_schema}, clear=False):
                with self.assertRaises(pg.CloudStorageUnavailableError):
                    pg._begin_standard_rls_tx(_FakeRawConn(ok=True))

        # Superuser / BYPASSRLS role MUST fail closed
        with patch.dict(os.environ, {"WORKBENCH_PG_SCHEMA": "wb"}, clear=False):
            with self.assertRaises(pg.CloudStorageUnavailableError):
                pg._begin_standard_rls_tx(_FakeRawConn(ok=False))

    def test_pg_adapter_transaction_dispatches_begin_15e_or_standard(self) -> None:
        env = {
            "WORKBENCH_ENV": "isolated_test",
            "WORKBENCH_STORAGE_BACKEND": "postgres",
            "WORKBENCH_PRIVATE_AUTH": "true",
            "WORKBENCH_AUTH_PROVIDER": "local_test",
            "WORKBENCH_OWNER_EMAIL": "owner@example.com",
            "WORKBENCH_SESSION_SECRET": "s" * 40,
            "DATABASE_URL": "postgresql://u:p@127.0.0.1:5432/postgres",
        }
        fake_pg = SimpleNamespace(Error=RuntimeError)

        # Case 1: Standard psycopg connection (no begin_15e)
        raw_std = _FakeRawConn(ok=True, with_begin_15e=False)
        fake_pg.connect = lambda *a, **kw: raw_std
        with patch.dict(os.environ, env, clear=False), patch.dict("sys.modules", {"psycopg": fake_pg}):
            with patch.object(pg, "check_config", lambda: None):
                with pg.transaction() as unit:
                    self.assertIsInstance(unit, pg.PgUnit)
        self.assertEqual(len(raw_std.queries), 1)
        self.assertTrue(raw_std.committed)
        self.assertTrue(raw_std.closed)

        # Case 2: QA harness lease (has begin_15e)
        raw_qa = _FakeRawConn(ok=True, with_begin_15e=True)
        fake_pg.connect = lambda *a, **kw: raw_qa
        with patch.dict(os.environ, env, clear=False), patch.dict("sys.modules", {"psycopg": fake_pg}):
            with patch.object(pg, "check_config", lambda: None):
                with pg.transaction():
                    pass
        self.assertTrue(raw_qa.begin_15e_called)
        self.assertEqual(len(raw_qa.queries), 0)
        self.assertTrue(raw_qa.committed)

    def test_encrypted_backup_v2_aes_gcm_aad_tamper_and_v1_readonly_compat(self) -> None:
        conn = _new_memory_ledger()
        try:
            open_trade(
                conn,
                account_id="ACC_LIVE",
                symbol="XSP",
                legs=XSP_LEGS,
                net_type="CREDIT",
                price=Decimal("1.46"),
                sets=Decimal("4"),
                multiplier=Decimal("100"),
                total_fees=Decimal("5.84"),
                executed_at="2026-12-21T10:30:00-05:00",
            )
            bundle = create_encrypted_backup(conn, "MyStrongPass#2026")
            self.assertEqual(bundle["format_version"], 2)
            self.assertEqual(bundle["cipher"], "AES-256-GCM")
            self.assertEqual(bundle["iterations"], 600_000)

            # Valid decrypt succeeds
            snap = decrypt_and_verify_backup(bundle, "MyStrongPass#2026")
            self.assertEqual(snap["schema_version"], SCHEMA_VERSION)
            self.assertTrue(any(t["symbol"] == "XSP" for t in snap["tables"]["trades"]))

            # Header AAD tampering (modifying created_at without touching ciphertext) MUST fail
            tampered_hdr = copy.deepcopy(bundle)
            tampered_hdr["created_at"] = "2099-01-01T00:00:00Z"
            with self.assertRaises(PermissionError):
                decrypt_and_verify_backup(tampered_hdr, "MyStrongPass#2026")

            # Legacy v1 read-only compatibility check
            plain = json.dumps(export_versioned_json(conn), ensure_ascii=False).encode("utf-8")
            salt = secrets.token_bytes(16)
            nonce = secrets.token_bytes(16)
            aad_str = f"wb-enc-v1|{SCHEMA_VERSION}|legacy"
            enc_key, mac_key = _derive_keys("LegacyPass#2026", salt, 310000)
            ct = _xor_keystream(enc_key, nonce, plain)
            mac = hmac.new(mac_key, aad_str.encode("utf-8") + salt + nonce + ct, hashlib.sha256).digest()
            v1_bundle = {
                "format": "OPTIONS_WORKBENCH_ENCRYPTED_BACKUP",
                "format_version": 1,
                "schema_version": SCHEMA_VERSION,
                "kdf": "PBKDF2-HMAC-SHA256",
                "iterations": 310000,
                "cipher": "HMAC-SHA256-CTR+EtM",
                "aad": aad_str,
                "salt_b64": base64.b64encode(salt).decode("ascii"),
                "nonce_b64": base64.b64encode(nonce).decode("ascii"),
                "ciphertext_b64": base64.b64encode(ct).decode("ascii"),
                "mac_b64": base64.b64encode(mac).decode("ascii"),
                "plaintext_sha256": hashlib.sha256(plain).hexdigest(),
            }
            v1_snap = decrypt_and_verify_backup(v1_bundle, "LegacyPass#2026")
            self.assertEqual(v1_snap["schema_version"], SCHEMA_VERSION)
        finally:
            conn.close()

    def test_merge_history_atomic_invariants_and_idempotency(self) -> None:
        src = _new_memory_ledger()
        dst = _new_memory_ledger()
        try:
            opened = open_trade(
                src,
                account_id="ACC_LIVE",
                symbol="XSP",
                legs=XSP_LEGS,
                net_type="CREDIT",
                price=Decimal("1.46"),
                sets=Decimal("4"),
                multiplier=Decimal("100"),
                total_fees=Decimal("5.84"),
                executed_at="2026-12-21T10:30:00-05:00",
            )
            close_trade(
                src,
                opened["trade_id"],
                close_qty=Decimal("1"),
                close_price=Decimal("0.70"),
                close_net_type="DEBIT",
                total_fees=Decimal("1.46"),
                executed_at="2026-12-22T10:30:00-05:00",
            )
            snapshot = export_versioned_json(src)

            # 1. Tampered cashflow MUST fail and roll back cleanly (0 trades written)
            bad_cash = copy.deepcopy(snapshot)
            for c in bad_cash["tables"]["cash_ledger"]:
                if c.get("trade_id") == opened["trade_id"]:
                    c["amount"] = "999999.00"
                    break
            pv_bad = preview_safe_migration(dst, bad_cash, target_account_id="ACC_LIVE")
            with self.assertRaises(ValueError):
                merge_history(dst, bad_cash, pv_bad, target="ACC_LIVE")
            self.assertEqual(dst.execute("SELECT count(*) FROM trades WHERE account_id='ACC_LIVE'").fetchone()[0], 0)

            # 2. Tampered remaining lot qty MUST fail and roll back cleanly
            bad_lot = copy.deepcopy(snapshot)
            for l in bad_lot["tables"]["position_lots"]:
                if l.get("trade_id") == opened["trade_id"]:
                    l["remaining_qty"] = "99"
                    break
            pv_lot = preview_safe_migration(dst, bad_lot, target_account_id="ACC_LIVE")
            with self.assertRaises(ValueError):
                merge_history(dst, bad_lot, pv_lot, target="ACC_LIVE")
            self.assertEqual(dst.execute("SELECT count(*) FROM trades WHERE account_id='ACC_LIVE'").fetchone()[0], 0)

            # 3. Clean merge succeeds preserving exact trade ID, lots, cash & matches
            pv_ok = preview_safe_migration(dst, snapshot, target_account_id="ACC_LIVE")
            res1 = merge_history(dst, snapshot, pv_ok, target="ACC_LIVE")
            self.assertEqual(res1["merged_count"], 1)
            self.assertEqual(res1["changed_accounts"], ["ACC_LIVE"])
            self.assertEqual(dst.execute("SELECT count(*) FROM trades WHERE account_id='ACC_LIVE'").fetchone()[0], 1)

            # 4. Re-merging exact same snapshot is a safe no-op (0 added)
            pv_rep = preview_safe_migration(dst, snapshot, target_account_id="ACC_LIVE")
            res2 = merge_history(dst, snapshot, pv_rep, target="ACC_LIVE")
            self.assertEqual(res2["merged_count"], 0)
            self.assertEqual(dst.execute("SELECT count(*) FROM trades WHERE account_id='ACC_LIVE'").fetchone()[0], 1)
        finally:
            src.close()
            dst.close()

    def test_magic_link_disabled_by_default_and_loopback_guard(self) -> None:
        with patch.dict(os.environ, {"WORKBENCH_AUTH_METHOD": "otp"}, clear=False):
            self.assertFalse(magic_link.enabled())
            fake_req = SimpleNamespace(
                url=SimpleNamespace(scheme="http"),
                headers={"host": "127.0.0.1:8765", "origin": "http://127.0.0.1:8765"},
                client=SimpleNamespace(host="127.0.0.1"),
            )
            with self.assertRaises(HTTPException) as ctx:
                magic_link._guard(fake_req)
            self.assertEqual(ctx.exception.status_code, 404)

        # Enabled + remote IP MUST be rejected with 403
        with patch.dict(os.environ, {"WORKBENCH_AUTH_METHOD": "magic_link", "WORKBENCH_SESSION_SECRET": "x" * 40}, clear=False):
            with patch.object(pg, "check_config", lambda: None):
                bad_req = SimpleNamespace(
                    url=SimpleNamespace(scheme="http"),
                    headers={"host": "127.0.0.1:8765", "origin": "http://127.0.0.1:8765"},
                    client=SimpleNamespace(host="192.168.1.99"),
                )
                with self.assertRaises(HTTPException) as ctx:
                    magic_link._guard(bad_req)
                self.assertEqual(ctx.exception.status_code, 403)
            # Fernet box roundtrip
            token = magic_link._box().encrypt(b"pkce-payload")
            self.assertEqual(magic_link._box().decrypt(token), b"pkce-payload")

    def test_trade_io_lock_and_rowcount_guards(self) -> None:
        # Non-PgUnit (SQLite) returns None cleanly
        conn = _new_memory_ledger()
        try:
            self.assertIsNone(trade_io.load(conn, account_id="ACC_LIVE", symbol="XSP"))
        finally:
            conn.close()

        # PgUnit without manual_locked raises CloudStorageUnavailableError
        unit = pg.PgUnit(_FakeRawConn(ok=True))
        unit.owner = "usr_1"
        unit.manual_locked = False
        with self.assertRaises(pg.CloudStorageUnavailableError):
            trade_io.load(unit, account_id="ACC_LIVE", symbol="XSP")

        # trade_io.write() fails closed if any write cursor has rowcount != 1
        unit.manual_locked = True
        fake_pg = SimpleNamespace(Error=RuntimeError)
        with patch.dict("sys.modules", {"psycopg": fake_pg}):
            with self.assertRaises(pg.CloudStorageUnavailableError):
                with trade_io.write(unit):
                    unit.manual_counts.append(_FakeCursor(None, rowcount=0))
            self.assertTrue(unit.failed)

    def test_postgres_rls_migration_covers_all_24_tables(self) -> None:
        sql = pg.get_migration_sql()
        created = set(re.findall(r"^CREATE TABLE (\w+) \(", sql, re.M))
        enabled = set(re.findall(r"^ALTER TABLE (\w+) ENABLE ROW LEVEL SECURITY;", sql, re.M))
        forced = set(re.findall(r"^ALTER TABLE (\w+) FORCE ROW LEVEL SECURITY;", sql, re.M))
        self.assertEqual(len(created), 24)
        self.assertEqual(created, enabled)
        self.assertEqual(created, forced)
        self.assertIn("REVOKE ALL ON SCHEMA wb FROM PUBLIC;", sql)
        self.assertIn("REVOKE ALL ON ALL TABLES IN SCHEMA wb FROM PUBLIC;", sql)
        self.assertIn("NOT LIKE 'LOCAL_%'", sql)
        self.assertIn("NOT LIKE 'SYNTH_%'", sql)
        self.assertIn("NOT LIKE 'MANUAL_%'", sql)

    def test_v24_cloud_privacy_shield_and_recovery_guards(self) -> None:
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        v24_js = (root / "frontend/js/v24_cloud.js").read_text(encoding="utf-8")
        idx_html = (root / "frontend/index.html").read_text(encoding="utf-8")
        css = (root / "frontend/styles.css").read_text(encoding="utf-8")
        # Bug A: focus & resume listeners wired to recoverPrivateView
        self.assertIn("window.addEventListener('focus', () => {", v24_js)
        self.assertIn("recoverPrivateView('focus')", v24_js)
        self.assertIn("document.addEventListener('resume',", v24_js)
        # Bug B: safe non-sensitive Recovery/Retry shield on 503/offline
        self.assertIn('id="v24PrivacyShield"', idx_html)
        self.assertIn('id="btnV24ShieldRetry"', idx_html)
        self.assertIn("showRecoveryOverlay('retry'", v24_js)
        self.assertIn("body.wb-privacy-concealed .app-shell", css)
        # Bug C: stale in-flight request after 2nd pagehide refused via visibilityEpoch + isPageReallyHidden
        self.assertIn("let visibilityEpoch=0;", v24_js)
        self.assertIn("visEpoch !== visibilityEpoch || epoch !== syncEpoch || isPageReallyHidden()", v24_js)
        self.assertNotIn("document.body.style.visibility='hidden'", v24_js)
        # SSE -> HTTP polling fallback for cellular / Quick Tunnel proxies
        self.assertIn("sseConsecutiveFailures", v24_js)
        self.assertIn("startPollingFallback", v24_js)
        self.assertIn("·輪詢", v24_js)
        # iPhone OTP UX: "已有驗證碼" entry, 429 auto-reveal, TTL & resend countdown, anti-double-click
        self.assertIn("btnV24HaveOtp", v24_js)
        self.assertIn("v24OtpMeta", v24_js)
        self.assertIn("sendInFlight", v24_js)
        self.assertIn("verifyInFlight", v24_js)
        self.assertIn("err.status === 429 || err.data?.can_enter_existing_otp", v24_js)
        self.assertIn("驗證碼有效期", v24_js)
        self.assertIn("重新申請倒數", v24_js)
        # Dynamic 8-digit production / 6-digit local OTP prompt & leading-zero safe numeric text input
        self.assertIn("const otpDigits = Number(auth.otp_length) === 8 ? 8 : (auth.is_cloud_auth ? 8 : 6);", v24_js)
        self.assertIn('type="text" inputmode="numeric" pattern="[0-9]*"', v24_js)
        self.assertIn("code.length !== otpDigits", v24_js)
        self.assertNotIn("6 位", v24_js)
        self.assertNotIn('type="number"', v24_js[v24_js.index("v24OtpCode") - 40 : v24_js.index("v24OtpCode") + 120])

    def test_otp_rate_limit_429_still_allows_valid_existing_otp_and_preserves_security_limits(self) -> None:
        import shutil
        import tempfile
        from pathlib import Path
        from backend.auth_cloud import get_local_test_otp
        from tests.test_v2_4_0_acceptance_suite import _SessionClient

        tmpdir = Path(tempfile.mkdtemp(prefix="wb_otp_rl_"))
        env_backup = dict(os.environ)
        try:
            os.environ["WORKBENCH_PRIVATE_AUTH"] = "true"
            os.environ["WORKBENCH_AUTH_PROVIDER"] = "local_test"
            os.environ["WORKBENCH_TEST_OTP_SINK"] = "1"
            os.environ["WORKBENCH_OWNER_EMAIL"] = "owner.test@example.com"
            os.environ["WORKBENCH_INVITED_EMAILS"] = "owner.test@example.com"
            os.environ["WORKBENCH_AUTH_DB_PATH"] = str(tmpdir / "auth.db")
            os.environ["WORKBENCH_USERS_DIR"] = str(tmpdir / "users")
            os.environ["WORKBENCH_DB_PATH"] = str(tmpdir / "guest.db")
            os.environ["WORKBENCH_STORAGE_BACKEND"] = "sqlite_isolated"
            os.environ["WORKBENCH_SESSION_SECRET"] = "otp-rate-limit-test-secret-32chars-min"

            client = _SessionClient()
            # Uninvited stranger still blocked with 403 (never 429)
            r_stranger = client.post("/api/auth/request-otp", {"email": "stranger@example.com"})
            self.assertEqual(r_stranger["status"], 403)

            # Requests 1..5 succeed with TTL & resend cooldown metadata
            latest_code = None
            for idx in range(5):
                r = client.post("/api/auth/request-otp", {"email": "owner.test@example.com"})
                self.assertEqual(r["status"], 200, f"request #{idx + 1} failed: {r}")
                self.assertEqual(r["json"]["expires_in_seconds"], 300)
                self.assertEqual(r["json"]["resend_cooldown_seconds"], 60)
                latest_code = get_local_test_otp("owner.test@example.com")
                self.assertTrue(latest_code and len(latest_code) == 6)

            # Request #6 triggers HTTP 429 with Retry-After + can_enter_existing_otp=True
            r6 = client.post("/api/auth/request-otp", {"email": "owner.test@example.com"})
            self.assertEqual(r6["status"], 429, r6)
            self.assertEqual(r6["json"]["code"], "OTP_RATE_LIMITED")
            self.assertTrue(r6["json"]["can_enter_existing_otp"])
            self.assertGreater(r6["json"]["retry_after_seconds"], 0)
            self.assertIn("retry-after", r6["headers"])

            # Request #7 while locked STILL returns 429
            r7 = client.post("/api/auth/request-otp", {"email": "owner.test@example.com"})
            self.assertEqual(r7["status"], 429)

            # Security intact: wrong OTP while rate-limited is still rejected (401)
            wrong = "000000" if latest_code != "000000" else "999999"
            r_wrong = client.post("/api/auth/verify-otp", {"email": "owner.test@example.com", "code": wrong, "device_label": "iPhone"})
            self.assertEqual(r_wrong["status"], 401)

            # Valid existing 5th OTP STILL logs in cleanly while request-otp is rate-limited!
            r_ok = client.post("/api/auth/verify-otp", {"email": "owner.test@example.com", "code": latest_code, "device_label": "iPhone Safari"})
            self.assertEqual(r_ok["status"], 200, r_ok)
            self.assertTrue(r_ok["json"]["authenticated"])

            # Consumed OTP cannot be replayed (401)
            r_replay = client.post("/api/auth/verify-otp", {"email": "owner.test@example.com", "code": latest_code, "device_label": "Replay"})
            self.assertEqual(r_replay["status"], 401)
        finally:
            os.environ.clear()
            os.environ.update(env_backup)
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_render_https_edge_proxy_detection_and_render_yaml(self) -> None:
        from pathlib import Path
        from backend.main import _is_https_request

        req_direct_https = SimpleNamespace(url=SimpleNamespace(scheme="https"), headers={})
        req_render_xfp = SimpleNamespace(url=SimpleNamespace(scheme="http"), headers={"x-forwarded-proto": "https"})
        req_multi_xfp = SimpleNamespace(url=SimpleNamespace(scheme="http"), headers={"x-forwarded-proto": "https, http"})
        req_plain_http = SimpleNamespace(url=SimpleNamespace(scheme="http"), headers={})

        self.assertTrue(_is_https_request(req_direct_https))
        self.assertTrue(_is_https_request(req_render_xfp))
        self.assertTrue(_is_https_request(req_multi_xfp))
        self.assertFalse(_is_https_request(req_plain_http))

        render_yaml = (Path(__file__).resolve().parents[1] / "render.yaml").read_text(encoding="utf-8")
        self.assertIn("--proxy-headers", render_yaml)

    def test_postgres_no_delete_soft_void_on_pgunit(self) -> None:
        from backend.importer import rollback_import_batch
        from backend.ledger import reverse_execution

        # Verify source-level & PgUnit-level zero-DELETE guarantee on rollback_import_batch & reverse_execution
        class _RecordingPgUnit(pg.PgUnit):
            def __init__(self, sqlite_conn: sqlite3.Connection) -> None:
                self.sqlite_conn = sqlite_conn
                self.executed_sql: list[str] = []
                self.failed = False
                self.db_error = False
                self.dirty = False
                self.owner = "usr_test"
                self.seeded = True
                self.manual_locked = True
                self.manual_counts = None
                self.changed = set()
                self.events = set()

            def execute(self, query, values=()):
                q = query.strip()
                self.executed_sql.append(q)
                assert not q.upper().startswith("DELETE "), f"Forbidden DELETE executed on PgUnit: {q}"
                return self.sqlite_conn.execute(q, values)

            def commit(self):
                self.sqlite_conn.commit()

        conn = _new_memory_ledger()
        try:
            opened = open_trade(
                conn, account_id="ACC_LIVE", symbol="XSP", legs=XSP_LEGS,
                net_type="CREDIT", price=Decimal("1.46"), sets=Decimal("4"),
                multiplier=Decimal("100"), total_fees=Decimal("5.84"),
                executed_at="2026-12-21T10:30:00-05:00",
            )
            closed = close_trade(
                conn, opened["trade_id"], close_qty=Decimal("1"),
                close_price=Decimal("0.66"), close_net_type="DEBIT",
                total_fees=Decimal("1.46"), executed_at="2026-12-22T11:00:00-05:00",
            )
            unit = _RecordingPgUnit(conn)
            rev_res = reverse_execution(unit, closed["execution_id"], reason="UnitPgNoDelete")
            self.assertEqual(rev_res["reversed_execution_id"], closed["execution_id"])
            self.assertTrue(any("UPDATE lot_matches" in q for q in unit.executed_sql))
            rem = conn.execute("SELECT remaining_qty FROM position_lots WHERE trade_id = ? AND status = 'OPEN'", (opened["trade_id"],)).fetchone()["remaining_qty"]
            self.assertEqual(Decimal(rem), Decimal("4"))

            # Also verify CSV import rollback + OPEN-only re-import on PgUnit executes 0 DELETEs & restores OPEN status
            from backend.importer import commit_csv_import

            csv_open = (
                "execution_id,trade_id,time_iso,symbol,expiry,structure,action,net_type,price,sets,multiplier,total_fees_usd,currency\n"
                "CSV_UNIT_OPEN_1,TRD_UNIT_MSFT,2026-12-20T10:30:00-05:00,MSFT,2027-01-15,SHORT_410P_LONG_405P,OPEN,CREDIT,1.00,1,100,1.30,USD\n"
            )
            imp1 = commit_csv_import(unit, csv_open, account_id="ACC_PAPER", format_type="GENERIC_CSV", filename="u1.csv")
            rb1 = rollback_import_batch(unit, imp1["batch_id"])
            self.assertEqual(rb1["status"], "ROLLED_BACK")
            self.assertEqual(
                conn.execute("SELECT status FROM trades WHERE id = 'ACC_PAPER:TRD_UNIT_MSFT'").fetchone()["status"],
                "VOID",
            )
            imp2 = commit_csv_import(unit, csv_open, account_id="ACC_PAPER", format_type="GENERIC_CSV", filename="u2.csv")
            self.assertEqual(imp2["imported_count"], 1)
            self.assertEqual(
                conn.execute("SELECT status FROM trades WHERE id = 'ACC_PAPER:TRD_UNIT_MSFT'").fetchone()["status"],
                "OPEN",
            )
        finally:
            conn.close()

    def test_production_init_and_verify_sql_integrity_and_secret_guard(self) -> None:
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        init_sql = (root / "migrations/prod/01_PRODUCTION_INIT.sql").read_text(encoding="utf-8")
        verify_sql = (root / "migrations/prod/02_PRODUCTION_VERIFY.sql").read_text(encoding="utf-8")
        tool_sh = (root / "migrations/prod/03_SET_PASSWORD_AND_VERIFY.command").read_text(encoding="utf-8")

        # 24 tables + 24 ENABLE/FORCE RLS + NOLOGIN zero-password init + safe-stop guards + least-privilege grants
        created = set(re.findall(r"^CREATE TABLE (\w+) \(", init_sql, re.M))
        enabled = set(re.findall(r"^ALTER TABLE (\w+) ENABLE ROW LEVEL SECURITY;", init_sql, re.M))
        forced = set(re.findall(r"^ALTER TABLE (\w+) FORCE ROW LEVEL SECURITY;", init_sql, re.M))
        self.assertEqual(len(created), 24)
        self.assertEqual(created, enabled)
        self.assertEqual(created, forced)
        self.assertIn("PROD_INIT_ABORT", init_sql)
        self.assertIn("CREATE ROLE wb_app_user NOLOGIN", init_sql)
        self.assertNotIn("v_app_pw", init_sql)
        self.assertNotIn("REPLACE_WITH_", init_sql)
        self.assertNotIn("PASSWORD ", re.sub(r"--[^\n]*", "", init_sql).upper())
        self.assertIn("NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS NOREPLICATION", init_sql)
        self.assertIn("GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA wb TO wb_app_user;", init_sql)
        self.assertIn("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA wb TO wb_app_user;", init_sql)
        self.assertNotIn("GRANT DELETE", init_sql)
        self.assertNotIn("GRANT TRUNCATE", init_sql)

        # Mac one-click tool uses psql \password + SCRAM-SHA-256 + single-tx LOGIN + sslmode=verify-full (no PGPASSWORD/pbcopy)
        self.assertIn("\\password wb_app_user", tool_sh)
        self.assertIn("SET LOCAL password_encryption = 'scram-sha-256';", tool_sh)
        self.assertIn("ALTER ROLE wb_app_user LOGIN;", tool_sh)
        self.assertIn('PGSSLMODE="verify-full"', tool_sh)
        self.assertNotIn("PGPASSWORD=", tool_sh)
        self.assertNotIn("pbcopy", tool_sh)

        # Verify SQL is strictly read-only (no write SQL keywords outside string literals/comments)
        self.assertIn("PROD_VERIFY_OK (INIT_NOLOGIN)", verify_sql)
        self.assertIn("PROD_VERIFY_OK (LOGIN_ACTIVE)", verify_sql)
        verify_code = re.sub(r"'[^']*'", "''", re.sub(r"--[^\n]*", "", verify_sql)).upper()
        for write_kw in ("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "DROP", "GRANT", "REVOKE"):
            self.assertIsNone(re.search(rf"\b{write_kw}\b", verify_code), f"Found write keyword {write_kw}")

        # Zero secrets, QA markers, or destructive DROP/TRUNCATE statements in all 3 files
        for txt in (init_sql, verify_sql, tool_sh):
            for bad in ("sb_publishable_", "sb_secret_", "service_role", "begin_15e", "16C_", "DROP SCHEMA", "DROP TABLE", "TRUNCATE TABLE"):
                self.assertNotIn(bad, txt)
            self.assertIsNone(re.search(r"DROP\s+\w+.*\bCASCADE\b", txt, re.I))

    def test_otp_8digit_production_and_6digit_local_matrix(self) -> None:
        import shutil
        import sqlite3
        import tempfile
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from backend.auth_cloud import _sha256, get_local_test_otp
        from tests.test_v2_4_0_acceptance_suite import _SessionClient

        tmpdir = Path(tempfile.mkdtemp(prefix="wb_otp_matrix_"))
        env_backup = dict(os.environ)
        owner = "owner.test@example.com"
        auth_db = tmpdir / "auth.db"

        try:
            # --- Part A: local_test (6-digit compatibility) ---
            os.environ["WORKBENCH_PRIVATE_AUTH"] = "true"
            os.environ["WORKBENCH_AUTH_PROVIDER"] = "local_test"
            os.environ["WORKBENCH_TEST_OTP_SINK"] = "1"
            os.environ["WORKBENCH_OWNER_EMAIL"] = owner
            os.environ["WORKBENCH_INVITED_EMAILS"] = owner
            os.environ["WORKBENCH_AUTH_DB_PATH"] = str(auth_db)
            os.environ["WORKBENCH_USERS_DIR"] = str(tmpdir / "users")
            os.environ["WORKBENCH_DB_PATH"] = str(tmpdir / "guest.db")
            os.environ["WORKBENCH_STORAGE_BACKEND"] = "sqlite_isolated"
            os.environ["WORKBENCH_SESSION_SECRET"] = "otp-matrix-test-secret-32chars-min"

            client = _SessionClient()
            st_local = client.get("/api/auth/status")
            self.assertEqual(st_local["status"], 200)
            self.assertFalse(st_local["json"]["is_cloud_auth"])
            self.assertEqual(st_local["json"]["otp_length"], 6)

            # Invalid formats rejected with 400 (6-digit ASCII digits required in local_test)
            for bad_code in ("12345", "1234567", "12345678", "12ab56", "０１２３４５", "٠١٢٣٤٥", ""):
                rb = client.post("/api/auth/verify-otp", {"email": owner, "code": bad_code, "device_label": "Bad"})
                self.assertEqual(rb["status"], 400, (bad_code, rb))
                self.assertIn("6 位數字", rb["json"]["detail"])

            # Superseded OTP: issue #1, then issue #2 -> #1 must fail, #2 succeeds
            r1 = client.post("/api/auth/request-otp", {"email": owner})
            self.assertEqual(r1["status"], 200)
            self.assertEqual(r1["json"]["otp_length"], 6)
            code1 = get_local_test_otp(owner)
            r2 = client.post("/api/auth/request-otp", {"email": owner})
            self.assertEqual(r2["status"], 200)
            code2 = get_local_test_otp(owner)
            if code1 != code2:
                self.assertEqual(client.post("/api/auth/verify-otp", {"email": owner, "code": code1}).get("status"), 401)
            # Wrong 6-digit OTP rejected (401)
            wrong6 = "000000" if code2 != "000000" else "999999"
            self.assertEqual(client.post("/api/auth/verify-otp", {"email": owner, "code": wrong6}).get("status"), 401)
            # Correct 6-digit OTP succeeds (200)
            ok2 = client.post("/api/auth/verify-otp", {"email": owner, "code": code2, "device_label": "Mac"})
            self.assertEqual(ok2["status"], 200)
            # Duplicate / replay rejected (401)
            self.assertEqual(client.post("/api/auth/verify-otp", {"email": owner, "code": code2, "device_label": "Replay"}).get("status"), 401)

            # Leading-zero 6-digit OTP ("004219") with surrounding whitespace preserved & accepted
            now = datetime.now(timezone.utc)
            iso = lambda dt: dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")
            with sqlite3.connect(str(auth_db)) as sconn:
                sconn.execute("UPDATE otp_challenges SET consumed_at = ? WHERE email = ? AND consumed_at IS NULL", (iso(now), owner))
                sconn.execute(
                    "INSERT INTO otp_challenges (id, email, code_hash, attempts, max_attempts, expires_at, created_at) VALUES (?, ?, ?, 0, 5, ?, ?)",
                    ("otp_lz6", owner, _sha256(f"{owner}:004219"), iso(now + timedelta(minutes=5)), iso(now)),
                )
                sconn.commit()
            # Stripped integer form "4219" MUST be rejected (400)
            self.assertEqual(client.post("/api/auth/verify-otp", {"email": owner, "code": "4219"}).get("status"), 400)
            # Exact leading-zero form succeeds (200)
            r_lz6 = client.post("/api/auth/verify-otp", {"email": owner, "code": " 004219 ", "device_label": "LZ6"})
            self.assertEqual(r_lz6["status"], 200, r_lz6)
            # Replay rejected (401)
            self.assertEqual(client.post("/api/auth/verify-otp", {"email": owner, "code": "004219"}).get("status"), 401)

            # All-zero 6-digit OTP ("000000") preserved as string & accepted once
            with sqlite3.connect(str(auth_db)) as sconn:
                sconn.execute("UPDATE otp_challenges SET consumed_at = ? WHERE email = ? AND consumed_at IS NULL", (iso(now), owner))
                sconn.execute(
                    "INSERT INTO otp_challenges (id, email, code_hash, attempts, max_attempts, expires_at, created_at) VALUES (?, ?, ?, 0, 5, ?, ?)",
                    ("otp_z6", owner, _sha256(f"{owner}:000000"), iso(now + timedelta(minutes=5)), iso(now)),
                )
                sconn.commit()
            self.assertEqual(client.post("/api/auth/verify-otp", {"email": owner, "code": "0"}).get("status"), 400)
            self.assertEqual(client.post("/api/auth/verify-otp", {"email": owner, "code": "000000", "device_label": "Zero6"}).get("status"), 200)
            self.assertEqual(client.post("/api/auth/verify-otp", {"email": owner, "code": "000000"}).get("status"), 401)

            # Expired 6-digit OTP rejected (401)
            with sqlite3.connect(str(auth_db)) as sconn:
                sconn.execute(
                    "INSERT INTO otp_challenges (id, email, code_hash, attempts, max_attempts, expires_at, created_at) VALUES (?, ?, ?, 0, 5, ?, ?)",
                    ("otp_exp6", owner, _sha256(f"{owner}:012345"), iso(now - timedelta(seconds=10)), iso(now - timedelta(minutes=6))),
                )
                sconn.commit()
            r_exp6 = client.post("/api/auth/verify-otp", {"email": owner, "code": "012345"})
            self.assertEqual(r_exp6["status"], 401)
            self.assertIn("過期", r_exp6["json"]["detail"])

            # Max wrong attempts (5) locks challenge even if correct code is supplied on 6th attempt
            with sqlite3.connect(str(auth_db)) as sconn:
                sconn.execute(
                    "INSERT INTO otp_challenges (id, email, code_hash, attempts, max_attempts, expires_at, created_at) VALUES (?, ?, ?, 0, 5, ?, ?)",
                    ("otp_lock6", owner, _sha256(f"{owner}:098765"), iso(now + timedelta(minutes=5)), iso(now)),
                )
                sconn.commit()
            for _ in range(5):
                self.assertEqual(client.post("/api/auth/verify-otp", {"email": owner, "code": "111111"}).get("status"), 401)
            r_locked = client.post("/api/auth/verify-otp", {"email": owner, "code": "098765"})
            self.assertEqual(r_locked["status"], 401)
            self.assertIn("上限", r_locked["json"]["detail"])

            # --- Part B: supabase production mode (8-digit OTP, strictly mocked HTTP; ZERO network/email) ---
            # Also verify immutable user_id mismatch against Part A's local_test row is rejected (401)
            os.environ["WORKBENCH_AUTH_PROVIDER"] = "supabase"
            os.environ["SUPABASE_URL"] = "https://mockproj.supabase.co"
            os.environ["SUPABASE_ANON_KEY"] = "sb_publishable_mock_only"
            os.environ.pop("WORKBENCH_TEST_OTP_SINK", None)
            os.environ.pop("WORKBENCH_FIXED_OTP", None)

            def _mock_mismatch_post(url: str, headers: dict, json: dict, timeout: int, allow_redirects: bool):
                if url.endswith("/auth/v1/verify"):
                    return SimpleNamespace(
                        status_code=200,
                        json=lambda: {"user": {"id": "supa-uid-mismatch", "email": owner}},
                    )
                return SimpleNamespace(status_code=200, json=lambda: {})

            with patch("backend.auth_cloud.pg.check_config"), patch("backend.auth_cloud.requests.post", side_effect=_mock_mismatch_post):
                r_mismatch = _SessionClient().post("/api/auth/verify-otp", {"email": owner, "code": "87654321"})
                self.assertEqual(r_mismatch["status"], 401, r_mismatch)
                self.assertIn("身份", r_mismatch["json"]["detail"])

            # Use a fresh isolated auth DB for clean Supabase 8-digit OTP lifecycle checks
            os.environ["WORKBENCH_AUTH_DB_PATH"] = str(tmpdir / "auth_supa.db")

            consumed_tokens: set[str] = set()
            valid_tokens: dict[str, str] = {"87654321": "active", "00123456": "active", "00000000": "active", "00999999": "expired"}
            sent_tokens: list[str] = []

            def _mock_supa_post(url: str, headers: dict, json: dict, timeout: int, allow_redirects: bool):
                resp = SimpleNamespace(status_code=200, json=lambda: {})
                if url.endswith("/auth/v1/otp"):
                    return resp
                if url.endswith("/auth/v1/verify"):
                    tok = json.get("token", "")
                    sent_tokens.append(tok)
                    state = valid_tokens.get(tok)
                    if state == "active" and tok not in consumed_tokens:
                        consumed_tokens.add(tok)
                        return SimpleNamespace(
                            status_code=200,
                            json=lambda: {"user": {"id": "supa-uid-mock-1", "email": owner}},
                        )
                    return SimpleNamespace(status_code=403, json=lambda: {"msg": "Token has expired or is invalid"})
                raise AssertionError(f"Unexpected URL: {url}")

            with patch("backend.auth_cloud.pg.check_config"), patch("backend.auth_cloud.requests.post", side_effect=_mock_supa_post):
                supa_client = _SessionClient()
                st_prod = supa_client.get("/api/auth/status")
                self.assertEqual(st_prod["status"], 200)
                self.assertTrue(st_prod["json"]["is_cloud_auth"])
                self.assertEqual(st_prod["json"]["otp_length"], 8)

                r_send = supa_client.post("/api/auth/request-otp", {"email": owner})
                self.assertEqual(r_send["status"], 200, r_send)
                self.assertEqual(r_send["json"]["otp_length"], 8)
                self.assertIn("8 位", r_send["json"]["message"])

                # Invalid lengths / non-ASCII / non-numeric rejected BEFORE hitting Supabase HTTP endpoint
                before_calls = len(sent_tokens)
                for bad_code in ("123456", "1234567", "123456789", "0012abcd", "００１２３４５６", "٠١٢٣٤٥٦٧", "0012 3456"):
                    rb = supa_client.post("/api/auth/verify-otp", {"email": owner, "code": bad_code})
                    self.assertEqual(rb["status"], 400, (bad_code, rb))
                    self.assertIn("8 位數字", rb["json"]["detail"])
                self.assertEqual(len(sent_tokens), before_calls)

                # Correct 8-digit OTP succeeds
                r_ok8 = supa_client.post("/api/auth/verify-otp", {"email": owner, "code": "87654321", "device_label": "Prod Mock"})
                self.assertEqual(r_ok8["status"], 200, r_ok8)
                self.assertEqual(sent_tokens[-1], "87654321")
                # Duplicate / replayed 8-digit OTP rejected (401)
                self.assertEqual(supa_client.post("/api/auth/verify-otp", {"email": owner, "code": "87654321"}).get("status"), 401)

                # Leading-zero & all-zero 8-digit OTPs preserved verbatim ("00123456", "00000000")
                r_lz8 = supa_client.post("/api/auth/verify-otp", {"email": owner, "code": "  00123456  ", "device_label": "LZ8"})
                self.assertEqual(r_lz8["status"], 200, r_lz8)
                self.assertEqual(sent_tokens[-1], "00123456")
                # Replay rejected (401)
                self.assertEqual(supa_client.post("/api/auth/verify-otp", {"email": owner, "code": "00123456"}).get("status"), 401)
                r_z8 = supa_client.post("/api/auth/verify-otp", {"email": owner, "code": "00000000", "device_label": "Zero8"})
                self.assertEqual(r_z8["status"], 200, r_z8)
                self.assertEqual(sent_tokens[-1], "00000000")
                self.assertEqual(supa_client.post("/api/auth/verify-otp", {"email": owner, "code": "00000000"}).get("status"), 401)

                # Wrong & expired 8-digit OTPs rejected (401)
                self.assertEqual(supa_client.post("/api/auth/verify-otp", {"email": owner, "code": "99999999"}).get("status"), 401)
                self.assertEqual(supa_client.post("/api/auth/verify-otp", {"email": owner, "code": "00999999"}).get("status"), 401)

                # Upstream Supabase HTTP 429 also mentions 8 位驗證碼
                with patch("backend.auth_cloud.requests.post", return_value=SimpleNamespace(status_code=429, json=lambda: {})):
                    r_up429 = supa_client.post("/api/auth/request-otp", {"email": owner})
                    self.assertEqual(r_up429["status"], 429, r_up429)
                    self.assertIn("8 位驗證碼", r_up429["json"]["detail"])

                # Trigger local app-layer 429 rate limit in supabase mode -> message must mention 8 位驗證碼
                for _ in range(3):
                    self.assertEqual(supa_client.post("/api/auth/request-otp", {"email": owner}).get("status"), 200)
                r_429 = supa_client.post("/api/auth/request-otp", {"email": owner})
                self.assertEqual(r_429["status"], 429, r_429)
                self.assertIn("8 位驗證碼", r_429["json"]["detail"])
        finally:
            os.environ.clear()
            os.environ.update(env_backup)
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
