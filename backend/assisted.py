"""V2.4.0 AI Assisted Entry（「協助記帳」&「核對代記」）Two-Step Short-Lived Pairing Protocol.

Security & Trust Boundaries:
- Unauthenticated assistant browser can ONLY create a single short-lived draft (default 5 min TTL),
  bound to an HttpOnly origin cookie (`wb_assist_origin`), receiving a random pairing code + verification phrase.
- Pairing code alone CANNOT read the draft, obtain login state, or write to any ledger.
- Logged-in owner claims the pairing code on iPhone -> BOTH sides verify the exact same human-readable phrase ->
  assistant confirms phrase match on its origin browser -> ONLY THEN does the single claimed owner see full preview.
- Owner must explicitly approve exact `(payload_hash, payload_version, target_account_id)` to commit ONE trade.
- Assistant receives ONLY a minimal receipt (`status`, `committed_trade_id`, `committed_qty`, `committed_at`) —
  NEVER other positions, NEVER export/delete/edit/search permissions, NEVER session tokens or passwords/OTPs.
- Reject or expiry immediately purges `payload_json` and prevents replay.
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from .pg_adapter import PgUnit
from .ledger import close_trade, open_trade
from .money import ZERO, d, format_dual_times, format_utc, parse_iso_to_utc, q2
from .payoff import compute_payoff
from .strategies import recognize_strategy
from .sync_dedup import (
    ConflictError,
    bump_ledger_version,
    get_ledger_version,
    canonical_json_hash,
    find_duplicate_or_similar_execution,
    lookup_idempotency,
    save_idempotency,
)

PHRASE_WORDS_A = ["翡翠", "琥珀", "青嵐", "晨星", "銀杏", "白鷺", "松風", "海潮", "赤楓", "雲杉"]
PHRASE_WORDS_B = ["海鷗", "燈塔", "飛燕", "山嵐", "帆船", "微風", "星河", "珊瑚", "蒼鷹", "藍鯨"]
PAIRING_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # omits ambiguous 0/O/1/I


def _now_dt() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _hash_secret(val: str) -> str:
    pepper = os.environ.get("WORKBENCH_SESSION_SECRET", "local-dev-ephemeral-pepper")
    return hmac.new(pepper.encode("utf-8"), val.encode("utf-8"), hashlib.sha256).hexdigest()


def _generate_pairing_code() -> str:
    part1 = "".join(secrets.choice(PAIRING_ALPHABET) for _ in range(4))
    part2 = "".join(secrets.choice(PAIRING_ALPHABET) for _ in range(4))
    return f"{part1}-{part2}"


def _generate_phrase() -> str:
    return f"{secrets.choice(PHRASE_WORDS_A)}-{secrets.choice(PHRASE_WORDS_B)}-{secrets.randbelow(900) + 100}"


def parse_structured_assisted_text(raw_text: str) -> Dict[str, Any]:
    """Parse de-identified structured execution text (or single-row CSV) into a normalized assisted-entry draft.
    Rejects Bid/Ask/Last-only quotes, limit orders, missing timezone, or contradictory economics!
    """
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("請提供去識別化的結構化成交資料（文字、單筆 CSV 或表單）")
    if len(text) > 12000:
        raise ValueError("輸入內容過大（超過 12KB 上限）")

    # Reject obvious quote-only / unexecuted limit-order inputs
    if re.search(r"\b(Working|Limit\s+Order|Preview\s+Only|Bid\s+\d|Ask\s+\d)\b", text, re.I) and not re.search(
        r"\b(Filled|Executed|Net\s+(Credit|Debit)|成交|開倉|平倉)\b", text, re.I
    ):
        raise ValueError("不可將市場報價或未成交限價單當作已確認成交紀錄")

    # Support single-row CSV format if header starts with symbol/action/etc.
    first_line = text.splitlines()[0].strip()
    if "," in first_line and any(k in first_line.lower() for k in ("symbol", "sets", "net_type", "time_iso")):
        rows = list(csv.DictReader(io.StringIO(text)))
        if len(rows) != 1:
            raise ValueError("「協助記帳」CSV 僅接受單筆成交紀錄（目前行數不等於 1）")
        r = rows[0]
        legs_raw = json.loads(r["legs_json"]) if r.get("legs_json") else []
        return {
            "symbol": (r.get("symbol") or "").strip().upper(),
            "action": (r.get("action") or "").strip().upper(),
            "net_type": (r.get("net_type") or "").strip().upper(),
            "price": (r.get("price") or "").strip(),
            "sets": (r.get("sets") or "").strip(),
            "multiplier": (r.get("multiplier") or "").strip(),
            "total_fees": (r.get("total_fees") or r.get("total_fees_usd") or "").strip(),
            "executed_at": (r.get("time_iso") or r.get("executed_at") or "").strip(),
            "timezone": (r.get("timezone") or "").strip(),
            "broker": (r.get("broker") or "ASSISTED_ENTRY").strip(),
            "broker_execution_id": (r.get("execution_id") or "").strip() or None,
            "legs": legs_raw,
        }

    # Structured multi-line text parser (handles XSP Iron Condor 4 legs cleanly!)
    symbol = ""
    expiry_default = ""
    action = "OPEN" if re.search(r"(開倉|\bOPEN\b|\bBTO\b|\bSTO\b)",text,re.I) else ""
    net_type = ""
    price = ""
    sets = ""
    multiplier = ""
    total_fees = ""
    executed_at = ""
    tz_str = ""
    broker_exec_id = None
    legs: List[Dict[str, Any]] = []

    sym_m = re.search(r"(?:Symbol|標的|代號)\s*[:：]?\s*([A-Z]{1,6})\b", text)
    if sym_m:
        symbol = sym_m.group(1).upper()
    else:
        top_m = re.match(r"^\s*([A-Z]{1,6})\b", first_line)
        if top_m:
            symbol = top_m.group(1).upper()

    if re.search(r"(?:平倉|\bCLOSE\b|\bBTC\b|\bSTC\b)", text, re.I) and not re.search(r"(?:開倉|\bOPEN\b)", text, re.I):
        action = "CLOSE"

    if action=="OPEN" and re.search(r"(平倉|\bCLOSE\b|\bSTC\b|\bBTC\b)",text,re.I):
        raise ValueError("開倉與平倉標示衝突")
    exp_m = re.search(r"(?:到期|Expiry|Expiration)\s*[:：]?\s*(\d{4}-\d{2}-\d{2})", text, re.I)
    if exp_m:
        expiry_default = exp_m.group(1)

    open_dt_m = re.search(r"(?:開倉|平倉|成交時間|Executed|Time)\s*[:：]?\s*(\d{4}-\d{2}-\d{2}(?:[T\s]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?)?)", text, re.I)
    if open_dt_m:
        executed_at = open_dt_m.group(1).strip().replace(" ", "T")

    tz_m = re.search(r"(?:時區|Timezone|TZ)\s*[:：]?\s*([A-Za-z_/+:0-9-]+)", text, re.I)
    if tz_m:
        tz_str = tz_m.group(1).strip()

    nt_m = re.search(r"Net\s+(Credit|Debit)\s*[:：]?\s*\$?([0-9]+(?:\.[0-9]+)?)", text, re.I)
    if nt_m:
        net_type = nt_m.group(1).upper()
        price = nt_m.group(2)

    sets_m = re.search(r"(?:共|Quantity|Sets|組數)\s*[:：]?\s*(\d+)\s*組?", text, re.I)
    if sets_m:
        sets = sets_m.group(1)

    mult_m = re.search(r"(?:乘數|Multiplier)\s*[:：]?\s*(\d+)", text, re.I)
    if mult_m:
        multiplier = mult_m.group(1)

    fee_m = re.search(r"(?:總手續費|全單費用|Total\s*Fees?|Commission)\s*[:：]?\s*\$?([0-9]+(?:\.[0-9]+)?)", text, re.I)
    if fee_m:
        total_fees = fee_m.group(1)

    exec_m = re.search(r"(?:ExecID|Execution\s*ID|成交編號)\s*[:：]?\s*([A-Za-z0-9._-]+)", text, re.I)
    if exec_m:
        broker_exec_id = exec_m.group(1)

    # Parse option legs: e.g. "Buy 686P @4.29" or "Sell 4 2027-02-05 691P @4.77"
    leg_re = re.compile(
        r"\b(Buy|Sell)\b\s*(?:(\d+)\s+)?(?:(\d{4}-\d{2}-\d{2})\s+)?(\d+(?:\.\d+)?)\s*(P|C|Put|Call)\b(?:\s*@\s*\$?(\d+(?:\.\d+)?))?",
        re.I,
    )
    for ln in text.splitlines():
        lm = leg_re.search(ln)
        if not lm:
            continue
        side = lm.group(1).upper()
        leg_qty = lm.group(2)
        leg_exp = lm.group(3) or expiry_default
        strike = lm.group(4)
        right = "PUT" if lm.group(5).upper().startswith("P") else "CALL"
        leg_price = lm.group(6)
        legs.append({
            "asset_class": "OPTION",
            "symbol": symbol,
            "expiry": leg_exp,
            "right": right,
            "strike": strike,
            "side": side,
            "open_action": ("STO" if side == "SELL" else "BTO") if action == "OPEN" else ("BTC" if side == "BUY" else "STC"),
            "ratio": "1",
            "multiplier": multiplier,
            "leg_price": leg_price,
            "raw_qty": leg_qty,
        })

    return {
        "symbol": symbol,
        "action": action,
        "net_type": net_type,
        "price": price,
        "sets": sets,
        "multiplier": multiplier,
        "total_fees": total_fees,
        "executed_at": executed_at,
        "timezone": tz_str,
        "broker": "ASSISTED_ENTRY",
        "broker_execution_id": broker_exec_id,
        "legs": legs,
    }


def validate_and_enrich_assisted_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Strict validation shared by assistant preview & owner approval.
    Rejects missing/contradictory fields, computes exact Decimal cashflows & max loss incl. open fee.
    """
    errors: List[str] = []
    symbol = str(payload.get("symbol") or "").strip().upper()
    action = str(payload.get("action") or "").strip().upper()
    net_type = str(payload.get("net_type") or "").strip().upper()
    executed_at_raw = str(payload.get("executed_at") or "").strip()
    tz_raw = str(payload.get("timezone") or "").strip()
    legs = payload.get("legs") or []

    if not symbol:
        errors.append("缺少標的代號 Symbol")
    if action not in ("OPEN", "CLOSE"):
        errors.append("動作必須為 OPEN（開倉）或 CLOSE（平倉）")
    if net_type not in ("CREDIT", "DEBIT"):
        errors.append("缺少或無效開平倉收付方向（CREDIT / DEBIT）")
    if not executed_at_raw:
        errors.append("缺少成交時間（不得推測）")
    else:
        # Require explicit timezone (either ISO offset / Z in timestamp OR explicit timezone field!)
        has_offset = bool(re.search(r"(Z|[+-]\d{2}:\d{2})$", executed_at_raw))
        if not has_offset and not tz_raw:
            errors.append("成交時間缺少明確時區（請提供 ISO 時區偏移如 -05:00 / Z 或填寫時區欄位，絕不推測時區）")

    try:
        price_d = d(payload.get("price"))
        if price_d <= ZERO:
            errors.append("成交價必須大於 0")
    except Exception:
        price_d = ZERO
        errors.append("成交價格式無效或留空")

    try:
        sets_d = d(payload.get("sets"))
        if sets_d <= ZERO or sets_d != int(sets_d):
            errors.append("總組數必須為大於 0 的整數")
    except Exception:
        sets_d = ZERO
        errors.append("總組數無效或留空")

    try:
        mult_d = d(payload.get("multiplier") or "0")
        if mult_d <= ZERO or mult_d != int(mult_d):
            errors.append("合約乘數必須為大於 0 的整數")
    except Exception:
        mult_d = Decimal("100")
        errors.append("合約乘數無效")

    if payload.get("total_fees") in (None, ""):
        errors.append("缺少全單費用（若零費用請明確填 0）")
        fees_d = ZERO
    else:
        try:
            fees_d = d(payload.get("total_fees"))
            if fees_d < ZERO:
                errors.append("全單費用不可為負數")
        except Exception:
            fees_d = ZERO
            errors.append("全單費用格式無效")

    if not isinstance(legs, list) or not legs:
        errors.append("缺少逐腿期權合約明細")

    norm_legs: List[Dict[str, Any]] = []
    leg_net_check_available = True
    leg_signed_price_sum = ZERO
    for idx, lg in enumerate(legs):
        l_sym = str(lg.get("symbol") or symbol).strip().upper()
        l_exp = str(lg.get("expiry") or "").strip()
        l_right = str(lg.get("right") or "").strip().upper()
        l_side = str(lg.get("side") or "").strip().upper()
        l_strike = lg.get("strike")
        l_ratio = str(lg.get("ratio") or "1").strip()
        l_mult = str(lg.get("multiplier") or str(int(mult_d))).strip()
        if not l_exp or not re.match(r"^\d{4}-\d{2}-\d{2}$", l_exp):
            errors.append(f"第 {idx + 1} 腿缺少有效到期日（YYYY-MM-DD）")
        if l_right not in ("PUT", "CALL"):
            errors.append(f"第 {idx + 1} 腿缺少 Put / Call")
        if l_side not in ("BUY", "SELL"):
            errors.append(f"第 {idx + 1} 腿缺少 Buy / Sell")
        if l_strike in (None, "") or d(l_strike) <= ZERO:
            errors.append(f"第 {idx + 1} 腿行使價無效")
        if d(l_mult)!=mult_d or d(l_ratio)<=ZERO or d(l_ratio)!=int(d(l_ratio)):
            errors.append("合約乘數或比例不一致")
        if lg.get("raw_qty") and d(lg["raw_qty"])!=sets_d*d(l_ratio):
            errors.append("逐腿數量與總組數不一致")
        if l_sym != symbol:
            errors.append(f"第 {idx + 1} 腿標的（{l_sym}）與主標的（{symbol}）矛盾")
        if lg.get("leg_price") not in (None, ""):
            lp = d(lg["leg_price"])
            ratio_d = d(l_ratio)
            leg_signed_price_sum += (lp * ratio_d) if l_side == "SELL" else (-lp * ratio_d)
        else:
            leg_net_check_available = False
        norm_legs.append({
            "asset_class": "OPTION",
            "symbol": l_sym,
            "expiry": l_exp,
            "right": l_right,
            "strike": str(l_strike),
            "side": l_side,
            "open_action": ("STO" if l_side == "SELL" else "BTO") if action == "OPEN" else ("BTC" if l_side == "BUY" else "STC"),
            "ratio": l_ratio,
            "multiplier": l_mult,
            "leg_price": str(lg["leg_price"]) if lg.get("leg_price") not in (None, "") else None,
        })

    # Cross-check per-leg prices vs stated Net Credit / Debit when all leg prices are provided!
    if leg_net_check_available and norm_legs and price_d > ZERO:
        expected_signed = price_d if net_type == "CREDIT" else -price_d
        if abs(leg_signed_price_sum - expected_signed) > Decimal("0.02"):
            errors.append(
                f"逐腿成交價加總（{q2(leg_signed_price_sum)}）與申報淨價（{'+' if net_type == 'CREDIT' else '-'}{q2(price_d)}）矛盾，請核對每腿價格及收付方向"
            )

    if errors:
        raise ValueError("。".join(errors))

    # An offset or an unambiguous local time is required, never guess the execution hour.
    from zoneinfo import ZoneInfo
    if not re.search(r"[T ]\d{2}:\d{2}",executed_at_raw): raise ValueError("缺少成交時分")
    parsed=datetime.fromisoformat(executed_at_raw)
    if tz_raw:
        if tz_raw.upper() in ("AMERICA/NEW_YORK","US/EASTERN","NY"):
            zone=ZoneInfo("America/New_York")
        elif tz_raw.upper() in ("UTC","GMT","Z"):
            zone=timezone.utc
        elif re.fullmatch(r"[+-]\d{2}:\d{2}",tz_raw):
            zone=datetime.fromisoformat("2000-01-01T00:00:00"+tz_raw).tzinfo
        else:raise ValueError("請使用 America/New_York、UTC 或明確偏移")
        local=parsed.replace(tzinfo=zone)
        if parsed.tzinfo is None:
            if local.utcoffset()!=local.replace(fold=1).utcoffset():raise ValueError("夏令時間轉換，請明確填寫時區偏移")
            parsed=local
        if parsed.astimezone(zone).replace(tzinfo=None)!=parsed.replace(tzinfo=None):raise ValueError("時區偏移與成交時間不一致")
    utc_dt=parsed.astimezone(timezone.utc)
    for leg in norm_legs:
        if datetime.fromisoformat(leg['expiry']).date()<utc_dt.astimezone(ZoneInfo('America/New_York')).date():
            raise ValueError('成交日在合約到期後')
    utc_iso = format_utc(utc_dt)
    dual_times = format_dual_times(utc_iso)

    # Run existing canonical strategy recognizer & payoff engine (Decimal precision!)
    rec = recognize_strategy(norm_legs, sets=sets_d)
    payoff = compute_payoff(
        legs=norm_legs,
        net_option_price=price_d,
        net_type=net_type,
        sets=sets_d,
        total_fees=fees_d,
        allow_expired=True,
    )

    gross_cashflow = q2((price_d if net_type == "CREDIT" else -price_d) * sets_d * mult_d)
    net_cashflow = q2(gross_cashflow - fees_d)

    clean_payload = {
        "symbol": symbol,
        "action": action,
        "net_type": net_type,
        "price": str(q2(price_d)),
        "sets": str(int(sets_d)),
        "multiplier": str(int(mult_d)),
        "total_fees": str(q2(fees_d)),
        "executed_at_utc": utc_iso,
        "timezone": tz_raw or "ISO_OFFSET",
        "ny_display": dual_times["ny"],
        "broker": str(payload.get("broker") or "ASSISTED_ENTRY").strip()[:40],
        "broker_execution_id": str(payload.get("broker_execution_id")).strip() if payload.get("broker_execution_id") else None,
        "legs": norm_legs,
        "strategy_code": rec["strategy_code"],
        "strategy_name": rec["strategy_name"],
        "economics": {
            "gross_cashflow": str(gross_cashflow),
            "total_fees": str(q2(fees_d)),
            "net_cashflow": str(net_cashflow),
            "max_gross_profit": payoff.get("max_gross_profit"),
            "max_net_profit": payoff.get("max_net_profit"),
            "max_gross_loss": payoff.get("max_gross_loss"),
            "max_net_loss": payoff.get("max_net_loss"),
            "breakevens_gross": payoff.get("breakevens_gross") or [],
            "realized_pnl_at_open": "0.00",
        },
    }
    return clean_payload


