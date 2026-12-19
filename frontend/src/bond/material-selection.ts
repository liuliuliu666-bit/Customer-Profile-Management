// Shared file-picker and drag input for src/bond intake.
// Relative paths describe a selection, never a local absolute location. Invalid
// selections are reported before writes; session and upload state are owned by callers.
import type { DirectoryGroup } from "./batch-directory";
import extensions from "./material-formats.json" with { type: "json" };

export interface MaterialEntry {
  file: File;
  path: string;
  rootId?: number;
}

export interface MaterialSelection {
  entries: MaterialEntry[];
  excluded: { path: string; reason: string }[];
}

// 与后端 recognition.MIME 保持一致；额外格式必须在文件行明确排除。
export const materialAccept = extensions.map(extension => "." + extension).join(",");
export function supportsMaterial(filename: string) {
  const dot = filename.lastIndexOf(".");
  return dot < 0 ? Boolean(filename.trim()) : dot > 0 && extensions.includes(filename.slice(dot + 1).toLowerCase());
}

export function pathParts(path: string) {
  return path.replaceAll("\\", "/").split("/").filter(Boolean);
}

/** Capture a browser picker result before resetting its possibly live FileList. */
export function pickerMaterials(files: Iterable<File>): MaterialSelection {
  return { entries: Array.from(files, file => ({ file, path: file.webkitRelativePath || file.name })), excluded: [] };
}

/** Returns a client-side exclusion only; document classification stays on the server. */
export function materialExclusion(file: File, sourcePath: string, relativePath: string) {
  const parts = pathParts(sourcePath);
  if (!parts.length || parts.some(part => part === "." || part === ".." || part.includes("\0"))) return "相对路径无效";
  if (parts.some(part => part === "__MACOSX" || part.startsWith(".") || /^(?:desktop\.ini|thumbs\.db)$/i.test(part))) return "隐藏或系统文件已忽略";
  if (/\.zip$/i.test(file.name)) return "ZIP 请先在本地解包并核对成员归属，再选择对应公司目录";
  if (!supportsMaterial(file.name)) return "文件类型不支持";
  if (file.name.length > 255) return "文件名超过 255 个字符";
  if (relativePath.length > 1024) return "相对路径超过 1024 个字符";
  return "";
}

export const folderIdentity = (name: string) => name.trim().normalize("NFC").toLowerCase();

// 与容器分组口径一致：日期序号前缀或明确公司法定后缀才视为公司目录，
// 避免把「外包公司自有」「11.4」这类上级目录误当成公司。
const companyDirectoryHint = /\b(?:LLC|L\.?L\.?C\.?|INC\.?|CORP(?:ORATION)?\.?|LTD\.?|LIMITED|LLP|PLLC)\b|^\d{10,}(?:\D|$)|有限责任公司|有限公司/i;

export type FolderSelectionMode = "companies" | "parent" | "collection";

function companyRootDepth(parts: string[]) {
  // 第一段是用户选择的根目录，最后一段是文件名，只在中间目录查找公司层。
  for (let index = 1; index < parts.length - 1; index += 1) {
    if (companyDirectoryHint.test(parts[index])) return index + 1;
  }
  return 0;
}

