"""Options Workbench V2.4.0 Acceptance Test Suite (Tests A, B, C, D, E, F & PostgreSQL RLS Audit).

Strictly isolated temporary SQLite directories & auth control DB in tempfile.TemporaryDirectory()
— NEVER touches data/workbench.db, real backups, PAPER/LIVE, or external paid services.
Uses `local_test` OTP provider (explicitly verified `is_cloud_auth == False`).
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backend.auth_cloud import get_local_test_otp
from backend.main import app
from backend.pg_adapter import get_migration_sql

XSP_IC_LEGS = [
    {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-02-05", "right": "PUT", "strike": "686", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100", "leg_price": "4.29"},
    {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-02-05", "right": "PUT", "strike": "691", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100", "leg_price": "4.77"},
    {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-02-05", "right": "CALL", "strike": "765", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100", "leg_price": "3.44"},
    {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-02-05", "right": "CALL", "strike": "770", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100", "leg_price": "2.46"},
]

XSP_IC_TEXT = (
    "XSP Iron Condor\n"
    "開倉 2026-12-21T10:30:00-05:00\n"
    "時區 America/New_York\n"
    "到期 2027-02-05\n"
    "Buy 686P @4.29\n"
    "Sell 691P @4.77\n"
    "Sell 765C @3.44\n"
    "Buy 770C @2.46\n"
    "共 4 組\n"
    "乘數 100\n"
    "Net Credit 1.46\n"
    "總手續費 5.84\n"
)


class _SessionClient:
    """Isolated cookie-holding ASGI client representing ONE independent browser/device."""

    def __init__(self) -> None:
        self.cookies: Dict[str, str] = {}
        self.csrf_token: Optional[str] = None

    def request(
        self,
        method: str,
        path: str,
        json_body: Optional[Dict[str, Any]] = None,
        extra_headers: Optional[Dict[str, str]] = None,
        omit_csrf: bool = False,
    ) -> Dict[str, Any]:
        raw = json.dumps(json_body).encode("utf-8") if json_body is not None else b""
        hdrs: List[Tuple[bytes, bytes]] = [(b"host", b"127.0.0.1:8767")]
        if json_body is not None:
            hdrs.append((b"content-type", b"application/json"))
        if self.cookies:
            cookie_hdr = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
            hdrs.append((b"cookie", cookie_hdr.encode("utf-8")))
        if self.csrf_token and not omit_csrf and method.upper() in ("POST", "PUT", "DELETE", "PATCH"):
            hdrs.append((b"x-csrf-token", self.csrf_token.encode("utf-8")))
        for k, v in (extra_headers or {}).items():
            hdrs.append((k.lower().encode("utf-8"), v.encode("utf-8")))

        async def _run():
            status = 500
            resp_headers: Dict[str, List[str]] = {}
            chunks: List[bytes] = []
            sent = False

            async def receive():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": raw, "more_body": False}
                return {"type": "http.disconnect"}

            async def send(msg):
                nonlocal status
                if msg["type"] == "http.response.start":
                    status = msg["status"]
                    for hk, hv in msg.get("headers", []):
                        k_str = hk.decode("latin1").lower()
                        resp_headers.setdefault(k_str, []).append(hv.decode("latin1"))
                elif msg["type"] == "http.response.body":
                    chunks.append(msg.get("body", b""))

            qs = path.split("?", 1)[1].encode("utf-8") if "?" in path else b""
            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": method.upper(),
                "scheme": "http",
                "path": path.split("?", 1)[0],
                "query_string": qs,
                "headers": hdrs,
            }
            await app(scope, receive, send)

            for sc in resp_headers.get("set-cookie", []):
                kv = sc.split(";", 1)[0]
                if "=" in kv:
                    ck, cv = kv.split("=", 1)
                    if "max-age=0" in sc.lower() or cv == '""' or cv == "":
                        self.cookies.pop(ck.strip(), None)
                    else:
                        self.cookies[ck.strip()] = cv.strip()

            body_text = b"".join(chunks).decode("utf-8")
            parsed = None
            try:
                parsed = json.loads(body_text) if body_text else None
            except Exception:
                parsed = body_text
            return {"status": status, "headers": resp_headers, "json": parsed}

        return asyncio.run(_run())

    def get(self, path: str, headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        return self.request("GET", path, None, headers)

    def post(self, path: str, body: Optional[Dict[str, Any]] = None, headers: Optional[Dict[str, str]] = None, omit_csrf: bool = False) -> Dict[str, Any]:
        return self.request("POST", path, body if body is not None else {}, headers, omit_csrf=omit_csrf)

    def login_local(self, email: str, device_label: str) -> Dict[str, Any]:
        r1 = self.post("/api/auth/request-otp", {"email": email})
        assert r1["status"] == 200, f"request-otp failed: {r1}"
        assert r1["json"]["is_cloud_auth"] is False
        code = get_local_test_otp(email)
        assert code is not None
        r2 = self.post("/api/auth/verify-otp", {"email": email, "code": code, "device_label": device_label})
        assert r2["status"] == 200, f"verify-otp failed: {r2}"
        self.csrf_token = r2["json"]["csrf_token"]
        return r2["json"]


class TestV240AcceptanceSuite(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = Path(tempfile.mkdtemp(prefix="wb_v24_test_"))
        self._env_backup = dict(os.environ)
        os.environ["WORKBENCH_PRIVATE_AUTH"] = "true"
        os.environ["WORKBENCH_AUTH_PROVIDER"] = "local_test"
        os.environ["WORKBENCH_TEST_OTP_SINK"] = "1"
        os.environ["WORKBENCH_OWNER_EMAIL"] = "owner.test@example.com"
        os.environ["WORKBENCH_INVITED_EMAILS"] = "owner.test@example.com,friend.test@example.com"
        os.environ["WORKBENCH_AUTH_DB_PATH"] = str(self._tmpdir / "auth_control.db")
        os.environ["WORKBENCH_USERS_DIR"] = str(self._tmpdir / "private_ledgers")
        os.environ["WORKBENCH_DB_PATH"] = str(self._tmpdir / "guest_demo.db")
        os.environ["WORKBENCH_STORAGE_BACKEND"] = "sqlite_isolated"
        os.environ["WORKBENCH_SESSION_SECRET"] = "test-only-ephemeral-secret-not-prod"

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self._env_backup)
        shutil.rmtree(self._tmpdir, ignore_errors=True)

    def test_A_private_auth_isolation_csrf_and_device_revocation(self) -> None:
        guest = _SessionClient()
        desktop = _SessionClient()
        iphone = _SessionClient()
        other_user = _SessionClient()

        # 1. Public uninvited signup blocked (403)
        r_uninv = guest.post("/api/auth/request-otp", {"email": "stranger@example.com"})
        self.assertEqual(r_uninv["status"], 403)

        # 2. Non-owner logging in FIRST must get 'member', NEVER 'owner'!
        other_login = other_user.login_local("friend.test@example.com", "Friend Laptop")
        self.assertEqual(other_login["user"]["role"], "member")

        # 3. Guest cannot access LIVE/PAPER/export/sync, CAN view synthetic DEMO only
        self.assertEqual(guest.get("/api/dashboard?account_id=ACC_DEMO")["status"], 200)
        self.assertEqual(guest.get("/api/dashboard?account_id=ACC_LIVE")["status"], 401)
        self.assertEqual(guest.get("/api/export/json")["status"], 401)
        self.assertEqual(guest.get("/api/sync/version?account_id=ACC_LIVE")["status"], 401)
        self.assertEqual(len(guest.get("/api/accounts")["json"]["accounts"]), 1)

        # 4. Owner logs in on Desktop & iPhone -> same immutable user_id + same LIVE ledger
        d_login = desktop.login_local("owner.test@example.com", "MacBook Chrome")
        p_login = iphone.login_local("owner.test@example.com", "iPhone Safari")
        self.assertEqual(d_login["user"]["role"], "owner")
        self.assertEqual(d_login["user"]["id"], p_login["user"]["id"])

        # 5. CSRF enforced on authenticated writes (missing CSRF -> 403)
        r_nocsrf = desktop.post(
            "/api/trades",
            {"account_id": "ACC_LIVE", "symbol": "XSP", "legs": XSP_IC_LEGS, "net_type": "CREDIT", "price": "1.46", "sets": "4", "multiplier": "100", "total_fees": "5.84", "executed_at": "2026-12-21T10:30:00-05:00"},
            omit_csrf=True,
        )
        self.assertEqual(r_nocsrf["status"], 403)

        # 6. Private API headers strictly disable shared/SW caching
        dash_r = desktop.get("/api/dashboard?account_id=ACC_LIVE")
        self.assertIn("no-store", (dash_r["headers"].get("cache-control") or [""])[0].lower())

        # 7. Owner writes LIVE trade -> iPhone sees it; other_user sees 0 trades!
        r_open = desktop.post(
            "/api/trades",
            {"account_id": "ACC_LIVE", "symbol": "XSP", "legs": XSP_IC_LEGS, "net_type": "CREDIT", "price": "1.46", "sets": "4", "multiplier": "100", "total_fees": "5.84", "executed_at": "2026-12-21T10:30:00-05:00"},
        )
        self.assertEqual(r_open["status"], 200)
        self.assertEqual(len(iphone.get("/api/dashboard?account_id=ACC_LIVE")["json"]["trades"]), 1)
        self.assertEqual(len(other_user.get("/api/dashboard?account_id=ACC_LIVE")["json"]["trades"]), 0)

        # 8. Revoke other devices from Desktop -> iPhone immediately loses access (401)!
        r_rev = desktop.post("/api/auth/sessions/revoke-others")
        self.assertEqual(r_rev["status"], 200)
        self.assertEqual(r_rev["json"]["revoked_count"], 1)
        self.assertEqual(iphone.get("/api/dashboard?account_id=ACC_LIVE")["status"], 401)

        # 9. Desktop logout -> immediately rejected (401)
        self.assertEqual(desktop.post("/api/auth/logout")["status"], 200)
        self.assertEqual(desktop.get("/api/dashboard?account_id=ACC_LIVE")["status"], 401)

    def test_B_and_C_assisted_entry_xsp_iron_condor_4_sets_exact_math_and_security(self) -> None:
        assistant = _SessionClient()
        iphone = _SessionClient()
        other_user = _SessionClient()

        iphone.login_local("owner.test@example.com", "iPhone PWA")
        other_user.login_local("friend.test@example.com", "Other User")

        # 1. Unauthenticated assistant creates XSP Iron Condor 4-set draft
        r_draft = assistant.post("/api/assisted/drafts", {"raw_text": XSP_IC_TEXT})
        self.assertEqual(r_draft["status"], 200, f"draft creation failed: {r_draft}")
        draft = r_draft["json"]
        req_id = draft["request_id"]
        code = draft["pairing_code"]
        phrase = draft["verification_phrase"]
        ps = draft["preview_summary"]
        self.assertEqual(ps["strategy_code"], "S10")
        self.assertEqual(ps["sets"], "4")
        self.assertEqual(ps["net_cashflow"], "578.16")
        self.assertEqual(ps["max_net_loss"], "1421.84")

        # Assistant CANNOT read owner's LIVE ledger or export!
        self.assertEqual(assistant.get("/api/dashboard?account_id=ACC_LIVE")["status"], 401)
        self.assertEqual(assistant.get("/api/export/json")["status"], 401)

        # Before approval, LIVE has ZERO trades
        self.assertEqual(len(iphone.get("/api/dashboard?account_id=ACC_LIVE")["json"]["trades"]), 0)

        # 2. Owner claims pairing code -> both see exact same phrase; preview STILL gated until origin confirms!
        r_claim = iphone.post("/api/assisted/pair/claim", {"pairing_code": code})
        self.assertEqual(r_claim["status"], 200)
        self.assertEqual(r_claim["json"]["verification_phrase"], phrase)
        r_pv_before = iphone.get(f"/api/assisted/pair/{req_id}/preview?target_account_id=ACC_LIVE")
        self.assertEqual(r_pv_before["status"], 200)
        self.assertFalse(r_pv_before["json"]["ready_for_approval"])

        # Another user cannot claim or preview the same request!
        self.assertEqual(other_user.post("/api/assisted/pair/claim", {"pairing_code": code})["status"], 403)
        self.assertEqual(other_user.get(f"/api/assisted/pair/{req_id}/preview?target_account_id=ACC_LIVE")["status"], 403)

        # 3. Assistant confirms phrase match on origin browser -> owner sees full XSP 4-set preview
        r_conf = assistant.post(f"/api/assisted/drafts/{req_id}/confirm-origin")
        self.assertEqual(r_conf["status"], 200)
        r_pv = iphone.get(f"/api/assisted/pair/{req_id}/preview?target_account_id=ACC_LIVE")
        self.assertEqual(r_pv["status"], 200)
        pv = r_pv["json"]
        self.assertTrue(pv["ready_for_approval"])
        ec = pv["payload"]["economics"]
        self.assertEqual(ec["gross_cashflow"], "584.00")
        self.assertEqual(ec["total_fees"], "5.84")
        self.assertEqual(ec["net_cashflow"], "578.16")
        self.assertEqual(ec["realized_pnl_at_open"], "0.00")
        self.assertEqual(ec["max_net_loss"], "1421.84")

        # 4. Owner approves exact hash & version -> commits 1 LIVE trade (4 sets)
        r_app = iphone.post(
            f"/api/assisted/pair/{req_id}/approve",
            {
                "payload_hash": pv["payload_hash"],
                "payload_version": pv["payload_version"],
                "target_account_id": "ACC_LIVE",
                "idempotency_key": "idem_xsp_assisted_1",
            },
        )
        self.assertEqual(r_app["status"], 200, f"approve failed: {r_app}")
        tid = r_app["json"]["trade_id"]

        # Verify LIVE trade exact numbers in dashboard
        dash = iphone.get("/api/dashboard?account_id=ACC_LIVE")["json"]
        self.assertEqual(len(dash["trades"]), 1)
        tr = dash["trades"][0]
        self.assertEqual(tr["id"], tid)
        self.assertEqual(tr["symbol"], "XSP")
        self.assertEqual(tr["strategy_code"], "S10")
        self.assertEqual(tr["remaining_sets"], "4")
        self.assertEqual(tr["realized_net_pnl"], "0.00")
        self.assertEqual(tr["worst_loss_with_fees"], "1421.84")

        # 5. Assistant receives ONLY minimal receipt (same trade_id, qty=4, NO other ledger info!)
        r_st = assistant.get(f"/api/assisted/drafts/{req_id}/status")
        self.assertEqual(r_st["status"], 200)
        self.assertEqual(r_st["json"]["status"], "APPROVED_COMMITTED")
        self.assertEqual(r_st["json"]["committed_trade_id"], tid)
        self.assertEqual(r_st["json"]["committed_qty"], "4")
        self.assertNotIn("trades", r_st["json"])

        # 6. Replay without same idempotency key blocked (409)
        r_rep = iphone.post(
            f"/api/assisted/pair/{req_id}/approve",
            {"payload_hash": pv["payload_hash"], "payload_version": pv["payload_version"], "target_account_id": "ACC_LIVE"},
        )
        self.assertEqual(r_rep["status"], 409)

        # 7. Tampered hash on a new draft -> 409 + purged (0 writes)
        d2 = assistant.post("/api/assisted/drafts", {"raw_text": XSP_IC_TEXT})["json"]
        iphone.post("/api/assisted/pair/claim", {"pairing_code": d2["pairing_code"]})
        assistant.post(f"/api/assisted/drafts/{d2['request_id']}/confirm-origin")
        r_tamp = iphone.post(
            f"/api/assisted/pair/{d2['request_id']}/approve",
            {"payload_hash": "tampered_hash", "payload_version": 1, "target_account_id": "ACC_LIVE"},
        )
        self.assertEqual(r_tamp["status"], 409)
        self.assertEqual(len(iphone.get("/api/dashboard?account_id=ACC_LIVE")["json"]["trades"]), 1)

        # 8. Rejected draft -> purged (0 writes)
        d3 = assistant.post("/api/assisted/drafts", {"raw_text": XSP_IC_TEXT})["json"]
        iphone.post("/api/assisted/pair/claim", {"pairing_code": d3["pairing_code"]})
        r_rej = iphone.post(f"/api/assisted/pair/{d3['request_id']}/reject")
        self.assertEqual(r_rej["status"], 200)
        self.assertEqual(assistant.get(f"/api/assisted/drafts/{d3['request_id']}/status")["json"]["status"], "REJECTED")

    def test_D_and_E_dedup_idempotency_bidirectional_sync_and_concurrent_close(self) -> None:
        desktop = _SessionClient()
        iphone = _SessionClient()
        desktop.login_local("owner.test@example.com", "Desktop")
        iphone.login_local("owner.test@example.com", "iPhone")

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
            "broker_execution_id": "LOCAL_20261221_001",
            "intended_strategy": "S10",
            "strategy_code_override": "S10",
            "idempotency_key": "idem_open_xsp_4sets",
        }

        # 1. Desktop opens 4 sets; double-click with SAME idempotency_key replays safely (still 4 sets!)
        r1 = desktop.post("/api/trades", open_payload)
        self.assertEqual(r1["status"], 200)
        tid = r1["json"]["trade_id"]
        v1 = r1["json"]["ledger_version"]
        self.assertGreaterEqual(v1, 1)

        r1_replay = desktop.post("/api/trades", open_payload)
        self.assertEqual(r1_replay["status"], 200)
        self.assertTrue(r1_replay["json"].get("idempotent_replay"))
        self.assertEqual(r1_replay["json"]["trade_id"], tid)

        # Same idempotency_key with DIFFERENT payload -> 409 Conflict!
        bad_payload = {**open_payload, "sets": "5"}
        self.assertEqual(desktop.post("/api/trades", bad_payload)["status"], 409)

        # 2. CSV re-import with LOCAL_ execution ID -> default 0 added (SUSPECT_DUPLICATE)!
        csv_dup = (
            "account,execution_id,trade_id,time_iso,symbol,expiry,structure,action,net_type,price,sets,multiplier,total_fees_usd\n"
            "LIVE,LOCAL_CSV_999,TR_XSP,2026-12-21T10:30:00-05:00,XSP,2027-02-05,LONG_686P_SHORT_691P_SHORT_765C_LONG_770C,OPEN,CREDIT,1.46,4,100,5.84\n"
        )
        r_csv_pv = desktop.post("/api/import/csv/preview", {"account_id": "ACC_LIVE", "csv_text": csv_dup})
        self.assertEqual(r_csv_pv["json"]["counts"]["SUSPECT_DUPLICATE"], 1)
        r_csv_cm = desktop.post("/api/import/csv/commit", {"account_id": "ACC_LIVE", "csv_text": csv_dup})
        self.assertEqual(r_csv_cm["json"]["imported_count"], 0)

        # 3. Cross-device simultaneous duplicate open (different idempotency key, same fill) -> 409 blocked!
        r_dup_dev = iphone.post("/api/trades", {**open_payload, "idempotency_key": "idem_phone_dup"})
        self.assertEqual(r_dup_dev["status"], 409)

        # 4. Safe JSON migration of same exported snapshot -> 0 added!
        exported = desktop.get("/api/export/json")["json"]
        r_mig = desktop.post("/api/migration/merge", {"snapshot_payload": exported, "target_account_id": "ACC_LIVE"})
        self.assertEqual(r_mig["status"], 200)
        self.assertEqual(r_mig["json"]["merged_count"], 0)

        # Confirm still ONLY 1 trade (4 sets) — NEVER 8 sets!
        phone_dash1 = iphone.get("/api/dashboard?account_id=ACC_LIVE")["json"]
        self.assertEqual(len(phone_dash1["trades"]), 1)
        self.assertEqual(phone_dash1["trades"][0]["remaining_sets"], "4")
        self.assertEqual(phone_dash1["ledger_version"], v1)

        # 5. Bidirectional Sync: iPhone partially closes 1 set -> Desktop sees 3 sets & version v2!
        r_cl1 = iphone.post(
            f"/api/trades/{tid}/close",
            {"close_qty": "1", "close_price": "0.70", "close_net_type": "DEBIT", "total_fees": "1.46", "expected_remaining_qty": "4", "idempotency_key": "idem_close_1"},
        )
        self.assertEqual(r_cl1["status"], 200, f"partial close failed: {r_cl1}")
        v2 = r_cl1["json"]["ledger_version"]
        self.assertGreater(v2, v1)

        ev_res = desktop.get(f"/api/sync/events?account_id=ACC_LIVE&since_version={v1}")["json"]
        self.assertEqual(ev_res["current_version"], v2)
        self.assertEqual(ev_res["events"][-1]["event_type"], "TRADE_CLOSE")
        desk_dash2 = desktop.get("/api/dashboard?account_id=ACC_LIVE")["json"]
        self.assertEqual(desk_dash2["trades"][0]["remaining_sets"], "3")

        # 6. Concurrent full close of remaining 3 sets from BOTH Desktop & iPhone -> AT MOST ONE succeeds!
        def _close_remaining(client: _SessionClient, key: str) -> int:
            return client.post(
                f"/api/trades/{tid}/close",
                {"close_qty": "3", "close_price": "0.60", "close_net_type": "DEBIT", "total_fees": "4.38", "expected_remaining_qty": "3", "idempotency_key": key},
            )["status"]

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_close_remaining, desktop, "idem_race_desk")
            f2 = pool.submit(_close_remaining, iphone, "idem_race_phone")
            statuses = sorted([f1.result(), f2.result()])
        self.assertEqual(statuses, [200, 409])
        self.assertEqual(desktop.get("/api/dashboard?account_id=ACC_LIVE")["json"]["trades"][0]["remaining_sets"], "0")

        # 7. Distinct independent fills with DIFFERENT reliable broker execution IDs ARE allowed!
        r_ind1 = desktop.post(
            "/api/trades",
            {
                **open_payload,
                "broker": "IBKR",
                "broker_execution_id": "IBKR_EXEC_REAL_88801",
                "executed_at": "2026-12-21T10:35:00-05:00",
                "idempotency_key": "idem_real_fill_1",
            },
        )
        self.assertEqual(r_ind1["status"], 200)
        r_ind2 = desktop.post(
            "/api/trades",
            {
                **open_payload,
                "broker": "IBKR",
                "broker_execution_id": "IBKR_EXEC_REAL_88802",
                "executed_at": "2026-12-21T10:35:00-05:00",
                "idempotency_key": "idem_real_fill_2",
            },
        )
        self.assertEqual(r_ind2["status"], 200)
        self.assertEqual(len(desktop.get("/api/dashboard?account_id=ACC_LIVE")["json"]["trades"]), 3)

    def test_F_encrypted_backup_tamper_migration_restart_and_postgres_rls_audit(self) -> None:
        desktop = _SessionClient()
        desktop.login_local("owner.test@example.com", "Desktop")

        # 1. Create XSP 4-set LIVE trade, download encrypted backup
        desktop.post(
            "/api/trades",
            {
                "account_id": "ACC_LIVE",
                "symbol": "XSP",
                "legs": XSP_IC_LEGS,
                "net_type": "CREDIT",
                "price": "1.46",
                "sets": "4",
                "multiplier": "100",
                "total_fees": "5.84",
                "executed_at": "2026-12-21T10:30:00-05:00",
                "intended_strategy": "S10",
                "strategy_code_override": "S10",
            },
        )
        r_enc = desktop.post("/api/backup/encrypted", {"passphrase": "StrongTestPassphrase!2026"})
        self.assertEqual(r_enc["status"], 200)
        bundle = r_enc["json"]
        self.assertEqual(bundle["format"], "OPTIONS_WORKBENCH_ENCRYPTED_BACKUP")

        # Wrong passphrase rejected (403)
        r_bad_pw = desktop.post("/api/backup/encrypted/decrypt-preview", {"encrypted_bundle": bundle, "passphrase": "WrongPassword999"})
        self.assertEqual(r_bad_pw["status"], 403)

        # Tampered ciphertext rejected (403)
        tampered = {**bundle, "ciphertext_b64": "AAAA" + bundle["ciphertext_b64"][4:]}
        r_tamp = desktop.post("/api/backup/encrypted/decrypt-preview", {"encrypted_bundle": tampered, "passphrase": "StrongTestPassphrase!2026"})
        self.assertEqual(r_tamp["status"], 403)

        # Decrypt & restore into a brand-new user's isolated ledger cleanly!
        user2 = _SessionClient()
        user2.login_local("friend.test@example.com", "Clean Restore Device")
        r_dec = user2.post("/api/backup/encrypted/decrypt-preview", {"encrypted_bundle": bundle, "passphrase": "StrongTestPassphrase!2026", "target_account_id": "ACC_LIVE"})
        self.assertEqual(r_dec["status"], 200)
        self.assertTrue(r_dec["json"]["decrypted"])
        r_merge = user2.post("/api/migration/merge", {"snapshot_payload": r_dec["json"]["snapshot"], "target_account_id": "ACC_LIVE"})
        self.assertEqual(r_merge["status"], 200)
        self.assertGreaterEqual(r_merge["json"]["merged_count"], 1)
        u2_live = user2.get("/api/dashboard?account_id=ACC_LIVE")["json"]["trades"]
        self.assertTrue(any(t["symbol"] == "XSP" and t["remaining_sets"] == "4" for t in u2_live))

        # 2. Simulate cleared browser cookies + re-login -> full durable ledger recovered!
        fresh_browser = _SessionClient()
        fresh_browser.login_local("owner.test@example.com", "Cleared Browser Re-Login")
        recovered = fresh_browser.get("/api/dashboard?account_id=ACC_LIVE")["json"]["trades"]
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0]["symbol"], "XSP")
        self.assertEqual(recovered[0]["remaining_sets"], "4")

        # 3. Verify PostgreSQL fail-closed behavior (503 when configured without reachable Postgres — NEVER falls back!)
        os.environ["WORKBENCH_STORAGE_BACKEND"] = "postgres"
        os.environ["DATABASE_URL"] = ""
        r_503 = fresh_browser.get("/api/dashboard?account_id=ACC_LIVE")
        self.assertEqual(r_503["status"], 503)
        os.environ["WORKBENCH_STORAGE_BACKEND"] = "sqlite_isolated"

        # 4. Audit PostgreSQL migration SQL for mandatory RLS & LOCAL_ exclusion
        sql = get_migration_sql()
        self.assertIn("ENABLE ROW LEVEL SECURITY", sql)
        self.assertIn("FORCE ROW LEVEL SECURITY", sql)
        self.assertIn("app.current_user_id", sql)
        self.assertIn("NOT LIKE 'LOCAL_%'", sql)


if __name__ == "__main__":
    unittest.main()