def _expire_stale_requests(auth_conn: sqlite3.Connection) -> None:
    now_iso = _iso(_now_dt())
    auth_conn.execute(
        """
        UPDATE assisted_entry_requests
        SET status = 'EXPIRED', payload_json = NULL, updated_at = ?
        WHERE status IN ('DRAFT_PENDING', 'PAIRING_CLAIMED', 'ORIGIN_CONFIRMED')
          AND expires_at <= ?
        """,
        (now_iso, now_iso),
    )
    auth_conn.commit()


def create_assisted_draft(
    auth_conn: sqlite3.Connection,
    raw_payload: Dict[str, Any],
    origin_token: Optional[str] = None,
) -> Tuple[Dict[str, Any], str]:
    """Unauthenticated assistant submits a single structured draft; bound strictly to origin cookie."""
    _expire_stale_requests(auth_conn)
    clean = validate_and_enrich_assisted_payload(raw_payload)
    payload_hash = canonical_json_hash(clean)

    raw_origin = origin_token or secrets.token_urlsafe(24)
    if isinstance(auth_conn,PgUnit):
        auth_conn.scope('origin_digest',_hash_secret(raw_origin))
    pairing_code = _generate_pairing_code()
    phrase = _generate_phrase()
    req_id = f"ast_{secrets.token_hex(8)}"
    ttl_sec = int(os.environ.get("WORKBENCH_ASSIST_TTL_SECONDS", "300"))
    now = _now_dt()
    exp = now + timedelta(seconds=ttl_sec)

    auth_conn.execute(
        """
        INSERT INTO assisted_entry_requests (
            id, pairing_code_hash, origin_session_hash, verification_phrase,
            payload_json, payload_hash, payload_version, status,
            claimed_by_user_id, target_account_id, committed_trade_id, committed_qty, committed_at,
            attempt_count, expires_at, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, 1, 'DRAFT_PENDING', NULL, NULL, NULL, NULL, NULL, 0, ?, ?, ?)
        """,
        (
            req_id,
            _hash_secret(pairing_code.upper()),
            _hash_secret(raw_origin),
            phrase,
            json.dumps(clean, ensure_ascii=False),
            payload_hash,
            _iso(exp),
            _iso(now),
            _iso(now),
        ),
    )
    auth_conn.commit()

    return (
        {
            "request_id": req_id,
            "pairing_code": pairing_code,
            "verification_phrase": phrase,
            "payload_version": 1,
            "payload_hash": payload_hash,
            "status": "DRAFT_PENDING",
            "expires_at": _iso(exp),
            "expires_in_seconds": ttl_sec,
            "preview_summary": {
                "symbol": clean["symbol"],
                "action": clean["action"],
                "strategy_code": clean["strategy_code"],
                "strategy_name": clean["strategy_name"],
                "sets": clean["sets"],
                "net_type": clean["net_type"],
                "price": clean["price"],
                "total_fees": clean["total_fees"],
                "net_cashflow": clean["economics"]["net_cashflow"],
                "max_net_loss": clean["economics"]["max_net_loss"],
                "legs_count": len(clean["legs"]),
            },
        },
        raw_origin,
    )