/** Explicit grouping keeps nested materials inside the selected company root. */
export function intakeFolders(selection: MaterialSelection, mode: FolderSelectionMode) {
  const entries = selection.entries.map(entry => ({ ...entry, parts: pathParts(entry.path) }));
  const rootOf = (entry: (typeof entries)[number]) => String(entry.rootId ?? "") + ":" + entry.parts[0];
  const roots = new Set(entries.filter(entry => entry.parts.length >= 2).map(rootOf));
  if (mode === "parent" && roots.size > 1) throw new Error("上级目录模式一次只能导入一个总文件夹。");
  const groups = new Map<string, DirectoryGroup>();
  const paths = new Map<string, Set<string>>();
  const excluded = [...selection.excluded];
  const markerDepths = mode === "collection"
    ? entries.map(entry => companyRootDepth(entry.parts)).filter(Boolean)
    : [];
  const fallbackDepth = mode === "collection" && markerDepths.length ? Math.min(...markerDepths) : 2;
  for (const entry of entries) {
    const { file, path, parts } = entry;
    const depth = mode === "companies" ? 1
      : mode === "parent" ? 2 : companyRootDepth(parts) || fallbackDepth;
    if (parts.length <= depth) {
      const reason = parts.length <= 1 ? "批量模式只接收目录中的材料"
        : mode === "parent" ? "总文件夹直属材料未分配到公司" : "未位于公司子目录，未分配到公司";
      excluded.push({ path, reason });
      continue;
    }
    const key = parts.slice(0, depth).join("/");
    const name = parts[depth - 1];
    const identity = rootOf(entry) + "/" + key;
    const group = groups.get(identity) ?? { key, name, files: [], rejected: [] };
    groups.set(identity, group);
    const seen = paths.get(identity) ?? new Set<string>();
    paths.set(identity, seen);
    const relativePath = parts.slice(depth).join("/").trim();
    const invalidFolder = key.length > 512 || name.trim().length > 255 || !name.trim();
    const reason = invalidFolder ? "公司目录名称或路径超限" : materialExclusion(file, path, relativePath);
    if (reason) group.rejected.push({ relativePath, reason });
    else if (seen.has(relativePath)) {
      group.rejected.push({ relativePath, reason: "同一公司目录中相对路径重复" });
    } else {
      seen.add(relativePath);
      group.files.push({ file, relativePath });
    }
  }
  return { groups: [...groups.values()], excluded };
}

export function groupExclusions(groups: DirectoryGroup[]) {
  return groups.flatMap(group => group.rejected.map(item => ({
    path: group.key + "/" + item.relativePath,
    reason: item.reason,
  })));
}

function inventory(group: DirectoryGroup) {
  return JSON.stringify(group.files.map(({ file, relativePath }) =>
    [relativePath, file.name, file.size, file.lastModified]).sort((a, b) => String(a[0]).localeCompare(String(b[0]))));
}

/**
 * A name collision never merges material. On recovery only, selecting the same
 * manifest key replaces that whole local directory and requires a fresh digest check.
 */
export function mergeIntakeFolders(current: DirectoryGroup[], incoming: DirectoryGroup[], recovering = false) {
  const groups = [...current];
  const added: DirectoryGroup[] = [];
  const warnings: string[] = [];
  const incomingNames = new Set<string>();
  for (const group of incoming) {
    const name = folderIdentity(group.name);
    const index = groups.findIndex(item => folderIdentity(item.name) === name);
    const previous = groups[index];
    const alreadySelected = incomingNames.has(name);
    incomingNames.add(name);
    if (previous && recovering && !alreadySelected && previous.key === group.key && group.files.length) {
      groups[index] = group;
      added.push(group);
      continue;
    }
    if (previous || alreadySelected) {
      const same = previous?.key === group.key && previous?.selectionSignature === inventory(group);
      warnings.push((same ? "重复选择或同名目录：" : "同名目录冲突：") + group.name + "。已保留原选择。");
      continue;
    }
    group.selectionSignature = inventory(group);
    added.push(group);
    groups.push(group);
  }
  return { groups, added, warnings };
}

/** Keep the whole company tree in one archive; a second root requires batch mode. */
export function singleMaterials(selection: MaterialSelection, currentFolder?: string) {
  const entries = selection.entries.map(entry => ({ ...entry, parts: pathParts(entry.path) }));
  const roots = new Map(entries.filter(entry => entry.parts.length > 1).map(entry =>
    [String(entry.rootId ?? "") + ":" + entry.parts[0], entry.parts[0]]));
  const folder = roots.values().next().value;
  if (roots.size > 1 || (folder && currentFolder && folderIdentity(folder) !== folderIdentity(currentFolder))) {
    throw new Error("单档只能导入一个公司文件夹。多家公司请选择「批量」。");
  }
  const files: { file: File; relativePath: string; folder?: string }[] = [];
  const excluded = [...selection.excluded];
  for (const { file, path, parts } of entries) {
    const relativePath = parts.slice(parts.length > 1 ? 1 : 0).join("/");
    const reason = materialExclusion(file, path, relativePath);
    if (reason) excluded.push({ path, reason });
    else files.push({ file, relativePath, folder: parts.length > 1 ? folder : undefined });
  }
  return { files, excluded };
}

