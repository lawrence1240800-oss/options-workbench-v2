"""V2.4.0 Private Invite-Only Email OTP Auth, Revocable Sessions, CSRF & Owner Isolation.

Security Guarantees:
- Invite-only: NEVER auto-creates public accounts and NEVER makes first login owner.
  Owner email is explicitly configured via `WORKBENCH_OWNER_EMAIL` + allowlist `WORKBENCH_INVITED_EMAILS`.
- Supports:
  1. `supabase` provider: real Supabase Auth `/auth/v1/otp` (`create_user: false`) & `/auth/v1/verify` (`type: email`).
  2. `local_test` provider: isolated local test provider (clearly reported as `is_cloud_auth: false` so it is
     NEVER misrepresented as real cloud Supabase login), enforcing real 6-digit OTP expiry & retry rate limits
     (while `supabase` provider expects 8-digit email OTPs).
- Same-origin backend holds session state; browser receives ONLY opaque `HttpOnly` session cookie + CSRF token.
- Supports idle + absolute session expiry, device listing, revoking other devices, and full logout.
- Every private ledger is strictly keyed by verified immutable `user_id` (NEVER client-supplied email/owner_id/workspace_id).
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from . import pg_adapter as pg

from .db import PROJECT_ROOT

AUTH_SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS app_users (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('owner', 'member')),
    is_invited INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS otp_challenges (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    code_hash TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    expires_at TEXT NOT NULL,
    consumed_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_otp_email ON otp_challenges(email, created_at);

CREATE TABLE IF NOT EXISTS otp_rate_limits (
    email TEXT PRIMARY KEY,
    request_count INTEGER NOT NULL DEFAULT 0,
    window_start TEXT NOT NULL,
    locked_until TEXT
);

CREATE TABLE IF NOT EXISTS user_sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    csrf_token TEXT NOT NULL,
    device_label TEXT NOT NULL DEFAULT 'Unknown Device',
    user_agent_hash TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    idle_expires_at TEXT NOT NULL,
    absolute_expires_at TEXT NOT NULL,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON user_sessions(user_id);

CREATE TABLE IF NOT EXISTS user_preferences (
    user_id TEXT PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
    last_account_id TEXT NOT NULL DEFAULT 'ACC_LIVE',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ledger_versions (
    owner_user_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 0,
    last_event_id INTEGER,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_user_id, account_id)
);

CREATE TABLE IF NOT EXISTS ledger_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_user_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    trade_id TEXT,
    summary_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_le_owner_acc_ver ON ledger_events(owner_user_id, account_id, version);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    owner_user_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    idem_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'COMMITTED',
    trade_id TEXT,
    response_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner_user_id, account_id, idem_key)
);

CREATE TABLE IF NOT EXISTS assisted_entry_requests (
    id TEXT PRIMARY KEY,
    pairing_code_hash TEXT NOT NULL UNIQUE,
    origin_session_hash TEXT NOT NULL,
    verification_phrase TEXT NOT NULL,
    payload_json TEXT,
    payload_hash TEXT NOT NULL,
    payload_version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL CHECK (
        status IN ('DRAFT_PENDING', 'PAIRING_CLAIMED', 'ORIGIN_CONFIRMED', 'APPROVED_COMMITTED', 'REJECTED', 'EXPIRED')
    ),
    claimed_by_user_id TEXT,
    target_account_id TEXT,
    committed_trade_id TEXT,
    committed_qty TEXT,
    committed_at TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_assist_expires ON assisted_entry_requests(expires_at);
"""

SESSION_COOKIE_NAME = "wb_session_id"
ASSIST_ORIGIN_COOKIE_NAME = "wb_assist_origin"

# In-memory test-only OTP sink (populated ONLY when WORKBENCH_AUTH_PROVIDER=local_test AND WORKBENCH_TEST_OTP_SINK=1)
_LOCAL_TEST_LAST_OTP: Dict[str, str] = {}


