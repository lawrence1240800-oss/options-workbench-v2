"""V2.4.0 Unified Deduplication, Idempotency, Durable Sync Versioning, Safe Migration & Encrypted Backup.

Shared across Manual Entry, AI Assisted Entry, CSV Import, and JSON Restore/Migration.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from .db import SCHEMA_VERSION
from .importer import export_versioned_json
from .ledger import close_trade, open_trade
from .money import ZERO, d, format_utc, now_utc, parse_iso_to_utc, q2


class ConflictError(ValueError):
    """HTTP 409 Conflict (idempotency mismatch, duplicate fill, or concurrent version conflict)."""

    def __init__(self, message: str, detail_payload: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.detail_payload = detail_payload or {}


def _iso_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def is_reliable_broker_exec_id(exec_id: Optional[str]) -> bool:
    """LOCAL_... and SYNTH_... are NOT reliable broker execution IDs."""
    if not exec_id:
        return False
    s = str(exec_id).strip()
    if not s:
        return False
    up = s.upper()
    if up.startswith("LOCAL_") or up.startswith("SYNTH_") or up.startswith("MANUAL_"):
        return False
    return True


def canonical_json_hash(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def normalize_legs_signature(legs: List[Dict[str, Any]], symbol: str = "") -> str:
    """Canonical sorted signature across legs (independent of input leg order)."""
    parts = []
    for l in legs or []:
        sym = str(l.get("symbol") or symbol or "").strip().upper()
        ac = str(l.get("asset_class") or "OPTION").strip().upper()
        exp = str(l.get("expiry") or "").strip()
        right = str(l.get("right") or "").strip().upper()
        side = str(l.get("side") or "").strip().upper()
        strike = str(q2(l.get("strike") or ZERO)) if l.get("strike") not in (None, "") else ""
        ratio = str(q2(l.get("ratio") or "1"))
        mult = str(q2(l.get("multiplier") or ("1" if ac == "STOCK" else "100")))
        parts.append(f"{sym}|{ac}|{exp}|{right}|{strike}|{side}|{ratio}|{mult}")
    parts.sort()
    return ";".join(parts)


def compute_execution_fingerprint(
    *,
    symbol: str,
    action: str,
    net_type: str,
    price: Any,
    sets: Any,
    multiplier: Any,
    total_fees: Any,
    executed_at: Optional[str],
    legs: List[Dict[str, Any]],
) -> str:
    """Canonical UTC + legs + economics fingerprint for detecting duplicates when reliable broker ID is absent."""
    utc_dt = parse_iso_to_utc(executed_at) if executed_at else now_utc()
    # Normalize to UTC minute (or date if midnight date-only) so timezone aliases (EST/EDT/UTC) match identically!
    utc_bucket = utc_dt.strftime("%Y-%m-%dT%H:%M")
    payload = {
        "utc_bucket": utc_bucket,
        "symbol": str(symbol or "").strip().upper(),
        "action": str(action or "OPEN").strip().upper(),
        "net_type": str(net_type or "CREDIT").strip().upper(),
        "price": str(q2(price)),
        "sets": str(q2(sets)),
        "multiplier": str(q2(multiplier)),
        "total_fees": str(q2(total_fees)),
        "legs": normalize_legs_signature(legs, symbol=symbol),
    }
    return canonical_json_hash(payload)


def find_duplicate_or_similar_execution(
    ledger_conn: sqlite3.Connection,
    *,
    account_id: str,
    broker: str,
    broker_execution_id: Optional[str],
    symbol: str,
    action: str,
    net_type: str,
    price: Any,
    sets: Any,
    multiplier: Any,
    total_fees: Any,
    executed_at: Optional[str],
    legs: List[Dict[str, Any]],
    _inputs=None,
) -> Dict[str, Any]:
    """Unified dedup check across Manual, Assisted, CSV, and JSON migration."""
    # 1. Reliable broker execution ID check (exact dedup)
    if is_reliable_broker_exec_id(broker_execution_id):
        existing = ledger_conn.execute(
            """
            SELECT e.*, t.status AS trade_status
            FROM executions e
            LEFT JOIN trades t ON t.id = e.trade_id
            WHERE e.account_id = ? AND e.broker_execution_id = ? AND e.is_void = 0
            LIMIT 1
            """,
            (account_id, str(broker_execution_id).strip()),
        ).fetchone()
        if existing:
            return {
                "classification": "EXACT_DUPLICATE",
                "reason": f"已有相同可靠成交編號（{broker_execution_id}），已阻止重複入帳",
                "matched_execution_id": existing["id"],
                "matched_trade_id": existing["trade_id"],
                "existing_summary": {
                    "trade_id": existing["trade_id"],
                    "symbol": existing["symbol"],
                    "action": existing["action"],
                    "qty": existing["qty"],
                    "price": existing["price"],
                    "total_fees": existing["total_fees"],
                    "executed_at_utc": existing["executed_at_utc"],
                    "broker_execution_id": existing["broker_execution_id"],
                },
            }

    # 2. Content fingerprint check (for LOCAL_... / missing broker ID / cross-source re-imports)
    target_fp = compute_execution_fingerprint(
        symbol=symbol,
        action=action,
        net_type=net_type,
        price=price,
        sets=sets,
        multiplier=multiplier,
        total_fees=total_fees,
        executed_at=executed_at,
        legs=legs,
    )
    target_utc_date = (parse_iso_to_utc(executed_at) if executed_at else now_utc()).strftime("%Y-%m-%d")
    target_legs_sig = normalize_legs_signature(legs, symbol=symbol)

    if _inputs is not None:
        candidates = _inputs["candidates"]
    else:
        candidates = ledger_conn.execute(
            """
            SELECT * FROM executions
            WHERE account_id = ? AND symbol = ? AND action = ? AND is_void = 0
            ORDER BY executed_at_utc DESC
            """,
            (account_id, str(symbol or "").strip().upper(), str(action or "OPEN").strip().upper()),
        ).fetchall()

    for ex in candidates:
        # If BOTH incoming and existing have DIFFERENT reliable broker execution IDs, they are legitimately distinct fills!
        if is_reliable_broker_exec_id(broker_execution_id) and is_reliable_broker_exec_id(ex["broker_execution_id"]):
            if str(broker_execution_id).strip() != str(ex["broker_execution_id"]).strip():
                continue

        ex_legs_rows = (ex["match_legs"] or []) if _inputs is not None else ledger_conn.execute(
            "SELECT * FROM contract_legs WHERE trade_id = ? ORDER BY leg_index",
            (ex["trade_id"],),
        ).fetchall()
        ex_legs = [dict(r) for r in ex_legs_rows]
        ex_fp = compute_execution_fingerprint(
            symbol=ex["symbol"],
            action=ex["action"],
            net_type=ex["net_type"],
            price=ex["price"],
            sets=ex["qty"],
            multiplier=ex["multiplier"],
            total_fees=ex["total_fees"],
            executed_at=ex["executed_at_utc"],
            legs=ex_legs,
        )
        ex_utc_date = parse_iso_to_utc(ex["executed_at_utc"]).strftime("%Y-%m-%d")
        ex_legs_sig = normalize_legs_signature(ex_legs, symbol=ex["symbol"])

        same_economics = (
            ex["net_type"] == str(net_type or "CREDIT").strip().upper()
            and q2(ex["price"]) == q2(price)
            and q2(ex["qty"]) == q2(sets)
            and q2(ex["multiplier"]) == q2(multiplier)
            and q2(ex["total_fees"]) == q2(total_fees)
        )
        # If incoming has a verified reliable broker execution ID that did NOT match any existing execution,
        # only flag against an unidentified/LOCAL_ record if the exact UTC minute + economics match;
        # distinct reliable broker execution IDs are ALWAYS accepted as separate fills.
        if is_reliable_broker_exec_id(broker_execution_id):
            if ex_fp == target_fp and not is_reliable_broker_exec_id(ex["broker_execution_id"]):
                return {
                    "classification": "SUSPECT_DUPLICATE",
                    "reason": "現有帳本已有同分鐘同結構之手動／LOCAL_ 紀錄，請確認此券商成交編號是否為同一筆或獨立成交",
                    "matched_execution_id": ex["id"],
                    "matched_trade_id": ex["trade_id"],
                }
            continue

        if ex_fp == target_fp or (same_economics and ex_utc_date == target_utc_date and (not target_legs_sig or not ex_legs_sig or ex_legs_sig == target_legs_sig)):
            return {
                "classification": "SUSPECT_DUPLICATE",
                "reason": "偵測到與現有帳本高度一致的交易（相同標的、到期、四腿結構、組數、收付、價格、費用與日期；LOCAL_ 編號不等於券商真實成交編號），預設不重複新增",
                "matched_execution_id": ex["id"],
                "matched_trade_id": ex["trade_id"],
                "existing_summary": {
                    "trade_id": ex["trade_id"],
                    "symbol": ex["symbol"],
                    "action": ex["action"],
                    "qty": ex["qty"],
                    "price": ex["price"],
                    "total_fees": ex["total_fees"],
                    "executed_at_utc": ex["executed_at_utc"],
                    "broker_execution_id": ex["broker_execution_id"],
                    "source": ex["source"],
                },
            }

    return {"classification": "NEW", "reason": None, "matched_execution_id": None, "matched_trade_id": None}


# ---------- Idempotency Keys ----------

def lookup_idempotency(
    auth_conn: sqlite3.Connection,
    owner_user_id: str,
    account_id: str,
    idem_key: Optional[str],
    request_hash: str,
    *, _inputs=None,
) -> Optional[Dict[str, Any]]:
    """Return cached response for exact replay, or raise ConflictError if same key carries different payload."""
    if not idem_key:
        return None
    row = _inputs["receipt"] if _inputs is not None else auth_conn.execute(
        """
        SELECT * FROM idempotency_keys
        WHERE owner_user_id = ? AND account_id = ? AND idem_key = ?
        """,
        (owner_user_id, account_id, idem_key),
    ).fetchone()
    if not row:
        return None
    if row["request_hash"] != request_hash:
        raise ConflictError("同一個 Idempotency Key 不可用於不同交易內容，已拒絕覆寫")
    saved = json.loads(row["response_json"] or "{}")
    saved["idempotent_replay"] = True
    return saved


def save_idempotency(
    auth_conn: sqlite3.Connection,
    owner_user_id: str,
    account_id: str,
    idem_key: Optional[str],
    request_hash: str,
    trade_id: Optional[str],
    response_payload: Dict[str, Any],
) -> None:
    if not idem_key:
        return
    auth_conn.execute(
        """
        INSERT OR REPLACE INTO idempotency_keys (
            owner_user_id, account_id, idem_key, request_hash, status, trade_id, response_json, created_at
        ) VALUES (?, ?, ?, ?, 'COMMITTED', ?, ?, ?)
        """,
        (
            owner_user_id,
            account_id,
            idem_key,
            request_hash,
            trade_id,
            json.dumps(response_payload, ensure_ascii=False, default=str),
            _iso_now(),
        ),
    )
    auth_conn.commit()


# ---------- Durable DB-Backed Ledger Versioning & Cross-Device Sync ----------

def bump_ledger_version(
    auth_conn: sqlite3.Connection,
    owner_user_id: str,
    account_id: str,
    event_type: str,
    trade_id: Optional[str] = None,
    summary: Optional[Dict[str, Any]] = None,
    *, _inputs=None,
) -> Dict[str, Any]:
    """Atomically increment durable account ledger version and log event for multi-process SSE/polling."""
    ts = _iso_now()
    if _inputs is not None:
        if auth_conn.manual_counts is None or auth_conn.owner != owner_user_id:
            raise ConflictError("帳本身份不符")
        version = _inputs["version"] + 1
        cursor = auth_conn.execute("""
            WITH added AS (
                INSERT INTO ledger_events (owner_user_id,account_id,version,event_type,trade_id,summary_json,created_at)
                VALUES (?,?,?,?,?,?,?) RETURNING id
            )
            INSERT INTO ledger_versions (owner_user_id,account_id,version,last_event_id,updated_at)
            SELECT ?,?,?,id,? FROM added
            ON CONFLICT (owner_user_id,account_id) DO UPDATE SET
                version=excluded.version,last_event_id=excluded.last_event_id,updated_at=excluded.updated_at
            WHERE ledger_versions.version=excluded.version-1
            """,(owner_user_id,account_id,version,event_type,trade_id,
                  json.dumps(summary or {},ensure_ascii=False,default=str),ts,
                  owner_user_id,account_id,version,ts))
        auth_conn.manual_counts.append(cursor)
        auth_conn.dirty = True
        auth_conn.events.add(account_id)
        return {"version":version}
    auth_conn.execute("BEGIN IMMEDIATE")
    try:
        row = auth_conn.execute(
            "SELECT version FROM ledger_versions WHERE owner_user_id = ? AND account_id = ?",
            (owner_user_id, account_id),
        ).fetchone()
        next_ver = (int(row["version"]) + 1) if row else 1
        cur = auth_conn.execute(
            """
            INSERT INTO ledger_events (owner_user_id, account_id, version, event_type, trade_id, summary_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (owner_user_id, account_id, next_ver, event_type, trade_id, json.dumps(summary or {}, ensure_ascii=False, default=str), ts),
        )
        ev_id = cur.lastrowid
        auth_conn.execute(
            """
            INSERT INTO ledger_versions (owner_user_id, account_id, version, last_event_id, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(owner_user_id, account_id) DO UPDATE SET
                version = excluded.version,
                last_event_id = excluded.last_event_id,
                updated_at = excluded.updated_at
            """,
            (owner_user_id, account_id, next_ver, ev_id, ts),
        )
        auth_conn.commit()
        return {"owner_user_id": owner_user_id, "account_id": account_id, "version": next_ver, "event_id": ev_id, "updated_at": ts}
    except Exception:
        auth_conn.rollback()
        raise


