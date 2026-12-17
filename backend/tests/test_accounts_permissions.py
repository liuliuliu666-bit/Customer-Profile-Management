"""三级角色、账号状态、CSRF、权限覆盖和数据隔离的合成 HTTP 回归。"""
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from io import StringIO
from contextlib import redirect_stderr
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Thread
from unittest import TestCase
from unittest.mock import patch

from backend.app import accounts, audit, dashboard, login_limiter
from backend.app import origin_policy
from backend.app.api.local_case_api import Handler
from backend.app.permissions import PERMISSIONS, effective_permissions
from backend.app.services import address_evidence, role_policy
from backend.app.storage import smarty_batches
from backend.app.storage.local_case_store import Store, password_hash
from backend.app.storage.sorting_store import SortingStore
from backend.app.storage.upload_batches import UploadBatchStore
from backend.app.trusted_proxy import parse_networks, resolve_client_ip
from backend.tests.tempdir import temporary_directory


PASSWORD = "Synthetic-pass-123"


class AccountHTTP(TestCase):
    def setUp(self):
        login_limiter.reset()
        self.temp = temporary_directory()
        self.store = Store(Path(self.temp.name))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.store = self.store
        self.server.cookie_name = "session"
        self.server.csrf_cookie_name = "csrf"
        port = self.server.server_port
        self.server.allowed_origins = frozenset({
            f"http://127.0.0.1:{port}", f"http://localhost:{port}",
        })
        self.server.frontend_origin = f"http://127.0.0.1:{port}"
        self.server.cookie_secure = False
        self.server.launch_id = "test"
        self.server.image_decoder = {}
        self.server.trusted_proxies = parse_networks()
        self.server.login_window = 60
        self.server.login_ip_limit = 60
        self.server.login_user_limit = 10
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.temp.cleanup()

    def raw(self, method, path, *, body=None, cookies=None, csrf=None, origin=True, extra_headers=None):
        connection = HTTPConnection(*self.server.server_address, timeout=5)
        headers = {"Content-Type": "application/json"}
        if origin:
            headers["Origin"] = self.server.frontend_origin
        if cookies:
            headers["Cookie"] = "; ".join(f"{key}={value}" for key, value in cookies.items())
        if csrf:
            headers["X-CSRF-Token"] = csrf
        headers.update(extra_headers or {})
        payload = json.dumps(body).encode() if body is not None else None
        connection.request(method, path, payload, headers)
        response = connection.getresponse()
        data = response.read()
        self.last_headers = dict(response.getheaders())
        cookies_out = response.headers.get_all("Set-Cookie") or []
        connection.close()
        return response.status, json.loads(data) if data else {}, cookies_out

    def csrf(self):
        status, body, cookies = self.raw("GET", "/api/auth/csrf", origin=False)
        self.assertEqual(status, 200)
        token = body["csrf_token"]
        cookie = cookies[0].split(";", 1)[0]
        return token, cookie

    def login(self, username, password=PASSWORD):
        token, cookie = self.csrf()
        cookies = dict(item.split("=", 1) for item in [cookie])
        status, body, returned = self.raw(
            "POST", "/api/auth/login", body={"username": username, "password": password},
            cookies=cookies, csrf=token,
        )
        self.assertEqual(status, 200, body)
        for value in returned:
            name, content = value.split(";", 1)[0].split("=", 1)
            cookies[name] = content
        return body["user"], cookies, token

    def account(self, username, role="user", status="active"):
        account_id = accounts.add_account(self.store, username, PASSWORD, role, status=status)
        return self.store.user(self.store.login(username, PASSWORD)[1]) if status == "active" else {"id": account_id}

    def case(self, number, owner):
        with self.store.db(write=True) as db:
            db.execute("""INSERT INTO cases(case_no,owner_id,case_type,note,created_at,result)
                          VALUES (?,?,'client','','2026-12-01T00:00:00+00:00','{}')""",
                       (number, owner["id"]))

    def address_case(self, number, owner):
        result = {"fields": [
            {"key": "company.name", "label": "公司名称", "group": "company",
             "value": "ADDRESS ACCEPTANCE LLC", "required": False, "status": "extracted"},
            {"key": "company.principal_address", "label": "地址", "group": "company",
             "value": "600 WILSHIRE BLVD SUITE 100, LOS ANGELES, CA 90017",
             "required": False, "status": "verified", "method": "manual"},
            {"key": "officer.name", "label": "法人", "group": "person",
             "value": "AVERY SAMPLE", "required": False, "status": "extracted"},
        ], "checks": [], "documents": {}}
        with self.store.db(write=True) as db:
            db.execute("""INSERT INTO cases(case_no,owner_id,case_type,note,created_at,result)
                          VALUES (?,?,'client','','2026-12-01T00:00:00+00:00',?)""",
                       (number, owner["id"], json.dumps(result)))

    def test_cookie_csrf_and_login_statuses(self):
        accounts.add_account(self.store, "pending-user", PASSWORD, status="pending")
        self.account("disabled-user", status="disabled")
        self.account("active-user")

        token, cookie = self.csrf()
        pending = self.raw("POST", "/api/auth/login",
                           body={"username": "pending-user", "password": PASSWORD},
                           cookies=dict([cookie.split("=", 1)]), csrf=token)
        self.assertEqual(pending[0], 403)
        self.assertEqual(pending[1]["detail"], "账号待审核")

        missing = self.raw("POST", "/api/auth/login",
                           body={"username": "active-user", "password": PASSWORD},
                           cookies=dict([cookie.split("=", 1)]))
        self.assertEqual(missing[0], 403)
        no_origin = self.raw("POST", "/api/auth/login",
                             body={"username": "active-user", "password": PASSWORD},
                             cookies=dict([cookie.split("=", 1)]), csrf=token, origin=False)
        self.assertEqual(no_origin[0], 403)

        status, body, returned = self.raw(
            "POST", "/api/auth/login", body={"username": "disabled-user", "password": PASSWORD},
            cookies=dict([cookie.split("=", 1)]), csrf=token)
        self.assertEqual(status, 403)
        self.assertEqual(body["detail"], "账号已禁用")

        self.server.cookie_secure = True
        status, body, returned = self.raw(
            "POST", "/api/auth/login", body={"username": "active-user", "password": PASSWORD},
            cookies=dict([cookie.split("=", 1)]), csrf=token)
        self.assertEqual(status, 200, body)
        joined = "\n".join(returned)
        self.assertRegex(joined, r"HttpOnly")
        self.assertRegex(joined, r"SameSite=Lax")
        self.assertRegex(joined, r"Secure")
        self.assertNotRegex(joined, r"SameSite=Strict")
        session_cookies = dict([cookie.split("=", 1)])
        for value in returned:
            name, content = value.split(";", 1)[0].split("=", 1)
            session_cookies[name] = content
        forged = self.raw("POST", "/api/auth/logout", cookies=session_cookies, csrf="forged")
        self.assertEqual(forged[0], 403)
        logout = self.raw("POST", "/api/auth/logout", cookies=session_cookies, csrf=token)
        self.assertEqual(logout[0], 200)
        expired = self.raw("GET", "/api/auth/me", cookies=session_cookies)
        self.assertEqual(expired[0], 401)

        _, fresh_cookies, fresh_csrf = self.login("active-user")
        boss = self.account("cookie-boss", "superadmin")
        accounts.update_status(self.store, boss, self.store.user(
            self.store.login("active-user", PASSWORD)[1])["id"], "disabled")
        disabled = self.raw("GET", "/api/auth/me", cookies=fresh_cookies, csrf=fresh_csrf)
        self.assertEqual(disabled[0], 401)

        login_limiter.reset()
        limited = self.account("rate-user")
        token, cookie = self.csrf()
        for index in range(10):
            status, body, _ = self.raw(
                "POST", "/api/auth/login", body={"username": "rate-user", "password": PASSWORD},
                cookies=dict([cookie.split("=", 1)]), csrf=token,
            )

            self.assertEqual(status, 200, (index, body))
        status, body, _ = self.raw(
            "POST", "/api/auth/login", body={"username": "rate-user", "password": PASSWORD},
            cookies=dict([cookie.split("=", 1)]), csrf=token,
        )
        self.assertEqual(status, 429, body)
        self.assertGreater(int(self.last_headers["Retry-After"]), 0)

    def test_local_origins_allow_loopback_pair_and_still_require_csrf(self):
        self.account("origin-user")
        token, cookie = self.csrf()
        cookies = dict([cookie.split("=", 1)])
        port = self.server.server_port
        diagnostics = StringIO()
        with redirect_stderr(diagnostics):
            for origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
                status, body, _ = self.raw(
                    "POST", "/api/auth/login",
                    body={"username": "origin-user", "password": PASSWORD},
                    cookies=cookies, csrf=token, extra_headers={"Origin": origin},
                )
                self.assertEqual(status, 200, body)
            rejected = self.raw(
                "POST", "/api/auth/login",
                body={"username": "origin-user", "password": PASSWORD},
                cookies=cookies, csrf=token,
                extra_headers={"Origin": f"http://127.0.0.1:{port + 1}"},
            )
            missing_csrf = self.raw(
                "POST", "/api/auth/login",
                body={"username": "origin-user", "password": PASSWORD},
                cookies=cookies, extra_headers={"Origin": f"http://localhost:{port}"},
            )
        self.assertEqual(rejected[0], 403)
        self.assertIn("允许列表", rejected[1]["detail"])
        self.assertEqual(missing_csrf[0], 403)
        self.assertIn("CSRF", missing_csrf[1]["detail"])
        log = diagnostics.getvalue()
        self.assertIn(f"actual=http://localhost:{port}", log)
        self.assertIn(f"http://127.0.0.1:{port}", log)
        self.assertNotIn(cookie, log)

    def test_origin_policy_separates_local_and_production(self):
        local = origin_policy.configured_origins(5184, False, "")
        self.assertEqual(local, frozenset({
            "http://127.0.0.1:5184", "http://localhost:5184",
        }))
        production = origin_policy.configured_origins(
            5184, True, "https://bond.example.com", "https://admin.example.com,https://bond.example.com",
        )
        self.assertEqual(production, frozenset({
            "https://bond.example.com", "https://admin.example.com",
        }))
        self.assertFalse(origin_policy.origin_allowed("http://localhost:5184", production))
        self.assertFalse(origin_policy.origin_allowed("", local))
        self.assertEqual(origin_policy.normalize_origin("https://bond.example.com:abc"), "")

    def test_ten_different_users_do_not_share_username_window(self):
        login_limiter.reset()
        for index in range(10):
            username = f"independent-{index}"
            self.account(username)
            self.login(username)
        self.account("independent-eleven")
        self.login("independent-eleven")

    def test_sixty_unique_spoofed_requests_still_use_untrusted_connection_ip(self):
        login_limiter.reset()
        self.server.trusted_proxies = ()
        for index in range(61):
            username = f"ip-limit-{index}"
            self.account(username)
            token, cookie = self.csrf()
            status, body, _ = self.raw(
                "POST", "/api/auth/login", body={"username": username, "password": PASSWORD},
                cookies=dict([cookie.split("=", 1)]), csrf=token,
                extra_headers={"X-Forwarded-For": f"203.0.113.{index}"},
            )
            if index < 60:
                self.assertEqual(status, 200, (index, body))
            else:
                self.assertEqual(status, 429, body)
                self.assertGreater(int(self.last_headers["Retry-After"]), 0)

    def test_forwarded_login_ip_is_audited_for_loopback_proxy(self):
        self.account("ip-user")
        token, cookie = self.csrf()
        status, body, _ = self.raw(
            "POST", "/api/auth/login", body={"username": "ip-user", "password": PASSWORD},
            cookies=dict([cookie.split("=", 1)]), csrf=token,
            extra_headers={"X-Forwarded-For": "203.0.113.77"},
        )
        self.assertEqual(status, 200, body)
        with self.store.db() as db:
            row = db.execute("""SELECT ip FROM audit_logs
                                WHERE action='auth.login.success' AND target_account_id=?
                                ORDER BY id DESC LIMIT 1""", (body["user"]["id"],)).fetchone()
        self.assertEqual(row["ip"], "203.0.113.77")
        login_limiter.reset()
        self.server.trusted_proxies = ()
        token, cookie = self.csrf()
        body = self.raw(
            "POST", "/api/auth/login", body={"username": "ip-user", "password": PASSWORD},
            cookies=dict([cookie.split("=", 1)]), csrf=token,
            extra_headers={"X-Forwarded-For": "203.0.113.88"},
        )[1]
        with self.store.db() as db:
            row = db.execute("""SELECT ip FROM audit_logs
                                WHERE action='auth.login.success' AND target_account_id=?
                                ORDER BY id DESC LIMIT 1""", (body["user"]["id"],)).fetchone()
        self.assertEqual(row["ip"], "127.0.0.1")

    def test_register_invalid_repeat_weak_and_role_boundaries(self):
        superadmin_id = accounts.add_account(self.store, "boss", PASSWORD, "superadmin")
        boss = self.store.user(self.store.login("boss", PASSWORD)[1])
        admin_id = accounts.add_account(self.store, "manager", PASSWORD, "admin")
        manager = self.store.user(self.store.login("manager", PASSWORD)[1])
        invite = accounts.create_invite(self.store, manager, "user")
        body = {"invite_code": invite["code"], "username": "new-user",
                "display_name": "New User", "password": PASSWORD}
        registered = accounts.register(self.store, body)
        self.assertEqual(registered["status"], "pending")
        _, cookies, csrf = self.login("boss")
        status, approved, _ = self.raw("POST", f"/api/accounts/{registered['id']}/approve",
                                       cookies=cookies, csrf=csrf)
        self.assertEqual(status, 200, approved)
        self.assertEqual(approved["status"], "active")
        with self.assertRaisesRegex(Exception, "邀请码"):
            accounts.register(self.store, body)
        user_invite = accounts.create_invite(self.store, boss, "user")
        with self.assertRaisesRegex(Exception, "密码"):
            accounts.register(self.store, {"invite_code": user_invite["code"], "username": "weak",
                                           "display_name": "Weak", "password": "1234567"})
        admin_invite = accounts.create_invite(self.store, manager, "admin")
        pending_admin = accounts.register(self.store, {
            "invite_code": admin_invite["code"], "username": "new-admin",
            "display_name": "New Admin", "password": PASSWORD,
        })
        self.assertEqual(pending_admin["role"], "admin")
        _, manager_cookies, manager_csrf = self.login("manager")
        status, body, _ = self.raw("POST", f"/api/accounts/{pending_admin['id']}/approve",
                                   cookies=manager_cookies, csrf=manager_csrf)
        self.assertEqual(status, 404, body)
        status, body, _ = self.raw("POST", f"/api/accounts/{pending_admin['id']}/approve",
                                   cookies=cookies, csrf=csrf)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["role"], "admin")
        self.assertEqual(accounts.change_role(self.store, boss, admin_id, "user")["role"], "user")
        with self.assertRaisesRegex(Exception, "不可管理"):
            accounts.change_role(self.store, manager, superadmin_id, "admin")

    def test_lock_unlock_and_rate_limit(self):
        login_limiter.reset()
        for _ in range(10):
            self.assertEqual(login_limiter.allow(
                self.store.root, "127.0.0.1", "limited-user", now=100)[0], True)
        self.assertEqual(login_limiter.allow(
            self.store.root, "127.0.0.1", "limited-user", now=100)[0], False)
        login_limiter.reset()
        account = self.account("locked-user")
        for _ in range(5):
            with self.assertRaises(Exception):
                accounts.login(self.store, "locked-user", "wrong-pass")
        with self.store.db() as db:
            row = db.execute("SELECT failed_logins,locked_until FROM accounts WHERE id=?",
                             (account["id"],)).fetchone()
        self.assertEqual(row["failed_logins"], 0)
        self.assertGreater(row["locked_until"], 0)
        with self.assertRaises(Exception) as locked:
            accounts.login(self.store, "locked-user", PASSWORD)
        self.assertEqual(locked.exception.status, 423)
        restarted = Store(self.store.root)
        with self.assertRaises(Exception) as persisted:
            accounts.login(restarted, "locked-user", PASSWORD)
        self.assertEqual(persisted.exception.status, 423)
        boss = self.account("lock-boss", "superadmin")
        accounts.unlock(self.store, boss, account["id"])
        self.assertEqual(accounts.login(self.store, "locked-user", PASSWORD)[0]["username"], "locked-user")

    def test_invite_roles_status_expiry_revoke_and_visibility(self):
        boss = self.account("invite-boss", "superadmin")
        manager = self.account("invite-manager", "admin")
        admin_invite = accounts.create_invite(self.store, manager, "admin")
        _, manager_cookies, manager_csrf = self.login("invite-manager")
        status, listed, _ = self.raw("GET", "/api/invites", cookies=manager_cookies, csrf=manager_csrf)
        self.assertEqual(status, 200)
        self.assertEqual(listed["items"][0]["creator"], "invite-manager")
        self.assertEqual(listed["items"][0]["role"], "admin")
        self.assertEqual(listed["items"][0]["status"], "active")

        status, _, _ = self.raw("POST", f"/api/invites/{admin_invite['id']}/revoke",
                                cookies=manager_cookies, csrf=manager_csrf)
        self.assertEqual(status, 200)
        with self.assertRaisesRegex(Exception, "邀请码"):
            accounts.register(self.store, {"invite_code": admin_invite["code"], "username": "revoked-user",
                                           "display_name": "Revoked", "password": PASSWORD})
        _, listed, _ = self.raw("GET", "/api/invites", cookies=manager_cookies, csrf=manager_csrf)
        self.assertEqual(listed["items"][0]["status"], "revoked")

        expired = accounts.create_invite(self.store, manager, "user")
        with self.store.db(write=True) as db:
            db.execute("UPDATE invite_codes SET expires_at=1 WHERE id=?", (expired["id"],))
        with self.assertRaisesRegex(Exception, "邀请码"):
            accounts.register(self.store, {"invite_code": expired["code"], "username": "expired-user",
                                           "display_name": "Expired", "password": PASSWORD})
        used = accounts.create_invite(self.store, manager, "user")
        used_body = {"invite_code": used["code"], "username": "used-user",
                     "display_name": "Used", "password": PASSWORD}
        accounts.register(self.store, used_body)
        with self.assertRaisesRegex(Exception, "邀请码"):
            accounts.register(self.store, used_body)
        with self.assertRaisesRegex(Exception, "邀请码"):
            accounts.register(self.store, {**used_body, "invite_code": "not-a-valid-invite-code"})
        _, super_cookies, super_csrf = self.login("invite-boss")
        status, all_invites, _ = self.raw("GET", "/api/invites", cookies=super_cookies, csrf=super_csrf)
        self.assertEqual(status, 200)
        self.assertTrue(any(item["status"] == "used" and item["used_by"] == "used-user"
                            for item in all_invites["items"]))
        self.assertTrue(any(item["creator"] == "invite-manager" for item in all_invites["items"]))

    def test_superadmin_sees_and_manages_peer_without_role_change(self):
        first = self.account("super-first", "superadmin")
        second = self.account("super-second", "superadmin")
        manager = self.account("super-manager", "admin")
        _, first_cookies, first_csrf = self.login("super-first")
        status, listed, _ = self.raw("GET", "/api/accounts", cookies=first_cookies, csrf=first_csrf)
        self.assertEqual(status, 200)
        self.assertEqual({row["username"] for row in listed["items"]},
                         {"super-first", "super-second", "super-manager"})
        status, detail, _ = self.raw("GET", f"/api/accounts/{second['id']}",
                                     cookies=first_cookies, csrf=first_csrf)
        self.assertEqual((status, detail["role"]), (200, "superadmin"))
        for _ in range(5):
            with self.assertRaises(Exception):
                accounts.login(self.store, "super-second", "wrong")
        status, unlocked, _ = self.raw("POST", f"/api/accounts/{second['id']}/unlock",
                                       cookies=first_cookies, csrf=first_csrf)
        self.assertEqual(status, 200)
        self.assertIsNone(unlocked["locked_until"])
        status, _, _ = self.raw("POST", f"/api/accounts/{second['id']}/reset-password",
                                body={"password": "Super-peer-pass-123"},
                                cookies=first_cookies, csrf=first_csrf)
        self.assertEqual(status, 200)
        _, second_cookies, second_csrf = self.login("super-second", "Super-peer-pass-123")
        status, _, _ = self.raw("POST", f"/api/accounts/{second['id']}/disable",
                                cookies=first_cookies, csrf=first_csrf)
        self.assertEqual(status, 200)
        status, _, _ = self.raw("GET", "/api/auth/me", cookies=second_cookies, csrf=second_csrf)
        self.assertEqual(status, 401)
        status, _, _ = self.raw("POST", f"/api/accounts/{second['id']}/enable",
                                cookies=first_cookies, csrf=first_csrf)
        self.assertEqual(status, 200)
        self.login("super-second", "Super-peer-pass-123")
        status, _, _ = self.raw("POST", f"/api/accounts/{second['id']}/role",
                                body={"role": "admin"}, cookies=first_cookies, csrf=first_csrf)
        self.assertEqual(status, 404)
        _, manager_cookies, manager_csrf = self.login("super-manager")
        status, manager_list, _ = self.raw("GET", "/api/accounts",
                                           cookies=manager_cookies, csrf=manager_csrf)
        self.assertEqual(status, 200)
        self.assertNotIn("super-first", {row["username"] for row in manager_list["items"]})
        self.assertNotIn("super-manager", {row["username"] for row in manager_list["items"]})

    def test_case_scope_guessing_and_admin_role_limits(self):
        boss = self.account("scope-boss", "superadmin")
        manager = self.account("scope-manager", "admin")
        other_manager = self.account("scope-other-admin", "admin")
        user = self.account("scope-user")
        other = self.account("scope-other")
        self.case("SUPER1", boss)
        self.case("ADMIN1", manager)
        self.case("USER1", user)
        self.case("OTHER1", other)

        manager["permissions"] = effective_permissions(manager["role"])
        self.assertEqual({item["case_no"] for item in self.store.list_cases(manager, {})["items"]},
                         {"ADMIN1", "USER1", "OTHER1"})
        self.assertEqual([item["case_no"] for item in self.store.list_cases(user, {})["items"]], ["USER1"])
        with self.assertRaises(Exception) as denied:
            self.store.detail("SUPER1", manager)
        self.assertEqual(denied.exception.status, 404)
        with self.assertRaises(Exception) as invisible:
            self.store.detail("OTHER1", user)
        self.assertEqual(invisible.exception.status, 404)
        with self.store.db(write=True) as db:
            document_id = db.execute("""INSERT INTO documents(case_no,filename,path,mime,size,role,digest)
                                        VALUES ('OTHER1','other.txt','other.txt','text/plain',1,'primary','x')""").lastrowid
        with self.assertRaises(Exception) as guessed_document:
            self.store.require_document(document_id, user)
        self.assertEqual(guessed_document.exception.status, 404)
        self.assertEqual(self.store.detail("SUPER1", boss)["case"]["case_no"], "SUPER1")

        upload_batches = UploadBatchStore(self.store)
        with self.store.db(write=True) as db:
            upload_tokens = {}
            for name, owner in (("super", boss), ("manager", manager), ("other-manager", other_manager), ("user", user)):
                upload_tokens[name] = name.replace("-", "")[:32].ljust(32, "a")
                db.execute("""INSERT INTO upload_batches(token,owner_id,case_type,note,status,created_at,expires_at)
                              VALUES (?,?,'client','','uploading',1,9999999999)""",
                           (upload_tokens[name], owner["id"]))
        self.assertEqual({row["token"] for row in upload_batches.list(manager)["items"]},
                         {upload_tokens["manager"], upload_tokens["user"]})
        self.assertEqual({row["token"] for row in upload_batches.list(user)["items"]}, {upload_tokens["user"]})

        with self.store.db(write=True) as db:
            evidence_tokens = {}
            for name, owner in (("super", boss), ("manager", manager), ("user", user)):
                evidence_tokens[name] = db.execute("""INSERT INTO address_evidence_batches
                    (owner_id,status,total,created_at,updated_at) VALUES (?,'queued',0,1,1)""",
                    (owner["id"],)).lastrowid
            smarty_tokens = {}
            for name, owner in (("super", boss), ("manager", manager), ("user", user)):
                smarty_tokens[name] = db.execute("""INSERT INTO smarty_batches
                    (owner_id,status,total,created_at,updated_at) VALUES (?,'queued',0,1,1)""",
                    (owner["id"],)).lastrowid
            db.execute("""CREATE TABLE IF NOT EXISTS sorting_batches (
                id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL, created TEXT NOT NULL, record TEXT NOT NULL)""")
        self.assertEqual(address_evidence.get_batch(self.store, manager, evidence_tokens["user"])["id"],
                         evidence_tokens["user"])
        with self.assertRaises(Exception):
            address_evidence.get_batch(self.store, manager, evidence_tokens["super"])
        self.assertEqual(smarty_batches.get(self.store, manager, smarty_tokens["user"])["id"],
                         smarty_tokens["user"])
        with self.assertRaises(Exception):
            smarty_batches.get(self.store, user, smarty_tokens["manager"])
        sorting = SortingStore(self.store, lambda *_: None)
        try:
            with self.store.db(write=True) as db:
                db.execute("INSERT INTO sorting_batches VALUES ('s1',?,'2026-12-01',?)",
                           (user["id"], json.dumps({"id": "s1", "status": "ready", "version": 1,
                                                   "documents": [], "groups": {}, "reviews": [],
                                                   "exports": {}, "counts": {}})))
                db.execute("INSERT INTO sorting_batches VALUES ('s2',?,'2026-12-01',?)",
                           (boss["id"], json.dumps({"id": "s2", "status": "ready", "version": 1,
                                                   "documents": [], "groups": {}, "reviews": [],
                                                   "exports": {}, "counts": {}})))
            self.assertEqual(sorting.read("s1", manager)["id"], "s1")
            with self.assertRaises(Exception):
                sorting.read("s2", other_manager)
        finally:
            sorting.worker.shutdown()

        _, cookies, token = self.login("scope-manager")
        status, body, _ = self.raw("POST", f"/api/accounts/{other_manager['id']}/role",
                                   body={"role": "admin"}, cookies=cookies, csrf=token)
        self.assertEqual(status, 404, body)

    def test_permission_override_api_and_audit_scope(self):
        boss = self.account("perm-boss", "superadmin")
        manager = self.account("perm-manager", "admin")
        user = self.account("perm-user")
        self.account("perm-other")
        self.case("PERM1", user)
        _, boss_cookies, boss_csrf = self.login("perm-boss")
        status, body, _ = self.raw("POST", f"/api/accounts/{user['id']}/permissions",
                                   body={"overrides": {"config.threshold": True}},
                                   cookies=boss_cookies, csrf=boss_csrf)
        self.assertEqual(status, 200, body)
        self.assertIn("config.threshold", body["permissions"])
        status, body, _ = self.raw("POST", f"/api/accounts/{user['id']}/permissions",
                                   body={"overrides": {"address.collect": False}},
                                   cookies=boss_cookies, csrf=boss_csrf)
        self.assertNotIn("address.collect", body["permissions"])
        _, user_cookie, user_csrf = self.login("perm-user")
        status, body, _ = self.raw("POST", "/api/address-evidence/cases/PERM1/collect",
                                   body={}, cookies=user_cookie, csrf=user_csrf)
        self.assertEqual(status, 403, body)

        _, manager_cookies, manager_csrf = self.login("perm-manager")
        status, body, _ = self.raw("POST", f"/api/accounts/{user['id']}/permissions",
                                   body={"overrides": {"dashboard.view": True}},
                                   cookies=manager_cookies, csrf=manager_csrf)
        self.assertEqual(status, 403)

        with self.store.db() as db:
            audit.record(db, {"id": user["id"], "username": user["username"]}, "case.create",
                         target_id=user["id"], resource="case:USER-A")
            audit.record(db, {"id": manager["id"], "username": manager["username"]}, "case.create",
                         target_id=user["id"], resource="case:USER-B")
            audit.record(db, {"id": boss["id"], "username": boss["username"]}, "account.permission_change",
                         target_id=manager["id"], resource="account")
        user_logs = audit.list_logs(self.store, user, {})
        self.assertTrue({"perm-user", "perm-manager", "perm-boss", "system"} <=
                        {item["actor"] for item in user_logs["items"]})
        self.assertNotIn("perm-other", {item["actor"] for item in user_logs["items"]})
        manager_logs = audit.list_logs(self.store, manager, {})
        self.assertTrue(any(item["actor"] == "perm-boss" and item["target"] == "perm-user"
                            for item in manager_logs["items"]))
        self.assertFalse(any(item["actor"] == "perm-boss" and item["target"] == "perm-manager"
                             for item in manager_logs["items"]))
        boss_logs = audit.list_logs(self.store, boss, {})
        self.assertTrue(any(item["actor"] == "perm-boss" for item in boss_logs["items"]))

    def test_single_collect_and_review_permissions_cannot_cross_owner(self):
        boss = self.account("single-boss", "superadmin")
        user = self.account("single-user")
        other = self.account("single-other")
        self.address_case("SINGLE-A", user)
        self.address_case("SINGLE-B", other)
        accounts.set_permissions(self.store, boss, user["id"],
                                 {"address.collect": False, "address.review": False})
        _, cookies, csrf = self.login("single-user")
        status, body, _ = self.raw("POST", "/api/address-evidence/cases/SINGLE-A/collect",
                                   body={}, cookies=cookies, csrf=csrf)
        self.assertEqual(status, 403, body)
        with self.store.db(write=True) as db:
            version = db.execute("""INSERT INTO address_evidence_versions
                (case_no,kind,status,query,metadata_json,started_at,finished_at)
                VALUES ('SINGLE-A','smarty_evidence','succeeded','q','{}',1,1)""").lastrowid
        status, body, _ = self.raw("PATCH", f"/api/address-evidence/cases/SINGLE-A/versions/{version}/note",
                                   body={"note": "单权限"}, cookies=cookies, csrf=csrf)
        self.assertEqual(status, 403, body)

        accounts.set_permissions(self.store, boss, user["id"],
                                 {"address.collect": True, "address.review": False})
        _, cookies, csrf = self.login("single-user")
        with patch.object(address_evidence, "_wake"):
            status, body, _ = self.raw("POST", "/api/address-evidence/cases/SINGLE-A/collect",
                                       body={}, cookies=cookies, csrf=csrf)
            self.assertEqual(status, 202, body)
            status, body, _ = self.raw("POST", "/api/address-evidence/cases/SINGLE-B/collect",
                                       body={}, cookies=cookies, csrf=csrf)
            self.assertEqual(status, 422, body)

        accounts.set_permissions(self.store, boss, user["id"],
                                 {"address.collect": True, "address.review": True})
        _, cookies, csrf = self.login("single-user")
        status, body, _ = self.raw("PATCH", f"/api/address-evidence/cases/SINGLE-A/versions/{version}/note",
                                   body={"note": "审核已开放"}, cookies=cookies, csrf=csrf)
        self.assertEqual(status, 200, body)

    def test_takeover_scope_for_user_admin_and_superadmin(self):
        boss = self.account("take-boss", "superadmin")
        manager = self.account("take-manager", "admin")
        user = self.account("take-user")
        for number, owner in (("TAKE-SUPER", boss), ("TAKE-ADMIN", manager), ("TAKE-USER", user)):
            self.case(number, owner)
            with self.store.db(write=True) as db:
                db.execute("""INSERT INTO address_evidence_batches
                    (owner_id,status,total,created_at,updated_at) VALUES (?,'needs_login',0,1,1)""",
                    (owner["id"],))
        with patch.dict(os.environ, {"BOND_EVIDENCE_WORKER_MODE": "subprocess"}):
            user_call = address_evidence.open_login(self.store, user, "smarty")
            self.assertTrue(user_call["takeover_url"])
            with self.store.db(write=True) as db:
                db.execute("""UPDATE address_evidence_batches SET status='succeeded'
                              WHERE owner_id=?""", (user["id"],))
            with self.assertRaises(Exception) as user_denied:
                address_evidence.open_login(self.store, user, "opencorporates")
            self.assertEqual(user_denied.exception.status, 403)
            with self.assertRaises(Exception) as manager_denied:
                address_evidence.open_login(self.store, manager, "smarty")
            self.assertEqual(manager_denied.exception.status, 403)
            with self.store.db(write=True) as db:
                db.execute("""UPDATE address_evidence_batches SET status='succeeded'
                              WHERE owner_id IN (?,?)""", (boss["id"], manager["id"]))
                db.execute("""UPDATE address_evidence_batches SET status='running'
                              WHERE owner_id=?""", (user["id"],))
            manager_call = address_evidence.open_login(self.store, manager, "smarty")
            self.assertTrue(manager_call["takeover_url"])
            address_evidence.resume_session(self.store, manager)
            self.assertTrue(address_evidence.open_login(self.store, boss, "smarty")["takeover_url"])

    def test_dashboard_permission(self):
        user = self.account("dash-user")
        manager = self.account("dash-manager", "admin")
        boss = self.account("dash-boss", "superadmin")
        accounts.set_permissions(self.store, boss, manager["id"], {"dashboard.view": True})
        accounts.set_permissions(self.store, boss, user["id"], {"dashboard.view": True})
        for username, expected in (("dash-user", 403), ("dash-manager", 403), ("dash-boss", 200)):
            _, cookies, token = self.login(username)
            status, body, _ = self.raw("GET", "/api/dashboard", cookies=cookies, csrf=token)
            self.assertEqual(status, expected, body)
        first = dashboard.snapshot(self.store)
        second = dashboard.snapshot(self.store)
        self.assertEqual(first["today"]["new_cases"], 0)
        self.assertEqual(first["trends"], second["trends"])
        self.assertIn(str(self.store.root), dashboard._cache)

    def test_role_policy_admin_read_and_superadmin_publish(self):
        self.account("policy-admin", "admin")
        self.account("policy-boss", "superadmin")
        self.account("policy-user")
        _, admin_cookies, admin_csrf = self.login("policy-admin")
        status, body, _ = self.raw("GET", "/api/role-policies", cookies=admin_cookies)
        self.assertEqual(status, 200, body)
        _, user_cookies, _ = self.login("policy-user")
        self.assertEqual(self.raw("GET", "/api/role-policies", cookies=user_cookies)[0], 403)
        current = role_policy.current(self.store)
        entries = [{key: value for key, value in item.items() if key != "id"} | {"active": True}
                   for item in current["entries"]]
        denied = self.raw("POST", "/api/role-policies/publish", body={"entries": entries},
                          cookies=admin_cookies, csrf=admin_csrf)
        self.assertEqual(denied[0], 403)
        _, boss_cookies, boss_csrf = self.login("policy-boss")
        published = self.raw("POST", "/api/role-policies/publish", body={"entries": entries},
                             cookies=boss_cookies, csrf=boss_csrf)
        self.assertEqual(published[0], 201, published[1])
        self.assertEqual(published[1]["version"], 2)

    def test_auto_settings_and_backfill_require_superadmin(self):
        self.account("auto-admin", "admin")
        self.account("auto-boss", "superadmin")
        self.account("auto-user")
        _, admin_cookies, admin_csrf = self.login("auto-admin")
        _, user_cookies, user_csrf = self.login("auto-user")
        self.assertEqual(self.raw("GET", "/api/address-evidence/settings",
                                  cookies=admin_cookies)[0], 200)
        self.assertEqual(self.raw("POST", "/api/address-evidence/settings",
                                  body={"auto_enabled": True}, cookies=admin_cookies,
                                  csrf=admin_csrf)[0], 403)
        self.assertEqual(self.raw("POST", "/api/address-evidence/settings",
                                  body={"max_workers": 4}, cookies=user_cookies,
                                  csrf=user_csrf)[0], 403)
        _, boss_cookies, boss_csrf = self.login("auto-boss")
        enabled = self.raw("POST", "/api/address-evidence/settings",
                           body={"auto_enabled": True}, cookies=boss_cookies, csrf=boss_csrf)
        self.assertEqual(enabled[0], 200, enabled[1])
        tuned = self.raw("POST", "/api/address-evidence/settings",
                         body={"max_workers": 4, "smarty_limit": 2,
                               "opencorporates_limit": 1, "maps_limit": 2},
                         cookies=boss_cookies, csrf=boss_csrf)
        self.assertEqual(tuned[0], 200, tuned[1])
        preview = self.raw("POST", "/api/address-evidence/backfills/preview", body={},
                           cookies=boss_cookies, csrf=boss_csrf)
        self.assertEqual(preview[0], 200, preview[1])
        self.assertIn("excluded", preview[1])
        with self.store.db() as db:
            actions = [row[0] for row in db.execute(
                "SELECT action FROM audit_logs WHERE action LIKE 'address.auto%'")]
        self.assertIn("address.auto", actions)

    def test_case_batch_names_round_trip_and_respect_owner_scope(self):
        from backend.app.storage import case_batches
        owner = self.account("name-owner")
        self.account("name-other")
        with self.store.db(write=True) as db:
            batch_id = case_batches.create(
                db, owner, "初始批次", day="2026-12-17", archive_name="初始大档案",
                case_type="client")

        _, cookies, csrf = self.login("name-owner")
        status, body, _ = self.raw(
            "PATCH", f"/api/case-batches/{batch_id}", body={"name": "客户新批次"},
            cookies=cookies, csrf=csrf)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["batch"]["name"], "客户新批次")
        status, body, _ = self.raw(
            "PATCH", "/api/case-batches/day/2026-12-17", body={"name": "客户新大档案"},
            cookies=cookies, csrf=csrf)
        self.assertEqual(status, 200, body)
        self.assertEqual((body["archive"]["name"], body["archive"]["custom_name"]),
                         ("客户新大档案", "客户新大档案"))
        status, body, _ = self.raw(
            "GET", "/api/case-batches/day/2026-12-17", cookies=cookies)
        self.assertEqual((status, body["archive"]["name"]), (200, "客户新大档案"))
        status, body, _ = self.raw(
            "POST", "/api/case-batches", body={"name": "自有子档案", "case_type": "own"},
            cookies=cookies, csrf=csrf)
        self.assertEqual(status, 201, body)
        own_batch_id = body["batch"]["id"]
        self.assertNotEqual(own_batch_id, batch_id)
        self.assertEqual(body["batch"]["case_type"], "own")
        status, _, _ = self.raw(
            "POST", "/api/case-batches", body={"case_type": "vendor"},
            cookies=cookies, csrf=csrf)
        self.assertEqual(status, 400)
        status, _, _ = self.raw(
            "POST", f"/api/case-batches/{own_batch_id}/delete", cookies=cookies, csrf=csrf)
        self.assertEqual(status, 403)

        self.account("name-admin", role="admin")
        _, admin_cookies, admin_csrf = self.login("name-admin")
        status, body, _ = self.raw(
            "POST", f"/api/case-batches/{own_batch_id}/delete",
            cookies=admin_cookies, csrf=admin_csrf)
        self.assertEqual(status, 200, body)
        self.assertEqual((body["deleted"], body["batch_id"], body["deleted_cases"]),
                         (True, own_batch_id, []))
        self.assertEqual(self.raw(
            "GET", f"/api/case-batches/{own_batch_id}", cookies=cookies)[0], 404)

        _, other_cookies, other_csrf = self.login("name-other")
        self.assertEqual(self.raw(
            "PATCH", f"/api/case-batches/{batch_id}", body={"name": "越权名称"},
            cookies=other_cookies, csrf=other_csrf)[0], 404)
        self.assertEqual(self.raw(
            "PATCH", "/api/case-batches/day/2026-12-17", body={"name": "越权大档案"},
            cookies=other_cookies, csrf=other_csrf)[0], 404)


