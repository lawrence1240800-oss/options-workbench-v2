"""Offline acceptance tests. Only temporary SQLite files and synthetic data."""

import os
import tempfile
import unittest
from unittest.mock import patch

from backend import main, ledger, capital, manage241, corrections241
from backend.strategies import parse_structure_code
from backend.money import d
from backend.sync_dedup import create_encrypted_backup, decrypt_and_verify_backup

ACC = "ACC_PAPER"
S = "SHORT_100P_LONG_95P"
EXP = "2027-02-19"


def trade(c, pid, symbol="TEST", account=ACC):
    return ledger.open_trade(
        c,
        account,
        symbol,
        parse_structure_code(S, symbol, EXP),
        "CREDIT",
        d("1.00"),
        sets=d(2),
        pool_id=pid,
        total_fees=d(2),
        structure=S,
        executed_at="2026-01-15T10:00:00-05:00",
        notes={"other": "keep"},
    )["trade_id"]


class Tests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        env = patch.dict(
            os.environ,
            dict(
                WORKBENCH_ENV="isolated_test",
                WORKBENCH_STORAGE_BACKEND="sqlite_isolated",
                WORKBENCH_AUTH_PROVIDER="local_test",
                WORKBENCH_DB_PATH=td.name + "/account.db",
                WORKBENCH_AUTH_DB_PATH=td.name + "/auth.db",
                WORKBENCH_USERS_DIR=td.name + "/users",
                WORKBENCH_PRIVATE_AUTH="false",
            ),
            clear=True,
        )
        env.start()
        self.addCleanup(env.stop)
        self.c = main._conn()
        self.addCleanup(self.c.close)
        self.p = capital.create_capital_pool(self.c, ACC, "Pool A", d(10000))["id"]

    def get(self, table, key):
        return dict(self.c.execute("SELECT * FROM " + table + " WHERE id=?", (key,)).fetchone())

    def run_change(self, target=None, changes=None, kind="pool", undo=None, review=False):
        with manage241.unit(main, ACC) as (c, o):
            r = manage241.Change(
                kind=kind,
                account_id=ACC,
                target_id=target or self.p,
                expected_version=manage241.get_ledger_version(c, o, ACC)["version"],
                changes=changes or {},
                reason="test",
                undo_version=undo,
            )
            res = manage241.handle(c, o, r)
        if review:
            return r, res
        return self.commit(r, res)

    def commit(self, r, res):
        with manage241.unit(main, ACC) as (c, o):
            return manage241.handle(c, o, r.model_copy(update=dict(preview_id=res["preview_id"])))

    def view(self):
        return capital.get_account_capital_overview(self.c, ACC)["strategy_budgets"]

    def make(self):
        return trade(self.c, self.p)

    def load(self, t):
        return corrections241.load(self.c, ACC, t)

    def fills(self, t):
        return corrections241.editable(self.load(t), True)["fills"]

    def close(self, t, n=1):
        ledger.close_trade(
            self.c, t, d(n), d("0.40"), "DEBIT", total_fees=d("1.00"), executed_at="2026-01-20T14:00:00Z"
        )

    def test_preview_no_write_and_guarded_commit(self):
        r, res = self.run_change(changes={"name": "Pool B"}, review=True)
        self.assertEqual(self.get("capital_pools", self.p)["name"], "Pool A")
        with self.assertRaisesRegex(Exception, "409"):
            self.commit(r.model_copy(update={"reason": "changed"}), res)
        self.assertEqual(self.commit(r, res)["ledger_version"], 1)
        with self.assertRaisesRegex(Exception, "409"):
            self.commit(r, res)
        self.assertEqual(self.view()[0]["name"], "Pool B")

    def test_duplicate_create_normalization(self):
        with self.assertRaisesRegex(ValueError, "同名"):
            capital.create_capital_pool(self.c, ACC, "  Ｐool  a ", d(1))
        self.c.rollback()
        capital.create_capital_pool(self.c, "ACC_LIVE", "pool a", d(1))
        self.assertEqual(len(self.view()), 1)

    def test_duplicate_edit_restore(self):
        self.run_change(changes={"state": "REMOVED"})
        self.assertFalse(self.view())
        capital.create_capital_pool(self.c, ACC, "pool A", d(1))
        with self.assertRaisesRegex(Exception, "同名"):
            self.run_change(changes={"state": "ACTIVE"})

    def test_soft_remove_and_undo(self):
        self.run_change(changes={"state": "REMOVED"})
        with self.assertRaisesRegex(ValueError, "已封存"):
            self.make()
        self.run_change(undo=1)
        self.assertEqual(self.view()[0]["pool_id"], self.p)
        self.run_change(undo=2)
        self.assertFalse(self.view())

    def test_sizing(self):
        self.run_change(
            changes=dict(
                allocation_pct="0.5", max_single_trade_pct="0.02", cash_buffer="2000", weekly_limit_pct="0.20"
            )
        )
        self.assertEqual(self.view()[0]["effective_cap"], "80.00")
        result = capital.size_position(self.c, self.p, 2, d(500), d(40), fee_per_set=d(1))
        self.assertEqual(result["max_allowed_sets"], 1)
        self.run_change(changes={"initial_capital": "12000"})
        self.assertEqual(self.view()[0]["effective_cap"], "100.00")
        self.run_change(changes={"max_single_trade_amount": "60"})
        self.assertEqual(self.view()[0]["effective_cap"], "60.00")

    def test_bad_fields(self):
        for changes in (
            {"account_id": "ACC_LIVE"},
            {"initial_capital": "-1"},
            {"weekly_limit_pct": "1.1"},
            {"max_single_trade_amount": "NaN"},
            {"cash_buffer": "12000"},
            {"name": " "},
            {"allocation_pct": "0"},
        ):
            with self.assertRaises(Exception) as caught:
                self.run_change(changes=changes)
            self.assertEqual(caught.exception.status_code, 400)

    def test_busy_and_archive(self):
        t = self.make()
        for change in ({"state": "REMOVED"}, {"state": "ARCHIVED"}, {"initial_capital": "100"}):
            with self.assertRaises(Exception):
                self.run_change(changes=change)
        self.close(t, 2)
        with self.assertRaisesRegex(Exception, "歷史"):
            self.run_change(changes={"state": "REMOVED"})
        self.run_change(changes={"state": "ARCHIVED"})
        self.assertFalse(self.view())
        self.assertEqual(self.get("trades", t)["status"], "CLOSED")
        self.run_change(changes={"state": "ACTIVE"})
        self.assertEqual(self.view()[0]["pool_realized_pnl"], "117.00")

    def test_working_order(self):
        ledger.create_working_order(self.c, ACC, "TEST", "OPEN", d(2), d(500), pool_id=self.p)
        with self.assertRaisesRegex(Exception, "訂單"):
            self.run_change(changes={"state": "ARCHIVED"})

    def test_child_limits(self):
        def child(name, pct):
            return capital.create_capital_pool(
                self.c, ACC, name, d(0), pool_mode="SHARED", parent_pool_id=self.p, allocation_pct=d(pct)
            )["id"]

        b = child("B", "0.4")
        child("C", "0.6")
        with self.assertRaisesRegex(Exception, "100%"):
            self.run_change(b, {"allocation_pct": "0.5"})
        with self.assertRaisesRegex(Exception, "子池"):
            self.run_change(changes={"state": "REMOVED"})
        self.run_change(b, {"state": "REMOVED"})
        child("D", "0.4")
        with self.assertRaisesRegex(Exception, "100%"):
            self.run_change(b, {"state": "ACTIVE"})

    def test_wrong_account(self):
        p = capital.create_capital_pool(self.c, "ACC_LIVE", "other", d(20))["id"]
        with self.assertRaisesRegex(Exception, "戶口"):
            self.run_change(p, {"name": "oops"})
        t = trade(self.c, p, account="ACC_LIVE")
        with self.assertRaisesRegex(Exception, "戶口"):
            self.run_change(t, {"entry_reason": "bad"}, "trade")
        with self.assertRaisesRegex(Exception, "戶口"):
            self.run_change(self.make(), {"pool_id": p}, "trade")

    def test_metadata_and_undo(self):
        t = self.make()
        self.run_change(t, {"entry_reason": "核對", "tags": ["報表", "報表"]}, "trade")
        import json

        self.assertEqual(
            json.loads(self.get("trades", t)["notes_json"]), {"other": "keep", "entry_reason": "核對"}
        )
        self.assertEqual(json.loads(self.get("trades", t)["tags_json"]), ["報表"])
        self.run_change(t, kind="trade", undo=1)
        self.assertEqual(self.get("trades", t)["tags_json"], "[]")

    def test_partial_reprice_fee_and_undo(self):
        t = self.make()
        self.close(t)
        before = self.load(t)
        f = self.fills(t)
        f[0].update(price="1.20", total_fees="3.01")
        f[1].update(price="0.50", total_fees="0.00")
        self.run_change(t, {"fills": f}, "trade")
        new = self.load(t)
        self.assertEqual(
            corrections241.impact(new),
            dict(net_cash="186.99", remaining="1", position="PARTIAL", realized="68.49"),
        )
        for k in before:
            self.assertEqual([r["id"] for r in before[k]], [r["id"] for r in new[k]])
        self.run_change(t, kind="trade", undo=1)
        self.assertEqual(corrections241.impact(before), corrections241.impact(self.load(t)))

    def test_closed_reopen_change_contract(self):
        t = self.make()
        self.close(t, 2)
        f = self.fills(t)
        f[0].update(qty="3", executed_at_utc="2025-12-23T13:05:00-05:00")
        self.run_change(
            t, dict(fills=f, symbol="XYZ", expiry="2027-03-19", structure="SHORT_95P_LONG_90P"), "trade"
        )
        new = self.load(t)
        self.assertEqual(new["position_lots"][0]["contract_key"], "XYZ|2027-03-19|SHORT_95P_LONG_90P")
        self.assertEqual(new["trades"][0]["first_open_month"], "2025-12")
        self.assertEqual(new["trades"][0]["status"], "PARTIAL")
        self.assertIsNone(new["trades"][0]["closed_at_utc"])
        self.assertEqual(new["position_lots"][0]["remaining_qty"], "1")

    def test_zero_fee_to_positive_and_move(self):
        t = self.make()
        f = self.fills(t)
        f[0]["total_fees"] = "0"
        self.run_change(t, {"fills": f}, "trade")
        self.run_change(t, {"pool_id": None}, "trade")
        self.assertTrue(all(x["pool_id"] is None for x in self.load(t)["cash_ledger"]))
        self.assertEqual(corrections241.impact(self.load(t))["net_cash"], "200.00")
        self.assertEqual(self.view()[0]["total_used"], "0.00")

    def test_open_overclose_overdate(self):
        t = self.make()
        self.close(t)
        before = self.load(t)
        for field, value in (
            ("qty", "3"),
            ("price", "-1"),
            ("executed_at_utc", "2020-01-01"),
            ("total_fees", "0.009"),
        ):
            f = self.fills(t)
            f[1][field] = value
            with self.assertRaises(Exception):
                self.run_change(t, {"fills": f}, "trade")
        self.assertEqual(before, self.load(t))

    def test_broker_readonly(self):
        t = self.make()
        self.c.execute("UPDATE executions SET broker_execution_id='external' WHERE trade_id=?", (t,))
        self.c.commit()
        with self.assertRaisesRegex(Exception, "備註"):
            self.run_change(t, dict(symbol="ABC"), "trade")
        self.run_change(t, dict(tags=["匯入"]), "trade")

    def test_mismatched_contract_is_locked(self):
        t = self.make()
        self.c.execute("UPDATE contract_legs SET strike='96' WHERE trade_id=? AND side='BUY'", (t,))
        self.c.commit()
        with self.assertRaisesRegex(Exception, "備註"):
            self.run_change(t, dict(symbol="ABC"), "trade")

    def test_two_edited_closes_cannot_create_a_duplicate(self):
        t = self.make()
        self.close(t)
        ledger.close_trade(
            self.c, t, d(1), d("0.3"), "DEBIT", total_fees=d(1), executed_at="2026-01-21T14:00:00Z"
        )
        before = self.load(t)
        fills = self.fills(t)
        fills[1]["price"] = "0.52"
        fills[2] = dict(fills[1])
        with self.assertRaisesRegex(Exception, "重複"):
            self.run_change(t, dict(fills=fills), "trade")
        self.assertEqual(before, self.load(t))

    def test_archived_pool_prevents_financial_replay(self):
        t = self.make()
        self.close(t, 2)
        self.run_change(changes={"state": "ARCHIVED"})
        with self.assertRaisesRegex(Exception, "備註"):
            self.run_change(t, dict(symbol="ABC"), "trade")
        self.run_change(t, dict(tags=["已核對"]), "trade")

    def test_duplicate_trade(self):
        t = self.make()
        trade(self.c, self.p, "XYZ")
        with self.assertRaisesRegex(Exception, "重複"):
            self.run_change(t, dict(symbol="XYZ"), "trade")

    def test_rollback_if_event_failure(self):
        t = self.make()
        f = self.fills(t)
        f[0]["price"] = "2"
        old = self.load(t)
        with patch.object(manage241, "bump_ledger_version", side_effect=RuntimeError("simulated crash")):
            with self.assertRaisesRegex(RuntimeError, "simulated"):
                self.run_change(t, {"fills": f}, "trade")
        self.assertEqual(self.load(t), old)

    def test_sync_notification_omits_private_edit_details(self):
        from backend.sync_dedup import get_ledger_events_since
        self.run_change(changes={"name": "Updated"})
        with manage241.unit(main, ACC) as (c, o):
            self.assertEqual(get_ledger_events_since(c, o, ACC, 0)[0]["summary"], {})
            self.assertEqual(manage241.events(c, o, ACC)[0]["after"]["name"], "Updated")

    def test_private_access(self):
        with patch.dict(os.environ, {"WORKBENCH_PRIVATE_AUTH": "true"}):
            with self.assertRaisesRegex(Exception, "401"):
                self.run_change(changes={"name": "forbidden"})

    def test_backup(self):
        t = self.make()
        self.run_change(t, dict(symbol="XYZ"), "trade")
        phrase = "isolated-backup-test-only-passphrase"
        bundle = create_encrypted_backup(self.c, phrase)
        out = decrypt_and_verify_backup(bundle, phrase)
        self.assertIn("XYZ", str(out))


if __name__ == "__main__":
    unittest.main()
