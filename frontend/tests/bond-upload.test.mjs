import test from "node:test";
import assert from "node:assert/strict";
import { once } from "node:events";
import { createBondApi } from "../src/bond/contract.ts";
import { selectRecognitionJob, validCaseNumber } from "../src/bond/case-upload.ts";
import { supportsMaterial } from "../src/bond/material-selection.ts";
import { createMockBackend, staff, admin, superadmin, password } from "./fixtures/mock-bond.mjs";

function material(name = "formation.txt", value = "Company legal name: SYNTHETIC COMPANY LLC") {
  return new File([value], name, { type: "text/plain" });
}

function xhrHarness() {
  const sent = [];
  const api = createBondApi(async () => { throw new Error("Unexpected fetch"); },
    () => harness.expired++, () => harness.epoch, () => {
      const xhr = { upload: {}, headers: {}, open(method, path) { Object.assign(this, { method, path }); },
        setRequestHeader(key, value) { this.headers[key] = value; },
        send(body) { this.body = body; sent.push(this); }, abort() { this.onabort(); } };
      return xhr;
    });
  const harness = { api, sent, epoch: 1, expired: 0 };
  return harness;
}

test("upload transport preserves multipart fields and real byte progress with Cookie scope", async () => {
  const { api, sent } = xhrHarness();
  const progress = [];
  const pending = api.createCase({ caseNo: " CASE_7 ", note: " Batch 7 ", batchName: " Batch A ", archiveName: " Day A ",
    caseType: "client", files: [material()] },
    value => progress.push(value));
  await Promise.resolve();
  const [xhr] = sent;
  assert.equal(xhr.method, "POST");
  assert.equal(xhr.path, "/api/cases");
  assert.equal(xhr.withCredentials, true);
  assert.deepEqual(xhr.headers, { Accept: "application/json", "X-CSRF-Token": "node-test-csrf" });
  assert.equal(xhr.body.get("case_no"), "CASE_7");
  assert.equal(xhr.body.get("case_type"), "client");
  assert.equal(xhr.body.get("note"), "Batch 7");
  assert.equal(xhr.body.get("batch_name"), "Batch A");
  assert.equal(xhr.body.get("archive_name"), "Day A");
  assert.equal(xhr.body.getAll("files")[0].name, "formation.txt");
  xhr.upload.onprogress({ lengthComputable: true, loaded: 80, total: 200 });
  xhr.upload.onload();
  assert.deepEqual(progress, [40, 100]);
  xhr.status = 201;
  xhr.responseText = '{"job":null,"upload":{"added":1,"skipped":[]}}';
  xhr.onload();
  assert.equal((await pending).job, null);
});

test("append uses a safe case path and role and shares 401 and backend errors", async () => {
  const harness = xhrHarness();
  const { api, sent } = harness;
  const payload = { role: "witness", files: [material()] };
  const pending = api.addDocuments("A/B", payload);
  await Promise.resolve();
  const rejected = assert.rejects(pending, { status: 413, message: "超过单文件上限" });
  assert.equal(sent[0].path, "/api/cases/A%2FB/documents");
  assert.equal(sent[0].body.get("role"), "witness");
  Object.assign(sent[0], { status: 413, responseText: '{"detail":"超过单文件上限"}' }).onload();
  await rejected;
  const stale = assert.rejects(api.addDocuments("AB", payload), { status: 401 });
  await Promise.resolve();
  harness.epoch++;
  Object.assign(sent[1], { status: 401, responseText: '{"detail":"请先登录"}' }).onload();
  await stale;
  assert.equal(harness.expired, 0);
  const current = assert.rejects(api.addDocuments("AB", payload), { status: 401 });
  await Promise.resolve();
  Object.assign(sent[2], { status: 401, responseText: '{"detail":"请先登录"}' }).onload();
  await current;
  assert.equal(harness.expired, 1);
});

test("synthetic superadmin signs in and sees archives across owners", async () => {
  await withBackend({}, async (_staff, _admin, asSuperadmin) => {
    const me = await (await asSuperadmin("/api/auth/me")).json();
    assert.equal(me.user.username, "superadmin");
    assert.equal(me.user.role, "superadmin");
    const cases = await (await asSuperadmin("/api/cases")).json();
    assert.deepEqual(new Set(cases.items.map(item => item.case_no)), new Set(["K9001", "Z9002"]));
    const batches = await (await asSuperadmin("/api/case-batches")).json();
    assert.deepEqual(new Set(batches.items.map(item => item.id)), new Set([1, 2]));
    assert.equal((await asSuperadmin("/api/cases/K9001")).status, 200);
  });
});

