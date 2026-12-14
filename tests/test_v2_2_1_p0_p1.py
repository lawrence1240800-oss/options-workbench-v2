from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Optional

from backend.db import init_db
from backend.ledger import create_account, open_trade, preview_close_trade
from backend.main import app
from backend.money import default_future_expiry_ny


class _Resp:
    def __init__(self, status_code: int, body: bytes):
        self.status_code = status_code
        self.body = body

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


class _ASGIHelper:
    def post(self, path: str, json_body: Dict[str, Any]) -> _Resp:
        body_bytes = json.dumps(json_body).encode("utf-8")
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "https",
            "path": path,
            "raw_path": path.encode("latin-1"),
            "query_string": b"",
            "headers": [(b"host", b"testserver"), (b"content-type", b"application/json")],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 443),
        }
        sent = False
        status_code = 500
        chunks = []

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body_bytes, "more_body": False}
            return {"type": "http.disconnect"}

        async def send(msg):
            nonlocal status_code
            if msg["type"] == "http.response.start":
                status_code = msg["status"]
            elif msg["type"] == "http.response.body":
                chunks.append(msg.get("body", b""))

        asyncio.run(app(scope, receive, send))
        return _Resp(status_code, b"".join(chunks))


class TestV221P0AndP1(unittest.TestCase):
    def setUp(self):
        self.exp = default_future_expiry_ny(40)
        self.client = _ASGIHelper()

    def _oc(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        r = self.client.post("/api/order-check", payload)
        self.assertEqual(r.status_code, 200, r.body.decode("utf-8", errors="ignore"))
        return r.json()

    # ---------- P0: Actual Risk vs Simulated Full-Stock Assumption Separation ----------

    def test_P0_A03_actual_unbounded_risk_separated_from_simulated_9800(self):
        """A03: NVDA 100 sh @ $100 + Sell 1 105C Credit $2 + verified 50 -> actual shortfall 50 unbounded headline; $9,800 strictly in simulated assumption."""
        base = {
            "intended_strategy": "L7_COVERED_CALL",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "STOCK", "symbol": "NVDA", "right": "STOCK", "strike": "100", "side": "BUY", "open_action": "BUY", "ratio": "100", "multiplier": "1"},
                {"asset_class": "OPTION", "symbol": "NVDA", "expiry": self.exp, "right": "CALL", "strike": "105", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
            "verified_stock_shares": "50",
        }
        r = self._oc(base)
        self.assertNotEqual(r["safety"]["level"], "GREEN")

        ar = r["payoff"]["actual_risk_summary"]
        self.assertTrue(ar["has_actual_shortfall"])
        self.assertEqual(ar["shortfall_shares"], "50")
        self.assertEqual(ar["verified_shares"], "50")
        self.assertTrue(ar["actual_upside_unbounded"])
        self.assertEqual(
            ar["headline"],
            "實際欠 50 股。假如只持有已核實嘅 50 股，股價愈升，未覆蓋部分虧損愈大，理論上無上限",
        )

        # $9,800 MUST live inside simulated_full_stock_assumption, NOT disguised as actual max loss or option-only risk!
        sim = r["payoff"]["simulated_full_stock_assumption"]
        self.assertTrue(sim["is_assumption"])
        self.assertEqual(sim["assumed_stock_shares"], "100")
        self.assertEqual(sim["max_gross_loss"], "9800.00")
        self.assertEqual(sim["max_gross_profit"], "700.00")

        # Take-profit option-only summary MUST NOT mix $9,800 into option-only max potential loss
        ls = r["take_profit"]["live_summary"]
        self.assertTrue(ls["option_only_scope"])
        self.assertIsNone(ls["max_potential_loss"])
        self.assertEqual(ls["stock_combo_simulated_max_loss"], "9800.00")

        # Toggle verified to 100 -> shortfall disappears and GREEN restored; toggle back to 50 -> immediately reappears!
        r_ok = self._oc({**base, "verified_stock_shares": "100"})
        self.assertEqual(r_ok["safety"]["level"], "GREEN")
        self.assertFalse(r_ok["payoff"]["actual_risk_summary"]["has_actual_shortfall"])

        r_back = self._oc({**base, "verified_stock_shares": "50"})
        self.assertNotEqual(r_back["safety"]["level"], "GREEN")
        self.assertTrue(r_back["payoff"]["actual_risk_summary"]["has_actual_shortfall"])

    def test_P0_A05_two_sets_verified_100_actual_unbounded_vs_simulated_19400(self):
        """A05: Per-set 100 sh @ $100 + Sell 1 110C Credit $3, 2 sets, verified 100 -> actual shortfall 100 unbounded; $19,400 only in simulated assumption."""
        r = self._oc({
            "intended_strategy": "L7_COVERED_CALL",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "STOCK", "symbol": "NVDA", "right": "STOCK", "strike": "100", "side": "BUY", "open_action": "BUY", "ratio": "100", "multiplier": "1"},
                {"asset_class": "OPTION", "symbol": "NVDA", "expiry": self.exp, "right": "CALL", "strike": "110", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "3.00",
            "sets": "2",
            "multiplier": "100",
            "total_fees": "0",
            "verified_stock_shares": "100",
        })
        self.assertNotEqual(r["safety"]["level"], "GREEN")
        ar = r["payoff"]["actual_risk_summary"]
        self.assertTrue(ar["has_actual_shortfall"])
        self.assertEqual(ar["shortfall_shares"], "100")
        self.assertEqual(ar["verified_shares"], "100")
        self.assertEqual(
            ar["headline"],
            "實際欠 100 股。假如只持有已核實嘅 100 股，股價愈升，未覆蓋部分虧損愈大，理論上無上限",
        )
        sim = r["payoff"]["simulated_full_stock_assumption"]
        self.assertEqual(sim["assumed_stock_shares"], "200")
        self.assertEqual(sim["max_gross_loss"], "19400.00")

    def test_P0_unverified_not_treated_as_zero_and_A10_option_tp_separated_from_19800(self):
        """Blank verified shares must be UNVERIFIED (not 0 shares); A10 option TP must separate $19,800 stock combo max loss."""
        r_unv = self._oc({
            "intended_strategy": "L7_COVERED_CALL",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "STOCK", "symbol": "NVDA", "right": "STOCK", "strike": "100", "side": "BUY", "open_action": "BUY", "ratio": "100", "multiplier": "1"},
                {"asset_class": "OPTION", "symbol": "NVDA", "expiry": self.exp, "right": "CALL", "strike": "105", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
            "verified_stock_shares": None,
        })
        self.assertEqual(r_unv["payoff"]["actual_risk_summary"]["verification_status"], "UNVERIFIED")
        self.assertFalse(r_unv["payoff"]["actual_risk_summary"]["has_actual_shortfall"])

        r_a10 = self._oc({
            "intended_strategy": "MC_FULL_MEAL",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "STOCK", "symbol": "NVDA", "right": "STOCK", "strike": "100", "side": "BUY", "open_action": "BUY", "ratio": "200", "multiplier": "1"},
                {"asset_class": "OPTION", "symbol": "NVDA", "expiry": self.exp, "right": "CALL", "strike": "105", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
            "verified_stock_shares": "200",
        })
        ls = r_a10["take_profit"]["live_summary"]
        self.assertTrue(ls["option_only_scope"])
        self.assertIsNone(ls["max_potential_loss"])
        self.assertEqual(ls["stock_combo_simulated_max_loss"], "19800.00")

    # ---------- P1: Per-Leg Closing Quantities, Expiry, Symbol, Action & Combo Summary ----------

    def test_P1_A12_personal_2_1_closing_legs_1_set_and_2_sets(self):
        """A12: 2 Short 155P + 1 Short 155C -> 1 set: BTC 155P x 2, BTC 155C x 1; 2 sets: BTC 155P x 4, BTC 155C x 2."""
        legs = [
            {"asset_class": "OPTION", "symbol": "NVDA", "expiry": self.exp, "right": "PUT", "strike": "155", "side": "SELL", "open_action": "STO", "ratio": "2", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "NVDA", "expiry": self.exp, "right": "CALL", "strike": "155", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
        ]
        r1 = self._oc({
            "intended_strategy": "PERSONAL_MC_2_1", "mode": "NEW_TRADE", "legs": legs,
            "net_type": "CREDIT", "price": "5.00", "sets": "1", "multiplier": "100", "total_fees": "0", "verified_stock_shares": "0",
        })
        cl1 = r1["take_profit"]["closing_legs"]
        self.assertEqual(len(cl1), 2)
        self.assertEqual(cl1[0]["total_contracts"], 2)
        self.assertEqual(cl1[0]["close_action"], "BTC")
        self.assertEqual(cl1[0]["symbol"], "NVDA")
        self.assertEqual(cl1[0]["expiry"], self.exp)
        self.assertIn("BTC 155P × 2 張", cl1[0]["label"])
        self.assertEqual(cl1[1]["total_contracts"], 1)
        self.assertIn("BTC 155C × 1 張", cl1[1]["label"])
        self.assertTrue(r1["take_profit"]["combo_close_summary"]["is_single_combo_order"])

        r2 = self._oc({
            "intended_strategy": "PERSONAL_MC_2_1", "mode": "NEW_TRADE", "legs": legs,
            "net_type": "CREDIT", "price": "5.00", "sets": "2", "multiplier": "100", "total_fees": "0", "verified_stock_shares": "0",
        })
        cl2 = r2["take_profit"]["closing_legs"]
        self.assertEqual(cl2[0]["total_contracts"], 4)
        self.assertIn("BTC 155P × 4 張", cl2[0]["label"])
        self.assertEqual(cl2[1]["total_contracts"], 2)
        self.assertIn("BTC 155C × 2 張", cl2[1]["label"])

    def test_P1_A09_xsp_2_sets_closing_legs(self):
        """A09: XSP Sell 100P / Buy 95P x 2 sets -> BTC 100P x 2, STC 95P x 2."""
        r = self._oc({
            "intended_strategy": "S04",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "OPTION", "symbol": "XSP", "expiry": self.exp, "right": "PUT", "strike": "100", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
                {"asset_class": "OPTION", "symbol": "XSP", "expiry": self.exp, "right": "PUT", "strike": "95", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "1.00",
            "sets": "2",
            "multiplier": "100",
            "total_fees": "4.00",
            "tick_size": "0.01",
            "include_fees_in_tp": True,
            "target_net_profit_dollars": "120",
        })
        cl = r["take_profit"]["closing_legs"]
        self.assertEqual(cl[0]["total_contracts"], 2)
        self.assertEqual(cl[0]["close_action"], "BTC")
        self.assertIn("BTC 100P × 2 張", cl[0]["label"])
        self.assertEqual(cl[1]["total_contracts"], 2)
        self.assertEqual(cl[1]["close_action"], "STC")
        self.assertIn("STC 95P × 2 張", cl[1]["label"])
        self.assertEqual(r["take_profit"]["custom_net_profit_target"]["limit_price_per_share"], "0.38")

    def test_P1_A10_mc_full_meal_close_call_only_retains_200_shares_no_sell_stock(self):
        """A10: 麥記全餐 200 shares + 1 Call -> BTC 1 Call, retains 200 shares, zero sell-stock leg generated."""
        r = self._oc({
            "intended_strategy": "MC_FULL_MEAL",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "STOCK", "symbol": "NVDA", "right": "STOCK", "strike": "100", "side": "BUY", "open_action": "BUY", "ratio": "200", "multiplier": "1"},
                {"asset_class": "OPTION", "symbol": "NVDA", "expiry": self.exp, "right": "CALL", "strike": "105", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
            "verified_stock_shares": "200",
        })
        cl = r["take_profit"]["closing_legs"]
        self.assertEqual(len(cl), 1)
        self.assertEqual(cl[0]["right"], "CALL")
        self.assertEqual(cl[0]["close_action"], "BTC")
        self.assertEqual(cl[0]["total_contracts"], 1)
        cs = r["take_profit"]["combo_close_summary"]
        self.assertEqual(cs["retained_stock_shares"], 200)
        self.assertIn("保留", cs["retained_stock_note"])
        self.assertIn("200", cs["retained_stock_note"])
        self.assertIn("不產生賣股", cs["retained_stock_note"])

    def test_P1_recorded_position_partial_close_preview_uses_actual_close_qty_not_doubled(self):
        """Recorded position close preview computes per-leg contracts from chosen close_qty (capped at remaining_qty), never multiplying sets twice."""
        with tempfile.TemporaryDirectory() as td:
            conn = init_db(Path(td) / "test.db")
            try:
                acc = create_account(conn, "QA", mode="DEMO", opening_cash=Decimal("20000"))
                legs = [
                    {"asset_class": "OPTION", "symbol": "XSP", "expiry": self.exp, "right": "PUT", "strike": "100", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
                    {"asset_class": "OPTION", "symbol": "XSP", "expiry": self.exp, "right": "PUT", "strike": "95", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
                ]
                tr = open_trade(conn, acc["id"], "XSP", legs, "CREDIT", Decimal("1.00"), sets=Decimal("2"), total_fees=Decimal("2.00"))
                p1 = preview_close_trade(conn, tr["trade_id"], close_qty=Decimal("1"), close_price=Decimal("0.40"), close_fees=Decimal("1.00"))
                self.assertEqual(len(p1["closing_legs"]), 2)
                self.assertEqual(p1["closing_legs"][0]["total_contracts"], 1)
                self.assertEqual(p1["closing_legs"][0]["close_action"], "BTC")
                self.assertEqual(p1["closing_legs"][1]["total_contracts"], 1)
                self.assertEqual(p1["closing_legs"][1]["close_action"], "STC")

                # Partial close exceeding remaining qty (3 > 2) -> blocked by over_close_warning!
                p_over = preview_close_trade(conn, tr["trade_id"], close_qty=Decimal("3"), close_price=Decimal("0.40"), close_fees=Decimal("1.00"))
                self.assertIsNotNone(p_over["over_close_warning"])
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
