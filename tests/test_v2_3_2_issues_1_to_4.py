"""V2.3.2 Regression Suite for Issues 1–4 + Isolated Synthetic JSON Export/Restore Verification."""
from __future__ import annotations

import asyncio
import json
import unittest
from typing import Any, Dict, Optional

from backend.db import resolve_workspace_db_path
from backend.main import app


class _ASGIHelper:
    def request(
        self,
        method: str,
        path: str,
        json_body: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        raw = json.dumps(json_body).encode("utf-8") if json_body is not None else b""
        hdrs = [(b"content-type", b"application/json")] if json_body is not None else []
        for k, v in (headers or {}).items():
            hdrs.append((k.lower().encode("utf-8"), v.encode("utf-8")))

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

            qs = path.split("?", 1)[1].encode("utf-8") if "?" in path else b""
            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": method,
                "scheme": "http",
                "path": path.split("?", 1)[0],
                "query_string": qs,
                "headers": hdrs,
            }
            await app(scope, receive, send)
            body_text = b"".join(chunks).decode("utf-8")
            try:
                parsed = json.loads(body_text) if body_text else None
            except Exception:
                parsed = body_text
            return {"status": status, "json": parsed}

        return asyncio.run(_run())

    def post(self, path: str, json_body: Dict[str, Any], headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        return self.request("POST", path, json_body, headers)

    def get(self, path: str, headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        return self.request("GET", path, None, headers)


class TestV232Issues1To4(unittest.TestCase):
    def setUp(self) -> None:
        self.client = _ASGIHelper()

    # ---- Issue 1: Per-leg total contracts vs per-set ratio vs sets (NO double multiplication!) ----
    def test_issue_1_ocr_two_sets_matches_manual_s04_exactly(self) -> None:
        text_2sets = (
            "NVDA Dec31\u201926 155/145 Bull Put\n"
            "Sell 2 Dec31\u201926 155 Put (100)\n"
            "Buy 2 Dec31\u201926 145 Put (100)\n"
            "Quantity 2\n"
            "Average Price 2.00\n"
            "Net Credit"
        )
        r_ocr = self.client.post("/api/ocr/parse-text", {"raw_text": text_2sets, "broker_hint": "AUTO"})
        self.assertEqual(r_ocr["status"], 200)
        d_ocr = r_ocr["json"]
        self.assertTrue(d_ocr["can_apply"])
        self.assertEqual(d_ocr["fields"]["quantity"], "2")
        self.assertEqual(d_ocr["quantity_model"]["default_mode"], "TOTAL_CONTRACTS")
        self.assertEqual(d_ocr["quantity_model"]["sets"], "2")
        # Each leg has per_set_ratio=1 and total_contracts=2 (NOT ratio=2 * sets=2 = 4!)
        self.assertEqual(d_ocr["legs"][0]["per_set_ratio"], "1")
        self.assertEqual(d_ocr["legs"][0]["total_contracts"], 2)
        self.assertEqual(d_ocr["legs"][1]["per_set_ratio"], "1")
        self.assertEqual(d_ocr["legs"][1]["total_contracts"], 2)

        # Apply parsed legs (using per_set_ratio) into /api/order-check and compare with manual S04 2 sets!
        imported_legs = [
            {
                "asset_class": "OPTION",
                "symbol": l["symbol"],
                "expiry": l["expiry"],
                "right": l["right"],
                "side": l["side"],
                "open_action": "STO" if l["side"] == "SELL" else "BTO",
                "strike": l["strike"],
                "ratio": l["per_set_ratio"],
                "multiplier": l["multiplier"],
            }
            for l in d_ocr["legs"]
        ]
        manual_legs = [
            {"asset_class": "OPTION", "symbol": "NVDA", "expiry": "2026-12-31", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "155", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "NVDA", "expiry": "2026-12-31", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "145", "ratio": "1", "multiplier": "100"},
        ]
        r_imp = self.client.post("/api/order-check", {
            "symbol": d_ocr["fields"]["symbol"],
            "legs": imported_legs,
            "net_type": d_ocr["fields"]["net_type"],
            "price": d_ocr["fields"]["average_price"],
            "sets": d_ocr["quantity_model"]["sets"],
            "multiplier": d_ocr["fields"]["multiplier"],
            "total_fees": "0",
            "target_pcts": ["50", "60", "70"],
            "mode": "HISTORICAL_REVIEW",
        })
        r_man = self.client.post("/api/order-check", {
            "symbol": "NVDA",
            "legs": manual_legs,
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "2",
            "multiplier": "100",
            "total_fees": "0",
            "target_pcts": ["50", "60", "70"],
            "mode": "HISTORICAL_REVIEW",
        })
        imp, man = r_imp["json"], r_man["json"]
        self.assertEqual(imp["quote_clarification"]["total_order_amount"], "400.00")
        self.assertEqual(imp["payoff"]["max_gross_profit"], man["payoff"]["max_gross_profit"])
        self.assertEqual(imp["payoff"]["max_gross_loss"], "1600.00")
        self.assertEqual(imp["payoff"]["breakevens_gross"], ["153.00"])
        self.assertEqual(imp["take_profit"]["closing_legs"][0]["total_contracts"], 2)
        self.assertEqual(imp["take_profit"]["closing_legs"][1]["total_contracts"], 2)
        t_map = {t["target_pct"]: t for t in imp["take_profit"]["targets"]}
        self.assertEqual(t_map["50.00"]["limit_price_per_share"], "1.00")
        self.assertEqual(t_map["50.00"]["total_close_cashflow"], "-200.00")
        self.assertEqual(t_map["50.00"]["est_net_pnl_at_limit"], "200.00")
        self.assertEqual(t_map["60.00"]["limit_price_per_share"], "0.80")
        self.assertEqual(t_map["60.00"]["total_close_cashflow"], "-160.00")
        self.assertEqual(t_map["60.00"]["est_net_pnl_at_limit"], "240.00")
        self.assertEqual(t_map["70.00"]["limit_price_per_share"], "0.60")
        self.assertEqual(t_map["70.00"]["total_close_cashflow"], "-120.00")
        self.assertEqual(t_map["70.00"]["est_net_pnl_at_limit"], "280.00")

    def test_issue_1_ratio_2_1_preserved_and_quantity_omitted_and_conflict(self) -> None:
        # Legitimate 2:1 ratio with Quantity 2 (Sell 4 155P + Sell 2 155C -> per_set_ratio 2:1, sets 2, total 4/2)
        text_2_1 = (
            "NVDA Dec31'26\n"
            "Sell 4 Dec31'26 155 Put (100)\n"
            "Sell 2 Dec31'26 155 Call (100)\n"
            "Quantity 2\n"
            "Average Price 5.00\n"
            "Net Credit"
        )
        r1 = self.client.post("/api/ocr/parse-text", {"raw_text": text_2_1})
        d1 = r1["json"]
        self.assertEqual(d1["legs"][0]["per_set_ratio"], "2")
        self.assertEqual(d1["legs"][1]["per_set_ratio"], "1")
        self.assertEqual(d1["quantity_model"]["sets"], "2")

        # Omitted Quantity line on 1-set spread -> sets="1", quantity_omitted=True (never inherits old 3!)
        text_no_qty = (
            "NVDA Dec31'26 155/145 Bull Put\n"
            "Sell 1 Dec31'26 155 Put (100)\n"
            "Buy 1 Dec31'26 145 Put (100)\n"
            "Average Price 2.00\n"
            "Net Credit"
        )
        r2 = self.client.post("/api/ocr/parse-text", {"raw_text": text_no_qty})
        d2 = r2["json"]
        self.assertTrue(d2["quantity_model"]["quantity_omitted"])
        self.assertEqual(d2["quantity_model"]["sets"], "1")
        self.assertEqual(d2["legs"][0]["per_set_ratio"], "1")

        # Conflicting Quantity (Sell 2 / Buy 2 + Quantity 3) -> MUST block & flag conflict!
        text_conflict_qty = (
            "NVDA Dec31'26 155/145 Bull Put\n"
            "Sell 2 Dec31'26 155 Put (100)\n"
            "Buy 2 Dec31'26 145 Put (100)\n"
            "Quantity 3\n"
            "Average Price 2.00\n"
            "Net Credit"
        )
        r3 = self.client.post("/api/ocr/parse-text", {"raw_text": text_conflict_qty})
        d3 = r3["json"]
        self.assertTrue(d3["quantity_model"]["quantity_conflict"])
        self.assertFalse(d3["can_apply"])

    # ---- Issue 2: Cross-symbol conflict & Header-vs-Leg conflicts (with line numbers & both values) ----
    def test_issue_2_cross_symbol_and_header_vs_leg_conflicts(self) -> None:
        # 2A: Cross-symbol NVDA + QQQ
        cross_sym = (
            "NVDA Dec31\u201926 155/145 Bull Put\n"
            "Sell 1 NVDA Dec31\u201926 155 Put (100)\n"
            "Buy 1 QQQ Dec31\u201926 145 Put (100)\n"
            "Quantity 1\n"
            "Average Price 2.00\n"
            "Net Credit"
        )
        r_cs = self.client.post("/api/ocr/parse-text", {"raw_text": cross_sym})
        d_cs = r_cs["json"]
        self.assertTrue(d_cs["cross_symbol_conflict"])
        self.assertFalse(d_cs["can_apply"])
        self.assertEqual(d_cs["legs"][0]["symbol"], "NVDA")
        self.assertEqual(d_cs["legs"][1]["symbol"], "QQQ")
        self.assertIsNone(d_cs["fields"]["symbol"])
        self.assertTrue(any("NVDA" in c["message"] and "QQQ" in c["message"] for c in d_cs["conflicts"]))

        # Direct cross-symbol /api/order-check MUST block (NEVER GREEN or $800!)
        r_oc_cs = self.client.post("/api/order-check", {
            "intended_strategy": "S04",
            "symbol": "NVDA",
            "legs": [
                {"asset_class": "OPTION", "symbol": "NVDA", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "155", "expiry": "2026-12-31", "ratio": "1", "multiplier": "100"},
                {"asset_class": "OPTION", "symbol": "QQQ", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "145", "expiry": "2026-12-31", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "mode": "HISTORICAL_REVIEW",
        })
        self.assertTrue(r_oc_cs["json"]["calculation_blocked"])
        self.assertEqual(r_oc_cs["json"]["safety"]["level"], "RED")

        # 2B-1: Header 155/145 vs Leg 2 140 Put
        strike_conf = (
            "NVDA Dec31\u201926 155/145 Bull Put\n"
            "Sell 1 Dec31\u201926 155 Put (100)\n"
            "Buy 1 Dec31\u201926 140 Put (100)\n"
            "Quantity 1\n"
            "Average Price 2.00\n"
            "Net Credit"
        )
        r_sk = self.client.post("/api/ocr/parse-text", {"raw_text": strike_conf})
        self.assertFalse(r_sk["json"]["can_apply"])
        self.assertTrue(any("145" in c["message"] and "140" in c["message"] for c in r_sk["json"]["conflicts"]))

        # 2B-2: Header Jan15'27 vs Legs Dec31'26
        date_conf = (
            "NVDA Jan15\u201927 155/145 Bull Put\n"
            "Sell 1 Dec31\u201926 155 Put (100)\n"
            "Buy 1 Dec31\u201926 145 Put (100)\n"
            "Quantity 1\n"
            "Average Price 2.00\n"
            "Net Credit"
        )
        r_dt = self.client.post("/api/ocr/parse-text", {"raw_text": date_conf})
        self.assertFalse(r_dt["json"]["can_apply"])
        self.assertTrue(any("2027-01-15" in c["message"] and "2026-12-31" in c["message"] for c in r_dt["json"]["conflicts"]))

        # 2B-3: Header Bull Put vs Both Legs SELL
        dir_conf = (
            "NVDA Dec31\u201926 155/145 Bull Put\n"
            "Sell 1 Dec31\u201926 155 Put (100)\n"
            "Sell 1 Dec31\u201926 145 Put (100)\n"
            "Quantity 1\n"
            "Average Price 2.00\n"
            "Net Credit"
        )
        r_dir = self.client.post("/api/ocr/parse-text", {"raw_text": dir_conf})
        self.assertFalse(r_dir["json"]["can_apply"])
        self.assertTrue(any("Bull Put" in c["message"] for c in r_dir["json"]["conflicts"]))

    # ---- Issue 3: Global multiplier vs leg multiplier mismatch MUST block (NEVER 2 multipliers on 1 page!) ----
    def test_issue_3_global_vs_leg_multiplier_mismatch_blocked(self) -> None:
        r = self.client.post("/api/order-check", {
            "intended_strategy": "S04",
            "symbol": "NVDA",
            "legs": [
                {"asset_class": "OPTION", "symbol": "NVDA", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "155", "expiry": "2026-12-31", "ratio": "1", "multiplier": "100"},
                {"asset_class": "OPTION", "symbol": "NVDA", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "145", "expiry": "2026-12-31", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "50",  # Conflicts with leg multiplier 100!
            "total_fees": "0",
            "mode": "HISTORICAL_REVIEW",
        })
        d_out = r["json"]
        self.assertTrue(d_out["calculation_blocked"])
        self.assertEqual(d_out["safety"]["level"], "RED")
        self.assertIsNone(d_out["payoff"]["max_gross_loss"])
        self.assertTrue(d_out["take_profit"]["blocked"])

    # ---- Issue 4: Unknown != Unbounded on S13 + 麥記全餐 dual remaining wording + S13 all 3 two-leg quote cases ----
    def test_issue_4_collar_remaining_not_unbounded_and_mc_dual_warning(self) -> None:
        collar_legs = [
            {"asset_class": "STOCK", "symbol": "NVDA", "right": "STOCK", "side": "BUY", "strike": "100", "ratio": "100", "multiplier": "1"},
            {"asset_class": "OPTION", "symbol": "NVDA", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "95", "expiry": "2027-02-19", "ratio": "1", "multiplier": "100"},
            {"asset_class": "OPTION", "symbol": "NVDA", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "110", "expiry": "2027-02-19", "ratio": "1", "multiplier": "100"},
        ]
        # 4A: BUY_BACK_CALL_ONLY without Call entry credit, buyback $0.80 -> remaining label says 未計算 & notes $80 max buyback savings (NOT 無固定上限!)
        r_call = self.client.post("/api/order-check", {
            "intended_strategy": "S13",
            "symbol": "NVDA",
            "legs": collar_legs,
            "net_type": "DEBIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "verified_stock_shares": "100",
            "collar_close_mode": "BUY_BACK_CALL_ONLY",
            "current_close_price": "0.80",
        })
        ls_c = r_call["json"]["take_profit"]["live_summary"]
        self.assertIn("未計算", ls_c["remaining_max_gross_profit_label"])
        self.assertIn("80.00", ls_c["remaining_max_gross_profit_label"])
        self.assertNotIn("無固定上限", ls_c["remaining_max_gross_profit_label"])

        # 4B: S13 CLOSE_ALL_OPTIONS 3 quote combinations: ($0.50/$3 -> -$250 / -$450), ($3/$0.50 -> +$250 / +$50), ($1/$1 -> $0 / -$200)
        for p_cl, c_cl, exp_cf, exp_pnl in (
            ("0.50", "3.00", "-250.00", "-450.00"),
            ("3.00", "0.50", "250.00", "50.00"),
            ("1.00", "1.00", "0.00", "-200.00"),
        ):
            r_all = self.client.post("/api/order-check", {
                "intended_strategy": "S13",
                "symbol": "NVDA",
                "legs": collar_legs,
                "net_type": "DEBIT",
                "price": "2.00",
                "sets": "1",
                "multiplier": "100",
                "verified_stock_shares": "100",
                "collar_close_mode": "CLOSE_ALL_OPTIONS",
                "collar_put_close_price": p_cl,
                "collar_call_close_price": c_cl,
            })
            ls_a = r_all["json"]["take_profit"]["live_summary"]
            self.assertEqual(ls_a["current_close_cashflow"], exp_cf)
            self.assertEqual(ls_a["current_net_pnl"], exp_pnl)
            self.assertIn("未計算", ls_a["remaining_max_gross_profit_label"])
            self.assertNotIn("無固定上限", ls_a["remaining_max_gross_profit_label"])

        # 4C: 麥記全餐 sim 200, verified 150, floor 100 -> lower warning MUST show BOTH sim 100 and actual 50!
        mc_legs = [
            {"asset_class": "STOCK", "symbol": "NVDA", "right": "STOCK", "side": "BUY", "strike": "100", "ratio": "200", "multiplier": "1"},
            {"asset_class": "OPTION", "symbol": "NVDA", "right": "CALL", "side": "SELL", "open_action": "STO", "strike": "105", "expiry": "2027-02-19", "ratio": "1", "multiplier": "100"},
        ]
        r_mc = self.client.post("/api/order-check", {
            "intended_strategy": "MC_FULL_MEAL",
            "symbol": "NVDA",
            "legs": mc_legs,
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "verified_stock_shares": "150",
            "reserve_shares_floor": "100",
        })
        warnings_txt = " ".join(r_mc["json"]["payoff"]["recognized"]["warnings"])
        self.assertIn("模擬餘 100 股", warnings_txt)
        self.assertIn("按已核實可交股數餘 50 股", warnings_txt)

    # ---- Requirement #4: Isolated Synthetic JSON Export & Restore Verification ----
    def test_isolated_synthetic_json_export_and_restore_roundtrip(self) -> None:
        ws_src = "qa_syn_src_v232"
        ws_dst = "qa_syn_dst_v232"
        db_src = resolve_workspace_db_path(ws_src)
        db_dst = resolve_workspace_db_path(ws_dst)
        for p in (db_src, db_dst):
            if p.exists():
                p.unlink()
        try:
            # 1. Open & partially close a synthetic trade in isolated workspace A (DEMO account)
            r_open = self.client.post(
                "/api/trades",
                {
                    "account_id": "ACC_DEMO",
                    "symbol": "NVDA",
                    "legs": [
                        {"asset_class": "OPTION", "symbol": "NVDA", "expiry": "2027-02-19", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "155", "ratio": "1", "multiplier": "100"},
                        {"asset_class": "OPTION", "symbol": "NVDA", "expiry": "2027-02-19", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "145", "ratio": "1", "multiplier": "100"},
                    ],
                    "net_type": "CREDIT",
                    "price": "2.00",
                    "sets": "2",
                    "multiplier": "100",
                    "total_fees": "2.00",
                },
                headers={"X-Workspace-Id": ws_src},
            )
            self.assertEqual(r_open["status"], 200)
            tid = r_open["json"]["trade_id"]

            r_close = self.client.post(
                f"/api/trades/{tid}/close",
                {"close_qty": "1", "close_price": "0.80", "total_fees": "1.00"},
                headers={"X-Workspace-Id": ws_src},
            )
            self.assertEqual(r_close["status"], 200)
            # Expected realized net P&L for closing 1 of 2 sets: (2.00 - 0.80)*100 - 1.00 open fee - 1.00 close fee = $118.00
            self.assertEqual(r_close["json"]["this_close_net_pnl"], "118.00")

            # 2. Export JSON from workspace A
            src_dash = self.client.get("/api/dashboard?account_id=ACC_DEMO", headers={"X-Workspace-Id": ws_src})["json"]
            exported = self.client.get("/api/export/json", headers={"X-Workspace-Id": ws_src})["json"]

            # 3. Preview & Commit Restore JSON into fresh isolated workspace B and verify exact trade count, remaining sets & realized P&L!
            r_prev = self.client.post("/api/restore/json/preview", exported, headers={"X-Workspace-Id": ws_dst})
            self.assertEqual(r_prev["status"], 200)
            r_rest = self.client.post("/api/restore/json/commit", exported, headers={"X-Workspace-Id": ws_dst})
            self.assertEqual(r_rest["status"], 200)
            dst_dash = self.client.get("/api/dashboard?account_id=ACC_DEMO", headers={"X-Workspace-Id": ws_dst})["json"]

            self.assertEqual(len(dst_dash["trades"]), len(src_dash["trades"]))
            dst_nvda = next(t for t in dst_dash["trades"] if t["id"] == tid)
            self.assertEqual(dst_nvda["remaining_sets"], "1")
            self.assertEqual(dst_dash["kpis"]["realized_net_pnl"], src_dash["kpis"]["realized_net_pnl"])
        finally:
            for p in (db_src, db_dst):
                if p.exists():
                    p.unlink()

    def test_issue_1_and_2_ambiguous_omitted_qty_fees_tick_and_valid_diagonal(self) -> None:
        # Omitted Quantity on Sell 2 / Buy 2 -> ambiguous_quantity=True, two interpretations listed, can_apply=False until chosen
        amb_text = (
            "NVDA Dec31'26 155/145 Bull Put\n"
            "Sell 2 Dec31'26 155 Put (100)\n"
            "Buy 2 Dec31'26 145 Put (100)\n"
            "Average Price 2.00\n"
            "Net Credit"
        )
        r_amb = self.client.post("/api/ocr/parse-text", {"raw_text": amb_text})
        d_amb = r_amb["json"]
        self.assertTrue(d_amb["quantity_model"]["ambiguous_quantity"])
        self.assertEqual(len(d_amb["quantity_model"]["interpretations"]), 2)
        self.assertFalse(d_amb["can_apply"])

        # Valid Diagonal multi-expiry MUST NOT false-block and MUST preserve each leg's own expiry!
        diag_text = (
            "NVDA Diagonal\n"
            "Sell 1 Dec31'26 155 Put (100)\n"
            "Buy 1 Jan15'27 145 Put (100)\n"
            "Quantity 1\n"
            "Average Price 2.50\n"
            "Net Debit"
        )
        r_diag = self.client.post("/api/ocr/parse-text", {"raw_text": diag_text})
        d_diag = r_diag["json"]
        self.assertTrue(d_diag["can_apply"])
        self.assertEqual(d_diag["legs"][0]["expiry"], "2026-12-31")
        self.assertEqual(d_diag["legs"][1]["expiry"], "2027-01-15")

        # 2-set S04 with fees=$4 and tick=$0.05 (include_fees_in_target=True, 60% target)
        # C=2.00, N=200, raw = 2*(1-0.6) - 4/200 = 0.80 - 0.02 = 0.78 -> floored to $0.05 tick = $0.75!
        # Close cashflow = -$150.00, est net P&L = (2.00 - 0.75)*200 - 4 = $246.00!
        r_ft = self.client.post("/api/order-check", {
            "symbol": "NVDA",
            "legs": [
                {"asset_class": "OPTION", "symbol": "NVDA", "expiry": "2026-12-31", "right": "PUT", "side": "SELL", "open_action": "STO", "strike": "155", "ratio": "1", "multiplier": "100"},
                {"asset_class": "OPTION", "symbol": "NVDA", "expiry": "2026-12-31", "right": "PUT", "side": "BUY", "open_action": "BTO", "strike": "145", "ratio": "1", "multiplier": "100"},
            ],
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "2",
            "multiplier": "100",
            "total_fees": "4.00",
            "include_fees_in_tp": True,
            "tick_size": "0.05",
            "target_pcts": ["60"],
            "mode": "HISTORICAL_REVIEW",
        })
        t60 = r_ft["json"]["take_profit"]["targets"][0]
        self.assertEqual(t60["limit_price_per_share"], "0.75")
        self.assertEqual(t60["total_close_cashflow"], "-150.00")
        self.assertEqual(t60["est_net_pnl_at_limit"], "246.00")


if __name__ == "__main__":
    unittest.main()