class OtpRateLimitError(PermissionError):
    """Raised when OTP requests exceed the security rate limit window."""

    def __init__(self, message: str, retry_after_seconds: int = 900) -> None:
        super().__init__(message)
        self.retry_after_seconds = max(1, int(retry_after_seconds))


def _now_dt() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso(val: str) -> datetime:
    return datetime.fromisoformat(val.replace("Z", "+00:00"))


def _sha256(val: str) -> str:
    secret_pepper = os.environ.get("WORKBENCH_SESSION_SECRET", "local-dev-ephemeral-pepper")
    return hmac.new(secret_pepper.encode("utf-8"), val.encode("utf-8"), hashlib.sha256).hexdigest()


def is_private_auth_enabled() -> bool:
    return os.environ.get("WORKBENCH_PRIVATE_AUTH", "").strip().lower() in ("1", "true", "yes")


def get_auth_provider() -> str:
    prov = os.environ.get("WORKBENCH_AUTH_PROVIDER", "").strip().lower()
    if prov in ("supabase", "local_test"):
        return prov
    if os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_ANON_KEY"):
        return "supabase"
    return "local_test"


def get_otp_digit_length(provider: Optional[str] = None) -> int:
    """Return expected email OTP digit length: 8 for Supabase production, 6 for local_test."""
    prov = provider or get_auth_provider()
    return 8 if prov == "supabase" else 6


def get_auth_db_path() -> Path:
    custom = os.environ.get("WORKBENCH_AUTH_DB_PATH", "").strip()
    if custom:
        return Path(custom)
    return PROJECT_ROOT / "data" / "v24_auth_control.db"


def get_user_ledger_db_path(user_id: str) -> Path:
    """Resolve isolated per-user durable ledger DB path (strictly by verified immutable user_id)."""
    safe_uid = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:32]
    custom_dir = os.environ.get("WORKBENCH_USERS_DIR", "").strip()
    base = Path(custom_dir) if custom_dir else (PROJECT_ROOT / "data" / "private_ledgers")
    base.mkdir(parents=True, exist_ok=True)
    return base / f"user_{safe_uid}.db"


def init_auth_db(db_path: Optional[Path] = None) -> sqlite3.Connection:
    pg.check_config()
    if pg.is_postgres_backend_enabled():
        return pg.current()
    path = db_path or get_auth_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.executescript(AUTH_SCHEMA_SQL)
    conn.commit()
    return conn


def _configured_owner_and_invites() -> Tuple[str, set]:
    owner = os.environ.get("WORKBENCH_OWNER_EMAIL", "").strip().lower()
    raw_inv = os.environ.get("WORKBENCH_INVITED_EMAILS", "").strip()
    invites = {e.strip().lower() for e in raw_inv.split(",") if e.strip()}
    if owner:
        invites.add(owner)
    return owner, invites


def ensure_invited_user(conn: sqlite3.Connection, email: str, external_user_id: Optional[str] = None) -> Dict[str, Any]:
    """Strictly enforce invite-only access and pre-configured owner role (NEVER first-login-is-owner)."""
    norm_email = (email or "").strip().lower()
    if not norm_email or "@" not in norm_email:
        raise ValueError("請輸入有效電郵地址")
    owner_email, invited_set = _configured_owner_and_invites()
    if not invited_set:
        raise PermissionError("系統尚未設定受控邀請名單（WORKBENCH_OWNER_EMAIL），禁止自動建戶")
    if norm_email not in invited_set:
        raise PermissionError("此電郵未在私人邀請名單內，禁止公開自動建立帳戶")

    if isinstance(conn, pg.PgUnit):
        conn.scope('login_email', norm_email)
    role = "owner" if (owner_email and norm_email == owner_email) else "member"
    existing = conn.execute("SELECT * FROM app_users WHERE email = ?", (norm_email,)).fetchone()
    if existing:
        if not existing['is_invited'] or (external_user_id and existing['id'] != external_user_id):
            raise PermissionError('帳戶身份需要重新核對')
        if isinstance(conn, pg.PgUnit):
            conn.scope('current_user_id',existing['id'])
        if existing["role"] != role:
            conn.execute("UPDATE app_users SET role = ? WHERE id = ?", (role, existing["id"]))
            conn.commit()
        return dict(conn.execute("SELECT * FROM app_users WHERE id = ?", (existing["id"],)).fetchone())

    uid = external_user_id or f"usr_{hashlib.sha256(norm_email.encode('utf-8')).hexdigest()[:20]}"
    if isinstance(conn, pg.PgUnit):
        conn.scope('current_user_id',uid)
    ts = _iso(_now_dt())
    conn.execute(
        "INSERT INTO app_users (id, email, role, is_invited, created_at) VALUES (?, ?, ?, 1, ?)",
        (uid, norm_email, role, ts),
    )
    conn.execute(
        "INSERT OR IGNORE INTO user_preferences (user_id, last_account_id, updated_at) VALUES (?, 'ACC_LIVE', ?)",
        (uid, ts),
    )
    conn.commit()
    return dict(conn.execute("SELECT * FROM app_users WHERE id = ?", (uid,)).fetchone())