def get_origin_draft_status(auth_conn: sqlite3.Connection, request_id: str, origin_token: Optional[str]) -> Dict[str, Any]:
    """Assistant polls ONLY its own draft status/receipt (bound by HttpOnly origin cookie)."""
    _expire_stale_requests(auth_conn)
    if not origin_token:
        raise PermissionError("缺少來源瀏覽器綁定憑證，無法查詢該筆代記狀態")
    row = auth_conn.execute("SELECT * FROM assisted_entry_requests WHERE id = ?" + (" FOR UPDATE" if isinstance(auth_conn,PgUnit) else ""), (request_id,)).fetchone()
    if not row or not hmac.compare_digest(row["origin_session_hash"], _hash_secret(origin_token)):
        raise PermissionError("無權存取此代記請求（僅發起該筆草稿的瀏覽器可查看狀態）")

    # Minimal receipt ONLY: ZERO ledger data, ZERO other positions!
    return {
        "request_id": row["id"],
        "status": row["status"],
        "verification_phrase": row["verification_phrase"] if row["status"] in ("DRAFT_PENDING", "PAIRING_CLAIMED", "ORIGIN_CONFIRMED") else None,
        "expires_at": row["expires_at"],
        "committed_trade_id": row["committed_trade_id"],
        "committed_qty": row["committed_qty"],
        "committed_at": row["committed_at"],
    }


