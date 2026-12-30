from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from backend.capital import (
    create_capital_pool,
    create_old_sheet_templates,
    get_pool_status,
    size_position,
)
from backend.db import init_db
from backend.importer import (
    commit_csv_import,
    export_executions_csv,
    export_versioned_json,
    preview_csv_import,
    preview_json_restore,
    restore_versioned_json,
    rollback_import_batch,
)
from backend.ledger import (
    cancel_order,
    close_trade,
    compute_book_cash,
    compute_unrealized_summary,
    create_account,
    create_working_order,
    get_chain_summary,
    open_trade,
    preview_close_trade,
    roll_trade,
    settle_trade,
)
from backend.money import d, q2
from backend.payoff import compute_payoff, compute_take_profit, evaluate_expiry_pnl
from backend.strategies import compare_intent_vs_actual, recognize_strategy

FIXTURE_CSV = (Path(__file__).resolve().parent / "fixtures" / "demo_t01_t03.csv").read_text(encoding="utf-8")


class TestAcceptanceT01ToT17(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self):
        self.conn.close()
        self.tmpdir.cleanup()

    def test_T01_T02_T03_open_partial_full_close_and_fixed_vs_realized(self):
        """T01 -> T02 -> T03 full lifecycle on real SQLite DB."""
        acc = create_account(self.conn, "T01 Account", mode="DEMO", opening_cash=Decimal("10000"), opening_date="2026-01-01")
        pool = create_capital_pool(
            self.conn,
            account_id=acc["id"],
            name="Fixed $10k",
            initial_capital=Decimal("10000"),
            pool_mode="INDEPENDENT",
            basis_mode="FIXED",
            cash_buffer=Decimal("0"),
            allocation_pct=Decimal("1.0"),
        )
        legs = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "100", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "95", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"},
        ]
        # T01: Sell 100P / Buy 95P, 2 sets @ 1.00 credit, total open fees $2
        op = open_trade(
            self.conn,
            account_id=acc["id"],
            pool_id=pool["id"],
            symbol="TEST",
            legs=legs,
            net_type="CREDIT",
            price=Decimal("1.00"),
            sets=Decimal("2"),
            multiplier=Decimal("100"),
            total_fees=Decimal("2.00"),
            executed_at="2026-10-05T10:10:00-04:00",
            structure="SHORT_100P_LONG_95P",
        )
        self.assertEqual(op["net_cashflow"], "198.00")
        st1 = get_pool_status(self.conn, pool["id"], as_of_ny_date="2026-10-05")
        self.assertEqual(st1["pool_realized_pnl"], "0.00")
        self.assertEqual(st1["open_reserve"], "1000.00")
        self.assertEqual(st1["pool_balance"], "9000.00")
        self.assertEqual(st1["open_worst_loss_known"], "802.00")

        # T02: Preview then buy back 1 set @ 0.40 debit, close fee $1
        prev2 = preview_close_trade(self.conn, op["trade_id"], Decimal("1"), Decimal("0.40"), "DEBIT", Decimal("1.00"))
        self.assertEqual(prev2["this_close_gross_pnl"], "60.00")
        self.assertEqual(prev2["this_close_net_pnl"], "58.00")
        self.assertEqual(prev2["remaining_sets_after"], "1")
        self.assertEqual(prev2["reserve_released"], "500.00")

        cl2 = close_trade(
            self.conn,
            trade_id=op["trade_id"],
            close_qty=Decimal("1"),
            close_price=Decimal("0.40"),
            close_net_type="DEBIT",
            total_fees=Decimal("1.00"),
            executed_at="2026-10-07T11:15:00-04:00",
        )
        self.assertEqual(cl2["this_close_gross_pnl"], "60.00")
        self.assertEqual(cl2["this_close_net_pnl"], "58.00")
        st2 = get_pool_status(self.conn, pool["id"], as_of_ny_date="2026-10-07")
        self.assertEqual(st2["open_reserve"], "500.00")
        self.assertEqual(st2["pool_balance"], "9500.00")

        # T03: Buy back final 1 set @ 0.30 debit, close fee $1
        cl3 = close_trade(
            self.conn,
            trade_id=op["trade_id"],
            close_qty=Decimal("1"),
            close_price=Decimal("0.30"),
            close_net_type="DEBIT",
            total_fees=Decimal("1.00"),
            executed_at="2026-10-09T14:05:00-04:00",
        )
        self.assertEqual(cl3["this_close_net_pnl"], "68.00")
        self.assertEqual(cl3["trade_cumulative_realized_pnl"], "126.00")
        st3_fixed = get_pool_status(self.conn, pool["id"], as_of_ny_date="2026-10-09", basis_mode_override="FIXED")
        st3_realized = get_pool_status(self.conn, pool["id"], as_of_ny_date="2026-10-09", basis_mode_override="REALIZED")
        self.assertEqual(st3_fixed["open_reserve"], "0.00")
        self.assertEqual(st3_fixed["pool_balance"], "10000.00")
        self.assertEqual(st3_realized["pool_balance"], "10126.00")
        cash = compute_book_cash(self.conn, acc["id"])
        self.assertEqual(cash["base_currency_book_cash"], "10126.00")

    def test_T01_T03_via_generic_csv_fixture(self):
        """Run exact 3-row CSV fixture from Section 7 and verify T01-T03 numbers."""
        acc = create_account(self.conn, "DEMO", alias="DEMO", mode="DEMO", opening_cash=Decimal("10000"), opening_date="2026-01-01")
        pool = create_capital_pool(self.conn, acc["id"], "Demo 10k", Decimal("10000"), basis_mode="FIXED")
        res = commit_csv_import(self.conn, FIXTURE_CSV, acc["id"], pool_id=pool["id"], format_type="GENERIC_CSV")
        self.assertEqual(res["imported_count"], 3)
        self.assertEqual(res["skipped_count"], 0)
        st_fixed = get_pool_status(self.conn, pool["id"], as_of_ny_date="2026-10-09", basis_mode_override="FIXED")
        st_real = get_pool_status(self.conn, pool["id"], as_of_ny_date="2026-10-09", basis_mode_override="REALIZED")
        self.assertEqual(st_fixed["pool_realized_pnl"], "126.00")
        self.assertEqual(st_fixed["open_reserve"], "0.00")
        self.assertEqual(st_fixed["pool_balance"], "10000.00")
        self.assertEqual(st_real["pool_balance"], "10126.00")
        self.assertEqual(compute_book_cash(self.conn, acc["id"])["base_currency_book_cash"], "10126.00")

    def test_T04_lazy_weekly_quota_non_refund_and_independent_advanced(self):
        """T04: Lazy $100k, Main 50%, weekly 12.5%; open 2 sets ($500 each) then close all -> Main $50k, weekly $11,500, max 23 sets; Advanced unchanged."""
        acc = create_account(self.conn, "T04", mode="DEMO", opening_cash=Decimal("200000"), opening_date="2026-01-01")
        tpls = create_old_sheet_templates(self.conn, acc["id"], Decimal("100000"), Decimal("100000"), basis_mode="FIXED")
        lazy_main_id = tpls["lazy_main"]["id"]
        adv_bp_id = tpls["adv_bull_put"]["id"]

        legs = [
            {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2026-11-20", "right": "PUT", "strike": "580", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"},
            {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2026-11-20", "right": "PUT", "strike": "575", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"},
        ]
        op = open_trade(
            self.conn, acc["id"], "XSP", legs, "CREDIT", Decimal("1.00"), sets=Decimal("2"),
            pool_id=lazy_main_id, executed_at="2026-10-05T10:00:00-04:00",
        )
        close_trade(self.conn, op["trade_id"], Decimal("2"), Decimal("0.50"), "DEBIT", executed_at="2026-10-06T10:00:00-04:00")

        st_lazy = get_pool_status(self.conn, lazy_main_id, as_of_ny_date="2026-10-07")
        self.assertEqual(st_lazy["pool_balance"], "50000.00")
        self.assertEqual(st_lazy["weekly_quota"]["weekly_remaining"], "11500.00")

        sizing = size_position(
            self.conn, lazy_main_id, requested_sets=23, reserve_per_set=Decimal("500"),
            worst_loss_per_set_ex_fees=Decimal("400"), as_of_ny_date="2026-10-07",
        )
        self.assertEqual(sizing["max_allowed_sets"], 23)
        self.assertIn("按自訂預算上限", sizing["authority_label"])

        # Advanced pool completely untouched
        st_adv = get_pool_status(self.conn, adv_bp_id, as_of_ny_date="2026-10-07")
        self.assertEqual(st_adv["allocated_amount"], "60000.00")
        self.assertEqual(st_adv["pool_balance"], "60000.00")

    def test_T05_bull_put_vs_bear_put_reversal(self):
        """T05: 100/95 Put Credit 4.44 vs Debit 4.44."""
        bull_put = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "100", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "95", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"},
        ]
        bear_put = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "100", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "95", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"},
        ]
        p_bull = compute_payoff(bull_put, Decimal("4.44"), "CREDIT")
        p_bear = compute_payoff(bear_put, Decimal("4.44"), "DEBIT")
        self.assertEqual(p_bull["recognized"]["strategy_code"], "S04")
        self.assertEqual(p_bear["recognized"]["strategy_code"], "S08")
        self.assertEqual(p_bull["max_gross_profit"], "444.00")
        self.assertEqual(p_bull["max_gross_loss"], "56.00")
        self.assertEqual(p_bear["max_gross_profit"], "56.00")
        self.assertEqual(p_bear["max_gross_loss"], "444.00")
        self.assertEqual(p_bull["breakevens_gross"], ["95.56"])
        self.assertEqual(p_bear["breakevens_gross"], ["95.56"])
        self.assertEqual(evaluate_expiry_pnl(bull_put, Decimal("97"), Decimal("4.44"), "CREDIT")["gross_pnl"], Decimal("144.00"))
        self.assertEqual(evaluate_expiry_pnl(bear_put, Decimal("97"), Decimal("4.44"), "DEBIT")["gross_pnl"], Decimal("-144.00"))

        # Check intent mismatch Cantonese warning
        mismatch = compare_intent_vs_actual("S04", p_bear["recognized"], "DEBIT")
        self.assertFalse(mismatch["matches_intent"])
        self.assertTrue(mismatch["is_reversed"])
        self.assertIn("Bull Put Spread", mismatch["alert"])
        self.assertIn("Bear Put Spread", mismatch["alert"])

    def test_T06_take_profit_targets_and_net_fee_cap(self):
        """T06: Width 5 credit 1 (0.50/0.40/0.30) & debit 2 (3.50/3.80/4.10); credit 1 x 2 sets, fees $4, net $120 -> 0.38."""
        legs_c = [
            {"asset_class": "OPTION", "right": "PUT", "strike": "100", "side": "SELL", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "right": "PUT", "strike": "95", "side": "BUY", "ratio": "1", "multiplier": "100"},
        ]
        tp_c = compute_take_profit(legs_c, "CREDIT", Decimal("1.00"), width=Decimal("5"), tick_size=Decimal("0.01"))
        self.assertEqual([t["limit_price_per_share"] for t in tp_c["targets"]], ["0.50", "0.40", "0.30"])

        tp_d = compute_take_profit(legs_c, "DEBIT", Decimal("2.00"), width=Decimal("5"), tick_size=Decimal("0.01"))
        self.assertEqual([t["limit_price_per_share"] for t in tp_d["targets"]], ["3.50", "3.80", "4.10"])

        tp_net = compute_take_profit(
            legs_c, "CREDIT", Decimal("1.00"), sets=Decimal("2"), multiplier=Decimal("100"),
            total_roundtrip_fees=Decimal("4.00"), include_fees_in_target=True, tick_size=Decimal("0.01"),
            target_net_profit_dollars=Decimal("120.00"),
        )
        self.assertEqual(tp_net["custom_net_profit_target"]["limit_price_per_share"], "0.38")

    def test_T07_iron_condor_symmetric_and_asymmetric_wings(self):
        """T07: 90P/95P/105C/110C credit 1.20 -> max profit $120, loss $380, reserve $500, BE 93.80/106.20; 112C -> loss $580, reserve $700."""
        ic_sym = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "90", "side": "BUY", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "95", "side": "SELL", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "105", "side": "SELL", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "110", "side": "BUY", "ratio": "1", "multiplier": "100"},
        ]
        p1 = compute_payoff(ic_sym, Decimal("1.20"), "CREDIT")
        self.assertEqual(p1["recognized"]["strategy_code"], "S10")
        self.assertEqual(p1["max_gross_profit"], "120.00")
        self.assertEqual(p1["max_gross_loss"], "380.00")
        self.assertEqual(p1["breakevens_gross"], ["93.80", "106.20"])

        acc = create_account(self.conn, "T07", mode="DEMO")
        pool = create_capital_pool(self.conn, acc["id"], "P", Decimal("10000"))
        t_sym = open_trade(self.conn, acc["id"], "TEST", ic_sym, "CREDIT", Decimal("1.20"), pool_id=pool["id"])
        self.assertEqual(get_pool_status(self.conn, pool["id"])["open_reserve"], "500.00")

        # Asymmetric wing: change long call to 112
        ic_asym = [dict(l) for l in ic_sym]
        ic_asym[3]["strike"] = "112"
        p2 = compute_payoff(ic_asym, Decimal("1.20"), "CREDIT")
        self.assertEqual(p2["max_gross_profit"], "120.00")
        self.assertEqual(p2["max_gross_loss"], "580.00")

        pool2 = create_capital_pool(self.conn, acc["id"], "P2", Decimal("10000"))
        open_trade(self.conn, acc["id"], "TEST", ic_asym, "CREDIT", Decimal("1.20"), pool_id=pool2["id"])
        self.assertEqual(get_pool_status(self.conn, pool2["id"])["open_reserve"], "700.00")

    def test_T08_wheel_cycle_no_double_counting_premium(self):
        """T08: Short Put 100 credit 3 -> assigned 100 sh -> Sell 105 Call credit 2 -> assigned deliver -> $1,000 total cycle profit, 0 shares."""
        acc = create_account(self.conn, "T08", mode="DEMO", opening_cash=Decimal("10000"))
        pool = create_capital_pool(self.conn, acc["id"], "WheelPool", Decimal("10000"))
        put_leg = [{"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-10-16", "right": "PUT", "strike": "100", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"}]
        t_put = open_trade(
            self.conn, acc["id"], "TEST", put_leg, "CREDIT", Decimal("3.00"),
            pool_id=pool["id"], verified_cash=Decimal("10000"), executed_at="2026-09-20T10:00:00-04:00",
        )
        st_put = get_pool_status(self.conn, pool["id"])
        self.assertEqual(st_put["open_reserve"], "10000.00")
        self.assertEqual(st_put["open_worst_loss_known"], "9700.00")

        # Put assigned -> acquires 100 shares at adjusted cost basis $9,700 (Put reserve released, stock basis recorded!)
        asg_put = settle_trade(self.conn, t_put["trade_id"], "ASSIGNMENT", event_date="2026-10-16")
        self.assertEqual(asg_put["adjusted_stock_cost_basis"], "9700.00")
        self.assertEqual(asg_put["realized_pnl_now"], "0.00")
        st_stk = get_pool_status(self.conn, pool["id"])
        self.assertEqual(st_stk["open_reserve"], "9700.00")

        # Sell Covered Call 105 credit 2 (same root_trade_id)
        call_leg = [{"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "105", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"}]
        t_call = open_trade(
            self.conn, acc["id"], "TEST", call_leg, "CREDIT", Decimal("2.00"),
            pool_id=pool["id"], root_trade_id=t_put["root_trade_id"], parent_trade_id=asg_put["stock_trade_id"],
            chain_type="WHEEL", verified_stock_shares=Decimal("100"), executed_at="2026-10-19T10:00:00-04:00",
        )
        # Covered Call does NOT deduct stock principal again
        self.assertEqual(get_pool_status(self.conn, pool["id"])["open_reserve"], "9700.00")

        # Covered Call assigned -> deliver 100 shares at 105 -> total Wheel realized profit = $1,000 (300 + 200 + 500)!
        asg_call = settle_trade(self.conn, t_call["trade_id"], "ASSIGNMENT", event_date="2026-11-20")
        self.assertEqual(asg_call["remaining_shares_for_symbol"], "0")
        self.assertEqual(asg_call["wheel_realized_net_pnl"], "1000.00")

        chain = get_chain_summary(self.conn, t_put["root_trade_id"])
        self.assertEqual(chain["cumulative_realized_net_pnl"], "1000.00")
        self.assertFalse(chain["has_open_positions"])
        # Cash check: $10,000 + $300 - $10,000 + $200 + $10,500 = $11,000 (exact $1,000 profit!)
        self.assertEqual(compute_book_cash(self.conn, acc["id"])["base_currency_book_cash"], "11000.00")

    def test_T09_roll_separates_realized_loss_from_cumulative_cashflow(self):
        """T09: Open credit 3 -> buy back debit 5 -> open new credit 6 => old realized -$200, cum cashflow +$400, new still open."""
        acc = create_account(self.conn, "T09", mode="DEMO")
        old_legs = [{"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-10-16", "right": "PUT", "strike": "100", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"}]
        new_legs = [{"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "95", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"}]
        t1 = open_trade(self.conn, acc["id"], "TEST", old_legs, "CREDIT", Decimal("3.00"), executed_at="2026-10-01T10:00:00-04:00")
        r = roll_trade(
            self.conn, old_trade_id=t1["trade_id"], close_qty=Decimal("1"), close_price=Decimal("5.00"),
            new_legs=new_legs, new_net_type="CREDIT", new_price=Decimal("6.00"), executed_at="2026-10-10T10:00:00-04:00",
        )
        self.assertEqual(r["roll_classification"], "Roll Down and Forward")
        self.assertEqual(r["close_result"]["this_close_net_pnl"], "-200.00")
        self.assertEqual(r["chain_summary"]["cumulative_realized_net_pnl"], "-200.00")
        self.assertEqual(r["chain_summary"]["cumulative_net_cashflow"], "400.00")
        self.assertTrue(r["chain_summary"]["has_open_positions"])

    def test_T10_tqqq_covered_then_naked_call_and_personal_nvda_2_1(self):
        """T10: TQQQ 100 shares + 1 Short Call (covered) vs +2 Short Calls (2nd missing 100 sh); NVDA 2:1 (no shares) warns naked call & $31k Put."""
        c1 = [{"asset_class": "OPTION", "symbol": "TQQQ", "expiry": "2026-11-20", "right": "CALL", "strike": "80", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"}]
        rec1 = recognize_strategy(c1, verified_stock_shares=Decimal("100"), sets=Decimal("1"))
        self.assertEqual(rec1["strategy_code"], "L7_COVERED_CALL")
        self.assertFalse(rec1["has_unbounded_risk"])
        self.assertEqual(rec1["coverage"]["covered_call_shares"], "100")

        rec2 = recognize_strategy(c1, verified_stock_shares=Decimal("100"), sets=Decimal("2"))
        self.assertTrue(rec2["has_unbounded_risk"])
        self.assertEqual(rec2["coverage"]["uncovered_call_shares_by_stock"], "100")

        nvda_2_1 = [
            {"asset_class": "OPTION", "symbol": "NVDA", "expiry": "2026-11-20", "right": "PUT", "strike": "155", "multiplier": "100", "ratio": "2", "side": "SELL", "open_action": "STO"},
            {"asset_class": "OPTION", "symbol": "NVDA", "expiry": "2026-11-20", "right": "CALL", "strike": "155", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"},
        ]
        rec_mc = recognize_strategy(nvda_2_1, verified_stock_shares=Decimal("0"))
        self.assertEqual(rec_mc["strategy_code"], "PERSONAL_MC_2_1")
        self.assertTrue(rec_mc["has_unbounded_risk"])
        self.assertEqual(rec_mc["coverage"]["short_put_shares_if_assigned"], "200")
        self.assertEqual(rec_mc["coverage"]["short_put_assignment_cash"], "31000.00")

    def test_T11_long_straddle_and_long_collar(self):
        """T11: 100 Straddle debit 7 -> BE 93/107, max loss $700; 100 sh @ 100 + 95P - 110C net debit 1 -> max loss $600, max profit $900."""
        straddle = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "100", "multiplier": "100", "ratio": "1", "side": "BUY"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "100", "multiplier": "100", "ratio": "1", "side": "BUY"},
        ]
        ps = compute_payoff(straddle, Decimal("7.00"), "DEBIT")
        self.assertEqual(ps["recognized"]["strategy_code"], "S11")
        self.assertEqual(ps["breakevens_gross"], ["93.00", "107.00"])
        self.assertEqual(ps["max_gross_loss"], "700.00")
        self.assertTrue(ps["has_unbounded_profit"])

        collar = [
            {"asset_class": "STOCK", "symbol": "TEST", "right": "STOCK", "strike": "100", "multiplier": "1", "ratio": "100", "side": "BUY"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "95", "multiplier": "100", "ratio": "1", "side": "BUY"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "110", "multiplier": "100", "ratio": "1", "side": "SELL"},
        ]
        pc = compute_payoff(collar, Decimal("1.00"), "DEBIT")
        self.assertEqual(pc["recognized"]["strategy_code"], "S13")
        self.assertEqual(pc["max_gross_loss"], "600.00")
        self.assertEqual(pc["max_gross_profit"], "900.00")

    def test_T12_protective_put_and_long_put(self):
        """T12: 100 sh @ 100 + 95P debit 2 -> max loss $700; Long 100P debit 3 -> max profit at S=0 is $9,700 (NOT infinite!)."""
        pp = [
            {"asset_class": "STOCK", "symbol": "TEST", "right": "STOCK", "strike": "100", "multiplier": "1", "ratio": "100", "side": "BUY"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "95", "multiplier": "100", "ratio": "1", "side": "BUY"},
        ]
        p_pp = compute_payoff(pp, Decimal("2.00"), "DEBIT")
        self.assertEqual(p_pp["recognized"]["strategy_code"], "S12")
        self.assertEqual(p_pp["max_gross_loss"], "700.00")

        lp = [{"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "100", "multiplier": "100", "ratio": "1", "side": "BUY"}]
        p_lp = compute_payoff(lp, Decimal("3.00"), "DEBIT")
        self.assertEqual(p_lp["recognized"]["strategy_code"], "S06")
        self.assertEqual(p_lp["max_gross_profit"], "9700.00")
        self.assertFalse(p_lp["has_unbounded_profit"])

    def test_T13_bull_call_bear_call_and_long_call(self):
        """T13: 100/105 Bull Call debit 2 -> +300/-200 BE 102; Bear Call credit 2 -> +200/-300 BE 102; Long 100C debit 3 -> BE 103, max loss $300."""
        bc = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "100", "multiplier": "100", "ratio": "1", "side": "BUY"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "105", "multiplier": "100", "ratio": "1", "side": "SELL"},
        ]
        p_bc = compute_payoff(bc, Decimal("2.00"), "DEBIT")
        self.assertEqual(p_bc["recognized"]["strategy_code"], "S03")
        self.assertEqual(p_bc["max_gross_profit"], "300.00")
        self.assertEqual(p_bc["max_gross_loss"], "200.00")
        self.assertEqual(p_bc["breakevens_gross"], ["102.00"])

        bear_c = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "100", "multiplier": "100", "ratio": "1", "side": "SELL"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "105", "multiplier": "100", "ratio": "1", "side": "BUY"},
        ]
        p_bear_c = compute_payoff(bear_c, Decimal("2.00"), "CREDIT")
        self.assertEqual(p_bear_c["recognized"]["strategy_code"], "S09")
        self.assertEqual(p_bear_c["max_gross_profit"], "200.00")
        self.assertEqual(p_bear_c["max_gross_loss"], "300.00")
        self.assertEqual(p_bear_c["breakevens_gross"], ["102.00"])

        lc = [{"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "CALL", "strike": "100", "multiplier": "100", "ratio": "1", "side": "BUY"}]
        p_lc = compute_payoff(lc, Decimal("3.00"), "DEBIT")
        self.assertEqual(p_lc["recognized"]["strategy_code"], "S01")
        self.assertEqual(p_lc["breakevens_gross"], ["103.00"])
        self.assertEqual(p_lc["max_gross_loss"], "300.00")

    def test_T14_csv_dedup_rollback_reimport_same_price_diff_id_and_json_restore(self):
        """T14: Double CSV import (no dup), rollback & re-import, same-price different execution_id (no drop), CSV formula injection defense, JSON export & restore exact match."""
        acc = create_account(self.conn, "T14", alias="DEMO", mode="DEMO", opening_cash=Decimal("10000"), opening_date="2026-01-01")
        pool = create_capital_pool(self.conn, acc["id"], "P14", Decimal("10000"))

        # 1st import
        r1 = commit_csv_import(self.conn, FIXTURE_CSV, acc["id"], pool_id=pool["id"])
        self.assertEqual(r1["imported_count"], 3)

        # 2nd identical import -> 0 imported, 3 DUPLICATE
        prev_dup = preview_csv_import(self.conn, FIXTURE_CSV, acc["id"])
        self.assertEqual(prev_dup["counts"]["DUPLICATE"], 3)
        r2 = commit_csv_import(self.conn, FIXTURE_CSV, acc["id"], pool_id=pool["id"])
        self.assertEqual(r2["imported_count"], 0)

        # Rollback 1st batch and re-import
        rb = rollback_import_batch(self.conn, r1["batch_id"])
        self.assertEqual(rb["removed_executions"], 3)
        self.assertEqual(compute_book_cash(self.conn, acc["id"])["base_currency_book_cash"], "10000.00")

        r3 = commit_csv_import(self.conn, FIXTURE_CSV, acc["id"], pool_id=pool["id"])
        self.assertEqual(r3["imported_count"], 3)

        # Same price & timestamp, DIFFERENT execution_id -> MUST NOT drop either!
        same_price_csv = (
            "account,execution_id,trade_id,time_iso,symbol,expiry,structure,action,net_type,price,sets,multiplier,total_fees_usd\n"
            "DEMO,SP1,TR_SP1,2026-10-12T10:00:00-04:00,TEST,2026-11-20,SHORT_100P_LONG_95P,OPEN,CREDIT,1.00,1,100,1.00\n"
            "DEMO,SP2,TR_SP2,2026-10-12T10:00:00-04:00,TEST,2026-11-20,SHORT_100P_LONG_95P,OPEN,CREDIT,1.00,1,100,1.00\n"
        )
        r_sp = commit_csv_import(self.conn, same_price_csv, acc["id"], pool_id=pool["id"])
        self.assertEqual(r_sp["imported_count"], 2)

        # CSV export formula injection defense
        open_trade(
            self.conn, acc["id"], "TEST",
            [{"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "90", "side": "BUY"}],
            "DEBIT", Decimal("1.00"), pool_id=pool["id"], notes={"entry_reason": "=CMD|' /C calc'!A0"},
        )
        csv_out = export_executions_csv(self.conn, acc["id"])
        self.assertIn("'=CMD|", csv_out)

        # Versioned JSON export -> wipe DB -> preview -> restore -> exact match per account!
        snap = export_versioned_json(self.conn)
        prev_res = preview_json_restore(self.conn, snap)
        self.assertTrue(prev_res["is_preview"])
        restored = restore_versioned_json(self.conn, snap, db_path=self.db_path)
        self.assertTrue(restored["verification_passed"])
        self.assertEqual(restored["expected_checksums"], restored["actual_checksums"])

    def test_T15_edge_guards_cancel_missing_quote_dup_pool_overrun_xsp_cash(self):
        """T15: Order cancel release, missing quote (no zero fill + dynamic pause), duplicate pool block, overrun negative, non-standard block, XSP cash settlement (no stock)."""
        acc = create_account(self.conn, "T15", mode="DEMO", opening_cash=Decimal("10000"))
        parent = create_capital_pool(self.conn, acc["id"], "Parent", Decimal("10000"), pool_mode="INDEPENDENT", basis_mode="DYNAMIC")
        c1 = create_capital_pool(self.conn, acc["id"], "Child1", Decimal("0"), pool_mode="SHARED", basis_mode="DYNAMIC", allocation_pct=Decimal("0.60"), parent_pool_id=parent["id"])
        # Duplicate principal allocation (>100%) MUST fail!
        with self.assertRaises(ValueError):
            create_capital_pool(self.conn, acc["id"], "Child2_Over", Decimal("0"), pool_mode="SHARED", basis_mode="DYNAMIC", allocation_pct=Decimal("0.50"), parent_pool_id=parent["id"])

        # Working order reserves then cancel releases!
        ord1 = create_working_order(self.conn, acc["id"], "XSP", "OPEN", Decimal("2"), Decimal("1000.00"), pool_id=c1["id"])
        self.assertEqual(get_pool_status(self.conn, c1["id"])["working_order_reserve"], "1000.00")
        cancel_order(self.conn, ord1["id"])
        self.assertEqual(get_pool_status(self.conn, c1["id"])["working_order_reserve"], "0.00")

        # Open XSP Bull Put WITHOUT quote -> unrealized reports missing_quote_count=1 (never 0!), dynamic sizing pauses!
        xsp_legs = [
            {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2026-10-16", "right": "PUT", "strike": "580", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"},
            {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2026-10-16", "right": "PUT", "strike": "575", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"},
        ]
        # Overrun: 15 sets * $500 = $7,500 > $6,000 child pool -> negative balance -$1,500 recorded with warning!
        t_xsp = open_trade(self.conn, acc["id"], "XSP", xsp_legs, "CREDIT", Decimal("1.00"), sets=Decimal("15"), pool_id=c1["id"], fees_unknown=True)
        unreal = compute_unrealized_summary(self.conn, acc["id"], pool_id=c1["id"])
        self.assertEqual(unreal["missing_quote_count"], 1)
        self.assertIsNone(unreal["items"][0]["unrealized_net_pnl"])

        st_over = get_pool_status(self.conn, c1["id"])
        self.assertTrue(st_over["is_overrun"])
        self.assertEqual(st_over["pool_balance"], "-1500.00")
        self.assertTrue(st_over["dynamic_sizing_paused"])

        sz_paused = size_position(self.conn, c1["id"], 1, Decimal("500"), Decimal("400"))
        self.assertTrue(sz_paused["sizing_blocked"])

        # Non-standard contract blocked from standard spread sizing/payoff
        non_std = [{"asset_class": "OPTION", "symbol": "ADJ", "expiry": "2026-11-20", "right": "PUT", "strike": "100", "multiplier": "100", "ratio": "1", "side": "SELL", "is_standard": False}]
        p_ns = compute_payoff(non_std, Decimal("1.00"), "CREDIT")
        self.assertTrue(p_ns["same_expiry_formula_blocked"])

        # XSP European cash settlement -> NEVER creates stock!
        settle_res = settle_trade(self.conn, t_xsp["trade_id"], "ASSIGNMENT", event_date="2026-10-16", underlying_price=Decimal("578"))
        self.assertEqual(settle_res["event_type"], "CASH_SETTLEMENT")
        self.assertFalse(settle_res["stock_created"])
        stk_cnt = self.conn.execute("SELECT COUNT(*) AS c FROM position_lots WHERE account_id = ? AND asset_class = 'STOCK'", (acc["id"],)).fetchone()["c"]
        self.assertEqual(stk_cnt, 0)

    def test_T16_leaps_pmcc_short_roll_and_calendar_multi_expiry(self):
        """T16: LEAPS Call stays open while near Short Call rolls with link; Calendar blocked from same-expiry formula."""
        acc = create_account(self.conn, "T16", mode="DEMO")
        leaps_leg = [{"asset_class": "OPTION", "symbol": "AAPL", "expiry": "2028-01-21", "right": "CALL", "strike": "180", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"}]
        t_leaps = open_trade(self.conn, acc["id"], "AAPL", leaps_leg, "DEBIT", Decimal("55.00"), executed_at="2026-10-01T10:00:00-04:00")

        sc1_leg = [{"asset_class": "OPTION", "symbol": "AAPL", "expiry": "2026-11-20", "right": "CALL", "strike": "240", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"}]
        t_sc1 = open_trade(
            self.conn, acc["id"], "AAPL", sc1_leg, "CREDIT", Decimal("3.00"),
            root_trade_id=t_leaps["root_trade_id"], parent_trade_id=t_leaps["trade_id"], chain_type="ROLL",
            executed_at="2026-10-01T10:05:00-04:00",
        )
        sc2_leg = [{"asset_class": "OPTION", "symbol": "AAPL", "expiry": "2026-12-18", "right": "CALL", "strike": "245", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"}]
        rolled = roll_trade(
            self.conn, t_sc1["trade_id"], Decimal("1"), Decimal("1.00"),
            sc2_leg, "CREDIT", Decimal("3.50"), executed_at="2026-11-10T10:00:00-05:00",
        )
        self.assertEqual(rolled["close_result"]["this_close_net_pnl"], "200.00")
        # LEAPS leg still open!
        leaps_lot = self.conn.execute("SELECT status FROM position_lots WHERE trade_id = ?", (t_leaps["trade_id"],)).fetchone()
        self.assertEqual(leaps_lot["status"], "OPEN")
        # Not treated as holding stock!
        stk_cnt = self.conn.execute("SELECT COUNT(*) AS c FROM position_lots WHERE account_id = ? AND asset_class = 'STOCK'", (acc["id"],)).fetchone()["c"]
        self.assertEqual(stk_cnt, 0)

        # Calendar spread payoff check: blocked from same-expiry formula
        cal_legs = [
            {"asset_class": "OPTION", "symbol": "AAPL", "expiry": "2027-01-15", "right": "CALL", "strike": "230", "multiplier": "100", "ratio": "1", "side": "BUY"},
            {"asset_class": "OPTION", "symbol": "AAPL", "expiry": "2026-11-20", "right": "CALL", "strike": "230", "multiplier": "100", "ratio": "1", "side": "SELL"},
        ]
        p_cal = compute_payoff(cal_legs, Decimal("4.00"), "DEBIT")
        self.assertEqual(p_cal["recognized"]["strategy_code"], "EXTRA_CALENDAR")
        self.assertTrue(p_cal["same_expiry_formula_blocked"])

    def test_T17_tick_rounding_and_closing_legs_no_reverse_open(self):
        """T17: Tick 0.05 -> buyback cap 0.427 floors to 0.40, sell floor 3.821 ceils to 3.85; T01 close legs are BTC 100P / STC 95P and never open Bear Put."""
        legs_t01 = [
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "100", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"},
            {"asset_class": "OPTION", "symbol": "TEST", "expiry": "2026-11-20", "right": "PUT", "strike": "95", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"},
        ]
        # Credit: entry 1.00, target 57.3% -> raw buyback 0.427 -> floor to 0.05 = 0.40
        tp_buyback = compute_take_profit(
            legs_t01, "CREDIT", Decimal("1.00"), target_pcts=[Decimal("0.573")], tick_size=Decimal("0.05"), width=Decimal("5")
        )
        self.assertEqual(tp_buyback["targets"][0]["limit_price_per_share"], "0.40")
        self.assertEqual([l["close_action"] for l in tp_buyback["closing_legs"]], ["BTC", "STC"])

        # Debit: entry 2.00, width 5, target 60.7% -> 2 + 0.607*3 = 3.821 -> ceil to 0.05 = 3.85
        tp_sell = compute_take_profit(
            legs_t01, "DEBIT", Decimal("2.00"), target_pcts=[Decimal("0.607")], tick_size=Decimal("0.05"), width=Decimal("5")
        )
        self.assertEqual(tp_sell["targets"][0]["limit_price_per_share"], "3.85")

        # Closing T01 in DB does NOT open a new Bear Put trade!
        acc = create_account(self.conn, "T17", mode="DEMO")
        op = open_trade(self.conn, acc["id"], "TEST", legs_t01, "CREDIT", Decimal("1.00"), sets=Decimal("2"))
        close_trade(self.conn, op["trade_id"], Decimal("2"), Decimal("0.40"), "DEBIT")
        trades = self.conn.execute("SELECT strategy_code, status FROM trades WHERE account_id = ?", (acc["id"],)).fetchall()
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["strategy_code"], "S04")
        self.assertEqual(trades[0]["status"], "CLOSED")


if __name__ == "__main__":
    unittest.main()