def get_ledger_version(auth_conn: sqlite3.Connection, owner_user_id: str, account_id: str) -> Dict[str, Any]:
    row = auth_conn.execute(
        "SELECT version, last_event_id, updated_at FROM ledger_versions WHERE owner_user_id = ? AND account_id = ?",
        (owner_user_id, account_id),
    ).fetchone()
    if not row:
        return {"account_id": account_id, "version": 0, "last_event_id": 0, "updated_at": None}
    return {
        "account_id": account_id,
        "version": int(row["version"]),
        "last_event_id": int(row["last_event_id"] or 0),
        "updated_at": row["updated_at"],
    }


def get_ledger_events_since(
    auth_conn: sqlite3.Connection,
    owner_user_id: str,
    account_id: str,
    since_version: int,
) -> List[Dict[str, Any]]:
    rows = auth_conn.execute(
        """
        SELECT id, account_id, version, event_type, trade_id, summary_json, created_at
        FROM ledger_events
        WHERE owner_user_id = ? AND account_id = ? AND version > ?
        ORDER BY version ASC
        LIMIT 50
        """,
        (owner_user_id, account_id, since_version),
    ).fetchall()
    return [
        {
            "event_id": r["id"],
            "account_id": r["account_id"],
            "version": int(r["version"]),
            "event_type": r["event_type"],
            "trade_id": r["trade_id"],
            # Corrections carry private notes and both snapshots. Only history needs them.
            "summary": {} if r["event_type"]=="WORKBENCH_EDIT_241" else json.loads(r["summary_json"] or "{}"),
            "updated_at": r["created_at"],
        }
        for r in rows
    ]