def _check_otp_rate_limit(conn: sqlite3.Connection, email: str) -> None:
    now = _now_dt()
    otp_digits = get_otp_digit_length()
    row = conn.execute("SELECT * FROM otp_rate_limits WHERE email = ?", (email,)).fetchone()
    if row:
        if row["locked_until"] and _parse_iso(row["locked_until"]) > now:
            remaining = max(1, int((_parse_iso(row["locked_until"]) - now).total_seconds()))
            raise OtpRateLimitError(
                f"嘗試次數過多，請稍後再申請驗證碼（如你已有有效 {otp_digits} 位驗證碼，可直接點「已有驗證碼」輸入登入）",
                retry_after_seconds=remaining,
            )
        win_start = _parse_iso(row["window_start"])
        if now - win_start > timedelta(minutes=15):
            conn.execute(
                "UPDATE otp_rate_limits SET request_count = 1, window_start = ?, locked_until = NULL WHERE email = ?",
                (_iso(now), email),
            )
        else:
            new_cnt = int(row["request_count"]) + 1
            if new_cnt > 5:
                lock_until = _iso(now + timedelta(minutes=15))
                conn.execute(
                    "UPDATE otp_rate_limits SET request_count = ?, locked_until = ? WHERE email = ?",
                    (new_cnt, lock_until, email),
                )
                conn.commit()
                raise OtpRateLimitError(
                    f"驗證碼發送過於頻繁，已暫時限流 15 分鐘（如你已有有效 {otp_digits} 位驗證碼，可直接點「已有驗證碼」輸入登入）",
                    retry_after_seconds=15 * 60,
                )
            conn.execute("UPDATE otp_rate_limits SET request_count = ? WHERE email = ?", (new_cnt, email))
    else:
        conn.execute(
            "INSERT INTO otp_rate_limits (email, request_count, window_start, locked_until) VALUES (?, 1, ?, NULL)",
            (email, _iso(now)),
        )
    conn.commit()


