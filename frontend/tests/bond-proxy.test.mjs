import assert from "node:assert/strict";
import { once } from "node:events";
import test from "node:test";
import { createServer as createViteServer } from "vite";
import { archivePath, emptyFilters } from "../src/bond/contract.ts";
import { admin, staff, password, createMockBackend } from "./fixtures/mock-bond.mjs";

test("development proxy forwards synthetic Cookie sessions, case scope, pagination and logout", { timeout: 60000 }, async () => {
  const backend = createMockBackend();
  backend.listen(0, "127.0.0.1");
  await once(backend, "listening");
  const previous = process.env.BOND_API_TARGET;
  process.env.BOND_API_TARGET = "http://127.0.0.1:" + backend.address().port;
  let vite;
  try {
    vite = await createViteServer({ configLoader: "runner", logLevel: "silent",
      // This HTTP test never edits files. Ignore local browser profiles and other workspace files.
      server: { port: 15183, strictPort: false, hmr: false, watch: { ignored: () => true } },
      optimizeDeps: { noDiscovery: true, include: [] } });
    await vite.listen();
    const origin = "http://127.0.0.1:" + vite.httpServer.address().port;
    const html = await fetch(origin + "/login");
    assert.equal(html.status, 200);
    assert.match(await html.text(), /BOND 档案管理/);
    const unauthed = await fetch(origin + "/api/auth/me");
    assert.equal(unauthed.status, 401);
    assert.deepEqual(await unauthed.json(), { detail: "请先登录" });
    for (const role of [staff, admin]) {
      const login = await fetch(origin + "/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: role.username, password }) });
      assert.equal(login.status, 200);
      assert.equal((await login.json()).user.role, role.role);
      const setCookie = login.headers.get("set-cookie");
      assert.match(setCookie, /HttpOnly/i);
      const headers = { Cookie: "bond_session=independent; " + setCookie.split(";", 1)[0] };
      const me = await fetch(origin + "/api/auth/me", { headers });
      assert.equal((await me.json()).user.role, role.role);
      const first = await fetch(origin + archivePath(emptyFilters(), 1, 1, role.role === "admin"), { headers });
      const list = await first.json();
      assert.deepEqual(list.items.map(row => row.case_no), ["K9001"]);
      assert.equal(list.total, role.role === "admin" ? 2 : 1);
      const second = await fetch(origin + archivePath(emptyFilters(), 2, 1, role.role === "admin"), { headers });
      assert.deepEqual((await second.json()).items.map(row => row.case_no), role.role === "admin" ? ["Z9002"] : []);
      const own = await fetch(origin + "/api/cases/K9001", { headers });
      assert.equal(own.status, 200);
      const detail = await own.json();
      assert.equal(detail.case.case_no, "K9001");
      assert.equal(detail.documents[0].filename, "synthetic-formation.pdf");
      assert.equal(detail.fields[0].sources[0].document_id, detail.documents[0].id);
      assert.equal(detail.validations[0].status, "error");
      const other = await fetch(origin + "/api/cases/Z9002", { headers });
      const missing = await fetch(origin + "/api/cases/K0000", { headers });
      assert.equal(missing.status, 404);
      const missingBody = await missing.json();
      if (role.role === "admin") {
        assert.equal(other.status, 200);
        assert.deepEqual((await other.json()).documents, []);
      } else {
        assert.equal(other.status, 404);
        assert.deepEqual(await other.json(), missingBody);
      }
      const logout = await fetch(origin + "/api/auth/logout", { headers, method: "POST" });
      assert.equal(logout.status, 200);
      assert.match(logout.headers.get("set-cookie"), /Max-Age=0/i);
      assert.equal((await logout.json()).ok, true);
      const expired = await fetch(origin + "/api/auth/me", { headers });
      assert.equal(expired.status, 401);
      await expired.body?.cancel();
      const expiredDetail = await fetch(origin + "/api/cases/K9001", { headers });
      assert.equal(expiredDetail.status, 401);
      await expiredDetail.body?.cancel();
    }
  } finally {
    if (previous === undefined) delete process.env.BOND_API_TARGET;
    else process.env.BOND_API_TARGET = previous;
    if (vite) {
      vite.httpServer.closeAllConnections();
      await vite.close();
    }
    await new Promise((resolve, reject) => {
      backend.close(error => error ? reject(error) : resolve());
      backend.closeAllConnections();
    });
  }
});