async function withBackend(options, check) {
  const server = createMockBackend(options);
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const base = "http://127.0.0.1:" + server.address().port;
  async function signIn(user) {
    const response = await fetch(base + "/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: user.username, password }) });
    assert.equal(response.status, 200);
    const headers = { Cookie: response.headers.get("set-cookie").split(";", 1)[0] };
    const send = (path, values, files = []) => {
      if (!values) return fetch(base + path, { headers });
      const body = new FormData();
      for (const [key, value] of Object.entries(values)) body.set(key, value);
      for (const file of files) body.append("files", file);
      return fetch(base + path, { headers, method: "POST", body });
    };
    send.json = (method, path, values) => fetch(base + path, {
      method, headers: { ...headers, "Content-Type": "application/json" }, body: JSON.stringify(values)
    });
    return send;
  }
  try {
    await check(await signIn(staff), await signIn(admin), await signIn(superadmin));
  } finally {
    await new Promise(resolve => { server.close(resolve); server.closeAllConnections(); });
  }
}

test("synthetic child batch delete hides the sub-archive and moves cases to recycle bin", async () => {
  await withBackend({ recognition: "sync" }, async (asStaff, asAdmin) => {
    const created = await (await asStaff("/api/cases", { case_type: "client", batch_name: "待删除子档案" },
      [material()])).json();
    const batchId = created.case.batch_id;
    const denied = await asStaff.json("POST", `/api/case-batches/${batchId}/delete`);
    assert.equal(denied.status, 403);
    const deleted = await (await asAdmin.json("POST", `/api/case-batches/${batchId}/delete`)).json();
    assert.equal(deleted.deleted, true);
    assert.deepEqual(deleted.deleted_cases, [created.case.case_no]);
    const batches = await (await asAdmin("/api/case-batches")).json();
    assert.equal(batches.items.some(item => item.id === batchId), false);
    const active = await (await asAdmin("/api/cases")).json();
    assert.equal(active.items.some(item => item.case_no === created.case.case_no), false);
    const trash = await (await asAdmin("/api/cases?deleted=1")).json();
    assert.equal(trash.items.some(item => item.case_no === created.case.case_no), true);
  });
});

test("synthetic create, queued recognition, append and previous-file deduplication", async () => {
  let clock = 0;
  await withBackend({ now: () => clock }, async (asStaff, asAdmin) => {
    const response = await asStaff("/api/cases", { case_type: "client", note: "Synthetic batch",
      batch_name: "Synthetic batch A", archive_name: "Synthetic day archive" }, [material()]);
    assert.equal(response.status, 201);
    const created = await response.json();
    assert.deepEqual(created.upload, { added: 1, skipped: [] });
    assert.equal(created.job.status, "queued");
    assert.equal(created.case.case_type, "client");
    assert.equal(created.case.note, "Synthetic batch");
    assert.equal(created.case.batch_name, "Synthetic batch A");
    assert.ok(created.case.batch_id);
    const batchPage = await (await asStaff("/api/case-batches")).json();
    const createdBatch = batchPage.items.find(item => item.id === created.case.batch_id && item.total_cases === 1);
    assert.ok(createdBatch);
    assert.ok(batchPage.days.some(item => item.day === createdBatch.day && item.batch_count === 1));
    assert.equal(batchPage.days.find(item => item.day === createdBatch.day).name, "Synthetic day archive");
    const dayPage = await (await asStaff("/api/case-batches?day=" + createdBatch.day)).json();
    assert.ok(dayPage.items.some(item => item.id === created.case.batch_id));
    assert.equal(dayPage.day, createdBatch.day);
    const path = "/api/cases/" + created.case.case_no;
    const list = await (await asStaff("/api/cases")).json();
    assert.ok(list.items.some(item => item.case_no === created.case.case_no));
    assert.equal((await asStaff("/api/cases/Z9002/documents", { role: "primary" }, [material()])).status, 404);
    assert.equal((await asStaff("/api/cases/Z9002/jobs")).status, 404);
    clock = 1500;
    const running = await (await asStaff(path + "/jobs")).json();
    assert.equal(running.active.id, created.job.id);
    assert.equal(running.active.status, "running");
    clock = 4000;
    const completed = await (await asAdmin(path + "/jobs")).json();
    assert.equal(completed.active, null);
    assert.equal(completed.items[0].status, "succeeded");
    const detail = await (await asStaff(path)).json();
    assert.equal(detail.fields[0].value, "SYNTHETIC COMPANY LLC");
    assert.equal((await (await asStaff("/api/documents/" + detail.documents[0].id + "/text")).json()).text,
      "Company legal name: SYNTHETIC COMPANY LLC");
    const appended = await (await asStaff(path + "/documents", { role: "witness" },
      [material("witness.txt", "Synthetic witness"), material("duplicate.txt")])).json();
    assert.deepEqual(appended.upload, { added: 1, skipped: ["duplicate.txt"] });
    assert.equal(appended.documents[1].role, "witness");
    assert.notEqual(appended.job.id, created.job.id);
    const joined = await (await asStaff("/api/cases", { case_type: "client", batch_name: "同日第二次上传" },
      [material("second.txt", "Company legal name: SECOND SYNTHETIC LLC")])).json();
    assert.equal(joined.case.batch_id, created.case.batch_id);
    const batchDetail = await (await asStaff("/api/case-batches/" + created.case.batch_id)).json();
    assert.equal(batchDetail.batch.total_cases, 2);
    const renamedBatch = await (await asStaff.json("PATCH", "/api/case-batches/" + created.case.batch_id,
      { name: "客户自定义小档案" })).json();
    assert.equal(renamedBatch.batch.name, "客户自定义小档案");
    const renamedDay = await (await asStaff.json("PATCH", "/api/case-batches/day/" + createdBatch.day,
      { name: "客户自定义大档案" })).json();
    assert.equal(renamedDay.archive.name, "客户自定义大档案");
    const namedPage = await (await asStaff("/api/case-batches")).json();
    assert.equal(namedPage.items.find(item => item.id === created.case.batch_id).name, "客户自定义小档案");
    assert.equal(namedPage.days.find(item => item.day === createdBatch.day).name, "客户自定义大档案");
    const own = await (await asStaff("/api/cases", { case_type: "own", batch_name: "Synthetic own batch" },
      [material("own.txt", "Company legal name: OWN SYNTHETIC LLC")])).json();
    assert.notEqual(own.case.batch_id, created.case.batch_id);
    const splitPage = await (await asStaff("/api/case-batches")).json();
    const dayItems = splitPage.items.filter(item => item.day === createdBatch.day);
    assert.deepEqual(new Set(dayItems.map(item => item.case_type)), new Set(["client", "own"]));
    assert.equal(splitPage.days.find(item => item.day === createdBatch.day).batch_count, 2);
  });
});

test("synthetic synchronous writes and old upload validation statuses", async () => {
  await withBackend({ recognition: "sync", fileLimit: 120 }, async asStaff => {
    assert.equal((await asStaff("/api/cases", {}, [material()])).status, 400);
    assert.equal((await asStaff("/api/cases", { case_type: "own", case_no: "-bad" }, [material()])).status, 400);
    assert.equal((await asStaff("/api/cases", { case_type: "own" }, [material("bad.exe")])).status, 400);
    assert.equal((await asStaff("/api/cases", { case_type: "own" }, [material("large.txt", "x".repeat(121))])).status, 413);
    const created = await (await asStaff("/api/cases", { case_type: "own", case_no: "SYNTH-7" }, [material()])).json();
    assert.equal(created.job, null);
    assert.equal(created.case.status, "recognized");
    assert.equal(created.case.case_type, "own");
    const reused = await (await asStaff("/api/cases", { case_type: "client", case_no: "SYNTH-7" }, [material()])).json();
    assert.equal(reused.case.case_type, "own");
    assert.deepEqual(reused.upload, { added: 0, skipped: ["formation.txt"] });
  });
});

test("status polling keeps the upload's job ID and ignores unrelated background work", () => {
  const upload = { id: 12, kind: "recognize", status: "failed", error_message: "synthetic failure" };
  const reprocess = { id: 13, kind: "reprocess", status: "running" };
  const address = { id: 14, kind: "address_check", status: "running" };
  const result = { items: [address, reprocess, upload], active: address };
  assert.equal(selectRecognitionJob(result, upload.id), upload);
  assert.equal(selectRecognitionJob(result, 99), undefined);
  assert.equal(selectRecognitionJob(result), reprocess);
  assert.equal(selectRecognitionJob({ items: [address], active: address }), undefined);
  assert.equal(supportsMaterial("FILE.TIFF"), true);
  assert.equal(supportsMaterial("photo.JFIF"), true);
  assert.equal(supportsMaterial("scan.webp"), true);
  assert.equal(supportsMaterial("证件.bmp"), true);
  assert.equal(supportsMaterial("bad.heic10"), false);
  assert.equal(supportsMaterial("电话邮箱.docx"), true);
  assert.equal(supportsMaterial(".pdf"), false);
  assert.equal(validCaseNumber(""), true);
  assert.equal(validCaseNumber("-01"), false);
});