# ---------- Legacy v1 decryption helpers only. V2 uses AES-GCM. ----------

def _derive_keys(passphrase: str, salt: bytes, iterations: int = 310000) -> Tuple[bytes, bytes]:
    km = hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, iterations, dklen=64)
    return km[:32], km[32:]


def _xor_keystream(enc_key: bytes, nonce: bytes, data: bytes) -> bytes:
    out = bytearray(len(data))
    block_idx = 0
    pos = 0
    while pos < len(data):
        ctr = block_idx.to_bytes(8, "big")
        ks = hmac.new(enc_key, nonce + ctr, hashlib.sha256).digest()
        chunk = data[pos : pos + 32]
        for i, b in enumerate(chunk):
            out[pos + i] = b ^ ks[i]
        pos += len(chunk)
        block_idx += 1
    return bytes(out)


_FORMAT="OPTIONS_WORKBENCH_ENCRYPTED_BACKUP"
_KDF="PBKDF2-HMAC-SHA256"
_ITER=600_000

def _key(password,salt):
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    from cryptography.hazmat.primitives import hashes
    return PBKDF2HMAC(algorithm=hashes.SHA256(),length=32,salt=salt,iterations=_ITER).derive(password.encode())

def _canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()

def create_encrypted_backup(ledger_conn,passphrase,owner_label="private"):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if not passphrase or len(passphrase)<8:raise ValueError("備份密碼至少需要 8 個字元")
    plain=_canonical(export_versioned_json(ledger_conn))
    salt=secrets.token_bytes(16)
    nonce=secrets.token_bytes(12)
    header=dict(format=_FORMAT,format_version=2,schema_version=SCHEMA_VERSION,created_at=_iso_now(),
                kdf=_KDF,iterations=_ITER,cipher='AES-256-GCM',
                salt_b64=base64.b64encode(salt).decode(),nonce_b64=base64.b64encode(nonce).decode())
    ciphertext=AESGCM(_key(passphrase,salt)).encrypt(nonce,plain,_canonical(header))
    return dict(header,ciphertext_b64=base64.b64encode(ciphertext).decode())

