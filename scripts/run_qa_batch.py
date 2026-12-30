#!/usr/bin/env python3
"""Reusable deterministic QA & audit runner for Options Workbench V2.4.0.

Purpose:
- Offload repetitive environment audits, cleanup checks, regression tests,
  SHA-256 package integrity checks, and repo-vs-QA-package diff audits to a
  fast local Python script (zero AI tokens spent on repetitive checks).
- Strictly read-only toward Supabase/Render/GitHub/production/LIVE data.

Usage:
  .venv/bin/python scripts/run_qa_batch.py --all
  .venv/bin/python scripts/run_qa_batch.py --audit
  .venv/bin/python scripts/run_qa_batch.py --tests
  .venv/bin/python scripts/run_qa_batch.py --audit-16c3 /path/to/WB-Step16C3
  .venv/bin/python scripts/run_qa_batch.py --diff-16c3 /path/to/WB-Step16C3
"""

import argparse
import hashlib
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CHECK_PORTS = (3000, 8000, 8080, 8765, 18765, 5432)


def dir_size_bytes(path: Path) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for fn in files:
            fp = Path(root) / fn
            try:
                if not fp.is_symlink():
                    total += fp.stat().st_size
            except OSError:
                pass
    return total


def check_ports() -> dict:
    results = {}
    for port in CHECK_PORTS:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.2)
            results[port] = "IN_USE" if sock.connect_ex(("127.0.0.1", port)) == 0 else "FREE"
    return results


def audit_environment() -> int:
    print("=== [1] ENVIRONMENT & QA CLEANUP AUDIT ===")
    ports = check_ports()
    for port, state in ports.items():
        print(f"  127.0.0.1:{port:<5d} -> {state}")

    tmp_root = Path("/private/tmp")
    leftovers = sorted(
        p for p in tmp_root.iterdir()
        if p.name.startswith(("wb-step", "owqa-"))
    ) if tmp_root.exists() else []
    total_mb = 0.0
    print(f"  /private/tmp leftover wb-step*/owqa-* dirs: {len(leftovers)}")
    for p in leftovers:
        sz_mb = dir_size_bytes(p) / (1024 * 1024)
        total_mb += sz_mb
        inner_tmp = p / "tmp"
        inner_items = list(inner_tmp.iterdir()) if inner_tmp.is_dir() else []
        print(f"    - {p.name:<28s} {sz_mb:6.1f} MB | inner tmp items: {len(inner_items)}")
    if leftovers:
        print(f"  Total leftover /tmp QA cache size: {total_mb:.1f} MB (read-only audit; not deleted)")

    git_branch = subprocess.check_output(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=REPO_ROOT, text=True
    ).strip()
    git_head = subprocess.check_output(
        ["git", "rev-parse", "--short", "HEAD"], cwd=REPO_ROOT, text=True
    ).strip()
    git_status = subprocess.check_output(
        ["git", "status", "--porcelain"], cwd=REPO_ROOT, text=True
    ).splitlines()
    tracked_secrets = [
        line for line in subprocess.check_output(
            ["git", "ls-files"], cwd=REPO_ROOT, text=True
        ).splitlines()
        if line == ".env" or line.endswith(".key") or line.endswith(".pem") or line.endswith(".db")
    ]
    print(f"  Git branch: {git_branch} @ {git_head} | working tree changes: {len(git_status)}")
    print(f"  Tracked secret/DB files in git: {len(tracked_secrets)}")
    if tracked_secrets:
        print(f"  FAIL: unexpected tracked sensitive files: {tracked_secrets}")
        return 1
    print("  PASS: Environment & git secret guard clean.")
    return 0


