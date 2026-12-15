"""V2.3.1 Regression Suite for Issues A, B, D (and reference NVDA 155/145 Bull Put).

Issues C (stale OCR preview invalidation) and E (chart readout reset after render) are additionally
verified end-to-end in the real browser locally and on Render.
"""
from __future__ import annotations

import asyncio
import json
import unittest
from typing import Any, Dict, Optional

from backend.main import app


class _ASGIHelper:
    def post(self, path: str, json_body: Dict[str, Any]) -> Dict[str, Any]:
        raw = json.dumps(json_body).encode("utf-8")
        headers = [(b"content-type", b"application/json")]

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
                "method": "POST",
                "scheme": "http",
                "path": path,
                "query_string": b"",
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


class TestV231IssuesAToE(unittest.TestCase):
    def setUp(self) -> None:
        self.client = _ASGIHelper()
        self.exp = "2027-02-19"
        self.collar_legs = [
            {"asset_class": "STOCK", "symbol": "NVDA", "right": "STOCK", "side": "BUY", "strike": "100", "ratio": "100", "multiplier": "1"},
            {"asset_class": "OPTION", "symbol": "NVDA", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "95", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "NVDA", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "110", "expiry": self.exp, "ratio": "1", "multiplier": "100"},
        ]

    # ---- Issue A: S13 Collar BUY_BACK_CALL_ONLY unified close object + explicit per-leg Call credit ----
    def test_issue_A_collar_buy_back_call_only_without_call_entry_credit(self) -> None:
        """Without separate Short Call entry credit, MUST show BTC / Net Debit / -$80 buyback cost,
        and STOP computing single-leg ROI, P&L, or target limit prices (never Sell to Close / Net Credit!)."""
        r = self.client.post("/api/order-check", {
            "intended_strategy": "S13",
            "symbol": "NVDA",
            "legs": self.collar_legs,
            "net_type": "DEBIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
            "verified_stock_shares": "100",
            "collar_close_mode": "BUY_BACK_CALL_ONLY",
            "debit_mode": "COST_ROI",
            "target_pcts": ["60"],
            "target_net_profit_dollars": "120",
            "current_close_price": "0.80",
        })
        self.assertEqual(r["status"], 200)
        tp = r["json"]["take_profit"]
        self.assertIn("Buy to Close", tp["closing_action"])
        self.assertIn("Net Debit", tp["closing_action"])
        self.assertEqual(len(tp["closing_legs"]), 1)
        self.assertEqual(tp["closing_legs"][0]["close_action"], "BTC")
        self.assertEqual(tp["closing_legs"][0]["strike"], "110")
        cs = tp["combo_close_summary"]
        self.assertIn("淨付平倉", cs["close_cashflow_direction"])
        self.assertIn("Net Debit", cs["close_cashflow_direction"])
        self.assertTrue(tp["single_leg_entry_missing"])
        self.assertEqual(tp["targets"], [])
        self.assertIsNone(tp["custom_net_profit_target"])
        ls = tp["live_summary"]
        self.assertEqual(ls["current_close_price"], "0.80")
        self.assertEqual(ls["current_close_cashflow"], "-80.00")
        self.assertIsNone(ls["current_gross_pnl"])
        self.assertIsNone(ls["current_net_pnl"])

    def test_issue_A_collar_buy_back_call_only_with_call_entry_2_and_1(self) -> None:
        """With explicit Call entry credit $2 (Put $4 -> net debit $2), 60% = $0.80 (-$80, net +$120).
        With Call entry credit $1 (Put $3 -> net debit $2), 60% = $0.40 (-$40, net +$60)."""
        # Case 1: Call credit $2, Put debit $4
        r1 = self.client.post("/api/order-check", {
            "intended_strategy": "S13",
            "symbol": "NVDA",
            "legs": self.collar_legs,
            "net_type": "DEBIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
            "verified_stock_shares": "100",
            "collar_close_mode": "BUY_BACK_CALL_ONLY",
            "collar_short_call_entry_credit": "2.00",
            "collar_long_put_entry_debit": "4.00",
            "target_pcts": ["60"],
            "current_close_price": "0.80",
        })
        tp1 = r1["json"]["take_profit"]
        self.assertFalse(tp1["single_leg_entry_missing"])
        self.assertIn("Buy to Close", tp1["closing_action"])
        self.assertEqual(tp1["targets"][0]["limit_price_per_share"], "0.80")
        self.assertEqual(tp1["targets"][0]["total_close_cashflow"], "-80.00")
        self.assertEqual(tp1["targets"][0]["est_net_pnl_at_limit"], "120.00")
        self.assertEqual(tp1["live_summary"]["current_net_pnl"], "120.00")

        # Case 2: Call credit $1, Put debit $3 (SAME whole combo Net Debit $2!)
        r2 = self.client.post("/api/order-check", {
            "intended_strategy": "S13",
            "symbol": "NVDA",
            "legs": self.collar_legs,
            "net_type": "DEBIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
            "verified_stock_shares": "100",
            "collar_close_mode": "BUY_BACK_CALL_ONLY",
            "collar_short_call_entry_credit": "1.00",
            "collar_long_put_entry_debit": "3.00",
            "target_pcts": ["60"],
        })
        tp2 = r2["json"]["take_profit"]
        self.assertEqual(tp2["targets"][0]["limit_price_per_share"], "0.40")
        self.assertEqual(tp2["targets"][0]["total_close_cashflow"], "-40.00")
        self.assertEqual(tp2["targets"][0]["est_net_pnl_at_limit"], "60.00")

    def test_issue_A_collar_close_all_options_allows_direction_flip_and_two_leg_quotes(self) -> None:
        """CLOSE_ALL_OPTIONS must NOT blindly infer closing net direction solely from opening Net Debit!
        If current Put close is $0.50 and Call close is $3.00 -> closing 2-leg combo is Net Debit -$250!"""
        r = self.client.post("/api/order-check", {
            "intended_strategy": "S13",
            "symbol": "NVDA",
            "legs": self.collar_legs,
            "net_type": "DEBIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
            "verified_stock_shares": "100",
            "collar_close_mode": "CLOSE_ALL_OPTIONS",
            "collar_put_close_price": "0.50",
            "collar_call_close_price": "3.00",
        })
        tp = r["json"]["take_profit"]
        self.assertEqual(len(tp["closing_legs"]), 2)
        self.assertIn("失去", tp["combo_close_summary"]["collar_protection_warning"])
        self.assertIn("Net Debit", tp["combo_close_summary"]["close_cashflow_direction"])
        self.assertEqual(tp["live_summary"]["current_close_cashflow"], "-250.00")
        self.assertEqual(tp["live_summary"]["current_net_pnl"], "-450.00")

    # ---- Issue B: Curly apostrophes & impossible/ambiguous date guards ----
    def test_issue_B_curly_apostrophes_and_invalid_dates_and_multi_expiry_ocr(self) -> None:
        # Curly right apostrophe (U+2019), left apostrophe (U+2018), fullwidth (U+FF07)
        for apos in ("\u2019", "\u2018", "\uff07", "'"):
            sample = (
                f"NVDA Dec31{apos}26 155/145 Bull Put\n"
                f"Sell 1 Dec31{apos}26 155 Put (100)\n"
                f"Buy 1 Dec31{apos}26 145 Put (100)\n"
                "Bid 8.00 Ask 11.95 Last 8.70"
            )
            r = self.client.post("/api/ocr/parse-text", {"raw_text": sample, "broker_hint": "IBKR"})
            self.assertEqual(r["status"], 200)
            d_out = r["json"]
            self.assertEqual(d_out["fields"]["expiry"], "2026-12-31", f"Failed for apostrophe {apos!r}")
            self.assertEqual(len(d_out["legs"]), 2)
            self.assertEqual(d_out["legs"][0]["expiry"], "2026-12-31")
            self.assertEqual(d_out["legs"][1]["expiry"], "2026-12-31")
            self.assertIsNone(d_out["fields"]["average_price"])
            self.assertTrue(d_out["can_apply"])

        # Impossible calendar date (Feb 30) -> MUST block apply!
        bad_date = (
            "NVDA Feb30'26 155/145 Bull Put\n"
            "Sell 1 Feb30'26 155 Put (100)\n"
            "Buy 1 Feb30'26 145 Put (100)"
        )
        r_bad = self.client.post("/api/ocr/parse-text", {"raw_text": bad_date, "broker_hint": "IBKR"})
        self.assertFalse(r_bad["json"]["can_apply"])
        self.assertTrue(bool(r_bad["json"].get("incomplete_warning")))

        # Ambiguous numeric date (04/05/26) -> MUST block apply!
        amb_date = (
            "NVDA 04/05/26 155/145 Bull Put\n"
            "Sell 1 04/05/26 155 Put (100)\n"
            "Buy 1 04/05/26 145 Put (100)"
        )
        r_amb = self.client.post("/api/ocr/parse-text", {"raw_text": amb_date, "broker_hint": "IBKR"})
        self.assertFalse(r_amb["json"]["can_apply"])

        # Valid multi-expiry Calendar/Diagonal preserves each leg's own expiry!
        diag = (
            "NVDA Diagonal\n"
            "Buy 1 Jan21'28 80 Call (100)\n"
            "Sell 1 Feb19'27 110 Call (100)"
        )
        r_diag = self.client.post("/api/ocr/parse-text", {"raw_text": diag, "broker_hint": "IBKR"})
        self.assertEqual(r_diag["json"]["legs"][0]["expiry"], "2028-01-21")
        self.assertEqual(r_diag["json"]["legs"][1]["expiry"], "2027-02-19")
        self.assertTrue(r_diag["json"]["can_apply"])

    # ---- Issue D: Mixed multipliers (100) vs (50) blocked in OCR, Order Check & Trade Entry ----
    def test_issue_D_mixed_multipliers_blocked_in_ocr_and_order_check(self) -> None:
        mixed_ocr = (
            "NVDA Dec31'26 155/145 Bull Put\n"
            "Sell 1 Dec31'26 155 Put (100)\n"
            "Buy 1 Dec31'26 145 Put (50)"
        )
        r_ocr = self.client.post("/api/ocr/parse-text", {"raw_text": mixed_ocr, "broker_hint": "IBKR"})
        d_ocr = r_ocr["json"]
        self.assertTrue(d_ocr["multiplier_conflict"])
        self.assertFalse(d_ocr["can_apply"])
        self.assertIsNone(d_ocr["fields"]["multiplier"])
        self.assertEqual(d_ocr["legs"][0]["multiplier"], "100")
        self.assertEqual(d_ocr["legs"][1]["multiplier"], "50")

        # Directly submitting mixed-multiplier legs to /api/order-check MUST block standard spread & GREEN!
        r_oc = self.client.post("/api/order-check", {
            "intended_strategy": "S04",
            "symbol": "NVDA",
            "legs": [
                {"asset_class": "OPTION", "symbol": "NVDA", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "155", "expiry": "2026-12-31", "ratio": "1", "multiplier": "100"},
                {"asset_class": "OPTION", "symbol": "NVDA", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "145", "expiry": "2026-12-31", "ratio": "1", "multiplier": "50"},
            ],
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
            "mode": "HISTORICAL_REVIEW",
        })
        d_oc = r_oc["json"]
        self.assertTrue(d_oc["calculation_blocked"])
        self.assertEqual(d_oc["safety"]["level"], "RED")
        self.assertIsNone(d_oc["payoff"]["max_gross_loss"])
        self.assertTrue(d_oc["take_profit"]["blocked"])

        # Control group: NVDA 2026-12-31 Sell 155P (100) / Buy 145P (100), Credit $2, 1 set, 0 fees
        r_ok = self.client.post("/api/order-check", {
            "intended_strategy": "S04",
            "symbol": "NVDA",
            "legs": [
                {"asset_class": "OPTION", "symbol": "NVDA", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "155", "expiry": "2026-12-31", "ratio": "1", "multiplier": "100"},
                {"asset_class": "OPTION", "symbol": "NVDA", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "145", "expiry": "2026-12-31", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
            "target_pcts": ["50", "60", "70"],
            "mode": "HISTORICAL_REVIEW",
        })
        d_ok = r_ok["json"]
        self.assertFalse(d_ok["calculation_blocked"])
        self.assertEqual(d_ok["payoff"]["max_gross_profit"], "200.00")
        self.assertEqual(d_ok["payoff"]["max_gross_loss"], "800.00")
        targets = {t["target_pct"]: t for t in d_ok["take_profit"]["targets"]}
        self.assertEqual(targets["50.00"]["limit_price_per_share"], "1.00")
        self.assertEqual(targets["50.00"]["est_net_pnl_at_limit"], "100.00")
        self.assertEqual(targets["60.00"]["limit_price_per_share"], "0.80")
        self.assertEqual(targets["60.00"]["est_net_pnl_at_limit"], "120.00")
        self.assertEqual(targets["70.00"]["limit_price_per_share"], "0.60")
        self.assertEqual(targets["70.00"]["est_net_pnl_at_limit"], "140.00")


if __name__ == "__main__":
    unittest.main()
