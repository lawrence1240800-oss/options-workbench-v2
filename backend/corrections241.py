"""Recalculate eligible manual fills in isolation, never rebook a broker execution.
Only explicitly mapped scalar fields are updated. Keep primary keys and links.
"""

from contextlib import closing
from copy import deepcopy
from collections import defaultdict
from datetime import date
import json
import re
import sqlite3
from . import db, ledger
from .money import d, q2, q4, parse_iso_to_utc, format_utc, ny_trade_date, now_utc
from .pools241 import pool, number
from .strategies import parse_structure_code
from .sync_dedup import find_duplicate_or_similar_execution

EDIT = ("net_type", "price", "qty", "total_fees", "executed_at_utc")
META = ("entry_reason", "tags")
LOCKED = "此紀錄只可修改備註同標籤。請核對資金池狀態、匯入來源、換倉、交收或合約資料。"
FIELDS = {
    "trades": "pool_id symbol status opened_at_utc closed_at_utc first_open_month settlement_style strategy_code strategy_name",
    "contract_legs": "symbol expiry right strike side open_action settlement_style",
    "position_lots": "pool_id symbol contract_key expiry right strike side open_qty remaining_qty open_price open_signed_cashflow open_total_fee unallocated_fee status opened_at_utc trade_date_ny",
    "executions": "pool_id symbol expiry structure net_type price qty gross_cashflow total_fees net_cashflow executed_at_utc trade_date_ny settle_date_ny matched_qty remaining_qty unallocated_fee",
    "lot_matches": "matched_qty allocated_open_cashflow close_cashflow allocated_open_fee close_fee realized_gross_pnl realized_net_pnl realized_date_ny",
    "cash_ledger": "pool_id amount trade_date_ny settle_date_ny description",
}


def rows(c, table, tid, order="id"):
    return [
        dict(x)
        for x in c.execute(f"SELECT * FROM {table} WHERE trade_id=? ORDER BY {order}", (tid,)).fetchall()
    ]


def load(c, acc, tid):
    t = c.execute(
        "SELECT * FROM trades WHERE account_id=? AND id=? AND status<>'VOID'", (acc, tid)
    ).fetchone()
    if not t:
        raise ValueError("找不到本戶口嘅交易")
    t = dict(t)
    data = dict(
        trades=[t],
        contract_legs=rows(c, "contract_legs", tid, "leg_index"),
        executions=rows(c, "executions", tid, "executed_at_utc,rowid"),
        position_lots=rows(c, "position_lots", tid),
        lot_matches=rows(c, "lot_matches", tid),
        cash_ledger=rows(c, "cash_ledger", tid),
    )
    if any(row.get("account_id", acc) != acc for group in data.values() for row in group):
        raise ValueError("關聯紀錄戶口不符，請先對帳")
    return data