def claim_pairing_code(auth_conn: sqlite3.Connection, owner_user_id: str, pairing_code: str) -> Dict[str, Any]:
    """Logged-in owner enters pairing code on iPhone; locks request to THIS owner ONLY & returns phrase."""
    _expire_stale_requests(auth_conn)
    norm_code = re.sub(r"[^A-Z0-9]", "", (pairing_code or "").strip().upper())
    if len(norm_code) == 8:
        norm_code = f"{norm_code[:4]}-{norm_code[4:]}"
    else:
        raise ValueError("配對識別碼格式無效（應為 8 位，如 ABCD-1234）")

    code_hash = _hash_secret(norm_code)
    if isinstance(auth_conn,PgUnit):
        auth_conn.scope('pair_digest',code_hash)
    row = auth_conn.execute("SELECT * FROM assisted_entry_requests WHERE pairing_code_hash = ?", (code_hash,)).fetchone()
    if not row:
        raise PermissionError("配對識別碼無效或已過期")

    max_attempts = int(os.environ.get("WORKBENCH_ASSIST_MAX_ATTEMPTS", "5"))
    if int(row["attempt_count"]) >= max_attempts:
        auth_conn.execute(
            "UPDATE assisted_entry_requests SET status = 'REJECTED', payload_json = NULL, updated_at = ? WHERE id = ?",
            (_iso(_now_dt()), row["id"]),
        )
        auth_conn.commit()
        raise PermissionError("配對嘗試次數過多，此請求已自動作廢")

    if row["status"] == "EXPIRED" or _parse_iso(row["expires_at"]) <= _now_dt():
        auth_conn.execute(
            "UPDATE assisted_entry_requests SET status = 'EXPIRED', payload_json = NULL, updated_at = ? WHERE id = ?",
            (_iso(_now_dt()), row["id"]),
        )
        auth_conn.commit()
        raise PermissionError("此配對請求已過期並清除草稿")

    if row["status"] in ("APPROVED_COMMITTED", "REJECTED"):
        raise PermissionError("此配對請求已完成或已作廢，不可重複使用")

    if row["claimed_by_user_id"] and row["claimed_by_user_id"] != owner_user_id:
        auth_conn.execute(
            "UPDATE assisted_entry_requests SET attempt_count = attempt_count + 1, updated_at = ? WHERE id = ?",
            (_iso(_now_dt()), row["id"]),
        )
        auth_conn.commit()
        raise PermissionError("配對識別碼無效或已被其他帳戶配對")

    if row["status"] == "DRAFT_PENDING":
        updated=auth_conn.execute(
            """
            UPDATE assisted_entry_requests
            SET status = 'PAIRING_CLAIMED', claimed_by_user_id = ?, updated_at = ?
            WHERE id = ? AND status='DRAFT_PENDING' AND claimed_by_user_id IS NULL
            """,
            (owner_user_id, _iso(_now_dt()), row["id"]),
        )
        if updated.rowcount!=1:raise PermissionError("配對已失效")
        auth_conn.commit()
        new_status = "PAIRING_CLAIMED"
    else:
        new_status = row["status"]

    return {
        "request_id": row["id"],
        "status": new_status,
        "verification_phrase": row["verification_phrase"],
        "expires_at": row["expires_at"],
        "message": "請核對兩邊裝置顯示的核對短語完全一致，並由發起端按「確認配對短語相符」後再檢視完整成交明細。",
    }


