"""Append-only migration of matching account scopes. Keep source IDs and references intact."""
from decimal import Decimal
from .db import SCHEMA_SQL
from .importer import EXPORT_TABLES
from .pg_adapter import PgUnit
from .money import d,q2
import re

def _columns(table):
    # Identifiers are derived solely from the shipped schema, never from uploaded keys.
    body=SCHEMA_SQL.split('CREATE TABLE IF NOT EXISTS '+table+' (',1)[1].split('\n);',1)[0]
    return re.findall(r'^    (\w+) (?:TEXT|INTEGER)\b',body,re.M)

def _group(rows,key):
    result={}
    for r in rows:
        if not isinstance(r,dict) or not r.get(key) or r[key] in result:raise ValueError('資料不完整或有重複編號')
        result[r[key]]=r
    return result

def merge_history(conn,snapshot,preview,target=None):
    tables=snapshot['tables']
    if any(not isinstance(tables.get(name),list) for name in EXPORT_TABLES):raise ValueError('需要完整的版本化備份')
    src={k:_group(tables[k],'id') for k in EXPORT_TABLES}
    accounts={r['id']:r for r in conn.execute('SELECT * FROM accounts').fetchall()}
    allowed={k for k,v in src['accounts'].items() if k!='ACC_DEMO' and v['mode']!='DEMO' and (not target or k==target)}
    if target and target not in allowed:raise ValueError('無同名來源帳本，禁止跨帳本匯入')
    for k in allowed:
        if k not in accounts or any(accounts[k][field]!=src['accounts'][k][field] for field in ('mode','base_currency','opening_cash')):
            raise ValueError('戶口、幣別或期初結餘不一致，請先對帳')
    if preview['counts']['CONFLICT'] or preview['counts']['MISSING']:raise ValueError('缺少成交或存在衝突')
    trades={k for k,v in src['trades'].items() if v['account_id'] in allowed}
    if any(t.get('account_id') not in src['accounts'] for t in src['trades'].values()):raise ValueError('缺少來源帳戶')
    for tid in trades:
        tr=src['trades'][tid]
        if tr['mode']!=accounts[tr['account_id']]['mode']:raise ValueError('戶口類別不一致')
        for key in ('root_trade_id','parent_trade_id'):
            if tr[key] and (tr[key] not in trades or src['trades'][tr[key]]['account_id']!=tr['account_id']):
                raise ValueError('Roll 鏈不完整')
    # Different ids with matching economics must be reconciled; do not append dependent cash or lots.
    skipped={x['legacy_trade_id'] for x in preview['rows'] if x['status']=='SUSPECT_DUPLICATE' or (x.get('matched_trade_id') and x['matched_trade_id']!=x['legacy_trade_id'])}
    if skipped and skipped!=trades:raise ValueError('部份成交編號不一致，請先核對來源，未寫入')
    if skipped:return dict(merged_count=0,skipped_count=len(skipped),trade_id_mapping={},changed_accounts=[],demo_only_warning=preview['demo_only_warning'])
    # Private trade histories, pool definitions and linked entries only. Do not load preferences or global quotes.
    add={}
    changed=set()
    inserted=0
    sqlite=not isinstance(conn,PgUnit)
    if sqlite:conn.execute('SAVEPOINT import_history')
    try:
        for table in EXPORT_TABLES:
            if table in ('accounts','quotes','rule_cards'):continue
            cols=_columns(table)
            assert 'id' in cols
            rows=list(src[table].values())
            if table=='capital_pools':rows.sort(key=lambda x:bool(x.get('parent_pool_id')))
            for row in rows:
                tid=row.get('trade_id')
                if table in ('contract_legs','reviews'):
                    if tid not in trades:continue
                    account=src['trades'][tid]['account_id']
                else:account=row['account_id']
                if account not in allowed:continue
                if tid and (tid not in trades or src['trades'][tid]['account_id']!=account):raise ValueError('成交戶口不一致')
                if set(row)!=set(cols):raise ValueError('備份欄位不符 '+table)
                existing=conn.execute('SELECT * FROM '+table+' WHERE id=?',(row['id'],)).fetchone()
                if existing:
                    if dict(existing)!=row:raise ValueError('同一編號有兩個版本，已停止整批合併')
                    continue
                if table=='trades':
                    if not any(item['legacy_trade_id']==row['id'] and item['status']=='NEW' for item in preview['rows']):
                        raise ValueError('無對應成交預覽')
                    # Two source ids in one file may refer to the same fill.
                    from .sync_dedup import compute_execution_fingerprint
                    ex=next(e for e in src['executions'].values() if e['trade_id']==row['id'] and e['action']=='OPEN' and not e['is_void'])
                    legs=[l for l in src['contract_legs'].values() if l['trade_id']==row['id']]
                    signature=(account,compute_execution_fingerprint(symbol=row['symbol'],action='OPEN',net_type=ex['net_type'],
                        price=ex['price'],sets=ex['qty'],multiplier=ex['multiplier'],total_fees=ex['total_fees'],
                        executed_at=ex['executed_at_utc'],legs=legs))
                    if signature in add:raise ValueError('同檔內疑似重複成交')
                    add[signature]=row['id']
                names=','.join('"'+col+'"' for col in cols)
                fields=','.join('?' for _ in cols)
                conn.execute(f'INSERT INTO {table} ({names}) VALUES ({fields})',[row[key] for key in cols])
                inserted+=1
                changed.add(account)
        for tid in trades:
            ex=[e for e in src['executions'].values() if e['trade_id']==tid and not e['is_void']]
            if any(e['action'] not in ('OPEN','CLOSE') for e in ex):raise ValueError('特殊結算需個別對帳')
            expected=sum((d(e['qty'])*(1 if e['action']=='OPEN' else -1) for e in ex),Decimal(0))
            lots=conn.execute("SELECT remaining_qty FROM position_lots WHERE trade_id=? AND status='OPEN'",(tid,)).fetchall()
            if expected<0 or expected!=sum(d(l['remaining_qty']) for l in lots):raise ValueError('餘量不一致')
            cash=conn.execute("SELECT amount FROM cash_ledger WHERE trade_id=? AND is_void=0",(tid,)).fetchall()
            if sum(d(r['amount']) for r in cash)!=sum(d(e['net_cashflow']) for e in ex):raise ValueError('交易現金流不一致')
            matches=conn.execute("SELECT matched_qty,allocated_open_fee,close_fee,realized_net_pnl,realized_gross_pnl FROM lot_matches WHERE trade_id=?",(tid,)).fetchall()
            if sum(d(m['matched_qty']) for m in matches)!=sum(d(e['qty']) for e in ex if e['action']=='CLOSE'):raise ValueError('平倉配對不一致')
            if any(q2(d(m['realized_gross_pnl'])-d(m['allocated_open_fee'])-d(m['close_fee']))!=d(m['realized_net_pnl']) for m in matches):raise ValueError('費用分攤不一致')
        if sqlite:conn.execute('RELEASE import_history')
    except Exception:
        if sqlite:
            conn.execute('ROLLBACK TO import_history')
            conn.execute('RELEASE import_history')
        else:conn.rollback()
        raise
    return dict(merged_count=len(add),skipped_count=len(trades)-len(add),trade_id_mapping={tid:tid for tid in add.values()},
                changed_accounts=sorted(changed),inserted_rows=inserted,demo_only_warning=preview['demo_only_warning'])