def eligible(c, data):
    t = data["trades"][0]
    tid = t["id"]
    legs, ex, lots, mm, cash = (
        data[k] for k in ("contract_legs", "executions", "position_lots", "lot_matches", "cash_ledger")
    )
    if (
        t["source"] != "MANUAL"
        or t["currency"] != "USD"
        or t["chain_type"] != "SINGLE"
        or t["parent_trade_id"]
        or t["root_trade_id"] != tid
        or t["needs_reconciliation"]
        or len(lots) != 1
        or not 1 <= len(ex) <= 50
        or ex[0]["action"] != "OPEN"
        or any(e["action"] != "CLOSE" for e in ex[1:])
        or lots[0]["open_execution_id"] != ex[0]["id"]
        or lots[0]["status"] == "VOID"
        or len(mm) != len(ex) - 1
        or not 1 <= len(legs) <= 4
        or len({x["expiry"] for x in legs}) != 1
        or not legs[0]["expiry"]
        or not re.fullmatch(r"(?:(?:SHORT|LONG|BUY|SELL)_\d+(?:\.\d+)?[CP]_?)+", ex[0]["structure"])
        or any(
            x["asset_class"] != "OPTION"
            or x["symbol"] != t["symbol"]
            or not x["is_standard"]
            or x["contract_id"]
            or d(x["multiplier"]) != 100
            or d(x["ratio"]) != 1
            for x in legs
        )
        or any(
            e["source"] != "MANUAL"
            or e["broker"] != "MANUAL"
            or not e["is_combo_net"]
            or e["broker_execution_id"]
            or e["import_batch_id"]
            or e["order_id"]
            or e["is_void"]
            or e["net_cash_includes_fees"]
            or e["fees_unknown"]
            or e["currency"] != "USD"
            or e["pool_id"] != t["pool_id"]
            or e["symbol"] != t["symbol"]
            or e["leg_id"]
            or d(e["multiplier"]) != 100
            or any(d(e[k]) for k in ("commission", "exchange_fee", "tax"))
            for e in ex
        )
        or any(
            m["match_method"] != "FIFO" or m["is_pending_allocation"] or m["open_lot_id"] != lots[0]["id"]
            for m in mm
        )
        or {m["close_execution_id"] for m in mm} != {e["id"] for e in ex[1:]}
        or any(
            x["is_void"]
            or x["entry_type"] not in ("TRADE_CASHFLOW", "FEE")
            or x["import_batch_id"]
            or x["execution_id"] not in {e["id"] for e in ex}
            for x in cash
        )
        or c.execute(
            "SELECT 1 FROM trades WHERE parent_trade_id=? OR (root_trade_id=? AND id<>?)", (tid, tid, tid)
        ).fetchone()
        or c.execute("SELECT 1 FROM orders WHERE trade_id=?", (tid,)).fetchone()
        or c.execute("SELECT 1 FROM settlement_events WHERE trade_id=?", (tid,)).fetchone()
    ):
        return False
    try:
        expected = parse_structure_code(ex[0]["structure"], t["symbol"], ex[0]["expiry"])
        if len(expected) != len(legs) or any(
            d(a["strike"]) != d(b["strike"])
            or any(a[k] != b[k] for k in ("side", "right", "expiry", "open_action"))
            for a, b in zip(expected, legs)
        ):
            return False
    except (ValueError, TypeError, KeyError):
        return False
    if t["pool_id"]:
        try:
            pool(c, t["account_id"], t["pool_id"])
        except ValueError:
            return False
    for e in ex:
        pairs = [x for x in cash if x["execution_id"] == e["id"]]
        if sorted(x["entry_type"] for x in pairs) not in (
            ["TRADE_CASHFLOW"],
            ["FEE", "TRADE_CASHFLOW"],
        ) or sum(d(x["amount"]) for x in pairs) != d(e["net_cashflow"]):
            return False
    return True


def editable(data, allow):
    t = data["trades"][0]
    r = dict(
        entry_reason=json.loads(t["notes_json"]).get("entry_reason", ""), tags=json.loads(t["tags_json"])
    )
    if allow:
        ex = data["executions"]
        r.update(
            symbol=t["symbol"],
            pool_id=t["pool_id"],
            structure=ex[0]["structure"],
            expiry=ex[0]["expiry"],
            fills=[{k: e[k] for k in EDIT} for e in ex],
        )
    return r


def impact(data):
    return dict(
        net_cash=str(q2(sum(d(x["amount"]) for x in data["cash_ledger"] if not x["is_void"]))),
        remaining=str(sum(d(l["remaining_qty"]) for l in data["position_lots"] if l["status"] == "OPEN")),
        realized=str(q2(sum(d(x["realized_net_pnl"]) for x in data["lot_matches"]))),
        position=data["trades"][0]["status"],
    )


