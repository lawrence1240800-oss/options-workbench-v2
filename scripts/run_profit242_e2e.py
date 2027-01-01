"""Read-only estimate, quotes and theme persistence on disposable PostgreSQL."""
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright, expect
from run_manage241_e2e import auth_cloud, init_real_postgres, prep, start
from datetime import date, timedelta
import test_manage241


def run():
    with patch.object(test_manage241, "EXP", (date.today() + timedelta(days=60)).isoformat()):
        cookie, _, _ = prep()
    url, server = start()
    errors = []
    try:
        with sync_playwright() as pl:
            browser = pl.chromium.launch(executable_path=os.getenv("WB_TEST_CHROME") or None)
            ctx = browser.new_context(viewport=dict(width=390, height=850), is_mobile=True, has_touch=True)
            ctx.add_cookies([dict(name=auth_cloud.SESSION_COOKIE_NAME, value=cookie, url=url)])
            page = ctx.new_page()
            page.set_default_timeout(8000)
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.add_init_script("""const orig = window.setInterval;
                window.setInterval = (fn, ms, ...args) => {
                  if (fn.name === 'checkQuoteAge') window.ageTest = fn;
                  return orig.call(window, fn, ms, ...args);
                };""")
            page.emulate_media(color_scheme="light")
            page.goto(url)
            expect(page.locator("html")).to_have_attribute("data-theme", "dusk")
            expect(page.locator("#appearance")).to_have_value("dusk")
            expect(page.locator('meta[name="theme-color"]')).to_have_attribute("content", "#191e23")
            expect(page.locator("#kpiUnrealizedSub")).to_contain_text("未能估算")
            expect(page.locator("#kpiUnrealized")).to_have_text("—")
            view = page.locator(".tp-view")
            expect(view).to_contain_text("待報價")
            page.select_option("#appearance", "paper")
            page.reload()
            expect(page.locator("html")).to_have_attribute("data-theme", "paper")
            page.select_option("#appearance", "auto")
            page.reload()
            expect(page.locator("#appearance")).to_have_value("auto")
            expect(page.locator("html")).to_have_attribute("data-theme", "paper")
            page.emulate_media(color_scheme="dark")
            expect(page.locator("html")).to_have_attribute("data-theme", "dusk")
            page.emulate_media(color_scheme="light")
            expect(page.locator("html")).to_have_attribute("data-theme", "paper")
            expect(view).to_contain_text("待報價")
            print("PASS dusk default on light devices, manual and system preference persistence", flush=True)
            for scheme in ("paper", "dusk", "blue", "auto"):
                page.select_option("#appearance", scheme)
                for width in (320, 390, 1365):
                    page.set_viewport_size(dict(width=width, height=850))
                    assert view.evaluate("(e)=>e.scrollWidth<=e.clientWidth+1")
            page.set_viewport_size(dict(width=390, height=850))
            print("PASS theme persistence, 3 layouts, missing quote", flush=True)
            page.click(".act-quote")
            expect(page.locator("[name=mark_price]")).to_have_value("")
            page.fill("[name=mark_price]", "0.29")
            page.click("#frmQuote button")
            expect(view).to_contain_text("71.00%")
            expect(view).to_contain_text("已達 70%")
            expect(page.locator("#kpiUnrealized")).to_have_text("+$70.00")
            print("PASS single price and fee on partial position", flush=True)
            requests = []
            page.on("request", lambda r: requests.append(r.url) if r.method != "GET" else None)
            page.click(".act-estimate")
            expect(page.locator("#tpResult")).to_contain_text("未扣平倉費")
            page.fill("#tpFee", "1.25")
            expect(page.locator("#tpResult")).to_contain_text("+$68.75")
            page.click(".tp-presets button:last-child")
            expect(page.locator("#tpResult")).to_contain_text("+$77.75")
            page.fill("#tpCost", "-0.1")
            expect(page.locator("#tpResult")).not_to_contain_text("預計淨盈虧")
            page.click("#modalClose")
            assert not requests, requests
            print("PASS estimate, presets and no write requests", flush=True)
            page.click(".act-quote")
            page.select_option("#frmQuote select", "MID")
            page.fill("#frmQuote [name=bid]", "1.10")
            page.fill("#frmQuote [name=ask]", "1.00")
            page.click("#frmQuote button")
            expect(page.locator("#toast")).to_contain_text("買價不可")
            page.fill("#frmQuote [name=ask]", "1.30")
            page.click("#frmQuote button")
            expect(view).to_contain_text("浮虧")
            expect(view).to_contain_text("-20.00%")
            page.evaluate("""() => {
                const time = Date.now() + 16 * 60 * 1000;
                Date.now = () => time;
                window.ageTest();
            }""")
            expect(view).to_contain_text("報價已過期")
            expect(view).not_to_contain_text("浮虧")
            assert not errors, errors
            print("PASS bid/ask validation, loss and quote expiry", flush=True)
            browser.close()
    finally:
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
