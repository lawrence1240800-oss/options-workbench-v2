#!/usr/bin/env python3
"""Read-only disaster-recovery exporter for V2.4.0 PostgreSQL -> Versioned JSON Backup.

Use Case (Zero-Data-Loss Program Rollback):
If Render was rolled back from V2.4.0 to V2.3.4 BEFORE exporting new trades created
in V2.4.0, Supabase PostgreSQL (`wb` schema) still preserves 100% of your data.
This script connects read-only via the least-privilege `wb_app_user` role (Forced RLS),
exports your complete versioned JSON backup (identical 15-table format accepted by both
V2.3.4 restore and V2.4.0 safe merge), and writes it to a local file with 0600 perms.

Usage:
  DATABASE_URL='postgresql://wb_app_user.<ref>:<pw>@<host>:6543/postgres?sslmode=verify-full&sslrootcert=./prod-ca-2021.crt' \
  WORKBENCH_OWNER_EMAIL='you@example.com' \
  python3 scripts/export_pg_owner_backup.py --out ./v24_recovery_backup.json --compat-v234
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))


def export_owner_snapshot_from_pg(owner_email: str, compat_v234: bool = False) -> dict:
    """Export one owner's RLS-scoped ledger from PostgreSQL using least-privilege PgUnit."""
    from backend import pg_adapter as pg
    from backend.importer import export_versioned_json

    norm_email = (owner_email or "").strip().lower()
    if not norm_email or "@" not in norm_email:
        raise ValueError("請提供有效的 WORKBENCH_OWNER_EMAIL")

    with pg.transaction() as unit:
        unit.raw.execute("SET TRANSACTION READ ONLY")
        unit.scope("login_email", norm_email)
        user = unit.execute("SELECT id, email FROM app_users WHERE email = ?", (norm_email,)).fetchone()
        if not user:
            raise ValueError(f"在 PostgreSQL wb.app_users 找不到電郵：{norm_email}")
        unit.scope("current_user_id", user["id"])
        snap = export_versioned_json(unit)
        if compat_v234:
            # 15 core accounting tables are 100% schema-identical between V2.3.4 and V2.4.0.
            snap["schema_version"] = "2.3.4"
            snap["recovery_note"] = "Exported read-only from V2.4.0 PostgreSQL (compat schema_version=2.3.4)"
        return snap


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only V2.4.0 PostgreSQL owner backup exporter")
    parser.add_argument("--email", default=os.environ.get("WORKBENCH_OWNER_EMAIL", ""), help="Owner email in wb.app_users")
    parser.add_argument("--out", required=True, help="Output JSON file path (written with 0600 permissions)")
    parser.add_argument("--compat-v234", action="store_true", help="Stamp schema_version=2.3.4 for direct V2.3.4 restore")
    args = parser.parse_args()

    os.environ.setdefault("WORKBENCH_STORAGE_BACKEND", "postgres")
    os.environ.setdefault("WORKBENCH_PRIVATE_AUTH", "true")
    snap = export_owner_snapshot_from_pg(args.email, compat_v234=args.compat_v234)

    out_path = Path(args.out).expanduser().resolve()
    fd = os.open(str(out_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False, indent=2)

    live_trades = [t for t in snap["tables"].get("trades", []) if t.get("account_id") != "ACC_DEMO" and t.get("status") != "VOID"]
    print(
        f"OK: exported {len(live_trades)} non-DEMO active trades "
        f"(schema_version={snap['schema_version']}) -> {out_path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
