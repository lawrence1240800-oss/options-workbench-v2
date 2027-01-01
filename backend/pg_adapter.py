"""Private schema, server-set scopes and a single commit boundary per HTTP request."""
import contextvars
import os
import re
from contextlib import contextmanager
from pathlib import Path

MIGRATION_PATH = Path(__file__).resolve().parents[1] / 'migrations/001_v2_4_0_postgres_rls.sql'
ACTIVE = contextvars.ContextVar('wb_unit_of_work', default=None)

class CloudStorageUnavailableError(RuntimeError):
    pass

def is_postgres_backend_enabled():
    return os.getenv('WORKBENCH_STORAGE_BACKEND','').strip().lower() == 'postgres'

def is_production():
    return os.getenv('RENDER','').lower() in ('true','1') or any(
        os.getenv(k,'').lower() in ('prod','production','staging') for k in ('WORKBENCH_ENV','ENVIRONMENT','APP_ENV'))

def check_config():
    method = os.getenv('WORKBENCH_AUTH_METHOD', 'otp')
    if method != 'otp' and not (
        method == 'magic_link' and not is_production()
        and os.getenv('WORKBENCH_ENV') == 'isolated_test'
        and is_postgres_backend_enabled()
        and os.getenv('WORKBENCH_AUTH_PROVIDER') == 'supabase'
        and os.getenv('SUPABASE_ANON_KEY','').startswith('sb_publishable_')
    ):
        raise CloudStorageUnavailableError('電郵連結只限隔離測試')
    private=os.getenv('WORKBENCH_PRIVATE_AUTH','').lower() in ('true','1','yes')
    isolated=os.getenv('WORKBENCH_STORAGE_BACKEND')=='sqlite_isolated' and os.getenv('WORKBENCH_AUTH_PROVIDER')=='local_test'
    if not (is_production() or is_postgres_backend_enabled() or os.getenv('WORKBENCH_AUTH_PROVIDER')=='supabase' or (private and not isolated)):
        return
    env=os.environ
    local=(env.get('WORKBENCH_ENV')=='isolated_test' and not is_production()
           and env.get('WORKBENCH_AUTH_PROVIDER')=='local_test')
    valid=(is_postgres_backend_enabled() and env.get('WORKBENCH_PRIVATE_AUTH','').lower() in ('1','true','yes')
           and env.get('WORKBENCH_OWNER_EMAIL') and len(env.get('WORKBENCH_SESSION_SECRET',''))>=32
           and env.get('DATABASE_URL','').strip()
           and (local or (env.get('WORKBENCH_AUTH_PROVIDER')=='supabase'
                 and re.fullmatch(r'https://[a-z0-9-]+\.supabase\.co/?',env.get('SUPABASE_URL',''))
                 and env.get('SUPABASE_ANON_KEY','').strip() and not env.get('WORKBENCH_TEST_OTP_SINK')
                 and not env.get('WORKBENCH_FIXED_OTP'))))
    if not valid:
        raise CloudStorageUnavailableError('未同步，私人模式設定未完成')
    try:
        from psycopg.conninfo import conninfo_to_dict
        opts=conninfo_to_dict(env['DATABASE_URL'])
        if local:
            if opts.get('host')!='127.0.0.1' or opts.get('hostaddr','127.0.0.1')!='127.0.0.1' or 'service' in opts:
                raise ValueError
        elif opts.get('sslmode')!='verify-full':
            raise ValueError
    except Exception as exc:
        raise CloudStorageUnavailableError('未同步，請核對連線或驅動設定') from exc

def get_migration_sql():
    return MIGRATION_PATH.read_text(encoding='utf8')

