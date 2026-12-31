"""Pool lifecycle without new grants or tables. The suffix survives encrypted exports.
Archived items keep their template prefix and historical references. Removed items
remain as recoverable tombstones. Never physically delete a financial row.
"""

import re
import unicodedata
from decimal import Decimal
from .money import d, q2

SUFFIX = {"ARCHIVED": "::WB241-A", "REMOVED": "::WB241-R"}
FIELDS = (
    "name",
    "initial_capital",
    "cash_buffer",
    "allocation_pct",
    "basis_mode",
    "weekly_limit_pct",
    "max_single_trade_amount",
    "max_single_trade_pct",
)


def number(v, places=2, *, minimum=Decimal(0), maximum=Decimal("999999999999.99")):
    s = str(v).strip()
    if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,12})?", s):
        raise ValueError("請填有效非負數字，唔好加貨幣符號或逗號")
    n = Decimal(s)
    if not minimum <= n <= maximum or n != n.quantize(Decimal(1).scaleb(-places)):
        raise ValueError(f"數值超出範圍或多過 {places} 位小數")
    return n


def state(row):
    return next((s for s, suffix in SUFFIX.items() if row["template_code"].endswith(suffix)), "ACTIVE")


def active(row):
    return state(row) == "ACTIVE"


def pool(c, account, pid, require_active=True):
    p = c.execute("SELECT * FROM capital_pools WHERE account_id=? AND id=?", (account, pid)).fetchone()
    if not p or (require_active and not active(p)):
        raise ValueError("資金池不存在、已封存或屬於其他戶口，請重新選擇")
    return dict(p)


def check_name(c, account, name, exclude=None):
    if (
        not isinstance(name, str)
        or not 1 <= len(name.strip()) <= 80
        or any(unicodedata.category(x).startswith("C") for x in name)
    ):
        raise ValueError("資金池名稱須為 1 至 80 個可見字元")

    def key(n):
        return " ".join(unicodedata.normalize("NFKC", n).casefold().split())

    for r in c.execute(
        "SELECT id,name,template_code FROM capital_pools WHERE account_id=?", (account,)
    ).fetchall():
        if r["id"] != exclude and state(r) != "REMOVED" and key(r["name"]) == key(name):
            raise ValueError("同一戶口已有同名資金池，請編輯原有資金池或恢復封存")
    return name.strip()


def limits(amount, pct, week):
    if amount is not None:
        number(amount, minimum=Decimal("0.01"))
    for v in (pct, week):
        if v is not None:
            number(v, 6, minimum=Decimal("0.000001"), maximum=Decimal(1))


def check_allocation(c, p, alloc):
    if p["parent_pool_id"]:
        pool(c, p["account_id"], p["parent_pool_id"])
        rows = c.execute(
            "SELECT * FROM capital_pools WHERE parent_pool_id=? AND id<>?", (p["parent_pool_id"], p["id"])
        ).fetchall()
    elif p["pool_mode"] == "SHARED":
        rows = c.execute(
            "SELECT * FROM capital_pools WHERE account_id=? AND pool_mode='SHARED' AND parent_pool_id IS NULL AND id<>?",
            (p["account_id"], p["id"]),
        ).fetchall()
    else:
        return
    if alloc + sum(d(r["allocation_pct"]) for r in rows if active(r)) > 1:
        raise ValueError("共用資金池累計分配不可超過 100%")


def settings(c, p, changes):
    if set(changes) - set(FIELDS):
        raise ValueError("無法更改戶口或資金池類型")
    n = dict(p, **changes)
    n["name"] = check_name(c, p["account_id"], n["name"], p["id"])
    if n["basis_mode"] not in ("FIXED", "REALIZED", "DYNAMIC"):
        raise ValueError("配置基數錯誤")
    for k in ("initial_capital", "cash_buffer"):
        n[k] = str(q2(number(n[k])))
        if p["parent_pool_id"] and d(p[k]) != d(n[k]):
            raise ValueError("共用子池本金及緩衝須到母池修改")
    if d(n["cash_buffer"]) > d(n["initial_capital"]):
        raise ValueError("現金緩衝不可超過本金")
    alloc = number(n["allocation_pct"], 6, minimum=Decimal("0.000001"), maximum=Decimal(1))
    check_allocation(c, p, alloc)
    n["allocation_pct"] = str(alloc)
    limits(n["max_single_trade_amount"], n["max_single_trade_pct"], n["weekly_limit_pct"])
    for k in ("weekly_limit_pct", "max_single_trade_amount", "max_single_trade_pct"):
        if n[k] is not None:
            n[k] = str(q2(n[k])) if k.endswith("amount") else str(d(n[k]))
    return n


