// 把浏览器目录和旧批次协议关联到文件清单。续传以原目录、文件和摘要为准。
import type { BatchDetail, BatchFile, BatchManifest } from "./batch-types";
import limits from "./batch-limits.json" with { type: "json" };
import formats from "./material-formats.json" with { type: "json" };

export const { maxBatchCases, maxBatchFiles } = limits;

export interface DirectoryFile {
  file: File;
  relativePath: string;
}

export interface DirectoryGroup {
  key: string;
  name: string;
  files: DirectoryFile[];
  rejected: { relativePath: string; reason: string }[];
  selectionSignature?: string;
}

// Same first-level directory rule as the legacy batchFolderUpload.js.
export function groupDirectoryFiles(input: Iterable<File>) {
  const entries = Array.from(input, file => ({
    file, parts: (file.webkitRelativePath || file.name).replaceAll("\\", "/").split("/").filter(Boolean)
  })).filter(entry => entry.parts.length);
  const oneRoot = new Set(entries.map(entry => entry.parts[0])).size === 1;
  const groups = new Map<string, DirectoryGroup>();
  for (const { file, parts } of entries) {
    const [root, child] = parts;
    const nested = oneRoot && parts.length >= 3;
    const key = nested ? root + "/" + child : root;
    const name = nested ? child : root;
    const relativeParts = parts.slice(nested ? 2 : 1);
    const relativePath = relativeParts.join("/") || file.name;
    if (!groups.has(key)) groups.set(key, { key, name, files: [], rejected: [] });
    const group = groups.get(key)!;
    const extension = file.name.includes(".") ? file.name.split(".").at(-1)?.toLowerCase() : undefined;
    let reason = "";
    if (parts.some(part => part === "__MACOSX" || part.startsWith(".") || /^(?:desktop\.ini|thumbs\.db)$/i.test(part))) {
      reason = "隐藏或系统文件已忽略";
    } else if (extension !== undefined && !formats.includes(extension)) reason = "文件类型不支持";
    else if (file.name.length > 255) reason = "文件名超过 255 个字符";
    else if (relativePath.length > 1024) reason = "相对路径超过 1024 个字符";
    if (reason) group.rejected.push({ relativePath, reason });
    else group.files.push({ file, relativePath: relativePath.trim() });
  }
  return [...groups.values()];
}

/** 入档限额与后端 MAX_FILES / MAX_TOTAL 一致。 */
export function companyFolderLimit(group: DirectoryGroup) {
  if (group.files.length > 200) return "超过每公司 200 份材料";
  if (group.files.reduce((bytes, { file }) => bytes + file.size, 0) > 512 * 1024 ** 2) {
    return "超过每公司 512 MiB";
  }
  return "";
}

/** 只限制新批次。已有批次恢复时使用服务端原清单。 */
export function checkNewBatchSize(groups: DirectoryGroup[]) {
  const eligible = groups.filter(group => group.files.length);
  if (eligible.length > maxBatchCases) throw new Error("每批最多 " + maxBatchCases + " 个公司目录，请减少选择或拆成新批次。");
  if (eligible.reduce((sum, group) => sum + group.files.length, 0) > maxBatchFiles) {
    throw new Error("每批最多 20,000 份材料，请拆成新批次。");
  }
  for (const group of eligible) {
    const reason = companyFolderLimit(group);
    if (reason) throw new Error(group.name + "：" + reason + "。请核对公司目录层级和归属。");
  }
  return eligible;
}

export function batchManifest(note: string, groups: DirectoryGroup[], caseType: BatchManifest["case_type"],
  sheet?: { name: string; size: number }, batchName = "", archiveName = "",
  source: BatchManifest["source"] = "folder", sourceName = ""): BatchManifest {
  const cleanBatchName = batchName.trim();
  const cleanArchiveName = archiveName.trim();
  const cleanSourceName = sourceName.trim();
  const collection = source === "collection";
  return {
    note: note.trim(), case_type: caseType,
    ...(cleanBatchName ? { batch_name: cleanBatchName } : {}),
    ...(cleanArchiveName ? { archive_name: cleanArchiveName } : {}),
    ...(collection ? { source: "collection", ...(cleanSourceName ? { source_name: cleanSourceName } : {}) } : {}),
    ...(collection ? {} : { company_sheet: sheet ?? { name: "", size: 0 } }),
    cases: checkNewBatchSize(groups).map(group => ({
      folder_key: group.key.trim(), folder_name: group.name.trim(),
      files: group.files.map(({ file, relativePath }) => ({
        name: file.name, relative_path: relativePath, size: file.size, mime: file.type || "application/octet-stream"
      }))
    }))
  };
}

