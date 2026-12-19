import test from "node:test";
import assert from "node:assert/strict";
import { once } from "node:events";
import { createBondApi } from "../src/bond/contract.ts";
import { batchManifest, checkNewBatchSize, describeManifestErrors, extraResumeFolders, groupDirectoryFiles, matchResumeBatch, maxBatchCases, syntheticBatchFiles } from "../src/bond/batch-directory.ts";
import { containerAsUploadFile, containerPreviewNotice, isContainerFilename } from "../src/bond/batch-container.ts";
import { mixedEntryAsUploadFile, mixedPreviewNotice } from "../src/bond/batch-mixed.ts";
import { describeBatchFailure, describeRecognitionFailure } from "../src/bond/batch-errors.ts";
import { checkSkippedFile, fileDigest, sha256Hex, skippableFileReason, uploadBatchFile, verifyBatchFiles } from "../src/bond/batch-transfer.ts";
import { folderLimitMessage, proposeFolderRange } from "../src/bond/folder-range.ts";
import { admin, createMockBackend, password, staff } from "./fixtures/mock-bond.mjs";

const bytes = "Company legal name: SYNTHETIC BATCH LLC\n".repeat(6);
const file = { name: "formation.txt", relative_path: "identity/formation.txt", size: bytes.length, mime: "text/plain" };
const input = { note: "acceptance", case_type: "client", cases: [
  { folder_key: "Batch/One", folder_name: "One", files: [file, { ...file, name: "empty.txt", relative_path: "empty.txt", size: 0 }] },
  { folder_key: "Batch/Two", folder_name: "Two", files: [file, { ...file, name: "skip.txt", relative_path: "skip.txt" }] }
] };

