#!/bin/zsh -f
# ============================================================================
# Options Workbench V2.4.0 — 03_SET_PASSWORD_AND_VERIFY.command
# Mac One-Click SCRAM-SHA-256 Password Activation & sslmode=verify-full Verifier
#
# SECURITY GUARANTEES:
# 1. Hard-locked to `sslmode=verify-full` + `sslrootcert=<prod-ca-2021.crt>`
#    (ZERO option to disable TLS verification).
# 2. Primary engine: native SSL-enabled `psql \password wb_app_user`.
#    Zero-install Mac fallback (when no SSL-enabled `psql` is installed):
#    official `psycopg-binary` libpq (OpenSSL 3) using the exact same
#    `PQencryptPasswordConn(..., "scram-sha-256")` C routine + hidden TTY input.
# 3. Password setup + `ALTER ROLE wb_app_user LOGIN` execute inside ONE atomic
#    transaction (`BEGIN; ... COMMIT;`). Any mismatch, error, or Ctrl+C cancels
#    and rolls back cleanly — leaving `wb_app_user` safely `NOLOGIN`.
# 4. NEVER writes any password to SQL, files, Git, CLI args, PGPASSWORD env,
#    logs, or macOS clipboard.
# ============================================================================
set -euo pipefail
set +x
umask 077

export PATH="/usr/bin:/bin:/usr/sbin:/sbin"
SCRIPT_DIR="${0:A:h}"

HOST=""
ADMIN_PORT="5432"
APP_PORT="6543"
DBNAME="postgres"
ADMIN_USER=""
APP_USER=""
CA_CERT=""
PSQL_BIN=""
PYTHON_BIN=""
ALLOW_ALREADY_LOGIN="0"

while (( $# > 0 )); do
  case "$1" in
    --host) HOST="$2"; shift 2 ;;
    --admin-port) ADMIN_PORT="$2"; shift 2 ;;
    --app-port) APP_PORT="$2"; shift 2 ;;
    --dbname) DBNAME="$2"; shift 2 ;;
    --admin-user) ADMIN_USER="$2"; shift 2 ;;
    --app-user) APP_USER="$2"; shift 2 ;;
    --ca-cert) CA_CERT="$2"; shift 2 ;;
    --psql-bin) PSQL_BIN="$2"; shift 2 ;;
    --python-bin) PYTHON_BIN="$2"; shift 2 ;;
    --allow-rotate) ALLOW_ALREADY_LOGIN="1"; shift 1 ;;
    -h|--help)
      print "Usage: $0 [--host HOST] [--admin-port 5432] [--app-port 6543] [--dbname postgres] [--admin-user USER] [--app-user USER] [--ca-cert PATH] [--allow-rotate]"
      print "NOTE: This tool intentionally does NOT accept any password flags, PGPASSWORD, or --no-ssl."
      exit 0
      ;;
    *)
      print -u2 "STOP: Unknown option: $1 (passwords are NEVER accepted as arguments)"
      exit 2
      ;;
  esac
done

# Ensure no password env var leaks in from parent shell
unset PGPASSWORD PGPASSFILE DATABASE_URL

work=$(/usr/bin/mktemp -d /tmp/wb-psql-scram.XXXXXXXX)
cleanup_tool() {
  if [[ -n "$work" && "$work" == /tmp/wb-psql-scram.???????? && -d "$work" && ! -L "$work" ]]; then
    /bin/rm -rf -- "$work"
  fi
}
trap cleanup_tool EXIT
/bin/mkdir -m 700 "$work/home" "$work/tmp" "$work/bin"

print "======================================================================"
print " Options Workbench V2.4.0 — wb_app_user 安全密碼設定與 TLS 驗證工具"
print -r -- ' - 隱藏輸入 + 客戶端 SCRAM-SHA-256（優先原生 SSL psql \password）'
print " - 密碼與啟用 LOGIN 於單一交易原子提交（取消或錯碼自動回滾）"
print " - 強制 sslmode=verify-full；絕不寫入檔案、命令列、日誌或剪貼板"
print "======================================================================"
print ""

