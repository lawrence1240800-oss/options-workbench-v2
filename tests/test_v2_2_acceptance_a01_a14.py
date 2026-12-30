from __future__ import annotations

import asyncio
import json
import unittest
from decimal import Decimal
from typing import Any, Dict, Optional

from backend.db import init_db
from backend.ledger import create_account, open_trade
from backend.main import app
from backend.money import default_future_expiry_ny
from backend.payoff import compute_payoff, compute_take_profit
from backend.strategies import STRATEGY_BY_ID, recognize_strategy


class _Resp:
    def __init__(self, status_code: int, body: bytes):
        self.status_code = status_code
        self.body = body

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


class _ASGIHelper:
    def post(self, path: str, json_body: Dict[str, Any], headers: Optional[Dict[str, str]] = None) -> _Resp:
        body_bytes = json.dumps(json_body).encode("utf-8")
        hdrs = [(b"host", b"testserver"), (b"content-type", b"application/json")]
        for k, v in (headers or {}).items():
            hdrs.append((k.lower().encode("latin-1"), v.encode("latin-1")))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "https",
            "path": path,
            "raw_path": path.encode("latin-1"),
            "query_string": b"",
            "headers": hdrs,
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


class TestV22AcceptanceA01ToA14(unittest.TestCase):
    def setUp(self):
        self.exp = default_future_expiry_ny(40)
        self.far_exp = default_future_expiry_ny(90)
        self.client = _ASGIHelper()

    def _oc(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        r = self.client.post("/api/order-check", payload)
        self.assertEqual(r.status_code, 200, r.body.decode("utf-8", errors="ignore"))
        return r.json()

    def test_A01_covered_call_50_shares_no_double_count(self):
        """A01: Stock 50 shares + verified blank vs verified 50 + Sell 1 Call -> BOTH short 50 shares, NEVER green or fully covered."""
        base = {
            "intended_strategy": "L7_COVERED_CALL",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "STOCK", "symbol": "NVDA", "right": "STOCK", "strike": "100", "side": "BUY", "open_action": "BUY", "ratio": "50", "multiplier": "1"},
                {"asset_class": "OPTION", "symbol": "NVDA", "expiry": self.exp, "right": "CALL", "strike": "105", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
        }
        # Case 1: verified_stock_shares blank
        r1 = self._oc({**base, "verified_stock_shares": None})
        self.assertNotEqual(r1["safety"]["level"], "GREEN")
        self.assertEqual(r1["payoff"]["recognized"]["coverage"]["sim_shortfall_shares"], "50")
        self.assertTrue(r1["payoff"]["has_unbounded_loss"])
        self.assertNotIn("持股已覆蓋", " ".join(r1["payoff"]["recognized"]["warnings"]))

        # Case 2: same 50 shares entered into verified_stock_shares -> MUST NOT sum to 100!
        r2 = self._oc({**base, "verified_stock_shares": "50"})
        self.assertNotEqual(r2["safety"]["level"], "GREEN")
        self.assertNotEqual(r2["payoff"]["recognized"]["strategy_code"], "L7_COVERED_CALL")
        self.assertEqual(r2["payoff"]["recognized"]["coverage"]["sim_shortfall_shares"], "50")
        self.assertEqual(r2["payoff"]["recognized"]["coverage"]["actual_shortfall_shares"], "50")
        self.assertTrue(r2["payoff"]["has_unbounded_loss"])
        self.assertNotIn("持股已覆蓋", " ".join(r2["payoff"]["recognized"]["warnings"]))

    def test_A02_covered_call_100_shares_sell_2_calls_short_100(self):
        """A02: Stock 100 + verified 100 + Sell 2 Calls -> short 100 shares, unbounded upside loss."""
        r = self._oc({
            "intended_strategy": "L7_COVERED_CALL",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "STOCK", "symbol": "NVDA", "right": "STOCK", "strike": "100", "side": "BUY", "open_action": "BUY", "ratio": "100", "multiplier": "1"},
                {"asset_class": "OPTION", "symbol": "NVDA", "expiry": self.exp, "right": "CALL", "strike": "105", "side": "SELL", "open_action": "STO", "ratio": "2", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
            "verified_stock_shares": "100",
        })
        self.assertNotEqual(r["safety"]["level"], "GREEN")
        self.assertEqual(r["payoff"]["recognized"]["coverage"]["sim_shortfall_shares"], "100")
        self.assertEqual(r["payoff"]["recognized"]["coverage"]["actual_shortfall_shares"], "100")
        self.assertTrue(r["payoff"]["has_unbounded_loss"])
        self.assertNotIn("持股已覆蓋", " ".join(r["payoff"]["recognized"]["warnings"]))

    def test_A03_sim_100_vs_verified_50_separated(self):
        """A03: Sim stock 100 + verified 50 + Sell 1 Call -> actual short 50 shares, sim & actual separated, NOT green."""
        r = self._oc({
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
        })
        cov = r["payoff"]["recognized"]["coverage"]
        self.assertNotEqual(r["safety"]["level"], "GREEN")
        self.assertEqual(cov["sim_shortfall_shares"], "0")
        self.assertEqual(cov["actual_shortfall_shares"], "50")
        self.assertEqual(cov["actual_coverage_status"], "INSUFFICIENT")

    def test_A04_valid_covered_call_100_shares_110C_credit_3(self):
        """A04: Stock 100 + verified 100 @ $100 + Sell 1 110C Credit $3 -> covered 100, +$1,300 / -$9,700 / BE $97."""
        r = self._oc({
            "intended_strategy": "L7_COVERED_CALL",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "STOCK", "symbol": "NVDA", "right": "STOCK", "strike": "100", "side": "BUY", "open_action": "BUY", "ratio": "100", "multiplier": "1"},
                {"asset_class": "OPTION", "symbol": "NVDA", "expiry": self.exp, "right": "CALL", "strike": "110", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "3.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
            "verified_stock_shares": "100",
        })
        self.assertEqual(r["safety"]["level"], "GREEN")
        self.assertEqual(r["payoff"]["recognized"]["strategy_code"], "L7_COVERED_CALL")
        self.assertEqual(r["payoff"]["recognized"]["coverage"]["actual_covered_call_shares"], "100")
        self.assertEqual(r["payoff"]["max_gross_profit"], "1300.00")
        self.assertEqual(r["payoff"]["max_gross_loss"], "9700.00")
        self.assertEqual(r["payoff"]["breakevens_gross"], ["97.00"])

    def test_A05_two_sets_verified_total_100_not_doubled(self):
        """A05: Per-set 100 shares & 1 Call, 2 sets, verified total 100 -> needs 200, actual short 100 (verified NOT doubled)."""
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
        cov = r["payoff"]["recognized"]["coverage"]
        self.assertNotEqual(r["safety"]["level"], "GREEN")
        self.assertEqual(cov["short_call_shares_needed"], "200")
        self.assertEqual(cov["verified_account_shares"], "100")
        self.assertEqual(cov["actual_shortfall_shares"], "100")

    def test_A06_xsp_blocks_physical_covered_call_and_never_mentions_delivery(self):
        """A06: XSP + Covered Call / stock leg -> RED block (cash-settled index forbids physical stock delivery)."""
        r = self._oc({
            "intended_strategy": "L7_COVERED_CALL",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "STOCK", "symbol": "XSP", "right": "STOCK", "strike": "600", "side": "BUY", "open_action": "BUY", "ratio": "100", "multiplier": "1"},
                {"asset_class": "OPTION", "symbol": "XSP", "expiry": self.exp, "right": "CALL", "strike": "610", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
        })
        self.assertTrue(r["calculation_blocked"])
        self.assertEqual(r["safety"]["level"], "RED")
        self.assertTrue(r["payoff"]["physical_delivery_conflict"])
        joined = json.dumps(r, ensure_ascii=False)
        self.assertNotIn("持股已覆蓋", joined)
        self.assertNotIn("須按行使價交貨", joined)

    def test_A07_xsp_bull_put_spread_cash_settled(self):
        """A07: XSP Sell 100P / Buy 95P Credit $2 -> cash-settled, +$200/-$300, BE $98, 50/60/70% = $1.00/$0.80/$0.60."""
        r = self._oc({
            "intended_strategy": "S04",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "OPTION", "symbol": "XSP", "expiry": self.exp, "right": "PUT", "strike": "100", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
                {"asset_class": "OPTION", "symbol": "XSP", "expiry": self.exp, "right": "PUT", "strike": "95", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
            "tick_size": "0.01",
        })
        self.assertFalse(r["calculation_blocked"])
        self.assertEqual(r["payoff"]["recognized"]["settlement_style"], "CASH_EUROPEAN")
        self.assertEqual(r["payoff"]["max_gross_profit"], "200.00")
        self.assertEqual(r["payoff"]["max_gross_loss"], "300.00")
        self.assertEqual(r["payoff"]["breakevens_gross"], ["98.00"])
        tp = {t["target_pct"]: t["limit_price_per_share"] for t in r["take_profit"]["targets"]}
        self.assertEqual(tp["50.00"], "1.00")
        self.assertEqual(tp["60.00"], "0.80")
        self.assertEqual(tp["70.00"], "0.60")

    def test_A08_bear_put_wrong_credit_blocked_then_debit_fixed(self):
        """A08: Buy 100P / Sell 95P wrong Credit $2 -> blocked; corrected Debit $2 -> +$300/-$200/BE $98."""
        legs = [
            {"asset_class": "OPTION", "symbol": "XSP", "expiry": self.exp, "right": "PUT", "strike": "100", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "XSP", "expiry": self.exp, "right": "PUT", "strike": "95", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
        ]
        r_bad = self._oc({
            "intended_strategy": "S04", "mode": "NEW_TRADE", "legs": legs,
            "net_type": "CREDIT", "price": "2.00", "sets": "1", "multiplier": "100", "total_fees": "0",
        })
        self.assertTrue(r_bad["calculation_blocked"])
        self.assertIsNone(r_bad["payoff"]["max_gross_profit"])
        self.assertTrue(r_bad["take_profit"]["blocked"])

        r_ok = self._oc({
            "intended_strategy": "S08", "mode": "NEW_TRADE", "legs": legs,
            "net_type": "DEBIT", "price": "2.00", "sets": "1", "multiplier": "100", "total_fees": "0",
        })
        self.assertFalse(r_ok["calculation_blocked"])
        self.assertEqual(r_ok["payoff"]["max_gross_profit"], "300.00")
        self.assertEqual(r_ok["payoff"]["max_gross_loss"], "200.00")
        self.assertEqual(r_ok["payoff"]["breakevens_gross"], ["98.00"])

    def test_A09_xsp_credit_1_2sets_fees_4_net_120_and_breakevens(self):
        """A09: XSP Credit $1, 2 sets, Fees $4, Tick $0.01, Net $120 -> close $0.38, gross BE $99, net BE $99.02."""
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
        self.assertEqual(r["take_profit"]["custom_net_profit_target"]["limit_price_per_share"], "0.38")
        self.assertEqual(r["payoff"]["breakevens_gross"], ["99.00"])
        self.assertEqual(r["payoff"]["breakevens_net"], ["99.02"])

    def test_A10_mc_full_meal_200_shares_1_call_0_put(self):
        """A10: 麥記全餐 200 shares + 1 Call + 0 Put -> 100 shares left if Call assigned, zero Put obligation, TP labeled option-only."""
        self.assertIn("MC_FULL_MEAL", STRATEGY_BY_ID)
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
        self.assertFalse(r["calculation_blocked"])
        mc = r["payoff"]["mc_breakdown"]
        self.assertEqual(mc["shares_if_call_assigned"], "100")
        self.assertEqual(mc["short_put_assignment_cash"], "0.00")
        self.assertEqual(mc["shares_if_put_assigned_only"], "200")
        self.assertIn("Short Call", r["take_profit"]["target_scope_label"])

    def test_A11_mc_full_meal_plus_1_90P_cash_8000_shortfall_1000(self):
        """A11: A10 + 1 Short 90P + verified cash $8,000 -> needs $9,000, shortfall $1,000, shares if Put assigned = 300, NEVER cash sufficient."""
        r = self._oc({
            "intended_strategy": "MC_FULL_MEAL",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "STOCK", "symbol": "NVDA", "right": "STOCK", "strike": "100", "side": "BUY", "open_action": "BUY", "ratio": "200", "multiplier": "1"},
                {"asset_class": "OPTION", "symbol": "NVDA", "expiry": self.exp, "right": "CALL", "strike": "105", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
                {"asset_class": "OPTION", "symbol": "NVDA", "expiry": self.exp, "right": "PUT", "strike": "90", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "3.50",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
            "verified_stock_shares": "200",
            "verified_cash": "8000",
        })
        self.assertNotEqual(r["safety"]["level"], "GREEN")
        mc = r["payoff"]["mc_breakdown"]
        self.assertEqual(mc["short_put_assignment_cash"], "9000.00")
        self.assertEqual(mc["cash_shortfall"], "1000.00")
        self.assertFalse(mc["cash_sufficient"])
        self.assertEqual(mc["shares_if_put_assigned_only"], "300")
        self.assertEqual(mc["shares_if_call_assigned"], "100")

    def test_A12_personal_2_1_zero_shares_short_100_call_no_put_offset(self):
        """A12: Old PERSONAL_MC_2_1 renamed to 個人 2:1 雙賣, 0 shares, 2 Short Put + 1 Short Call -> Call short 100, Put cannot offset Call."""
        self.assertIn("個人 2:1 雙賣", STRATEGY_BY_ID["PERSONAL_MC_2_1"]["name_zh"])
        r = self._oc({
            "intended_strategy": "PERSONAL_MC_2_1",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "OPTION", "symbol": "NVDA", "expiry": self.exp, "right": "PUT", "strike": "155", "side": "SELL", "open_action": "STO", "ratio": "2", "multiplier": "100"},
                {"asset_class": "OPTION", "symbol": "NVDA", "expiry": self.exp, "right": "CALL", "strike": "155", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "5.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
            "verified_stock_shares": "0",
        })
        self.assertEqual(r["payoff"]["recognized"]["strategy_code"], "PERSONAL_MC_2_1")
        self.assertIn("個人 2:1 雙賣", r["payoff"]["recognized"]["strategy_name"])
        self.assertEqual(r["payoff"]["recognized"]["coverage"]["net_naked_call_shares"], "100")
        self.assertTrue(r["payoff"]["has_unbounded_loss"])
        self.assertNotEqual(r["safety"]["level"], "GREEN")

    def test_A13_expired_blocked_then_historical_allowed(self):
        """A13: Expired contract blocked in NEW_TRADE, viewable in HISTORICAL_REVIEW."""
        payload = {
            "intended_strategy": "S04",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2026-11-20", "right": "PUT", "strike": "100", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
                {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2026-11-20", "right": "PUT", "strike": "95", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
        }
        r_new = self._oc(payload)
        self.assertTrue(r_new["calculation_blocked"])
        payload["mode"] = "HISTORICAL_REVIEW"
        r_hist = self._oc(payload)
        self.assertFalse(r_hist["calculation_blocked"])
        self.assertEqual(r_hist["payoff"]["max_gross_profit"], "200.00")

    def test_A14_bear_call_spread_not_naked_call(self):
        """A14: Standard Bear Call Spread Sell 100C / Buy 105C Credit $2 -> Max Loss $300, NEVER flagged as naked Call."""
        r = self._oc({
            "intended_strategy": "S09",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "OPTION", "symbol": "NVDA", "expiry": self.exp, "right": "CALL", "strike": "100", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
                {"asset_class": "OPTION", "symbol": "NVDA", "expiry": self.exp, "right": "CALL", "strike": "105", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
        })
        self.assertEqual(r["safety"]["level"], "GREEN")
        self.assertEqual(r["payoff"]["recognized"]["strategy_code"], "S09")
        self.assertEqual(r["payoff"]["recognized"]["coverage"]["net_naked_call_shares"], "0")
        self.assertFalse(r["payoff"]["has_unbounded_loss"])
        self.assertEqual(r["payoff"]["max_gross_loss"], "300.00")

    def test_extra_verified_only_no_cost_never_guesses_stock_pnl_and_adjusted_contract(self):
        """Verified shares alone without stock cost basis must NOT guess stock+option P&L; adjusted contract requires manual verification."""
        r_only_ver = self._oc({
            "intended_strategy": "L7_COVERED_CALL",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "OPTION", "symbol": "NVDA", "expiry": self.exp, "right": "CALL", "strike": "110", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "3.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
            "verified_stock_shares": "100",
        })
        self.assertTrue(r_only_ver["payoff"]["stock_cost_missing_no_guess"])
        self.assertIsNone(r_only_ver["payoff"]["max_gross_profit"])

        r_adj = self._oc({
            "intended_strategy": "L7_COVERED_CALL",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "STOCK", "symbol": "NVDA", "right": "STOCK", "strike": "100", "side": "BUY", "open_action": "BUY", "ratio": "100", "multiplier": "1"},
                {"asset_class": "OPTION", "symbol": "NVDA", "expiry": self.exp, "right": "CALL", "strike": "110", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100", "is_standard": False},
            ],
            "net_type": "CREDIT",
            "price": "3.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
            "verified_stock_shares": "100",
        })
        self.assertTrue(r_adj["calculation_blocked"])

    def test_extra_double_pledged_shares_detected_in_account(self):
        """Existing open Short Call in the same account+symbol reduces remaining unpledged deliverable shares."""
        r = self._oc({
            "intended_strategy": "L7_COVERED_CALL",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "STOCK", "symbol": "NVDA", "right": "STOCK", "strike": "100", "side": "BUY", "open_action": "BUY", "ratio": "100", "multiplier": "1"},
                {"asset_class": "OPTION", "symbol": "NVDA", "expiry": self.exp, "right": "CALL", "strike": "110", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "3.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
            "verified_stock_shares": "100",
            "already_pledged_shares": "100",
        })
        self.assertNotEqual(r["safety"]["level"], "GREEN")
        self.assertEqual(r["payoff"]["recognized"]["coverage"]["unpledged_verified_shares"], "0")
        self.assertEqual(r["payoff"]["recognized"]["coverage"]["actual_shortfall_shares"], "100")


if __name__ == "__main__":
    unittest.main()