test("batch protocol checks hashes, resumes from missing chunks and preserves finished archives after cancellation", async () => {
  const server = createMockBackend({ batchDelay: 0 });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const base = "http://127.0.0.1:" + server.address().port;
  async function account(user) {
    const login = await fetch(base + "/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: user.username, password }) });
    assert.equal(login.status, 200);
    const cookie = login.headers.get("set-cookie").split(";", 1)[0];
    return createBondApi((path, options) => {
      const headers = new Headers(options.headers);
      headers.set("Cookie", cookie);
      return fetch(base + path, { ...options, headers });
    });
  }
  try {
    const owner = await account(admin);
    const other = await account(staff);
    const { batch } = await owner.createUploadBatch(input);
    const [one, two] = batch.cases;
    const first = one.files[0];
    const rejected = two.files[1];
    assert.equal((await other.listUploadBatches()).items.length, 0);
    await assert.rejects(other.getUploadBatch(batch.token), { status: 404 });
    const upload = (index, blob, hash) => owner.putUploadChunk(batch.token, first.token, index, blob, hash);
    const content = new File([bytes], file.name);
    const firstChunk = content.slice(0, first.chunk_size);
    await assert.rejects(upload(0, firstChunk, "0".repeat(64)), { status: 400 });
    await upload(0, firstChunk, await sha256Hex(firstChunk));
    assert.equal((await owner.getUploadFile(batch.token, first.token)).file.uploaded_chunks, 1);
    const sent = [];
    const client = { ...owner, putUploadChunk(...args) { sent.push(args[2]); return owner.putUploadChunk(...args); } };
    assert.equal((await uploadBatchFile(client, batch.token, first, content)).status, "uploaded");
    assert.deepEqual(sent.sort(), Array.from({ length: first.chunk_count - 1 }, (_, index) => index + 1));
    await owner.skipUploadFile(batch.token, rejected.token, "模拟放弃文件");
    const done = await owner.finalizeUploadCase(batch.token, one.token);
    assert.equal(done.status, "queued");
    assert.equal(done.file_issues[0].name, "empty.txt");
    assert.equal((await owner.finalizeUploadCase(batch.token, one.token)).case_no, done.case_no);
    const { batch: cancelled } = await owner.cancelUploadBatch(batch.token);
    assert.deepEqual(cancelled.cases.map(item => item.status), ["queued", "cancelled"]);
    assert.equal((await owner.caseDetail(done.case_no)).documents.length, 1);
    await assert.rejects(other.cancelUploadBatch(batch.token), { status: 404 });
  } finally {
    await new Promise(resolve => { server.close(resolve); server.closeAllConnections(); });
  }
});

test("folder collection API accepts a no-sheet parent collection and preserves source metadata", async () => {
  const server = createMockBackend({ batchDelay: 0 });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const base = "http://127.0.0.1:" + server.address().port;
  try {
    const login = await fetch(base + "/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: admin.username, password }) });
    const cookie = login.headers.get("set-cookie").split(";", 1)[0];
    const owner = createBondApi((path, options) => {
      const headers = new Headers(options.headers);
      headers.set("Cookie", cookie);
      return fetch(base + path, { ...options, headers });
    });
    const firstFile = new File([bytes], "Bushstone——ein.pdf", { type: "application/pdf" });
    const secondFile = new File([bytes], "Vashell——查重.png", { type: "image/png" });
    const manifest = batchManifest("合集回归", [
      { key: "11.4/2026110401Bushstone Meridian Advisory LLC",
        name: "2026110401Bushstone Meridian Advisory LLC",
        files: [{ file: firstFile, relativePath: firstFile.name }], rejected: [] },
      { key: "11.4/2026110402Vashell Crest Business Services LLC",
        name: "2026110402Vashell Crest Business Services LLC",
        files: [{ file: secondFile, relativePath: secondFile.name }], rejected: [] }
    ], "own", undefined, "", "", "collection", "11.4");
    const { batch } = await owner.createUploadBatch(manifest);
    assert.equal(batch.source, "collection");
    assert.equal(batch.source_name, "11.4");
    assert.equal(batch.sheet, null);
    assert.equal(batch.total_cases, 2);
    for (const group of batch.cases) {
      const uploaded = await uploadBatchFile(owner, batch.token, group.files[0],
        new File([bytes], group.files[0].original_name));
      assert.equal(uploaded.status, "uploaded");
      const receipt = await owner.finalizeUploadCase(batch.token, group.token);
      assert.equal(receipt.status, "queued");
    }
    assert.equal((await owner.getUploadBatch(batch.token)).batch.status, "completed");
  } finally {
    await new Promise(resolve => { server.close(resolve); server.closeAllConnections(); });
  }
});

test("mixed collection API uploads folders, Excel and archives into one preview batch", async () => {
  const server = createMockBackend({ batchDelay: 0 });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const base = "http://127.0.0.1:" + server.address().port;
  try {
    const login = await fetch(base + "/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: admin.username, password }) });
    const cookie = login.headers.get("set-cookie").split(";", 1)[0];
    const owner = createBondApi((path, options) => {
      const headers = new Headers(options.headers);
      headers.set("Cookie", cookie);
      return fetch(base + path, { ...options, headers });
    });
    const payloads = {
      "11.4/2026110401One LLC/ein.pdf": "Company legal name: ONE LLC\n",
      "11.4/公司地址表.xlsx": "synthetic address workbook",
      "11.4/2026110402Two LLC/补充.zip": "synthetic archive",
      "11.4/散落说明.txt": "synthetic loose file"
    };
    const { mixed } = await owner.createUploadMixed({
      case_type: "own", root_name: "11.4", note: "混合回归",
      entries: Object.entries(payloads).map(([relative_path, body]) => ({ relative_path, size: body.length }))
    });
    assert.equal(mixed.total_files, 4);
    const byPath = new Map(mixed.entries.map(entry => [entry.relative_path, entry]));
    for (const [relativePath, body] of Object.entries(payloads)) {
      const entry = byPath.get(relativePath);
      const local = new File([body], relativePath.split("/").at(-1));
      let latest = entry;
      const client = {
        getUploadFile: async () => ({ file: mixedEntryAsUploadFile(latest) }),
        putUploadChunk: async (_batch, _file, _index, blob, checksum, signal) => {
          const result = await owner.putUploadMixedChunk(mixed.token, entry.token, 0, blob, checksum, signal);
          latest = result.entry;
          return { file: mixedEntryAsUploadFile(latest) };
        },
        completeUploadFile: async () => ({ file: mixedEntryAsUploadFile(latest) })
      };
      const uploaded = await uploadBatchFile(client, mixed.token, mixedEntryAsUploadFile(entry), local);
      assert.equal(uploaded.status, "uploaded");
    }
    const parsed = await owner.completeUploadMixed(mixed.token);
    assert.equal(parsed.mixed.status, "parsed");
    assert.equal(parsed.mixed.preview.sheet.original_name, "公司地址表.xlsx");
    assert.ok(parsed.mixed.preview.cases.some(group => group.folder_name === "待确认公司"));
    assert.ok(mixedPreviewNotice(parsed.mixed.preview).includes("未识别公司地址表") === false);
    const { batch } = await owner.confirmUploadMixed(mixed.token);
    assert.equal(batch.source, "mixed");
    assert.equal(batch.source_name, "11.4");
    assert.ok(batch.total_cases >= 2);
    for (const group of batch.cases) {
      const receipt = await owner.finalizeUploadCase(batch.token, group.token);
      assert.equal(receipt.status, "queued");
    }
    assert.equal((await owner.getUploadBatch(batch.token)).batch.status, "completed");
  } finally {
    await new Promise(resolve => { server.close(resolve); server.closeAllConnections(); });
  }
});

test("directory grouping follows the old first-level rule and shows exclusions, zero-byte files and nested paths", () => {
  const direct = new File(["synthetic"], "root.txt");
  Object.defineProperty(direct, "webkitRelativePath", { value: "BOND 合成批次/root.txt" });
  const groups = groupDirectoryFiles([...syntheticBatchFiles(), direct]);
  assert.equal(groups.length, 3);
  assert.equal(groups[0].rejected[0].relativePath, ".DS_Store");
  assert.equal(groups[1].files[0].relativePath, "补充/登记材料.txt");
  assert.equal(groups[1].files[1].file.size, 0);
  const manifest = batchManifest(" test ", groups, "own");
  assert.equal(manifest.note, "test");
  assert.equal(manifest.cases[2].folder_name, "BOND 合成批次");
  assert.equal(manifest.cases[0].files.length, 1);
  const named = batchManifest(" test ", groups, "own", undefined, " 自定义日期批次 ", " 自定义大档案 ");
  assert.equal(named.batch_name, "自定义日期批次");
  assert.equal(named.archive_name, "自定义大档案");
  const collection = batchManifest(" test ", [groups[1]], "own", undefined, "", "", "collection", " 11.4 ");
  assert.equal(collection.source, "collection");
  assert.equal(collection.source_name, "11.4");
  assert.equal("company_sheet" in collection, false);
});

test("Office material is included while unsupported formats stay out of the manifest", () => {
  const pdf = new File(["pdf"], "identity.pdf");
  Object.defineProperty(pdf, "webkitRelativePath", { value: "Parent/Company/identity.pdf" });
  const office = new File(["office"], "电话邮箱.docx");
  Object.defineProperty(office, "webkitRelativePath", { value: "Parent/Company/电话邮箱.docx" });
  const other = new File(["binary"], "unsupported.bin");
  Object.defineProperty(other, "webkitRelativePath", { value: "Parent/Company/unsupported.bin" });
  const groups = groupDirectoryFiles([pdf, office, other]);
  assert.equal(groups.length, 1);
  assert.equal(groups[0].files.length, 2);
  assert.equal(groups[0].files[0].relativePath, "identity.pdf");
  assert.equal(groups[0].files[1].relativePath, "电话邮箱.docx");
  assert.equal(groups[0].rejected[0].relativePath, "unsupported.bin");
  assert.equal(groups[0].rejected[0].reason, "文件类型不支持");
});

test("continuous selections skip unavailable rows, support deselection and count previously added folders", () => {
  const rows = ["A", null, "B", "C", "D"];
  const add = (keys, from, to, already, limit) => proposeFolderRange(rows, new Set(keys), from, to, true, already, limit);
  assert.deepEqual([...add(["D"], 0, 3, 1, 5).selection], ["D", "A", "B", "C"]);
  assert.deepEqual(add(["A"], 0, 4, 2, 5), { total: 6, selection: null });
  assert.deepEqual([...proposeFolderRange(rows, new Set(["A", "B", "C", "D"]), 3, 1, false, 1, 5).selection], ["A", "D"]);
  assert.match(folderLimitMessage(501, 0, 500), /需减少 1 个.*当前 0 个选择已保留/);
});

test("new manifest refuses a single over-limit company without splitting it", () => {
  const [group] = groupDirectoryFiles(syntheticBatchFiles());
  assert.throws(() => checkNewBatchSize([{ ...group, files: Array(201).fill(group.files[0]) }]), /200/);
  const large = { ...group.files[0], file: { size: 512 * 1024 ** 2 } };
  assert.deepEqual(checkNewBatchSize([{ ...group, files: [large] }]).length, 1);
  const overflow = { ...group.files[0], file: { size: 512 * 1024 ** 2 + 1 } };
  assert.throws(() => checkNewBatchSize([{ ...group, files: [...group.files, overflow] }]), /512 MiB/);
});

test("new manifest enforces 500 without truncation", () => {
  const original = Array.from({ length: maxBatchCases + 1 }, (_, index) => ({
    key: "Batch/" + index, name: "Company " + index, rejected: [],
    files: [{ file: new File(["fixture"], "material.txt"), relativePath: "material.txt" }]
  }));
  assert.equal(maxBatchCases, 500);
  assert.equal(batchManifest("", original.slice(0, -1), "own").cases.length, 500);
  assert.throws(() => checkNewBatchSize(original), /500 个公司目录/);
  assert.throws(() => batchManifest("", original, "own"), /500 个公司目录/);
  const batch = { cases: original.map((group, index) => ({
    status: "uploading", folder_key: group.key, folder_name: group.name,
    files: [{ token: String(index), original_name: "material.txt", relative_path: "material.txt", size: 7 }]
  })) };
  assert.equal(matchResumeBatch(original, batch).size, 501);
});

test("synthetic API accepts 499 and 500 folders and rejects 501 before creating a batch", async () => {
  const server = createMockBackend({ batchDelay: 0 });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const base = "http://127.0.0.1:" + server.address().port;
  try {
    const login = await fetch(base + "/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: admin.username, password }) });
    const headers = { "Content-Type": "application/json", Cookie: login.headers.get("set-cookie").split(";", 1)[0] };
    const groups = Array.from({ length: 501 }, (_, index) => ({
      folder_key: "Parent/" + index, folder_name: "Company " + index, files: [file]
    }));
    const submit = count => fetch(base + "/api/upload-batches", { method: "POST", headers,
      body: JSON.stringify({ case_type: "client", cases: groups.slice(0, count) }) });
    const rejected = await submit(501);
    assert.equal(rejected.status, 400);
    assert.match((await rejected.json()).detail, /每批最多 500 个公司目录/);
    const empty = await fetch(base + "/api/upload-batches", { headers });
    assert.equal((await empty.json()).items.length, 0);
    for (const count of [499, 500]) {
      const accepted = await submit(count);
      assert.equal(accepted.status, 201);
      assert.equal((await accepted.json()).batch.total_cases, count);
    }
  } finally {
    await new Promise(resolve => { server.close(resolve); server.closeAllConnections(); });
  }
});

test("batch errors expose distinct Origin, CSRF, format and over-limit labels", () => {
  assert.match(describeBatchFailure({ status: 403, detail: "请求来源不在允许列表" }), /Origin/);
  assert.match(describeBatchFailure({ status: 403, detail: "CSRF 校验失败" }), /CSRF/);
  assert.match(describeBatchFailure({ status: 400, detail: "文件路径、类型或大小无效" }), /文件格式或大小/);
  assert.match(describeBatchFailure({ status: 413, message: "请求超出本地上传限制" }), /超出限制/);
  assert.match(describeBatchFailure({ status: 507,
    message: "本地存储容量不足：当前已用 8.0 GB，上限 8.0 GB" }), /存储容量不足.*当前已用.*上限/);
  assert.match(describeBatchFailure({ status: 507,
    message: "本地存储容量不足：当前已用 99.8 GB，上限 100.0 GB" }), /100\.0 GB/);
  assert.match(describeBatchFailure({ status: 0, message: "暂时无法连接" }), /上传已中断/);
  assert.match(describeRecognitionFailure("护照机读区配对失败"), /护照分类或配对失败/);
  assert.match(describeRecognitionFailure("本地 OCR 执行失败"), /OCR/);
});

test("a stuck chunk times out as a retryable 408 without aborting the batch", async () => {
  const originalTimer = globalThis.setTimeout;
  globalThis.setTimeout = (callback, delay, ...args) =>
    originalTimer(callback, delay === 10_000 ? 0 : delay, ...args);
  try {
    const api = createBondApi((_url, options) => new Promise((_resolve, reject) => {
      options.signal.addEventListener("abort", () => reject(new DOMException("timeout", "TimeoutError")));
    }));
    await assert.rejects(
      api.putUploadChunk("batch", "file", 0, new Blob(["chunk"]), "0".repeat(64)),
      { status: 408, message: /上传分片超时/ });
  } finally {
    globalThis.setTimeout = originalTimer;
  }
});

test("resume validates relative paths and rejects same-size edited files or unverifiable partial data", async () => {
  const groups = groupDirectoryFiles(syntheticBatchFiles());
  const batch = { cases: groups.map((group, index) => ({
    status: "uploading", folder_key: group.key, folder_name: group.name,
    files: group.files.map(({ file, relativePath }, pos) => ({
      token: index + ":" + pos, original_name: file.name, relative_path: relativePath, size: file.size,
      uploaded_bytes: 0, uploaded_chunks: 0, status: file.size ? "pending" : "problem"
    }))
  })) };
  const matched = matchResumeBatch(groups, batch);
  const extra = { ...groups[0], key: "extra" };
  assert.deepEqual(extraResumeFolders([...groups, extra], batch), ["extra"]);
  assert.throws(() => matchResumeBatch([...groups, extra], batch), /原批次之外/);
  const digests = await verifyBatchFiles(matched, {});
  assert.equal(digests["0:0"], await sha256Hex(groups[0].files[0].file));
  assert.equal(await fileDigest(groups[0].files[0].file), digests["0:0"]);
  assert.throws(() => matchResumeBatch(groups.slice(1), batch), /缺少/);
  batch.cases[0].files[0].uploaded_bytes = 128;
  await assert.rejects(verifyBatchFiles(matched, {}), /缺少.*记录/);
  const edited = matchResumeBatch(groupDirectoryFiles(syntheticBatchFiles(true)), batch);
  await assert.rejects(verifyBatchFiles(edited, digests), /SHA-256/);
  assert.deepEqual(await verifyBatchFiles(matched, digests), digests);
});

test("manifest validation locates files without displaying raw server inputs", () => {
  const error = { loc: ["body", "cases", 0, "files", 0, "relative_path"],
    type: "string_too_long", input: "raw ignored" };
  const message = describeManifestErrors([error, error, error, error], input);
  assert.match(message, /One \/ identity\/formation.txt \/ 相对路径：长度超限/);
  assert.match(message, /另有 1 项问题/);
  assert.equal(message.includes(error.input), false);
});

test("transfer retries transient chunk errors and blocks a mismatched merged file", async () => {
  const local = new File(["abcdef"], "a.txt");
  const file = { token: "file", size: local.size, relative_path: local.name, status: "pending",
    chunk_size: 3, uploaded_bytes: 3, missing_chunks: [1] };
  let calls = 0;
  const waits = [];
  const client = {
    async getUploadFile() { return { file }; },
    async putUploadChunk(batch, token, index, body, checksum) {
      assert.equal(index, 1);
      assert.equal(checksum, await sha256Hex(body));
      if (++calls === 1) throw Object.assign(new Error("network"), { status: 503 });
      return { file: { ...file, completed_chunks: [0, 1] } };
    },
    async completeUploadFile() { return { file: { ...file, status: "uploaded", sha256: "incorrect" } }; }
  };
  await assert.rejects(uploadBatchFile(client, "batch", file, local, {
    expectedDigest: await fileDigest(local), sleeper: async delay => { waits.push(delay); }
  }), /合并后的文件 SHA-256/);
  assert.equal(calls, 2);
  assert.deepEqual(waits, [1000]);
});

test("only an explicitly skippable rejection for the same file can advance", () => {
  const detail = { code: "upload_file_rejected", file_token: "file", can_skip: true, message: "服务端拒收" };
  assert.equal(skippableFileReason({ status: 422, detail }, "file"), detail.message);
  for (const status of [0, 401, 403, 404, 409, 413, 429, 503, 507]) {
    assert.equal(skippableFileReason({ status, detail }, "file"), "");
  }
  assert.equal(skippableFileReason({ status: 400, detail: "分片 SHA256 校验失败" }, "file"), "");
  assert.equal(skippableFileReason({ status: 422, detail }, "different-file"), "");
  assert.equal(skippableFileReason({ status: 422, detail: { ...detail, can_skip: false } }, "file"), "");
  assert.throws(() => checkSkippedFile({ token: "file", status: "pending" }, "file"), /未确认跳过/);
  assert.throws(() => checkSkippedFile({ token: "other", status: "skipped" }, "file"), /未确认跳过/);
  assert.equal(checkSkippedFile({ token: "file", status: "skipped" }, "file").status, "skipped");
});

test("a concurrent batch error overrides a file skip and an unconfirmed chunk never finalizes", async () => {
  const local = new File(["abcdef"], "a.txt");
  const file = { token: "file", size: local.size, relative_path: local.name, status: "pending", chunk_size: 3, uploaded_bytes: 0,
    missing_chunks: [0, 1] };
  let finalize = 0;
  const client = {
    async getUploadFile() { return { file }; },
    async putUploadChunk(_batch, _file, index) {
      if (index === 0) throw Object.assign(new Error("reject"), { status: 422,
        detail: { code: "upload_file_rejected", file_token: "file", can_skip: true, message: "拒收" } });
      throw Object.assign(new Error("storage"), { status: 507 });
    },
    async completeUploadFile() { finalize++; }
  };
  await assert.rejects(uploadBatchFile(client, "batch", file, local), { status: 507 });
  client.putUploadChunk = async () => ({ file });
  await assert.rejects(uploadBatchFile(client, "batch", file, local), /未确认接收分片/);
  assert.equal(finalize, 0);
});

test("bounded transport retries and digest progress can be cancelled without a partial digest", async () => {
  const local = new File(["abcdef"], "a.txt");
  const file = { token: "file", size: local.size, relative_path: local.name, status: "pending", chunk_size: 6, uploaded_bytes: 0,
    missing_chunks: [0] };
  let attempts = 0;
  const delays = [];
  const client = {
    async getUploadFile() { return { file }; },
    async putUploadChunk() {
      attempts++;
      throw Object.assign(new Error("offline"), { status: 0 });
    }
  };
  await assert.rejects(uploadBatchFile(client, "batch", file, local, {
    sleeper: async wait => { delays.push(wait); }
  }), /offline/);
  assert.equal(attempts, 5);
  assert.deepEqual(delays, [1000, 2000, 4000, 8000]);
  const controller = new AbortController();
  await assert.rejects(fileDigest(local, controller.signal, bytes => {
    assert.equal(bytes, local.size);
    controller.abort();
  }), { name: "AbortError" });
});


test("container upload state adapts to chunk protocol and preview notice", () => {
  const base = { token: "container", status: "uploading", case_type: "own", original_name: "11.4.zip",
    size: 256, uploaded_bytes: 128, uploaded_chunks: 1, chunk_size: 128, chunk_count: 2,
    completed_chunks: [0], missing_chunks: [1], expires_at: "2026-12-21T00:00:00Z" };
  assert.equal(isContainerFilename("materials.zip"), true);
  assert.equal(isContainerFilename("materials.xlsx"), true);
  assert.equal(isContainerFilename("materials.xlsm"), true);
  assert.equal(isContainerFilename("materials.docx"), true);
  assert.equal(isContainerFilename("materials.pdf"), true);
  assert.equal(isContainerFilename("materials.exe"), false);
  const uploading = containerAsUploadFile(base);
  assert.equal(uploading.status, "uploading");
  assert.deepEqual(uploading.missing_chunks, [1]);
  assert.equal(containerAsUploadFile({ ...base, status: "uploaded" }).status, "uploaded");
  assert.equal(containerAsUploadFile({ ...base, status: "parsed", missing_chunks: [] }).status, "uploaded");
  assert.equal(containerAsUploadFile({ ...base, status: "problem", error: "坏包" }).status, "problem");
  const preview = {
    cases: [], excluded: [], duplicates: [], warnings: [],
    summary: { companies: 18, files: 216, total_bytes: 2048, problem_files: 1,
      duplicate_files: 2, ignored_files: 3, has_company_sheet: false, sheet_rows: 0, warnings: 0 }
  };
  assert.equal(containerPreviewNotice(preview),
    "18 家公司 · 216 份材料 · 未包含公司地址表 · 1 份待补充 · 2 份重复内容 · 3 项已排除");
});


test("container API uploads chunks previews and confirms into the existing finalize pipeline", async () => {
  const server = createMockBackend({ batchDelay: 0 });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const base = "http://127.0.0.1:" + server.address().port;
  try {
    const login = await fetch(base + "/api/auth/login", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ username: admin.username, password }) });
    assert.equal(login.status, 200);
    const cookie = login.headers.get("set-cookie").split(";", 1)[0];
    const owner = createBondApi((path, options) => {
      const headers = new Headers(options.headers);
      headers.set("Cookie", cookie);
      return fetch(base + path, { ...options, headers });
    });
    const local = new Blob(["synthetic container bytes"]);
    const { container } = await owner.createUploadContainer({
      name: "11.4.zip", size: local.size, case_type: "own", note: "容器回归", pdf_mode: "auto"
    });
    assert.equal(container.status, "uploading");
    assert.equal(container.pdf_mode, "auto");
    const part = local.slice(0, container.chunk_size);
    const uploaded = await owner.putUploadContainerChunk(container.token, 0, part, await sha256Hex(part));
    assert.equal(uploaded.container.status, local.size <= container.chunk_size ? "uploaded" : "uploading");
    if (uploaded.container.status !== "uploaded") {
      const tail = local.slice(container.chunk_size);
      assert.equal((await owner.putUploadContainerChunk(container.token, 1, tail, await sha256Hex(tail))).container.status, "uploaded");
    }
    const parsed = await owner.completeUploadContainer(container.token);
    assert.equal(parsed.container.status, "parsed");
    assert.equal(parsed.container.preview.summary.companies, 1);
    const sourceCase = parsed.container.preview.cases[0];
    const renamed = await owner.updateUploadContainerPreview(container.token, { cases: [{
      folder_key: sourceCase.folder_key, folder_name: "Renamed LLC",
      file_tokens: sourceCase.files.map(item => item.token)
    }] });
    assert.equal(renamed.container.preview.cases[0].folder_name, "Renamed LLC");
    const { batch } = await owner.confirmUploadContainer(container.token);
    assert.equal(batch.source, "container");
    assert.equal(batch.source_name, "11.4.zip");
    assert.equal(batch.cases[0].folder_name, "Renamed LLC");
    assert.equal(batch.cases[0].files[0].status, "uploaded");
    const receipt = await owner.finalizeUploadCase(batch.token, batch.cases[0].token);
    assert.equal(receipt.status, "queued");
    assert.ok(receipt.case_no);
    const refreshed = await owner.getUploadBatch(batch.token);
    assert.equal(refreshed.batch.cases[0].case_no, receipt.case_no);
    assert.equal(refreshed.batch.status, "completed");
  } finally {
    await new Promise(resolve => { server.close(resolve); server.closeAllConnections(); });
  }
});
