// 浏览器选择和写入用户指定的本机目录。完成校验前不请求保存回执。
import { api } from "./session";
import type { CasePackage } from "./contract";

type PickerWindow = Window & {
  showDirectoryPicker?: (options: { mode: "readwrite" }) => Promise<FileSystemDirectoryHandle>;
};

async function exists(directory: FileSystemDirectoryHandle, name: string) {
  try {
    await directory.getDirectoryHandle(name);
    return true;
  } catch (error) {
    if (error instanceof DOMException && error.name === "TypeMismatchError") return true;
    if (error instanceof DOMException && error.name === "NotFoundError") return false;
    throw error;
  }
}

async function write(directory: FileSystemDirectoryHandle, filename: string, data: Blob) {
  if (await exists(directory, filename)) throw new Error("目标位置有重名文件，已停止写入。");
  const handle = await directory.getFileHandle(filename, { create: true });
  const output = await handle.createWritable();
  try {
    await output.write(data);
    await output.close();
  } catch (error) {
    await output.abort().catch(() => {});
    throw error;
  }
  return handle;
}

async function checksum(data: Blob) {
  const digest = await crypto.subtle.digest("SHA-256", await data.arrayBuffer());
  return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
}

export function directoryPicker() {
  const picker = (window as PickerWindow).showDirectoryPicker;
  if (!picker) {
    throw new Error("当前浏览器不支持选择本机目录（需 Chrome/Edge），请改用「浏览器下载」。");
  }
  return picker({ mode: "readwrite" });
}

// 两个入口共用本地写入与验摘要。清单留在系统，单独下载，不放进成品目录或 ZIP。
export async function saveCasePackage(caseNo: string, plan: CasePackage, location?: FileSystemDirectoryHandle) {
  if (!plan.ready) throw new Error("材料包仍有待处理文件，请先处理例外清单。");
  async function verifyPreview() {
    if ((await api.casePackage(caseNo)).version !== plan.version) throw new Error("材料包已变化，请重新预览。");
  }
  if (!location) {
    const data = await (await api.casePackageZip(caseNo, plan.version)).blob();
    const url = URL.createObjectURL(data);
    const link = document.createElement("a");
    link.href = url;
    link.download = plan.folder + ".zip";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 30_000);
    return;
  }
  await verifyPreview();
  if (await exists(location, plan.folder)) throw new Error("目标位置已有同名文件或目录，请另选位置。");
  const root = await location.getDirectoryHandle(plan.folder, { create: true });
  const expanded = new Map<string, FileSystemDirectoryHandle>();
  const save = async (filename: string, fetcher: () => Promise<Blob>, expected: string) => {
    const bytes = await fetcher();
    if (await checksum(bytes) !== expected) throw new Error("原件摘要不一致，目录尚未生成完整清单。");
    const saved = await write(root, filename, bytes);
    if (await checksum(await saved.getFile()) !== expected) throw new Error("保存后的摘要不一致。");
  };
  for (const item of plan.items) {
    const pieces = item.export_name.split("/");
    const file = pieces.pop()!;
    let parent = root;
    for (const name of pieces) {
      let handle = expanded.get(name);
      if (!handle) {
        if (await exists(parent, name)) throw new Error("目标已有同名目录。");
        handle = await parent.getDirectoryHandle(name, { create: true });
        expanded.set(name, handle);
      }
      parent = handle;
    }
    await save(file, async () => (await api.documentFile(item.document_id)).blob(), item.sha256);
  }
  // 公司地址表四张截图与材料并列写入档案目录，导出名与 ZIP 结构一致。
  for (const image of plan.sheet_images ?? []) {
    await save(image.export_name, async () => (await api.sheetImageFile(caseNo, image.position)).blob(), image.sha256);
  }
  await verifyPreview();
}

/** 导出清单单独下载：记录原名、导出名、类型、核对状态、拒收原因与 SHA-256。 */
export async function downloadCaseManifest(caseNo: string, plan: CasePackage) {
  const manifest = await api.casePackageManifest(caseNo, plan.version);
  const url = URL.createObjectURL(new Blob([JSON.stringify(manifest, null, 2)], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = "manifest-" + (plan.folder || caseNo) + ".json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 30_000);
}

export async function saveSorting(batch: string, group: string, version: number,
  location: FileSystemDirectoryHandle | undefined, signal: AbortSignal) {
  let ticket: Awaited<ReturnType<typeof api.sortDelivery>> | undefined;
  try {
    ticket = await api.sortDelivery(batch, { group, version }, signal);
    signal.throwIfAborted();
    if (!location) {
      const payload = await (await api.sortDeliveryContent(batch, ticket.token, "zip", signal)).blob();
      signal.throwIfAborted();
      const url = URL.createObjectURL(payload);
      const link = document.createElement("a");
      link.href = url;
      link.download = ticket.folder + ".zip";
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 30_000);
      // 通用下载接口不提供磁盘写入完成事件，不能据此将批次标为已保存。
      return null;
    }
    if (await exists(location, ticket.folder)) {
      throw new Error(`目标位置已有同名目录「${ticket.folder}」，未覆盖任何文件，请改选保存位置。`);
    }
    const root = await location.getDirectoryHandle(ticket.folder, { create: true });
    for (const item of ticket.manifest.documents) {
      const data = await (await api.sortDeliveryContent(batch, ticket.token, item.id, signal)).blob();
      if (await checksum(data) !== item.sha256) throw new Error("附件摘要校验失败，已停止写入。");
      signal.throwIfAborted();
      const saved = await write(root, item.file, data);
      if (await checksum(await saved.getFile()) !== item.sha256) throw new Error("保存后的附件摘要不一致。");
    }
    signal.throwIfAborted();
    await write(root, "manifest.json", new Blob([JSON.stringify(ticket.manifest, null, 2)], { type: "application/json" }));
    signal.throwIfAborted();
    return (await api.sortCompleteDelivery(batch, ticket.token, signal)).batch;
  } finally {
    if (ticket && !signal.aborted) await api.sortCancelDelivery(batch, ticket.token, signal).catch(() => {});
  }
}