def replay(c, data, n):
    t = data["trades"][0]
    account = t["account_id"]
    if n["pool_id"] is not None:
        pool(c, account, n["pool_id"])
    n["symbol"] = n["symbol"].strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", n["symbol"]):
        raise ValueError("請核對標的代號")
    structure = n["structure"] = n["structure"].upper().strip()
    if len(structure) > 140 or not re.fullmatch(
        r"(?:SHORT|LONG|BUY|SELL)_[0-9]{1,7}(?:\.[0-9]{1,4})?[CP](?:_(?:SHORT|LONG|BUY|SELL)_[0-9]{1,7}(?:\.[0-9]{1,4})?[CP]){0,3}",
        structure,
    ):
        raise ValueError("請用完整結構，例如 SHORT_100P_LONG_95P")
    expiry = date.fromisoformat(n["expiry"])
    n["expiry"] = expiry.isoformat()
    legs = parse_structure_code(structure, n["symbol"], n["expiry"])
    if (
        len(legs) != len(data["contract_legs"])
        or len({(d(x["strike"]), x["right"]) for x in legs}) != len(legs)
        or any(d(x["strike"]) <= 0 for x in legs)
    ):
        raise ValueError("合約腿數須相同，履約價須正數，合約不可重複")
    if not isinstance(n["fills"], list) or len(n["fills"]) != len(data["executions"]):
        raise ValueError("不可新增或刪減成交")
    # Compare against the proposed fills together, excluding all their superseded values.
    by_trade = defaultdict(list)
    for row in c.execute(
        """SELECT l.* FROM contract_legs l JOIN trades t ON t.id=l.trade_id
             WHERE t.account_id=? AND t.symbol=? AND t.id<>? ORDER BY l.leg_index""",
        (account, n["symbol"], t["id"]),
    ).fetchall():
        by_trade[row["trade_id"]].append(dict(row))
    by_action = defaultdict(list)
    for row in c.execute(
        """SELECT * FROM executions WHERE account_id=? AND symbol=?
                 AND is_void=0 AND trade_id<>?""",
        (account, n["symbol"], t["id"]),
    ).fetchall():
        by_action[row["action"]].append(dict(row, match_legs=by_trade[row["trade_id"]]))
    with closing(sqlite3.connect(":memory:")) as mem:
        mem.row_factory = sqlite3.Row
        mem.executescript(db.SCHEMA_SQL)
        mem.execute(
            "INSERT INTO accounts (id,name,mode,created_at) VALUES (?,?,?,?)",
            (account, "Preview", t["mode"], t["created_at"]),
        )
        # No private account snapshots leave this request. Replay on an isolated scratch ledger.
        last = None
        for i, (f, old) in enumerate(zip(n["fills"], data["executions"])):
            if (
                not isinstance(f, dict)
                or set(f) != set(EDIT)
                or f["net_type"] not in ("CREDIT", "DEBIT", "EVEN")
            ):
                raise ValueError("成交欄位不符")
            qty = number(f["qty"], 0, minimum=1, maximum=100000)
            price = number(f["price"], 4)
            fees = number(f["total_fees"])
            if (f["net_type"] == "EVEN") != (price == 0):
                raise ValueError("零成交價請選零收付，其他價格請選收錢或付款")
            dt = parse_iso_to_utc(f["executed_at_utc"])
            if (last and dt < last) or ny_trade_date(format_utc(dt)) > n["expiry"] or dt > now_utc():
                raise ValueError("成交時間不可在未來、晚過到期日或打亂開平倉次序")
            last = dt
            f.update(
                price=str(q4(price)),
                total_fees=str(q2(fees)),
                qty=str(int(qty)),
                executed_at_utc=format_utc(dt),
            )
            args = dict(executed_at=format_utc(dt), total_fees=fees)
            if i == 0:
                ledger.open_trade(
                    mem,
                    account,
                    n["symbol"],
                    legs,
                    f["net_type"],
                    price,
                    qty,
                    trade_id=t["id"],
                    structure=structure,
                    intended_strategy=t["intended_strategy"],
                    **args,
                )
            else:
                ledger.close_trade(mem, t["id"], qty, price, f["net_type"], **args)
            candidates = by_action[old["action"]]
            dup = find_duplicate_or_similar_execution(
                c,
                account_id=account,
                broker="MANUAL",
                broker_execution_id=None,
                symbol=n["symbol"],
                action=old["action"],
                net_type=f["net_type"],
                price=price,
                sets=qty,
                multiplier=100,
                legs=legs,
                _inputs={"candidates": candidates},
                **args,
            )
            if dup["classification"] != "NEW":
                raise ValueError("疑似重複成交，請先對帳")
            candidates.append(dict(old, **f, symbol=n["symbol"], match_legs=legs))
        new = load(mem, account, t["id"])
    if new["trades"][0]["strategy_code"] != t["strategy_code"]:
        raise ValueError("新結構改變咗策略或涉及持股擔保，請先獨立核對")
    if len(new["lot_matches"]) != len(data["lot_matches"]) or len(new["position_lots"]) != 1:
        raise ValueError("平倉配對不符")
    for group in new.values():
        for row in group:
            if "pool_id" in row:
                row["pool_id"] = n["pool_id"]
    return new