class PgUnit:
    """Qmark compatibility for constant queries in this app, never an SQL parser for client input."""
    def __init__(self, raw):
        self.raw=raw
        self.failed=False
        self.db_error=False
        self.dirty=False
        self.owner=None
        self.seeded=False
        self.manual_locked=False
        self.manual_counts=None
        self.changed=set()
        self.events=set()
    def session_row(self,digest,lock):
        # A single simple-protocol round trip with separate READ COMMITTED snapshots.
        # Every statement is constant except a driver-quoted, locally computed digest.
        # Only a token lookup under RLS can select the scope. Check again AFTER locking.
        from psycopg import sql
        if self.owner or not re.fullmatch('[0-9a-f]{64}', digest):
            raise CloudStorageUnavailableError('身份核對失敗')
        # Readers can share the lock. Writers and logout still take the exclusive
        # version with the very same key. Re-read the session after any wait.
        if lock=='shared':
            lock_clause=sql.SQL(", pg_advisory_xact_lock_shared(hashtextextended('owner:'||user_id,0))")
        else:
            lock_clause=sql.SQL(", pg_advisory_xact_lock(hashtextextended('owner:'||user_id,0))" if lock else "")
        query=sql.SQL("""
          SELECT set_config('app.session_digest',{d},true);
          SELECT set_config('app.current_user_id',user_id,true) {lock}
            FROM user_sessions WHERE token_hash={d};
          SELECT set_config('app.session_digest','',true);
          SELECT s.*,u.email,u.role,u.is_invited,p.last_account_id,
                 EXISTS (SELECT 1 FROM accounts WHERE id='ACC_DEMO' AND owner_user_id=s.user_id) AS has_demo
            FROM user_sessions s JOIN app_users u ON u.id=s.user_id
            LEFT JOIN user_preferences p ON p.user_id=s.user_id
           WHERE s.token_hash={d} AND s.user_id=nullif(current_setting('app.current_user_id',true),'')
        """).format(d=sql.Literal(digest),lock=lock_clause)
        try:
            cur=self.raw.execute(query,prepare=False)
            while cur.nextset():pass
            result=cur.fetchone()
        except Exception as exc:
            self.failed=self.db_error=True
            raise CloudStorageUnavailableError('身份核對失敗') from exc
        self.owner=result['user_id'] if result else None
        self.manual_locked=bool(result and lock is True)
        if result and result.pop('has_demo') and self.manual_locked:
            self.seeded=True
        return result

    def scope(self, key, value):
        assert key in ('current_user_id','login_email','session_digest','origin_digest','pair_digest')
        self.raw.execute('SELECT set_config(%s,%s,true)',('app.'+key,value or ''))
        if key=='current_user_id': self.owner=value
    def lock(self, key):
        self.raw.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',(key,))
    def commit(self):
        # The request also owns the receipt, version and idempotency key.
        pass
    def close(self):
        pass
    def rollback(self):
        self.failed=True
    def execute(self, query, values=()):
        q=query.strip().rstrip(';')
        if q=='BEGIN IMMEDIATE':
            return None # the middleware has already acquired the owner lock
        if q.startswith('INSERT OR IGNORE INTO user_preferences'):
            q=q.replace('INSERT OR IGNORE','INSERT')+' ON CONFLICT (user_id) DO NOTHING'
        if q.startswith('INSERT OR REPLACE INTO idempotency_keys'):
            q=q.replace('INSERT OR REPLACE','INSERT')
        q=q.replace('ON CONFLICT(contract_key)','ON CONFLICT(owner_user_id,contract_key)')
        q=re.sub(r'(?<!")\bright\b(?!")','"right"',q)
        q=q.replace(' AS REAL)', ' AS NUMERIC)')
        q=q.replace('%','%%').replace('?', '%s')
        if q.startswith('INSERT INTO ledger_events'):
            q+=' RETURNING id'
        cmd=re.match(r'(?:UPDATE|INSERT INTO|DELETE FROM)\s+(\w+)',q)
        if cmd and cmd[1] not in ('app_users','user_sessions','user_preferences','otp_rate_limits','otp_challenges','assisted_entry_requests'):
            self.dirty=True
            if cmd[1]=='ledger_events': self.events.add(values[1])
        try:
            cur=self.raw.execute(q,tuple(values))
            if cmd and self.manual_counts is not None:
                self.manual_counts.append(cur)
        except Exception as exc:
            self.failed=True
            self.db_error=True
            raise CloudStorageUnavailableError('未同步，資料庫交易失敗') from exc
        if q.endswith('RETURNING id'):
            from types import SimpleNamespace
            return SimpleNamespace(lastrowid=cur.fetchone()['id'])
        return cur