/** Returns extra folders so the page can ask before limiting the selected directory. */
export function extraResumeFolders(groups: DirectoryGroup[], batch: BatchDetail) {
  const serverKeys = new Set(batch.cases.map(group => group.folder_key));
  return groups.filter(group => group.files.length && !serverKeys.has(group.key.trim())).map(group => group.key);
}

/** Format FastAPI manifest errors without copying raw inputs from the error envelope. */
export function describeManifestErrors(detail: unknown, manifest: BatchManifest) {
  if (!Array.isArray(detail) || !detail.length) return "";
  const labels: Record<string, string> = { note: "备注", case_type: "公司类型", cases: "档案目录",
    folder_key: "目录标识", folder_name: "目录名称", files: "文件清单", name: "文件名",
    relative_path: "相对路径", size: "文件大小", mime: "文件类型" };
  const reasons: Record<string, string> = { missing: "必填", too_short: "数量过少", too_long: "数量过多",
    string_too_short: "长度不足", string_too_long: "长度超限", greater_than_equal: "超出允许范围" };
  const messages = detail.slice(0, 3).map(issue => {
    const loc: unknown[] = Array.isArray(issue?.loc) ? issue.loc : [];
    const caseAt = loc.indexOf("cases");
    const fileAt = loc.indexOf("files");
    const caseIndex = caseAt < 0 ? undefined : loc[caseAt + 1];
    const fileIndex = fileAt < 0 ? undefined : loc[fileAt + 1];
    const group = typeof caseIndex === "number" ? manifest.cases[caseIndex] : undefined;
    const file = typeof fileIndex === "number" ? group?.files[fileIndex] : undefined;
    const label = labels[String(loc.at(-1))] || "清单";
    return [group?.folder_name, file?.relative_path, label].filter(Boolean).join(" / ") +
      "：" + (reasons[String(issue?.type)] || "字段值无效");
  });
  return messages.join("；") + (detail.length > 3 ? "；另有 " + (detail.length - 3) + " 项问题" : "");
}

export function matchResumeBatch(groups: DirectoryGroup[], batch: BatchDetail) {
  const local = new Map(groups.filter(group => group.files.length).map(group => [group.key.trim(), group]));
  const remoteKeys = new Set(batch.cases.map(group => group.folder_key));
  const matched = new Map<string, { file: File; remote: BatchFile }>();
  for (const key of local.keys()) {
    if (!remoteKeys.has(key)) throw new Error("目录包含原批次之外的文件夹：" + key);
  }
  for (const remote of batch.cases) {
    const group = local.get(remote.folder_key);
    if (!group && remote.status === "queued") continue;
    if (!group) throw new Error("目录缺少文件夹：" + remote.folder_name);
    const files = new Map(group.files.map(item => [item.relativePath, item.file]));
    if (files.size !== group.files.length || files.size !== remote.files?.length) {
      throw new Error("文件夹的文件数量不一致：" + remote.folder_name);
    }
    for (const item of remote.files ?? []) {
      const file = files.get(item.relative_path);
      if (!file || file.size !== item.size || file.name.trim() !== item.original_name) {
        throw new Error("相对路径、文件名或大小不一致：" + remote.folder_name + "/" + item.relative_path);
      }
      matched.set(item.token, { file, remote: item });
    }
  }
  return matched;
}

export function syntheticBatchFiles(changed = false, rejected = false) {
  const root = "BOND 合成批次";
  const first = "2026112501 合成公司 A";
  const second = "2026112502 合成公司 B";
  function sample(path: string, contents: string) {
    const file = new File([contents], path.split("/").at(-1)!, { type: "text/plain", lastModified: 1 });
    Object.defineProperty(file, "webkitRelativePath", { value: root + "/" + path });
    return file;
  }
  return [
    ...(rejected ? [sample(first + "/拒收演示.txt", "SYNTHETIC ONLY — simulate a server-rejected file.")] : []),
    sample(first + "/登记材料.txt", "Company legal name: BOND SYNTHETIC " + (changed ? "NORTH" : "CEDAR") + " LLC\n" + "Synthetic company material.\n".repeat(150)),
    sample(first + "/.DS_Store", "Synthetic exclusion"),
    sample(second + "/补充/登记材料.txt", "Company legal name: BOND SYNTHETIC OAK LLC\n" + "Synthetic company material.\n".repeat(148)),
    sample(second + "/空文件.txt", "")
  ];
}