def refs(c, pid):
    # All direct FK references, including void records. Historical pools can only be archived.
    tables = ("orders", "trades", "position_lots", "executions", "cash_ledger")
    used = any(c.execute(f"SELECT 1 FROM {t} WHERE pool_id=? LIMIT 1", (pid,)).fetchone() for t in tables)
    busy = c.execute(
        """SELECT 1 FROM trades WHERE pool_id=? AND status IN ('OPEN','PARTIAL')
        UNION ALL SELECT 1 FROM orders WHERE pool_id=? AND status IN ('PREVIEW','WORKING','PARTIAL_FILLED')
        UNION ALL SELECT 1 FROM position_lots WHERE pool_id=? AND status='OPEN' LIMIT 1""",
        (pid,) * 3,
    ).fetchone()
    children = c.execute("SELECT * FROM capital_pools WHERE parent_pool_id=?", (pid,)).fetchall()
    return bool(used or children), bool(busy or any(active(r) for r in children))


def cap(p, amount):
    options = []
    if p["max_single_trade_amount"] is not None:
        options.append(d(p["max_single_trade_amount"]))
    if p["max_single_trade_pct"] is not None:
        options.append(q2(amount * d(p["max_single_trade_pct"])))
    return str(q2(min(options))) if options else None


def editable(p):
    return {**{k: p[k] for k in FIELDS}, "state": state(p)}


def plan(c, p, changes):
    from .capital import get_pool_status

    before = editable(p)
    goal = changes.get("state", before["state"])
    if goal == before["state"] == "ACTIVE":
        n = settings(c, p, {k: v for k, v in changes.items() if k != "state"})
    elif set(changes) == {"state"} and goal == "ACTIVE" and not active(p):
        n = settings(c, p, {})
        n["template_code"] = n["template_code"][: -len(SUFFIX[state(p)])]
    elif set(changes) == {"state"} and goal in SUFFIX and active(p):
        used, busy = refs(c, p["id"])
        if busy:
            raise ValueError("有未平倉、待處理訂單或啟用中嘅子池，暫時不可移除或封存")
        if used and goal == "REMOVED":
            raise ValueError("資金池有歷史紀錄，只可以封存")
        n = dict(p, template_code=p["template_code"] + SUFFIX[goal])
    else:
        raise ValueError("狀態已改變，請重新載入")
    if active(n) and n["parent_pool_id"]:
        pool(c, p["account_id"], n["parent_pool_id"])

    def impact(original, proposed):
        stat = get_pool_status(c, original["id"])
        gross = d(stat["gross_basis"]) + d(proposed["initial_capital"]) - d(original["initial_capital"])
        buf = d(stat["cash_buffer"]) if proposed["parent_pool_id"] else d(proposed["cash_buffer"])
        if proposed["basis_mode"] != original["basis_mode"]:
            gross = (
                d(
                    get_pool_status(c, original["id"], basis_mode_override=proposed["basis_mode"])[
                        "gross_basis"
                    ]
                )
                + d(proposed["initial_capital"])
                - d(original["initial_capital"])
            )
        a = (
            q2(max(Decimal(0), gross - buf) * d(proposed["allocation_pct"]))
            if active(proposed)
            else Decimal(0)
        )
        balance = q2(a - d(stat["total_used"]))
        if active(proposed) and balance < min(Decimal(0), d(stat["pool_balance"])):
            raise ValueError("新設定不足以支付已用預留，請先核對持倉")
        return {
            "allocated": str(a),
            "available": str(balance),
            "loss_cap": cap(proposed, a) if active(proposed) else None,
        }

    impact_before, impact_after = impact(p, p), impact(p, n)
    if n["initial_capital"] != p["initial_capital"] or n["cash_buffer"] != p["cash_buffer"]:
        for child in c.execute("SELECT * FROM capital_pools WHERE parent_pool_id=?", (p["id"],)).fetchall():
            if not active(child):
                continue
            s = get_pool_status(c, child["id"])
            new_basis = (
                d(s["gross_basis"]) + d(n["initial_capital"]) - d(p["initial_capital"]) - d(n["cash_buffer"])
            )
            a = q2(max(Decimal(0), new_basis) * d(child["allocation_pct"]))
            if a < min(d(s["total_used"]), d(s["allocated_amount"])):
                raise ValueError("母池新設定不足以支付子池預留")
            impact_before["子池 " + child["name"]] = s["allocated_amount"]
            impact_after["子池 " + child["name"]] = str(a)

    def apply():
        keys = FIELDS + ("template_code",)
        sql = "UPDATE capital_pools SET " + ",".join(k + "=?" for k in keys) + " WHERE id=? AND account_id=?"
        if c.execute(sql, (*(n[k] for k in keys), p["id"], p["account_id"])).rowcount != 1:
            raise ValueError("資金池已改變")

    return before, editable(n), impact_before, impact_after, apply
