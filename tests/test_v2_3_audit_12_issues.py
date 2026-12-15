"""V2.3.0 Audit 12-Issue Regression & Verification Suite.

Covers Issues 02–12 at the calculation / parser / API engine level (Issue 01 & 05 DOM focus/stale
interactions are additionally verified end-to-end in the real browser locally and on Render).
"""
from __future__ import annotations

import asyncio
import json
import unittest
from decimal import Decimal
from typing import Any, Dict, Optional

from backend.main import app


class _ASGIHelper:
    def request(self, method: str, path: str, json_body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        raw = json.dumps(json_body).encode("utf-8") if json_body is not None else b""
        headers = [(b"content-type", b"application/json")] if json_body is not None else []

        async def _run():
            status = 500
            chunks = []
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
                elif msg["type"] == "http.response.body":
                    chunks.append(msg.get("body", b""))

            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": method,
                "scheme": "http",
                "path": path.split("?", 1)[0],
                "query_string": path.split("?", 1)[1].encode("utf-8") if "?" in path else b"",
                "headers": headers,
            }
            await app(scope, receive, send)
            body_text = b"".join(chunks).decode("utf-8")
            try:
                parsed = json.loads(body_text) if body_text else None
            except Exception:
                parsed = body_text
            return {"status": status, "json": parsed}

        return asyncio.run(_run())

    def post(self, path: str, json_body: Dict[str, Any]) -> Dict[str, Any]:
        return self.request("POST", path, json_body)

    def get(self, path: str) -> Dict[str, Any]:
        return self.request("GET", path)


