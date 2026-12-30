from __future__ import annotations

import csv
import hashlib
import io
import json
import sqlite3
import uuid
from decimal import Decimal
from typing import Any, Dict, List, Optional

from .capital import get_account_capital_overview
from .db import SCHEMA_VERSION, backup_db
from .ledger import close_trade, create_account, open_trade
from .money import ZERO, d, format_utc, now_utc, ny_trade_date, parse_iso_to_utc, q2, sanitize_csv_cell
from .strategies import parse_structure_code


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


IBKR_DEFAULT_MAP = {
    "account": ["ClientAccountID", "AccountId", "Account", "account"],
    "execution_id": ["IBExecID", "ExecID", "TradeID", "execution_id"],
    "trade_id": ["OrderID", "IBOrderID", "trade_id"],
    "time_iso": ["DateTime", "TradeDate", "time_iso"],
    "symbol": ["UnderlyingSymbol", "Symbol", "symbol"],
    "expiry": ["Expiry", "LastTradeDateOrContractMonth", "expiry"],
    "strike": ["Strike", "strike"],
    "right": ["Put/Call", "Right", "right"],
    "buy_sell": ["Buy/Sell", "Side", "side"],
    "open_close": ["Open/CloseIndicator", "OpenClose", "action"],
    "price": ["TradePrice", "Price", "price"],
    "sets": ["Quantity", "sets", "qty"],
    "multiplier": ["Multiplier", "multiplier"],
    "total_fees_usd": ["IBCommission", "Commission", "total_fees_usd", "fees"],
    "net_cash": ["NetCash", "net_cash"],
    "currency": ["CurrencyPrimary", "Currency", "currency"],
}


def _pick(row: Dict[str, str], keys: List[str], default: str = "") -> str:
    for k in keys:
        if k in row and row[k] is not None and str(row[k]).strip() != "":
            return str(row[k]).strip()
    return default


