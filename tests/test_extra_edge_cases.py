from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from backend.capital import create_capital_pool, get_pool_status, size_position
from backend.db import init_db
from backend.importer import commit_csv_import, preview_csv_import
from backend.ledger import close_trade, create_account, open_trade, record_cash_entry, reverse_execution
from backend.payoff import compute_greeks
from backend.reconcile import run_daily_reconciliation
from backend.review import get_calendar_and_statements, get_review_analytics


class TestExtraEdgeCases(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "extra.db"
        self.conn = init_db(self.db_path)

    def tearDown(self):
        self.conn.close()
        self.tmpdir.cleanup()

    def test_cash_buffer_deducted_once_before_split_and_nonlinear_fee_sizing(self):
        acc = create_account(self.conn, "BUF", mode="PAPER", opening_cash=Decimal("100000"))
        parent = create_capital_pool(
            self.conn, acc["id"], "Parent", Decimal("100000"),
            pool_mode="INDEPENDENT", cash_buffer=Decimal("20000"), allocation_pct=Decimal("1.0"),
        )
        child = create_capital_pool(
            self.conn, acc["id"], "Half", Decimal("0"),
            pool_mode="SHARED", allocation_pct=Decimal("0.50"), parent_pool_id=parent["id"],
            max_single_trade_amount=Decimal("1005.00"),
        )
        st = get_pool_status(self.conn, child["id"])
        # Buffer $20k deducted ONCE from $100k => $80k * 50% = $40,000!
        self.assertEqual(st["distributable_after_buffer"], "80000.00")
        self.assertEqual(st["allocated_amount"], "40000.00")

        # Non-linear fee: $10 fixed ticket + $2/set; worst loss ex fees = $495/set
        # 1 set: 495 + 12 = 507 <= 1005 (OK)
        # 2 sets: 990 + 14 = 1004 <= 1005 (OK)
        # 3 sets: 1485 + 16 = 1501 > 1005 (NO)
        sz = size_position(
            self.conn, child["id"], requested_sets=2,
            reserve_per_set=Decimal("500"), worst_loss_per_set_ex_fees=Decimal("495"),
            fee_per_set=Decimal("2"), fixed_ticket_fee=Decimal("10"),
        )
        self.assertEqual(sz["max_allowed_sets"], 2)

    def test_review_win_rate_partial_close_counts_once_and_deposits_excluded(self):
        acc = create_account(self.conn, "REV", mode="PAPER", opening_cash=Decimal("10000"), opening_date="2026-01-01")
        record_cash_entry(self.conn, acc["id"], "DEPOSIT", Decimal("5000"), trade_date="2026-10-02")
        legs = [
            {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2026-11-20", "right": "PUT", "strike": "580", "multiplier": "100", "ratio": "1", "side": "SELL"},
            {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2026-11-20", "right": "PUT", "strike": "575", "multiplier": "100", "ratio": "1", "side": "BUY"},
        ]
        # 1 winning trade closed in TWO partial batches -> MUST count as 1 win, NOT 2 wins!
        t1 = open_trade(self.conn, acc["id"], "XSP", legs, "CREDIT", Decimal("1.00"), sets=Decimal("2"), executed_at="2026-09-28T10:00:00-04:00")
        close_trade(self.conn, t1["trade_id"], Decimal("1"), Decimal("0.40"), executed_at="2026-10-02T10:00:00-04:00")
        close_trade(self.conn, t1["trade_id"], Decimal("1"), Decimal("0.30"), executed_at="2026-10-05T10:00:00-04:00")

        # 1 losing trade
        t2 = open_trade(self.conn, acc["id"], "SPY", legs, "CREDIT", Decimal("1.00"), sets=Decimal("1"), executed_at="2026-10-06T10:00:00-04:00")
        close_trade(self.conn, t2["trade_id"], Decimal("1"), Decimal("2.00"), executed_at="2026-10-08T10:00:00-04:00")

        rev = get_review_analytics(self.conn, acc["id"])
        tl = rev["trade_level"]
        self.assertEqual(tl["sample_size"], 2)
        self.assertEqual(tl["win_count"], 1)
        self.assertEqual(tl["loss_count"], 1)
        self.assertEqual(tl["win_rate_pct"], "50.00")
        # Total realized = +60 + +70 - 100 = +30 (deposit $5000 excluded!)
        self.assertEqual(tl["total_realized_net_pnl"], "30.00")
        self.assertEqual(tl["max_realized_curve_drawdown"], "100.00")

        # Calendar: realized in 2026-10, while t1 first_open_month is 2026-09!
        cal = get_calendar_and_statements(self.conn, acc["id"], year=2026)
        self.assertEqual(cal["monthly"], [{"month": "2026-10", "realized_net_pnl": "30.00"}])
        fom = {r["first_open_month"]: r["realized_net_pnl"] for r in cal["by_first_open_month"]}
        self.assertEqual(fom["2026-09"], "130.00")
        self.assertEqual(fom["2026-10"], "-100.00")

    def test_ibkr_and_futu_mappable_csv_and_reconcile_and_reversal(self):
        acc = create_account(self.conn, "IB", alias="U123", mode="PAPER", opening_cash=Decimal("10000"), opening_date="2026-01-01")
        ibkr_csv = (
            "ClientAccountID,IBExecID,OrderID,DateTime,UnderlyingSymbol,Expiry,Strike,Put/Call,Buy/Sell,Open/CloseIndicator,Quantity,TradePrice,Multiplier,IBCommission,CurrencyPrimary\n"
            "U123,IB1,ORD1,2026-10-05;10:15:00,SPY,20261120,550,P,SELL,O,-1,2.00,100,-1.05,USD\n"
        )
        res = commit_csv_import(self.conn, ibkr_csv, acc["id"], format_type="IBKR_FLEX")
        self.assertEqual(res["imported_count"], 1)

        # Reconcile cash: 10000 + 200 - 1.05 = 10198.95
        rec_ok = run_daily_reconciliation(self.conn, acc["id"], reconcile_date="2026-10-05", broker_cash=Decimal("10198.95"))
        self.assertEqual(rec_ok["status"], "MATCHED")

        # Reversal event restores cash & voids lot cleanly
        ex_id = res["imported"][0]["result"]["execution_id"]
        reverse_execution(self.conn, ex_id, reason="Test reversal")
        rec_after = run_daily_reconciliation(self.conn, acc["id"], reconcile_date="2026-10-05", broker_cash=Decimal("10000.00"))
        self.assertEqual(rec_after["status"], "MATCHED")

        # Futu mapped CSV preview
        futu_csv = "帳戶,成交編號,訂單號,時間,代號,到期,組合,開平,方向,價格,數量,乘數,費用\nU123,F1,FO1,2026-10-06T11:00:00-04:00,QQQ,2026-11-20,SHORT_480P_LONG_475P,開倉,賣出,1.20,1,100,1.50\n"
        mapping = {
            "account": "帳戶", "execution_id": "成交編號", "trade_id": "訂單號", "time_iso": "時間",
            "symbol": "代號", "expiry": "到期", "structure": "組合", "action": "開平", "side": "方向",
            "price": "價格", "sets": "數量", "multiplier": "乘數", "total_fees_usd": "費用",
        }
        prev_f = preview_csv_import(self.conn, futu_csv, acc["id"], format_type="FUTU_CSV", column_mapping=mapping)
        self.assertEqual(prev_f["counts"]["NEW"], 1)

    def test_greeks_never_guesses_when_inputs_missing(self):
        missing = compute_greeks("PUT", spot=100, strike=95, dte=30, iv=None)
        self.assertFalse(missing["available"])
        self.assertIsNone(missing["delta"])
        ok = compute_greeks("PUT", spot=100, strike=95, dte=30, iv=0.25, side="SELL")
        self.assertTrue(ok["available"])
        self.assertGreater(ok["delta"], 0)  # Short Put has positive Delta!
        self.assertGreater(ok["abs_delta"], 0)


if __name__ == "__main__":
    unittest.main()