def confirm_origin_phrase(auth_conn: sqlite3.Connection, request_id: str, origin_token: Optional[str]) -> Dict[str, Any]:
    """Assistant origin browser confirms verification phrase matches -> unlocks owner full preview."""
    _expire_stale_requests(auth_conn)
    if not origin_token:
        raise PermissionError("缺少來源瀏覽器綁定憑證")
    row = auth_conn.execute("SELECT * FROM assisted_entry_requests WHERE id = ?" + (" FOR UPDATE" if isinstance(auth_conn,PgUnit) else ""), (request_id,)).fetchone()
    if not row or not hmac.compare_digest(row["origin_session_hash"], _hash_secret(origin_token)):
        raise PermissionError("來源瀏覽器驗證失敗，無權確認配對")
    if row["status"] != "PAIRING_CLAIMED" or not row["claimed_by_user_id"]:
        raise ValueError("請先由已登入擁有者在手機輸入配對識別碼，再確認短語相符")
    auth_conn.execute(
        "UPDATE assisted_entry_requests SET status = 'ORIGIN_CONFIRMED', updated_at = ? WHERE id = ?",
        (_iso(_now_dt()), request_id),
    )
    auth_conn.commit()
    return {
        "request_id": request_id,
        "status": "ORIGIN_CONFIRMED",
        "verification_phrase": row["verification_phrase"],
        "message": "發起端已確認配對短語相符，請於已登入裝置檢視明細並按「確認記入」。",
    }


