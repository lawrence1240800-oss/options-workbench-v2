#!/usr/bin/env python3
"""One-Click Real iPhone Acceptance Launcher for the FULL Options Workbench V2.4.1 App.

Key guarantees:
- Runs the REAL latest main project (`backend.main:app` + full `frontend/` with ADR-008
  Privacy Shield, SSE->HTTP polling fallback, AI Assisted Entry, AES-256-GCM backup).
- Zero SQL pasting by the user: automatically creates a disposable local PostgreSQL 16
  cluster with `migrations/001_v2_4_0_postgres_rls.sql` (24 forced-RLS tables + restricted
  `wb_app_user` NOBYPASSRLS role) and generalized `pg_adapter._begin_standard_rls_tx()`.
- Synthetic isolated test data ONLY (`owner.test@example.com`, `friend.test@example.com`).
  NEVER touches real LIVE data, real Supabase, Render, GitHub, or real emails.
- NEVER opens an external Cloudflare Quick Tunnel without explicit interactive `YES TUNNEL`
  confirmation (and verifies both `.tgz` and binary SHA-256 of cloudflared 2026.12.2).
- Auto-stops after 20 minutes or on Control+C and deletes all temporary files/DBs.

Usage:
  --self-test   : Local preflight only (no external tunnel, no cloudflared download, exits 0)
  (interactive) : Preflight + explicit YES TUNNEL prompt -> opens temporary HTTPS URL + Mac helper QR/OTP page
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import platform
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import httpx
import psycopg
import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse

OWNER_EMAIL = "owner.test@example.com"
FRIEND_EMAIL = "friend.test@example.com"

# Official Cloudflare cloudflared 2026.12.2 macOS hashes (same verified release as Step 16C3)
CLOUDFLARED_VER = "2026.12.2"
CLOUDFLARED_ASSETS = {
    "arm64": (
        f"https://github.com/cloudflare/cloudflared/releases/download/{CLOUDFLARED_VER}/cloudflared-darwin-arm64.tgz",
        "9a01239dc2fbdb1af4b7ea7230db612069ae2e6a2ca4466ee70e18b04b7156e3",
        "fc141a98e7ea45a691b9c5b72fde614b1e5f17bf4ae3e499084a8da6d6595082",
    ),
    "x86_64": (
        f"https://github.com/cloudflare/cloudflared/releases/download/{CLOUDFLARED_VER}/cloudflared-darwin-amd64.tgz",
        "f64432dc7b116f78f70853900cc2bb2fd8bc2d9b38acd704b23dcdce2cacfa97",
        "9baf2bba0c2d8e7cf4e78e7a452cd69a045d4c02d4b46e2267d2bb8e5230bbe7",
    ),
}


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        assert port not in (3000, 8765, 18765)
        return port


def init_disposable_pg(pg_root: Path):
    pg_bin = Path(sysconfig.get_path("purelib")) / "pgserver/pginstall/bin"
    assert (pg_bin / "initdb").exists(), "pgserver binaries not found"
    pg_port = pick_free_port()
    data_dir = pg_root / "data"
    log_file = pg_root / "pg.log"
    admin_pw = secrets.token_hex(20)
    app_pw = secrets.token_hex(20)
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
        )

    def stop_pg() -> None:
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
    try:
        admin_dsn = f"postgresql://wb_admin:{admin_pw}@127.0.0.1:{pg_port}/postgres?sslmode=disable"
        migration_sql = (REPO_ROOT / "migrations/001_v2_4_0_postgres_rls.sql").read_text(encoding="utf-8")
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(
                f"CREATE ROLE wb_app_user LOGIN PASSWORD '{app_pw}' "
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS NOREPLICATION"
            )
        with psycopg.connect(admin_dsn, autocommit=False) as conn:
            conn.execute(migration_sql)
            conn.execute("GRANT USAGE ON SCHEMA wb TO wb_app_user")
            conn.execute("GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA wb TO wb_app_user")
            conn.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA wb TO wb_app_user")
            conn.commit()
        app_dsn = f"postgresql://wb_app_user:{app_pw}@127.0.0.1:{pg_port}/postgres?sslmode=disable"
        return stop_pg, app_dsn
    except Exception:
        stop_pg()
        raise


def download_verified_cloudflared(dest_dir: Path) -> Path:
    arch = platform.machine()
    if arch not in CLOUDFLARED_ASSETS:
        raise RuntimeError(f"Unsupported architecture: {arch}")
    url, tgz_sha, bin_sha = CLOUDFLARED_ASSETS[arch]
    tgz_path = dest_dir / "cloudflared.tgz"
    bin_path = dest_dir / "cloudflared"
    subprocess.run(
        ["/usr/bin/curl", "-q", "--proto", "=https", "-L", "--fail", "--silent", "--show-error", "--output", str(tgz_path), url],
        check=True,
    )
    actual_tgz = hashlib.sha256(tgz_path.read_bytes()).hexdigest()
    if actual_tgz != tgz_sha:
        raise RuntimeError("STOP_RELAY_ARCHIVE_HASH")
    with tarfile.open(tgz_path, "r:gz") as tf:
        member = tf.getmember("cloudflared")
        with tf.extractfile(member) as src, bin_path.open("wb") as dst:
            shutil.copyfileobj(src, dst)
    actual_bin = hashlib.sha256(bin_path.read_bytes()).hexdigest()
    if actual_bin != bin_sha:
        raise RuntimeError("STOP_RELAY_BINARY_HASH")
    bin_path.chmod(0o700)
    return bin_path


def make_mac_helper_app(local_app_url: str, public_url: str, auth_cloud_mod):
    """Mac-only loopback helper page showing the temporary HTTPS link + live local_test OTP readout."""
    helper = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @helper.get("/otp-status")
    def otp_status():
        return JSONResponse({
            "owner_email": OWNER_EMAIL,
            "owner_otp": auth_cloud_mod.get_local_test_otp(OWNER_EMAIL) or "（尚未按發送驗證碼）",
            "friend_email": FRIEND_EMAIL,
            "friend_otp": auth_cloud_mod.get_local_test_otp(FRIEND_EMAIL) or "（尚未按發送驗證碼）",
        })

    @helper.get("/")
    def index():
        html = f"""<!doctype html>
