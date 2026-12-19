import { createHash, randomUUID } from "node:crypto";
import { setTimeout as wait } from "node:timers/promises";
import limits from "../../src/bond/batch-limits.json" with { type: "json" };

const sha = bytes => createHash("sha256").update(bytes).digest("hex");
const isActive = batch => ["uploading", "failed"].includes(batch.status);
const isIssue = file => ["problem", "skipped", "missing"].includes(file.status);
const isReady = file => isIssue(file) || ["uploaded", "finalized"].includes(file.status);
const chunkSize = 128;
const token = () => randomUUID().replaceAll("-", "");
const sum = (items, select) => items.reduce((total, item) => total + select(item), 0);

function publicFile({ chunks, bytes, ...file }, includeIndexes = false) {
  return includeIndexes ? { ...file, completed_chunks: [...chunks.keys()].sort((a, b) => a - b),
    missing_chunks: Array.from({ length: file.chunk_count }, (_, index) => index).filter(index => !chunks.has(index)) } : file;
}

function accounting(cases) {
  const built = cases.filter(item => item.case_no);
  const count = status => built.filter(item => item.recognition_status === status).length;
  return {
    manifest_files: sum(cases, item => item.file_count),
    received_files: sum(cases, item => item.received_count ?? 0),
    deduped_files: sum(cases, item => item.dedupe_count ?? 0),
    mounted_files: sum(cases, item => item.mounted_count ?? 0),
    cases: cases.length, built_cases: built.length,
    recognized_cases: count("succeeded") + count("needs_review"),
    recognized_clean: count("succeeded"), needs_review: count("needs_review"),
    recognition_failed: count("failed"),
    recognition_pending: built.length - count("succeeded") - count("needs_review") - count("failed")
  };
}

function publicBatch({ owner, cases, ...batch }, includeCases = true, includeFiles = true) {
  const summary = { ...batch, sheet: batch.sheet ?? null,
    uploaded_bytes: sum(cases, item => sum(item.files, file => file.uploaded_bytes)) };
  if (!includeCases) return summary;
  const detailed = cases.map(({ files, ...item }) => {
    const received = files.filter(file => ["uploaded", "finalized"].includes(file.status)).length;
    const mounted = item.case_no ? files.filter(file => file.status === "finalized").length : 0;
    return { ...item, file_count: files.length, total_bytes: sum(files, file => file.size),
      uploaded_bytes: sum(files, file => file.uploaded_bytes),
      received_count: received, mounted_count: mounted, dedupe_count: 0,
      ...(includeFiles ? { files: files.map(file => publicFile(file)) } : {}) };
  });
  return { ...summary, cases: detailed, accounting: accounting(detailed) };
}

async function read(request, limit) {
  let size = 0;
  const blocks = [];
  for await (const block of request.iterator({ destroyOnReturn: false })) {
    size += block.length;
    if (size > limit) return null;
    blocks.push(block);
  }
  return Buffer.concat(blocks);
}

