import test from "node:test";
import assert from "node:assert/strict";
import { once } from "node:events";
import { createBondApi } from "../src/bond/contract.ts";
import { admin, staff, password, createMockBackend } from "./fixtures/mock-bond.mjs";

test("field edit uses the legacy PATCH payload, encoded path, and shared 401 handling", async () => {
  let request;
  let invalid = false;
  let expired = 0;
  const client = createBondApi(async (path, options) => {
    request = [path, options.method, options.headers.get("Content-Type"), options.credentials, options.body, options.signal];
    return invalid ? Response.json({ detail: "请先登录" }, { status: 401 }) : Response.json({ case: { case_no: "K-01" } });
  }, () => expired++);
  const { signal } = new AbortController();
  await client.updateField("K+01", "company/name", "synthetic", signal);
  assert.deepEqual(request, ["/api/cases/K%2B01/fields/company%2Fname", "PATCH", "application/json", "same-origin",
    '{"value":"synthetic"}', signal]);
  invalid = true;
  await assert.rejects(client.updateField("K-01", "company.name", "synthetic"), { status: 401 });
  assert.equal(expired, 1);
});

test("fixture updates normalized fields, checks and address summary, skips OCR, and keeps edits across reruns", async () => {
  let time = 0;
  const server = createMockBackend({ quickLogin: true, now: () => time });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const base = "http://127.0.0.1:" + server.address().port;
  async function login(user) {
    const response = await fetch(base + "/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: user.username, password }) });
    const cookie = response.headers.get("set-cookie").split(";", 1)[0];
    return createBondApi((path, options) => {
      const headers = new Headers(options.headers);
      headers.set("Cookie", cookie);
      return fetch(base + path, { ...options, headers });
    });
  }
  const ein = detail => detail.fields.find(field => field.key === "company.ein");
  try {
    const user = await login(staff);
    const manager = await login(admin);
    const initial = await user.caseDetail("K9001");
    assert.equal(initial.summary.errors, 1);
    const textBefore = await user.documentText(314);
    assert.ok(initial.documents.some(doc => doc.id === ein(initial).sources[0].document_id && doc.mime === "image/png"));
    await assert.rejects(user.updateField("K9001", "contact.email", "invalid email"), { status: 400 });
    await assert.rejects(user.updateField("Z9002", "company.ein", "000000123"), { status: 404, message: "档案不存在" });
    await assert.rejects(user.updateField("K9001", "unknown", ""), { status: 404, message: "字段不存在" });
    const changed = await user.updateField("K9001", "company.ein", "000000123");
    assert.equal(ein(changed).value === "00-0000123", true);
    assert.equal(ein(changed).status, "verified");
    assert.equal(changed.case.status, "recognized");
    assert.equal(changed.summary.errors, 0);
    assert.equal(ein(changed).sources[0].document_id, 314);
    assert.equal((await user.caseJobs("K9001")).items.length, 0);
    assert.equal((await user.documentText(314)).text === textBefore.text, true);
    const address = await manager.updateField("K9001", "company.principal_address", "Synthetic review address");
    assert.equal(address.address_check.conclusion_label, "模拟通过");
    assert.equal(address.address_check.simulated, true);
    const refreshed = await manager.caseDetail("K9001");
    assert.equal(ein(refreshed).value === ein(changed).value, true);
    for (const force of [false, true]) {
      const rerun = await manager.reprocessCase("K9001", force);
      assert.equal(rerun.job.force, Number(force));
      time += 7000;
      const result = await manager.caseDetail("K9001");
      assert.equal(ein(result).value === ein(changed).value, true);
      assert.equal(ein(result).status, "verified");
      assert.equal(result.summary.errors, 0);
    }
  } finally {
    await new Promise(resolve => { server.close(resolve); server.closeAllConnections(); });
  }
});