# ---- Step 1: Detect SSL-enabled native psql (verify OpenSSL is actually compiled in!) ----
psql_has_ssl() {
  local bin="$1"
  [[ -x "$bin" ]] || return 1
  local out
  out=$("$bin" "host=127.0.0.1 port=1 sslmode=verify-full connect_timeout=1" 2>&1 || true)
  if [[ "$out" == *"SSL support is not compiled in"* ]]; then
    return 1
  fi
  return 0
}

find_ssl_psql() {
  if [[ -n "$PSQL_BIN" ]]; then
    if psql_has_ssl "$PSQL_BIN"; then
      print -r -- "$PSQL_BIN"
      return 0
    fi
    return 1
  fi
  local cand
  for cand in \
    /opt/homebrew/opt/libpq/bin/psql \
    /opt/homebrew/bin/psql \
    /usr/local/opt/libpq/bin/psql \
    /usr/local/bin/psql \
    /Applications/Postgres.app/Contents/Versions/latest/bin/psql \
    /usr/bin/psql; do
    if psql_has_ssl "$cand"; then
      print -r -- "$cand"
      return 0
    fi
  done
  return 1
}

ENGINE="psql"
if SSL_PSQL=$(find_ssl_psql); then
  print "偵測到支援 OpenSSL verify-full 的原生 psql：$("$SSL_PSQL" --version)"
else
  ENGINE="libpq_py"
  print "本機未安裝支援 OpenSSL 的 psql；將使用官方 libpq (OpenSSL 3 / psycopg-binary)"
  print -r -- '執行與 psql \password 相同的 PQencryptPasswordConn(scram-sha-256) 隱藏設密流程。'
fi
print ""

# ---- Step 2: Gather non-secret connection details (if not passed via CLI) ----
if [[ -z "$CA_CERT" ]]; then
  default_ca=""
  for c in \
    "$SCRIPT_DIR/prod-ca-2021.crt" \
    "$HOME/Downloads/prod-ca-2021.crt" \
    "$HOME/Desktop/prod-ca-2021.crt"; do
    if [[ -f "$c" ]]; then
      default_ca="$c"
      break
    fi
  done
  if [[ -n "$default_ca" ]]; then
    print "已偵測憑證：$default_ca"
    read -r "input_ca?請按 Return 使用上述憑證，或拖入 prod-ca-2021.crt 路徑："
    CA_CERT="${input_ca:-$default_ca}"
  else
    read -r "CA_CERT?請輸入或拖入 Supabase 憑證 prod-ca-2021.crt 完整路徑："
  fi
fi
CA_CERT="${CA_CERT%\"}"
CA_CERT="${CA_CERT#\"}"
CA_CERT="${CA_CERT%\'}"
CA_CERT="${CA_CERT#\'}"
CA_CERT="${CA_CERT%% }"

if [[ ! -f "$CA_CERT" ]] || ! /usr/bin/grep -q "BEGIN CERTIFICATE" "$CA_CERT"; then
  print -u2 "STOP: 找不到有效的 PEM 憑證檔案：$CA_CERT"
  exit 1
fi

if [[ -z "$HOST" ]]; then
  default_host="aws-0-us-west-2.pooler.supabase.com"
  read -r "input_host?Supabase Pooler 主機 [預設 $default_host]："
  HOST="${input_host:-$default_host}"
fi

if [[ -z "$ADMIN_USER" || -z "$APP_USER" ]]; then
  read -r "proj_ref?請輸入 Supabase Project Ref（例如 abcdefghijklmno，會自動組成 postgres.<ref> 與 wb_app_user.<ref>）："
  proj_ref="${proj_ref//[[:space:]]/}"
  if [[ -z "$proj_ref" ]]; then
    print -u2 "STOP: 必須提供 Supabase Project Ref"
    exit 1
  fi
  ADMIN_USER="postgres.${proj_ref}"
  APP_USER="wb_app_user.${proj_ref}"
fi

print ""
print "連線摘要（不含任何密碼）："
print "  引擎             : $ENGINE"
print "  主機 (HOST)      : $HOST"
print "  資料庫 (DB)      : $DBNAME"
print "  TLS 模式         : sslmode=verify-full"
print "  CA 憑證          : $CA_CERT"
print "  管理員 (Step A)  : $ADMIN_USER @ port $ADMIN_PORT"
print "  應用角色 (Step B): $APP_USER @ port $APP_PORT"
print ""

