import test from "node:test";
import assert from "node:assert/strict";
import { once } from "node:events";
import { createBondApi } from "../src/bond/contract.ts";
import { inspectDocumentFile, fieldSourceEntries, createDocumentRequest, isDocumentImage } from "../src/bond/document-reader.ts";
import { createMockBackend, staff, admin, password } from "./fixtures/mock-bond.mjs";

test("file preview trusts inline response MIME and download names use the disposition", () => {
  const headers = (type, disposition) => new Headers({ "content-type": type, "content-disposition": disposition });
  const pdf = inspectDocumentFile(headers("application/pdf", "inline; filename*=utf-8''%E5%85%AC%E5%8F%B8%20%E7%99%BB%E8%AE%B0.pdf"), "metadata.pdf");
  assert.deepEqual(pdf, { format: "pdf", filename: "公司 登记.pdf" });
  assert.deepEqual(inspectDocumentFile(headers("image/png; charset=binary", 'inline; filename="证据.png"'.replace("证据","evidence")), "metadata.png"),
    { format: "image", filename: "evidence.png" });
  assert.equal(inspectDocumentFile(headers("application/pdf", 'attachment; filename="actual.pdf"'), "meta.pdf").format, "download");
  assert.equal(inspectDocumentFile(headers("image/svg+xml", "inline"), "meta.svg").format, "download");
  assert.equal(inspectDocumentFile(headers("image/tiff", "inline"), "meta.tif").format, "download");
  assert.deepEqual(inspectDocumentFile(headers("text/plain", 'attachment; filename="wrong;name.txt"'), "fallback.txt"),
    { format: "download", filename: "wrong;name.txt" });
  assert.equal(inspectDocumentFile(headers("text/plain", "attachment; filename*=utf-8''%2e%2e%2Fx.txt"), "fallback.txt").filename, "x.txt");
  assert.equal(inspectDocumentFile(headers("text/plain", "attachment; filename*=utf-8''%ZZ"), "metadata.txt").filename, "metadata.txt");
});

test("image thumbnails cover historical file names and raster MIME without treating PDFs as images", () => {
  assert.equal(isDocumentImage({ filename: "scan.JPG", mime: "application/octet-stream" }), true);
  assert.equal(isDocumentImage({ filename: "scan", mime: "image/png" }), true);
  assert.equal(isDocumentImage({ filename: "scan.tiff" }), true);
  assert.equal(isDocumentImage({ filename: "scan.pdf", mime: "application/pdf" }), false);
  assert.equal(isDocumentImage({ filename: "scan.svg", mime: "image/svg+xml" }), false);
});

test("document APIs share Cookie session, preserve OCR line breaks, 404 messages and handle 401", async () => {
  let expired = 0;
  let step = 0;
  const calls = [];
  const api = createBondApi(async (path, opts) => {
    calls.push([path, opts.credentials]);
    step++;
    if (step === 1) return new Response(new Uint8Array([37, 80, 68, 70]), {
      headers: { "Content-Type": "application/pdf", "Content-Disposition": "inline" }
    });
    if (step === 2) return Response.json({ text: "第一行\n<script>仅为原文</script>\n末行" });
    if (step === 3) return Response.json({ text: "" });
    return Response.json({ detail: step === 4 ? "文件已丢失" : "请先登录" }, { status: step === 4 ? 404 : 401 });
  }, () => expired++);
  assert.deepEqual([...new Uint8Array(await (await api.documentFile(310)).arrayBuffer())], [37, 80, 68, 70]);
  assert.equal((await api.documentText(310)).text, "第一行\n<script>仅为原文</script>\n末行");
  assert.equal((await api.documentText(311)).text, "");
  await assert.rejects(api.documentFile(399), { status: 404, message: "文件已丢失" });
  await assert.rejects(api.documentText(310), { status: 401 });
  assert.equal(expired, 1);
  assert.deepEqual(calls.map(([url]) => url), ["/api/documents/310/file", "/api/documents/310/text",
    "/api/documents/311/text", "/api/documents/399/file", "/api/documents/310/text"]);
  assert.ok(calls.every(([,credentials]) => credentials === "same-origin"));
});

test("sources link only to existing documents in the open case", () => {
  const docs = [{ id: 310, filename: "original.pdf" }];
  assert.deepEqual(fieldSourceEntries([
    { document_id: 310 }, { document_id: 999, filename: "历史来源" }, { filename: "人工录入" }, {}
  ], docs), [
    { name: "original.pdf", document: docs[0] },
    { name: "历史来源", document: undefined },
    { name: "人工录入", document: undefined }
  ]);
});

test("rapid switching, closing and expiry prevent older results from being applied", async () => {
  let epoch = 0;
  let shown = "";
  let finish;
  const reader = createDocumentRequest(() => epoch);
  const older = reader.start();
  const delayed = new Promise(resolve => { finish = resolve; }).then(value => {
    if (older.current()) shown = value;
  });
  const newer = reader.start();
  if (newer.current()) shown = "new";
  finish("old OCR");
  await delayed;
  assert.equal(shown, "new");
  assert.equal(older.signal.aborted, true);
  reader.cancel();
  assert.equal(newer.current(), false);
  const expired = reader.start();
  epoch++;
  assert.equal(expired.current(), false);
});

test("synthetic document endpoints return file headers, empty text and legacy ownership statuses", { timeout: 25000 }, async () => {
  const server = createMockBackend();
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const origin = "http://127.0.0.1:" + server.address().port;
  async function login(user) {
    const response = await fetch(origin + "/api/auth/login", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: user.username, password })
    });
    assert.equal(response.status, 200);
    await response.json();
    return { Cookie: response.headers.get("set-cookie").split(";", 1)[0] };
  }
  try {
    const headers = await login(staff);
    const get = path => fetch(origin + "/api/documents/" + path, { headers });
    const pdf = await get("310/file");
    assert.deepEqual(inspectDocumentFile(pdf.headers, ""), { format: "pdf", filename: "合成 公司登记.pdf" });
    assert.match(await pdf.text(), /^%PDF-/);
    assert.equal(inspectDocumentFile((await get("311/file")).headers, "").format, "image");
    const attachment = await get("312/file");
    assert.deepEqual(inspectDocumentFile(attachment.headers, ""), { format: "download", filename: "合成 附件.txt" });
    assert.match(await attachment.text(), /第二行/);
    assert.match((await (await get("310/text")).json()).text, /第一行\n<b>原文标记，只作为文本<\/b>\n合成 OCR 末行/);
    assert.equal((await (await get("311/text")).json()).text, "");
    for (const [path, detail] of [["320/file", "档案不存在"], ["320/text", "档案不存在"],
      ["999/file", "文件不存在"], ["313/file", "文件已丢失"]]) {
      const response = await get(path);
      assert.equal(response.status, 404);
      assert.equal((await response.json()).detail, detail);
    }
    const adminDoc = await fetch(origin + "/api/documents/320/file", { headers: await login(admin) });
    assert.equal(adminDoc.status, 200);
    await adminDoc.body?.cancel();
    await (await fetch(origin + "/api/auth/logout", { headers, method: "POST" })).json();
    assert.equal((await get("310/text")).status, 401);
  } finally {
    await new Promise(resolve => {
      server.close(resolve);
      server.closeAllConnections();
    });
  }
});
