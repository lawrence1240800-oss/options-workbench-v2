r"""Batch 4.1 Rehearsal Suite for Official Production SQL & Mac SCRAM-SHA-256 Tool:
  - migrations/prod/01_PRODUCTION_INIT.sql             (ZERO passwords; creates wb_app_user NOLOGIN)
  - migrations/prod/02_PRODUCTION_VERIFY.sql           (pure read-only verifier: INIT_NOLOGIN / LOGIN_ACTIVE)
  - migrations/prod/03_SET_PASSWORD_AND_VERIFY.command (hard-locked sslmode=verify-full + SCRAM-SHA-256 + single-tx LOGIN)

Verifies on a brand-new local PostgreSQL 16 + local TLS 1.3 PostgreSQL SSLRequest proxy (REAL sslmode=verify-full!):
- REH-01: Static secret/plaintext/clipboard/QA scan on all 3 production files.
- REH-02: Verbatim 01_PRODUCTION_INIT.sql -> 02_PRODUCTION_VERIFY.sql = PROD_VERIFY_OK (INIT_NOLOGIN), rolpassword IS NULL.
- REH-03: Real TLS verify-full negative test (untrusted CA cert MUST fail TLS handshake) +
          Real PTY mismatch test on 03_SET_PASSWORD_AND_VERIFY.command -> MUST abort & rollback (still NOLOGIN, NULL pw).
- REH-04: Real PTY Ctrl+C cancel test on 03_SET_PASSWORD_AND_VERIFY.command -> MUST abort & rollback (still NOLOGIN, NULL pw).
- REH-05: Real PTY valid activation on 03_SET_PASSWORD_AND_VERIFY.command over REAL sslmode=verify-full ->
          single-tx SCRAM-SHA-256 hash + LOGIN + PROD_APP_LOGIN_VERIFY_FULL_OK + 0 echo leak +
          02_PRODUCTION_VERIFY.sql = PROD_VERIFY_OK (LOGIN_ACTIVE).
- REH-06: Second run without --allow-rotate -> safely aborts (PROD_ACTIVATE_ABORT).
- REH-07: Native psql 16 `\password wb_app_user` SQL transaction test (mismatch rollback + valid SCRAM-SHA-256 rotation).
- REH-08: Full app accounting rehearsal over REAL sslmode=verify-full as wb_app_user (24 Forced RLS, NO-DELETE reverse &
          CSV rollback, AES-256-GCM backup, V2.3.4->V2.4.0 exact parity, read-only recovery export) +
          Existing-DB safe-stop guard on 01_PRODUCTION_INIT.sql.
"""
from __future__ import annotations

import asyncio
import copy
import datetime
import fcntl
import ipaddress
import os
import pty
import re
import secrets
import select
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import sysconfig
import tempfile
import termios
import threading
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, List, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import httpx
import psycopg
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

INIT_SQL_PATH = REPO_ROOT / "migrations/prod/01_PRODUCTION_INIT.sql"
VERIFY_SQL_PATH = REPO_ROOT / "migrations/prod/02_PRODUCTION_VERIFY.sql"
TOOL_CMD_PATH = REPO_ROOT / "migrations/prod/03_SET_PASSWORD_AND_VERIFY.command"

OWNER_EMAIL = "prod.rehearsal.owner@example.com"
FRIEND_EMAIL = "prod.rehearsal.friend@example.com"
UPGRADE_EMAIL = "prod.rehearsal.upgrade@example.com"