def request_email_otp(conn: sqlite3.Connection, email: str) -> Dict[str, Any]:
    """Request an email OTP (8-digit on Supabase, 6-digit on local_test; strict invite-only + rate limited)."""
    norm_email = (email or "").strip().lower()
    pg.check_config()
    if norm_email not in _configured_owner_and_invites()[1]:
        raise PermissionError('此電郵未獲邀請')
    if isinstance(conn,pg.PgUnit):
        conn.lock('login:'+norm_email)
        conn.scope('login_email',norm_email)
    _check_otp_rate_limit(conn, norm_email)

    resend_cooldown = max(15, int(os.environ.get("WORKBENCH_OTP_RESEND_COOLDOWN_SECONDS", "60")))
    ttl_sec = int(os.environ.get("WORKBENCH_OTP_TTL_SECONDS", "300"))
    provider = get_auth_provider()
    otp_digits = get_otp_digit_length(provider)
    if provider == "supabase":
        supa_url = os.environ.get("SUPABASE_URL", "").rstrip("/")
        supa_key = os.environ.get("SUPABASE_ANON_KEY", "")
        if not supa_url or not supa_key:
            raise RuntimeError("尚未設定 SUPABASE_URL / SUPABASE_ANON_KEY")
        resp = requests.post(
            f"{supa_url}/auth/v1/otp",
            headers={"apikey": supa_key, "Content-Type": "application/json"},
            json={"email": norm_email, "create_user": False},
            timeout=10,allow_redirects=False,
        )
        if resp.status_code == 429:
            raise OtpRateLimitError(
                f"電郵服務暫時限流，請稍後再申請（如你已有有效 {otp_digits} 位驗證碼，可直接於下方輸入登入）",
                retry_after_seconds=resend_cooldown,
            )
        if not 200 <= resp.status_code < 300:
            raise RuntimeError(f"Supabase 寄送驗證碼失敗（HTTP {resp.status_code}）")
        return {
            "sent": True,
            "provider": "supabase",
            "is_cloud_auth": True,
            "otp_length": otp_digits,
            "expires_in_seconds": ttl_sec,
            "resend_cooldown_seconds": resend_cooldown,
            "message": f"{otp_digits} 位一次性電郵驗證碼已寄出，請於本瀏覽器／PWA 內輸入。",
        }

    conn.execute("UPDATE otp_challenges SET consumed_at=? WHERE email=? AND consumed_at IS NULL",(_iso(_now_dt()),norm_email))
    # local_test provider (for local automated/browser testing ONLY; never claims real cloud auth)
    code = f"{secrets.randbelow(1000000):06d}"
    now = _now_dt()
    exp = now + timedelta(seconds=ttl_sec)
    cid = f"otp_{secrets.token_hex(8)}"
    conn.execute(
        "INSERT INTO otp_challenges (id, email, code_hash, attempts, max_attempts, expires_at, created_at) VALUES (?, ?, ?, 0, 5, ?, ?)",
        (cid, norm_email, _sha256(f"{norm_email}:{code}"), _iso(exp), _iso(now)),
    )
    conn.commit()
    if os.environ.get("WORKBENCH_TEST_OTP_SINK", "") == "1":
        _LOCAL_TEST_LAST_OTP[norm_email] = code
    return {
        "sent": True,
        "provider": "local_test",
        "is_cloud_auth": False,
        "otp_length": otp_digits,
        "expires_in_seconds": ttl_sec,
        "resend_cooldown_seconds": resend_cooldown,
        "message": f"本機測試 {otp_digits} 位驗證碼已產生（僅供隔離測試，非真實 Supabase 雲端發信）。",
    }


def get_local_test_otp(email: str) -> Optional[str]:
    """Strictly test-only helper when WORKBENCH_AUTH_PROVIDER=local_test & WORKBENCH_TEST_OTP_SINK=1."""
    if get_auth_provider() != "local_test" or os.environ.get("WORKBENCH_TEST_OTP_SINK", "") != "1":
        return None
    return _LOCAL_TEST_LAST_OTP.get((email or "").strip().lower())