def run_regression_tests() -> int:
    print("\n=== [2] OPTIONS WORKBENCH REGRESSION SUITE ===")
    py = REPO_ROOT / ".venv/bin/python"
    if not py.exists():
        py = Path(sys.executable)
    t0 = time.monotonic()
    proc = subprocess.run(
        [str(py), "-m", "unittest", "discover", "-s", "tests", "-v"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    elapsed = time.monotonic() - t0
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    m = re.search(r"Ran (\d+) tests in ([0-9.]+)s", combined)
    summary = m.group(0) if m else f"exit={proc.returncode}"
    status = "PASS" if proc.returncode == 0 else "FAIL"
    print(f"  [{status}] {summary} (wall {elapsed:.2f}s)")
    if proc.returncode != 0:
        print("\n".join(combined.splitlines()[-40:]))
        return proc.returncode
    return 0


def audit_step16c3(pkg_dir: Path) -> int:
    print(f"\n=== [3] STEP 16C3 PACKAGE INTEGRITY & SECURITY AUDIT ({pkg_dir}) ===")
    checks_file = pkg_dir / "CHECKS.txt"
    if not checks_file.is_file():
        print(f"  FAIL: Missing {checks_file}")
        return 1
    expected = {}
    for line in checks_file.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, rel = line.split("  ", 1)
        expected[rel] = digest

    mismatches = []
    for rel, digest in expected.items():
        fp = pkg_dir / rel
        if not fp.is_file() or fp.is_symlink():
            mismatches.append(f"MISSING/SYMLINK: {rel}")
            continue
        actual = hashlib.sha256(fp.read_bytes()).hexdigest()
        if actual != digest:
            mismatches.append(f"HASH_MISMATCH: {rel}")

    extra = []
    for fp in pkg_dir.rglob("*"):
        if fp.is_symlink():
            extra.append(f"SYMLINK: {fp.relative_to(pkg_dir)}")
        elif fp.is_file():
            rel = str(fp.relative_to(pkg_dir))
            if fp.name not in (".DS_Store", "CHECKS.txt") and rel not in expected:
                extra.append(rel)

    if mismatches or extra:
        print(f"  FAIL: checksum mismatches={len(mismatches)}, extra files={len(extra)}")
        for item in (mismatches + extra)[:10]:
            print(f"    - {item}")
        return 1
    print(f"  PASS: All {len(expected)} files match CHECKS.txt SHA-256 with 0 extra files.")

    # Static security invariant checks
    bridge_py = (pkg_dir / "qa/bridge.py").read_text(encoding="utf-8")
    qr_js = (pkg_dir / "qa/qr.js").read_text(encoding="utf-8")
    check_sql = (pkg_dir / "Check-16C-Status.sql.txt").read_text(encoding="utf-8")
    cleanup_sql = (pkg_dir / "Cleanup.sql.txt").read_text(encoding="utf-8")

    invariants = [
        ("restore_url root-only", "data['restore_url']=self.origins[1]+'/'" in bridge_py),
        ("qr.js restore rejects hash & non-https", "restore ? (u.hash!==''||u.protocol!=='https:')" in qr_js),
        ("bridge.py enforces CSP header", "'Content-Security-Policy':" in bridge_py),
        ("bridge.py enforces 401 when unsigned", "if not signed or (i and self.device!=peer):return Response(status_code=401)" in bridge_py),
        ("Check-16C-Status checks 24 forced-RLS tables", "relrowsecurity AND relforcerowsecurity)=24" in check_sql),
        ("Cleanup.sql avoids CASCADE (uses RESTRICT)", "DROP SCHEMA %I RESTRICT" in cleanup_sql and "CASCADE" not in cleanup_sql),
    ]
    failed = 0
    for label, ok in invariants:
        print(f"  [{'PASS' if ok else 'FAIL'}] {label}")
        if not ok:
            failed += 1
    return 1 if failed else 0


def diff_against_16c3(pkg_dir: Path) -> int:
    print(f"\n=== [4] REPO vs STEP 16C3 MODULE DELTA ({REPO_ROOT.name} vs {pkg_dir.name}) ===")
    for sub in ("backend", "frontend"):
        repo_sub = REPO_ROOT / sub
        pkg_sub = pkg_dir / sub
        if not pkg_sub.is_dir():
            continue
        pkg_files = {str(p.relative_to(pkg_sub)): p for p in pkg_sub.rglob("*") if p.is_file() and "__pycache__" not in p.parts}
        repo_files = {str(p.relative_to(repo_sub)): p for p in repo_sub.rglob("*") if p.is_file() and "__pycache__" not in p.parts}
        only_pkg = sorted(set(pkg_files) - set(repo_files))
        only_repo = sorted(set(repo_files) - set(pkg_files))
        differ = []
        same = 0
        for rel in sorted(set(pkg_files) & set(repo_files)):
            if pkg_files[rel].read_bytes() != repo_files[rel].read_bytes():
                differ.append(rel)
            else:
                same += 1
        print(f"  [{sub}/] identical={same}, differ={len(differ)}, only_in_16C3={len(only_pkg)}, only_in_repo={len(only_repo)}")
        for rel in only_pkg:
            print(f"    + ONLY IN 16C3: {sub}/{rel}")
        for rel in differ:
            print(f"    ~ MODIFIED:     {sub}/{rel}")
        for rel in only_repo:
            print(f"    - ONLY IN REPO: {sub}/{rel}")

    repo_pg_adapter = REPO_ROOT / "backend/pg_adapter.py"
    if repo_pg_adapter.is_file():
        repo_text = repo_pg_adapter.read_text(encoding="utf-8")
        if "_begin_standard_rls_tx" in repo_text:
            print("  [PASS] Repo backend/pg_adapter.py generalized (_begin_standard_rls_tx + begin_15e compat).")
        elif "begin_15e" in repo_text:
            print("  [NOTE] Repo backend/pg_adapter.py still requires QA-only `raw.begin_15e()`.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Options Workbench V2.4.0 QA Batch Runner")
    parser.add_argument("--all", action="store_true", help="Run environment audit + regression tests")
    parser.add_argument("--audit", action="store_true", help="Audit local ports, /tmp leftovers, and git secrets")
    parser.add_argument("--tests", action="store_true", help="Run full unittest regression suite")
    parser.add_argument("--audit-16c3", type=Path, help="Verify Step 16C3 CHECKS.txt SHA-256 and security invariants")
    parser.add_argument("--diff-16c3", type=Path, help="Report module delta between repo and Step 16C3")
    args = parser.parse_args()

    if not any((args.all, args.audit, args.tests, args.audit_16c3, args.diff_16c3)):
        args.all = True

    rc = 0
    if args.all or args.audit:
        rc |= audit_environment()
    if args.all or args.tests:
        rc |= run_regression_tests()
    if args.audit_16c3:
        rc |= audit_step16c3(args.audit_16c3)
    if args.diff_16c3:
        rc |= diff_against_16c3(args.diff_16c3)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
