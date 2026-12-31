"""Private ledger changes on disposable loopback PostgreSQL, two Chromium viewports."""

import os, tempfile, threading, time, socket, sys
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests"), str(ROOT / "scripts")]
from run_batch3_pg_e2e import init_real_postgres
from backend import main, auth_cloud, pg_adapter as pg, capital, ledger
from backend.money import d
from test_manage241 import trade, ACC
from unittest.mock import patch


def start():
    sk = socket.socket()
    sk.bind(("127.0.0.1", 0))
    url = "http://127.0.0.1:" + str(sk.getsockname()[1])
    server = uvicorn.Server(uvicorn.Config(main.app, log_level="warning", lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sk]}, daemon=True)
    thread.start()
    for i in range(150):
        if server.started:
            break
        time.sleep(0.04)
    return url, server


def prep():
    email = "owner@example.invalid"
    with pg.transaction() as u:
        auth_cloud.request_email_otp(u, email)
    with pg.transaction() as u:
        sess, cookie = auth_cloud.verify_email_otp_and_create_session(
            u, email, auth_cloud.get_local_test_otp(email)
        )
        uid = sess["user"]["id"]
        u.scope("current_user_id", uid)
        auth_cloud.set_last_account_preference(u, uid, ACC)
        c = main._conn()
        pid = capital.create_capital_pool(c, ACC, "MOOMOO · 練習", d(10000), max_single_trade_amount=d(100))[
            "id"
        ]
        capital.create_capital_pool(c, ACC, "空白練習池", d(1000))
        tid = trade(c, pid)
        ledger.close_trade(
            c, tid, d(1), d("0.4"), "DEBIT", total_fees=d(1), executed_at="2026-01-20T14:00:00Z"
        )
    return cookie, pid, tid