def _normalize_row(
    raw: Dict[str, str],
    format_type: str,
    column_mapping: Optional[Dict[str, str]] = None,
    default_account_name: str = "DEMO",
) -> Dict[str, Any]:
    fmt = format_type.upper()
    if fmt == "GENERIC_CSV":
        return {
            "account": (raw.get("account") or default_account_name).strip(),
            "execution_id": (raw.get("execution_id") or "").strip() or None,
            "trade_id": (raw.get("trade_id") or "").strip() or None,
            "time_iso": (raw.get("time_iso") or "").strip(),
            "symbol": (raw.get("symbol") or "").strip().upper(),
            "expiry": (raw.get("expiry") or "").strip() or None,
            "structure": (raw.get("structure") or "").strip().upper(),
            "action": (raw.get("action") or "OPEN").strip().upper(),
            "net_type": (raw.get("net_type") or "CREDIT").strip().upper(),
            "price": (raw.get("price") or "0").strip(),
            "sets": (raw.get("sets") or "1").strip(),
            "multiplier": (raw.get("multiplier") or "100").strip(),
            "total_fees_usd": (raw.get("total_fees_usd") or "0").strip(),
            "currency": (raw.get("currency") or "USD").strip().upper(),
            "broker": "GENERIC_CSV",
            "net_cash_includes_fees": False,
        }

    if fmt == "IBKR_FLEX":
        acct = _pick(raw, IBKR_DEFAULT_MAP["account"], default_account_name)
        exec_id = _pick(raw, IBKR_DEFAULT_MAP["execution_id"]) or None
        trade_id = _pick(raw, IBKR_DEFAULT_MAP["trade_id"]) or None
        ts = _pick(raw, IBKR_DEFAULT_MAP["time_iso"]).replace(";", "T")
        if len(ts) == 8 and ts.isdigit():
            ts = f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}T10:00:00-04:00"
        sym = _pick(raw, IBKR_DEFAULT_MAP["symbol"]).split()[0].upper()
        exp = _pick(raw, IBKR_DEFAULT_MAP["expiry"])
        if len(exp) == 8 and exp.isdigit():
            exp = f"{exp[:4]}-{exp[4:6]}-{exp[6:8]}"
        strike = _pick(raw, IBKR_DEFAULT_MAP["strike"])
        right_raw = _pick(raw, IBKR_DEFAULT_MAP["right"]).upper()
        right = "PUT" if right_raw in ("P", "PUT") else ("CALL" if right_raw in ("C", "CALL") else "STOCK")
        bs = _pick(raw, IBKR_DEFAULT_MAP["buy_sell"]).upper()
        qty_raw = d(_pick(raw, IBKR_DEFAULT_MAP["sets"], "1"))
        if not bs:
            bs = "SELL" if qty_raw < ZERO else "BUY"
        oc = _pick(raw, IBKR_DEFAULT_MAP["open_close"], "O").upper()
        action = "CLOSE" if oc in ("C", "CLOSE", "CLOSED") else "OPEN"
        net_type = "CREDIT" if bs in ("SELL", "S", "SHORT") else "DEBIT"
        side_word = "SHORT" if bs in ("SELL", "S", "SHORT") else "LONG"
        structure = f"{side_word}_{strike}{'P' if right == 'PUT' else 'C'}" if right in ("PUT", "CALL") and strike else "STOCK"
        comm = abs(d(_pick(raw, IBKR_DEFAULT_MAP["total_fees_usd"], "0")))
        return {
            "account": acct,
            "execution_id": exec_id,
            "trade_id": trade_id,
            "time_iso": ts,
            "symbol": sym,
            "expiry": exp or None,
            "structure": structure,
            "action": action,
            "net_type": net_type,
            "price": str(abs(d(_pick(raw, IBKR_DEFAULT_MAP["price"], "0")))),
            "sets": str(abs(qty_raw)),
            "multiplier": _pick(raw, IBKR_DEFAULT_MAP["multiplier"], "100" if right != "STOCK" else "1"),
            "total_fees_usd": str(q2(comm)),
            "currency": _pick(raw, IBKR_DEFAULT_MAP["currency"], "USD").upper(),
            "broker": "IBKR_FLEX",
            "net_cash_includes_fees": False,
        }

    # FUTU_CSV / Custom mapped CSV
    cmap = column_mapping or {}

    def mget(field: str, fallback: str = "") -> str:
        col = cmap.get(field, field)
        return (raw.get(col) or fallback).strip()

    raw_dir = mget("side", mget("net_type", "CREDIT")).upper()
    net_type = "CREDIT" if any(k in raw_dir for k in ("SELL", "CREDIT", "賣", "收")) else "DEBIT"
    raw_act = mget("action", "OPEN").upper()
    action = "CLOSE" if any(k in raw_act for k in ("CLOSE", "平")) else "OPEN"
    return {
        "account": mget("account", default_account_name),
        "execution_id": mget("execution_id") or None,
        "trade_id": mget("trade_id") or None,
        "time_iso": mget("time_iso"),
        "symbol": mget("symbol").upper(),
        "expiry": mget("expiry") or None,
        "structure": mget("structure").upper(),
        "action": action,
        "net_type": net_type,
        "price": mget("price", "0"),
        "sets": mget("sets", "1"),
        "multiplier": mget("multiplier", "100"),
        "total_fees_usd": mget("total_fees_usd", "0"),
        "currency": mget("currency", "USD").upper(),
        "broker": "FUTU_MOOMOO_CSV",
        "net_cash_includes_fees": False,
    }


