from __future__ import annotations

import json
import sqlite3
from decimal import Decimal

from .capital import create_capital_pool, create_old_sheet_templates
from .ledger import close_trade, create_account, open_trade, upsert_quote
from .money import format_utc, now_utc
from .strategies import DEFAULT_RULE_CARDS


def ensure_rule_cards(conn: sqlite3.Connection) -> None:
    ts = format_utc(now_utc())
    for card in DEFAULT_RULE_CARDS:
        exists = conn.execute("SELECT id FROM rule_cards WHERE id = ?", (card["id"],)).fetchone()
        if not exists:
            conn.execute(
                """
                INSERT INTO rule_cards (
                    id, lesson_code, title, version, class_defaults_json,
                    personal_overrides_json, source_ref, exception_reason, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    card["id"],
                    card["lesson_code"],
                    card["title"],
                    card["version"],
                    json.dumps(card["class_defaults"], ensure_ascii=False),
                    json.dumps(card["personal_overrides"], ensure_ascii=False),
                    card["source_ref"],
                    card["exception_reason"],
                    ts,
                ),
            )
    conn.commit()


def ensure_initial_accounts(conn: sqlite3.Connection) -> None:
    """Create strictly separated DEMO, PAPER, and LIVE accounts on first run.
    - DEMO account contains old-sheet template ($100k Lazy / $100k Advanced — editable demo values ONLY) + synthetic TEST demo data.
    - PAPER & LIVE accounts start completely clean ($0, zero prefilled trades or fake principals!).
    """
    ensure_rule_cards(conn)

    if not conn.execute("SELECT id FROM accounts WHERE id = 'ACC_DEMO'").fetchone():
        create_account(
            conn,
            account_id="ACC_DEMO",
            name="示範帳戶（DEMO｜教學與測試專用）",
            broker="DEMO",
            alias="DEMO",
            mode="DEMO",
            base_currency="USD",
            opening_cash=Decimal("10000.00"),
            opening_date="2026-01-01",
        )
        # Fixed $10k test pool for T01-T03 interactive walkthrough
        create_capital_pool(
            conn,
            pool_id="POOL_DEMO_10K",
            account_id="ACC_DEMO",
            name="示範固定池 ($10,000｜對應 T01–T03)",
            initial_capital=Decimal("10000.00"),
            pool_mode="INDEPENDENT",
            basis_mode="FIXED",
            allocation_pct=Decimal("1.0"),
            template_code="CUSTOM",
            is_demo_template=True,
        )
        # Old-sheet Lazy & Advanced templates (explicitly marked editable demo templates!)
        tpls = create_old_sheet_templates(
            conn,
            account_id="ACC_DEMO",
            lazy_capital=Decimal("100000.00"),
            advanced_capital=Decimal("100000.00"),
            basis_mode="FIXED",
            is_demo_template=True,
        )
        # Add 1 synthetic open XSP Bull Put demo position in Lazy Main pool so dashboard shows live metrics immediately
        demo_open = open_trade(
            conn,
            account_id="ACC_DEMO",
            pool_id=tpls["lazy_main"]["id"],
            symbol="XSP",
            legs=[
                {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-01-15", "right": "PUT", "strike": "580", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO", "settlement_style": "CASH_EUROPEAN"},
                {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-01-15", "right": "PUT", "strike": "575", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO", "settlement_style": "CASH_EUROPEAN"},
            ],
            net_type="CREDIT",
            price=Decimal("1.10"),
            sets=Decimal("2"),
            multiplier=Decimal("100"),
            total_fees=Decimal("2.60"),
            executed_at="2026-12-07T10:05:00-05:00",
            structure="SHORT_580P_LONG_575P",
            intended_strategy="S04",
            source="DEMO_SEED",
            notes={"entry_delta": "-0.16", "entry_dte": 39, "followed_sop": True, "entry_reason": "示範單：懶人版週一 XSP Bull Put（不代表真倉）"},
            tags=["示範", "懶人版", "L4"],
        )
        upsert_quote(
            conn,
            symbol="XSP",
            contract_key="XSP|2027-01-15|SHORT_580P_LONG_575P",
            bid=Decimal("0.65"),
            ask=Decimal("0.75"),
            mid=Decimal("0.70"),
            price_basis="MID",
            source="DEMO_MANUAL_QUOTE",
            underlying_price=Decimal("605.00"),
        )
        # Add 1 completed synthetic demo trade so Calendar & Review show real calculations immediately
        demo_done = open_trade(
            conn,
            account_id="ACC_DEMO",
            pool_id=tpls["adv_bull_put"]["id"],
            symbol="SPY",
            legs=[
                {"asset_class": "OPTION", "symbol": "SPY", "expiry": "2026-12-18", "right": "PUT", "strike": "570", "multiplier": "100", "ratio": "1", "side": "SELL", "open_action": "STO"},
                {"asset_class": "OPTION", "symbol": "SPY", "expiry": "2026-12-18", "right": "PUT", "strike": "565", "multiplier": "100", "ratio": "1", "side": "BUY", "open_action": "BTO"},
            ],
            net_type="CREDIT",
            price=Decimal("1.20"),
            sets=Decimal("1"),
            multiplier=Decimal("100"),
            total_fees=Decimal("1.30"),
            executed_at="2026-11-16T10:15:00-05:00",
            structure="SHORT_570P_LONG_565P",
            intended_strategy="S04",
            source="DEMO_SEED",
            notes={"entry_delta": "-0.20", "entry_dte": 32, "followed_sop": True, "entry_reason": "示範單：進階版回調 Bull Put"},
            tags=["示範", "進階版", "L5"],
        )
        close_trade(
            conn,
            trade_id=demo_done["trade_id"],
            close_qty=Decimal("1"),
            close_price=Decimal("0.55"),
            total_fees=Decimal("1.30"),
            executed_at="2026-12-01T11:30:00-05:00",
            source="DEMO_SEED",
        )

    if not conn.execute("SELECT id FROM accounts WHERE id = 'ACC_PAPER'").fetchone():
        create_account(
            conn,
            account_id="ACC_PAPER",
            name="模擬帳戶（PAPER｜空白可自訂）",
            broker="MANUAL",
            alias="PAPER",
            mode="PAPER",
            base_currency="USD",
            opening_cash=Decimal("0.00"),
            opening_date="2026-01-01",
        )

    if not conn.execute("SELECT id FROM accounts WHERE id = 'ACC_LIVE'").fetchone():
        create_account(
            conn,
            account_id="ACC_LIVE",
            name="真實紀錄帳戶（LIVE｜絕不自動預填）",
            broker="IBKR",
            alias="LIVE",
            mode="LIVE",
            base_currency="USD",
            opening_cash=Decimal("0.00"),
            opening_date="2026-01-01",
        )


def initialize_new_owner(unit):
    """Generate a fresh synthetic template with no inputs, then persist it in one PG call.

    The memory-only calculator receives no cookies, identity, credentials, or ledger.
    This only runs for a brand-new account under the request's owner lock.
    Any error aborts the PostgreSQL transaction. Never repair partial data here.
    """
    from .db import SCHEMA_SQL
    from .pg_adapter import PgUnit
    import re
    if not isinstance(unit,PgUnit) or not unit.owner:
        raise ValueError("unscoped initialization")
    tables=('accounts','capital_pools','trades','contract_legs','executions',
            'position_lots','lot_matches','cash_ledger','quotes','rule_cards')
    parts,params,checks=[],[],[]
    template=sqlite3.connect(':memory:')
    try:
        template.row_factory=sqlite3.Row
        template.executescript(SCHEMA_SQL)
        ensure_initial_accounts(template)
        if template.execute("SELECT count(*) FROM trades WHERE account_id<>'ACC_DEMO'").fetchone()[0]:
            raise ValueError('non-demo fixture')
        for table in tables:
            cur=template.execute('SELECT * FROM '+table+' ORDER BY rowid')
            cols=[d[0] for d in cur.description]
            if any(not re.fullmatch('[a-z_][a-z0-9_]*',k) or k in ('owner_user_id','rowid') for k in cols):
                raise ValueError('unexpected template field')
            fields=','.join('"'+k+'"' for k in cols)
            rows=cur.fetchall()
            if not rows:continue
            values=','.join(['('+','.join(['?']*len(cols))+')']*len(rows))
            parts.append(f'new_{table} AS (INSERT INTO {table} ({fields}) VALUES {values} RETURNING 1)')
            checks.append(f'(SELECT count(*) FROM new_{table})={len(rows)}')
            for r in rows:params.extend(r)
    finally:
        template.close()
    unit.dirty=True
    out=unit.execute('WITH '+','.join(parts)+' SELECT '+' AND '.join(checks)+' AS ok',params)
    if not out.fetchone()['ok']:
        unit.rollback()
        raise ValueError('incomplete initialization')