def get_owner_assisted_preview(
    auth_conn: sqlite3.Connection,
    ledger_conn: sqlite3.Connection,
    owner_user_id: str,
    request_id: str,
    target_account_id: str = "ACC_LIVE",
) -> Dict[str, Any]:
    """Only the single claimed owner sees full preview AFTER origin confirmation."""
    _expire_stale_requests(auth_conn)
    row = auth_conn.execute("SELECT * FROM assisted_entry_requests WHERE id = ?" + (" FOR UPDATE" if isinstance(auth_conn,PgUnit) else ""), (request_id,)).fetchone()
    if not row or row["claimed_by_user_id"] != owner_user_id:
        raise PermissionError("無權檢視此代記請求")
    if row["status"] == "PAIRING_CLAIMED":
        return {
            "request_id": row["id"],
            "status": "PAIRING_CLAIMED",
            "ready_for_approval": False,
            "verification_phrase": row["verification_phrase"],
            "message": "等待發起端確認核對短語相符…",
        }
    if row["status"] != "ORIGIN_CONFIRMED" or not row["payload_json"]:
        raise PermissionError(f"此代記請求目前狀態不可核對（{row['status']}）")

    payload = json.loads(row["payload_json"])
    dup_info = find_duplicate_or_similar_execution(
        ledger_conn,
        account_id=target_account_id,
        broker=payload.get("broker") or "ASSISTED_ENTRY",
        broker_execution_id=payload.get("broker_execution_id"),
        symbol=payload["symbol"],
        action=payload["action"],
        net_type=payload["net_type"],
        price=payload["price"],
        sets=payload["sets"],
        multiplier=payload["multiplier"],
        total_fees=payload["total_fees"],
        executed_at=payload["executed_at_utc"],
        legs=_opening_legs(payload),
    )

    open_positions_for_close: List[Dict[str, Any]] = []
    if payload["action"] == "CLOSE":
        rows = ledger_conn.execute(
            """
            SELECT t.id, t.symbol, t.strategy_name, t.opened_at_utc,
                   COALESCE(SUM(CAST(pl.remaining_qty AS REAL)), 0) AS remaining_sets
            FROM trades t
            JOIN position_lots pl ON pl.trade_id = t.id AND pl.status = 'OPEN'
            WHERE t.account_id = ? AND t.symbol = ? AND t.status IN ('OPEN', 'PARTIAL')
            GROUP BY t.id,t.symbol,t.strategy_name,t.opened_at_utc
            """,
            (target_account_id, payload["symbol"]),
        ).fetchall()
        open_positions_for_close = [dict(r) for r in rows if _matching_close(ledger_conn,r['id'],payload) and d(r['remaining_sets'])>=d(payload['sets'])]

    return {
        "request_id": row["id"],
        "status": "ORIGIN_CONFIRMED",
        "ready_for_approval": True,
        "verification_phrase": row["verification_phrase"],
        "payload_version": int(row["payload_version"]),
        "payload_hash": row["payload_hash"],
        "target_account_id": target_account_id,
        "expires_at": row["expires_at"],
        "payload": payload,
        "duplicate_check": dup_info,
        "open_positions_for_close": open_positions_for_close,
        "ledger_version": get_ledger_version(auth_conn,owner_user_id,target_account_id)["version"],
    }


