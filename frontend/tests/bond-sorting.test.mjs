// 用合成后端验证分拣菜单、登录返回、批次归属与预览确认契约。
import assert from "node:assert/strict";
import { once } from "node:events";
import test from "node:test";
import { createBondApi, menuFor, routeAfterLogin } from "../src/bond/contract.ts";
import { admin, staff, password, createMockBackend } from "./fixtures/mock-bond.mjs";

test("sorting navigation is scoped to the supported entries and safe return paths", () => {
  assert.equal(menuFor(staff).some(item => item.path === "/sorting"), false);
  assert.equal(menuFor(staff, true).some(item => item.path === "/sorting"), true);
  const route = "/sorting?batch=" + "a".repeat(32);
  assert.equal(routeAfterLogin(route, staff), route);
  assert.equal(routeAfterLogin("/sorting?batch=//example.invalid", staff), "/");
});

test("simulated sorting retains pending files and accepts only the current preview", async () => {
  const server = createMockBackend();
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const base = "http://127.0.0.1:" + server.address().port;
  async function connect(user) {
    const response = await fetch(base + "/api/auth/login", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ username: user.username, password }) });
    const cookie = response.headers.get("set-cookie").split(";", 1)[0];
    return createBondApi((path, options) => {
      const headers = new Headers(options.headers);
      headers.set("Cookie", cookie);
      return fetch(base + path, { ...options, headers });
    });
  }
  try {
    const owner = await connect(staff), other = await connect(admin);
    const { batch } = await owner.sortDemo();
    assert.equal(batch.mock, true);
    assert.equal(batch.counts.total, batch.documents.length);
    assert.equal(batch.counts.pending, 1);
    const [group] = batch.groups;
    assert.equal((await other.sortList()).items.length, 0);
    await assert.rejects(other.sortEvidence(batch.id, group.proofs[0], 1, 1), { status: 404 });
    await assert.rejects(other.sortReconciliation(batch.id), { status: 404 });
    assert.equal((await (await owner.sortReconciliation(batch.id)).json()).documents.length, batch.counts.total);
    assert.equal((await owner.sortEvidence(batch.id, group.proofs[0], 1, 1)).lines.length, 1);
    const input = { version: batch.version, group: group.id };
    const { plan } = await owner.sortPreview(batch.id, input);
    assert.equal(plan.pending.length, 1);
    assert.equal(plan.included.length, 1);
    assert.equal(plan.folder.slice(10), "EXAMPLE COAST LLC");
    assert.equal(plan.included[0].file, "EXAMPLE COAST LLC——公司章程.txt");
    await assert.rejects(owner.sortExport(batch.id, { ...input, revision: "stale", confirmed: true }), { status: 409 });
    const { batch: exported } = await owner.sortExport(batch.id, { ...input, revision: plan.revision, confirmed: true });
    assert.equal(exported.groups[0].export.folder, plan.folder);
    const receipt = await (await owner.sortManifest(batch.id, group.id)).json();
    assert.equal(receipt.mock, true);
    assert.equal(receipt.folder, plan.folder);
    assert.deepEqual(receipt.documents, plan.included);
  } finally {
    await new Promise(resolve => { server.close(resolve); server.closeAllConnections(); });
  }
});
