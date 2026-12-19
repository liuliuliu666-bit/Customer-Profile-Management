import { createServer } from "node:http";
import { createHash, randomUUID } from "node:crypto";
import { Readable } from "node:stream";
import { readFileSync } from "node:fs";
import { mockBatchRoute } from "./mock-batch.mjs";
import { mockSortingRoutes } from "./mock-sorting.mjs";

export const admin = { id: 2, username: "admin", display_name: "体验管理员", role: "admin" };
export const staff = { id: 1, username: "example_staff", display_name: "体验用户", role: "user" };
export const superadmin = { id: 3, username: "superadmin", display_name: "体验超级管理员", role: "superadmin" };
export const password = "12345678";
const mockAccounts = [staff, admin, superadmin];
const accountById = id => mockAccounts.find(item => item.id === id);
const canViewAll = user => user?.role === "admin" || user?.role === "superadmin";

const cases = [
  { case_no: "K9001", company_name: "EXAMPLE WEST LLC", owner_id: 1, status: "needs_review", company_state: "CA",
    archive_date: "2026-11-25", batch_seq: "01", case_type: "client", owner_username: staff.username,
    batch_id: 2, batch_name: "2026-11-25 客户批次",
    person: "SAMPLE PERSON", doc_count: 5, required_present: 5, required_total: 6, error_count: 1,
    updated_at: "2026-11-25T10:30:00+08:00" },
  { case_no: "Z9002", company_name: "EXAMPLE NORTH LLC", owner_id: 2, status: "archived", company_state: "NV",
    archive_date: "2026-11-24", batch_seq: "02", case_type: "own", owner_username: admin.username,
    batch_id: 1, batch_name: "2026-11-24 自有公司批次",
    person: "DEMO PERSON", doc_count: 6, required_present: 6, required_total: 6,
    updated_at: "2026-11-24T14:20:00+08:00" }
];
const caseBatches = [
  { id: 1, owner_id: 2, name: "2026-11-24 自有公司批次", note: "合成体验批次", created_at: "2026-11-24T09:00:00+08:00", case_type: "own" },
  { id: 2, owner_id: 1, name: "2026-11-25 客户批次", note: "客户公司材料", created_at: "2026-11-25T09:00:00+08:00", case_type: "client" }
];
const dayNames = new Map();
const cookieName = "bond_preview_session";
const csrfName = "bond_csrf_preview";

function syntheticPdf() {
  const stream = "BT /F1 18 Tf 48 110 Td (Synthetic BOND formation) Tj ET";
  const blocks = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 360 180] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    "<< /Length " + stream.length + " >>\nstream\n" + stream + "\nendstream"
  ];
  let contents = "%PDF-1.4\n";
  const offsets = blocks.map((block, index) => {
    const offset = contents.length;
    contents += String(index + 1) + " 0 obj\n" + block + "\nendobj\n";
    return offset;
  });
  const xref = contents.length;
  contents += "xref\n0 6\n0000000000 65535 f \n" +
    offsets.map(offset => String(offset).padStart(10, "0") + " 00000 n \n").join("") +
    "trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n" + xref + "\n%%EOF\n";
  return Buffer.from(contents);
}