class TestV23Audit12Issues(unittest.TestCase):
    def setUp(self) -> None:
        self.client = _ASGIHelper()
        self.exp = "2027-01-15"
        self.far_exp = "2028-01-21"

    # ---- Issue 02: 麥記全餐 actual deliverable remaining shares & reserve floor ----
    def test_issue_02_mc_full_meal_actual_remaining_and_floor_100_150_200_blank(self) -> None:
        base_legs = [
            {"asset_class": "STOCK", "symbol": "NVDA", "right": "STOCK", "side": "BUY", "strike": "100", "ratio": "200", "multiplier": "1"},
            {"asset_class": "OPTION", "symbol": "NVDA", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "105", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
        ]
        for verified, exp_rem, exp_short, exp_breach in (
            ("100", "0", "100", True),
            ("150", "50", "50", True),
            ("200", "100", "0", False),
            (None, None, None, False),
        ):
            r = self.client.post("/api/order-check", {
                "intended_strategy": "MC_FULL_MEAL",
                "symbol": "NVDA",
                "legs": base_legs,
                "net_type": "CREDIT",
                "price": "2.00",
                "sets": "1",
                "multiplier": "100",
                "total_fees": "0",
                "verified_stock_shares": verified,
                "reserve_shares_floor": "100",
            })
            self.assertEqual(r["status"], 200)
            data = r["json"]
            mc = data["payoff"]["mc_breakdown"]
            self.assertEqual(mc["actual_shares_if_call_assigned"], exp_rem)
            self.assertEqual(mc["actual_floor_shortfall"], exp_short)
            self.assertEqual(mc["actual_breaches_reserve_floor"], exp_breach)
            if exp_breach:
                self.assertNotEqual(data["safety"]["level"], "GREEN")
            # Closing Call only must NOT falsely say "保留現有 200 股" when verified is 100/150/blank
            ret_note = data["take_profit"]["combo_close_summary"]["retained_stock_note"] or ""
            if verified in ("100", "150", None):
                self.assertNotIn("保留現有 200 股", ret_note)

    # ---- Issue 03: Multi-leg English OCR parser + Dec31'26 date + no Bid/Ask/Last as fill ----
    def test_issue_03_ocr_multi_leg_dec31_26_and_incomplete_block(self) -> None:
        sample = (
            "NVDA Dec31'26 155/145 Bull Put\n"
            "Sell 1 Dec31'26 155 Put (100)\n"
            "Buy 1 Dec31'26 145 Put (100)\n"
            "Bid 8.00 Ask 11.95 Last 8.70"
        )
        r = self.client.post("/api/ocr/parse-text", {"raw_text": sample, "broker_hint": "IBKR"})
        self.assertEqual(r["status"], 200)
        d_out = r["json"]
        self.assertEqual(d_out["fields"]["symbol"], "NVDA")
        self.assertEqual(d_out["fields"]["expiry"], "2026-12-31")
        self.assertIsNone(d_out["fields"]["average_price"])  # NEVER use Bid/Ask/Last as fill!
        self.assertEqual(d_out["fields"]["bid"], "8.00")
        self.assertEqual(d_out["fields"]["ask"], "11.95")
        self.assertEqual(d_out["fields"]["last"], "8.70")
        legs = d_out["legs"]
        self.assertEqual(len(legs), 2)
        self.assertEqual(legs[0]["side"], "SELL")
        self.assertEqual(legs[0]["strike"], "155")
        self.assertEqual(legs[0]["expiry"], "2026-12-31")
        self.assertEqual(legs[1]["side"], "BUY")
        self.assertEqual(legs[1]["strike"], "145")
        self.assertEqual(legs[1]["expiry"], "2026-12-31")
        self.assertTrue(d_out["complete_combo"])
        self.assertTrue(d_out["can_apply"])

        # Incomplete multi-leg (header says 155/145 Bull Put, only 1 leg line present) -> MUST block applying single leg!
        incomplete = (
            "NVDA Dec31'26 155/145 Bull Put\n"
            "Sell 1 Dec31'26 155 Put (100)\n"
            "Bid 8.00 Ask 11.95 Last 8.70"
        )
        r2 = self.client.post("/api/ocr/parse-text", {"raw_text": incomplete, "broker_hint": "IBKR"})
        self.assertEqual(r2["status"], 200)
        d2 = r2["json"]
        self.assertFalse(d2["complete_combo"])
        self.assertFalse(d2["can_apply"])
        self.assertTrue(bool(d2.get("incomplete_warning")))

    # ---- Issue 04: Strict required field validation (no silent defaults, reject 1.5 sets, blank expiry/strike/ratio) ----
    def test_issue_04_strict_required_field_validation(self) -> None:
        base_legs = [
            {"asset_class": "OPTION", "symbol": "XSP", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "100", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "XSP", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "95", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
        ]

        # 1) Empty symbol
        r_sym = self.client.post("/api/order-check", {
            "symbol": "",
            "legs": [{**l, "symbol": ""} for l in base_legs],
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
        })
        self.assertEqual(r_sym["status"], 200)
        self.assertTrue(r_sym["json"]["calculation_blocked"])
        self.assertEqual(r_sym["json"]["safety"]["level"], "RED")

        # 2) Fractional sets = 1.5 -> blocked!
        r_frac = self.client.post("/api/order-check", {
            "symbol": "XSP",
            "legs": base_legs,
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1.5",
            "multiplier": "100",
        })
        self.assertEqual(r_frac["status"], 200)
        self.assertTrue(r_frac["json"]["calculation_blocked"])
        self.assertEqual(r_frac["json"]["safety"]["level"], "RED")

        # 3) Blank leg 2 expiry -> blocked (NO $300 loss or $1 TP)!
        legs_no_exp = [base_legs[0], {**base_legs[1], "expiry": ""}]
        r_exp = self.client.post("/api/order-check", {
            "symbol": "XSP",
            "legs": legs_no_exp,
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
        })
        self.assertEqual(r_exp["status"], 200)
        self.assertTrue(r_exp["json"]["calculation_blocked"])
        self.assertIsNone(r_exp["json"]["payoff"]["max_gross_loss"])
        self.assertTrue(r_exp["json"]["take_profit"]["blocked"])

        # 4) Blank strike / ratio -> Cantonese validation error (NOT raw English "Missing decimal value")
        legs_no_strike = [{**base_legs[0], "strike": ""}, base_legs[1]]
        r_k = self.client.post("/api/order-check", {
            "symbol": "XSP",
            "legs": legs_no_strike,
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
        })
        self.assertEqual(r_k["status"], 200)
        self.assertTrue(r_k["json"]["calculation_blocked"])
        self.assertNotIn("Missing decimal value", json.dumps(r_k["json"], ensure_ascii=False))
        self.assertIn("第 1 腿", json.dumps(r_k["json"], ensure_ascii=False))

    # ---- Issue 05: Out-of-width current close price pauses live target/P&L and revokes GREEN ----
    def test_issue_05_close_price_exceeding_width_pauses_and_warns(self) -> None:
        legs = [
            {"asset_class": "OPTION", "symbol": "NVDA", "right": "CALL", "side": "BUY", "open_action": "BTO", "strike": "100", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "NVDA", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "105", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
        ]
        r = self.client.post("/api/order-check", {
            "symbol": "NVDA",
            "legs": legs,
            "net_type": "DEBIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "current_close_price": "7.00",  # > width $5!
        })
        self.assertEqual(r["status"], 200)
        data = r["json"]
        self.assertNotEqual(data["safety"]["level"], "GREEN")
        ls = data["take_profit"]["live_summary"]
        self.assertTrue(ls["current_close_price_invalid"])
        self.assertIsNone(ls["current_gross_pnl"])
        self.assertIsNone(ls["current_net_pnl"])

    # ---- Issue 06: Standard XSP strictly PM cash-settled -> AM blocked ----
    def test_issue_06_xsp_blocks_am_settlement(self) -> None:
        legs = [
            {"asset_class": "OPTION", "symbol": "XSP", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "100", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "XSP", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "95", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
        ]
        r = self.client.post("/api/order-check", {
            "symbol": "XSP",
            "legs": legs,
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "settlement_session": "AM",
        })
        self.assertEqual(r["status"], 200)
        data = r["json"]
        self.assertTrue(data["calculation_blocked"])
        self.assertEqual(data["safety"]["level"], "RED")

    # ---- Issue 07: Multi-expiry disables fixed TP/limits + earlier-expiring protection gap ----
    def test_issue_07_multi_expiry_disables_fixed_tp_and_flags_protection_gap(self) -> None:
        # 1) S05 Call Diagonal / PMCC: Buy 80C 2028-01-21, Sell 110C 2027-01-15, Debit $2
        legs_s05 = [
            {"asset_class": "OPTION", "symbol": "NVDA", "right": "CALL", "side": "BUY", "open_action": "BTO", "strike": "80", "expiry": self.far_exp, "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "NVDA", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "110", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
        ]
        r1 = self.client.post("/api/order-check", {
            "symbol": "NVDA",
            "legs": legs_s05,
            "net_type": "DEBIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
        })
        d1 = r1["json"]
        self.assertTrue(d1["payoff"]["is_multi_expiry"])
        self.assertIsNone(d1["payoff"]["max_gross_profit"])
        self.assertTrue(d1["take_profit"]["blocked"])
        self.assertEqual(d1["take_profit"]["targets"], [])
        self.assertEqual(len(d1["take_profit"]["closing_legs"]), 2)

        # 2) Bear Call with earlier-expiring protective Long Call (Buy 105C 2027-01-08 < Sell 100C 2027-01-15)
        legs_gap = [
            {"asset_class": "OPTION", "symbol": "NVDA", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "100", "expiry": "2027-01-15", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "NVDA", "right": "CALL", "side": "BUY", "open_action": "BTO", "strike": "105", "expiry": "2027-01-08", "ratio": "1", "multiplier": "100"},
        ]
        r2 = self.client.post("/api/order-check", {
            "symbol": "NVDA",
            "legs": legs_gap,
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
        })
        d2 = r2["json"]
        self.assertTrue(d2["payoff"]["is_multi_expiry"])
        self.assertEqual(d2["payoff"]["recognized"]["coverage"]["protective_long_call_shares"], "0")
        self.assertTrue(d2["payoff"]["recognized"]["coverage"]["protection_gap_warning"])
        self.assertTrue(d2["payoff"]["has_actual_unbounded_loss"])
        self.assertIsNone(d2["payoff"]["max_gross_loss"])
        self.assertTrue(d2["take_profit"]["blocked"])
        self.assertNotEqual(d2["safety"]["level"], "GREEN")

    # ---- Issue 08: S13 Collar close scope consistency ----
    def test_issue_08_collar_close_scope_call_only_vs_all_options(self) -> None:
        legs_collar = [
            {"asset_class": "STOCK", "symbol": "NVDA", "right": "STOCK", "side": "BUY", "strike": "100", "ratio": "100", "multiplier": "1"},
            {"asset_class": "OPTION", "symbol": "NVDA", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "95", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "NVDA", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "110", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
        ]
        # Mode 1: BUY_BACK_CALL_ONLY -> ONLY Call leg, keeps Put & Stock
        r_call = self.client.post("/api/order-check", {
            "symbol": "NVDA",
            "legs": legs_collar,
            "net_type": "DEBIT",
            "price": "1.00",
            "sets": "1",
            "multiplier": "100",
            "verified_stock_shares": "100",
            "collar_close_mode": "BUY_BACK_CALL_ONLY",
        })
        tp_call = r_call["json"]["take_profit"]
        self.assertEqual(len(tp_call["closing_legs"]), 1)
        self.assertEqual(tp_call["closing_legs"][0]["right"], "CALL")
        self.assertEqual(tp_call["closing_legs"][0]["close_action"], "BTC")
        self.assertIn("保留", tp_call["target_scope_label"])

        # Mode 2: CLOSE_ALL_OPTIONS -> BOTH Put & Call legs, warns losing Put protection, keeps Stock
        r_all = self.client.post("/api/order-check", {
            "symbol": "NVDA",
            "legs": legs_collar,
            "net_type": "DEBIT",
            "price": "1.00",
            "sets": "1",
            "multiplier": "100",
            "verified_stock_shares": "100",
            "collar_close_mode": "CLOSE_ALL_OPTIONS",
        })
        tp_all = r_all["json"]["take_profit"]
        self.assertEqual(len(tp_all["closing_legs"]), 2)
        self.assertIn("失去", tp_all["combo_close_summary"]["collar_protection_warning"])

    # ---- Issue 09: Recomputed estimated net profit from tick-rounded limit price ($126 vs $120 target) ----
    def test_issue_09_custom_target_recomputes_est_net_from_rounded_limit(self) -> None:
        # Credit $1, 2 sets, fees $4, Tick $0.05, Target net $120 -> limit $0.35, total -$70, est net $126!
        legs_c = [
            {"asset_class": "OPTION", "symbol": "XSP", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "100", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "XSP", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "95", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
        ]
        rc = self.client.post("/api/order-check", {
            "symbol": "XSP",
            "legs": legs_c,
            "net_type": "CREDIT",
            "price": "1.00",
            "sets": "2",
            "multiplier": "100",
            "total_fees": "4.00",
            "include_fees_in_tp": True,
            "tick_size": "0.05",
            "target_net_profit_dollars": "120",
        })
        cust_c = rc["json"]["take_profit"]["custom_net_profit_target"]
        self.assertEqual(cust_c["target_net_profit"], "120.00")
        self.assertEqual(cust_c["limit_price_per_share"], "0.35")
        self.assertEqual(cust_c["total_close_cashflow"], "-70.00")
        self.assertEqual(cust_c["est_net_pnl_at_limit"], "126.00")

        # Debit $2, 2 sets, fees $4, Tick $0.05, Target net $120 -> limit $2.65, total +$530, est net $126!
        legs_d = [
            {"asset_class": "OPTION", "symbol": "XSP", "right": "CALL", "side": "BUY", "open_action": "BTO", "strike": "100", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "XSP", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "105", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
        ]
        rd = self.client.post("/api/order-check", {
            "symbol": "XSP",
            "legs": legs_d,
            "net_type": "DEBIT",
            "price": "2.00",
            "sets": "2",
            "multiplier": "100",
            "total_fees": "4.00",
            "include_fees_in_tp": True,
            "tick_size": "0.05",
            "target_net_profit_dollars": "120",
        })
        cust_d = rd["json"]["take_profit"]["custom_net_profit_target"]
        self.assertEqual(cust_d["target_net_profit"], "120.00")
        self.assertEqual(cust_d["limit_price_per_share"], "2.65")
        self.assertEqual(cust_d["total_close_cashflow"], "530.00")
        self.assertEqual(cust_d["est_net_pnl_at_limit"], "126.00")

    # ---- Issue 10: Explicit Gross % vs Net % and denominator label ----
    def test_issue_10_gross_vs_net_profit_pct_and_denominator(self) -> None:
        # Credit $1, 2 sets ($200), fees $4, current close $0.38 -> gross $124 (62.00%), net $120 (60.00%)
        legs_c = [
            {"asset_class": "OPTION", "symbol": "XSP", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "100", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "XSP", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "95", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
        ]
        rc = self.client.post("/api/order-check", {
            "symbol": "XSP",
            "legs": legs_c,
            "net_type": "CREDIT",
            "price": "1.00",
            "sets": "2",
            "multiplier": "100",
            "total_fees": "4.00",
            "current_close_price": "0.38",
        })
        lsc = rc["json"]["take_profit"]["live_summary"]
        self.assertEqual(lsc["current_gross_pnl"], "124.00")
        self.assertEqual(lsc["current_net_pnl"], "120.00")
        self.assertEqual(lsc["current_gross_profit_pct"], "62.00")
        self.assertEqual(lsc["current_net_profit_pct"], "60.00")
        self.assertIn("200.00", lsc["profit_pct_denominator_label"])

        # S03 Debit $2 (width 5, 2 sets -> max gross $600), fees $4, close $2.62 -> gross $124 (20.67%), net $120 (20.00%)
        legs_d = [
            {"asset_class": "OPTION", "symbol": "XSP", "right": "CALL", "side": "BUY", "open_action": "BTO", "strike": "100", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "XSP", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "105", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
        ]
        rd = self.client.post("/api/order-check", {
            "symbol": "XSP",
            "legs": legs_d,
            "net_type": "DEBIT",
            "price": "2.00",
            "sets": "2",
            "multiplier": "100",
            "total_fees": "4.00",
            "debit_mode": "MAX_PROFIT_PCT",
            "current_close_price": "2.62",
        })
        lsd = rd["json"]["take_profit"]["live_summary"]
        self.assertEqual(lsd["current_gross_profit_pct"], "20.67")
        self.assertEqual(lsd["current_net_profit_pct"], "20.00")
        self.assertIn("600.00", lsd["profit_pct_denominator_label"])

    # ---- Issue 11: Long Call custom dollar target in Mode B + Long Put finite max profit $9,800 (50% = $51) ----
    def test_issue_11_long_call_custom_target_and_long_put_50pct_51(self) -> None:
        # S01 Long Call Debit $2, Mode B, custom target $120 -> $3.20
        r_call = self.client.post("/api/order-check", {
            "symbol": "NVDA",
            "legs": [{"asset_class": "OPTION", "symbol": "NVDA", "right": "CALL", "side": "BUY", "open_action": "BTO", "strike": "100", "expiry": self.exp, "ratio": "1", "multiplier": "100"}],
            "net_type": "DEBIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "debit_mode": "MAX_PROFIT_PCT",
            "target_net_profit_dollars": "120",
        })
        cust = r_call["json"]["take_profit"]["custom_net_profit_target"]
        self.assertIsNotNone(cust)
        self.assertEqual(cust["limit_price_per_share"], "3.20")
        self.assertEqual(cust["est_net_pnl_at_limit"], "120.00")

        # S06 Long 100P Debit $2 -> max gross profit $9,800, Mode B 50% = $51.00!
        r_put = self.client.post("/api/order-check", {
            "symbol": "NVDA",
            "legs": [{"asset_class": "OPTION", "symbol": "NVDA", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "100", "expiry": self.exp, "ratio": "1", "multiplier": "100"}],
            "net_type": "DEBIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "debit_mode": "MAX_PROFIT_PCT",
            "target_pcts": ["50"],
        })
        tp_put = r_put["json"]["take_profit"]
        self.assertFalse(tp_put["unbounded_or_no_width"])
        self.assertEqual(tp_put["live_summary"]["remaining_max_gross_profit"], "9800.00")
        self.assertEqual(tp_put["targets"][0]["limit_price_per_share"], "51.00")

    # ---- Issue 12: Delta labeling (single-leg unit vs true multi-leg portfolio delta) ----
    def test_issue_12_delta_single_leg_vs_multi_leg_portfolio(self) -> None:
        # 1) Single-leg checks: S=100, K=100, DTE=365, IV=0.20, r=0
        legs_s04 = [
            {"asset_class": "OPTION", "symbol": "XSP", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "100", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "XSP", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "95", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
        ]
        # Only single-leg input provided for 2-leg S04 -> MUST NOT pretend it's portfolio delta!
        r_single_only = self.client.post("/api/order-check", {
            "symbol": "XSP",
            "legs": legs_s04,
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "2",
            "multiplier": "100",
            "greeks_input": {"right": "PUT", "side": "SELL", "spot": 100, "strike": 100, "dte": 365, "iv": 0.20, "rate": 0.0},
        })
        g1 = r_single_only["json"]["greeks"]
        self.assertEqual(g1["delta"], 0.4602)
        self.assertEqual(g1["scope"], "SINGLE_LEG_UNIT_ONLY")
        self.assertFalse(g1["portfolio_delta_available"])
        self.assertIsNone(g1["portfolio_delta"])

        # Complete per-leg inputs for 2-leg S04 (1 set vs 2 sets -> portfolio delta scales cleanly!)
        r_port_1 = self.client.post("/api/order-check", {
            "symbol": "XSP",
            "legs": legs_s04,
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "greeks_input": {
                "spot": 100,
                "dte": 365,
                "rate": 0.0,
                "leg_ivs": [0.20, 0.20],
            },
        })
        r_port_2 = self.client.post("/api/order-check", {
            "symbol": "XSP",
            "legs": legs_s04,
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "2",
            "multiplier": "100",
            "greeks_input": {
                "spot": 100,
                "dte": 365,
                "rate": 0.0,
                "leg_ivs": [0.20, 0.20],
            },
        })
        gp1 = r_port_1["json"]["greeks"]
        gp2 = r_port_2["json"]["greeks"]
        self.assertTrue(gp1["portfolio_delta_available"])
        self.assertTrue(gp2["portfolio_delta_available"])
        self.assertGreater(gp1["portfolio_delta"], 0)
        self.assertAlmostEqual(gp2["portfolio_delta"], gp1["portfolio_delta"] * 2, places=2)

    # ---- Retained Behaviors Check (Asymmetric S10 + Uncovered Call, CSP $10k/$20k) ----
    def test_retained_asymmetric_s10_and_extra_short_call_and_csp_cash(self) -> None:
        # S10 wings $5 / $10, Credit $2 -> Max Loss $800
        legs_ic = [
            {"asset_class": "OPTION", "symbol": "XSP", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "90", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "XSP", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "95", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "XSP", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "105", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "XSP", "right": "CALL", "side": "BUY", "open_action": "BTO", "strike": "115", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
        ]
        r_ic = self.client.post("/api/order-check", {
            "symbol": "XSP",
            "legs": legs_ic,
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
        })
        self.assertEqual(r_ic["json"]["payoff"]["max_gross_loss"], "800.00")

        # Add 1 extra uncovered Short Call -> unbounded upside risk!
        legs_ic_naked = legs_ic + [
            {"asset_class": "OPTION", "symbol": "XSP", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "120", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
        ]
        r_naked = self.client.post("/api/order-check", {
            "symbol": "XSP",
            "legs": legs_ic_naked,
            "net_type": "CREDIT",
            "price": "2.50",
            "sets": "1",
            "multiplier": "100",
        })
        self.assertTrue(r_naked["json"]["payoff"]["has_unbounded_loss"])
        self.assertIsNone(r_naked["json"]["payoff"]["max_gross_loss"])

        # CSP 100P -> 1 contract needs $10,000, 2 contracts need $20,000
        for sets_s, exp_cash in (("1", "10000.00"), ("2", "20000.00")):
            r_csp = self.client.post("/api/order-check", {
                "symbol": "NVDA",
                "legs": [{"asset_class": "OPTION", "symbol": "NVDA", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "100", "expiry": self.exp, "ratio": "1", "multiplier": "100"}],
                "net_type": "CREDIT",
                "price": "3.00",
                "sets": sets_s,
                "multiplier": "100",
            })
            self.assertEqual(r_csp["json"]["payoff"]["recognized"]["coverage"]["short_put_assignment_cash"], exp_cash)


if __name__ == "__main__":
    unittest.main()