def _public_row(cursor):
    # Do not include RLS metadata or server-side ordering keys in exported snapshots.
    keys=[c.name for c in cursor.description or ()]
    return lambda values:{k:v for k,v in zip(keys,values) if k not in ('owner_user_id','rowid')}

def _begin_standard_rls_tx(raw):
    """Enforce schema isolation, forced RLS, timeouts, and clean GUC scope on standard PostgreSQL connections."""
    schema = (os.getenv('WORKBENCH_PG_SCHEMA', 'wb') or 'wb').strip()
    if not re.fullmatch(r'[a-z][a-z0-9_]{0,62}', schema):
        raise CloudStorageUnavailableError('資料庫 schema 設定無效')
    # schema is strictly matched to ^[a-z][a-z0-9_]{0,62}$ above (constant safe identifier).
    guard_sql = (
        f"SET LOCAL search_path = pg_catalog, {schema}, pg_temp;"
        "SET LOCAL row_security = on;"
        "SET LOCAL lock_timeout = '15s';"
        "SET LOCAL statement_timeout = '20s';"
        "SELECT set_config('app.current_user_id','',true),"
        " set_config('app.login_email','',true),"
        " set_config('app.session_digest','',true),"
        " set_config('app.pair_digest','',true),"
        " set_config('app.origin_digest','',true);"
        "SELECT current_setting('row_security') = 'on'"
        " AND NOT (r.rolsuper OR r.rolbypassrls) AS ok"
        " FROM pg_roles r WHERE r.rolname = current_user"
    )
    cur = raw.execute(guard_sql, prepare=False)
    while cur.nextset():
        pass
    row = cur.fetchone()
    if row not in ({'ok': True}, (True,)):
        raise CloudStorageUnavailableError('資料庫角色不符合強制 RLS 安全要求')


@contextmanager
def transaction():
    check_config()
    try:
        import psycopg
        raw=psycopg.connect(os.environ['DATABASE_URL'],connect_timeout=3,prepare_threshold=None,
                            row_factory=_public_row,autocommit=False)
    except Exception as exc:
        raise CloudStorageUnavailableError('資料庫連線失敗') from exc
    unit=PgUnit(raw)
    token=ACTIVE.set(unit)
    try:
        if hasattr(raw, 'begin_15e'):
            # Preserve strict 15E/16C QA harness boundary when running under qa/restricted.py.
            raw.begin_15e()
        else:
            _begin_standard_rls_tx(raw)
        yield unit
        if unit.failed:raw.rollback()
        else:raw.commit()
    except CloudStorageUnavailableError:
        raw.rollback()
        raise
    except psycopg.Error as exc:
        raise CloudStorageUnavailableError('資料庫交易未確認') from exc
    finally:
        ACTIVE.reset(token)
        raw.close()

def current():
    u=ACTIVE.get()
    if not u:raise CloudStorageUnavailableError('缺少受控資料庫交易')
    return u

def check_postgres_health():
    check_config()
    if not is_postgres_backend_enabled():return {'backend':'sqlite_local','status':'local_mode'}
    if ACTIVE.get() is None:
        with transaction():pass
    return {'backend':'postgres','postgres_configured':True,'status':'connected'}

@contextmanager
def postgres_rls_transaction(owner_user_id):
    if not owner_user_id: raise ValueError('missing owner')
    with transaction() as unit:
        unit.scope('current_user_id',owner_user_id)
        yield unit.raw