def decrypt_and_verify_backup(encrypted_bundle,passphrase):
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if not isinstance(encrypted_bundle,dict) or encrypted_bundle.get('format')!=_FORMAT or not passphrase:
        raise ValueError("無效備份或缺少密碼")
    header=encrypted_bundle.copy()
    if header.get('format_version')==1:
        if (header.get('iterations')!=310000 or header.get('cipher')!='HMAC-SHA256-CTR+EtM'
                or header.get('kdf')!=_KDF or not str(header.get('aad','')).startswith('wb-enc-v1|'+str(header.get('schema_version'))+'|')):
            raise ValueError("無效舊版備份")
        return _read_v1_only(header,passphrase)
    if (header.get('format_version')!=2 or header.get('iterations')!=_ITER or
        header.get('cipher')!='AES-256-GCM' or header.get('kdf')!=_KDF):
        raise ValueError("不支援此備份格式")
    try:
        ct=base64.b64decode(header.pop("ciphertext_b64"),validate=True)
        salt=base64.b64decode(header["salt_b64"],validate=True)
        nonce=base64.b64decode(header["nonce_b64"],validate=True)
        if len(nonce)!=12 or len(salt)!=16:raise ValueError
        data=AESGCM(_key(passphrase,salt)).decrypt(nonce,ct,_canonical(header))
        snapshot=json.loads(data)
        if snapshot['schema_version']!=header['schema_version']:raise ValueError
        return snapshot
    except (KeyError,TypeError,ValueError,InvalidTag) as exc:
        raise PermissionError("密碼錯誤或備份已損壞") from exc

