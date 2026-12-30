-- ============================================================================
-- Options Workbench V2.4.0 — 02_PRODUCTION_VERIFY.sql
-- Pure READ-ONLY Verification Query for Production Supabase / PostgreSQL 16
--
-- Usage:
--   Run in Supabase SQL Editor:
--     - After 01_PRODUCTION_INIT.sql -> OVERALL = 'PROD_VERIFY_OK (INIT_NOLOGIN)'
--     - After 03_SET_PASSWORD_AND_VERIFY.command -> OVERALL = 'PROD_VERIFY_OK (LOGIN_ACTIVE)'
--   Performs ZERO writes / DDL / mutations.
-- ============================================================================

WITH expected_tables(tbl) AS (
    VALUES
        ('accounts'),
        ('app_users'),
        ('assisted_entry_requests'),
        ('capital_pools'),
        ('cash_ledger'),
        ('contract_legs'),
        ('executions'),
        ('idempotency_keys'),
        ('import_batches'),
        ('ledger_events'),
        ('ledger_versions'),
        ('lot_matches'),
        ('orders'),
        ('otp_challenges'),
        ('otp_rate_limits'),
        ('position_lots'),
        ('quotes'),
        ('reconciliations'),
        ('reviews'),
        ('rule_cards'),
        ('settlement_events'),
        ('trades'),
        ('user_preferences'),
        ('user_sessions')
),
expected_sequences(seq) AS (
    VALUES
        ('accounts_rowid_seq'),
        ('capital_pools_rowid_seq'),
        ('cash_ledger_rowid_seq'),
        ('contract_legs_rowid_seq'),
        ('executions_rowid_seq'),
        ('import_batches_rowid_seq'),
        ('ledger_events_id_seq'),
        ('lot_matches_rowid_seq'),
        ('orders_rowid_seq'),
        ('position_lots_rowid_seq'),
        ('quotes_rowid_seq'),
        ('reconciliations_rowid_seq'),
        ('reviews_rowid_seq'),
        ('rule_cards_rowid_seq'),
        ('settlement_events_rowid_seq'),
        ('trades_rowid_seq')
),
expected_indexes(idx) AS (
    VALUES
        ('idx_exec_unique'),
        ('idx_sessions_user'),
        ('idx_legs_trade'),
        ('idx_ex_trade'),
        ('idx_lot_trade'),
        ('idx_matches_trade')
),
schema_check AS (
    SELECT
        EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'wb') AS has_schema,
        COALESCE(has_schema_privilege('public', 'wb', 'USAGE'), false) AS pub_usage,
        COALESCE(has_schema_privilege('public', 'wb', 'CREATE'), false) AS pub_create,
        COALESCE((SELECT bool_or(has_schema_privilege(rolname, 'wb', 'USAGE') OR has_schema_privilege(rolname, 'wb', 'CREATE'))
                  FROM pg_roles WHERE rolname IN ('anon', 'authenticated')), false) AS supa_public_priv
),
table_stats AS (
    SELECT
        (SELECT count(*) FROM pg_tables WHERE schemaname = 'wb') AS actual_cnt,
        (SELECT count(*) FROM expected_tables e
         WHERE EXISTS (SELECT 1 FROM pg_tables t WHERE t.schemaname = 'wb' AND t.tablename = e.tbl)) AS matched_cnt,
        (SELECT count(*) FROM pg_class c
         JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = 'wb' AND c.relkind = 'r'
           AND c.relrowsecurity AND c.relforcerowsecurity) AS forced_rls_cnt,
        (SELECT count(DISTINCT tablename) FROM pg_policies
         WHERE schemaname = 'wb' AND policyname = 'wb_scope') AS policy_cnt
),
role_stats AS (
    SELECT
        EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'wb_app_user') AS role_exists,
        COALESCE((SELECT rolcanlogin FROM pg_roles WHERE rolname = 'wb_app_user'), false) AS role_can_login,
        COALESCE((SELECT NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole
                         AND NOT rolinherit AND NOT rolbypassrls AND NOT rolreplication
                  FROM pg_roles WHERE rolname = 'wb_app_user'), false) AS role_least_priv,
        COALESCE((SELECT has_schema_privilege('wb_app_user', 'wb', 'USAGE')
                         AND NOT has_schema_privilege('wb_app_user', 'wb', 'CREATE')
                  FROM pg_roles WHERE rolname = 'wb_app_user'), false) AS schema_priv_ok,
        COALESCE((SELECT array_to_string(rolconfig, '; ') FROM pg_roles WHERE rolname = 'wb_app_user'), '') AS role_cfg
),
table_privs AS (
    SELECT
        count(*) FILTER (WHERE has_table_privilege('wb_app_user', 'wb.' || tbl, 'SELECT')) AS sel_cnt,
        count(*) FILTER (WHERE has_table_privilege('wb_app_user', 'wb.' || tbl, 'INSERT')) AS ins_cnt,
        count(*) FILTER (WHERE has_table_privilege('wb_app_user', 'wb.' || tbl, 'UPDATE')) AS upd_cnt,
        count(*) FILTER (WHERE has_table_privilege('wb_app_user', 'wb.' || tbl, 'DELETE')) AS del_cnt,
        count(*) FILTER (WHERE has_table_privilege('wb_app_user', 'wb.' || tbl, 'TRUNCATE')) AS trunc_cnt,
        count(*) FILTER (WHERE has_table_privilege('wb_app_user', 'wb.' || tbl, 'REFERENCES')) AS ref_cnt,
        count(*) FILTER (WHERE has_table_privilege('wb_app_user', 'wb.' || tbl, 'TRIGGER')) AS trig_cnt,
        count(*) FILTER (WHERE has_table_privilege('public', 'wb.' || tbl, 'SELECT')
                            OR has_table_privilege('public', 'wb.' || tbl, 'INSERT')
                            OR has_table_privilege('public', 'wb.' || tbl, 'UPDATE')
                            OR has_table_privilege('public', 'wb.' || tbl, 'DELETE')) AS pub_tbl_priv
    FROM expected_tables
    WHERE EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'wb_app_user')
      AND EXISTS (SELECT 1 FROM pg_tables t WHERE t.schemaname = 'wb' AND t.tablename = tbl)
),
seq_privs AS (
    SELECT
        (SELECT count(*) FROM pg_sequences WHERE schemaname = 'wb') AS actual_seq_cnt,
        count(*) FILTER (WHERE has_sequence_privilege('wb_app_user', 'wb.' || seq, 'USAGE')) AS use_cnt,
        count(*) FILTER (WHERE has_sequence_privilege('wb_app_user', 'wb.' || seq, 'SELECT')) AS sel_cnt,
        count(*) FILTER (WHERE has_sequence_privilege('wb_app_user', 'wb.' || seq, 'UPDATE')) AS upd_cnt,
        count(*) FILTER (WHERE has_sequence_privilege('public', 'wb.' || seq, 'USAGE')
                            OR has_sequence_privilege('public', 'wb.' || seq, 'SELECT')) AS pub_seq_priv
    FROM expected_sequences
    WHERE EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'wb_app_user')
      AND EXISTS (SELECT 1 FROM pg_sequences s WHERE s.schemaname = 'wb' AND s.sequencename = seq)
),
idx_stats AS (
    SELECT
        count(*) FILTER (WHERE EXISTS (
            SELECT 1 FROM pg_indexes i WHERE i.schemaname = 'wb' AND i.indexname = e.idx
        )) AS matched_idx_cnt
    FROM expected_indexes e
),
initial_data AS (
    SELECT
        (SELECT count(*) FROM wb.app_users) AS app_users_cnt,
        (SELECT count(*) FROM wb.app_users WHERE id = '__demo__' AND is_invited = 0) AS demo_row_cnt,
        (SELECT count(*) FROM wb.accounts) AS accounts_cnt,
        (SELECT count(*) FROM wb.trades) AS trades_cnt,
        (SELECT count(*) FROM wb.executions) AS execs_cnt,
        (SELECT count(*) FROM wb.cash_ledger) AS cash_cnt
),
checks AS (
    SELECT 1 AS ord, 'CHK-01' AS check_id, 'Schema wb isolation (PUBLIC/anon/authenticated revoked)' AS check_name,
        CASE WHEN has_schema AND NOT pub_usage AND NOT pub_create AND NOT supa_public_priv THEN 'PASS' ELSE 'FAIL' END AS status,
        format('has_schema=%s pub_usage=%s pub_create=%s supa_anon_auth_priv=%s', has_schema, pub_usage, pub_create, supa_public_priv) AS detail
    FROM schema_check

    UNION ALL
    SELECT 2, 'CHK-02', '24 exact tables present in schema wb',
        CASE WHEN actual_cnt = 24 AND matched_cnt = 24 THEN 'PASS' ELSE 'FAIL' END,
        format('actual=%s matched=%s/24', actual_cnt, matched_cnt)
    FROM table_stats

    UNION ALL
    SELECT 3, 'CHK-03', '24/24 tables ENABLE + FORCE RLS & wb_scope policy',
        CASE WHEN forced_rls_cnt = 24 AND policy_cnt = 24 THEN 'PASS' ELSE 'FAIL' END,
        format('forced_rls=%s/24 policies=%s/24', forced_rls_cnt, policy_cnt)
    FROM table_stats

    UNION ALL
    SELECT 4, 'CHK-04', 'wb_app_user role attributes (NOBYPASSRLS + NOSUPERUSER + NOLOGIN/LOGIN state)',
        CASE WHEN role_exists AND role_least_priv THEN 'PASS' ELSE 'FAIL' END,
        format('exists=%s least_priv_flags=%s login_state=%s',
               role_exists, role_least_priv, CASE WHEN role_can_login THEN 'LOGIN_ACTIVE' ELSE 'INIT_NOLOGIN' END)
    FROM role_stats

    UNION ALL
    SELECT 5, 'CHK-05', 'wb_app_user schema wb privileges (USAGE only, NO CREATE)',
        CASE WHEN schema_priv_ok THEN 'PASS' ELSE 'FAIL' END,
        format('schema_priv_ok=%s', schema_priv_ok)
    FROM role_stats

    UNION ALL
    SELECT 6, 'CHK-06', 'wb_app_user 24-table privileges (SELECT/INSERT/UPDATE only; 0 DELETE/TRUNCATE)',
        CASE WHEN sel_cnt = 24 AND ins_cnt = 24 AND upd_cnt = 24
              AND del_cnt = 0 AND trunc_cnt = 0 AND ref_cnt = 0 AND trig_cnt = 0
              AND pub_tbl_priv = 0 THEN 'PASS' ELSE 'FAIL' END,
        format('sel=%s ins=%s upd=%s del=%s trunc=%s ref=%s trig=%s pub=%s',
               sel_cnt, ins_cnt, upd_cnt, del_cnt, trunc_cnt, ref_cnt, trig_cnt, pub_tbl_priv)
    FROM table_privs

    UNION ALL
    SELECT 7, 'CHK-07', '16/16 sequences privileges (USAGE+SELECT only; 0 UPDATE; 0 PUBLIC)',
        CASE WHEN actual_seq_cnt = 16 AND use_cnt = 16 AND sel_cnt = 16 AND upd_cnt = 0 AND pub_seq_priv = 0
             THEN 'PASS' ELSE 'FAIL' END,
        format('seqs=%s/16 usage=%s/16 select=%s/16 update=%s pub=%s',
               actual_seq_cnt, use_cnt, sel_cnt, upd_cnt, pub_seq_priv)
    FROM seq_privs

    UNION ALL
    SELECT 8, 'CHK-08', 'wb_app_user role-level safety settings (search_path/row_security/timeouts)',
        CASE WHEN role_cfg LIKE '%row_security=on%'
              AND role_cfg LIKE '%search_path=%wb%'
              AND role_cfg LIKE '%statement_timeout=%'
              AND role_cfg LIKE '%lock_timeout=%' THEN 'PASS' ELSE 'FAIL' END,
        role_cfg
    FROM role_stats

    UNION ALL
    SELECT 9, 'CHK-09', 'Core indexes & partial unique execution index (6/6)',
        CASE WHEN matched_idx_cnt = 6 THEN 'PASS' ELSE 'FAIL' END,
        format('indexes=%s/6', matched_idx_cnt)
    FROM idx_stats

    UNION ALL
    SELECT 10, 'CHK-10', 'Clean initial seed (__demo__ fixture only; 0 private/QA rows)',
        CASE WHEN app_users_cnt = 1 AND demo_row_cnt = 1
              AND accounts_cnt = 0 AND trades_cnt = 0 AND execs_cnt = 0 AND cash_cnt = 0
             THEN 'PASS' ELSE 'FAIL' END,
        format('app_users=%s demo=%s accounts=%s trades=%s execs=%s cash=%s',
               app_users_cnt, demo_row_cnt, accounts_cnt, trades_cnt, execs_cnt, cash_cnt)
    FROM initial_data
)
SELECT check_id, check_name, status, detail
FROM (
    SELECT ord, check_id, check_name, status, detail FROM checks
    UNION ALL
    SELECT
        99 AS ord,
        'OVERALL' AS check_id,
        'Options Workbench V2.4.0 Production DB Verification' AS check_name,
        CASE
            WHEN bool_and(status = 'PASS') AND (SELECT role_can_login FROM role_stats) THEN 'PROD_VERIFY_OK (LOGIN_ACTIVE)'
            WHEN bool_and(status = 'PASS') THEN 'PROD_VERIFY_OK (INIT_NOLOGIN)'
            ELSE 'PROD_VERIFY_FAIL'
        END AS status,
        format('%s/%s checks passed', count(*) FILTER (WHERE status = 'PASS'), count(*)) AS detail
    FROM checks
) final_report
ORDER BY ord;
