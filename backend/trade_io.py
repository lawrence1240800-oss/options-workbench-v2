"""Manual trades only. Batch queries inside one RLS and owner-locked HTTP transaction."""
from contextlib import contextmanager
from .pg_adapter import PgUnit, CloudStorageUnavailableError

@contextmanager
def _pipeline(unit):
    import psycopg
    try:
        with unit.raw.pipeline():
            yield
    except psycopg.Error as exc:
        unit.db_error = unit.failed = True
        raise CloudStorageUnavailableError('未同步，資料庫交易已取消') from exc
    except BaseException:
        unit.failed = True
        raise

def load(unit, *, trade_id=None, account_id=None, symbol=None, idem=None, preview=False):
    """Do not cache across requests. Confirmation always reads fresh values after locking."""
    if not isinstance(unit, PgUnit):
        return None
    if not unit.owner or not unit.manual_locked:
        raise CloudStorageUnavailableError('未取得帳本鎖')
    cur = {}
    many = set()

    def read(key, query, args, multiple=False):
        cur[key] = unit.execute(query, args)
        if multiple:
            many.add(key)

    with _pipeline(unit):
        if trade_id is not None:
            t = (trade_id,)
            read('trade', 'SELECT * FROM trades WHERE id=?', t)
            read('lots', """SELECT * FROM position_lots
                WHERE trade_id=? AND status='OPEN' AND CAST(remaining_qty AS NUMERIC)>0
                ORDER BY opened_at_utc, rowid""", t, True)
            read('legs', 'SELECT * FROM contract_legs WHERE trade_id=? ORDER BY leg_index', t, True)
            read('prior', 'SELECT realized_net_pnl FROM lot_matches WHERE trade_id=?', t, True)
            read('chain', """SELECT lm.realized_net_pnl FROM lot_matches lm
                JOIN trades tr ON tr.id=lm.trade_id AND tr.owner_user_id=lm.owner_user_id
                WHERE tr.root_trade_id=(SELECT root_trade_id FROM trades WHERE id=?)""", t, True)
            if not preview:
                read('rem', """SELECT coalesce(sum(remaining_qty::numeric),0) AS rem
                    FROM position_lots WHERE trade_id=? AND status='OPEN'""", t)
                read('original', """SELECT symbol,multiplier,net_type FROM executions
                    WHERE trade_id=? AND action='OPEN' AND is_void=0 ORDER BY executed_at_utc, rowid LIMIT 1""", t)
                read('opens', """SELECT id,matched_qty,remaining_qty,unallocated_fee FROM executions
                    WHERE id IN (SELECT open_execution_id FROM position_lots
                        WHERE trade_id=? AND status='OPEN')""", t, True)
            account_sql = '(SELECT account_id FROM trades WHERE id=?)'
            key = trade_id
        else:
            key = account_id
            account_sql = '?'
            read('account', 'SELECT * FROM accounts WHERE id=?', (account_id,))
            read('pledges', """SELECT tr.id,
                    (SELECT coalesce(sum(p.remaining_qty::numeric),0) FROM position_lots p
                      WHERE p.trade_id=tr.id AND p.owner_user_id=tr.owner_user_id AND p.status='OPEN') AS q,
                    (SELECT jsonb_agg(to_jsonb(l)-'rowid'-'owner_user_id' ORDER BY l.leg_index)
                      FROM contract_legs l WHERE l.trade_id=tr.id AND l.owner_user_id=tr.owner_user_id) AS legs
                FROM trades tr WHERE tr.account_id=? AND upper(tr.symbol)=? AND tr.status IN ('OPEN','PARTIAL')""",
                (account_id, symbol.upper().strip()), True)
        if not preview:
            # The same ordering picks the original execution even after multiple fills.
            # SQL fragments here are constants. Only bound values come from a request.
            if trade_id is not None:
                symbol_sql = """(SELECT upper(btrim(symbol)) FROM executions
                      WHERE trade_id=? AND action='OPEN' AND is_void=0
                      ORDER BY executed_at_utc, rowid LIMIT 1)"""
                criteria = (key,trade_id,'CLOSE')
            else:
                symbol_sql = '?'
                criteria = (key,symbol.strip().upper(),'OPEN')
            read('candidates', f"""
                SELECT e.*, (SELECT jsonb_agg(to_jsonb(l)-'rowid'-'owner_user_id' ORDER BY l.leg_index)
                    FROM contract_legs l WHERE l.trade_id=e.trade_id AND l.owner_user_id=e.owner_user_id) AS match_legs
                FROM executions e WHERE e.account_id={account_sql} AND e.symbol={symbol_sql}
                  AND e.action=? AND e.is_void=0
                ORDER BY e.executed_at_utc DESC
                """, criteria, True)
            read('version','SELECT version FROM ledger_versions WHERE owner_user_id=? AND account_id='+account_sql,
                 (unit.owner,key))
            read('receipt','SELECT request_hash,response_json FROM idempotency_keys WHERE owner_user_id=? AND account_id='
                 +account_sql+' AND idem_key=?', (unit.owner,key,idem))
    result = {k:(c.fetchall() if k in many else c.fetchone()) for k,c in cur.items()}
    if 'lots' in result:
        result['lot_index'] = {x['id']:x for x in result['lots']}
    if 'opens' in result:
        result['open_index'] = {x['id']:x for x in result['opens']}
    if not preview:
        result['version'] = int((result['version'] or {}).get('version',0))
    return result

@contextmanager
def write(unit):
    if not isinstance(unit, PgUnit):
        yield
        return
    if not unit.owner or not unit.manual_locked or unit.manual_counts is not None:
        raise CloudStorageUnavailableError('帳本狀態不符')
    unit.manual_counts = []
    try:
        with _pipeline(unit):
            yield
        # Driver has drained every statement. The outer request still owns commit.
        if not unit.manual_counts or any(c.rowcount != 1 for c in unit.manual_counts):
            unit.db_error = unit.failed = True
            raise CloudStorageUnavailableError('未同步，帳本寫入筆數不符')
    finally:
        unit.manual_counts = None