const mixedArchiveSuffixes = [".zip", ".7z", ".rar", ".tar", ".gz", ".tgz", ".bz2", ".tbz2", ".xz", ".txz"];

export function supportsMixedFile(filename: string) {
  const lower = filename.toLowerCase();
  return supportsMaterial(filename) || /\.xlsm$/i.test(filename) ||
    mixedArchiveSuffixes.some(suffix => lower.endsWith(suffix));
}

export function mixedSelection(selection: MaterialSelection) {
  const entries: { file: File; path: string }[] = [];
  const excluded = [...selection.excluded];
  const seen = new Set<string>();
  for (const entry of selection.entries) {
    const parts = pathParts(entry.path);
    const relative = parts.join("/");
    const reason = !parts.length || parts.some(part => part === "." || part === ".." || part.includes("\0"))
      ? "相对路径无效"
      : parts.some(part => part === "__MACOSX" || part.startsWith(".") || /^(?:desktop\.ini|thumbs\.db)$/i.test(part))
        ? "隐藏或系统文件已忽略"
        : !supportsMixedFile(entry.file.name) ? "文件类型不支持"
          : entry.file.name.length > 255 || !entry.file.name.trim() ? "文件名无效或超过 255 个字符"
            : relative.length > 1024 ? "相对路径超过 1024 个字符"
              : seen.has(relative) ? "同一合集内相对路径重复"
                : "";
    if (reason) {
      excluded.push({ path: relative || entry.file.name, reason });
      continue;
    }
    seen.add(relative);
    entries.push({ file: entry.file, path: relative });
  }
  return { entries, excluded };
}

export function mixedRootName(entries: { path: string }[]) {
  const roots = [...new Set(entries.map(item => pathParts(item.path))
    .filter(parts => parts.length > 1).map(parts => parts[0]).filter(Boolean))];
  if (!roots.length) return "混合合集";
  return (roots.length === 1 ? roots[0] : `${roots[0]} 等 ${roots.length} 个根目录`).slice(0, 240);
}

/**
 * Capture drag entries synchronously before the browser protects the data store.
 * Read every directory-reader page. Any unreadable entry aborts the selection so
 * callers cannot submit a silently incomplete company tree.
 */
export async function droppedMaterials(transfer: DataTransfer, signal?: AbortSignal): Promise<MaterialSelection> {
  const items = Array.from(transfer.items ?? []).filter(item => item.kind === "file")
    .map((item, rootId) => ({ rootId, entry: item.webkitGetAsEntry?.(), file: item.getAsFile() }));
  const fallback = pickerMaterials(Array.from(transfer.files ?? []));
  if (!items.some(item => item.entry)) return fallback;
  const result: MaterialSelection = { entries: [], excluded: [] };
  async function visit(entry: FileSystemEntry, path: string, rootId: number) {
    signal?.throwIfAborted();
    if (entry.isFile) {
      const file = await new Promise<File>((resolve, reject) => (entry as FileSystemFileEntry).file(resolve, reject));
      signal?.throwIfAborted();
      result.entries.push({ file, path, rootId });
      return;
    }
    if (!entry.isDirectory) return;
    const reader = (entry as FileSystemDirectoryEntry).createReader();
    let found = false;
    for (;;) {
      signal?.throwIfAborted();
      const children = await new Promise<FileSystemEntry[]>((resolve, reject) => reader.readEntries(resolve, reject));
      if (!children.length) break;
      found = true;
      for (const child of children) await visit(child, path + "/" + child.name, rootId);
    }
    if (!found) result.excluded.push({ path, reason: "空文件夹" });
  }
  try {
    for (const { rootId, entry, file } of items) {
      if (entry) await visit(entry, entry.name, rootId);
      else if (file) result.entries.push({ file, path: file.webkitRelativePath || file.name, rootId });
      else throw new Error("Unreadable drag entry");
    }
    signal?.throwIfAborted();
    return result;
  } catch (failure) {
    if (signal?.aborted) throw failure;
    throw new Error("拖入的材料未能完整读取，请用文件或文件夹选择器重新选择。");
  }
}
