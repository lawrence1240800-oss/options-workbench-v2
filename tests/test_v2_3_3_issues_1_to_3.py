"""V2.3.3 Regression Suite for Issues 1–3 (TDD failing-first tests)."""
from __future__ import annotations

import asyncio
import json
import unittest
from typing import Any, Dict, Optional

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


class TestV233Issues1To3(unittest.TestCase):
    def setUp(self) -> None:
        self.client = _ASGIHelper()

    # ---- Issue 1: Trailing / mid-line / labelled per-leg symbols + exchange stop-words ----
    def test_issue_1_trailing_and_midline_symbols_blocked_and_control_passes(self) -> None:
        # Keep this control case away from its fixed 2026-12-31 expiry.
        from unittest.mock import patch
        from datetime import datetime, timezone
        clock = patch("backend.money.now_utc", return_value=datetime(2026, 12, 14, 18, tzinfo=timezone.utc))
        clock.start()
        self.addCleanup(clock.stop)
        # 1A: Exact repro — Symbol: NVDA / Symbol: QQQ at end of lines
        txt_label = (
            "NVDA Dec31\u201926 155/145 Bull Put\n"
            "Sell 1 Dec31\u201926 155 Put (100) Symbol: NVDA\n"
            "Buy 1 Dec31\u201926 145 Put (100) Symbol: QQQ\n"
            "Quantity 1\n"
            "Average Price 2.00\n"
            "Net Credit"
        )
        d1 = self.client.post("/api/ocr/parse-text", {"raw_text": txt_label})["json"]
        self.assertTrue(d1["cross_symbol_conflict"])
        self.assertFalse(d1["can_apply"])
        self.assertIsNone(d1["fields"]["symbol"])
        self.assertEqual(d1["legs"][0]["symbol"], "NVDA")
        self.assertEqual(d1["legs"][1]["symbol"], "QQQ")
        self.assertTrue(any("NVDA" in c["message"] and "QQQ" in c["message"] for c in d1["conflicts"]))

        # 1B: Bare trailing NVDA / QQQ after (100)
        txt_bare_end = (
            "NVDA Dec31\u201926 155/145 Bull Put\n"
            "Sell 1 Dec31\u201926 155 Put (100) NVDA\n"
            "Buy 1 Dec31\u201926 145 Put (100) QQQ\n"
            "Quantity 1\n"
            "Average Price 2.00\n"
            "Net Credit"
        )
        d2 = self.client.post("/api/ocr/parse-text", {"raw_text": txt_bare_end})["json"]
        self.assertTrue(d2["cross_symbol_conflict"])
        self.assertFalse(d2["can_apply"])
        self.assertEqual(d2["legs"][0]["symbol"], "NVDA")
        self.assertEqual(d2["legs"][1]["symbol"], "QQQ")

        # 1C: Symbol between Put and (100)
        txt_mid = (
            "NVDA Dec31\u201926 155/145 Bull Put\n"
            "Sell 1 Dec31\u201926 155 Put NVDA (100)\n"
            "Buy 1 Dec31\u201926 145 Put QQQ (100)\n"
            "Quantity 1\n"
            "Average Price 2.00\n"
            "Net Credit"
        )
        d3 = self.client.post("/api/ocr/parse-text", {"raw_text": txt_mid})["json"]
        self.assertTrue(d3["cross_symbol_conflict"])
        self.assertFalse(d3["can_apply"])
        self.assertEqual(d3["legs"][0]["symbol"], "NVDA")
        self.assertEqual(d3["legs"][1]["symbol"], "QQQ")

        # 1D: Lowercase + extra spaces + line-start ticker
        txt_case = (
            "NVDA Dec31'26 155/145 Bull Put\n"
            "nvda  Sell 1 Dec31'26 155 Put (100)\n"
            "Buy 1 Dec31'26 145 Put (100)   symbol:   qqq  \n"
            "Quantity 1\n"
            "Average Price 2.00\n"
            "Net Credit"
        )
        d4 = self.client.post("/api/ocr/parse-text", {"raw_text": txt_case})["json"]
        self.assertTrue(d4["cross_symbol_conflict"])
        self.assertFalse(d4["can_apply"])
        self.assertEqual(d4["legs"][0]["symbol"], "NVDA")
        self.assertEqual(d4["legs"][1]["symbol"], "QQQ")

        # 1E: Same-leg conflicting symbols (NVDA before date AND Symbol: QQQ at end on same line!)
        txt_same_leg_conflict = (
            "NVDA Dec31'26 155/145 Bull Put\n"
            "Sell 1 NVDA Dec31'26 155 Put (100) Symbol: QQQ\n"
            "Buy 1 NVDA Dec31'26 145 Put (100)\n"
            "Quantity 1\n"
            "Average Price 2.00\n"
            "Net Credit"
        )
        d5 = self.client.post("/api/ocr/parse-text", {"raw_text": txt_same_leg_conflict})["json"]
        self.assertTrue(d5["cross_symbol_conflict"])
        self.assertFalse(d5["can_apply"])
        self.assertTrue(any("NVDA" in c["message"] and "QQQ" in c["message"] for c in d5["conflicts"]))

        # 1F: Exchange names (SMART / CBOE / OPRA) MUST NOT be mistaken as tickers!
        txt_exchange = (
            "NVDA Dec31'26 155/145 Bull Put\n"
            "Sell 1 Dec31'26 155 Put (100) SMART\n"
            "Buy 1 Dec31'26 145 Put (100) CBOE\n"
            "Quantity 1\n"
            "Average Price 2.00\n"
            "Net Credit"
        )
        d6 = self.client.post("/api/ocr/parse-text", {"raw_text": txt_exchange})["json"]
        self.assertFalse(d6["cross_symbol_conflict"])
        self.assertTrue(d6["can_apply"])
        self.assertEqual(d6["legs"][0]["symbol"], "NVDA")
        self.assertEqual(d6["legs"][1]["symbol"], "NVDA")

        # 1G: Control group — both legs Symbol: NVDA -> passes cleanly & S04 Max Loss = $800.00
        txt_ctrl = (
            "NVDA Dec31\u201926 155/145 Bull Put\n"
            "Sell 1 Dec31\u201926 155 Put (100) Symbol: NVDA\n"
            "Buy 1 Dec31\u201926 145 Put (100) Symbol: NVDA\n"
            "Quantity 1\n"
            "Average Price 2.00\n"
            "Net Credit"
        )
        d_ctrl = self.client.post("/api/ocr/parse-text", {"raw_text": txt_ctrl})["json"]
        self.assertFalse(d_ctrl["cross_symbol_conflict"])
        self.assertTrue(d_ctrl["can_apply"])
        self.assertEqual(d_ctrl["fields"]["symbol"], "NVDA")
        r_oc = self.client.post("/api/order-check", {
            "intended_strategy": "S04",
            "symbol": d_ctrl["fields"]["symbol"],
            "legs": [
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
                for l in d_ctrl["legs"]
            ],
            "net_type": "CREDIT",
            "price": "2.00",
            "sets": "1",
            "multiplier": "100",
            "total_fees": "0",
            "mode": "HISTORICAL_REVIEW",
        })["json"]
        self.assertFalse(r_oc["calculation_blocked"])
        self.assertEqual(r_oc["safety"]["level"], "GREEN")
        self.assertEqual(r_oc["payoff"]["max_gross_loss"], "800.00")

    # ---- Issue 2: Quantity interpretations carry synchronized per-mode summaries ----
    def test_issue_2_quantity_interpretations_have_synced_summaries(self) -> None:
        txt_2sets = (
            "NVDA Dec31\u201926 155/145 Bull Put\n"
            "Sell 2 Dec31\u201926 155 Put (100)\n"
            "Buy 2 Dec31\u201926 145 Put (100)\n"
            "Quantity 2\n"
            "Average Price 2.00\n"
            "Net Credit"
        )
        d_out = self.client.post("/api/ocr/parse-text", {"raw_text": txt_2sets})["json"]
        interps = {it["mode"]: it for it in d_out["quantity_model"]["interpretations"]}
        self.assertIn("TOTAL_CONTRACTS", interps)
        self.assertIn("PER_SET_RATIO", interps)
        self.assertIn("summary", interps["TOTAL_CONTRACTS"])
        self.assertIn("summary", interps["PER_SET_RATIO"])
        self.assertIn("2 張", interps["TOTAL_CONTRACTS"]["summary"])
        self.assertIn("4 張", interps["PER_SET_RATIO"]["summary"])
        self.assertNotIn("2 張", interps["PER_SET_RATIO"]["summary"])

    # ---- Issue 3: IBKR header without year ("NVDA Dec31 155/145 Bull Put") ----
    def test_issue_3_ibkr_header_without_year_does_not_misread_strike_as_date(self) -> None:
        txt_ibkr = (
            "NVDA Dec31 155/145 Bull Put\n"
            "Legs\n"
            "1. Sell 1 Dec31'26 155 Put (100)\n"
            "2. Buy 1 Dec31'26 145 Put (100)"
        )
        d_out = self.client.post("/api/ocr/parse-text", {"raw_text": txt_ibkr})["json"]
        self.assertIsNone(d_out["date_error"])
        self.assertTrue(d_out["can_apply"])
        self.assertEqual(d_out["fields"]["symbol"], "NVDA")
        self.assertEqual(d_out["fields"]["expiry"], "2026-12-31")
        self.assertIsNone(d_out["fields"]["average_price"])  # Blank price preserved!
        self.assertEqual(d_out["header_meta"]["strikes"], ["155", "145"])
        self.assertEqual(d_out["header_meta"]["date_source"], "INFERRED_FROM_UNIFORM_LEGS")
        self.assertTrue(d_out["requires_date_verification"])
        self.assertEqual(len(d_out["legs"]), 2)
        self.assertEqual(d_out["legs"][0]["expiry"], "2026-12-31")
        self.assertEqual(d_out["legs"][1]["expiry"], "2026-12-31")

        # Negative 3A: Header month/day mismatches legs (Jan15 vs Dec31'26) -> MUST block!
        txt_md_conflict = (
            "NVDA Jan15 155/145 Bull Put\n"
            "Legs\n"
            "1. Sell 1 Dec31'26 155 Put (100)\n"
            "2. Buy 1 Dec31'26 145 Put (100)"
        )
        d_md = self.client.post("/api/ocr/parse-text", {"raw_text": txt_md_conflict})["json"]
        self.assertFalse(d_md["can_apply"])
        self.assertTrue(any(c["type"] == "HEADER_EXPIRY_CONFLICT" for c in d_md["conflicts"]))

        # Negative 3B: Neither header nor legs have year -> MUST NOT guess year!
        txt_no_year = (
            "NVDA Dec31 155/145 Bull Put\n"
            "1. Sell 1 Dec31 155 Put (100)\n"
            "2. Buy 1 Dec31 145 Put (100)"
        )
        d_ny = self.client.post("/api/ocr/parse-text", {"raw_text": txt_no_year})["json"]
        self.assertFalse(d_ny["can_apply"])
        self.assertIsNone(d_ny["legs"][0]["expiry"])

        # Negative 3C: Impossible month/day without year (Feb30) -> MUST block!
        txt_feb30 = (
            "NVDA Feb30 155/145 Bull Put\n"
            "1. Sell 1 Dec31'26 155 Put (100)\n"
            "2. Buy 1 Dec31'26 145 Put (100)"
        )
        d_f30 = self.client.post("/api/ocr/parse-text", {"raw_text": txt_feb30})["json"]
        self.assertFalse(d_f30["can_apply"])
        self.assertIsNotNone(d_f30["date_error"])

        # Negative 3D: Strike mismatch on yearless header (155/145 vs 140 Put) -> MUST block!
        txt_sk = (
            "NVDA Dec31 155/145 Bull Put\n"
            "1. Sell 1 Dec31'26 155 Put (100)\n"
            "2. Buy 1 Dec31'26 140 Put (100)"
        )
        d_sk = self.client.post("/api/ocr/parse-text", {"raw_text": txt_sk})["json"]
        self.assertFalse(d_sk["can_apply"])
        self.assertTrue(any(c["type"] == "HEADER_STRIKE_CONFLICT" for c in d_sk["conflicts"]))


if __name__ == "__main__":
    unittest.main()