# ============================================================================
# ENGINE 1: Native SSL-enabled `psql \password wb_app_user`
# ============================================================================
if [[ "$ENGINE" == "psql" ]]; then
  tx_sql="$work/atomic_activate.sql"
  cat > "$tx_sql" <<'SQL'
\set ON_ERROR_STOP on
BEGIN;

DO $$
DECLARE
    v_exists boolean;
    v_can_login boolean;
    v_safe boolean;
BEGIN
    SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'wb_app_user'),
           COALESCE((SELECT rolcanlogin FROM pg_roles WHERE rolname = 'wb_app_user'), false),
           COALESCE((SELECT NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole
                            AND NOT rolinherit AND NOT rolbypassrls AND NOT rolreplication
                     FROM pg_roles WHERE rolname = 'wb_app_user'), false)
      INTO v_exists, v_can_login, v_safe;

    IF NOT v_exists THEN
        RAISE EXCEPTION 'PROD_ACTIVATE_ABORT: 找不到角色 wb_app_user，請先執行 01_PRODUCTION_INIT.sql。';
    END IF;
    IF NOT v_safe THEN
        RAISE EXCEPTION 'PROD_ACTIVATE_ABORT: 角色 wb_app_user 不符合最小權限要求，已中止。';
    END IF;
    IF v_can_login AND '__ALLOW_ROTATE__' <> '1' THEN
        RAISE EXCEPTION 'PROD_ACTIVATE_ABORT: wb_app_user 目前已是 LOGIN 狀態；為避免誤覆蓋現有正式密碼已安全停止（如需輪換請加 --allow-rotate）。';
    END IF;
END $$;

SET LOCAL password_encryption = 'scram-sha-256';
\echo ''
\echo '>>> [步驟 A2] 請輸入 wb_app_user 的全新隨機強密碼（建議 >= 24 字元純英數；輸入隱藏不顯示，須輸入兩次一致）：'
\password wb_app_user
ALTER ROLE wb_app_user LOGIN;
COMMIT;
\echo 'PASS [STEP-A]: wb_app_user 已於單一交易內完成 SCRAM-SHA-256 密碼設定並啟用 LOGIN！'
SQL
  /usr/bin/sed -i '' "s/__ALLOW_ROTATE__/${ALLOW_ALREADY_LOGIN}/g" "$tx_sql"
  /bin/chmod 600 "$tx_sql"

  print ">>> [步驟 A1] 即將連線管理員 ($ADMIN_USER @ $HOST:$ADMIN_PORT)，請輸入【Supabase postgres 密碼】："
  if ! PGHOST="$HOST" PGPORT="$ADMIN_PORT" PGDATABASE="$DBNAME" PGUSER="$ADMIN_USER" \
       PGSSLMODE="verify-full" PGSSLROOTCERT="$CA_CERT" \
       "$SSL_PSQL" -X -W -v ON_ERROR_STOP=1 -f "$tx_sql"; then
    print -u2 "ROLLBACK / ABORTED: 單一交易已回滾，wb_app_user 維持原狀未改動。"
    exit 1
  fi

  verify_sql="$work/verify_app_login.sql"
  cat > "$verify_sql" <<'SQL'
\set ON_ERROR_STOP on
BEGIN READ ONLY;
SET LOCAL search_path = pg_catalog, wb, pg_temp;
SET LOCAL row_security = on;
\conninfo
SELECT
    current_user AS connected_role,
    current_setting('row_security') AS row_security,
    NOT (r.rolsuper OR r.rolbypassrls) AS nobypassrls_ok,
    NOT has_table_privilege('wb_app_user', 'wb.trades', 'DELETE') AS no_delete_ok,
    (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
      WHERE n.nspname = 'wb' AND c.relkind = 'r' AND c.relrowsecurity AND c.relforcerowsecurity) AS forced_rls_tables,
    CASE
        WHEN current_user = 'wb_app_user' AND current_setting('row_security') = 'on'
         AND NOT (r.rolsuper OR r.rolbypassrls)
         AND NOT has_table_privilege('wb_app_user', 'wb.trades', 'DELETE')
         AND (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
               WHERE n.nspname = 'wb' AND c.relkind = 'r' AND c.relrowsecurity AND c.relforcerowsecurity) = 24
        THEN 'PROD_APP_LOGIN_VERIFY_FULL_OK'
        ELSE 'PROD_APP_LOGIN_VERIFY_FAILED'
    END AS verdict
