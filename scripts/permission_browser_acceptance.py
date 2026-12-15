"""三类角色浏览器验收：菜单、列表范围、猜档号、权限路由、Cookie 和仪表盘。"""
from pathlib import Path
import sqlite3
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:5184"
PASSWORD = "12345678"
OUT = ROOT / ".local" / "permission-audit"
DATABASE = ROOT / ".local" / "permission-acceptance" / "cases.sqlite3"
CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")


def login(context, username):
    page = context.new_page()
    page.goto(BASE + "/login")
    page.locator("#bond-username").fill(username)
    page.locator("#bond-password").fill(PASSWORD)
    page.get_by_role("button", name="登录").click()
    page.wait_for_url(BASE + "/")
    expect(page.get_by_role("heading", level=1)).to_contain_text("档案")
    return page


def body(page):
    return page.locator("body").inner_text()


def api(page, path, method="GET", payload=None):
    return page.evaluate("""async ({ path, method, payload }) => {
      const csrf = document.cookie.split(';').map(value => value.trim())
        .find(value => value.startsWith('bond_csrf_'))?.split('=').slice(1).join('=') || '';
      const response = await fetch(path, { method, credentials: 'same-origin',
        headers: method === 'GET' ? {} : { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
        body: payload === undefined || payload === null ? undefined : JSON.stringify(payload) });
      const data = await response.json().catch(() => null);
      return { status: response.status, data };
    }""", {"path": path, "method": method, "payload": payload})


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    evidence_batch_id = None
    with sqlite3.connect(DATABASE) as db:
        db.row_factory = sqlite3.Row
        document_ids = {row["case_no"]: row["id"] for row in db.execute(
            """SELECT d.id,c.case_no FROM documents d JOIN cases c ON c.case_no=d.case_no
               WHERE c.case_no IN ('USER-A','USER-B')""")}
        account_ids = {row["username"]: row["id"] for row in db.execute(
            """SELECT id,username FROM accounts
               WHERE username IN ('perm-user-a','perm-user-b','perm-boss-2')""")}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=str(CHROME), headless=True)
        super_context = browser.new_context(viewport={"width": 1440, "height": 960})
        super_page = login(super_context, "perm-boss")
        menu = super_page.locator(".bond-menu").inner_text()
        for text in ("仪表盘", "账号管理", "角色权限", "审计记录"):
            assert text in menu
        first_dashboard = {"value": True}
        def delay_dashboard(route):
            if first_dashboard["value"]:
                first_dashboard["value"] = False
                import time
                time.sleep(0.6)
            route.continue_()
        super_page.route("**/api/dashboard", delay_dashboard)
        super_page.goto(BASE + "/dashboard")
        expect(super_page.locator(".owner-skeleton")).to_be_visible()
        expect(super_page.get_by_role("heading", name="运营总览")).to_be_visible()
        expect(super_page.locator(".owner-metrics")).to_be_visible()
        super_page.get_by_role("button", name="刷新", exact=True).click()
        expect(super_page.locator(".owner-metrics")).to_be_visible()
        super_page.unroute("**/api/dashboard", delay_dashboard)
        layout = super_page.evaluate("""() => {
          const metrics = document.querySelector('.owner-metrics').getBoundingClientRect();
          return { width: innerWidth, scrollWidth: document.documentElement.scrollWidth,
                   metricsBottom: metrics.bottom, height: innerHeight };
        }""")
        assert layout["scrollWidth"] <= layout["width"] + 1
        assert layout["metricsBottom"] < layout["height"]
        super_page.screenshot(path=str(OUT / "superadmin-dashboard.png"), full_page=True)
        super_page.goto(BASE + "/accounts")
        expect(super_page.get_by_text("perm-user-a", exact=True).first).to_be_visible()
        accounts = body(super_page)
        assert all(name in accounts for name in ("perm-admin", "perm-user-a", "perm-boss", "perm-boss-2"))
        peer_row = super_page.locator("tr", has_text="perm-boss-2")
        expect(peer_row.locator("select")).to_have_count(0)
        peer_row.get_by_role("button", name="禁用", exact=True).click()
        expect(super_page.locator("tr", has_text="perm-boss-2")).to_contain_text("已禁用")
        super_page.locator("tr", has_text="perm-boss-2").get_by_role("button", name="启用", exact=True).click()
        expect(super_page.locator("tr", has_text="perm-boss-2")).to_contain_text("正常")
        peer_row = super_page.locator("tr", has_text="perm-boss-2")
        peer_row.get_by_role("button", name="重置密码", exact=True).click()
        super_page.locator(".el-dialog:visible").get_by_placeholder("新密码，8–128 位").fill(PASSWORD)
        super_page.get_by_role("button", name="确认重置", exact=True).click()
        for number in ("BOSS-A", "ADMIN-A", "USER-A", "USER-B"):
            super_page.goto(BASE + "/cases/" + number)
            expect(super_page.get_by_role("heading", level=1)).to_contain_text("BOSS" if number.startswith("BOSS") else "COMPANY")
        session_cookie = next(item for item in super_context.cookies() if item["name"].startswith("bond_recognition_"))
        assert session_cookie["httpOnly"] is True
        assert session_cookie["sameSite"] == "Lax"
        super_page.goto(BASE + "/accounts")
        expect(super_page.get_by_role("button", name="生成邀请码")).to_be_visible()
        super_page.get_by_role("button", name="生成邀请码").click()
        super_page.locator(".el-dialog:visible .el-select").click()
        super_page.locator(".el-select-dropdown:visible .el-select-dropdown__item", has_text="普通账号").click()
        super_page.get_by_role("button", name="生成", exact=True).click()
        expect(super_page.locator(".invite-code")).to_be_visible()
        invite_code = super_page.locator(".invite-code").inner_text()
        super_page.get_by_role("button", name="关闭", exact=True).click()
        super_page.get_by_role("button", name="生成邀请码").click()
        super_page.locator(".el-dialog:visible .el-select").click()
        super_page.locator(".el-select-dropdown:visible .el-select-dropdown__item", has_text="管理员").click()
        super_page.get_by_role("button", name="生成", exact=True).click()
        expect(super_page.locator(".invite-code")).to_be_visible()
        admin_invite_code = super_page.locator(".invite-code").inner_text()
        super_page.get_by_role("button", name="关闭", exact=True).click()

        admin_context = browser.new_context(viewport={"width": 1280, "height": 900})
        admin_page = login(admin_context, "perm-admin")
        expect(admin_page.get_by_text("USER-A", exact=True).first).to_be_visible()
        admin_body = body(admin_page)
        assert "USER-A" in admin_body and "USER-B" in admin_body and "ADMIN-A" in admin_body
        assert "BOSS-A" not in admin_body
        admin_page.goto(BASE + "/cases/BOSS-A")
        expect(admin_page.locator("body")).to_contain_text("档案不存在")
        admin_page.goto(BASE + "/accounts")
        expect(admin_page.get_by_text("perm-user-a", exact=True).first).to_be_visible()
        managed = body(admin_page)
        assert "perm-user-a" in managed and "perm-pending" in managed
        assert "perm-admin" not in managed and "perm-boss" not in managed
        super_detail = api(admin_page, f"/api/accounts/{account_ids['perm-boss-2']}")
        assert super_detail["status"] in (403, 404)
        admin_page.goto(BASE + "/dashboard")
        expect(admin_page.get_by_role("heading", name="无权访问")).to_be_visible()
        admin_page.screenshot(path=str(OUT / "admin-dashboard-403.png"), full_page=True)
        promoted = api(admin_page, f"/api/accounts/{account_ids['perm-user-a']}/role",
                       "POST", {"role": "admin"})
        self_status = promoted["status"]
        assert self_status in (403, 404)

        registered_name = "perm-new-" + uuid4().hex[:6]
        register_context = browser.new_context(viewport={"width": 1100, "height": 800})
        register_page = register_context.new_page()
        register_page.goto(BASE + "/register")
        register_page.locator("#register-invite").fill(invite_code)
        register_page.locator("#register-name").fill("新注册用户")
        register_page.locator("#register-username").fill(registered_name)
        register_page.locator("#register-password").fill(PASSWORD)
        register_page.locator("#register-confirm").fill(PASSWORD)
        register_page.get_by_role("button", name="提交审核").click()
        register_page.wait_for_url(BASE + "/pending?username=" + registered_name)
        expect(register_page.get_by_text("等待管理员审核")).to_be_visible()
        register_page.goto(BASE + "/login")
        register_page.locator("#bond-username").fill(registered_name)
        register_page.locator("#bond-password").fill(PASSWORD)
        register_page.get_by_role("button", name="登录").click()
        expect(register_page.get_by_text("账号待审核")).to_be_visible()
        admin_page.goto(BASE + "/accounts")
        row = admin_page.locator("tr", has_text=registered_name)
        expect(row).to_be_visible()
        row.get_by_role("button", name="审核通过").click()
        expect(admin_page.locator("tr", has_text=registered_name)).to_contain_text("正常")
        register_page.goto(BASE + "/login")
        register_page.locator("#bond-username").fill(registered_name)
        register_page.locator("#bond-password").fill(PASSWORD)
        register_page.get_by_role("button", name="登录").click()
        register_page.wait_for_url(BASE + "/")
        expect(register_page.locator("body")).to_contain_text("你还没有创建档案")
        register_context.close()

        admin_name = "perm-newadmin-" + uuid4().hex[:6]
        admin_register_context = browser.new_context(viewport={"width": 1100, "height": 800})
        admin_register_page = admin_register_context.new_page()
        admin_register_page.goto(BASE + "/register")
        admin_register_page.locator("#register-invite").fill(admin_invite_code)
        admin_register_page.locator("#register-name").fill("新管理员")
        admin_register_page.locator("#register-username").fill(admin_name)
        admin_register_page.locator("#register-password").fill(PASSWORD)
        admin_register_page.locator("#register-confirm").fill(PASSWORD)
        admin_register_page.get_by_role("button", name="提交审核").click()
        admin_register_page.wait_for_url(BASE + "/pending?username=" + admin_name)
        admin_page.goto(BASE + "/accounts")
        expect(admin_page.locator("tr", has_text=admin_name)).to_have_count(0)
        super_page.goto(BASE + "/accounts")
        pending_admin_row = super_page.locator("tr", has_text=admin_name)
        expect(pending_admin_row).to_be_visible()
        pending_admin_row.get_by_role("button", name="审核通过").click()
        expect(super_page.locator("tr", has_text=admin_name)).to_contain_text("正常")
        admin_register_page.goto(BASE + "/login")
        admin_register_page.locator("#bond-username").fill(admin_name)
        admin_register_page.locator("#bond-password").fill(PASSWORD)
        admin_register_page.get_by_role("button", name="登录").click()
        admin_register_page.wait_for_url(BASE + "/")
        expect(admin_register_page.get_by_role("heading", level=1)).to_contain_text("全部档案")
        admin_register_context.close()

        for username, own, other in (("perm-user-a", "USER-A", "USER-B"),
                                     ("perm-user-b", "USER-B", "USER-A")):
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            page = login(context, username)
            expect(page.get_by_text(own, exact=True).first).to_be_visible()
            text = body(page)
            assert own in text and other not in text
            page.goto(BASE + "/cases/" + other)
            expect(page.locator("body")).to_contain_text("档案不存在")
            page.goto(BASE + f"/api/documents/{document_ids[other]}/file")
            expect(page.locator("body")).to_contain_text("档案不存在")
            other_batch = ("b" * 32 if own == "USER-A" else "a" * 32)
            guessed_batch = api(page, "/api/upload-batches/" + other_batch, "GET")
            assert guessed_batch["status"] in (403, 404)
            page.goto(BASE + "/dashboard")
            expect(page.get_by_role("heading", name="无权访问")).to_be_visible()
            page.goto(BASE + "/accounts")
            expect(page.get_by_role("heading", name="无权访问")).to_be_visible()
            page.goto(BASE + "/audit")
            expect(page.get_by_role("heading", name="无权访问")).to_be_visible()
            page.goto(BASE + "/dashboard")
            expect(page.get_by_role("heading", name="无权访问")).to_be_visible()
            evidence_case = own.replace("USER-", "EVIDENCE-")
            stale = api(page, f"/api/address-evidence/cases/{evidence_case}")
            if stale["data"] and stale["data"].get("active_batch_id"):
                api(page, f"/api/address-evidence/batches/{stale['data']['active_batch_id']}/cancel",
                    "POST", {})
            collected = api(page, f"/api/address-evidence/cases/{evidence_case}/collect", "POST", {})
            for _ in range(3):
                if collected["status"] != 409:
                    break
                page.wait_for_timeout(500)
                collected = api(page, f"/api/address-evidence/cases/{evidence_case}/collect", "POST", {})
            if own == "USER-A":
                assert collected["status"] == 202, collected
                evidence_batch_id = collected["data"]["id"]
            outside_evidence = api(page, "/api/address-evidence/cases/BOSS-A/collect", "POST", {})
            assert outside_evidence["status"] in (404, 422)
            page.screenshot(path=str(OUT / f"{username}-403.png"), full_page=True)
            user_menu = context.pages[0]
            user_menu.goto(BASE + "/")
            expect(user_menu.locator(".bond-menu")).not_to_contain_text("账号管理")
            expect(user_menu.locator(".bond-menu")).not_to_contain_text("仪表盘")
            cookies = context.cookies()
            cookie = next(item for item in cookies if item["name"].startswith("bond_recognition_"))
            assert cookie["httpOnly"] is True and cookie["sameSite"] == "Lax"
            context.close()

        takeover = api(admin_page, "/api/address-evidence/session/open", "POST", {"domain": "smarty"})
        assert takeover["status"] == 200, takeover
        outside = api(admin_page, "/api/address-evidence/cases/BOSS-A/collect", "POST", {})
        assert outside["status"] in (404, 422)
        super_takeover = api(super_page, "/api/address-evidence/session/open", "POST", {"domain": "smarty"})
        assert super_takeover["status"] == 200
        assert evidence_batch_id
        evidence_status = "queued"
        import time
        deadline = time.time() + 120
        while time.time() < deadline:
            result = api(super_page, f"/api/address-evidence/batches/{evidence_batch_id}")
            assert result["status"] == 200, result
            evidence_status = result["data"]["status"]
            if evidence_status in ("succeeded", "failed", "needs_login", "needs_network", "cancelled"):
                break
            time.sleep(2)

        mobile_context = browser.new_context(viewport={"width": 390, "height": 844})
        mobile_page = login(mobile_context, "perm-boss")
        mobile_page.goto(BASE + "/dashboard")
        expect(mobile_page.get_by_role("heading", name="运营总览")).to_be_visible()
        mobile_layout = mobile_page.evaluate("""() => ({
          width: innerWidth, scrollWidth: document.documentElement.scrollWidth,
          heroWidth: document.querySelector('.owner-hero').getBoundingClientRect().width
        })""")
        assert mobile_layout["scrollWidth"] <= mobile_layout["width"] + 1
        assert mobile_layout["heroWidth"] <= mobile_layout["width"]
        mobile_page.screenshot(path=str(OUT / "mobile-dashboard.png"), full_page=True)

        (OUT / "result.txt").write_text(
            "PASS: superadmin all cases/dashboard/accounts incl peer; admin user range only/no dashboard; "
            "users own cases only; guessed case/document/batch 404; route 403; Cookie HttpOnly SameSite=Lax; "
            "user invite approved by admin and admin invite approved only by superadmin; "
            f"ownership-scoped evidence ran in background to {evidence_status}; "
            "desktop/mobile dashboard has no horizontal overflow.\n",
            encoding="utf-8",
        )
        mobile_context.close()
        admin_context.close()
        super_context.close()
        browser.close()
    (OUT / "evidence-status.txt").write_text(evidence_status + "\n", encoding="utf-8")
    print(OUT / "result.txt")


if __name__ == "__main__":
    main()
