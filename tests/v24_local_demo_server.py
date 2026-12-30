"""Isolated Local-Only V2.4.0 Dual-Browser Acceptance Test Server (NO production edits).

Runs `backend.main.app` on `http://127.0.0.1:8767` with:
- Isolated `/tmp/wb_v24_browser_test/` auth DB & per-user private ledger DBs (NEVER touches `data/workbench.db`!)
- `WORKBENCH_PRIVATE_AUTH=true`, `WORKBENCH_AUTH_PROVIDER=local_test` (explicitly NOT cloud Supabase auth)
- Owner: `owner.test@example.com`, Invited member: `friend.test@example.com`
- Adds ONE test-only helper route `GET /__v24_test_otp__?email=...` strictly inside this test wrapper
  so local browser automation can complete the real Email OTP UI modal without external SMTP.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs

TEST_ROOT = Path(tempfile.gettempdir()) / "wb_v24_browser_test"
if "--keep-db" not in sys.argv and TEST_ROOT.exists():
    shutil.rmtree(TEST_ROOT, ignore_errors=True)
TEST_ROOT.mkdir(parents=True, exist_ok=True)

os.environ["WORKBENCH_PRIVATE_AUTH"] = "true"
os.environ["WORKBENCH_AUTH_PROVIDER"] = "local_test"
os.environ["WORKBENCH_TEST_OTP_SINK"] = "1"
os.environ["WORKBENCH_OWNER_EMAIL"] = "owner.test@example.com"
os.environ["WORKBENCH_INVITED_EMAILS"] = "owner.test@example.com,friend.test@example.com"
os.environ["WORKBENCH_AUTH_DB_PATH"] = str(TEST_ROOT / "auth_control.db")
os.environ["WORKBENCH_USERS_DIR"] = str(TEST_ROOT / "private_ledgers")
os.environ["WORKBENCH_DB_PATH"] = str(TEST_ROOT / "guest_demo.db")
os.environ["WORKBENCH_STORAGE_BACKEND"] = "sqlite_isolated"
os.environ["WORKBENCH_SESSION_SECRET"] = "local-browser-test-only-secret"

import uvicorn  # noqa: E402
from backend.auth_cloud import get_local_test_otp  # noqa: E402
from backend.main import app as real_app  # noqa: E402


async def v24_test_asgi(scope, receive, send):
    if scope["type"] == "http" and scope.get("path") == "/__v24_test_otp__":
        qs = parse_qs(scope.get("query_string", b"").decode("utf-8"))
        email = (qs.get("email") or [""])[0]
        code = get_local_test_otp(email)
        body = json.dumps({"email": email, "code": code}).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"application/json"), (b"cache-control", b"no-store")],
        })
        await send({"type": "http.response.body", "body": body})
        return
    await real_app(scope, receive, send)


if __name__ == "__main__":
    uvicorn.run(v24_test_asgi, host="127.0.0.1", port=8767, log_level="warning")