def verify_email_otp_and_create_session(
    conn: sqlite3.Connection,
    email: str,
    code: str,
    device_label: str = "Web Browser",
    user_agent: str = "",
) -> Tuple[Dict[str, Any], str]:
    """Verify OTP and create revocable same-origin backend session. Returns (session_info, raw_session_token)."""
    norm_email = (email or "").strip().lower()
    norm_code = (code or "").strip()
    provider = get_auth_provider()
    otp_digits = get_otp_digit_length(provider)
    if not norm_code or not re.fullmatch(r"[0-9]+", norm_code) or len(norm_code) != otp_digits:
        raise ValueError(f"請輸入完整 {otp_digits} 位數字一次性驗證碼")

    pg.check_config()
    if norm_email not in _configured_owner_and_invites()[1]:
        raise PermissionError('此電郵未獲邀請')
    if isinstance(conn,pg.PgUnit):
        conn.lock('login:'+norm_email)
        conn.scope('login_email',norm_email)

    if provider == "supabase":
        supa_url = os.environ.get("SUPABASE_URL", "").rstrip("/")
        supa_key = os.environ.get("SUPABASE_ANON_KEY", "")
        resp = requests.post(
            f"{supa_url}/auth/v1/verify",
            headers={"apikey": supa_key, "Content-Type": "application/json"},
            json={"email": norm_email, "token": norm_code, "type": "email"},
            timeout=10,allow_redirects=False,
        )
        if not 200 <= resp.status_code < 300:
            raise PermissionError("驗證碼無效或已過期")
        body = resp.json()
        supa_uid = (body.get("user") or {}).get("id")
        if str((body.get("user") or {}).get("email","")).strip().lower()!=norm_email or not supa_uid or supa_uid=='__demo__': 
            raise PermissionError("Supabase 驗證回傳缺少不可變 user ID")
        user = ensure_invited_user(conn, norm_email, external_user_id=str(supa_uid))
    else:
        row = conn.execute(
            """
            SELECT * FROM otp_challenges
            WHERE email = ? AND consumed_at IS NULL
            ORDER BY created_at DESC LIMIT 1
            """,
            (norm_email,),
        ).fetchone()
        if not row:
            raise PermissionError("找不到有效驗證碼，請重新申請")
        now = _now_dt()
        if _parse_iso(row["expires_at"]) <= now:
            conn.execute("UPDATE otp_challenges SET consumed_at = ? WHERE id = ?", (_iso(now), row["id"]))
            conn.commit()
            raise PermissionError("驗證碼已過期，請重新申請")
        if int(row["attempts"]) >= int(row["max_attempts"]):
            raise PermissionError("驗證碼錯誤次數已達上限，請重新申請")
        expected_hash = row["code_hash"]
        got_hash = _sha256(f"{norm_email}:{norm_code}")
        if not hmac.compare_digest(expected_hash, got_hash):
            conn.execute("UPDATE otp_challenges SET attempts = attempts + 1 WHERE id = ?", (row["id"],))
            conn.commit()
            raise PermissionError("驗證碼錯誤，請核對後再試")
        cur = conn.execute(
            "UPDATE otp_challenges SET consumed_at = ? WHERE id = ? AND consumed_at IS NULL",
            (_iso(now), row["id"]),
        )
        conn.commit()
        if cur.rowcount != 1:
            raise PermissionError("找不到有效驗證碼，請重新申請")

        user=ensure_invited_user(conn,norm_email)

    return issue_session(conn, user, provider, device_label, user_agent)


def issue_session(conn, user, provider, device_label, user_agent):
    # Create revocable session
    raw_token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(24)
    sid = f"sess_{secrets.token_hex(8)}"
    now = _now_dt()
    idle_hours = int(os.environ.get("WORKBENCH_SESSION_IDLE_HOURS", "12"))
    abs_days = int(os.environ.get("WORKBENCH_SESSION_ABSOLUTE_DAYS", "14"))
    idle_exp = now + timedelta(hours=idle_hours)
    abs_exp = now + timedelta(days=abs_days)
    clean_label = (device_label or "Web Browser").strip()[:80]
    ua_hash = hashlib.sha256((user_agent or "").encode("utf-8")).hexdigest()[:16]

    conn.execute(
        """
        INSERT INTO user_sessions (
            id, user_id, token_hash, csrf_token, device_label, user_agent_hash,
            created_at, last_seen_at, idle_expires_at, absolute_expires_at, revoked_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
        """,
        (sid, user["id"], _sha256(raw_token), csrf_token, clean_label, ua_hash, _iso(now), _iso(now), _iso(idle_exp), _iso(abs_exp)),
    )
    conn.commit()

    pref = conn.execute("SELECT last_account_id FROM user_preferences WHERE user_id = ?", (user["id"],)).fetchone()
    return (
        {
            "authenticated": True,
            "provider": provider,
            "is_cloud_auth": provider == "supabase",
            "session_id": sid,
            "csrf_token": csrf_token,
            "user": {"id": user["id"], "email": user["email"], "role": user["role"]},
            "last_account_id": pref["last_account_id"] if pref else "ACC_LIVE",
        },
        raw_token,
    )