# Read-only compatibility with archived V1 exports. No new V1 writer.
def _read_v1_only(encrypted_bundle: Dict[str, Any], passphrase: str) -> Dict[str, Any]:
    if not isinstance(encrypted_bundle, dict) or encrypted_bundle.get("format") != "OPTIONS_WORKBENCH_ENCRYPTED_BACKUP":
        raise ValueError("無效的加密備份檔案格式")
    if not passphrase:
        raise ValueError("請輸入解密密碼")
    try:
        salt = base64.b64decode(encrypted_bundle["salt_b64"])
        nonce = base64.b64decode(encrypted_bundle["nonce_b64"])
        ciphertext = base64.b64decode(encrypted_bundle["ciphertext_b64"])
        expected_mac = base64.b64decode(encrypted_bundle["mac_b64"])
        iterations = int(encrypted_bundle.get("iterations", 310000))
        aad = str(encrypted_bundle.get("aad", "")).encode("utf-8")
    except Exception as exc:
        raise ValueError("加密備份欄位損毀或格式錯誤") from exc

    enc_key, mac_key = _derive_keys(passphrase, salt, iterations)
    computed_mac = hmac.new(mac_key, aad + salt + nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(computed_mac, expected_mac):
        raise PermissionError("密碼錯誤或備份檔案已被篡改（MAC 校驗失敗）")

    plaintext = _xor_keystream(enc_key, nonce, ciphertext)
    if encrypted_bundle.get("plaintext_sha256") and hashlib.sha256(plaintext).hexdigest() != encrypted_bundle["plaintext_sha256"]:
        raise PermissionError("解密內容摘要不符（檔案可能已損毀）")
    return json.loads(plaintext.decode("utf-8"))


# ---------- Safe Non-Destructive Cloud Migration Merge ----------

def preview_safe_migration(
    ledger_conn: sqlite3.Connection,
    snapshot_payload: Dict[str, Any],
    target_account_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Preview non-destructive merge of legacy JSON snapshot into authenticated user's ledger.
    NEVER overwrites existing cloud ledger, NEVER accepts external owner_user_id, and warns if snapshot is DEMO-only!
    """
    if not isinstance(snapshot_payload,dict) or snapshot_payload.get("schema_version") not in ("2.3.4","2.4.0"):
        raise ValueError("只接受已驗收版本 2.3.4 或 2.4.0 的帳本")
    tables = snapshot_payload.get("tables")
    if not isinstance(tables, dict):
        raise ValueError("備份 JSON 缺少 tables 結構")

    in_trades = tables.get("trades") or []
    in_legs = tables.get("contract_legs") or []
    in_execs = tables.get("executions") or []
    in_pools = tables.get("capital_pools") or []

    legs_by_trade: Dict[str, List[Dict[str, Any]]] = {}
    for lg in in_legs:
        legs_by_trade.setdefault(lg.get("trade_id", ""), []).append(lg)

    # Detect DEMO-only seed file so owner never mistakes 2 DEMO sample trades for a LIVE backup!
    non_demo_trades = [t for t in in_trades if (t.get("account_id") != "ACC_DEMO" and (t.get("mode") or "").upper() != "DEMO")]
    demo_only_warning = None
    if len(in_trades) > 0 and len(non_demo_trades) == 0:
        demo_only_warning = "⚠️ 此檔案只包含 DEMO 範例交易，未含任何 LIVE／PAPER 真實紀錄（絕不可當作 LIVE 備份完成）！"

    preview_rows: List[Dict[str, Any]] = []
    counts = {"NEW": 0, "EXISTING": 0, "SUSPECT_DUPLICATE": 0, "CONFLICT": 0, "MISSING": 0}

    for tr in in_trades:
        if tr.get("account_id")=="ACC_DEMO" or tr.get("mode")=="DEMO":
            continue
        tid = tr.get("id", "")
        acc_id = target_account_id or tr.get("account_id") or "ACC_LIVE"
        if acc_id!=tr.get("account_id"):
            continue
        tr_legs = legs_by_trade.get(tid, [])
        tr_execs = [e for e in in_execs if e.get("trade_id") == tid and not e.get("is_void")]
        open_ex = next((e for e in tr_execs if (e.get("action") or "").upper() == "OPEN"), None)
        if not open_ex:
            counts["MISSING"] += 1
            preview_rows.append({"legacy_trade_id": tid, "account_id": acc_id, "symbol": tr.get("symbol"), "status": "MISSING", "reason": "缺少 OPEN 成交紀錄"})
            continue

        # Check if legacy trade ID already exists in target account
        ex_trade = ledger_conn.execute("SELECT id, account_id FROM trades WHERE id = ?", (tid,)).fetchone()
        if ex_trade:
            if ex_trade["account_id"] != acc_id:
                counts["CONFLICT"] += 1
                preview_rows.append({"legacy_trade_id": tid, "account_id": acc_id, "symbol": tr.get("symbol"), "status": "CONFLICT", "reason": f"交易編號 {tid} 已存在於不同戶口 {ex_trade['account_id']}"})
            else:
                counts["EXISTING"] += 1
                preview_rows.append({"legacy_trade_id": tid, "account_id": acc_id, "symbol": tr.get("symbol"), "status": "EXISTING", "reason": "雲端帳本已存在相同交易編號（跳過）"})
            continue

        dup = find_duplicate_or_similar_execution(
            ledger_conn,
            account_id=acc_id,
            broker=open_ex.get("broker") or "MANUAL",
            broker_execution_id=open_ex.get("broker_execution_id"),
            symbol=open_ex.get("symbol") or tr.get("symbol") or "",
            action="OPEN",
            net_type=open_ex.get("net_type") or "CREDIT",
            price=open_ex.get("price") or "0",
            sets=open_ex.get("qty") or "1",
            multiplier=open_ex.get("multiplier") or "100",
            total_fees=open_ex.get("total_fees") or "0",
            executed_at=open_ex.get("executed_at_utc"),
            legs=tr_legs,
        )
        if dup["classification"] == "EXACT_DUPLICATE":
            counts["EXISTING"] += 1
            preview_rows.append({"legacy_trade_id": tid, "account_id": acc_id, "symbol": tr.get("symbol"), "status": "EXISTING", "reason": dup["reason"], "matched_trade_id": dup["matched_trade_id"]})
        elif dup["classification"] == "SUSPECT_DUPLICATE":
            counts["SUSPECT_DUPLICATE"] += 1
            preview_rows.append({"legacy_trade_id": tid, "account_id": acc_id, "symbol": tr.get("symbol"), "status": "SUSPECT_DUPLICATE", "reason": dup["reason"], "matched_trade_id": dup["matched_trade_id"]})
        else:
            counts["NEW"] += 1
            preview_rows.append({
                "legacy_trade_id": tid,
                "account_id": acc_id,
                "symbol": tr.get("symbol"),
                "sets": open_ex.get("qty"),
                "price": open_ex.get("price"),
                "total_fees": open_ex.get("total_fees"),
                "events_count": len(tr_execs),
                "status": "NEW",
                "reason": "可安全合併新增（不覆蓋現有雲端帳本）",
            })

    return {
        "schema_version": snapshot_payload.get("schema_version"),
        "demo_only_warning": demo_only_warning,
        "counts": counts,
        "pools_in_file": len(in_pools),
        "rows": preview_rows,
    }


def commit_safe_migration(
    ledger_conn: sqlite3.Connection,
    snapshot_payload: Dict[str, Any],
    target_account_id: Optional[str] = None,
    allow_suspect_duplicates: bool = False,
) -> Dict[str, Any]:
    """Append verified, intact event histories only. No destructive restore or cross-mode mapping."""
    from .merge_history import merge_history
    preview=preview_safe_migration(ledger_conn,snapshot_payload,target_account_id)
    return merge_history(ledger_conn,snapshot_payload,preview,target_account_id)
