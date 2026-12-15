import test from "node:test";
import assert from "node:assert/strict";
import { once } from "node:events";
import { createBondApi } from "../src/bond/contract.ts";
import { createMockBackend, admin, staff, password } from "./fixtures/mock-bond.mjs";

test("recognition writes call the legacy routes with explicit force and shared 401 handling", async () => {
  const calls = [];
  let expired = 0;
  let fail = false;
  const client = createBondApi(async (path, options) => {
    calls.push([path, options.method, options.credentials, options.signal]);
    return fail ? Response.json({ detail: "请先登录" }, { status: 401 }) : Response.json({ job: null });
  }, () => expired++);
  const { signal } = new AbortController();
  await client.reprocessCase("K+12", false, signal);
  await client.reprocessCase("K+12", true, signal);
  await client.retryRecognitionJob(22, signal);
  await client.cancelRecognitionJob(22, signal);
  assert.deepEqual(calls, [
    ["/api/cases/K%2B12/reprocess?force=false", "POST", "same-origin", signal],
    ["/api/cases/K%2B12/reprocess?force=true", "POST", "same-origin", signal],
    ["/api/jobs/22/retry", "POST", "same-origin", signal],
    ["/api/jobs/22/cancel", "POST", "same-origin", signal]
  ]);
  fail = true;
  await assert.rejects(client.cancelRecognitionJob(22), { status: 401, message: "请先登录" });
  assert.equal(expired, 1);
});

async function withBackend(options, check) {
  const server = createMockBackend(options);
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const base = "http://127.0.0.1:" + server.address().port;
  async function login(user) {
    const res = await fetch(base + "/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: user.username, password }) });
    assert.equal(res.status, 200);
    const cookie = res.headers.get("set-cookie").split(";", 1)[0];
    return createBondApi((path, options) => {
      const headers = new Headers(options.headers);
      headers.set("Cookie", cookie);
      return fetch(base + path, { ...options, headers });
    });
  }
  try {
    await check(await login(admin), await login(staff));
  } finally {
    await new Promise(resolve => { server.close(resolve); server.closeAllConnections(); });
  }
}

function manualFields(detail) {
  return detail.fields.filter(field => field.status === "verified").map(({ key, value, method }) => ({ key, value, method }));
}

function revision(detail) {
  return detail.fields.find(field => field.key === "demo.recognition_revision")?.value;
}

test("synthetic reprocess can fail, retry the same task, cancel queued work, and preserve manual results", async () => {
  let clock = 0;
  await withBackend({ quickLogin: true, now: () => clock }, async (owner, staffUser) => {
    const caseNo = "K9001";
    const original = await owner.caseDetail(caseNo);
    assert.ok(manualFields(original).length);
    const normal = (await owner.reprocessCase(caseNo, false)).job;
    assert.equal(normal.status, "queued");
    assert.equal(normal.force, 0);
    assert.equal((await owner.reprocessCase(caseNo, false)).job.id, normal.id);
    clock = 4500;
    assert.equal((await owner.caseJobs(caseNo)).active.status, "running");
    await assert.rejects(owner.cancelRecognitionJob(normal.id), { status: 409, message: "只有排队中的任务可以取消" });
    await assert.rejects(owner.retryRecognitionJob(normal.id), { status: 409 });
    clock = 7000;
    const refreshed = await owner.caseDetail(caseNo);
    assert.match(revision(refreshed), /第 1 轮.*重新识别/);
    assert.ok(refreshed.validations.some(item => item.code === "synthetic_reprocess"));
    await owner.armDemoRecognitionFailure(caseNo);
    const fail = (await owner.reprocessCase(caseNo, false)).job;
    clock += 7000;
    assert.equal((await owner.caseJobs(caseNo)).items[0].status, "failed");
    assert.equal(revision(await owner.caseDetail(caseNo)), revision(refreshed));
    const retried = (await owner.retryRecognitionJob(fail.id)).job;
    assert.deepEqual([retried.id, retried.status], [fail.id, "queued"]);
    clock += 7000;
    assert.equal((await owner.caseJobs(caseNo)).items[0].status, "succeeded");
    const retriedResult = await owner.caseDetail(caseNo);
    const queued = (await owner.reprocessCase(caseNo, false)).job;
    assert.equal((await owner.cancelRecognitionJob(queued.id)).job.status, "cancelled");
    assert.equal(revision(await owner.caseDetail(caseNo)), revision(retriedResult));
    const forced = (await owner.reprocessCase(caseNo, true)).job;
    assert.equal(forced.force, 1);
    clock += 7000;
    const result = await owner.caseDetail(caseNo);
    assert.match(revision(result), /第 3 轮.*强制 OCR/);
    assert.deepEqual(manualFields(result), manualFields(original));
    assert.equal(result.documents.length, original.documents.length);
    const otherJob = (await owner.reprocessCase("Z9002", false)).job;
    await assert.rejects(staffUser.reprocessCase("Z9002", false), { status: 404 });
    await assert.rejects(staffUser.retryRecognitionJob(otherJob.id), { status: 404 });
    await assert.rejects(staffUser.cancelRecognitionJob(otherJob.id), { status: 404 });
    await assert.rejects(owner.cancelRecognitionJob(99999), { status: 404, message: "任务不存在" });
  });
});

test("synchronous force OCR returns refreshed fields and validation with no queued job", async () => {
  await withBackend({ recognition: "sync" }, async owner => {
    const initial = await owner.caseDetail("K9001");
    const result = await owner.reprocessCase("K9001", true);
    assert.equal(result.job, null);
    assert.match(revision(result), /第 1 轮.*强制 OCR/);
    assert.deepEqual(manualFields(result), manualFields(initial));
    assert.deepEqual((await owner.caseJobs("K9001")).items, []);
  });
});