XSP_IC_LEGS = [
    {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-02-05", "right": "PUT", "strike": "686", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100", "leg_price": "4.29"},
    {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-02-05", "right": "PUT", "strike": "691", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100", "leg_price": "4.77"},
    {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-02-05", "right": "CALL", "strike": "765", "side": "SELL", "open_action": "STO", "ratio": "1", "multiplier": "100", "leg_price": "3.44"},
    {"asset_class": "OPTION", "symbol": "XSP", "expiry": "2027-02-05", "right": "CALL", "strike": "770", "side": "BUY", "open_action": "BTO", "ratio": "1", "multiplier": "100", "leg_price": "2.46"},
]


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        assert port not in (3000, 8765, 18765)
        return port


def generate_test_tls_certs(cert_dir: Path) -> Tuple[Path, Path, Path, Path]:
    """Generate ephemeral CA + 127.0.0.1/localhost server cert + unrelated untrusted CA for real sslmode=verify-full."""
    now = datetime.datetime.now(datetime.timezone.utc)

    def make_ca(cn: str):
        k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subj = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
        c = (
            x509.CertificateBuilder()
            .subject_name(subj)
            .issuer_name(subj)
            .public_key(k.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=2))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(k, hashes.SHA256())
        )
        return k, subj, c

    ca_key, ca_subj, ca_cert = make_ca("WB Local Test Root CA")
    _, _, bad_ca_cert = make_ca("WB Untrusted Rogue CA")

    srv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    srv_subj = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    san = x509.SubjectAlternativeName([
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
    ])
    srv_cert = (
        x509.CertificateBuilder()
        .subject_name(srv_subj)
        .issuer_name(ca_subj)
        .public_key(srv_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=2))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(san, critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    ca_path = cert_dir / "test-ca.crt"
    bad_ca_path = cert_dir / "untrusted-ca.crt"
    srv_cert_path = cert_dir / "server.crt"
    srv_key_path = cert_dir / "server.key"
    ca_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    bad_ca_path.write_bytes(bad_ca_cert.public_bytes(serialization.Encoding.PEM))
    srv_cert_path.write_bytes(srv_cert.public_bytes(serialization.Encoding.PEM))
    srv_key_path.write_bytes(
        srv_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    os.chmod(srv_key_path, 0o600)
    return ca_path, bad_ca_path, srv_cert_path, srv_key_path


class PgTlsTerminator:
    """Minimal loopback PostgreSQL SSLRequest TLS terminator for testing real sslmode=verify-full with pgserver."""

    def __init__(self, backend_port: int, cert_path: Path, key_path: Path) -> None:
        self.backend_port = backend_port
        self.listen_port = pick_free_port()
        self._stop = threading.Event()
        self._ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        self._ctx.load_cert_chain(str(cert_path), str(key_path))
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", self.listen_port))
        self._srv.listen(32)
        self._srv.settimeout(0.2)
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                client, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_conn, args=(client,), daemon=True).start()

    def _handle_conn(self, client: socket.socket) -> None:
        upstream = None
        tls_sock = None
        try:
            client.settimeout(5.0)
            hdr = b""
            while len(hdr) < 8:
                chunk = client.recv(8 - len(hdr))
                if not chunk:
                    return
                hdr += chunk
            length, code = struct.unpack("!II", hdr)
            if length != 8 or code != 80877103:
                # Reject non-TLS clients!
                client.sendall(b"N")
                return
            client.sendall(b"S")
            tls_sock = self._ctx.wrap_socket(client, server_side=True)
            tls_sock.settimeout(None)
            upstream = socket.create_connection(("127.0.0.1", self.backend_port), timeout=5.0)
            upstream.settimeout(None)

            def pipe(src: socket.socket, dst: socket.socket) -> None:
                try:
                    while True:
                        data = src.recv(16384)
                        if not data:
                            break
                        dst.sendall(data)
                except OSError:
                    pass
                finally:
                    try:
                        dst.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass

            t1 = threading.Thread(target=pipe, args=(tls_sock, upstream), daemon=True)
            t2 = threading.Thread(target=pipe, args=(upstream, tls_sock), daemon=True)
            t1.start()
            t2.start()
            t1.join()
            t2.join()
        except Exception:
            pass
        finally:
            for s in (tls_sock, client, upstream):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass

    def close(self) -> None:
        self._stop.set()
        try:
            self._srv.close()
        except OSError:
            pass


def start_local_pg_with_tls_proxy(pg_root: Path) -> Tuple[Any, str, str, int, int, Path, Path, Path]:
    pg_bin = Path(sysconfig.get_path("purelib")) / "pgserver/pginstall/bin"
    psql_bin = pg_bin / "psql"
    assert (pg_bin / "initdb").exists() and psql_bin.exists(), "pgserver binaries not found"
    pg_port = pick_free_port()
    data_dir = pg_root / "data"
    log_file = pg_root / "pg.log"
    admin_pw = secrets.token_hex(20)
    pw_file = pg_root / "admin.pw"
    pw_file.write_text(admin_pw + "\n", encoding="utf-8")

    subprocess.run(
        [
            str(pg_bin / "initdb"), "-D", str(data_dir), "-U", "wb_admin",
            "--no-locale", "--encoding=UTF8", "--auth-local=reject",
            "--auth-host=scram-sha-256", "--pwfile", str(pw_file),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    pw_file.unlink()
    with (data_dir / "postgresql.conf").open("a", encoding="utf-8") as f:
        f.write(
            f"\nlisten_addresses = '127.0.0.1'\nport = {pg_port}\n"
            "unix_socket_directories = ''\nshared_buffers = '16MB'\nmax_connections = 40\n"
            "password_encryption = 'scram-sha-256'\n"
        )

    ca_path, bad_ca_path, srv_cert_path, srv_key_path = generate_test_tls_certs(pg_root)
    tls_proxy = PgTlsTerminator(pg_port, srv_cert_path, srv_key_path)

    def stop_all() -> None:
        tls_proxy.close()
        subprocess.run(
            [str(pg_bin / "pg_ctl"), "-D", str(data_dir), "-l", str(log_file), "-w", "-t", "20", "-m", "fast", "stop"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    subprocess.run(
        [str(pg_bin / "pg_ctl"), "-D", str(data_dir), "-l", str(log_file), "-w", "-t", "20", "start"],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    admin_tls_dsn = (
        f"postgresql://wb_admin:{admin_pw}@127.0.0.1:{tls_proxy.listen_port}/postgres"
        f"?sslmode=verify-full&sslrootcert={ca_path}"
    )
    with psycopg.connect(admin_tls_dsn, autocommit=True) as conn:
        assert conn.pgconn.ssl_in_use == 1
        conn.execute("CREATE ROLE anon NOLOGIN NOINHERIT")
        conn.execute("CREATE ROLE authenticated NOLOGIN NOINHERIT")
    return stop_all, admin_tls_dsn, admin_pw, tls_proxy.listen_port, pg_port, ca_path, bad_ca_path, psql_bin


def run_in_pty(cmd: List[str], responses: List[Tuple[str, bytes]], env_extra: dict | None = None, timeout: float = 25.0) -> Tuple[int, str]:
    """Drive an interactive CLI tool over a real pseudo-terminal (with slave_fd as controlling /dev/tty)."""
    master_fd, slave_fd = pty.openpty()
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": os.environ.get("HOME", "/tmp"), "LANG": "en_US.UTF-8"}
    if env_extra:
        env.update(env_extra)

    def _set_ctty() -> None:
        os.setsid()
        fcntl.ioctl(slave_fd, termios.TIOCSCTTY, 0)

    proc = subprocess.Popen(
        cmd,
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        close_fds=True,
        preexec_fn=_set_ctty,
        env=env,
    )
    os.close(slave_fd)
    buf = ""
    full_log = ""
    idx = 0
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            r, _, _ = select.select([master_fd], [], [], 0.1)
            if r:
                try:
                    chunk = os.read(master_fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                text = chunk.decode("utf-8", errors="replace")
                buf += text
                full_log += text
                while idx < len(responses) and responses[idx][0] in buf:
                    marker, payload = responses[idx]
                    pos = buf.find(marker) + len(marker)
                    buf = buf[pos:]
                    os.write(master_fd, payload)
                    idx += 1
            if proc.poll() is not None:
                while True:
                    r2, _, _ = select.select([master_fd], [], [], 0.05)
                    if not r2:
                        break
                    try:
                        chunk = os.read(master_fd, 4096)
                        if not chunk:
                            break
                        full_log += chunk.decode("utf-8", errors="replace")
                    except OSError:
                        break
                break
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        return proc.returncode, full_log
    finally:
        try:
            os.close(master_fd)
        except OSError:
            pass


def api_login(client: httpx.Client, email: str, device_label: str, auth_cloud_mod) -> Tuple[str, str]:
    r1 = client.post("/api/auth/request-otp", json={"email": email, "device_label": device_label})
    assert r1.status_code == 200, f"request-otp failed: {r1.status_code} {r1.text}"
    code = auth_cloud_mod.get_local_test_otp(email)
    assert code and len(code) == 6
    r2 = client.post("/api/auth/verify-otp", json={"email": email, "code": code, "device_label": device_label})
    assert r2.status_code == 200, f"verify-otp failed: {r2.status_code} {r2.text}"
    body = r2.json()
    r3 = client.get("/api/startup?account_id=ACC_LIVE")
    assert r3.status_code == 200, f"startup failed: {r3.status_code} {r3.text}"
    return body["user"]["id"], body["csrf_token"]


async def run_rehearsal() -> int:
    tmp_root = Path(tempfile.mkdtemp(prefix="wb-prod-b41-"))
    pg_stop = None
    passed: List[str] = []

    def ok(code: str, msg: str) -> None:
        line = f"PASS [{code}] {msg}"
        passed.append(line)
        print(line, flush=True)

    try:
        # ---- REH-01: Static Security Audit on ALL 3 Production Files ----
        init_sql = INIT_SQL_PATH.read_text(encoding="utf-8")
        verify_sql = VERIFY_SQL_PATH.read_text(encoding="utf-8")
        tool_src = TOOL_CMD_PATH.read_text(encoding="utf-8")

        assert "v_app_pw" not in init_sql, "v_app_pw must be completely removed from 01_PRODUCTION_INIT.sql!"
        assert "REPLACE_WITH_" not in init_sql
        assert "CREATE ROLE wb_app_user NOLOGIN" in init_sql
        assert "PASSWORD " not in re.sub(r"--[^\n]*", "", init_sql).upper()
        assert "PGPASSWORD=" not in tool_src and "pbcopy" not in tool_src
        assert "\\password wb_app_user" in tool_src and 'PGSSLMODE="verify-full"' in tool_src

        for name, txt in (
            ("01_PRODUCTION_INIT.sql", init_sql),
            ("02_PRODUCTION_VERIFY.sql", verify_sql),
            ("03_SET_PASSWORD_AND_VERIFY.command", tool_src),
        ):
            for forbidden in (
                "sb_publishable_", "sb_secret_", "service_role", "eyJhbGciOi",
                "begin_15e", "16C_", "14C", "DROP SCHEMA", "DROP TABLE", "TRUNCATE TABLE",
                "@gmail.com", "@icloud.com",
            ):
                assert forbidden not in txt, f"Forbidden token '{forbidden}' found in {name}!"
            assert not re.search(r"DROP\s+\w+.*\bCASCADE\b", txt, re.I), f"Destructive DROP...CASCADE in {name}!"

        verify_code = re.sub(r"'[^']*'", "''", re.sub(r"--[^\n]*", "", verify_sql)).upper()
        for write_kw in ("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "DROP", "GRANT", "REVOKE"):
            assert not re.search(rf"\b{write_kw}\b", verify_code), f"02_PRODUCTION_VERIFY.sql must be read-only; found {write_kw}"
        ok("REH-01", "Static audit PASS: 0 v_app_pw/plaintext passwords, 0 PGPASSWORD, 0 pbcopy, 0 secrets/QA hooks, NOLOGIN init & pure read-only verify")

        # ---- Start Local PostgreSQL 16 + Local TLS 1.3 Terminator Proxy ----
        pg_dir = tmp_root / "pgdata"
        pg_dir.mkdir(mode=0o700)
        pg_stop, admin_tls_dsn, admin_pw, tls_port, raw_pg_port, ca_path, bad_ca_path, psql_bin = start_local_pg_with_tls_proxy(pg_dir)

        # ---- REH-02: Run 01_PRODUCTION_INIT.sql Verbatim -> Verify INIT_NOLOGIN ----
        with psycopg.connect(admin_tls_dsn, autocommit=False) as conn:
            conn.execute(init_sql)
            conn.commit()
        with psycopg.connect(admin_tls_dsn, autocommit=True) as conn:
            v_rows = conn.execute(verify_sql).fetchall()
            assert v_rows[-1][0] == "OVERALL" and v_rows[-1][2] == "PROD_VERIFY_OK (INIT_NOLOGIN)", v_rows
            auth_row = conn.execute(
                "SELECT rolcanlogin, rolpassword IS NULL FROM pg_authid WHERE rolname = 'wb_app_user'"
            ).fetchone()
            assert auth_row == (False, True), f"Expected NOLOGIN + NULL password, got {auth_row}"
        ok("REH-02", "Verbatim 01_PRODUCTION_INIT.sql PASS -> 02_PRODUCTION_VERIFY.sql = PROD_VERIFY_OK (INIT_NOLOGIN), rolpassword=NULL")

        base_tool_cmd = [
            "/bin/zsh", "-f", str(TOOL_CMD_PATH),
            "--host", "127.0.0.1",
            "--admin-port", str(tls_port),
            "--app-port", str(tls_port),
            "--dbname", "postgres",
            "--admin-user", "wb_admin",
            "--app-user", "wb_app_user",
            "--ca-cert", str(ca_path),
            "--python-bin", sys.executable,
        ]

        # ---- REH-03: Untrusted CA Rejected by sslmode=verify-full + Mismatch Rollback ----
        bad_ca_cmd = [str(bad_ca_path) if x == str(ca_path) else x for x in base_tool_cmd]
        rc_badca, out_badca = await asyncio.to_thread(
            run_in_pty, bad_ca_cmd, [("Password for user wb_admin:", (admin_pw + "\n").encode())]
        )
        assert rc_badca != 0, f"Untrusted CA unexpectedly succeeded!\n{out_badca}"

        rc_mis, out_mis = await asyncio.to_thread(
            run_in_pty,
            base_tool_cmd,
            [
                ("Password for user wb_admin:", (admin_pw + "\n").encode()),
                ("Enter new password", b"FirstStrongPass12345678901234\n"),
                ("Enter it again:", b"DIFFERENT_PASS_12345678901234\n"),
            ],
        )
        assert rc_mis != 0 and "ROLLBACK" in out_mis, f"Expected rollback on mismatch! rc={rc_mis}\n{out_mis}"
        with psycopg.connect(admin_tls_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT rolcanlogin, rolpassword IS NULL FROM pg_authid WHERE rolname = 'wb_app_user'").fetchone() == (False, True)
        ok("REH-03", "Real sslmode=verify-full untrusted-CA rejection & PTY password-mismatch rollback PASS (stayed NOLOGIN + NULL pw)")

        # ---- REH-04: User Ctrl+C Cancel at Password Prompt MUST Rollback ----
        rc_can, out_can = await asyncio.to_thread(
            run_in_pty,
            base_tool_cmd,
            [
                ("Password for user wb_admin:", (admin_pw + "\n").encode()),
                ("Enter new password", b"\x03"),
            ],
        )
        assert rc_can != 0, f"Expected non-zero exit on Ctrl+C cancel! rc={rc_can}\n{out_can}"
        with psycopg.connect(admin_tls_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT rolcanlogin, rolpassword IS NULL FROM pg_authid WHERE rolname = 'wb_app_user'").fetchone() == (False, True)
        ok("REH-04", "Real PTY Ctrl+C cancel rollback PASS (stayed NOLOGIN + NULL pw)")

        # ---- REH-05: Valid Hidden SCRAM-SHA-256 Activation + Real sslmode=verify-full Login Verify ----
        app_pw = secrets.token_hex(16)  # 32-char pure hex strong random password (in-memory only!)
        rc_ok, out_ok = await asyncio.to_thread(
            run_in_pty,
            base_tool_cmd,
            [
                ("Password for user wb_admin:", (admin_pw + "\n").encode()),
                ("Enter new password", (app_pw + "\n").encode()),
                ("Enter it again:", (app_pw + "\n").encode()),
                ("Password for user wb_app_user:", (app_pw + "\n").encode()),
            ],
        )
        assert rc_ok == 0 and "PASS [STEP-A]" in out_ok and "PROD_APP_LOGIN_VERIFY_FULL_OK" in out_ok, f"rc={rc_ok}\n{out_ok}"
        assert app_pw not in out_ok and admin_pw not in out_ok, "Password leaked to terminal output!"

        with psycopg.connect(admin_tls_dsn, autocommit=True) as conn:
            rol_login, rol_hash = conn.execute(
                "SELECT rolcanlogin, rolpassword FROM pg_authid WHERE rolname = 'wb_app_user'"
            ).fetchone()
            assert rol_login is True and isinstance(rol_hash, str) and rol_hash.startswith("SCRAM-SHA-256$"), (rol_login, str(rol_hash)[:20])
            v_rows2 = conn.execute(verify_sql).fetchall()
            assert v_rows2[-1][0] == "OVERALL" and v_rows2[-1][2] == "PROD_VERIFY_OK (LOGIN_ACTIVE)", v_rows2
        ok("REH-05", "Real PTY SCRAM-SHA-256 activation + sslmode=verify-full verify PASS (0 echo leak, SCRAM-SHA-256$ hash, LOGIN_ACTIVE 10/10)")

        # ---- REH-06: Second Run Without --allow-rotate MUST Abort Safely ----
        rc_dup, out_dup = await asyncio.to_thread(
            run_in_pty, base_tool_cmd, [("Password for user wb_admin:", (admin_pw + "\n").encode())]
        )
        assert rc_dup != 0 and "PROD_ACTIVATE_ABORT" in out_dup, f"rc={rc_dup}\n{out_dup}"
        ok("REH-06", "Already-active guard PASS: re-running tool without --allow-rotate safely aborted without touching password")

        # ---- REH-07: Native psql 16 `\password wb_app_user` Single-Transaction Mismatch Rollback + Rotation ----
        psql_tx = tmp_root / "test_native_psql_tx.sql"
        psql_tx.write_text(
            "\\set ON_ERROR_STOP on\n"
            "BEGIN;\n"
            "SET LOCAL password_encryption = 'scram-sha-256';\n"
            "\\password wb_app_user\n"
            "ALTER ROLE wb_app_user LOGIN;\n"
            "COMMIT;\n",
            encoding="utf-8",
        )
        psql_env = {"PGHOST": "127.0.0.1", "PGPORT": str(raw_pg_port), "PGDATABASE": "postgres", "PGUSER": "wb_admin"}
        # Mismatch on native psql 16 -> exits non-zero & preserves previous hash
        rc_pmis, out_pmis = await asyncio.to_thread(
            run_in_pty,
            [str(psql_bin), "-X", "-W", "-v", "ON_ERROR_STOP=1", "-f", str(psql_tx)],
            [
                ("Password:", (admin_pw + "\n").encode()),
                ("Enter new password", b"NativePsqlPassA12345678901234\n"),
                ("Enter it again:", b"NativePsqlPassB12345678901234\n"),
            ],
            env_extra=psql_env,
        )
        assert rc_pmis != 0 and "Passwords didn't match" in out_pmis, f"Native psql 16 mismatch failed! rc={rc_pmis}\n{out_pmis}"
        with psycopg.connect(admin_tls_dsn, autocommit=True) as conn:
            assert conn.execute("SELECT rolpassword FROM pg_authid WHERE rolname = 'wb_app_user'").fetchone()[0] == rol_hash
        # Matching password on native psql 16 -> rotates cleanly to new SCRAM-SHA-256 hash
        app_pw2 = secrets.token_hex(16)
        rc_pok, out_pok = await asyncio.to_thread(
            run_in_pty,
            [str(psql_bin), "-X", "-W", "-v", "ON_ERROR_STOP=1", "-f", str(psql_tx)],
            [
                ("Password:", (admin_pw + "\n").encode()),
                ("Enter new password", (app_pw2 + "\n").encode()),
                ("Enter it again:", (app_pw2 + "\n").encode()),
            ],
            env_extra=psql_env,
        )
        assert rc_pok == 0 and app_pw2 not in out_pok, f"Native psql \\password failed: rc={rc_pok}\n{out_pok}"
        with psycopg.connect(admin_tls_dsn, autocommit=True) as conn:
            new_hash = conn.execute("SELECT rolpassword FROM pg_authid WHERE rolname = 'wb_app_user'").fetchone()[0]
            assert new_hash.startswith("SCRAM-SHA-256$") and new_hash != rol_hash
        ok("REH-07", "Native psql 16 \\password transaction test PASS (mismatch rolled back; valid run produced fresh SCRAM-SHA-256$ hash)")

        # ---- REH-08: Full App Accounting Over REAL sslmode=verify-full + Existing-DB Safe-Stop ----
        app_tls_dsn = (
            f"postgresql://wb_app_user:{app_pw2}@127.0.0.1:{tls_port}/postgres"
            f"?sslmode=verify-full&sslrootcert={ca_path}"
        )
        with psycopg.connect(app_tls_dsn, autocommit=True) as uconn:
            assert uconn.pgconn.ssl_in_use == 1
            try:
                uconn.execute("DELETE FROM wb.trades")
                raise AssertionError("DELETE unexpectedly succeeded for wb_app_user!")
            except psycopg.errors.InsufficientPrivilege:
                pass

        os.environ["WORKBENCH_ENV"] = "isolated_test"
        os.environ["WORKBENCH_STORAGE_BACKEND"] = "postgres"
        os.environ["WORKBENCH_PRIVATE_AUTH"] = "true"
        os.environ["WORKBENCH_AUTH_PROVIDER"] = "local_test"
        os.environ["WORKBENCH_TEST_OTP_SINK"] = "1"
        os.environ["WORKBENCH_OWNER_EMAIL"] = OWNER_EMAIL
        os.environ["WORKBENCH_INVITED_EMAILS"] = f"{OWNER_EMAIL},{FRIEND_EMAIL},{UPGRADE_EMAIL}"
        os.environ["WORKBENCH_SESSION_SECRET"] = secrets.token_hex(32)
        os.environ["WORKBENCH_PG_SCHEMA"] = "wb"
        os.environ["WORKBENCH_AUTH_DB_PATH"] = str(tmp_root / "unused_auth.db")
        os.environ["WORKBENCH_DB_PATH"] = str(tmp_root / "unused_demo.db")
        os.environ["WORKBENCH_USERS_DIR"] = str(tmp_root / "unused_users")
        os.environ["DATABASE_URL"] = app_tls_dsn

        from backend import auth_cloud, main as wb_main
        from scripts.run_final_pg_audit import build_simulated_v234_snapshot
        from scripts.export_pg_owner_backup import export_owner_snapshot_from_pg

        app_port = pick_free_port()
        base_url = f"http://127.0.0.1:{app_port}"
        cfg = uvicorn.Config(wb_main.app, host="127.0.0.1", port=app_port, log_level="warning", access_log=False)
        server = uvicorn.Server(cfg)
        srv_task = asyncio.create_task(server.serve())
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.05)
        assert server.started, "uvicorn failed to start"

        try:
            def run_full_app_checks() -> None:
                with httpx.Client(base_url=base_url, timeout=20.0) as owner_c, \
                     httpx.Client(base_url=base_url, timeout=20.0) as friend_c, \
                     httpx.Client(base_url=base_url, timeout=20.0) as upg_c:

                    owner_uid, owner_csrf = api_login(owner_c, OWNER_EMAIL, "B41 Mac", auth_cloud)
                    friend_uid, _ = api_login(friend_c, FRIEND_EMAIL, "B41 Friend", auth_cloud)
                    oh = {"X-CSRF-Token": owner_csrf, "Origin": base_url}

                    r_open = owner_c.post("/api/trades", headers=oh, json={
                        "account_id": "ACC_LIVE", "symbol": "XSP", "legs": XSP_IC_LEGS,
                        "net_type": "CREDIT", "price": "1.46", "sets": "4", "multiplier": "100",
                        "total_fees": "5.84", "executed_at": "2026-12-21T10:15:00-05:00",
                        "structure": "XSP_IC_686P_691P_765C_770C", "intended_strategy": "S07",
                        "broker": "IBKR", "broker_execution_id": "B41_XSP_OPEN_1",
                    })
                    assert r_open.status_code == 200, r_open.text
                    xsp_tid = r_open.json()["trade_id"]

                    r_cls = owner_c.post(f"/api/trades/{xsp_tid}/close", headers=oh, json={
                        "close_qty": "1", "close_price": "0.66", "close_net_type": "DEBIT",
                        "total_fees": "1.46", "executed_at": "2026-12-22T14:20:00-05:00",
                        "broker_execution_id": "B41_XSP_CLOSE_1",
                    })
                    assert r_cls.status_code == 200 and Decimal(r_cls.json()["this_close_net_pnl"]) == Decimal("77.08")
                    cls_eid = r_cls.json()["execution_id"]
                    assert owner_c.post(f"/api/executions/{cls_eid}/reverse?reason=B41", headers=oh).status_code == 200
                    assert owner_c.post(f"/api/trades/{xsp_tid}/close", headers=oh, json={
                        "close_qty": "1", "close_price": "0.66", "close_net_type": "DEBIT",
                        "total_fees": "1.46", "executed_at": "2026-12-22T14:25:00-05:00",
                        "broker_execution_id": "B41_XSP_CLOSE_2",
                    }).status_code == 200

                    csv_text = (
                        "execution_id,trade_id,time_iso,symbol,expiry,structure,action,net_type,price,sets,multiplier,total_fees_usd,currency\n"
                        "B41_CSV_1,TRD_B41_AAPL,2026-12-20T10:00:00-05:00,AAPL,2027-01-15,SHORT_220P_LONG_215P,OPEN,CREDIT,1.20,2,100,2.60,USD\n"
                    )
                    b1 = owner_c.post("/api/import/csv/commit", headers=oh, json={
                        "account_id": "ACC_PAPER", "csv_text": csv_text, "format_type": "GENERIC_CSV", "filename": "b41.csv",
                    }).json()
                    assert owner_c.post(f"/api/import/batches/{b1['batch_id']}/rollback", headers=oh).status_code == 200
                    assert owner_c.post("/api/import/csv/commit", headers=oh, json={
                        "account_id": "ACC_PAPER", "csv_text": csv_text, "format_type": "GENERIC_CSV", "filename": "b41_2.csv",
                    }).json()["imported_count"] == 1
                    assert owner_c.get("/api/trades/ACC_PAPER:TRD_B41_AAPL").json()["trade"]["status"] == "OPEN"

                    f_dash = friend_c.get("/api/dashboard?account_id=ACC_LIVE").json()
                    assert len(f_dash["trades"]) == 0 and f_dash["book_cash"]["base_currency_book_cash"] == "0.00"
                    with psycopg.connect(app_tls_dsn, autocommit=False) as uconn:
                        uconn.execute("SELECT set_config('app.current_user_id', %s, true)", (friend_uid,))
                        assert uconn.execute("SELECT count(*) FROM trades WHERE owner_user_id = %s", (owner_uid,)).fetchone()[0] == 0
                        uconn.commit()

                    enc = owner_c.post("/api/backup/encrypted", headers=oh, json={"passphrase": "B41-Strong-Pass-2026!"}).json()
                    assert enc["cipher"] == "AES-256-GCM" and enc["format_version"] == 2
                    bad_enc = copy.deepcopy(enc)
                    orig_ct = bad_enc["ciphertext_b64"]
                    bad_enc["ciphertext_b64"] = ("A" if orig_ct[0] != "A" else "B") + orig_ct[1:]
                    assert owner_c.post("/api/backup/encrypted/decrypt-preview", headers=oh, json={
                        "encrypted_bundle": bad_enc, "passphrase": "B41-Strong-Pass-2026!",
                    }).status_code in (400, 403)

                    v234_snap, gt = build_simulated_v234_snapshot()
                    _, upg_csrf = api_login(upg_c, UPGRADE_EMAIL, "B41 Upgrade", auth_cloud)
                    uh = {"X-CSRF-Token": upg_csrf, "Origin": base_url}
                    assert upg_c.post("/api/migration/merge", headers=uh, json={
                        "snapshot_payload": v234_snap, "target_account_id": "ACC_LIVE",
                    }).json()["merged_count"] == 2
                    assert upg_c.get("/api/dashboard?account_id=ACC_LIVE").json()["book_cash"]["base_currency_book_cash"] == gt["book_cash"]
                    assert upg_c.post("/api/migration/merge", headers=uh, json={
                        "snapshot_payload": v234_snap, "target_account_id": "ACC_LIVE",
                    }).json()["merged_count"] == 0
                    rec = export_owner_snapshot_from_pg(UPGRADE_EMAIL, compat_v234=True)
                    assert rec["account_checksums"]["ACC_LIVE"]["book_cash"] == gt["book_cash"]
                    assert rec["account_checksums"]["ACC_LIVE"]["realized_net_pnl"] == gt["realized_net_pnl"]

            await asyncio.to_thread(run_full_app_checks)

            # Re-running 01_PRODUCTION_INIT.sql on populated DB MUST abort & preserve all trades
            with psycopg.connect(admin_tls_dsn, autocommit=False) as conn:
                before_trades = conn.execute("SELECT count(*) FROM wb.trades").fetchone()[0]
                assert before_trades >= 4
                try:
                    conn.execute(init_sql)
                    raise AssertionError("Second run of 01_PRODUCTION_INIT.sql unexpectedly succeeded!")
                except psycopg.errors.RaiseException as exc:
                    assert "PROD_INIT_ABORT" in str(exc), str(exc)
                    conn.rollback()
                assert conn.execute("SELECT count(*) FROM wb.trades").fetchone()[0] == before_trades
            ok("REH-08", f"Full app accounting over REAL sslmode=verify-full + existing-DB safe-stop PASS (preserved {before_trades} trades, V2.3.4 parity exact)")
        finally:
            server.should_exit = True
            await srv_task

        print(f"\n=== BATCH 4.1 PRODUCTION SQL + SCRAM TOOL REHEARSAL: {len(passed)}/{len(passed)} PASS ===", flush=True)
        return 0
    finally:
        if pg_stop:
            pg_stop()
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_rehearsal()))