def _opening_legs(payload):
    if payload['action']!='CLOSE':return payload['legs']
    return [dict(l,side='SELL' if l['side']=='BUY' else 'BUY') for l in payload['legs']]

def _matching_close(conn,tid,payload):
    from .sync_dedup import normalize_legs_signature
    orig=[dict(r) for r in conn.execute("SELECT * FROM contract_legs WHERE trade_id=?",(tid,)).fetchall()]
    inverse=[dict(l, side="SELL" if l["side"]=="BUY" else "BUY") for l in payload["legs"]]
    return bool(orig) and normalize_legs_signature(orig)==normalize_legs_signature(inverse)

def approve_assisted_entry(
    auth_conn: sqlite3.Connection,
    ledger_conn: sqlite3.Connection,
    owner_user_id: str,
    request_id: str,
    *,
    expected_payload_hash: str,
    expected_payload_version: int,
    target_account_id: str = "ACC_LIVE",
    close_trade_id: Optional[str] = None,
    expected_ledger_version: Optional[int] = None,
    idempotency_key: Optional[str] = None,
    confirm_independent_fill: bool = False,
) -> Dict[str, Any]:
    """Single-use atomic approval by logged-in owner; commits ONE trade & updates durable ledger version."""
    _expire_stale_requests(auth_conn)
    row = auth_conn.execute("SELECT * FROM assisted_entry_requests WHERE id = ?" + (" FOR UPDATE" if isinstance(auth_conn,PgUnit) else ""), (request_id,)).fetchone()
    if not row or row["claimed_by_user_id"] != owner_user_id:
        raise PermissionError("無權批准此代記請求")
    idem_hash = canonical_json_hash(dict(request=request_id,payload=expected_payload_hash,version=expected_payload_version,
                                          account=target_account_id,close=close_trade_id,ledger_version=expected_ledger_version))
    if row["status"] == "APPROVED_COMMITTED":
        # Safe idempotent replay if same idempotency_key, otherwise reject replay!
        if idempotency_key:
            replayed = lookup_idempotency(auth_conn, owner_user_id, target_account_id, idempotency_key, idem_hash)
            if replayed:
                return replayed
        raise ConflictError("此代記請求已經使用並入帳，禁止重放")
    if row["status"] != "ORIGIN_CONFIRMED" or not row["payload_json"]:
        raise PermissionError(f"此代記請求不可批准（狀態：{row['status']}）")
    if _parse_iso(row["expires_at"]) <= _now_dt():
        auth_conn.execute(
            "UPDATE assisted_entry_requests SET status = 'EXPIRED', payload_json = NULL, updated_at = ? WHERE id = ?",
            (_iso(_now_dt()), request_id),
        )
        auth_conn.commit()
        raise PermissionError("此代記請求已逾時失效")

    # Strict binding: approval applies ONLY to exact payload_hash + payload_version shown on screen!
    if row["payload_hash"] != expected_payload_hash or int(row["payload_version"]) != int(expected_payload_version):
        auth_conn.execute(
            "UPDATE assisted_entry_requests SET status = 'REJECTED', payload_json = NULL, updated_at = ? WHERE id = ?",
            (_iso(_now_dt()), request_id),
        )
        auth_conn.commit()
        raise ConflictError("草稿內容或版本已變動，批准已作廢（零寫入）")

    # Verify target account exists
    acc = ledger_conn.execute("SELECT * FROM accounts WHERE id = ?", (target_account_id,)).fetchone()
    if not acc:
        raise ValueError(f"目標戶口不存在：{target_account_id}")

    payload = json.loads(row["payload_json"])
    cached = lookup_idempotency(auth_conn, owner_user_id, target_account_id, idempotency_key, idem_hash)
    if cached:
        return cached

    if payload["action"]=="CLOSE":
        if expected_ledger_version is None or expected_ledger_version!=get_ledger_version(auth_conn,owner_user_id,target_account_id)["version"]:
            raise ConflictError('原倉已更新或未核對版本，請重新預覽')
    # Unified dedup check right before commit
    dup = find_duplicate_or_similar_execution(
        ledger_conn,
        account_id=target_account_id,
        broker=payload.get("broker") or "ASSISTED_ENTRY",
        broker_execution_id=payload.get("broker_execution_id"),
        symbol=payload["symbol"],
        action=payload["action"],
        net_type=payload["net_type"],
        price=payload["price"],
        sets=payload["sets"],
        multiplier=payload["multiplier"],
        total_fees=payload["total_fees"],
        executed_at=payload["executed_at_utc"],
        legs=_opening_legs(payload),
    )
    if dup["classification"] == "EXACT_DUPLICATE":
        raise ConflictError(dup["reason"], {"duplicate": dup})
    if dup["classification"] == "SUSPECT_DUPLICATE":
        raise ConflictError(dup["reason"], {"duplicate": dup})

    # Commit via the SAME unified ledger engine
    if payload["action"] == "CLOSE":
        if not close_trade_id:
            raise ValueError("平倉代記必須由擁有者在手機明確選擇原持倉交易編號")
        selected=ledger_conn.execute("SELECT id FROM trades WHERE id=? AND account_id=? AND symbol=? AND status IN ('OPEN','PARTIAL')",(close_trade_id,target_account_id,payload['symbol'])).fetchone()
        if not selected or not _matching_close(ledger_conn,close_trade_id,payload):
            raise ValueError("原倉帳戶或合約不符，請重新核對")
        result = close_trade(
            ledger_conn,
            trade_id=close_trade_id,
            close_qty=d(payload["sets"]),
            close_price=d(payload["price"]),
            close_net_type=payload["net_type"],
            total_fees=d(payload["total_fees"]),
            executed_at=payload["executed_at_utc"],
            broker_execution_id=payload.get("broker_execution_id"),
            source="ASSISTED_ENTRY",
        )
        committed_tid = close_trade_id
    else:
        result = open_trade(
            ledger_conn,
            account_id=target_account_id,
            pool_id=None,
            symbol=payload["symbol"],
            legs=payload["legs"],
            net_type=payload["net_type"],
            price=d(payload["price"]),
            sets=d(payload["sets"]),
            multiplier=d(payload["multiplier"]),
            total_fees=d(payload["total_fees"]),
            executed_at=payload["executed_at_utc"],
            broker=payload.get("broker") or "ASSISTED_ENTRY",
            broker_execution_id=payload.get("broker_execution_id"),
            intended_strategy=payload.get("strategy_code"),
            strategy_code_override=payload.get("strategy_code"),
            notes={"assisted_request_id": request_id},
            tags=["ASSISTED_ENTRY"],
            source="ASSISTED_ENTRY",
        )
        committed_tid = result["trade_id"]

    ts = _iso(_now_dt())
    auth_conn.execute(
        """
        UPDATE assisted_entry_requests
        SET status = 'APPROVED_COMMITTED',
            target_account_id = ?,
            committed_trade_id = ?,
            committed_qty = ?,
            committed_at = ?,
            payload_json = NULL,
            updated_at = ?
        WHERE id = ?
        """,
        (target_account_id, committed_tid, str(payload["sets"]), ts, ts, request_id),
    )
    auth_conn.commit()

    ver_info = bump_ledger_version(
        auth_conn,
        owner_user_id,
        target_account_id,
        event_type=f"ASSISTED_{payload['action']}",
        trade_id=committed_tid,
        summary={"symbol": payload["symbol"], "sets": payload["sets"], "source": "ASSISTED_ENTRY"},
    )
    out = {
        "approved": True,
        "request_id": request_id,
        "trade_id": committed_tid,
        "account_id": target_account_id,
        "committed_qty": str(payload["sets"]),
        "committed_at": ts,
        "ledger_version": ver_info["version"],
        "result": result,
    }
    save_idempotency(auth_conn, owner_user_id, target_account_id, idempotency_key, idem_hash, committed_tid, out)
    return out