const demoDocuments = [
  { id: 310, filename: "synthetic-formation.pdf", download: "合成 公司登记.pdf", doc_type: "company_registration", role: "primary",
    engine: "pdf_text", mime: "application/pdf", page_count: 1, contents: syntheticPdf(),
    text: "合成 OCR 第一行\n<b>原文标记，只作为文本</b>\n合成 OCR 末行" },
  { id: 314, filename: "synthetic-ein.png", doc_type: "ein_letter", role: "primary", mime: "image/png", page_count: 1,
    contents: readFileSync(new URL("./manual-review-source.png", import.meta.url)), text: "SYNTHETIC EIN 00-000012" },
  { id: 311, filename: "synthetic-witness.png", doc_type: "identity_front", role: "witness", mime: "image/png", page_count: 1,
    contents: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j2ZsAAAAASUVORK5CYII=", "base64"), text: "" },
  { id: 312, filename: "synthetic-note.txt", download: "合成 附件.txt", doc_type: "contacts", role: "primary",
    mime: "text/plain; charset=utf-8", contents: Buffer.from("合成附件\n第二行\n"), attachment: true, text: "合成附件\n第二行" },
  { id: 313, filename: "synthetic-missing.pdf", doc_type: "other", role: "primary", mime: "application/pdf", text: "" }
];
const otherDocument = { id: 320, filename: "synthetic-private.txt", mime: "text/plain; charset=utf-8",
  contents: Buffer.from("合成归属文件"), attachment: true, text: "合成归属文件" };

function documentMetadata(doc, created_at) {
  const { id, filename, doc_type, role, mime, engine, page_count } = doc;
  return { id, filename, doc_type, role, mime, engine, page_count, created_at, size: doc.contents?.length };
}

const extensions = new Set(["pdf", "png", "jpg", "jpeg", "txt"]);
const mimeTypes = { pdf: "application/pdf", png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg",
  webp: "image/webp", tif: "image/tiff", tiff: "image/tiff", bmp: "image/bmp", txt: "text/plain", md: "text/markdown" };
const mib = 1024 * 1024;
const digest = contents => createHash("sha256").update(contents).digest("hex");
const reviewFields = [
  { key: "company.name", label: "公司法定名称", group: "company", kind: "company_name", required: true },
  { key: "company.ein", label: "联邦税号 EIN", group: "company", kind: "ein", required: true },
  { key: "company.principal_address", label: "主要办公地址", group: "company", kind: "address" },
  { key: "person.id_number", label: "证件号码", group: "person", kind: "id_number", sensitive: true },
  { key: "contact.email", label: "联系邮箱", group: "contact", kind: "email" }
];
const fieldDefinitions = new Map(reviewFields.map(item => [item.key, item]));

function demoCompanyCandidateGroups(value) {
  return [
    {
      value,
      normalized_value: "EXAMPLE WEST LLC",
      group_key: "EXAMPLEWESTLLC",
      status: "suggested",
      rejected: false,
      sources: [{ document_id: 310, filename: "synthetic-formation.pdf", page: 1, bbox: [.1, .2, .62, .3] }],
      variants: [
        { value, normalized_value: "EXAMPLE WEST LLC", variant_kind: "exact", rejected: false,
          sources: [{ document_id: 310, filename: "synthetic-formation.pdf", page: 1, bbox: [.1, .2, .62, .3] }] },
        { value: "EXAMPLE WEST L.L.C.", normalized_value: "EXAMPLE WEST LLC", variant_kind: "format_variant", rejected: false,
          sources: [{ document_id: 314, filename: "synthetic-ein.png", page: 1 }] },
      ],
    },
    {
      value: "EXAMPLE EAST LLC",
      normalized_value: "EXAMPLE EAST LLC",
      group_key: "EXAMPLEEASTLLC",
      status: "conflict",
      rejected: true,
      hard_reason: "document_subject_conflict",
      sources: [{ document_id: 314, filename: "synthetic-ein.png", page: 1 }],
      rejected_sources: [{ document_id: 314, filename: "synthetic-ein.png", page: 1 }],
      variants: [{ value: "EXAMPLE EAST LLC", normalized_value: "EXAMPLE EAST LLC", variant_kind: "exact",
        rejected: true, hard_reason: "document_subject_conflict",
        sources: [{ document_id: 314, filename: "synthetic-ein.png", page: 1 }] }],
    },
  ];
}
const wrongEin = "00-000012";
const einMatches = value => /^\d{2}-\d{7}$/.test(value || "");

function normalizeReviewValue(kind, value) {
  const trimmed = value.trim();
  if (kind === "email") return trimmed.toLowerCase().match(/[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}/)?.[0] || "";
  if (kind === "ein") {
    const digits = trimmed.replace(/\D/g, "");
    return digits.length === 9 ? digits.slice(0, 2) + "-" + digits.slice(2) : trimmed.replace(/\s+/g, "");
  }
  if (kind === "id_number") return trimmed.replace(/\s+/g, "").toUpperCase();
  return trimmed.replace(/\s+/g, " ").toUpperCase();
}
class UploadLimit extends Error {}

export function createMockBackend({ quickLogin = false, extraArchiveRows = 0, beforeDocument = async () => {},
  recognition = "async", now = Date.now, fileLimit = 80 * mib, totalLimit = 200 * mib, batchDelay = 240 } = {}) {
  const sessions = new Map();
  const archives = [...cases.map(row => ({ ...row })), ...Array.from({ length: extraArchiveRows }, (_, index) => ({
    ...cases[0], case_no: "K" + (9100 + index), company_name: "EXAMPLE FIXTURE " + (index + 1) + " LLC"
  }))];
  const documents = new Map([
    ["K9001", demoDocuments.map(doc => ({ ...doc }))], ["Z9002", [{ ...otherDocument }]]
  ]);
  const jobs = new Map();
  const failNext = new Set();
  const reprocessResults = new Map();
  const manualEdits = new Map();
  const addressChecks = new Map();
  const uploadedCases = new Set();
  let nextArchive = 1, nextDocument = 1000, nextJob = 1, nextBatch = 3;
  const batches = caseBatches.map(row => ({ ...row }));
  const batchRoute = mockBatchRoute({ delay: batchDelay, now, allowedExtensions: extensions,
    createArchive: createBatchArchive, demoFailures: quickLogin });
  const sortingRoute = mockSortingRoutes();
  return createServer((req, res) => void route(req, res).catch(() => {
    res.writeHead(400, { "Content-Type": "application/json" }).end('{"detail":"无效的演示请求"}');
  }));

  function startSession(user) {
    const token = randomUUID();
    sessions.set(token, user);
    return cookieName + "=" + token + "; Path=/; SameSite=Lax; HttpOnly";
  }

  function csrfCookie(token) {
    return csrfName + "=" + token + "; Path=/; SameSite=Lax";
  }

  function canView(row, user) {
    return row && (canViewAll(user) || row.owner_id === user.id);
  }

  function finishRecognition(row, task = {}) {
    for (const doc of documents.get(row.case_no) ?? []) {
      if (doc.textSample === undefined || (!task.force && doc.text !== undefined)) continue;
      doc.text = doc.textSample;
      doc.engine = doc.text ? "synthetic_text" : undefined;
    }
    const evidence = companyEvidence(row);
    if (evidence) row.company_name = evidence.value;
    else if (row.case_no === "K9001") row.company_name = cases[0].company_name;
    row.status = evidence ? "recognized" : "needs_review";
    if (task.kind === "reprocess") {
      const number = (reprocessResults.get(row.case_no)?.number ?? 0) + 1;
      reprocessResults.set(row.case_no, { number, force: task.force });
      row.updated_at = new Date(now()).toISOString();
    }
    for (const [key, value] of manualEdits.get(row.case_no) ?? []) {
      if (!value) manualEdits.get(row.case_no).delete(key);
    }
    if (manualEdits.has(row.case_no)) updateReviewStatus(row);
  }

  function companyEvidence(row) {
    for (const doc of documents.get(row.case_no) ?? []) {
      if (doc.role !== "primary") continue;
      const value = /^Company legal name:\s*([^\r\n]+)/m.exec(doc.text ?? "")?.[1].trim();
      if (value) return { value, doc };
    }
  }

  function isActive(job) {
    return job?.status === "queued" || job?.status === "running";
  }

  function refreshJobs(row) {
    const items = jobs.get(row.case_no) ?? [];
    for (const job of items.filter(isActive)) {
      const elapsed = now() - job.started;
      const demoReprocess = quickLogin && job.kind === "reprocess";
      if (elapsed >= (demoReprocess ? 5600 : 3200)) {
        if (recognition === "failed" || job.failOnce) {
          Object.assign(job, { status: "failed", error_message: "合成识别任务失败" });
        } else {
          finishRecognition(row, job);
          Object.assign(job, { status: "succeeded", progress: 100, message: "合成识别已完成" });
        }
      } else if (elapsed >= (demoReprocess ? 4000 : 900)) {
        Object.assign(job, { status: "running", progress: 60, message: "正在生成合成 OCR 结果" });
      }
    }
    return items;
  }

  function startRecognition(row, kind = "recognize", force = false) {
    if (recognition === "sync") {
      finishRecognition(row, { kind, force });
      return null;
    }
    const items = refreshJobs(row);
    const active = items.find(job => job.kind === kind && isActive(job));
    if (active) {
      if (force) active.force = 1;
      return active;
    }
    const job = { id: nextJob++, case_no: row.case_no, kind, force: Number(force),
      failOnce: kind === "reprocess" && failNext.delete(row.case_no), status: "queued", progress: 0, started: now() };
    jobs.set(row.case_no, [job, ...items]);
    return job;
  }

  function withReprocessResult(detail) {
    const run = reprocessResults.get(detail.case.case_no);
    if (!run) return detail;
    const key = "demo.recognition_revision";
    const value = "第 " + run.number + " 轮 · " + (run.force ? "强制 OCR" : "重新识别");
    return {
      ...detail,
      fields: [...detail.fields, { key, label: "合成识别轮次", group: "company", value, method: "rule", status: "auto" }],
      validations: [...detail.validations, { code: "synthetic_reprocess", status: "info",
        message: "合成校验已更新 · " + value, field_key: key }],
      summary: { ...detail.summary, infos: (detail.summary.infos ?? 0) + 1, field_count: (detail.summary.field_count ?? 0) + 1 }
    };
  }

  function updateReviewStatus(row) {
    const edits = manualEdits.get(row.case_no);
    if (edits?.has("company.name")) row.company_name = edits.get("company.name");
    if (row.case_no !== "K9001") {
      row.status = row.company_name || [...(edits?.values() ?? [])].some(Boolean) ? "recognized" : "draft";
      return;
    }
    row.error_count = Number(!einMatches(edits?.get("company.ein") ?? wrongEin));
    row.required_present = row.error_count ? 5 : 6;
    row.status = row.error_count ? "needs_review" : "recognized";
  }

  function withManualReview(detail) {
    const number = detail.case.case_no;
    const values = manualEdits.get(number);
    if (!values?.size) return detail;
    const fields = [...detail.fields];
    for (const [key, value] of values) {
      const index = fields.findIndex(field => field.key === key);
      const current = fields[index];
      const next = { ...fieldDefinitions.get(key), ...current, value, method: "manual", status: "verified",
        confidence: 1, sources: current?.sources?.length ? current.sources : [{ filename: "人工录入" }] };
      if (index === -1) fields.push(next);
      else fields[index] = next;
    }
    return { ...detail, fields, address_check: addressChecks.get(number) ?? detail.address_check,
      summary: { ...detail.summary, field_count: fields.filter(field => field.value).length } };
  }

  function caseDetail(row) {
    const stored = documents.get(row.case_no) ?? [];
    const caseData = { ...row, owner_name: accountById(row.owner_id)?.display_name ?? admin.display_name,
      created_at: row.created_at || row.updated_at, ...(row.status === "archived" ? { archived_at: row.updated_at } : {}) };
    if (row.case_no === "Z9002" && !uploadedCases.has(row.case_no)) {
      return withManualReview({ case: caseData, documents: [], fields: [], validations: [], summary: {}, meta: {} });
    }
    if (row.case_no !== "K9001" && !row.case_no.startsWith("K91")) {
      const evidence = companyEvidence(row);
      const fields = evidence ? [{ ...fieldDefinitions.get("company.name"),
        value: evidence.value, sources: [{ document_id: evidence.doc.id, filename: evidence.doc.filename }] }] : [];
      return withReprocessResult(withManualReview({ case: caseData, documents: stored.map(doc => documentMetadata(doc, row.updated_at)),
        fields, validations: [], summary: { field_count: fields.length }, meta: {} }));
    }
    const document = demoDocuments[0];
    const einValid = einMatches(manualEdits.get(row.case_no)?.get("company.ein") ?? wrongEin);
    return withReprocessResult(withManualReview({
      case: caseData, documents: (stored.length ? stored : demoDocuments).map(item => documentMetadata(item, row.updated_at)),
      attachments: [], address_check: null,
      fields: [
        { ...fieldDefinitions.get("company.name"), value: row.company_name,
          required: true, sensitive: false, confidence: .98, method: "rule", status: "auto",
          sources: [{ document_id: document.id, filename: document.filename }],
          candidate_groups: demoCompanyCandidateGroups(row.company_name),
          conflict_scope: "document",
          conflict_reasons: [{ code: "document_subject_conflict", scope: "document",
            message: "「synthetic-ein.png」内出现多个规范化公司名候选，仅该文件候选被拒绝", document_id: 314 }] },
        { ...fieldDefinitions.get("company.ein"), value: wrongEin, confidence: .86, method: "vision_ocr", status: "conflict",
          sources: [{ document_id: 314, filename: "synthetic-ein.png" }] },
        { ...fieldDefinitions.get("company.principal_address"), value: "", sources: [] },
        { ...fieldDefinitions.get("person.id_number"), value: "SYNTHETIC-ID",
          required: false, sensitive: true, status: "verified", method: "manual", sources: [{ filename: "人工录入" }] },
        { ...fieldDefinitions.get("contact.email"), value: "manual-reviewed@example.invalid",
          required: false, status: "verified", method: "manual", sources: [{ filename: "人工录入" }] }
      ],
      validations: [
        { code: "company.ein_format", status: einValid ? "pass" : "error",
          message: einValid ? "合成校验：EIN 格式通过" : "合成校验：EIN 格式不正确", field_key: "company.ein" },
        { code: "company_name_present", status: "pass", message: "合成校验：公司名称已识别", field_key: "company.name" }
      ],
      summary: { errors: Number(!einValid), warnings: 0, infos: 0, passed: einValid ? 2 : 1,
        field_count: 4, required_present: einValid ? 2 : 1, required_total: 2 },
      meta: { doc_types: { company_registration: "公司注册文件", ein_letter: "联邦税号通知" } }
    }));
  }

  function batchAutoName(day, caseType = "") {
    const label = caseType === "own" ? "自有公司" : caseType === "client" ? "客户公司" : "";
    return label ? `${day} ${label}批次` : `${day} 批次`;
  }

  function createCaseBatch(owner, name = "", note = "", archiveName = "", caseType = "") {
    const day = new Date(now()).toLocaleDateString("sv-SE", { timeZone: "Asia/Shanghai" });
    const cleanType = ["own", "client"].includes(caseType) ? caseType : "";
    const cleanArchiveName = String(archiveName || "").trim().slice(0, 120);
    if (cleanArchiveName && cleanArchiveName !== day && !dayNames.has(day)) dayNames.set(day, cleanArchiveName);
    const existing = batches.find(item => !item.deleted_at && item.owner_id === owner
      && (item.case_type ?? "") === cleanType
      && new Date(item.created_at).toLocaleDateString("sv-SE", { timeZone: "Asia/Shanghai" }) === day);
    if (existing) return existing;
    const batch = { id: nextBatch++, owner_id: owner, note, case_type: cleanType,
      name: String(name || "").trim().slice(0, 120) || batchAutoName(day, cleanType),
      created_at: new Date(now()).toISOString() };
    batches.push(batch);
    return batch;
  }

  function createArchive(owner, caseType, note, number = "", batchId = null) {
    const timestamp = new Date(now()).toISOString();
    let caseNo = number;
    while (!caseNo || (!number && archives.some(item => item.case_no === caseNo))) caseNo = "BOND-DEMO-" + nextArchive++;
    const batch = batches.find(item => item.id === batchId) ?? null;
    const row = { case_no: caseNo, owner_id: owner, owner_username: accountById(owner)?.username ?? admin.username,
      note, created_at: timestamp, updated_at: timestamp, case_type: caseType, status: "draft", company_name: "", person: "",
      batch_id: batch?.id ?? null, batch_name: batch?.name ?? null };
    archives.unshift(row);
    return row;
  }

  function storeMaterials(row, planned, role) {
    const stored = documents.get(row.case_no) ?? [];
    documents.set(row.case_no, stored);
    const hashes = new Set(stored.filter(doc => doc.contents).map(doc => digest(doc.contents)));
    const outcome = { added: 0, skipped: [] };
    for (const { filename, extension, contents } of planned) {
      const sha = digest(contents);
      if (hashes.has(sha)) { outcome.skipped.push(filename); continue; }
      hashes.add(sha);
      const mime = mimeTypes[extension] || "application/octet-stream";
      stored.push({ id: nextDocument++, filename, contents, mime, role, doc_type: "other",
        attachment: mime !== "application/pdf" && !mime.startsWith("image/"),
        textSample: ["txt", "md"].includes(extension) ? contents.toString("utf8") : "" });
      outcome.added++;
    }
    row.doc_count = stored.length;
    row.updated_at = new Date(now()).toISOString();
    uploadedCases.add(row.case_no);
    return outcome;
  }

  function createBatchArchive(batch, group, files, issues) {
    if (!batch.archive_batch_id) {
      batch.archive_batch_id = createCaseBatch(batch.owner, batch.batch_name ?? "", batch.note,
        batch.archive_name ?? "", batch.case_type).id;
    }
    const note = [batch.note, "来源文件夹：" + group.folder_name,
      issues.length && "资料问题：" + issues.map(item => item.name + "（" + item.reason + "）").join("、")].filter(Boolean).join("；");
    const row = createArchive(batch.owner, batch.case_type, note, "", batch.archive_batch_id);
    const prefix = /^(\d{4})(\d{2})(\d{2})(\d{2})(?:\D|$)/.exec(group.folder_name);
    if (prefix) {
      row.archive_date = prefix.slice(1, 4).join("-");
      row.batch_seq = prefix[4];
    }
    storeMaterials(row, files.map(file => ({ filename: file.original_name,
      extension: file.original_name.split(".").at(-1).toLowerCase(), contents: file.bytes })), "primary");
    return { caseNo: row.case_no, job: startRecognition(row) };
  }

  async function upload(request, respond, user, target) {
    const tooMuch = `本次上传总量超过 ${totalLimit / mib}MB 上限`;
    if (Number(request.headers["content-length"]) > totalLimit) return respond(413, { detail: tooMuch });
    let size = 0;
    async function* read() {
      for await (const chunk of request.iterator({ destroyOnReturn: false })) {
        size += chunk.length;
        if (size > totalLimit) throw new UploadLimit(tooMuch);
        yield chunk;
      }
    }
    let form;
    try {
      form = await new Response(Readable.toWeb(Readable.from(read())), {
        headers: { "Content-Type": request.headers["content-type"] ?? "" }
      }).formData();
    } catch (error) {
      if (error instanceof UploadLimit) return respond(413, { detail: tooMuch });
      return respond(400, { detail: "无法读取上传表单" });
    }
    const files = form.getAll("files");
    if (!files.length || files.some(file => !(file instanceof File))) {
      return respond(422, { detail: [{ loc: ["body", "files"], msg: "Field required", type: "missing" }] });
    }
    const requestedType = String(form.get("case_type") ?? "").trim().toLowerCase();
    const number = target ?? String(form.get("case_no") ?? "").trim();
    if (!target && !["own", "client"].includes(requestedType)) {
      return respond(400, { detail: "请选择档案类型：自有公司(own) 或 客户公司(client)" });
    }
    if (!target && number && !/^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$/.test(number)) {
      return respond(400, { detail: "档案编号只能包含字母、数字、- 和 _，长度 1-40" });
    }
    let row = archives.find(item => item.case_no === number);
    if ((target || row) && !canView(row, user)) return respond(404, { detail: "档案不存在" });
    const role = form.get("role") ?? "primary";
    if (role !== "primary" && role !== "witness") return respond(400, { detail: "文件角色只能是 primary 或 witness" });
    const large = files.find(file => file.size > fileLimit);
    if (large) return respond(413, { detail: `${large.name} 超过单文件上限 ${fileLimit / mib}MB` });
    const planned = [];
    for (const file of files) {
      const filename = file.name.split(/[\\/]/).at(-1);
      const extension = /(?<=.)\.([^.]+)$/.exec(filename)?.[1].toLowerCase();
      if (!extensions.has(extension)) {
        return respond(400, { detail: `不支持的文件类型：${extension ? "." + extension : "无扩展名"}` });
      }
      const contents = Buffer.from(await file.arrayBuffer());
      planned.push({ filename, extension, contents });
    }
    // Recheck after parsing to preserve explicit-number reuse and ownership across concurrent requests.
    row = archives.find(item => item.case_no === number);
    if (row && !canView(row, user)) return respond(404, { detail: "档案不存在" });
    if (!row) {
      const note = String(form.get("note") ?? "");
      const requestedBatch = Number(form.get("batch_id") || 0);
      let batch = requestedBatch ? batches.find(item => !item.deleted_at && item.id === requestedBatch
        && (canViewAll(user) || item.owner_id === user.id)) : null;
      if (requestedBatch && !batch) return respond(404, { detail: "批次档案不存在" });
      if (batch?.case_type && batch.case_type !== requestedType) {
        return respond(400, { detail: "公司类型与所选子档案不一致" });
      }
      if (!batch) batch = createCaseBatch(user.id, String(form.get("batch_name") ?? ""), note,
        String(form.get("archive_name") ?? ""), requestedType);
      row = createArchive(user.id, requestedType, note, number, batch.id);
    }
    refreshJobs(row);
    const outcome = storeMaterials(row, planned, role);
    const job = startRecognition(row);
    return respond(target ? 200 : 201, { ...caseDetail(row), upload: outcome, job });
  }

  async function route(request, response) {
    const url = new URL(request.url, "http://127.0.0.1");
    const respond = (status, data, headers = {}) => response.writeHead(status, {
      "Content-Type": "application/json", "Cache-Control": "no-store", ...headers
    }).end(JSON.stringify(data));

    if (quickLogin && request.method === "GET" && url.pathname === "/api/demo/start") {
      response.writeHead(303, { Location: "/", "Cache-Control": "no-store",
        "Set-Cookie": startSession(admin) }).end();
      return;
    }
    if (request.method === "GET" && url.pathname === "/api/auth/csrf") {
      const token = randomUUID();
      return respond(200, { csrf_token: token }, { "Set-Cookie": csrfCookie(token) });
    }
    if (url.pathname === "/api/auth/login" && request.method === "POST") {
      let input = "";
      for await (const chunk of request) {
        input += chunk;
        if (input.length > 2048) return respond(413, { detail: "请求过大" });
      }
      const payload = JSON.parse(input);
      const user = mockAccounts.find(item => item.username === payload.username);
      if (!user || payload.password !== password) return respond(401, { detail: "用户名或密码错误" });
      const csrf = request.headers.cookie?.split(";").map(value => value.trim())
        .find(value => value.startsWith(csrfName + "="))?.slice(csrfName.length + 1);
      if (csrf && request.headers["x-csrf-token"] !== csrf) return respond(403, { detail: "CSRF 校验失败" });
      return respond(200, { user }, { "Set-Cookie": startSession(user) });
    }
    const cookie = request.headers.cookie?.split(";").map(value => value.trim())
      .find(value => value.startsWith(cookieName + "="))?.slice(cookieName.length + 1);
    const user = sessions.get(cookie);
    if (!user) return respond(401, { detail: "请先登录" });
    if (url.pathname === "/api/auth/me") return respond(200, { user });
    if (url.pathname === "/api/auth/logout" && request.method === "POST") {
      sessions.delete(cookie);
      return respond(200, { ok: true }, { "Set-Cookie": cookieName + "=; Path=/; Max-Age=0; HttpOnly" });
    }
    const demoFailure = quickLogin && url.pathname.match(/^\/api\/demo\/cases\/([^/]+)\/fail-next-recognition$/);
    if (demoFailure && request.method === "POST") {
      const number = decodeURIComponent(demoFailure[1]);
      if (!canView(archives.find(item => item.case_no === number), user)) return respond(404, { detail: "档案不存在" });
      failNext.add(number);
      return respond(200, { ok: true });
    }
    if (/^\/api\/upload-batches(?:\/|$)/.test(url.pathname)) return batchRoute(request, respond, user, url);
    if (/^\/api\/sorting(?:\/|$)/.test(url.pathname)) return sortingRoute(request, respond, user, url);
    const documentRoute = url.pathname.match(/^\/api\/documents\/(\d+)\/(file|text)$/);
    if (documentRoute && request.method === "GET") {
      const id = Number(documentRoute[1]);
      const entry = [...documents].find(([, items]) => items.some(item => item.id === id));
      const doc = entry?.[1].find(item => item.id === id);
      if (!doc) return respond(404, { detail: "文件不存在" });
      const row = archives.find(item => item.case_no === entry[0]);
      if (!canView(row, user)) return respond(404, { detail: "档案不存在" });
      refreshJobs(row);
      await beforeDocument(id, documentRoute[2]);
      if (documentRoute[2] === "text") {
        return respond(200, { id, filename: doc.filename, doc_type: doc.doc_type, engine: doc.engine,
          page_count: doc.page_count, text: doc.text ?? "" });
      }
      if (!doc.contents) return respond(404, { detail: "文件已丢失" });
      const name = doc.download || doc.filename;
      const filename = encodeURIComponent(name) === name ? 'filename="' + name + '"'
        : "filename*=utf-8''" + encodeURIComponent(name);
      response.writeHead(200, { "Content-Type": doc.mime, "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff", "Content-Disposition": (doc.attachment ? "attachment; " : "inline; ") + filename
      }).end(doc.contents);
      return;
    }
    if (url.pathname === "/api/cases" && request.method === "POST") return upload(request, respond, user);
    const fieldAction = url.pathname.match(/^\/api\/cases\/([^/]+)\/fields\/(.+)$/);
    if (fieldAction && request.method === "PATCH") {
      const field = fieldDefinitions.get(decodeURIComponent(fieldAction[2]));
      if (!field) return respond(404, { detail: "字段不存在" });
      const row = archives.find(item => item.case_no === decodeURIComponent(fieldAction[1]));
      let body = "";
      for await (const chunk of request) {
        body += chunk;
        if (body.length > 32768) return respond(413, { detail: "请求过大" });
      }
      const input = JSON.parse(body)?.value ?? "";
      if (typeof input !== "string") return respond(422, { detail: "字段值必须是字符串" });
      const value = normalizeReviewValue(field.kind, input);
      if (["email", "ein"].includes(field.kind) && input && !value) {
        return respond(400, { detail: field.label + " 格式不正确" });
      }
      if (!canView(row, user)) return respond(404, { detail: "档案不存在" });
      const edits = manualEdits.get(row.case_no) ?? new Map();
      edits.set(field.key, value);
      manualEdits.set(row.case_no, edits);
      row.updated_at = new Date(now()).toISOString();
      updateReviewStatus(row);
      if (field.kind === "address" && value) {
        addressChecks.set(row.case_no, { conclusion: "pass", conclusion_label: "模拟通过", checked_at: row.updated_at, simulated: true });
      }
      return respond(200, caseDetail(row));
    }
    const caseAction = url.pathname.match(/^\/api\/cases\/([^/]+)\/(documents|jobs|reprocess)$/);
    if (caseAction) {
      const caseNo = decodeURIComponent(caseAction[1]);
      if (caseAction[2] === "documents" && request.method === "POST") return upload(request, respond, user, caseNo);
      if (caseAction[2] === "jobs" && request.method === "GET") {
        const row = archives.find(item => item.case_no === caseNo);
        if (!canView(row, user)) return respond(404, { detail: "档案不存在" });
        const jobs = refreshJobs(row);
        const limit = Math.max(1, Math.min(Number(url.searchParams.get("limit")) || 20, 200));
        return respond(200, { items: jobs.slice(0, limit), active: jobs.find(isActive) || null });
      }
      if (caseAction[2] === "reprocess" && request.method === "POST") {
        const row = archives.find(item => item.case_no === caseNo);
        if (!canView(row, user)) return respond(404, { detail: "档案不存在" });
        const job = startRecognition(row, "reprocess", url.searchParams.get("force") === "true");
        return respond(200, { ...caseDetail(row), job });
      }
    }
    const jobAction = url.pathname.match(/^\/api\/jobs\/(\d+)\/(retry|cancel)$/);
    if (jobAction && request.method === "POST") {
      const id = Number(jobAction[1]);
      const row = archives.find(item => jobs.get(item.case_no)?.some(job => job.id === id));
      if (!row) return respond(404, { detail: "任务不存在" });
      if (!canView(row, user)) return respond(404, { detail: "档案不存在" });
      const job = refreshJobs(row).find(job => job.id === id);
      if (jobAction[2] === "retry") {
        if (job.status === "running") return respond(409, { detail: "任务正在运行，无法重试" });
        Object.assign(job, { status: "queued", progress: 0, message: null, error_message: null, started: now(), failOnce: false });
      } else {
        if (job.status !== "queued") return respond(409, { detail: "只有排队中的任务可以取消" });
        Object.assign(job, { status: "cancelled", message: "已取消" });
      }
      return respond(200, { job });
    }
    const batchDeleteMatch = url.pathname.match(/^\/api\/case-batches\/(\d+)\/delete$/);
    if (batchDeleteMatch && request.method === "POST") {
      if (!canViewAll(user)) return respond(403, { detail: "没有删除子档案的权限" });
      const batch = batches.find(item => !item.deleted_at && item.id === Number(batchDeleteMatch[1])
        && (canViewAll(user) || item.owner_id === user.id));
      if (!batch) return respond(404, { detail: "批次档案不存在" });
      const deleted_cases = [];
      const stamp = now();
      for (const row of archives) {
        if (row.batch_id === batch.id && !row.deleted_at) {
          row.deleted_at = stamp;
          deleted_cases.push(row.case_no);
        }
      }
      batch.deleted_at = stamp;
      return respond(200, { deleted: true, batch_id: batch.id, deleted_cases, skipped: [], denied: [] });
    }
    const batchRouteMatch = url.pathname.match(/^\/api\/case-batches(?:\/(\d+)|\/day\/(\d{4}-\d{2}-\d{2}))?$/);
    if (batchRouteMatch && ["GET", "PATCH"].includes(request.method)) {
      let payload = {};
      if (request.method === "PATCH") {
        let raw = "";
        for await (const chunk of request) {
          raw += chunk;
          if (raw.length > 64 * 1024) return respond(413, { detail: "请求过大" });
        }
        try { payload = JSON.parse(raw || "{}"); } catch { return respond(400, { detail: "请求格式不正确" }); }
      }
      if (jobs.size) for (const row of archives) if (jobs.has(row.case_no)) refreshJobs(row);
      const visible = archives.filter(row => !row.deleted_at && (canViewAll(user) || row.owner_id === user.id));
      const visibleBatches = batches.filter(batch => !batch.deleted_at && (canViewAll(user) || batch.owner_id === user.id));
      const summary = batch => {
        const rows = visible.filter(row => row.batch_id === batch.id);
        const day = new Date(batch.created_at).toLocaleDateString("sv-SE", { timeZone: "Asia/Shanghai" });
        return { ...batch, day, owner_username: accountById(batch.owner_id)?.username ?? admin.username,
          total_cases: rows.length, needs_review: rows.filter(row => row.status === "needs_review").length,
          recognized: rows.filter(row => row.status === "recognized").length,
          draft: rows.filter(row => row.status === "draft").length,
          archived: rows.filter(row => row.status === "archived").length,
          issue_cases: rows.filter(row => row.error_count).length,
          last_updated: rows.map(row => row.updated_at).sort().at(-1) ?? null };
      };
      const items = visibleBatches.slice().sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)))
        .map(summary);
      const days = Object.values(items.reduce((groupedDays, item) => {
        const customName = dayNames.get(item.day) ?? "";
        const target = groupedDays[item.day] ??= { day: item.day, name: customName || item.day,
          custom_name: customName, batch_count: 0, total_cases: 0,
          needs_review: 0, recognized: 0, draft: 0, archived: 0, issue_cases: 0, last_updated: null };
        target.batch_count += 1;
        for (const key of ["total_cases", "needs_review", "recognized", "draft", "archived", "issue_cases"]) {
          target[key] += item[key] ?? 0;
        }
        target.last_updated = [target.last_updated, item.last_updated].filter(Boolean).sort().at(-1) ?? null;
        return groupedDays;
      }, {})).sort((a, b) => b.day.localeCompare(a.day));
      if (batchRouteMatch[2]) {
        const archive = days.find(item => item.day === batchRouteMatch[2]);
        if (!archive) return respond(404, { detail: "大档案不存在" });
        if (request.method === "GET") return respond(200, { archive });
        const clean = String(payload.name ?? "").trim().slice(0, 120);
        if (!clean || clean === archive.day) dayNames.delete(archive.day);
        else dayNames.set(archive.day, clean);
        const name = dayNames.get(archive.day) ?? "";
        return respond(200, { archive: { ...archive, name: name || archive.day, custom_name: name } });
      }
      if (batchRouteMatch[1]) {
        const batch = visibleBatches.find(item => item.id === Number(batchRouteMatch[1]));
        if (!batch) return respond(404, { detail: "批次档案不存在" });
        if (request.method === "GET") return respond(200, { batch: summary(batch) });
        const clean = String(payload.name ?? "").trim().slice(0, 120);
        const batchDay = new Date(batch.created_at).toLocaleDateString("sv-SE", { timeZone: "Asia/Shanghai" });
        batch.name = clean || batchAutoName(batchDay, batch.case_type);
        return respond(200, { batch: summary(batch) });
      }
      if (request.method === "PATCH") return respond(404, { detail: "批次档案入口不存在" });
      const day = url.searchParams.get("day") || "";
      const ungrouped = visible.filter(row => !row.batch_id);
      return respond(200, { items: day ? items.filter(item => item.day === day) : items, days, day: day || null, ungrouped: {
        total_cases: ungrouped.length, needs_review: ungrouped.filter(row => row.status === "needs_review").length,
        recognized: ungrouped.filter(row => row.status === "recognized").length,
        draft: ungrouped.filter(row => row.status === "draft").length,
        archived: ungrouped.filter(row => row.status === "archived").length,
        issue_cases: ungrouped.filter(row => row.error_count).length,
        last_updated: ungrouped.map(row => row.updated_at).sort().at(-1) ?? null
      } });
    }
    if (url.pathname === "/api/cases" && request.method === "GET") {
      for (const row of archives) if (jobs.has(row.case_no)) refreshJobs(row);
      const params = url.searchParams;
      const trash = params.get("deleted") === "1";
      const visible = archives.filter(row => (canViewAll(user) || row.owner_id === user.id)
        && (trash ? Boolean(row.deleted_at) : !row.deleted_at));
      const batchFilter = params.get("batch_id");
      const matches = (field, value) => field.toLowerCase().includes((value || "").trim().toLowerCase());
      const scoped = visible.filter(row =>
        matches(row.case_no, params.get("case_no")) && matches(row.company_name, params.get("company")) &&
        matches(row.person, params.get("person")) && (!canViewAll(user) || matches(row.owner_username, params.get("owner"))) &&
        (!params.get("case_type") || row.case_type === params.get("case_type")) && (params.get("has_errors") !== "1" || row.error_count) &&
        (!params.get("company_state") || row.company_state === params.get("company_state")) &&
        (!params.get("status") || row.status === params.get("status")) &&
        (params.get("completeness") !== "missing_company" || !row.company_name) &&
        (params.get("completeness") !== "complete" || (row.required_total && row.required_present === row.required_total)) &&
        (params.get("completeness") !== "incomplete" || (row.required_present ?? 0) < (row.required_total ?? 0)) &&
        (!batchFilter || (batchFilter === "ungrouped" ? !row.batch_id : String(row.batch_id) === batchFilter))
      );
      const limit = Number(params.get("limit") || 20);
      const offset = Number(params.get("offset") || 0);
      return respond(200, { items: scoped.slice(offset, offset + limit), total: scoped.length, offset, limit,
        stats: { total: scoped.length, archived: scoped.filter(row => row.status === "archived").length,
          review: scoped.filter(row => row.status === "needs_review").length, field_count: 0 } });
    }
    const detail = url.pathname.match(/^\/api\/cases\/([^/]+)$/);
    if (detail && request.method === "GET") {
      const number = decodeURIComponent(detail[1]);
      const row = archives.find(item => item.case_no === number && (canViewAll(user) || item.owner_id === user.id));
      if (!row) return respond(404, { detail: "档案不存在" });
      refreshJobs(row);
      return respond(200, caseDetail(row));
    }
    if (url.pathname === "/api/registry/case-counts") return respond(200, { counts: {} });
    return respond(404, { detail: "不存在" });
  }
}
