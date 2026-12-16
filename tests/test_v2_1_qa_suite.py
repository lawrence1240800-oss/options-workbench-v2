from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Optional

from backend.db import WORKSPACES_DIR, init_db
from backend.importer import commit_csv_import
from backend.ledger import close_trade, compute_unrealized_summary, create_account, open_trade, settle_trade
from backend.main import app
from backend.money import current_ny_date, default_future_expiry_ny
from backend.payoff import compute_greeks, compute_payoff, compute_take_profit
from backend.strategies import compare_intent_vs_actual, evaluate_pre_trade_safety, recognize_strategy


class _Resp:
    def __init__(self, status_code: int, body: bytes, headers: Dict[str, str]):
        self.status_code = status_code
        self.body = body
        self.headers = headers

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


class _ASGIHelper:
    """Zero-dependency ASGI HTTP client (exercises real FastAPI routing + workspace isolation middleware)."""

    def request(self, method: str, path: str, json_body: Optional[Dict[str, Any]] = None, headers: Optional[Dict[str, str]] = None) -> _Resp:
        raw_path, _, query = path.partition("?")
        body_bytes = json.dumps(json_body).encode("utf-8") if json_body is not None else b""
        hdrs = [(b"host", b"testserver")]
        if json_body is not None:
            hdrs.append((b"content-type", b"application/json"))
        for k, v in (headers or {}).items():
            hdrs.append((k.lower().encode("latin-1"), v.encode("latin-1")))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": "https",
            "path": raw_path,
            "raw_path": raw_path.encode("latin-1"),
            "query_string": query.encode("latin-1"),
            "headers": hdrs,
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 443),
        }
        sent_body = False
        status_code = 500
        resp_headers: Dict[str, str] = {}
        chunks = []

        async def receive():
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": body_bytes, "more_body": False}
            return {"type": "http.disconnect"}

        async def send(message):
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                for k, v in message.get("headers", []):
                    resp_headers[k.decode("latin-1").lower()] = v.decode("latin-1")
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))

        asyncio.run(app(scope, receive, send))
        return _Resp(status_code, b"".join(chunks), resp_headers)

    def get(self, path: str, headers: Optional[Dict[str, str]] = None) -> _Resp:
        return self.request("GET", path, headers=headers)

    def post(self, path: str, json: Optional[Dict[str, Any]] = None, headers: Optional[Dict[str, str]] = None) -> _Resp:
        return self.request("POST", path, json_body=json, headers=headers)