def dashboard_snapshot(unit, account_id):
    """One PG statement per dashboard. Only data for this request's owner + account.
    No cross-request reuse. Bookkeeping stays in the same Decimal calculation functions.
    """
    if not unit.owner:raise CloudStorageUnavailableError('缺少帳戶範圍')
    # Scope every relation explicitly as well as relying on forced RLS. Preserve
    # stable pool/lot ordering. Never export RLS columns or ordering sequences.
    snapshot=unit.execute("""
      WITH acc AS (SELECT * FROM accounts WHERE owner_user_id=? AND id=?),
        positions AS (SELECT t.* FROM trades t JOIN acc a
          ON (t.owner_user_id,t.account_id)=(a.owner_user_id,a.id)),
        lots AS (SELECT l.*,q.mark_price,q.is_stale,q.quoted_at_utc,q.price_basis,q.source
          FROM position_lots l JOIN acc a ON (l.owner_user_id,l.account_id)=(a.owner_user_id,a.id)
          LEFT JOIN quotes q ON (q.owner_user_id,q.contract_key)=(l.owner_user_id,l.contract_key))
      SELECT to_jsonb(a)-'owner_user_id'-'rowid' AS acc,
        COALESCE(v.version,0) AS version,v.updated_at,
        (SELECT jsonb_agg(to_jsonb(p)-'owner_user_id'-'rowid' ORDER BY p.created_at,p.rowid)
          FROM capital_pools p WHERE (p.owner_user_id,p.account_id)=(a.owner_user_id,a.id)) AS pools,
        (SELECT jsonb_agg(to_jsonb(c)-'owner_user_id'-'rowid' ORDER BY c.rowid)
          FROM cash_ledger c WHERE (c.owner_user_id,c.account_id)=(a.owner_user_id,a.id) AND c.is_void=0) AS cash,
        (SELECT jsonb_agg(to_jsonb(o)-'owner_user_id'-'rowid' ORDER BY o.rowid)
          FROM orders o WHERE (o.owner_user_id,o.account_id)=(a.owner_user_id,a.id)
            AND o.status IN ('WORKING','PARTIAL_FILLED')) AS orders,
        (SELECT jsonb_agg(to_jsonb(l)-'owner_user_id'-'rowid' ORDER BY l.rowid)
          FROM lots l WHERE l.status='OPEN' AND CAST(l.remaining_qty AS NUMERIC)>0) AS marked,
        (SELECT jsonb_agg(to_jsonb(z)-'owner_user_id'-'rowid' ORDER BY
            CASE WHEN z.status IN ('OPEN','PARTIAL') THEN 0 ELSE 1 END,z.opened_at_utc DESC,z.rowid)
         FROM (SELECT t.*,
            (SELECT jsonb_agg(to_jsonb(l)-'owner_user_id'-'rowid' ORDER BY l.leg_index)
             FROM contract_legs l WHERE (l.owner_user_id,l.trade_id)=(t.owner_user_id,t.id)) AS qa_legs,
            (SELECT jsonb_agg(to_jsonb(l)-'owner_user_id'-'rowid' ORDER BY l.rowid)
             FROM lots l WHERE (l.owner_user_id,l.trade_id)=(t.owner_user_id,t.id)) AS qa_lots,
            (SELECT jsonb_agg(jsonb_build_object('net_type',e.net_type,'price',e.price,
                'net_cash_includes_fees',e.net_cash_includes_fees)
                ORDER BY e.executed_at_utc,e.rowid)
             FROM executions e WHERE (e.owner_user_id,e.trade_id)=(t.owner_user_id,t.id)
               AND e.account_id=t.account_id AND e.is_void=0) AS qa_execs,
            (SELECT jsonb_agg(jsonb_build_object('realized_net_pnl',m.realized_net_pnl,
                  'realized_date_ny',m.realized_date_ny,'allocated_open_fee',m.allocated_open_fee,
                  'close_fee',m.close_fee) ORDER BY m.rowid)
             FROM lot_matches m WHERE (m.owner_user_id,m.trade_id)=(t.owner_user_id,t.id)
               AND m.account_id=t.account_id) AS qa_matches
           FROM positions t) z) AS trades
      FROM acc a LEFT JOIN ledger_versions v ON (a.owner_user_id,a.id)=(v.owner_user_id,v.account_id)
    """,(unit.owner,account_id)).fetchone()
    if not snapshot:raise ValueError("Account not found")
    for key in ('pools','cash','orders','marked','trades'):
        snapshot[key]=snapshot[key] or []
    snapshot['pool_index']={p['id']:p for p in snapshot['pools']}
    return snapshot
