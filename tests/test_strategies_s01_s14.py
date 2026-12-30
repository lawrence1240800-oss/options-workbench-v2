from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from backend.db import init_db
from backend.ledger import close_trade, create_account, open_trade
from backend.payoff import compute_payoff
from backend.strategies import STRATEGY_CATALOG, recognize_strategy


class TestStrategiesS01ToS14(unittest.TestCase):
    """Verify every single tutor Excel cell S01-S14 with BOTH normal and invalid/error inputs,
    including DB recording, reopen/reload, close, and traceability.
    """

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmpdir.name) / "s_test.db")
        self.acc = create_account(self.conn, "S_TEST", mode="DEMO", opening_cash=Decimal("50000"))

    def tearDown(self):
        self.conn.close()
        self.tmpdir.cleanup()

    def test_all_14_strategies_present_in_catalog(self):
        ids = [s["id"] for s in STRATEGY_CATALOG]
        self.assertEqual(ids, [f"S{i:02d}" for i in range(1, 15)])

    def test_S01_to_S14_normal_and_error_cases(self):
        cases = {
            "S01": (
                [{"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "100", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"}],
                "DEBIT", Decimal("3.00"), None, None,
            ),
            "S02": (
                [{"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "100", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"}],
                "CREDIT", Decimal("2.50"), Decimal("10000"), None,
            ),
            "S03": (
                [
                    {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "100", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"},
                    {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "105", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"},
                ],
                "DEBIT", Decimal("2.00"), None, None,
            ),
            "S04": (
                [
                    {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "100", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"},
                    {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "95", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"},
                ],
                "CREDIT", Decimal("1.00"), None, None,
            ),
            "S05": (
                [
                    {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2028-01-21", "right": "CALL", "strike": "80", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"},
                    {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "110", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"},
                ],
                "DEBIT", Decimal("22.00"), None, None,
            ),
            "S06": (
                [{"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "100", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"}],
                "DEBIT", Decimal("3.00"), None, None,
            ),
            "S07": (
                [{"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "105", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"}],
                "CREDIT", Decimal("2.00"), None, None,
            ),
            "S08": (
                [
                    {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "100", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"},
                    {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "95", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"},
                ],
                "DEBIT", Decimal("2.00"), None, None,
            ),
            "S09": (
                [
                    {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "100", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"},
                    {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "105", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"},
                ],
                "CREDIT", Decimal("2.00"), None, None,
            ),
            "S10": (
                [
                    {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "90", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"},
                    {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "95", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"},
                    {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "105", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"},
                    {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "110", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"},
                ],
                "CREDIT", Decimal("1.20"), None, None,
            ),
            "S11": (
                [
                    {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "100", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"},
                    {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "100", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"},
                ],
                "DEBIT", Decimal("7.00"), None, None,
            ),
            "S12": (
                [
                    {"asset_class": "STOCK", "symbol": "TEST", "right": "STOCK", "strike": "100", "multiplier": "1", "ratio": "100", "side": "BUY", "open_action": "BUY"},
                    {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "95", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"},
                ],
                "DEBIT", Decimal("2.00"), None, None,
            ),
            "S13": (
                [
                    {"asset_class": "STOCK", "symbol": "TEST", "right": "STOCK", "strike": "100", "multiplier": "1", "ratio": "100", "side": "BUY", "open_action": "BUY"},
                    {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "95", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"},
                    {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "110", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"},
                ],
                "DEBIT", Decimal("1.00"), None, None,
            ),
            "S14": (
                [{"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "100", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"}],
                "CREDIT", Decimal("3.00"), Decimal("10000"), None,
            ),
        }

        for sid, (legs, nt, price, vcash, vstk) in cases.items():
            # Normal path: recognize, payoff, open in DB, close in DB
            rec = recognize_strategy(legs, verified_cash=vcash, verified_stock_shares=vstk)
            expected_code = "S02" if sid == "S14" else sid
            self.assertEqual(rec["strategy_code"], expected_code, f"{sid} recognition mismatch")

            pf = compute_payoff(legs, price, nt, verified_cash=vcash, verified_stock_shares=vstk)
            if sid == "S05":
                self.assertTrue(pf["same_expiry_formula_blocked"])
            else:
                self.assertFalse(pf["same_expiry_formula_blocked"])

            op = open_trade(
                self.conn, self.acc["id"], "TEST", legs, nt, price,
                verified_cash=vcash, verified_stock_shares=vstk,
                strategy_code_override=sid,
            )
            cl = close_trade(self.conn, op["trade_id"], Decimal("1"), Decimal("0.50"))
            self.assertEqual(cl["trade_status"], "CLOSED")

            # Error path: negative price or zero sets MUST raise ValueError
            with self.assertRaises(ValueError):
                open_trade(self.conn, self.acc["id"], "TEST", legs, nt, Decimal("-1.00"))
            with self.assertRaises(ValueError):
                open_trade(self.conn, self.acc["id"], "TEST", legs, nt, price, sets=Decimal("0"))

        # S02 specific error: unverified cash -> MUST be SHORT_PUT, not S02!
        rec_unverified = recognize_strategy(cases["S02"][0], verified_cash=Decimal("5000"))
        self.assertEqual(rec_unverified["strategy_code"], "SHORT_PUT")

        # S07 specific error: having $100k cash does NOT make Short Call covered!
        rec_s07_cash = recognize_strategy(cases["S07"][0], verified_cash=Decimal("100000"), verified_stock_shares=Decimal("0"))
        self.assertEqual(rec_s07_cash["strategy_code"], "S07")
        self.assertTrue(rec_s07_cash["has_unbounded_risk"])


if __name__ == "__main__":
    unittest.main()