def update(c, table, old, new):
    keys = [k for k in FIELDS[table].split() if old[k] != new[k]]
    if not keys:
        return
    sets = ", ".join(f'"{k}"=?' for k in keys)
    if c.execute(f"UPDATE {table} SET {sets} WHERE id=?", (*(new[k] for k in keys), old["id"])).rowcount != 1:
        raise ValueError("關聯紀錄已變，請重新同步")


def persist(c, data, new):
    for table in ("trades", "contract_legs", "position_lots", "executions"):
        for a, b in zip(data[table], new[table], strict=True):
            update(c, table, a, b)
    ids = {b["id"]: a["id"] for a, b in zip(data["executions"], new["executions"])}
    matches = {x["close_execution_id"]: x for x in data["lot_matches"]}
    for m in new["lot_matches"]:
        update(c, "lot_matches", matches[ids[m["close_execution_id"]]], m)
    oldcash = {(x["execution_id"], x["entry_type"]): x for x in data["cash_ledger"]}
    for x in new["cash_ledger"]:
        eid = ids[x["execution_id"]]
        old = oldcash.pop((eid, x["entry_type"]), None)
        if old:
            update(c, "cash_ledger", old, x)
        elif x["entry_type"] == "FEE":
            settled = next(
                y["settled"]
                for y in data["cash_ledger"]
                if y["execution_id"] == eid and y["entry_type"] == "TRADE_CASHFLOW"
            )
            c.execute(
                """INSERT INTO cash_ledger (id,account_id,pool_id,trade_id,execution_id,entry_type,
                      currency,amount,settled,trade_date_ny,settle_date_ny,description,created_at)
                      VALUES (?,?,?,?,?,'FEE','USD',?,?,?,?,?,?)""",
                (
                    x["id"],
                    x["account_id"],
                    x["pool_id"],
                    x["trade_id"],
                    eid,
                    x["amount"],
                    settled,
                    x["trade_date_ny"],
                    x["settle_date_ny"],
                    x["description"],
                    x["created_at"],
                ),
            )
        else:
            raise ValueError("缺少現金紀錄")
    for (eid, kind), a in oldcash.items():
        if kind != "FEE":
            raise ValueError("現金分類有差異")
        e = next(x for x in new["executions"] if ids[x["id"]] == eid)
        update(
            c,
            "cash_ledger",
            a,
            dict(
                a,
                amount="0.00",
                pool_id=e["pool_id"],
                description="更正費用至零",
                trade_date_ny=e["trade_date_ny"],
                settle_date_ny=e["settle_date_ny"],
            ),
        )
    if impact(load(c, data["trades"][0]["account_id"], data["trades"][0]["id"])) != impact(new):
        raise ValueError("更正後對帳不符，已取消")


def plan(c, data, changes):
    t = data["trades"][0]
    before = editable(data, eligible(c, data))
    if set(changes) - set(before):
        raise ValueError(LOCKED)
    n = deepcopy(dict(before, **changes))
    if not isinstance(n["entry_reason"], str) or len(n["entry_reason"]) > 500:
        raise ValueError("備註最多 500 字")
    tags = n["tags"]
    if (
        not isinstance(tags, list)
        or len(tags) > 12
        or any(not isinstance(x, str) or not 1 <= len(x.strip()) <= 40 for x in tags)
    ):
        raise ValueError("最多 12 個標籤，每個 40 字內")
    n["tags"] = list(dict.fromkeys(x.strip() for x in tags))
    notes = json.loads(t["notes_json"])
    notes["entry_reason"] = n["entry_reason"]
    financial = any(n[k] != before[k] for k in n if k not in META)
    derived = replay(c, data, n) if financial else data

    def apply():
        if financial:
            persist(c, data, derived)
        if any(before[k] != n[k] for k in META):
            if (
                c.execute(
                    "UPDATE trades SET notes_json=?, tags_json=? WHERE id=? AND account_id=?",
                    (
                        json.dumps(notes, ensure_ascii=False),
                        json.dumps(n["tags"], ensure_ascii=False),
                        t["id"],
                        t["account_id"],
                    ),
                ).rowcount
                != 1
            ):
                raise ValueError("交易已改變")

    return before, n, impact(data), impact(derived), apply