FROM pg_roles r WHERE r.rolname = current_user;
COMMIT;
SQL
  /bin/chmod 600 "$verify_sql"

  print ""
  print ">>> [步驟 B] 以應用角色 ($APP_USER @ $HOST:$APP_PORT) 驗證 sslmode=verify-full 登入，請輸入【wb_app_user 密碼】："
  if ! PGHOST="$HOST" PGPORT="$APP_PORT" PGDATABASE="$DBNAME" PGUSER="$APP_USER" \
       PGSSLMODE="verify-full" PGSSLROOTCERT="$CA_CERT" \
       "$SSL_PSQL" -X -W -v ON_ERROR_STOP=1 -f "$verify_sql"; then
    print -u2 "FAIL [STEP-B]: wb_app_user sslmode=verify-full 登入核實失敗。"
    exit 1
  fi
  exit 0
fi

# ============================================================================
# ENGINE 2: Zero-install Mac fallback via official OpenSSL-3 libpq (psycopg-binary)
# ============================================================================
if [[ -z "$PYTHON_BIN" ]]; then
  print "正在於 /tmp 隔離載入官方 OpenSSL libpq (psycopg-binary，退出自動清除)..."
  clean_boot() {
    /usr/bin/env -i PATH="$PATH" HOME="$work/home" TMPDIR="$work/tmp" LANG=en_US.UTF-8 \
      XDG_DATA_HOME="$work/home/data" XDG_CONFIG_HOME="$work/home/config" \
      UV_CACHE_DIR="$work/cache" UV_PYTHON_INSTALL_DIR="$work/python" \
      UV_PYTHON_BIN_DIR="$work/bin" UV_NO_PROGRESS=1 "$@"
  }
  clean_boot /usr/bin/python3 -I -S -B - "$work" <<'PYUV'
import hashlib, json, platform, shutil, subprocess, sys, zipfile
from pathlib import Path
from urllib.parse import urlsplit

UV = '0.13.15'
WHEELS = {
    'arm64': ('macosx_11_0_arm64', 'ad07db18d9b73584fdd080232756121175c8444f09a1c2198c5652f5ff28a796'),
    'x86_64': ('macosx_10_12_x86_64', 'c3ca48aa0e7c8a9af3af6317f4e9c7be139df337a0bb3c6259512cc650f18680'),
}
work = Path(sys.argv[1]).resolve(strict=True)
tag, pin = WHEELS[platform.machine()]
wheel_name = f'uv-{UV}-py3-none-{tag}.whl'
meta = work / 'meta.json'
whl = work / 'uv.whl'
subprocess.run(['/usr/bin/curl', '-q', '--proto', '=https', '--fail', '--silent', '--show-error',
                '--connect-timeout', '15', '--max-time', '60', '--retry', '2', '--output', str(meta), '--url', f'https://pypi.org/pypi/uv/{UV}/json'], check=True)
row = [r for r in json.loads(meta.read_bytes())['urls'] if r['filename'] == wheel_name][0]
assert row['digests']['sha256'] == pin and urlsplit(row['url']).netloc == 'files.pythonhosted.org'
subprocess.run(['/usr/bin/curl', '-q', '--proto', '=https', '--fail', '--silent', '--show-error',
                '--connect-timeout', '15', '--max-time', '90', '--retry', '2', '--output', str(whl), '--url', row['url']], check=True)
assert hashlib.sha256(whl.read_bytes()).hexdigest() == pin
with zipfile.ZipFile(whl) as z:
    with z.open(f'uv-{UV}.data/scripts/uv') as src, (work / 'uv').open('xb') as dst:
        shutil.copyfileobj(src, dst)
(work / 'uv').chmod(0o700)
print(f'PASS • uv {UV} ({platform.machine()}) SHA-256 verified', flush=True)
PYUV
  clean_boot "$work/uv" --no-config venv --no-project --managed-python --python cpython-3.12.16 "$work/env"
  clean_boot "$work/uv" --no-config pip install --python "$work/env/bin/python" --only-binary :all: \
    --default-index https://pypi.org/simple psycopg==3.3.10 psycopg-binary==3.3.10
  PYTHON_BIN="$work/env/bin/python"