def run():
    cookie, pid, tid = prep()
    url, server = start()
    errors = []
    with sync_playwright() as pl:
        browser = pl.chromium.launch(executable_path=os.getenv("WB_TEST_CHROME") or None, headless=True)

        def client(width):
            ctx = browser.new_context(
                viewport=dict(width=width, height=860), is_mobile=width < 500, has_touch=width < 500
            )
            ctx.add_cookies([dict(name=auth_cloud.SESSION_COOKIE_NAME, value=cookie, url=url)])
            p = ctx.new_page()
            p.set_default_timeout(6000)
            p.on("pageerror", lambda e: errors.append(str(e)))
            p.on(
                "response",
                lambda res: (
                    print(res.status, res.url.split("?")[0], flush=True) if res.status >= 400 else None
                ),
            )
            p.goto(url, wait_until="domcontentloaded")
            p.wait_for_selector("[data-wb=trade]")
            return p

        guest = browser.new_context()
        assert guest.request.get(url + "/api/manage241/history?account_id=" + ACC).status == 401
        guest.close()
        p = client(1365)
        assert p.request.post(url + "/api/manage241/change", headers={"Origin": url}, data={}).status == 403
        print("PASS guest and missing CSRF rejected", flush=True)
        mob = client(390)

        def purpose(page):
            page.fill("[name=reason241]", "按模擬成交單核對")
            page.click(".wb-form [type=submit]")
            page.wait_for_selector("[data-wb=apply]")

        def confirm(page):
            page.click("[data-wb=apply]")
            expect(page.locator("#modalBackdrop")).to_be_hidden(timeout=6000)

        p.click("[data-wb=trade]")
        p.fill("[name=fill0_price]", "1.20")
        p.fill("[name=fill0_total_fees]", "3.01")
        purpose(p)
        print(p.locator(".wb-review").inner_text(), flush=True)
        assert "77.49" in p.locator(".wb-review").inner_text()
        confirm(p)
        expect(mob.locator("#positionsContainer")).to_contain_text("77.49", timeout=12000)
        print("PASS two screens private session, price/fees and remote sync", flush=True)
        mob.locator("[data-wb=trade]").first.click()
        mob.fill(".wb-form [name=entry_reason]", "核對完成")
        mob.fill(".wb-form [name=tags]", "手動，待覆盤")
        assert mob.locator(".modal-dialog").evaluate("(x)=>x.scrollWidth<=x.clientWidth+1")
        purpose(mob)
        confirm(mob)
        expect(p.locator("#positionsContainer")).to_have_attribute("data-version", "2", timeout=12000)
        p.click("#tab-dashboard .wb-history")
        p.locator(".wb-panel summary").first.click()
        p.click("[data-wb=undo0]")
        purpose(p)
        confirm(p)
        expect(mob.locator("#positionsContainer")).to_have_attribute("data-version", "3", timeout=12000)
        print("PASS mobile metadata and undo", flush=True)
        mob.click("[data-mbn=more]")
        mob.click("[data-go-tab=capital]")
        mob.locator("[data-wb=pool]").first.click()
        assert mob.locator("[data-wb=remove]").count() == 0
        mob.fill(".wb-form [name=max_single_trade_amount]", "")
        mob.fill(".wb-form [name=max_single_trade_pct]", "1.5")
        mob.fill(".wb-form [name=initial_capital]", "12000")
        purpose(mob)
        assert "180.00" in mob.locator(".wb-review").inner_text()
        confirm(mob)
        expect(p.locator("#poolsList")).to_contain_text("180.00", timeout=12000)
        p.click("button[data-tab=capital]")
        p.locator("[data-wb=pool]").last.click()
        p.click("[data-wb=remove]")
        purpose(p)
        confirm(p)
        expect(mob.locator("#poolsList .pool-card")).to_have_count(1, timeout=12000)
        mob.click("#wbVault")
        mob.click("[data-wb=restore0]")
        purpose(mob)
        confirm(mob)
        expect(p.locator("#poolsList .pool-card")).to_have_count(2, timeout=12000)
        print("PASS mobile sizing, empty removal and restore", flush=True)
        p.click("button[data-tab=dashboard]")
        p.click("[data-wb=trade]")
        p.fill("[name=fill1_price]", "0.55")
        purpose(p)
        mob.locator("[data-wb=pool]").first.click()
        mob.fill(".wb-form [name=name]", "新模擬池")
        purpose(mob)
        confirm(mob)
        p.click("[data-wb=apply]")
        expect(p.locator(".wb-error")).to_contain_text("更新")
        assert not errors, errors
        print("PASS stale version rejected, no JS errors", flush=True)
        p.reload()
        p.click("button[data-tab=capital]")
        p.locator("details").filter(has=p.locator("#formCreatePool")).locator("summary").first.click()
        form = p.locator("#formCreatePool")
        form.locator("[name=name]").fill("Sample B")
        form.locator("[name=allocation_pct]").fill("50")
        form.locator("[name=cap_type]").select_option("pct")
        form.locator("[name=max_single_trade_amount]").fill("1")
        form.locator("[type=submit]").click()
        card = p.locator("#poolsList .pool-card").filter(has_text="Sample B")
        expect(card).to_contain_text("$50.00")
        p.click("#btnQuickOpenTrade")
        form = p.locator("#frmOpenTrade")
        form.locator("[name=pool_id]").select_option(label="Sample B")
        form.locator("[name=symbol]").fill("EXAMPLE")
        with p.expect_response(lambda r: r.url == url + "/api/trades") as trade_response:
            form.locator("[type=submit]").click()
        assert trade_response.value.status == 200, trade_response.value.status
        expect(p.locator("#modalBackdrop")).to_be_hidden()
        p.click("button[data-tab=dashboard]")
        p.locator(".pos-card").filter(has_text="EXAMPLE").locator("[data-wb=trade]").click()
        p.fill("[name=fill0_price]", "0.83")
        purpose(p)
        confirm(p)
        assert not errors, errors
        print("PASS new percentage pool, quick manual trade and price correction", flush=True)
        browser.close()
    server.should_exit = True


if __name__ == "__main__":
    with (
        tempfile.TemporaryDirectory() as td,
        patch.dict(
            os.environ,
            dict(
                WORKBENCH_ENV="isolated_test",
                WORKBENCH_PRIVATE_AUTH="true",
                WORKBENCH_STORAGE_BACKEND="postgres",
                WORKBENCH_PG_SCHEMA="wb",
                WB_TEST_CHROME=os.getenv("WB_TEST_CHROME", ""),
                WORKBENCH_AUTH_PROVIDER="local_test",
                WORKBENCH_TEST_OTP_SINK="1",
                WORKBENCH_OWNER_EMAIL="owner@example.invalid",
                WORKBENCH_INVITED_EMAILS="owner@example.invalid",
                WORKBENCH_SESSION_SECRET=os.urandom(32).hex(),
                WORKBENCH_DB_PATH=td + "/guest.db",
                WORKBENCH_USERS_DIR=td + "/users",
                WORKBENCH_AUTH_DB_PATH=td + "/auth.db",
                HOME=td,
                PATH=os.environ["PATH"],
            ),
            clear=True,
        ),
    ):
        stop, dsn = init_real_postgres(Path(td))
        os.environ["DATABASE_URL"] = dsn
        try:
            run()
        finally:
            stop()