def preview_csv_import(
    conn: sqlite3.Connection,
    csv_text: str,
    account_id: str,
    format_type: str = "GENERIC_CSV",
    column_mapping: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Preview CSV import rows: classifies NEW / DUPLICATE / SUSPECT_DUPLICATE / CONFLICT / UNMATCHED / ERROR."""
    acc = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if not acc:
        raise ValueError(f"Account not found: {account_id}")

    reader = csv.DictReader(io.StringIO(csv_text.strip()))
    rows_out: List[Dict[str, Any]] = []
    counts = {"NEW": 0, "DUPLICATE": 0, "SUSPECT_DUPLICATE": 0, "CONFLICT": 0, "UNMATCHED": 0, "ERROR": 0}

    seen_exec_ids_in_file = set()
    # Track simulated open sets per trade_id within this file so OPEN followed by CLOSE in same CSV previews as valid!
    simulated_open_qty: Dict[str, Decimal] = {}
    for tr in conn.execute("SELECT id FROM trades WHERE account_id = ? AND status IN ('OPEN', 'PARTIAL')", (account_id,)).fetchall():
        rem = sum(
            (d(l["remaining_qty"]) for l in conn.execute("SELECT remaining_qty FROM position_lots WHERE trade_id = ? AND status = 'OPEN'", (tr["id"],)).fetchall()),
            ZERO,
        )
        simulated_open_qty[tr["id"]] = rem

    for idx, raw in enumerate(reader, start=1):
        try:
            norm = _normalize_row(raw, format_type, column_mapping, default_account_name=acc["alias"] or acc["name"])
            if not norm["symbol"] or not norm["time_iso"]:
                raise ValueError("缺少標的（symbol）或成交時間（time_iso）")
            dt_utc = format_utc(parse_iso_to_utc(norm["time_iso"]))
            td_ny = ny_trade_date(dt_utc)
            qty_d = d(norm["sets"])
            price_d = d(norm["price"])
            d(norm["multiplier"])
            d(norm["total_fees_usd"])
            if qty_d <= ZERO:
                raise ValueError("張數／組數必須大於 0")
        except Exception as exc:
            counts["ERROR"] += 1
            rows_out.append({"row_num": idx, "status": "ERROR", "reason": str(exc), "raw": raw})
            continue

        # 1. Opening date conflict check (prevent double counting history before opening_date snapshot)
        if acc["opening_date"] and td_ny < acc["opening_date"]:
            counts["CONFLICT"] += 1
            rows_out.append(
                {
                    "row_num": idx,
                    "status": "CONFLICT",
                    "reason": f"成交日 {td_ny} 早於戶口期初快照開始日 {acc['opening_date']}，避免重複計入期初餘額。",
                    "normalized": norm,
                }
            )
            continue

        # 2. Unified deduplication: reliable broker execution ID vs LOCAL_.../missing ID content fingerprint
        from .sync_dedup import find_duplicate_or_similar_execution, is_reliable_broker_exec_id

        ex_id = norm["execution_id"]
        if is_reliable_broker_exec_id(ex_id):
            dup_db = conn.execute(
                "SELECT id FROM executions WHERE account_id = ? AND broker_execution_id = ? AND is_void = 0",
                (account_id, ex_id),
            ).fetchone()
            if dup_db or ex_id in seen_exec_ids_in_file:
                counts["DUPLICATE"] += 1
                rows_out.append(
                    {
                        "row_num": idx,
                        "status": "DUPLICATE",
                        "reason": f"相同戶口＋可靠成交 ID ({ex_id}) 已存在，將自動略過不重複入帳。",
                        "normalized": norm,
                    }
                )
                continue
            seen_exec_ids_in_file.add(ex_id)
        else:
            # Missing or LOCAL_... synthetic ID: check canonical UTC + legs + economics fingerprint (default DO NOT add!)
            parsed_legs = []
            if norm.get("structure"):
                try:
                    parsed_legs = parse_structure_code(
                        norm["structure"],
                        symbol=norm["symbol"],
                        expiry=norm.get("expiry"),
                        multiplier=norm.get("multiplier") or "100",
                    )
                except Exception:
                    parsed_legs = []
            dup = find_duplicate_or_similar_execution(
                conn,
                account_id=account_id,
                broker=norm["broker"],
                broker_execution_id=ex_id,
                symbol=norm["symbol"],
                action=norm["action"],
                net_type=norm["net_type"],
                price=norm["price"],
                sets=norm["sets"],
                multiplier=norm["multiplier"],
                total_fees=norm["total_fees_usd"],
                executed_at=norm["time_iso"],
                legs=parsed_legs,
            )
            if dup["classification"] in ("EXACT_DUPLICATE", "SUSPECT_DUPLICATE"):
                counts["SUSPECT_DUPLICATE"] += 1
                rows_out.append(
                    {
                        "row_num": idx,
                        "status": "SUSPECT_DUPLICATE",
                        "reason": dup["reason"],
                        "existing_summary": dup.get("existing_summary"),
                        "normalized": norm,
                    }
                )
                continue

        # 3. Check CLOSE matchability
        tid_key = f"{account_id}:{norm['trade_id']}" if norm["trade_id"] else None
        if norm["action"] == "CLOSE":
            open_avail = ZERO
            if tid_key and tid_key in simulated_open_qty:
                open_avail = simulated_open_qty[tid_key]
            elif norm["trade_id"] and norm["trade_id"] in simulated_open_qty:
                open_avail = simulated_open_qty[norm["trade_id"]]
            if open_avail < qty_d:
                counts["UNMATCHED"] += 1
                rows_out.append(
                    {
                        "row_num": idx,
                        "status": "UNMATCHED",
                        "reason": f"平倉單找不到足夠未平倉原倉（需要 {qty_d}，可用 {open_avail}），待配對。",
                        "normalized": norm,
                    }
                )
                continue
            if tid_key and tid_key in simulated_open_qty:
                simulated_open_qty[tid_key] -= qty_d
            elif norm["trade_id"] in simulated_open_qty:
                simulated_open_qty[norm["trade_id"]] -= qty_d
        else:
            if tid_key:
                simulated_open_qty[tid_key] = simulated_open_qty.get(tid_key, ZERO) + qty_d

        counts["NEW"] += 1
        rows_out.append({"row_num": idx, "status": "NEW", "reason": "可正常匯入", "normalized": norm})

    return {
        "format_type": format_type,
        "account_id": account_id,
        "headers": reader.fieldnames or [],
        "counts": counts,
        "rows": rows_out,
        "note": "此格式為欄位配對匯入，未宣稱已直連券商 API。",
    }


def commit_csv_import(
    conn: sqlite3.Connection,
    csv_text: str,
    account_id: str,
    pool_id: Optional[str] = None,
    format_type: str = "GENERIC_CSV",
    filename: str = "upload.csv",
    column_mapping: Optional[Dict[str, str]] = None,
    allow_suspect_duplicates: bool = False,
) -> Dict[str, Any]:
    """Commit previewed CSV rows inside a tracked import_batch (supports rollback & re-import)."""
    prev = preview_csv_import(conn, csv_text, account_id, format_type, column_mapping)
    batch_id = _uid("IMP")
    file_hash = hashlib.sha256(csv_text.encode("utf-8")).hexdigest()[:16]
    ts = format_utc(now_utc())

    conn.execute(
        """
        INSERT INTO import_batches (id, account_id, format_type, filename, file_hash, status, summary_json, raw_mapping_json, created_at)
        VALUES (?, ?, ?, ?, ?, 'IMPORTED', ?, ?, ?)
        """,
        (
            batch_id,
            account_id,
            format_type,
            filename,
            file_hash,
            json.dumps(prev["counts"], ensure_ascii=False),
            json.dumps(column_mapping or {}, ensure_ascii=False),
            ts,
        ),
    )

    imported_results: List[Dict[str, Any]] = []
    skipped_rows: List[Dict[str, Any]] = []

    for row in prev["rows"]:
        st = row["status"]
        if st in ("DUPLICATE", "CONFLICT", "UNMATCHED", "ERROR"):
            skipped_rows.append(row)
            continue
        if st == "SUSPECT_DUPLICATE" and not allow_suspect_duplicates:
            skipped_rows.append(row)
            continue

        n = row["normalized"]
        canonical_tid = f"{account_id}:{n['trade_id']}" if n["trade_id"] else None
        mult_d = d(n["multiplier"])
        legs = parse_structure_code(n["structure"], n["symbol"], n["expiry"], mult_d)

        if n["action"] == "OPEN":
            res = open_trade(
                conn,
                account_id=account_id,
                pool_id=pool_id,
                symbol=n["symbol"],
                legs=legs,
                net_type=n["net_type"],
                price=d(n["price"]),
                sets=d(n["sets"]),
                multiplier=mult_d,
                total_fees=d(n["total_fees_usd"]),
                executed_at=n["time_iso"],
                broker=n["broker"],
                broker_execution_id=n["execution_id"],
                trade_id=canonical_tid,
                structure=n["structure"],
                currency=n["currency"],
                source=f"IMPORT_{format_type}",
                import_batch_id=batch_id,
            )
            imported_results.append({"row_num": row["row_num"], "action": "OPEN", "result": res})
        elif n["action"] == "CLOSE":
            target_tid = canonical_tid
            if target_tid and not conn.execute("SELECT id FROM trades WHERE id = ?", (target_tid,)).fetchone():
                target_tid = n["trade_id"]
            res = close_trade(
                conn,
                trade_id=target_tid,
                close_qty=d(n["sets"]),
                close_price=d(n["price"]),
                close_net_type=n["net_type"],
                total_fees=d(n["total_fees_usd"]),
                executed_at=n["time_iso"],
                broker=n["broker"],
                broker_execution_id=n["execution_id"],
                import_batch_id=batch_id,
                source=f"IMPORT_{format_type}",
            )
            imported_results.append({"row_num": row["row_num"], "action": "CLOSE", "result": res})

    conn.execute(
        "UPDATE import_batches SET summary_json = ? WHERE id = ?",
        (json.dumps({"imported_count": len(imported_results), "skipped_count": len(skipped_rows), "preview_counts": prev["counts"]}, ensure_ascii=False), batch_id),
    )
    conn.commit()
    return {
        "batch_id": batch_id,
        "file_hash": file_hash,
        "imported_count": len(imported_results),
        "skipped_count": len(skipped_rows),
        "imported": imported_results,
        "skipped": skipped_rows,
    }


def rollback_import_batch(conn: sqlite3.Connection, batch_id: str) -> Dict[str, Any]:
    """Roll back an entire import batch cleanly so the user can re-import without duplicates or drift."""
    batch = conn.execute("SELECT * FROM import_batches WHERE id = ?", (batch_id,)).fetchone()
    if not batch:
        raise ValueError(f"Import batch not found: {batch_id}")
    if batch["status"] == "ROLLED_BACK":
        raise ValueError("此匯入批次已經撤銷")

    execs = conn.execute(
        "SELECT * FROM executions WHERE import_batch_id = ? ORDER BY executed_at_utc DESC, rowid DESC",
        (batch_id,),
    ).fetchall()

    from .pg_adapter import PgUnit
    is_pg = isinstance(conn, PgUnit)

    # Unwind CLOSE executions first, then OPEN executions
    for ex in execs:
        if ex["action"] == "CLOSE":
            matches = conn.execute("SELECT * FROM lot_matches WHERE close_execution_id = ?", (ex["id"],)).fetchall()
            for m in matches:
                lot = conn.execute("SELECT * FROM position_lots WHERE id = ?", (m["open_lot_id"],)).fetchone()
                if lot:
                    restored_rem = d(lot["remaining_qty"]) + d(m["matched_qty"])
                    restored_fee = q2(d(lot["unallocated_fee"]) + d(m["allocated_open_fee"]))
                    conn.execute(
                        "UPDATE position_lots SET remaining_qty = ?, unallocated_fee = ?, status = 'OPEN' WHERE id = ?",
                        (str(restored_rem), str(restored_fee), lot["id"]),
                    )
            if is_pg:
                conn.execute(
                    """
                    UPDATE lot_matches
                    SET matched_qty = '0', allocated_open_cashflow = '0.00', close_cashflow = '0.00',
                        allocated_open_fee = '0.00', close_fee = '0.00',
                        realized_gross_pnl = '0.00', realized_net_pnl = '0.00',
                        override_audit_json = '{"voided":true,"reason":"import_batch_rollback"}'
                    WHERE close_execution_id = ?
                    """,
                    (ex["id"],),
                )
            else:
                conn.execute("DELETE FROM lot_matches WHERE close_execution_id = ?", (ex["id"],))

    open_exec_ids = [e["id"] for e in execs if e["action"] == "OPEN"]
    trade_ids_touched = list({e["trade_id"] for e in execs if e["trade_id"]})
    if is_pg:
        conn.execute("UPDATE cash_ledger SET is_void = 1 WHERE import_batch_id = ?", (batch_id,))
        if open_exec_ids:
            ph = ",".join("?" for _ in open_exec_ids)
            conn.execute(f"UPDATE position_lots SET status = 'VOID', remaining_qty = '0' WHERE open_execution_id IN ({ph})", open_exec_ids)
        conn.execute("UPDATE executions SET is_void = 1 WHERE import_batch_id = ?", (batch_id,))
        for tid in trade_ids_touched:
            cnt = conn.execute("SELECT COUNT(*) AS c FROM executions WHERE trade_id = ? AND is_void = 0", (tid,)).fetchone()["c"]
            if cnt == 0:
                conn.execute("UPDATE trades SET status = 'VOID' WHERE id = ?", (tid,))
            else:
                rem = sum(
                    (d(r["remaining_qty"]) for r in conn.execute("SELECT remaining_qty FROM position_lots WHERE trade_id = ? AND status = 'OPEN'", (tid,)).fetchall()),
                    ZERO,
                )
                conn.execute("UPDATE trades SET status = ? WHERE id = ?", ("OPEN" if rem > ZERO else "CLOSED", tid))
    else:
        conn.execute("DELETE FROM cash_ledger WHERE import_batch_id = ?", (batch_id,))
        if open_exec_ids:
            ph = ",".join("?" for _ in open_exec_ids)
            conn.execute(f"DELETE FROM position_lots WHERE open_execution_id IN ({ph})", open_exec_ids)
        conn.execute("DELETE FROM executions WHERE import_batch_id = ?", (batch_id,))

        # Clean up trades that no longer have any executions
        for tid in trade_ids_touched:
            cnt = conn.execute("SELECT COUNT(*) AS c FROM executions WHERE trade_id = ?", (tid,)).fetchone()["c"]
            if cnt == 0:
                conn.execute("DELETE FROM trades WHERE id = ?", (tid,))
            else:
                rem = sum(
                    (d(r["remaining_qty"]) for r in conn.execute("SELECT remaining_qty FROM position_lots WHERE trade_id = ? AND status = 'OPEN'", (tid,)).fetchall()),
                    ZERO,
                )
                conn.execute("UPDATE trades SET status = ? WHERE id = ?", ("OPEN" if rem > ZERO else "CLOSED", tid))

    conn.execute("UPDATE import_batches SET status = 'ROLLED_BACK' WHERE id = ?", (batch_id,))
    conn.commit()
    return {"batch_id": batch_id, "account_id": batch["account_id"], "status": "ROLLED_BACK", "removed_executions": len(execs)}


def export_executions_csv(conn: sqlite3.Connection, account_id: Optional[str] = None) -> str:
    """Export UTF-8 CSV with spreadsheet formula injection defense."""
    sql = """
        SELECT e.*, a.alias AS account_alias, t.strategy_code, t.strategy_name, t.notes_json
        FROM executions e
        JOIN accounts a ON a.id = e.account_id
        LEFT JOIN trades t ON t.id = e.trade_id
        WHERE e.is_void = 0
    """
    params: List[Any] = []
    if account_id:
        sql += " AND e.account_id = ?"
        params.append(account_id)
    sql += " ORDER BY e.executed_at_utc ASC, e.rowid ASC"
    rows = conn.execute(sql, params).fetchall()

    headers = [
        "account_id", "account_alias", "broker", "broker_execution_id", "trade_id",
        "executed_at_utc", "trade_date_ny", "settle_date_ny", "symbol", "expiry",
        "strategy_code", "strategy_name", "structure", "action", "net_type",
        "price", "qty", "multiplier", "gross_cashflow", "total_fees", "net_cashflow",
        "currency", "source", "notes",
    ]
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for r in rows:
        note_str = ""
        if r["notes_json"]:
            try:
                nd = json.loads(r["notes_json"])
                note_str = nd.get("entry_reason") or nd.get("exit_reason") or ""
            except Exception:
                note_str = ""
        vals = [
            r["account_id"], r["account_alias"], r["broker"], r["broker_execution_id"] or "", r["trade_id"] or "",
            r["executed_at_utc"], r["trade_date_ny"], r["settle_date_ny"], r["symbol"], r["expiry"] or "",
            r["strategy_code"] or "", r["strategy_name"] or "", r["structure"], r["action"], r["net_type"],
            r["price"], r["qty"], r["multiplier"], r["gross_cashflow"], r["total_fees"], r["net_cashflow"],
            r["currency"], r["source"], note_str,
        ]
        writer.writerow([sanitize_csv_cell(v) for v in vals])
    return buf.getvalue()


EXPORT_TABLES = [
    "accounts",
    "capital_pools",
    "trades",
    "contract_legs",
    "orders",
    "import_batches",
    "executions",
    "position_lots",
    "lot_matches",
    "cash_ledger",
    "settlement_events",
    "quotes",
    "reconciliations",
    "rule_cards",
    "reviews",
]


def _per_account_snapshot_checksums(conn: sqlite3.Connection) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for acc in conn.execute("SELECT id, name, mode FROM accounts ORDER BY id ASC").fetchall():
        aid = acc["id"]
        ov = get_account_capital_overview(conn, aid)
        trades_cnt = conn.execute("SELECT COUNT(*) AS c FROM trades WHERE account_id = ? AND status != 'VOID'", (aid,)).fetchone()["c"]
        open_lots_cnt = conn.execute("SELECT COUNT(*) AS c FROM position_lots WHERE account_id = ? AND status = 'OPEN'", (aid,)).fetchone()["c"]
        realized = sum(
            (d(r["realized_net_pnl"]) for r in conn.execute("SELECT realized_net_pnl FROM lot_matches WHERE account_id = ?", (aid,)).fetchall()),
            ZERO,
        )
        total_res = sum((d(p["open_reserve"]) for p in ov["strategy_budgets"]), ZERO)
        out[aid] = {
            "name": acc["name"],
            "mode": acc["mode"],
            "book_cash": ov["book_cash"]["base_currency_book_cash"],
            "open_lot_count": open_lots_cnt,
            "trade_count": trades_cnt,
            "realized_net_pnl": str(q2(realized)),
            "total_open_reserve": str(q2(total_res)),
        }
    return out


def export_versioned_json(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Export complete versioned JSON backup with per-account verification checksums."""
    tables_data: Dict[str, List[Dict[str, Any]]] = {}
    for tbl in EXPORT_TABLES:
        tables_data[tbl] = [dict(r) for r in conn.execute(f"SELECT * FROM {tbl}").fetchall()]
    return {
        "schema_version": SCHEMA_VERSION,
        "exported_at_utc": format_utc(now_utc()),
        "app": "Lawrence Options Strategy Workbench V2",
        "account_checksums": _per_account_snapshot_checksums(conn),
        "tables": tables_data,
    }


def preview_json_restore(conn: sqlite3.Connection, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Preview what a versioned JSON restore will overwrite, without mutating the DB."""
    if "tables" not in payload or "schema_version" not in payload:
        raise ValueError("無效的版本化 JSON 備份檔（缺少 schema_version 或 tables）")
    incoming_counts = {tbl: len(payload["tables"].get(tbl, [])) for tbl in EXPORT_TABLES}
    current_counts = {tbl: conn.execute(f"SELECT COUNT(*) AS c FROM {tbl}").fetchone()["c"] for tbl in EXPORT_TABLES}
    return {
        "is_preview": True,
        "backup_schema_version": payload.get("schema_version"),
        "current_schema_version": SCHEMA_VERSION,
        "exported_at_utc": payload.get("exported_at_utc"),
        "incoming_counts": incoming_counts,
        "current_counts": current_counts,
        "incoming_account_checksums": payload.get("account_checksums", {}),
        "current_account_checksums": _per_account_snapshot_checksums(conn),
        "warning": "確認還原前系統會自動建立現有資料庫嘅可還原備份。",
    }


def restore_versioned_json(conn: sqlite3.Connection, payload: Dict[str, Any], db_path: Optional[Any] = None) -> Dict[str, Any]:
    """Atomically restore from a versioned JSON snapshot after creating an automatic SQLite backup,
    then verify per-account cash, positions, trade count, realized P&L, and reserve match 100%.
    """
    if "tables" not in payload:
        raise ValueError("無效的版本化 JSON 備份檔")
    backup_file = backup_db(db_path, label="pre_json_restore")

    conn.execute("PRAGMA foreign_keys = OFF;")
    try:
        for tbl in reversed(EXPORT_TABLES):
            conn.execute(f"DELETE FROM {tbl}")
        for tbl in EXPORT_TABLES:
            rows = payload["tables"].get(tbl, [])
            if not rows:
                continue
            cols = list(rows[0].keys())
            placeholders = ",".join("?" for _ in cols)
            col_sql = ",".join(cols)
            for row in rows:
                conn.execute(
                    f"INSERT INTO {tbl} ({col_sql}) VALUES ({placeholders})",
                    [row.get(c) for c in cols],
                )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON;")

    after_checksums = _per_account_snapshot_checksums(conn)
    expected = payload.get("account_checksums", {})
    matches_expected = (after_checksums == expected) if expected else True

    return {
        "restored": True,
        "pre_restore_backup": str(backup_file) if backup_file else None,
        "verification_passed": matches_expected,
        "expected_checksums": expected,
        "actual_checksums": after_checksums,
    }