fi

"$PYTHON_BIN" -I -B - "$HOST" "$ADMIN_PORT" "$APP_PORT" "$DBNAME" "$ADMIN_USER" "$APP_USER" "$CA_CERT" "$ALLOW_ALREADY_LOGIN" <<'PYLIBPQ'
import getpass
import sys
import psycopg
from psycopg import sql

host, admin_port, app_port, dbname, admin_user, app_user, ca_cert, allow_rotate = sys.argv[1:9]

try:
    print(f">>> [步驟 A1] 連線管理員 ({admin_user} @ {host}:{admin_port}，sslmode=verify-full)：", flush=True)
    admin_pw = getpass.getpass(f"Password for user {admin_user}: ")
    if not admin_pw:
        print("ROLLBACK / ABORTED: 未輸入管理員密碼，已安全中止。", file=sys.stderr, flush=True)
        sys.exit(1)

    with psycopg.connect(
        host=host,
        port=int(admin_port),
        dbname=dbname,
        user=admin_user,
        password=admin_pw,
        sslmode="verify-full",
        sslrootcert=ca_cert,
        connect_timeout=10,
        autocommit=False,
    ) as conn:
        del admin_pw
        assert conn.pgconn.ssl_in_use == 1, "TLS is not active!"
        # Pre-flight role guard inside the SAME atomic transaction
        row = conn.execute(
            """
            SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'wb_app_user'),
                   COALESCE((SELECT rolcanlogin FROM pg_roles WHERE rolname = 'wb_app_user'), false),
                   COALESCE((SELECT NOT rolsuper AND NOT rolcreatedb AND NOT rolcreaterole
                                    AND NOT rolinherit AND NOT rolbypassrls AND NOT rolreplication
                             FROM pg_roles WHERE rolname = 'wb_app_user'), false)
            """
        ).fetchone()
        r_exists, r_login, r_safe = row
        if not r_exists:
            conn.rollback()
            print("PROD_ACTIVATE_ABORT: 找不到角色 wb_app_user，請先執行 01_PRODUCTION_INIT.sql。", file=sys.stderr, flush=True)
            sys.exit(1)
        if not r_safe:
            conn.rollback()
            print("PROD_ACTIVATE_ABORT: 角色 wb_app_user 不符合最小權限要求，已中止。", file=sys.stderr, flush=True)
            sys.exit(1)
        if r_login and allow_rotate != "1":
            conn.rollback()
            print("PROD_ACTIVATE_ABORT: wb_app_user 目前已是 LOGIN 狀態；為避免誤覆蓋現有正式密碼已安全停止（如需輪換請加 --allow-rotate）。", file=sys.stderr, flush=True)
            sys.exit(1)

        conn.execute("SET LOCAL password_encryption = 'scram-sha-256'")
        print("", flush=True)
        print(">>> [步驟 A2] 請輸入 wb_app_user 的全新隨機強密碼（至少 24 字元純英數；輸入隱藏不顯示，須輸入兩次一致）：", flush=True)
        pw1 = getpass.getpass("Enter new password for user \"wb_app_user\": ")
        pw2 = getpass.getpass("Enter it again: ")
        if pw1 != pw2:
            del pw1, pw2
            conn.rollback()
            print("ROLLBACK / ABORTED: 兩次輸入的密碼不一致，單一交易已回滾，wb_app_user 維持 NOLOGIN。", file=sys.stderr, flush=True)
            sys.exit(1)
        if len(pw1.strip()) < 24:
            del pw1, pw2
            conn.rollback()
            print("ROLLBACK / ABORTED: 密碼長度不足 24 字元，單一交易已回滾，wb_app_user 維持 NOLOGIN。", file=sys.stderr, flush=True)
            sys.exit(1)

        # Client-side SCRAM-SHA-256 hashing via official libpq PQencryptPasswordConn (identical to psql \password!)
        scram_verifier = conn.pgconn.encrypt_password(
            pw1.encode("utf-8"), b"wb_app_user", b"scram-sha-256"
        ).decode("ascii")
        del pw1, pw2
        if not scram_verifier.startswith("SCRAM-SHA-256$"):
            conn.rollback()
            print("ROLLBACK / ABORTED: 客戶端 SCRAM-SHA-256 雜湊驗證失敗，已回滾。", file=sys.stderr, flush=True)
            sys.exit(1)

        # Atomic password + LOGIN inside ONE single transaction
        conn.execute(sql.SQL("ALTER ROLE wb_app_user PASSWORD {} LOGIN").format(sql.Literal(scram_verifier)))
        del scram_verifier
        chk = conn.execute(
            "SELECT rolcanlogin, current_setting('password_encryption') FROM pg_roles WHERE rolname = 'wb_app_user'"
        ).fetchone()
        if chk != (True, "scram-sha-256"):
            conn.rollback()
            print(f"ROLLBACK / ABORTED: 交易內核對失敗 ({chk})，已回滾。", file=sys.stderr, flush=True)
            sys.exit(1)
        conn.commit()
        print("PASS [STEP-A]: wb_app_user 已於單一交易內完成 SCRAM-SHA-256 密碼設定並啟用 LOGIN！", flush=True)

    print("", flush=True)
    print(f">>> [步驟 B] 以應用角色 ({app_user} @ {host}:{app_port}) 驗證 sslmode=verify-full 登入：", flush=True)
    verify_pw = getpass.getpass(f"Password for user {app_user}: ")
    with psycopg.connect(
        host=host,
        port=int(app_port),
        dbname=dbname,
        user=app_user,
        password=verify_pw,
        sslmode="verify-full",
        sslrootcert=ca_cert,
        connect_timeout=10,
        autocommit=False,
    ) as vconn:
        del verify_pw
        assert vconn.pgconn.ssl_in_use == 1, "TLS verify-full is NOT active on wb_app_user connection!"
        vconn.execute("SET TRANSACTION READ ONLY")
        vconn.execute("SET LOCAL search_path = pg_catalog, wb, pg_temp")
        vconn.execute("SET LOCAL row_security = on")
        res = vconn.execute(
            """
            SELECT
                current_user,
                current_setting('row_security'),
                NOT (r.rolsuper OR r.rolbypassrls),
                has_schema_privilege('wb_app_user', 'wb', 'USAGE')
                    AND NOT has_schema_privilege('wb_app_user', 'wb', 'CREATE'),
                NOT has_table_privilege('wb_app_user', 'wb.trades', 'DELETE'),
                (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                  WHERE n.nspname = 'wb' AND c.relkind = 'r'
                    AND c.relrowsecurity AND c.relforcerowsecurity)
            FROM pg_roles r WHERE r.rolname = current_user
            """
        ).fetchone()
        vconn.commit()
        if res != ("wb_app_user", "on", True, True, True, 24):
            print(f"FAIL [STEP-B]: 權限或 RLS 核對異常：{res}", file=sys.stderr, flush=True)
            sys.exit(1)
        print(f"PASS [STEP-B]: ssl_in_use=1 (verify-full) | role={res[0]} | row_security={res[1]} | forced_rls={res[5]}/24 | no_delete=True", flush=True)
        print("PROD_APP_LOGIN_VERIFY_FULL_OK", flush=True)

except (KeyboardInterrupt, EOFError):
    print("\nROLLBACK / ABORTED: 使用者取消輸入，未提交交易已自動回滾，wb_app_user 維持原狀。", file=sys.stderr, flush=True)
    sys.exit(130)
except Exception as exc:
    print(f"\nROLLBACK / ABORTED: {exc}", file=sys.stderr, flush=True)
    sys.exit(1)
PYLIBPQ

print ""
print "======================================================================"
print " ALL DONE: wb_app_user SCRAM-SHA-256 密碼啟用及 sslmode=verify-full 核實成功！"
print " - 下一步：可於 Supabase SQL Editor 再跑一次 02_PRODUCTION_VERIFY.sql"
print "   確認最後一列顯示 PROD_VERIFY_OK (LOGIN_ACTIVE)。"
print " - 全程零密碼寫入磁碟、SQL、命令列、日誌或剪貼板。"
print "======================================================================"