export function mockBatchRoute({ delay, now, createArchive, allowedExtensions, demoFailures = false }) {
  const batches = new Map();
  const containers = new Map();
  const mixedSessions = new Map();

  function containerContent(name, tokenValue) {
    return Buffer.from("Company legal name: CONTAINER SYNTHETIC " + tokenValue.slice(0, 6) + " LLC\n");
  }

  function containerPreview(container) {
    const content = containerContent(container.original_name, container.previewToken ?? "preview");
    const fileToken = container.previewToken ?? token();
    const folderName = container.original_name.replace(/\.(zip|xlsx|xlsm|docx|pdf)$/i, "").replace(/[\\/]+/g, " ").trim() || "待确认公司";
    const file = { token: fileToken, original_name: "formation.txt", relative_path: "formation.txt",
      size: content.length, status: "ready", error: null, sha256: sha(content), mime: "text/plain" };
    return { version: 1, cases: [{ folder_key: folderName, folder_name: folderName, file_count: 1,
      total_bytes: content.length, files: [file] }], excluded: [], duplicates: [], sheet: null, warnings: [],
      summary: { companies: 1, files: 1, total_bytes: content.length, problem_files: 0, duplicate_files: 0,
        ignored_files: 0, has_company_sheet: false, sheet_rows: 0, warnings: 0 } };
  }

  function publicContainer(container, detailed = false) {
    const count = Math.max(1, Math.ceil(container.size / chunkSize));
    const value = { token: container.token, status: container.status, case_type: container.case_type,
      note: container.note, batch_name: container.batch_name, archive_name: container.archive_name,
      pdf_mode: container.pdf_mode || "auto",
      original_name: container.original_name, size: container.size, error: container.error ?? null,
      sha256: container.sha256 ?? null, uploaded_bytes: container.uploaded_bytes, uploaded_chunks: container.uploaded_chunks,
      created_at: container.created_at, expires_at: container.expires_at, chunk_size: chunkSize, chunk_count: count,
      batch_token: container.batch_token ?? null, imported_at: container.imported_at ?? null };
    if (detailed) {
      const indexes = [...container.chunks.keys()].sort((a, b) => a - b);
      value.completed_chunks = indexes;
      value.missing_chunks = Array.from({ length: count }, (_, index) => index).filter(index => !container.chunks.has(index));
    }
    if (container.preview) value.preview = container.preview;
    return value;
  }
  function publicMixedEntry(entry, detailed = false) {
    const count = Math.max(1, Math.ceil(entry.size / chunkSize));
    const value = { token: entry.token, relative_path: entry.relative_path, original_name: entry.original_name,
      size: entry.size, status: entry.status, error: entry.error ?? null, sha256: entry.sha256 ?? null,
      uploaded_bytes: entry.uploaded_bytes, uploaded_chunks: entry.uploaded_chunks,
      chunk_size: chunkSize, chunk_count: count };
    if (detailed) {
      const indexes = [...entry.chunks.keys()].sort((a, b) => a - b);
      value.completed_chunks = indexes;
      value.missing_chunks = Array.from({ length: count }, (_, index) => index).filter(index => !entry.chunks.has(index));
    }
    return value;
  }

  function publicMixed(session, detailed = false) {
    const entries = [...session.entries.values()];
    const value = { token: session.token, status: session.status, case_type: session.case_type,
      note: session.note, batch_name: session.batch_name, archive_name: session.archive_name,
      root_name: session.root_name, error: session.error ?? null, created_at: session.created_at,
      expires_at: session.expires_at, batch_token: session.batch_token ?? null, imported_at: session.imported_at ?? null,
      total_files: entries.length, total_bytes: sum(entries, item => item.size),
      uploaded_bytes: sum(entries, item => item.uploaded_bytes),
      uploaded_files: entries.filter(item => ["uploaded", "problem"].includes(item.status)).length };
    if (detailed) value.entries = entries.map(item => publicMixedEntry(item, true));
    if (session.preview) value.preview = session.preview;
    return value;
  }

  function mixedCompany(entry) {
    const parts = entry.relative_path.split("/").filter(Boolean);
    const dirs = parts.slice(0, -1);
    const hint = /^(?:\d{10,})|\b(?:LLC|L\.?L\.?C\.?|INC\.?|CORP(?:ORATION)?\.?|LTD\.?|LIMITED|LLP|PLLC)\b/i;
    const marker = dirs.find(part => hint.test(part));
    if (marker) return marker;
    const meaningful = dirs.slice(1).filter(part => !/^(?:20\d{6}|\d{1,2}[.\-_]\d{1,2})$/.test(part));
    if (meaningful.length) return meaningful[meaningful.length - 1];
    const stem = entry.original_name.replace(/\.[^.]+$/, "");
    return hint.test(stem) ? stem : "待确认公司";
  }

  function mixedPreview(session) {
    const entries = [...session.entries.values()].filter(entry => entry.status !== "problem");
    let sheet = null;
    const groups = new Map();
    let archiveCount = 0, spreadsheetCount = 0, fileCount = 0;
    for (const entry of entries) {
      const lower = entry.original_name.toLowerCase();
      if (/\.(zip|7z|rar|tar|gz|tgz|bz2|tbz2|xz|txz)$/i.test(entry.original_name)) archiveCount += 1;
      else if (/\.xlsx?m?$/i.test(entry.original_name)) spreadsheetCount += 1;
      else fileCount += 1;
      if (/\.xlsx?m?$/i.test(entry.original_name) && /地址|地址表|address/i.test(entry.original_name) && !sheet) {
        sheet = { original_name: entry.original_name, origin_path: entry.relative_path, size: entry.size,
          sha256: entry.sha256, rows: 1 };
        continue;
      }
      const company = mixedCompany(entry);
      const isArchive = /\.(zip|7z|rar|tar|gz|tgz|bz2|tbz2|xz|txz)$/i.test(entry.original_name);
      const groupKey = company === "待确认公司" ? company : `${company}|${isArchive ? "archive" : "folder"}`;
      if (!groups.has(groupKey)) groups.set(groupKey, { name: company, files: [] });
      groups.get(groupKey).files.push({ token: entry.token, original_name: entry.original_name,
        relative_path: entry.original_name, size: entry.size, status: "ready", error: null,
        sha256: entry.sha256, mime: entry.original_name.endsWith(".png") ? "image/png" :
          entry.original_name.endsWith(".pdf") ? "application/pdf" : "text/plain",
        origin_path: entry.relative_path });
    }
    const groupValues = [...groups.values()];
    const cases = groupValues.map((group, index) => ({
      folder_key: group.name === "待确认公司" ? "__pending__" : `mixed-${index}-${group.name}`,
      folder_name: group.name, file_count: group.files.length,
      total_bytes: sum(group.files, file => file.size), files: group.files
    }));
    cases.sort((a, b) => (a.folder_name === "待确认公司" ? 1 : 0) - (b.folder_name === "待确认公司" ? 1 : 0) ||
      a.folder_name.localeCompare(b.folder_name));
    const duplicateNames = groupValues.map(group => group.name)
      .filter((name, index, values) => name !== "待确认公司" && values.indexOf(name) !== index);
    const warnings = [];
    if (groups.has("待确认公司")) warnings.push("存在待确认公司材料，请在预览中确认归属。");
    if (duplicateNames.length) warnings.push(`检测到 ${new Set(duplicateNames).size} 个同名公司分组，可在预览中合并或改名。`);
    const summary = { companies: cases.length, files: sum(cases, group => group.file_count),
      total_bytes: sum(cases, group => group.total_bytes), problem_files: 0, duplicate_files: 0,
      ignored_files: 0, has_company_sheet: Boolean(sheet), sheet_rows: sheet?.rows ?? 0, warnings: warnings.length,
      inputs: { archives: archiveCount, spreadsheets: spreadsheetCount, files: fileCount } };
    return { version: 1, container_kind: "mixed", cases, excluded: [], duplicates: [], sheet,
      warnings, summary };
  }

  return async (request, respond, user, url) => {
    const path = url.pathname.slice("/api/upload-batches".length).split("/").filter(Boolean).map(decodeURIComponent);
    const send = (status, detail) => respond(status, { detail });
    const visible = batch => batch && (user.role === "admin" || batch.owner === user.id);
    if (!path.length) {
      if (request.method === "GET") {
        const activeOnly = url.searchParams.get("active_only") !== "false";
        const limit = Number(url.searchParams.get("limit")) || 20;
        return respond(200, { items: [...batches.values()].reverse().filter(batch => visible(batch) && (!activeOnly || isActive(batch)))
          .slice(0, limit).map(batch => publicBatch(batch, false)) });
      }
      if (request.method === "POST") {
        const { note = "", batch_name = "", archive_name = "", case_type, cases, source = "folder", source_name = "" } =
          JSON.parse((await read(request, 32 * 1024 * 1024))?.toString() || "null") ?? {};
        if (!["own", "client"].includes(case_type)) return send(400, "请选择档案类型：自有公司(own) 或 客户公司(client)");
        if (!["folder", "collection"].includes(source)) return send(400, "批量上传来源无效");
        if (!Array.isArray(cases) || !cases.length || cases.length > limits.maxBatchCases) {
          return send(400, "每批最多 " + limits.maxBatchCases + " 个公司目录，请减少选择或拆成新批次。");
        }
        const keys = new Set();
        const groups = [];
        for (const { folder_key, folder_name, files } of cases) {
          if (!folder_key || !folder_name || keys.has(folder_key) || !files?.length) return send(400, "文件夹无效或重复");
          keys.add(folder_key);
          const paths = new Set();
          for (const { name, relative_path, size } of files) {
            const extension = /\.([^.]+)$/.exec(name)?.[1].toLowerCase();
            if (!relative_path || paths.has(relative_path) || !allowedExtensions.has(extension) || !Number.isSafeInteger(size) || size < 0) {
              return send(400, "文件路径、类型或大小无效");
            }
            paths.add(relative_path);
          }
          groups.push({ token: token(), folder_key, folder_name, case_no: null, status: "uploading",
            file_count: files.length, total_bytes: sum(files, file => file.size),
            files: files.map(({ name, relative_path, size, mime }) => ({
              token: token(), original_name: name, relative_path, size, mime, status: size ? "pending" : "problem",
              error: size ? null : "空文件（0 字节），待补充资料", sha256: null,
              uploaded_bytes: 0, uploaded_chunks: 0, chunk_size: chunkSize, chunk_count: Math.ceil(size / chunkSize), chunks: new Map()
            })) });
        }
        const total = sum(groups, group => group.total_bytes);
        const count = sum(groups, group => group.files.length);
        if (count > limits.maxBatchFiles || total > 50 * 1024 ** 3 || groups.some(group => group.files.some(file => file.size > 5 * 1024 ** 3))) {
          return send(400, "每批最多 20,000 份材料，请拆成新批次。");
        }
        const batch = { token: token(), owner: user.id, case_type, note, batch_name, archive_name,
          source, source_name: String(source_name || ""), cases: groups, status: "uploading",
          total_cases: groups.length, total_files: count, total_bytes: total,
          created_at: new Date(now()).toISOString(), expires_at: new Date(now() + 72 * 3600000).toISOString() };
        batches.set(batch.token, batch);
        return respond(201, { batch: publicBatch(batch) });
      }
    }

    if (path[0] === "containers") {
      if (path.length === 1) {
        if (request.method === "GET") {
          const activeOnly = url.searchParams.get("active_only") !== "false";
          return respond(200, { items: [...containers.values()].reverse()
            .filter(item => visible(item) && (!activeOnly || !["cancelled", "expired", "imported"].includes(item.status)))
            .map(item => publicContainer(item)) });
        }
        if (request.method === "POST") {
          const body = JSON.parse((await read(request, 64 * 1024))?.toString() || "null") ?? {};
          if (!["own", "client"].includes(body.case_type)) return send(400, "请选择档案类型：自有公司(own) 或 客户公司(client)");
          if (body.pdf_mode && !["auto", "attachments", "pages"].includes(body.pdf_mode)) return send(400, "PDF 处理方式无效");
          if (typeof body.name !== "string" || !/\.(zip|xlsx|xlsm|docx|pdf)$/i.test(body.name)
              || !Number.isSafeInteger(body.size) || body.size < 1) {
            return send(400, "请选择一个 ZIP、XLSX/XLSM、DOCX 或 PDF 容器文件");
          }
          const item = { token: token(), owner: user.id, status: "uploading", case_type: body.case_type,
            note: String(body.note || ""), batch_name: String(body.batch_name || ""), archive_name: String(body.archive_name || ""),
            pdf_mode: body.pdf_mode || "auto",
            original_name: body.name, size: body.size, chunks: new Map(), uploaded_bytes: 0, uploaded_chunks: 0,
            created_at: new Date(now()).toISOString(), expires_at: new Date(now() + 72 * 3600000).toISOString(), previewToken: token() };
          containers.set(item.token, item);
          return respond(201, { container: publicContainer(item, true) });
        }
      }
      const item = containers.get(path[1]);
      if (!visible(item)) return send(404, "容器上传任务不存在");
      if (path.length === 2 && request.method === "GET") return respond(200, { container: publicContainer(item, true) });
      if (path[2] === "chunks" && path.length === 4 && request.method === "PUT") {
        const index = Number(path[3]);
        const count = Math.max(1, Math.ceil(item.size / chunkSize));
        if (!Number.isInteger(index) || index < 0 || index >= count) return send(404, "分片序号无效");
        const expected = Math.min(chunkSize, item.size - index * chunkSize);
        const bytes = await read(request, expected);
        if (!bytes || bytes.length !== expected) return send(400, "分片大小不正确");
        if (sha(bytes) !== request.headers["x-chunk-sha256"]?.toLowerCase()) return send(400, "分片 SHA256 校验失败");
        if (delay) await wait(delay);
        if (item.status === "uploading") {
          item.chunks.set(index, bytes);
          item.uploaded_chunks = item.chunks.size;
          item.uploaded_bytes = sum([...item.chunks.values()], part => part.length);
          if (item.chunks.size === count) item.status = "uploaded";
        }
        return respond(200, { container: publicContainer(item, true) });
      }
      if (path[2] === "complete" && path.length === 3 && request.method === "POST") {
        if (item.status === "uploading") return send(409, "ZIP 容器分片尚未上传完整");
        if (item.status !== "parsed") {
          item.preview = containerPreview(item);
          item.status = "parsed";
        }
        return respond(200, { container: publicContainer(item, true) });
      }
      if (path[2] === "preview" && path.length === 3 && request.method === "PUT") {
        if (item.status !== "parsed" || !item.preview) return send(409, "只有已解析的容器预览允许调整分组");
        const body = JSON.parse((await read(request, 64 * 1024))?.toString() || "null") ?? {};
        if (!Array.isArray(body.cases) || !body.cases.length) return send(400, "分组数量无效");
        const original = new Map(item.preview.cases.flatMap(group => group.files.map(file => [file.token, file])));
        const seen = new Set();
        const cases = [];
        for (const group of body.cases) {
          if (!group || typeof group.folder_key !== "string" || !group.folder_key.trim()
              || typeof group.folder_name !== "string" || !group.folder_name.trim()
              || !Array.isArray(group.file_tokens) || !group.file_tokens.length) return send(400, "分组名称或文件列表无效");
          const files = [];
          for (const fileToken of group.file_tokens) {
            if (seen.has(fileToken) || !original.has(fileToken)) return send(400, "分组只能移动当前预览中的文件且每份文件必须唯一");
            seen.add(fileToken);
            files.push({ ...original.get(fileToken) });
          }
          cases.push({ folder_key: group.folder_key.trim(), folder_name: group.folder_name.trim(),
            file_count: files.length, total_bytes: sum(files, file => file.size), files });
        }
        if (seen.size !== original.size) return send(400, "存在未归入任何公司分组的文件");
        item.preview.cases = cases;
        item.preview.summary.companies = cases.length;
        item.preview.summary.files = sum(cases, group => group.file_count);
        item.preview.summary.total_bytes = sum(cases, group => group.total_bytes);
        return respond(200, { container: publicContainer(item, true) });
      }
      if (path[2] === "confirm" && path.length === 3 && request.method === "POST") {
        if (item.status !== "parsed" || !item.preview) return send(409, "请先完成 ZIP 容器解析并确认预览");
        if (item.batch_token && batches.has(item.batch_token)) return respond(200, { batch: publicBatch(batches.get(item.batch_token)) });
        const groups = item.preview.cases.map(group => ({
          token: token(), folder_key: group.folder_key, folder_name: group.folder_name, status: "uploading",
          files: group.files.map(file => ({ ...file, status: "uploaded",
            uploaded_bytes: file.size, uploaded_chunks: 1, chunk_size: chunkSize, chunk_count: 1,
            chunks: new Map(), bytes: containerContent(item.original_name, file.token) }))
        }));
        const batchToken = token();
        const batch = { token: batchToken, owner: item.owner, status: "uploading", case_type: item.case_type,
          note: item.note, batch_name: item.batch_name, archive_name: item.archive_name,
          source: "container", source_name: item.original_name,
          created_at: new Date(now()).toISOString(), expires_at: new Date(now() + 72 * 3600000).toISOString(),
          total_cases: groups.length, total_files: sum(groups, group => group.files.length),
          total_bytes: sum(groups, group => sum(group.files, file => file.size)), cases: groups };
        batches.set(batchToken, batch);
        item.status = "imported";
        item.batch_token = batchToken;
        item.imported_at = new Date(now()).toISOString();
        return respond(200, { batch: publicBatch(batch) });
      }
      if (path[2] === "cancel" && path.length === 3 && request.method === "POST") {
        item.status = "cancelled";
        return respond(200, { container: publicContainer(item, true) });
      }
      if (path[2] === "delete" && path.length === 3 && request.method === "POST") {
        containers.delete(item.token);
        return respond(200, { deleted: true });
      }
      return send(404, "ZIP 容器操作不存在");
    }
    if (path[0] === "mixed") {
      const visibleMixed = session => session && (user.role === "admin" || session.owner === user.id);
      const activeMixed = session => ["uploading", "uploaded", "parsed"].includes(session.status);
      if (path.length === 1) {
        if (request.method === "GET") {
          const activeOnly = url.searchParams.get("active_only") !== "false";
          const limit = Number(url.searchParams.get("limit")) || 20;
          return respond(200, { items: [...mixedSessions.values()].reverse()
            .filter(session => visibleMixed(session) && (!activeOnly || activeMixed(session)))
            .slice(0, limit).map(session => publicMixed(session, false)) });
        }
        if (request.method === "POST") {
          const body = JSON.parse((await read(request, 8 * 1024 * 1024))?.toString() || "null") ?? {};
          if (!["own", "client"].includes(body.case_type)) return send(400, "请选择档案类型：自有公司(own) 或 客户公司(client)");
          if (!Array.isArray(body.entries) || !body.entries.length) return send(400, "请选择至少一个本地文件");
          if (body.entries.length > limits.maxBatchFiles) return send(400, "混合合集文件数量超限");
          const session = { token: token(), owner: user.id, status: "uploading", case_type: body.case_type,
            note: String(body.note || ""), batch_name: String(body.batch_name || ""),
            archive_name: String(body.archive_name || ""), root_name: String(body.root_name || "混合合集"),
            created_at: new Date(now()).toISOString(), expires_at: new Date(now() + 72 * 3600000).toISOString(),
            entries: new Map() };
          const seen = new Set();
          for (const input of body.entries) {
            const relative = String(input?.relative_path || "").replaceAll("\\", "/").replace(/^\/+|\/+$/g, "");
            const size = input?.size;
            if (!relative || relative.includes("..") || seen.has(relative) || !Number.isSafeInteger(size) || size < 0) {
              return send(400, "混合合集文件清单无效");
            }
            seen.add(relative);
            const entry = { token: token(), session: session.token, relative_path: relative,
              original_name: relative.split("/").at(-1), size, status: size ? "pending" : "problem",
              error: size ? null : "空文件（0 字节），待补充资料", sha256: null,
              uploaded_bytes: 0, uploaded_chunks: 0, chunks: new Map() };
            session.entries.set(entry.token, entry);
          }
          mixedSessions.set(session.token, session);
          return respond(201, { mixed: publicMixed(session, true) });
        }
        return send(404, "混合合集上传入口不存在");
      }
      const session = mixedSessions.get(path[1]);
      if (!visibleMixed(session)) return send(404, "混合合集任务不存在");
      if (path.length === 2 && request.method === "GET") return respond(200, { mixed: publicMixed(session, true) });
      if (path[2] === "entries") {
        const entry = session.entries.get(path[3]);
        if (!entry) return send(404, "混合合集文件不存在");
        if (path.length === 4 && request.method === "GET") {
          return respond(200, { entry: publicMixedEntry(entry, true) });
        }
        if (path[4] === "chunks" && path.length === 6 && request.method === "PUT") {
          const index = Number(path[5]);
          if (entry.status === "uploaded") return respond(200, { entry: publicMixedEntry(entry, true) });
          if (entry.status !== "pending" || session.status !== "uploading") return send(409, "混合合集文件当前状态不允许继续上传");
          const count = Math.max(1, Math.ceil(entry.size / chunkSize));
          if (!Number.isInteger(index) || index < 0 || index >= count) return send(404, "分片序号无效");
          const expected = Math.min(chunkSize, entry.size - index * chunkSize);
          const bytes = await read(request, expected);
          if (!bytes || bytes.length !== expected) return send(400, "分片大小不正确");
          if (sha(bytes) !== request.headers["x-chunk-sha256"]?.toLowerCase()) return send(400, "分片 SHA256 校验失败");
          if (delay) await wait(delay);
          if (entry.chunks.has(index) && Buffer.compare(entry.chunks.get(index), bytes) !== 0) {
            return send(409, "已接收分片与本次内容不符，请重新上传");
          }
          entry.chunks.set(index, bytes);
          entry.uploaded_bytes = sum([...entry.chunks.values()], chunk => chunk.length);
          entry.uploaded_chunks = entry.chunks.size;
          if (entry.chunks.size === count) {
            entry.bytes = Buffer.concat(Array.from({ length: count }, (_, i) => entry.chunks.get(i)));
            entry.sha256 = sha(entry.bytes);
            entry.status = "uploaded";
            if ([...session.entries.values()].every(item => ["uploaded", "problem"].includes(item.status))) {
              session.status = "uploaded";
            }
          }
          return respond(200, { entry: publicMixedEntry(entry, true) });
        }
      }
      if (path[2] === "complete" && request.method === "POST") {
        if (!["uploading", "uploaded", "problem", "parsed"].includes(session.status)) return send(409, "混合合集当前状态不允许解析");
        if ([...session.entries.values()].some(entry => entry.status === "pending")) return send(409, "混合合集仍有文件未上传完成");
        if (!session.preview) session.preview = mixedPreview(session);
        session.status = "parsed";
        return respond(200, { mixed: publicMixed(session, true) });
      }
      if (path[2] === "preview" && request.method === "PUT") {
        if (session.status !== "parsed") return send(409, "只有已解析的混合合集预览允许调整分组");
        const body = JSON.parse((await read(request, 32 * 1024 * 1024))?.toString() || "null") ?? {};
        const cases = body.cases;
        if (!Array.isArray(cases) || !cases.length) return send(400, "分组数量需在 1–500 之间");
        const original = new Map(session.preview.cases.flatMap(group => group.files.map(file => [file.token, file])));
        const seen = new Set();
        const normalized = [];
        for (const group of cases) {
          if (!group || !group.folder_key || !group.folder_name || !Array.isArray(group.file_tokens) || !group.file_tokens.length) {
            return send(400, "分组名称或文件列表无效");
          }
          const files = [];
          for (const fileToken of group.file_tokens) {
            if (seen.has(fileToken) || !original.has(fileToken)) return send(400, "分组只能移动当前预览中的文件且每份文件必须唯一");
            seen.add(fileToken);
            files.push({ ...original.get(fileToken) });
          }
          normalized.push({ folder_key: group.folder_key, folder_name: group.folder_name,
            file_count: files.length, total_bytes: sum(files, file => file.size), files });
        }
        if (seen.size !== original.size) return send(400, "存在未归入任何公司分组的文件，请完成分组后再保存");
        session.preview.cases = normalized;
        session.preview.summary.companies = normalized.length;
        session.preview.summary.files = sum(normalized, group => group.file_count);
        session.preview.summary.total_bytes = sum(normalized, group => group.total_bytes);
        return respond(200, { mixed: publicMixed(session, true) });
      }
      if (path[2] === "confirm" && request.method === "POST") {
        if (session.status === "imported" && session.batch_token && batches.has(session.batch_token)) {
          return respond(200, { batch: publicBatch(batches.get(session.batch_token)) });
        }
        if (session.status !== "parsed" || !session.preview) return send(409, "请先完成混合合集解析并确认预览");
        const names = new Set();
        for (const group of session.preview.cases) {
          const name = group.folder_name.trim().toLowerCase();
          if (!name || names.has(name)) return send(409, "存在同名公司分组，请先在预览中合并或改名：" + group.folder_name);
          names.add(name);
        }
        const groups = session.preview.cases.map(group => ({
          token: token(), folder_key: group.folder_key, folder_name: group.folder_name, status: "uploading",
          files: group.files.map(file => {
            const uploaded = session.entries.get(file.token);
            const bytes = uploaded?.bytes || Buffer.from("SYNTHETIC MIXED " + file.original_name);
            return { ...file, status: "uploaded", uploaded_bytes: file.size, uploaded_chunks: 1,
              chunk_size: chunkSize, chunk_count: 1, chunks: new Map(), bytes,
              sha256: file.sha256 || sha(bytes) };
          })
        }));
        const batchToken = token();
        const sheet = session.preview.sheet ? { ...session.preview.sheet, status: "parsed", error: null,
          uploaded_bytes: session.preview.sheet.size, uploaded_chunks: 1, chunk_size: chunkSize,
          chunk_count: 1, completed_chunks: [0], missing_chunks: [] } : null;
        const batch = { token: batchToken, owner: session.owner, status: "uploading", case_type: session.case_type,
          note: session.note, batch_name: session.batch_name, archive_name: session.archive_name,
          source: "mixed", source_name: session.root_name, sheet,
          created_at: new Date(now()).toISOString(), expires_at: new Date(now() + 72 * 3600000).toISOString(),
          total_cases: groups.length, total_files: sum(groups, group => group.files.length),
          total_bytes: sum(groups, group => sum(group.files, file => file.size)), cases: groups };
        batches.set(batchToken, batch);
        session.status = "imported";
        session.batch_token = batchToken;
        session.imported_at = new Date(now()).toISOString();
        return respond(200, { batch: publicBatch(batch) });
      }
      if (path[2] === "cancel" && request.method === "POST") {
        if (session.status === "imported") return send(409, "已导入批次的混合合集不能取消");
        session.status = "cancelled";
        return respond(200, { mixed: publicMixed(session, true) });
      }
      if (path[2] === "delete" && request.method === "POST") {
        mixedSessions.delete(session.token);
        return respond(200, { deleted: true });
      }
      return send(404, "混合合集操作不存在");
    }
    const batch = batches.get(path[0]);
    if (!visible(batch)) return send(404, "批量上传任务不存在");
    if (path.length === 1 && request.method === "GET") {
      return respond(200, { batch: publicBatch(batch, true, url.searchParams.get("include_files") !== "false") });
    }
    if (path.length === 2 && path[1] === "cancel" && request.method === "POST") {
      if (batch.status === "completed") return send(409, "已完成批次不能取消");
      batch.status = "cancelled";
      for (const group of batch.cases.filter(group => group.status !== "queued")) {
        group.status = "cancelled";
        for (const file of group.files) { file.chunks.clear(); file.bytes = undefined; }
      }
      return respond(200, { batch: publicBatch(batch, true, false) });
    }
    if (path[1] === "files") {
      const file = batch.cases.flatMap(group => group.files).find(file => file.token === path[2]);
      if (!file) return send(404, "上传文件不存在");
      const result = () => respond(200, { file: publicFile(file, true) });
      if (path.length === 3 && request.method === "GET") return result();
      if (!isActive(batch)) return send(409, "批次当前状态不允许继续上传");
      if (path[3] === "chunks" && path.length === 5 && request.method === "PUT") {
        const index = Number(path[4]);
        if (!Number.isInteger(index) || index < 0 || index >= file.chunk_count) return send(404, "分片序号无效");
        const expected = Math.min(chunkSize, file.size - index * chunkSize);
        const bytes = await read(request, expected);
        if (!bytes || bytes.length !== expected) return send(400, "分片大小不正确");
        if (sha(bytes) !== request.headers["x-chunk-sha256"]?.toLowerCase()) return send(400, "分片 SHA256 校验失败");
        if (delay) await wait(delay + index % 6 * 40);
        if (request.aborted || request.socket.destroyed) return;
        if (!isActive(batch) || isReady(file)) return send(409, "文件当前状态不允许继续上传");
        if (demoFailures && file.original_name === "拒收演示.txt") {
          return send(422, { code: "upload_file_rejected", file_token: file.token, can_skip: true, message: "合成拒收：文件内容不可用" });
        }
        file.chunks.set(index, bytes);
        file.uploaded_chunks = file.chunks.size;
        file.uploaded_bytes = sum([...file.chunks.values()], chunk => chunk.length);
        return result();
      }
      if (path[3] === "complete" && request.method === "POST") {
        if (isReady(file)) return result();
        if (file.chunks.size !== file.chunk_count) return send(409, "文件分片尚未上传完整");
        file.bytes = Buffer.concat(Array.from({ length: file.chunk_count }, (_, i) => file.chunks.get(i)));
        file.sha256 = sha(file.bytes);
        file.status = "uploaded";
        return result();
      }
      if (path[3] === "skip" && request.method === "POST") {
        if (["uploaded", "finalized"].includes(file.status)) return send(409, "已完成文件不能跳过");
        const { reason } = JSON.parse((await read(request, 2048))?.toString() || "{}");
        file.error = String(reason || "上传失败，已跳过").slice(0, 200);
        file.status = "skipped";
        file.chunks.clear();
        return result();
      }
    }
    if (path[1] === "cases" && path[3] === "finalize" && request.method === "POST") {
      if (batch.status === "cancelled") return send(409, "批次当前状态不允许创建档案");
      const group = batch.cases.find(group => group.token === path[2]);
      if (!group) return send(404, "批量上传文件夹不存在");
      if (group.status === "queued") return respond(200, { status: "queued", case_no: group.case_no, job: null });
      if (!group.files.every(isReady)) return send(409, "文件夹内仍有文件未上传完成");
      const file_issues = group.files.filter(isIssue).map(file => ({ name: file.original_name, reason: file.error }));
      const good = group.files.filter(file => file.status === "uploaded");
      const { caseNo, job } = createArchive(batch, group, good, file_issues);
      for (const file of good) { file.status = "finalized"; file.chunks.clear(); file.bytes = undefined; }
      Object.assign(group, { case_no: caseNo, status: "queued" });
      if (batch.cases.every(group => group.status === "queued")) batch.status = "completed";
      return respond(200, { status: "queued", case_no: caseNo, job, file_issues, skipped_files: file_issues.map(item => item.name) });
    }
    return send(404, "不存在");
  };
}