class MigrationTest(TestCase):
    def test_old_accounts_migrate_idempotently_without_role_promotion(self):
        with temporary_directory() as directory:
            root = Path(directory)
            import sqlite3
            raw = sqlite3.connect(root / "cases.sqlite3")
            raw.execute("CREATE TABLE accounts(id INTEGER PRIMARY KEY,username TEXT UNIQUE,secret TEXT,role TEXT)")
            salt = "00" * 16
            raw.execute("INSERT INTO accounts VALUES (1,'old-user',?, 'user')", (salt + ":" + password_hash(PASSWORD, salt),))
            raw.execute("INSERT INTO accounts VALUES (2,'old-admin',?, 'admin')", (salt + ":" + password_hash(PASSWORD, salt),))
            raw.commit()
            raw.close()
            Store(root)
            Store(root)
            with Store(root).db() as db:
                rows = db.execute("SELECT username,role,display_name,status,created_at FROM accounts ORDER BY id").fetchall()
                columns = {row["name"] for row in db.execute("PRAGMA table_info(accounts)")}
            self.assertEqual([tuple(row)[:2] for row in rows], [("old-user", "user"), ("old-admin", "admin")])
            self.assertTrue(all(row["display_name"] == row["username"] and row["status"] == "active" and row["created_at"]
                                for row in rows))
            self.assertTrue({"approved_by", "approved_at", "last_login_at", "failed_logins", "locked_until"} <= columns)
            self.assertGreaterEqual(len(PERMISSIONS), 17)

    def test_superadmin_bootstrap_cli_changes_only_named_account_and_is_idempotent(self):
        with temporary_directory() as directory:
            root = Path(directory)
            store = Store(root)
            accounts.add_account(store, "named-admin", PASSWORD, "admin")
            accounts.add_account(store, "other-admin", PASSWORD, "admin")
            command = [sys.executable, "scripts/promote_superadmin.py", "--root", str(root),
                       "--username", "named-admin"]
            # 子进程中文输出固定 UTF-8，避免 Windows 本地代码页导致确定性测试解码失败。
            env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
                   "PYTHONIOENCODING": "utf-8"}
            first = subprocess.run(command, cwd=Path(__file__).resolve().parents[2], env=env,
                                   capture_output=True, text=True, encoding="utf-8", check=True)
            self.assertIn("已升级", first.stdout)
            second = subprocess.run(command, cwd=Path(__file__).resolve().parents[2], env=env,
                                    capture_output=True, text=True, encoding="utf-8", check=True)
            self.assertIn("已是", second.stdout)
            with store.db() as db:
                roles = {row["username"]: row["role"] for row in
                         db.execute("SELECT username,role FROM accounts")}
            self.assertEqual(roles, {"named-admin": "superadmin", "other-admin": "admin"})


class TrustedProxyTest(TestCase):
    def test_forwarded_for_only_from_loopback_or_configured_proxy(self):
        local = parse_networks()
        self.assertEqual(resolve_client_ip("127.0.0.1", "203.0.113.8, 10.0.0.2", local), "203.0.113.8")
        self.assertEqual(resolve_client_ip("::1", "2001:db8::8", local), "2001:db8::8")
        self.assertEqual(resolve_client_ip("::ffff:127.0.0.1", "203.0.113.9", local), "203.0.113.9")
        self.assertEqual(resolve_client_ip("198.51.100.4", "203.0.113.8", local), "198.51.100.4")
        configured = parse_networks("198.51.100.0/24")
        self.assertEqual(resolve_client_ip("198.51.100.4", "203.0.113.8", configured), "203.0.113.8")
        self.assertEqual(resolve_client_ip("127.0.0.1", "not-an-ip", local), "127.0.0.1")
