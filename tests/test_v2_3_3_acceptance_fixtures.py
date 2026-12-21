"""V2.3.3 15-Case Acceptance Fixture Suite (S1–S5, Q1–Q3, D1–D4, C1–C3)."""
from __future__ import annotations

import asyncio
import json
import unittest
from typing import Any, Dict, List, Optional

from backend.main import app


class _ASGIHelper:
    def request(self, method: str, path: str, json_body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        raw = json.dumps(json_body).encode("utf-8") if json_body is not None else b""
        hdrs = [(b"content-type", b"application/json")] if json_body is not None else []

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
            return {"status": status, "json": json.loads(body_text) if body_text else None}

        return asyncio.run(_run())

    def post(self, path: str, json_body: Dict[str, Any]) -> Dict[str, Any]:
        return self.request("POST", path, json_body)

    def get(self, path: str) -> Dict[str, Any]:
        return self.request("GET", path)


class TestV233AcceptanceFixtures(unittest.TestCase):
    def setUp(self) -> None:
        self.client = _ASGIHelper()

    def _order_check_from_parsed(
        self,
        parsed: Dict[str, Any],
        *,
        sets_override: Optional[str] = None,
        strike0_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        legs: List[Dict[str, Any]] = []
        for idx, l in enumerate(parsed["legs"]):
            legs.append({
                "asset_class": "OPTION",
                "symbol": l["symbol"],
                "expiry": l["expiry"],
                "right": l["right"],
                "side": l["side"],
                "open_action": "STO" if l["side"] == "SELL" else "BTO",
                "strike": strike0_override if (idx == 0 and strike0_override) else l["strike"],
                "ratio": l["per_set_ratio"],
                "multiplier": l["multiplier"],
            })
        return self.client.post("/api/order-check", {
            "intended_strategy": "S04",
            "symbol": parsed["fields"]["symbol"],
            "legs": legs,
            "net_type": parsed["fields"]["net_type"] or "CREDIT",
            "price": parsed["fields"]["average_price"] or "",
            "sets": sets_override or parsed["quantity_model"]["sets"] or "1",
            "multiplier": parsed["fields"]["multiplier"] or "100",
            "total_fees": "0.00",
            "tick_size": "0.01",
            "target_pcts": ["50", "60", "70"],
            "mode": "HISTORICAL_REVIEW",
        })["json"]

    def test_S1_to_S4_cross_symbol_blocked(self) -> None:
        cases = [
            ("S1", "NVDA Dec31\u201926 155/145 Bull Put\nSell 1 Dec31\u201926 155 Put (100) Symbol: NVDA\nBuy 1 Dec31\u201926 145 Put (100) Symbol: QQQ\nQuantity 1\nAverage Price 2.00\nNet Credit"),
            ("S2", "NVDA Dec31\u201926 155/145 Bull Put\nSell 1 Dec31\u201926 155 Put (100) NVDA\nBuy 1 Dec31\u201926 145 Put (100) QQQ\nQuantity 1\nAverage Price 2.00\nNet Credit"),
            ("S3", "NVDA Dec31\u201926 155/145 Bull Put\nSell 1 Dec31\u201926 155 Put NVDA (100)\nBuy 1 Dec31\u201926 145 Put QQQ (100)\nQuantity 1\nAverage Price 2.00\nNet Credit"),
            ("S4", "NVDA Dec31\u201926 155/145 Bull Put\nSell 1 NVDA Dec31\u201926 155 Put (100)\nBuy 1 QQQ Dec31\u201926 145 Put (100)\nQuantity 1\nAverage Price 2.00\nNet Credit"),
        ]
        for cid, txt in cases:
            with self.subTest(case=cid):
                d = self.client.post("/api/ocr/parse-text", {"raw_text": txt, "broker_hint": "AUTO"})["json"]
                self.assertFalse(d["can_apply"])
                self.assertTrue(d["cross_symbol_conflict"])
                self.assertEqual([l["symbol"] for l in d["legs"]], ["NVDA", "QQQ"])

    def test_S5_Q1_Q2_Q3_apply_and_exact_numbers(self) -> None:
        # S5
        s5_txt = "NVDA Dec31\u201926 155/145 Bull Put\nSell 1 Dec31\u201926 155 Put (100) Symbol: NVDA\nBuy 1 Dec31\u201926 145 Put (100) Symbol: NVDA\nQuantity 1\nAverage Price 2.00\nNet Credit"
        d5 = self.client.post("/api/ocr/parse-text", {"raw_text": s5_txt})["json"]
        self.assertTrue(d5["can_apply"])
        oc5 = self._order_check_from_parsed(d5)
        self.assertEqual(oc5["quote_clarification"]["total_order_amount"], "200.00")
        self.assertEqual(oc5["payoff"]["max_gross_profit"], "200.00")
        self.assertEqual(oc5["payoff"]["max_gross_loss"], "800.00")
        self.assertEqual(oc5["payoff"]["breakevens_gross"], ["153.00"])
        self.assertEqual([c["total_contracts"] for c in oc5["take_profit"]["closing_legs"]], [1, 1])

        # Q1 & Q2
        q1_txt = "NVDA Dec31\u201926 155/145 Bull Put\nSell 2 Dec31\u201926 155 Put (100)\nBuy 2 Dec31\u201926 145 Put (100)\nQuantity 2\nAverage Price 2.00\nNet Credit"
        dq1 = self.client.post("/api/ocr/parse-text", {"raw_text": q1_txt})["json"]
        self.assertTrue(dq1["can_apply"])
        interps = {it["mode"]: it for it in dq1["quantity_model"]["interpretations"]}
        self.assertEqual(interps["TOTAL_CONTRACTS"]["total_contracts"], [2, 2])
        self.assertEqual(interps["PER_SET_RATIO"]["total_contracts"], [4, 4])
        oc_q1 = self._order_check_from_parsed(dq1)
        self.assertEqual(oc_q1["quote_clarification"]["total_order_amount"], "400.00")
        self.assertEqual(oc_q1["payoff"]["max_gross_profit"], "400.00")
        self.assertEqual(oc_q1["payoff"]["max_gross_loss"], "1600.00")
        self.assertEqual(oc_q1["payoff"]["breakevens_gross"], ["153.00"])
        self.assertEqual([c["total_contracts"] for c in oc_q1["take_profit"]["closing_legs"]], [2, 2])

        # Q3 (no Quantity line)
        q3_txt = "NVDA Dec31\u201926 155/145 Bull Put\nSell 1 Dec31\u201926 155 Put (100)\nBuy 1 Dec31\u201926 145 Put (100)\nAverage Price 2.00\nNet Credit"
        dq3 = self.client.post("/api/ocr/parse-text", {"raw_text": q3_txt})["json"]
        self.assertTrue(dq3["quantity_model"]["quantity_omitted"])
        self.assertEqual(dq3["quantity_model"]["sets"], "1")
        oc_q3 = self._order_check_from_parsed(dq3)
        self.assertEqual(oc_q3["payoff"]["max_gross_loss"], "800.00")
        self.assertEqual([c["total_contracts"] for c in oc_q3["take_profit"]["closing_legs"]], [1, 1])

    def test_D1_to_D4_and_C1_to_C3(self) -> None:
        # D1: yearless header + complete uniform legs
        d1_txt = "NVDA Dec31 155/145 Bull Put\nLegs\n1. Sell 1 Dec31'26 155 Put (100)\n2. Buy 1 Dec31'26 145 Put (100)"
        dd1 = self.client.post("/api/ocr/parse-text", {"raw_text": d1_txt})["json"]
        self.assertIsNone(dd1["date_error"])
        self.assertEqual([l["expiry"] for l in dd1["legs"]], ["2026-12-31", "2026-12-31"])
        self.assertEqual([l["strike"] for l in dd1["legs"]], ["155", "145"])
        self.assertEqual(dd1["header_meta"]["date_source"], "INFERRED_FROM_UNIFORM_LEGS")
        self.assertTrue(dd1["requires_date_verification"])
        self.assertIsNone(dd1["fields"]["average_price"])
        oc_d1 = self._order_check_from_parsed(dd1)
        self.assertTrue(oc_d1["calculation_blocked"])

        # D2: Dec24 header vs Dec31'26 legs -> blocked date_conflict
        d2_txt = "NVDA Dec24 155/145 Bull Put\nLegs\n1. Sell 1 Dec31'26 155 Put (100)\n2. Buy 1 Dec31'26 145 Put (100)"
        dd2 = self.client.post("/api/ocr/parse-text", {"raw_text": d2_txt})["json"]
        self.assertFalse(dd2["can_apply"])
        self.assertTrue(any(c["type"] == "HEADER_EXPIRY_CONFLICT" for c in dd2["conflicts"]))

        # D3: Feb30'26 -> blocked invalid_date
        d3_txt = "NVDA Feb30\u201926 155/145 Bull Put\nSell 1 Feb30\u201926 155 Put (100)\nBuy 1 Feb30\u201926 145 Put (100)\nQuantity 1\nAverage Price 2.00\nNet Credit"
        dd3 = self.client.post("/api/ocr/parse-text", {"raw_text": d3_txt})["json"]
        self.assertFalse(dd3["can_apply"])
        self.assertIsNotNone(dd3["date_error"])

        # D4: complete date on header & legs, blank avg price
        d4_txt = "NVDA Dec31\u201926 155/145 Bull Put\nLegs\n1. Sell 1 Dec31'26 155 Put (100)\n2. Buy 1 Dec31'26 145 Put (100)"
        dd4 = self.client.post("/api/ocr/parse-text", {"raw_text": d4_txt})["json"]
        self.assertIsNone(dd4["date_error"])
        self.assertEqual([l["expiry"] for l in dd4["legs"]], ["2026-12-31", "2026-12-31"])
        self.assertEqual([l["strike"] for l in dd4["legs"]], ["155", "145"])
        self.assertIsNone(dd4["fields"]["average_price"])

        # C1: multiplier conflict (100 vs 50)
        c1_txt = "NVDA Dec31\u201926 155/145 Bull Put\nSell 1 Dec31\u201926 155 Put (100)\nBuy 1 Dec31\u201926 145 Put (50)\nQuantity 1\nAverage Price 2.00\nNet Credit"
        dc1 = self.client.post("/api/ocr/parse-text", {"raw_text": c1_txt})["json"]
        self.assertFalse(dc1["can_apply"])
        self.assertTrue(dc1["multiplier_conflict"])

        # C2: Bid/Ask/Last NEVER fills average_price & blocks calc without price
        c2_txt = "NVDA Dec31\u201926 155/145 Bull Put\nSell 1 Dec31\u201926 155 Put (100)\nBuy 1 Dec31\u201926 145 Put (100)\nQuantity 1\nBid 8.00 Ask 11.95 Last 8.70\nNet Credit"
        dc2 = self.client.post("/api/ocr/parse-text", {"raw_text": c2_txt})["json"]
        self.assertIsNone(dc2["fields"]["average_price"])
        oc_c2 = self._order_check_from_parsed(dc2)
        self.assertTrue(oc_c2["calculation_blocked"])

        # C3: Strike 155 -> 150 after confirm -> Max Loss $300, BE $148
        c3_txt = "NVDA Dec31\u201926 155/145 Bull Put\nSell 1 Dec31\u201926 155 Put (100)\nBuy 1 Dec31\u201926 145 Put (100)\nQuantity 1\nAverage Price 2.00\nNet Credit"
        dc3 = self.client.post("/api/ocr/parse-text", {"raw_text": c3_txt})["json"]
        oc_c3 = self._order_check_from_parsed(dc3, strike0_override="150")
        self.assertEqual(oc_c3["payoff"]["max_gross_profit"], "200.00")
        self.assertEqual(oc_c3["payoff"]["max_gross_loss"], "300.00")
        self.assertEqual(oc_c3["payoff"]["breakevens_gross"], ["148.00"])
        self.assertEqual(oc_c3["take_profit"]["closing_legs"][0]["strike"], "150")

    def test_R1_to_R5_sequential_import_suspension_and_fixed_B_calculation(self) -> None:
        # Verify B rejected ((100)/(50)) vs B fixed ((100)/(100)) -> 150/145 Max Loss $300, BE $148
        b_bad = (
            "NVDA Dec31\u201926 150/145 Bull Put\n"
            "Sell 1 Dec31\u201926 150 Put (100)\n"
            "Buy 1 Dec31\u201926 145 Put (50)\n"
            "Quantity 1\n"
            "Average Price 2.00\n"
            "Net Credit"
        )
        db_bad = self.client.post("/api/ocr/parse-text", {"raw_text": b_bad})["json"]
        self.assertFalse(db_bad["can_apply"])
        self.assertTrue(db_bad["multiplier_conflict"])

        b_fixed = b_bad.replace("(50)", "(100)")
        db_ok = self.client.post("/api/ocr/parse-text", {"raw_text": b_fixed})["json"]
        self.assertTrue(db_ok["can_apply"])
        oc_b = self._order_check_from_parsed(db_ok)
        self.assertEqual(oc_b["quote_clarification"]["total_order_amount"], "200.00")
        self.assertEqual(oc_b["payoff"]["max_gross_profit"], "200.00")
        self.assertEqual(oc_b["payoff"]["max_gross_loss"], "300.00")
        self.assertEqual(oc_b["payoff"]["breakevens_gross"], ["148.00"])
        self.assertEqual([(c["close_action"], c["strike"], c["total_contracts"]) for c in oc_b["take_profit"]["closing_legs"]], [("BTC", "150", 1), ("STC", "145", 1)])

        # Verify frontend R1-R5 suspension & cancel/restore hooks exist
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        html_txt = (root / "frontend" / "index.html").read_text(encoding="utf-8")
        js_txt = (root / "frontend" / "js" / "order_check.js").read_text(encoding="utf-8")
        self.assertIn("btnCancelOcrImport", html_txt)
        self.assertIn("取消匯入，返回上一單", html_txt)
        self.assertIn("新資料未套入，已暫停顯示上一單結果", js_txt)
        self.assertIn("suspendPreviousResultForOcr", js_txt)
        self.assertIn("cancelOcrImportAndRestorePrevious", js_txt)
        self.assertIn("if (ocrResultSuspended) return;", js_txt)


if __name__ == "__main__":
    unittest.main()