<html lang="zh-HK"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Options Workbench V2.4.1 · 真機驗收控制台（只限 Mac）</title>
<style>
body{{font:15px/1.6 -apple-system,BlinkMacSystemFont,sans-serif;background:#0b111e;color:#e5eef8;max-width:740px;margin:24px auto;padding:0 16px}}
.card{{background:#131c2e;border:1px solid #26354d;border-radius:14px;padding:18px;margin-bottom:16px}}
code{{display:block;background:#09101d;border:1px solid #2d4669;padding:10px;border-radius:8px;font-size:15px;color:#38bdf8;word-break:break-all}}
.otp{{font-size:32px;letter-spacing:6px;font-weight:800;color:#4ade80;font-family:ui-monospace,monospace}}
a.btn{{display:inline-block;background:#0284c7;color:#fff;padding:10px 16px;border-radius:10px;text-decoration:none;font-weight:700;margin-top:8px}}
ol li{{margin-bottom:8px}}
</style></head><body>
<h1>📱 Options Workbench V2.4.1 真機驗收控制台</h1>
<div class="card">
  <strong>1. iPhone Safari（請關閉 Wi-Fi 用流動數據）打開此臨時 HTTPS 網址：</strong>
  <code>{public_url}</code>
  <p style="color:#94a3b8;font-size:13px;">※ 僅用模擬帳本與本機臨時 PostgreSQL 16（24 表強制 RLS）；不連正式站、不發真電郵、切勿分享此網址。</p>
  <strong>Mac 桌面請同時打開本機網址：</strong>
  <a class="btn" href="{local_app_url}" target="_blank">喺 Mac 打開 V2.4.1 桌面工作台</a>
</div>
<div class="card">
  <strong>2. 本機模擬一次性驗證碼（只在 Mac 顯示，每 1.5 秒自動刷新；每組有效 5 分鐘）：</strong>
  <div style="margin-top:8px;">主測試帳戶 <code>{OWNER_EMAIL}</code></div>
  <div id="ownerOtp" class="otp">讀取中…</div>
  <p style="color:#94a3b8;font-size:13px;margin:6px 0 0;">💡 提示：如 Mac 已有上方 6 位碼，iPhone 毋須重按發送——直接點「<strong>已有驗證碼，直接輸入</strong>」填此 6 位碼即可登入；即使申請受限，仍可輸入有效碼。</p>
  <div style="margin-top:10px;font-size:13px;color:#94a3b8;">隔離對照帳戶 <code>{FRIEND_EMAIL}</code>：<span id="friendOtp">—</span></div>
</div>
<div class="card">
  <strong>3. 建議 iPhone 真機 5 步驗收清單（全部使用完整主程式）：</strong>
  <ol>
    <li><strong>登入與同步</strong>：Mac 同 iPhone 均用 <code>{OWNER_EMAIL}</code> 登入（輸入上方 6 位碼）→ 核對 iPhone 顯示 <code>LIVE · 已同步</code> 且無左右滑動溢出。</li>
    <li><strong>跨裝置開平倉</strong>：Mac 新增模擬 XSP Iron Condor 4 組 → 核對 iPhone 自動出現；iPhone 平倉 1 組 → 核對 Mac 變餘 3 組。</li>
    <li><strong>ADR-008 私隱遮罩與黑畫面恢復</strong>：iPhone 向上掃返主畫面等 5 秒再返 Safari → 核對自動恢復；如暫斷線應見到安全「重試恢復畫面」遮罩（不洩漏私人數據）。</li>
    <li><strong>離線恢復</strong>：iPhone 開飛航模式 3 秒 → 切返主畫面再返 Safari → 見到離線遮罩 → 關飛航模式核對自動恢復。</li>
    <li><strong>登出與自動清理</strong>：按「登出此裝置」核對畫面清空，然後回 Mac Terminal 按 <strong>Control + C</strong> 自動關閉通道並清空臨時資料庫。</li>
  </ol>
</div>
<script>
async function poll(){{
  try{{
    const d = await (await fetch('/otp-status')).json();
    document.getElementById('ownerOtp').textContent = d.owner_otp;
    document.getElementById('friendOtp').textContent = d.friend_otp;
  }}catch(_){{}}
}}
poll(); setInterval(poll, 1500);
</script></body></html>"""
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    return helper


async def start_quick_tunnel(cf_bin: Path, app_port: int):
    proc = await asyncio.create_subprocess_exec(
        str(cf_bin), "tunnel", "--url", f"http://127.0.0.1:{app_port}", "--no-autoupdate",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    public_url = None
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        line_b = await asyncio.wait_for(proc.stdout.readline(), timeout=15)
        if not line_b:
            break
        line = line_b.decode("utf-8", errors="replace")
        m = re.search(r"(https://[a-z0-9-]+\.trycloudflare\.com)", line)
        if m:
            public_url = m.group(1)
            break
    if not public_url:
        proc.terminate()
        raise RuntimeError("STOP_TUNNEL_URL_TIMEOUT")
    return proc, public_url


async def main() -> int:
    self_test = "--self-test" in sys.argv
    tmp_root = Path(tempfile.mkdtemp(prefix="wb-iphone-v24-"))
    stop_pg = None
    tunnel_proc = None
    try:
        pg_dir = tmp_root / "pgdata"
        pg_dir.mkdir(mode=0o700)
        stop_pg, app_dsn = init_disposable_pg(pg_dir)

        os.environ["WORKBENCH_ENV"] = "isolated_test"
        os.environ["WORKBENCH_STORAGE_BACKEND"] = "postgres"
        os.environ["WORKBENCH_PRIVATE_AUTH"] = "true"
        os.environ["WORKBENCH_AUTH_PROVIDER"] = "local_test"
        os.environ["WORKBENCH_TEST_OTP_SINK"] = "1"
        os.environ["WORKBENCH_OWNER_EMAIL"] = OWNER_EMAIL
        os.environ["WORKBENCH_INVITED_EMAILS"] = f"{OWNER_EMAIL},{FRIEND_EMAIL}"
        os.environ["WORKBENCH_SESSION_SECRET"] = secrets.token_hex(32)
        os.environ["WORKBENCH_PG_SCHEMA"] = "wb"
        os.environ["DATABASE_URL"] = app_dsn

        from backend import auth_cloud, main as wb_main

        app_port = pick_free_port()
        local_url = f"http://127.0.0.1:{app_port}"
        app_server = uvicorn.Server(
            uvicorn.Config(wb_main.app, host="127.0.0.1", port=app_port, log_level="warning", access_log=False)
        )
        app_task = asyncio.create_task(app_server.serve())
        for _ in range(100):
            if app_server.started:
                break
            await asyncio.sleep(0.05)
        assert app_server.started

        # Local preflight check against REAL main app + REAL Postgres
        async with httpx.AsyncClient(base_url=local_url, trust_env=False, timeout=8) as c:
            h = (await c.get("/api/health")).raise_for_status().json()
            assert h["version"] == "2.4.1" and h["storage_backend"] == "postgres" and h["private_auth_enabled"]
            html = (await c.get("/")).raise_for_status().text
            assert 'id="v24PrivacyShield"' in html and 'id="btnV24ShieldRetry"' in html
            assert (await c.get("/api/dashboard?account_id=ACC_LIVE")).status_code == 401
        print("IPHONE_V24_LOCAL_READY • 主程式 V2.4.1 + ADR-008 私隱遮罩 + 本機 PostgreSQL 16 (24 表強制 RLS) 預檢通過", flush=True)

        if self_test or not sys.stdin.isatty():
            app_server.should_exit = True
            await app_task
            print("IPHONE_V24_SELF_TEST_OK • 未開啟外部通道，臨時資料庫已清理。", flush=True)
            return 0

        print("\n⚠️  下一步才會下載並核對 Cloudflare 官方 cloudflared 2026.12.2，開放短期公網 HTTPS 供 iPhone 測試。")
        print("全程只使用本機臨時模擬資料庫（不連 Supabase、不發真電郵、不觸碰真倉）。20 分鐘自動停止。")
        if input("確認開啟臨時 iPhone 測試通道請輸入 YES TUNNEL 再按 Return（其他輸入直接退出） > ").strip() != "YES TUNNEL":
            app_server.should_exit = True
            await app_task
            print("IPHONE_V24_CANCELLED • 未開啟外部通道，已清理。", flush=True)
            return 0

        cf_bin = download_verified_cloudflared(tmp_root)
        print("PASS • cloudflared 2026.12.2 壓縮檔與執行檔 SHA-256 雙重校驗通過", flush=True)
        tunnel_proc, public_url = await start_quick_tunnel(cf_bin, app_port)
        helper_port = pick_free_port()
        helper_url = f"http://127.0.0.1:{helper_port}/"
        helper_srv = uvicorn.Server(
            uvicorn.Config(make_mac_helper_app(local_url, public_url, auth_cloud), host="127.0.0.1", port=helper_port, log_level="error", access_log=False)
        )
        helper_task = asyncio.create_task(helper_srv.serve())
        for _ in range(80):
            if helper_srv.started:
                break
            await asyncio.sleep(0.05)

        print(f"\nIPHONE_V24_TUNNEL_READY")
        print(f"  iPhone 臨時 HTTPS 網址：{public_url}")
        print(f"  Mac 驗收控制台（含即時 OTP）：{helper_url}")
        print("  按 Control + C 立即關閉通道並清理所有臨時資料（最長 20 分鐘自動關閉）。\n", flush=True)
        try:
            subprocess.run(["/usr/bin/open", helper_url], check=False, timeout=5)
        except Exception:
            pass

        deadline = time.monotonic() + 1200
        try:
            while time.monotonic() < deadline and not app_task.done():
                await asyncio.sleep(0.5)
        finally:
            helper_srv.should_exit = True
            app_server.should_exit = True
            await asyncio.gather(helper_task, app_task, return_exceptions=True)
        return 0
    finally:
        if tunnel_proc is not None and tunnel_proc.returncode is None:
            tunnel_proc.terminate()
            try:
                await asyncio.wait_for(tunnel_proc.wait(), timeout=5)
            except Exception:
                tunnel_proc.kill()
        if stop_pg is not None:
            stop_pg()
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("\nIPHONE_V24_STOPPED • 通道與本機臨時資料庫已完全關閉及清理。", flush=True)
