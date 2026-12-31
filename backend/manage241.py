"""Scoped corrections. Review is read-only, apply checks the same snapshot under lock."""

import hashlib
import hmac
import json
from contextlib import contextmanager
from decimal import DecimalException
from typing import Literal
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from . import pg_adapter as pg, pools241 as pools, corrections241 as trades
from .sync_dedup import get_ledger_version, bump_ledger_version

EVENT = "WORKBENCH_EDIT_241"


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: str = Field(min_length=1, max_length=100)
    kind: Literal["pool", "trade"]
    target_id: str = Field(min_length=1, max_length=128)
    expected_version: int = Field(ge=0)
    changes: dict = Field(default_factory=dict)
    reason: str = Field(min_length=1, max_length=300)
    preview_id: str | None = Field(None, pattern="^[a-f0-9]{64}$")
    undo_version: int | None = Field(None, ge=1)


class LocalUnit:
    """Inner commits are owned by the outer transaction, as with PgUnit."""

    def __init__(self, c):
        self.c = c

    def execute(self, q, args=()):
        if q.strip() != "BEGIN IMMEDIATE":
            return self.c.execute(q, args)

    def commit(self):
        pass

    def rollback(self):
        self.c.rollback()


@contextmanager
def unit(m, account):
    m._require_account_access(account, write=True)
    owner = m._current_owner_scope()
    if m.is_private_auth_enabled():
        m._require_authenticated_session()
    with m._LEDGER_WRITE_LOCK:
        base = m._conn()
        cloud = isinstance(base, pg.PgUnit)
        try:
            if cloud:
                if not base.owner or base.owner != owner or not base.manual_locked:
                    raise HTTPException(403, "未能鎖定私人帳本")
                c = base
            else:
                auth = m.init_auth_db()
                try:
                    path = auth.execute("PRAGMA database_list").fetchone()[2]
                finally:
                    auth.close()
                if not path:
                    raise ValueError("帳本未就緒")
                base.execute("ATTACH DATABASE ? AS history241", (path,))
                base.execute("BEGIN IMMEDIATE")
                c = LocalUnit(base)
            if not c.execute("SELECT 1 FROM accounts WHERE id=?", (account,)).fetchone():
                raise HTTPException(404, "找不到戶口")
            yield c, owner
            if not cloud:
                base.commit()
        except Exception as exc:
            base.rollback()
            if isinstance(exc, ValueError):
                raise HTTPException(400, str(exc)[:220]) from exc
            if isinstance(exc, (KeyError, TypeError, DecimalException, AttributeError, OverflowError)):
                raise HTTPException(400, "資料格式不符，請重新核對") from exc
            raise
        finally:
            base.close()


def events(c, owner, account, version=None):
    q = """SELECT version,summary_json,created_at FROM ledger_events
       WHERE owner_user_id=? AND account_id=? AND event_type=?"""
    vals = [owner, account, EVENT]
    if version is not None:
        q += " AND version=?"
        vals.append(version)
    return [
        dict(json.loads(r["summary_json"]), version=r["version"], time=r["created_at"])
        for r in c.execute(q + " ORDER BY version DESC LIMIT 50", vals).fetchall()
    ]


def diff(before, after):
    return {k: v for k, v in after.items() if v != before.get(k)}


def handle(c, owner, r):
    acc, tid = r.account_id, r.target_id
    v = get_ledger_version(c, owner, acc)["version"]
    if v != r.expected_version:
        raise HTTPException(409, "帳本已有更新，請重新開啟再核對")
    if not r.reason.strip():
        raise ValueError("請填寫修改原因")
    changes = r.changes
    if r.undo_version is not None:
        history = events(c, owner, acc, r.undo_version)
        if changes or not history or history[0]["target_id"] != tid or history[0]["kind"] != r.kind:
            raise ValueError("無法還原呢個版本")
        h = history[0]
        changes = diff(h["after"], h["before"])
    if r.kind == "pool":
        row = pools.pool(c, acc, tid, False)
        label = row["name"]
        plan = pools.plan(c, row, changes)
    else:
        data = trades.load(c, acc, tid)
        label = data["trades"][0]["symbol"]
        plan = trades.plan(c, data, changes)
    before, after, old_metrics, new_metrics, apply = plan
    if r.undo_version is not None and before != h["after"]:
        raise HTTPException(409, "呢筆紀錄之後改動過，請由最新一次開始還原")
    if before == after:
        raise ValueError("資料未有改動")
    audit = dict(
        account_id=acc,
        kind=r.kind,
        target_id=tid,
        label=label,
        before=before,
        after=after,
        old_metrics=old_metrics,
        new_metrics=new_metrics,
        reason=r.reason.strip(),
        undo_version=r.undo_version,
        base_version=v,
    )
    # Preview IDs detect stale reviews. Session, origin, CSRF, owner and row checks
    # are mandatory on both requests, regardless of the submitted digest.
    review = hashlib.sha256(
        json.dumps([owner, audit], ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    if r.preview_id is None:
        return dict(preview_id=review, **audit)
    if not hmac.compare_digest(review, r.preview_id):
        raise HTTPException(409, "預覽已變，請重新核對")
    apply()
    ver = bump_ledger_version(
        c, owner, acc, EVENT, trade_id=tid if r.kind == "trade" else None, summary=audit
    )
    return {"saved": True, "ledger_version": ver["version"]}


def install(app):
    from . import main as m

    @app.get("/api/manage241/detail")
    def detail(account_id: str, kind: Literal["pool", "trade"], target_id: str):
        with unit(m, account_id) as (c, owner):
            v = get_ledger_version(c, owner, account_id)["version"]
            if kind == "trade":
                data = trades.load(c, account_id, target_id)
                allowed = trades.eligible(c, data)
                return dict(
                    version=v,
                    values=trades.editable(data, allowed),
                    lock=None if allowed else trades.LOCKED,
                    label=data["trades"][0]["symbol"],
                )
            p = pools.pool(c, account_id, target_id, False)
            used, busy = pools.refs(c, target_id)
            return dict(
                version=v,
                values=pools.editable(p),
                parent=p["parent_pool_id"],
                used=used,
                busy=busy,
                label=p["name"],
            )

    @app.get("/api/manage241/history")
    def history(account_id: str):
        with unit(m, account_id) as (c, owner):
            hidden = [
                dict(id=p["id"], name=p["name"], state=pools.state(p))
                for p in c.execute("SELECT * FROM capital_pools WHERE account_id=?", (account_id,)).fetchall()
                if not pools.active(p)
            ]
            return dict(
                events=events(c, owner, account_id),
                hidden=hidden,
                version=get_ledger_version(c, owner, account_id)["version"],
            )

    @app.post("/api/manage241/change")
    def change(req: Change):
        with unit(m, req.account_id) as (c, owner):
            return handle(c, owner, req)