def resolve_session(conn: sqlite3.Connection, raw_token: Optional[str], touch=True, lock=False) -> Optional[Dict[str, Any]]:
    """Validate revocable session cookie against idle & absolute expiry; returns None if invalid/revoked."""
    if not raw_token:
        return None
    if isinstance(conn,pg.PgUnit):
        row = conn.session_row(_sha256(raw_token),lock)
    else:
        row = conn.execute(
            """
            SELECT s.*, u.email, u.role, u.is_invited, p.last_account_id
            FROM user_sessions s
            JOIN app_users u ON u.id = s.user_id
            LEFT JOIN user_preferences p ON p.user_id=s.user_id
            WHERE s.token_hash = ?
            """,
            (_sha256(raw_token),),
        ).fetchone()
    if not row:
        return None
    if not row['is_invited'] or row['email'] not in _configured_owner_and_invites()[1]:return None
    if row["revoked_at"] is not None:
        return None
    now = _now_dt()
    if _parse_iso(row["idle_expires_at"]) <= now or _parse_iso(row["absolute_expires_at"]) <= now:
        conn.execute("UPDATE user_sessions SET revoked_at = ? WHERE id = ?", (_iso(now), row["id"]))
        conn.commit()
        return None

    # Slide idle window cleanly (never beyond absolute_expires_at)
    idle_hours = int(os.environ.get("WORKBENCH_SESSION_IDLE_HOURS", "12"))
    next_idle = min(_parse_iso(row["absolute_expires_at"]), now + timedelta(hours=idle_hours))
    if touch: conn.execute(
        "UPDATE user_sessions SET last_seen_at = ?, idle_expires_at = ? WHERE id = ?",
        (_iso(now), _iso(next_idle), row["id"]),
    )
    conn.commit()
    return {
        "session_id": row["id"],
        "user_id": row["user_id"],
        "email": row["email"],
        "role": row["role"],
        "csrf_token": row["csrf_token"],
        "device_label": row["device_label"],
        "last_account_id": row["last_account_id"] or "ACC_LIVE",
    }


def list_user_sessions(conn: sqlite3.Connection, user_id: str, current_session_id: str) -> List[Dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT id, device_label, created_at, last_seen_at, idle_expires_at, absolute_expires_at, revoked_at
        FROM user_sessions
        WHERE user_id = ? AND revoked_at IS NULL
        ORDER BY last_seen_at DESC
        """,
        (user_id,),
    ).fetchall()
    return [
        {
            "session_id": r["id"],
            "device_label": r["device_label"],
            "is_current": r["id"] == current_session_id,
            "created_at": r["created_at"],
            "last_seen_at": r["last_seen_at"],
            "idle_expires_at": r["idle_expires_at"],
            "absolute_expires_at": r["absolute_expires_at"],
        }
        for r in rows
    ]


def revoke_session(conn: sqlite3.Connection, user_id: str, session_id: str) -> bool:
    cur = conn.execute(
        "UPDATE user_sessions SET revoked_at = ? WHERE id = ? AND user_id = ? AND revoked_at IS NULL",
        (_iso(_now_dt()), session_id, user_id),
    )
    conn.commit()
    return cur.rowcount > 0


def revoke_other_sessions(conn: sqlite3.Connection, user_id: str, keep_session_id: str) -> int:
    cur = conn.execute(
        "UPDATE user_sessions SET revoked_at = ? WHERE user_id = ? AND id != ? AND revoked_at IS NULL",
        (_iso(_now_dt()), user_id, keep_session_id),
    )
    conn.commit()
    return cur.rowcount


def set_last_account_preference(conn: sqlite3.Connection, user_id: str, account_id: str) -> None:
    conn.execute(
        """
        INSERT INTO user_preferences (user_id, last_account_id, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET last_account_id = excluded.last_account_id, updated_at = excluded.updated_at
        """,
        (user_id, account_id, _iso(_now_dt())),
    )
    conn.commit()