def reject_assisted_entry(
    auth_conn: sqlite3.Connection,
    request_id: str,
    owner_user_id: Optional[str] = None,
    origin_token: Optional[str] = None,
) -> Dict[str, Any]:
    """Reject & purge draft (by claimed owner OR originating assistant)."""
    row = auth_conn.execute("SELECT * FROM assisted_entry_requests WHERE id = ?" + (" FOR UPDATE" if isinstance(auth_conn,PgUnit) else ""), (request_id,)).fetchone()
    if not row:
        raise PermissionError("找不到代記請求")
    is_owner = bool(owner_user_id and row["claimed_by_user_id"] == owner_user_id)
    is_origin = bool(origin_token and hmac.compare_digest(row["origin_session_hash"], _hash_secret(origin_token)))
    if not (is_owner or is_origin):
        raise PermissionError("無權拒絕此代記請求")
    if row["status"] == "APPROVED_COMMITTED":
        raise ConflictError("此代記請求已完成入帳，無法拒絕")
    auth_conn.execute(
        "UPDATE assisted_entry_requests SET status = 'REJECTED', payload_json = NULL, updated_at = ? WHERE id = ?",
        (_iso(_now_dt()), request_id),
    )
    auth_conn.commit()
    return {"request_id": request_id, "status": "REJECTED", "purged": True}