class TestV21QASuite(unittest.TestCase):
    def setUp(self):
        self.future_exp = default_future_expiry_ny(40)
        self.far_exp = default_future_expiry_ny(390)
        self.today_ny = current_ny_date()
        self.client = _ASGIHelper()

    # ---------- T01 to T10 Mandatory QA Cases ----------

    def test_T01_bull_put_spread(self):
        """T01: Sell 100P / Buy 95P / Credit 2 -> Max Profit $200, Max Loss $300, BE $98, 50%=$1.00, 60%=$0.80, 70%=$0.60."""
        legs = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "100", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "95", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
        ]
        pf = compute_payoff(legs, Decimal("2"), "CREDIT", allow_expired=False)
        self.assertFalse(pf["calculation_blocked"])
        self.assertEqual(pf["recognized"]["strategy_code"], "S04")
        self.assertEqual(pf["max_gross_profit"], "200.00")
        self.assertEqual(pf["max_gross_loss"], "300.00")
        self.assertEqual(pf["breakevens_gross"], ["98.00"])

        tp = compute_take_profit(legs, "CREDIT", Decimal("2"), tick_size=Decimal("0.01"))
        by_pct = {t["target_pct"]: t["limit_price_per_share"] for t in tp["targets"]}
        self.assertEqual(by_pct["50.00"], "1.00")
        self.assertEqual(by_pct["60.00"], "0.80")
        self.assertEqual(by_pct["70.00"], "0.60")

    def test_T02_bear_put_spread_and_dual_debit_tp_modes(self):
        """T02: Buy 100P / Sell 95P / Debit 2 -> Max Profit $300, Max Loss $200, BE $98; MaxProfit% 50/60/70 = 3.50/3.80/4.10; CostROI unreachable guard."""
        legs = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "100", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "95", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
        ]
        pf = compute_payoff(legs, Decimal("2"), "DEBIT", allow_expired=False)
        self.assertFalse(pf["calculation_blocked"])
        self.assertEqual(pf["recognized"]["strategy_code"], "S08")
        self.assertEqual(pf["max_gross_profit"], "300.00")
        self.assertEqual(pf["max_gross_loss"], "200.00")
        self.assertEqual(pf["breakevens_gross"], ["98.00"])

        tp_max = compute_take_profit(legs, "DEBIT", Decimal("2"), tick_size=Decimal("0.01"), debit_mode="MAX_PROFIT_PCT")
        by_pct = {t["target_pct"]: t["limit_price_per_share"] for t in tp_max["targets"]}
        self.assertEqual(by_pct["50.00"], "3.50")
        self.assertEqual(by_pct["60.00"], "3.80")
        self.assertEqual(by_pct["70.00"], "4.10")

        # Mode A: Cost ROI -> 50% = 2*(1+0.5)=3.00, 100%=4.00, 200%=6.00 > W=5 -> unreachable!
        tp_roi = compute_take_profit(
            legs, "DEBIT", Decimal("2"),
            target_pcts=[Decimal("0.50"), Decimal("1.00"), Decimal("2.00")],
            tick_size=Decimal("0.01"), debit_mode="COST_ROI",
        )
        roi_map = {t["target_pct"]: t for t in tp_roi["targets"]}
        self.assertEqual(roi_map["50.00"]["limit_price_per_share"], "3.00")
        self.assertEqual(roi_map["100.00"]["limit_price_per_share"], "4.00")
        self.assertFalse(roi_map["200.00"]["reachable"])
        self.assertIsNone(roi_map["200.00"]["limit_price_per_share"])
        self.assertIn("此目標無法在標準到期收益範圍內達成", roi_map["200.00"]["rounding_note"])

    def test_T03_bull_call_spread(self):
        """T03: Buy 100C / Sell 105C / Debit 2 -> Max Profit $300, Max Loss $200, BE $102."""
        legs = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "CALL", "strike": "100", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "CALL", "strike": "105", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
        ]
        pf = compute_payoff(legs, Decimal("2"), "DEBIT", allow_expired=False)
        self.assertEqual(pf["recognized"]["strategy_code"], "S03")
        self.assertEqual(pf["max_gross_profit"], "300.00")
        self.assertEqual(pf["max_gross_loss"], "200.00")
        self.assertEqual(pf["breakevens_gross"], ["102.00"])

    def test_T04_bear_call_spread(self):
        """T04: Sell 100C / Buy 105C / Credit 2 -> Max Profit $200, Max Loss $300, BE $102."""
        legs = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "CALL", "strike": "100", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "CALL", "strike": "105", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
        ]
        pf = compute_payoff(legs, Decimal("2"), "CREDIT", allow_expired=False)
        self.assertEqual(pf["recognized"]["strategy_code"], "S09")
        self.assertEqual(pf["max_gross_profit"], "200.00")
        self.assertEqual(pf["max_gross_loss"], "300.00")
        self.assertEqual(pf["breakevens_gross"], ["102.00"])

    def test_T05_iron_condor(self):
        """T05: Buy 90P / Sell 95P / Sell 105C / Buy 110C / Total Credit 2 -> +$200 / -$300 / BE 93 & 107."""
        legs = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "90", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "95", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "CALL", "strike": "105", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "CALL", "strike": "110", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
        ]
        pf = compute_payoff(legs, Decimal("2"), "CREDIT", allow_expired=False)
        self.assertEqual(pf["recognized"]["strategy_code"], "S10")
        self.assertEqual(pf["max_gross_profit"], "200.00")
        self.assertEqual(pf["max_gross_loss"], "300.00")
        self.assertEqual(pf["breakevens_gross"], ["93.00", "107.00"])

    def test_T06_covered_call(self):
        """T06: 100 shares @ $100 + Sell 110C Credit $3 -> Max Profit $1,300, Max Loss $9,700, BE $97."""
        legs = [
            {"asset_class": "STOCK", "symbol": "TEST", "right": "STOCK", "strike": "100", "side": "BUY", "open_action": "BUY", "ratio": "100", "multiplier": "1"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "CALL", "strike": "110", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
        ]
        pf = compute_payoff(legs, Decimal("3"), "CREDIT", allow_expired=False)
        self.assertEqual(pf["recognized"]["strategy_code"], "L7_COVERED_CALL")
        self.assertEqual(pf["max_gross_profit"], "1300.00")
        self.assertEqual(pf["max_gross_loss"], "9700.00")
        self.assertEqual(pf["breakevens_gross"], ["97.00"])

    def test_T07_cash_secured_put_and_unverified_guard(self):
        """T07: Sell 100P Credit $3 -> Max Profit $300, Max Loss $9,700, BE $97; requires verified cash for CSP label."""
        legs = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "100", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
        ]
        pf_csp = compute_payoff(legs, Decimal("3"), "CREDIT", verified_cash=Decimal("10000"), allow_expired=False)
        self.assertEqual(pf_csp["recognized"]["strategy_code"], "S02")
        self.assertEqual(pf_csp["max_gross_profit"], "300.00")
        self.assertEqual(pf_csp["max_gross_loss"], "9700.00")
        self.assertEqual(pf_csp["breakevens_gross"], ["97.00"])

        pf_unv = compute_payoff(legs, Decimal("3"), "CREDIT", verified_cash=None, allow_expired=False)
        self.assertEqual(pf_unv["recognized"]["strategy_code"], "SHORT_PUT")

    def test_T08_bug01_direction_credit_debit_conflict_blocks_all_outputs(self):
        """T08 (BUG 01): Bull Put intent + Sell 95P / Buy 100P + Credit $2 -> RED HARD STOP!"""
        resp = self.client.post("/api/order-check", json={
            "intended_strategy": "S04",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "95", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
                {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "100", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
        })
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["calculation_blocked"])
        self.assertEqual(data["safety"]["level"], "RED")
        self.assertIsNone(data["payoff"]["max_gross_profit"])
        self.assertIsNone(data["payoff"]["max_gross_loss"])
        self.assertEqual(data["payoff"]["breakevens_gross"], [])
        self.assertEqual(data["payoff"]["curve"], [])
        self.assertTrue(data["take_profit"]["blocked"])
        self.assertEqual(data["take_profit"]["targets"], [])

        alert = data["intent_check"]["alert"]
        self.assertIn("你原本想做 Bull Put Spread", alert)
        self.assertIn("Bear Put Spread", alert)
        self.assertIn("Net Debit", alert)
        actions = [o["action"] for o in data["intent_check"]["recovery_options"]]
        self.assertIn("FIX_TO_INTENT_SIM", actions)
        self.assertIn("KEEP_ACTUAL_RECHECK_CASHFLOW", actions)

    def test_T09_expired_contract_blocked_on_new_trade_allowed_on_historical(self):
        """T09: Expired contract blocked on NEW_TRADE, allowed on HISTORICAL_REVIEW."""
        payload = {
            "intended_strategy": "S04",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "100", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
                {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "95", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
        }
        r_new = self.client.post("/api/order-check", json=payload).json()
        self.assertTrue(r_new["calculation_blocked"])
        self.assertTrue(r_new["payoff"]["expired_contract_blocked"])
        self.assertEqual(r_new["safety"]["level"], "RED")
        self.assertIsNone(r_new["payoff"]["max_gross_profit"])

        payload["mode"] = "HISTORICAL_REVIEW"
        r_hist = self.client.post("/api/order-check", json=payload).json()
        self.assertFalse(r_hist["calculation_blocked"])
        self.assertEqual(r_hist["payoff"]["max_gross_profit"], "200.00")

    def test_T10_fees_net_profit_target(self):
        """T10: Bull Put Spread Credit $1, 2 sets, Mult 100, Total Fees $4, Net Profit Target $120 -> Close Debit $0.38."""
        resp = self.client.post("/api/order-check", json={
            "intended_strategy": "S04",
            "mode": "NEW_TRADE",
            "legs": [
                {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "100", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
                {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "95", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "1.00",
            "sets": "2",
            "multiplier": "100",
            "total_fees": "4.00",
            "tick_size": "0.01",
            "include_fees_in_tp": True,
            "target_net_profit_dollars": "120",
        }).json()
        self.assertFalse(resp["calculation_blocked"])
        self.assertEqual(resp["take_profit"]["custom_net_profit_target"]["limit_price_per_share"], "0.38")

    # ---------- Additional Strategy Recognition & Edge Cases ----------

    def test_additional_strategy_recognition_complete(self):
        """Verify Iron Butterfly, Short Strangle, Put Diagonal, and Custom fallback."""
        ib = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "95", "side": "BUY", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "100", "side": "SELL", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "CALL", "strike": "100", "side": "SELL", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "CALL", "strike": "105", "side": "BUY", "ratio": "1", "multiplier": "100"},
        ]
        self.assertEqual(recognize_strategy(ib)["strategy_code"], "IRON_BUTTERFLY")

        ss = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "95", "side": "SELL", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "CALL", "strike": "105", "side": "SELL", "ratio": "1", "multiplier": "100"},
        ]
        rec_ss = recognize_strategy(ss)
        self.assertEqual(rec_ss["strategy_code"], "SHORT_STRANGLE")
        self.assertTrue(rec_ss["has_unbounded_risk"])

        pd = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.far_exp, "right": "PUT", "strike": "110", "side": "BUY", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "95", "side": "SELL", "ratio": "1", "multiplier": "100"},
        ]
        self.assertEqual(recognize_strategy(pd)["strategy_code"], "PUT_DIAGONAL")

        weird = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "90", "side": "BUY", "ratio": "3", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "CALL", "strike": "110", "side": "BUY", "ratio": "1", "multiplier": "100"},
        ]
        rec_w = recognize_strategy(weird)
        self.assertEqual(rec_w["strategy_code"], "CUSTOM")
        self.assertIn("自訂組合／待核對", rec_w["strategy_name"])

    def test_extra_edge_cases_bounds_zero_negative_0dte_extreme_iv_fees_mult(self):
        """Test asymmetric IC, multi-sets, mini multiplier, zero/negative inputs, 0DTE AM/PM, extreme IV, fees > max profit."""
        # 1. Asymmetric Iron Condor (Put width 5, Call width 7) + 3 sets
        ic_asym = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "90", "side": "BUY", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "95", "side": "SELL", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "CALL", "strike": "105", "side": "SELL", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "CALL", "strike": "112", "side": "BUY", "ratio": "1", "multiplier": "100"},
        ]
        pf_ic = compute_payoff(ic_asym, Decimal("2.00"), "CREDIT", sets=Decimal("3"), allow_expired=False)
        self.assertEqual(pf_ic["max_gross_profit"], "600.00")
        self.assertEqual(pf_ic["max_gross_loss"], "1500.00")  # (7 - 2) * 3 * 100

        # 2. Different multiplier (Mini option multiplier = 10)
        mini_bp = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "100", "side": "SELL", "ratio": "1", "multiplier": "10"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "95", "side": "BUY", "ratio": "1", "multiplier": "10"},
        ]
        pf_mini = compute_payoff(mini_bp, Decimal("2.00"), "CREDIT", allow_expired=False)
        self.assertEqual(pf_mini["max_gross_profit"], "20.00")
        self.assertEqual(pf_mini["max_gross_loss"], "30.00")

        # 3. Zero premium / premium >= width / negative inputs / equal strikes -> ALL BLOCKED!
        bp = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "100", "side": "SELL", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "95", "side": "BUY", "ratio": "1", "multiplier": "100"},
        ]
        self.assertTrue(compute_payoff(bp, Decimal("0"), "CREDIT", allow_expired=False)["calculation_blocked"])
        self.assertTrue(compute_payoff(bp, Decimal("5.00"), "CREDIT", allow_expired=False)["calculation_blocked"])
        self.assertTrue(compute_payoff(bp, Decimal("-1.00"), "CREDIT", allow_expired=False)["calculation_blocked"])
        self.assertTrue(compute_payoff(bp, Decimal("1.00"), "CREDIT", sets=Decimal("0"), allow_expired=False)["calculation_blocked"])
        self.assertTrue(compute_payoff(bp, Decimal("1.00"), "CREDIT", total_fees=Decimal("-5"), allow_expired=False)["calculation_blocked"])

        eq_k = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "100", "side": "SELL", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": self.future_exp, "right": "PUT", "strike": "100", "side": "BUY", "ratio": "1", "multiplier": "100"},
        ]
        self.assertTrue(compute_payoff(eq_k, Decimal("1.00"), "CREDIT", allow_expired=False)["calculation_blocked"])

        # 4. Fees exceeding max profit
        pf_fee = compute_payoff(bp, Decimal("0.10"), "CREDIT", total_fees=Decimal("15.00"), allow_expired=False)
        self.assertTrue(pf_fee["fee_exceeds_max_profit"])
        self.assertEqual(pf_fee["max_net_profit"], "-5.00")

        # 5. 0DTE with AM vs PM vs UNKNOWN settlement
        dte0_spx = [
            {"asset_class": "OPTION", "symbol": "SPX", "expiry": self.today_ny, "right": "PUT", "strike": "5900", "side": "SELL", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "SPX", "expiry": self.today_ny, "right": "PUT", "strike": "5890", "side": "BUY", "ratio": "1", "multiplier": "100"},
        ]
        pf_0dte_am = compute_payoff(dte0_spx, Decimal("2.00"), "CREDIT", allow_expired=False)
        self.assertTrue(pf_0dte_am["is_0dte"])
        self.assertEqual(pf_0dte_am["recognized"]["settlement_session"], "AM")
        self.assertTrue(any("AM" in a for a in pf_0dte_am["expiry_alerts"]))

        dte0_unk = [
            {"asset_class": "OPTION", "symbol": "XYZQ", "expiry": self.today_ny, "right": "PUT", "strike": "100", "side": "SELL", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "XYZQ", "expiry": self.today_ny, "right": "PUT", "strike": "95", "side": "BUY", "ratio": "1", "multiplier": "100"},
        ]
        pf_0dte_unk = compute_payoff(dte0_unk, Decimal("1.00"), "CREDIT", allow_expired=False)
        self.assertTrue(pf_0dte_unk["is_0dte"])
        self.assertEqual(pf_0dte_unk["recognized"]["settlement_session"], "UNKNOWN")

        # 6. Extreme IV Greeks (no crash + warning)
        g_ext = compute_greeks("PUT", spot=100.0, strike=95.0, dte=30.0, iv=12.0, side="SELL")
        self.assertTrue(g_ext["available"])
        self.assertIsNotNone(g_ext["extreme_iv_warning"])

    def test_multi_user_workspace_isolation_and_security_status(self):
        """Friends opening the URL in separate workspaces MUST NOT see each other's trades."""
        ws_a = "ws_qa_user_alpha_0001"
        ws_b = "ws_qa_user_beta_0002"
        db_a = WORKSPACES_DIR / f"{ws_a}.db"
        db_b = WORKSPACES_DIR / f"{ws_b}.db"
        try:
            # User A records a private trade in LIVE account
            r_open = self.client.post(
                "/api/trades",
                headers={"X-Workspace-Id": ws_a},
                json={
                    "account_id": "ACC_LIVE",
                    "symbol": "SECRET_NVDA",
                    "legs": [
                        {"asset_class": "OPTION", "symbol": "SECRET_NVDA", "expiry": self.future_exp, "right": "PUT", "strike": "120", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100"},
                        {"asset_class": "OPTION", "symbol": "SECRET_NVDA", "expiry": self.future_exp, "right": "PUT", "strike": "115", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100"},
                    ],
                    "net_type": "CREDIT",
                    "price": "1.50",
                    "sets": "1",
                    "multiplier": "100",
                    "total_fees": "1.30",
                },
            )
            self.assertEqual(r_open.status_code, 200)

            dash_a = self.client.get("/api/dashboard?account_id=ACC_LIVE", headers={"X-Workspace-Id": ws_a}).json()
            dash_b = self.client.get("/api/dashboard?account_id=ACC_LIVE", headers={"X-Workspace-Id": ws_b}).json()

            self.assertEqual(len(dash_a["trades"]), 1)
            self.assertEqual(dash_a["trades"][0]["symbol"], "SECRET_NVDA")
            self.assertEqual(len(dash_b["trades"]), 0)

            sec = self.client.get("/api/security/status", headers={"X-Workspace-Id": ws_a}).json()
            self.assertEqual(sec["version"], "2.3.2")
            self.assertTrue(sec["multi_user_isolated"])
            self.assertTrue(sec["friends_cannot_see_your_trades"])
            self.assertFalse(sec["third_party_api_keys_exposed"])
            self.assertFalse(sec["live_broker_execution"])
        finally:
            for p in (db_a, db_b):
                if p.exists():
                    p.unlink()

    def test_local_ocr_parser_never_fabricates_and_redacts_accounts(self):
        """Local OCR text parser leaves missing fields None, redacts account numbers, and flags after-hours."""
        resp = self.client.post("/api/ocr/parse-text", json={
            "raw_text": "Account U12345678 XSP 2027-01-15 580 PUT SELL Qty: 2 Avg: 1.85 Net Credit",
            "broker_hint": "IBKR",
            "is_after_hours": True,
        })
        self.assertEqual(resp.status_code, 200)
        d = resp.json()
        self.assertTrue(d["local_only"])
        self.assertTrue(d["requires_manual_verification"])
        self.assertEqual(d["quote_status_label"], "收市報價／非即時行情")
        self.assertNotIn("U12345678", d["redacted_preview"])
        self.assertEqual(d["fields"]["symbol"], "XSP")
        self.assertEqual(d["fields"]["expiry"], "2027-01-15")
        self.assertEqual(d["fields"]["strike"], "580")
        self.assertEqual(d["fields"]["right"], "PUT")
        self.assertEqual(d["fields"]["side"], "SELL")
        self.assertEqual(d["fields"]["quantity"], "2")
        self.assertEqual(d["fields"]["average_price"], "1.85")
        self.assertEqual(d["fields"]["net_type"], "CREDIT")
        # Bid, Ask, Multiplier were NOT in text -> MUST be None (never fabricated!)
        self.assertIsNone(d["fields"]["bid"])
        self.assertIsNone(d["fields"]["ask"])
        self.assertIsNone(d["fields"]["multiplier"])


if __name__ == "__main__":
    unittest.main()
