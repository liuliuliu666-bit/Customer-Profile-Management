// 批传状态由登录布局按会话管理。页面切换继续持有文件，退出或换账号释放。
// 以服务端批次为恢复依据；浏览器只保存摘要和文件处理模式。
import { computed, inject, onBeforeUnmount, provide, ref, shallowRef, watch, type InjectionKey, type ShallowRef } from "vue";
import { BondHttpError, type CaseType } from "./contract";
import { batchManifest, checkNewBatchSize, describeManifestErrors, extraResumeFolders, groupDirectoryFiles, matchResumeBatch, maxBatchFiles, type DirectoryGroup } from "./batch-directory";
import { containerAsUploadFile, containerPreviewNotice, isContainerFilename } from "./batch-container";
import { mixedEntryAsUploadFile, mixedPreviewNotice } from "./batch-mixed";
import { checkSkippedFile, fileHasIssue, skippableFileReason, uploadBatchFile, verifyBatchFiles } from "./batch-transfer";
import { describeBatchFailure } from "./batch-errors";
import { compressMaterial } from "./compress-material";
import { intakeFolders, mergeIntakeFolders, mixedRootName, mixedSelection, pathParts, type FolderSelectionMode, type MaterialSelection } from "./material-selection";
import type { BatchContainer, BatchDetail, BatchFile, BatchFileIssue, BatchMixed, BatchSummary } from "./batch-types";
import { api, session, verifyUploadSession } from "./session";
import { localRecognition } from "./recognition-mode";

type Phase = "idle" | "restoring" | "preparing" | "checking" | "uploading" | "pausing" | "saving";
type MatchedFiles = ReturnType<typeof matchResumeBatch>;
const isActive = (batch?: BatchSummary) => batch?.status === "uploading" || batch?.status === "failed";
const message = (failure: unknown) => describeBatchFailure(failure);

function createBatchUpload() {
  const available = ref<BatchSummary[]>([]);
  const remote = ref<BatchDetail>();
  const directory = ref<DirectoryGroup[]>([]);
  const caseType = ref<CaseType | "">("");
  const note = ref("");
  const batchName = ref("");
  const archiveName = ref("");
  const phase = ref<Phase>("idle");
  const error = ref("");
  const notice = ref("");
  const storageNotice = ref("");
  const fileErrors = ref<Record<string, string>>({});
  const caseErrors = ref<Record<string, string>>({});
  const caseIssues = ref<Record<string, BatchFileIssue[]>>({});
  const activeFile = ref("");
  const activeCase = ref("");
  const validated = ref(false);
  const preserveOriginal = ref(localRecognition);
  const extraFolders = ref<string[]>([]);
  const selectionWarnings = ref<string[]>([]);
  const selectionExclusions = ref<MaterialSelection["excluded"]>([]);
  const processing = ref<{ name: string; doneFiles: number; doneBytes: number; totalFiles: number; totalBytes: number }>();
  const sheetFile = ref<File>();
  const uploadMode = ref<"folder" | "collection" | "container" | "mixed">("folder");
  const container = ref<BatchContainer>();
  const containerFile = ref<File>();
  const mixed = ref<BatchMixed>();
  const mixedFileEntries = ref<{ file: File; path: string }[]>([]);
  const pdfMode = ref<"auto" | "attachments" | "pages">("auto");
  const currentUser = session.state.user;
  const epoch = session.state.epoch;
  const storagePrefix = "bond:batch-sha256:v1:" + currentUser?.id + ":" + currentUser?.role + ":";
  const active = computed(() => isActive(remote.value));
  const working = computed(() => phase.value !== "idle");
  const processingFiles = computed(() => phase.value === "preparing" || phase.value === "checking");
  const folders = computed(() => directory.value.filter(group => group.files.length));
  const received = computed(() => remote.value?.cases.reduce((sum, group) =>
    sum + (group.files?.reduce((bytes, file) => bytes + file.uploaded_bytes, 0) ?? group.uploaded_bytes), 0) ?? 0);
  const created = computed(() => remote.value?.cases.filter(group => group.status === "queued" && group.case_no).length ?? 0);
  const containerPreview = computed(() => container.value?.preview);
  const mixedPreview = computed(() => mixed.value?.preview);
  // 地址表只在普通「文件夹 + 地址表」入口强制；文件夹合集、混合合集和单文件容器
  // 可没有地址表，确认导入后由服务端按分组顺序排号，再复用同一套逐案建档协议。
  const unlistedSource = computed(() => remote.value?.source === "collection"
    || remote.value?.source === "mixed"
    || (!remote.value && (uploadMode.value === "collection" || uploadMode.value === "mixed")));
  const sheetReady = computed(() => remote.value?.source === "container" || remote.value?.source === "mixed"
    || unlistedSource.value || remote.value?.sheet?.status === "parsed" || Boolean(sheetFile.value));
  const sheetParsed = computed(() => remote.value?.source === "container" || remote.value?.source === "mixed"
    || unlistedSource.value || remote.value?.sheet?.status === "parsed");
  const collectionSource = computed(() => {
    if (uploadMode.value !== "collection") return "";
    const roots = [...new Set(folders.value.map(group => pathParts(group.key)[0]).filter(Boolean))];
    if (!roots.length) return "";
    return (roots.length === 1 ? roots[0] : `${roots[0]} 等 ${roots.length} 个文件夹`).slice(0, 240);
  });
  const ready = computed(() => {
    if (working.value) return false;
    // 容器确认时成员已由服务端接管；文件夹合集仍保存于本地，续传前必须重选并核对摘要。
    if (remote.value) return active.value
      && (remote.value.source === "container" || remote.value.source === "mixed" || validated.value)
      && sheetReady.value;
    if (uploadMode.value === "container") return Boolean(caseType.value && containerFile.value);
    if (uploadMode.value === "collection") return Boolean(caseType.value && folders.value.length);
    if (uploadMode.value === "mixed") return Boolean(caseType.value && mixedFileEntries.value.length);
    return Boolean(caseType.value && folders.value.length && sheetReady.value);
  });
  let matched: MatchedFiles = new Map();
  let verifiedDigests: Record<string, string> = {};
  let controller: AbortController | undefined;
  let listed = false;
  let disposed = false;

  function begin(next: Phase) {
    controller = new AbortController();
    phase.value = next;
    return controller;
  }

  function isCurrent(operation: AbortController) {
    return controller === operation && session.state.epoch === epoch;
  }

  function end(operation: AbortController) {
    if (!isCurrent(operation)) return;
    controller = undefined;
    activeFile.value = "";
    activeCase.value = "";
    processing.value = undefined;
    phase.value = "idle";
  }

  function forgetFiles() {
    directory.value = [];
    mixedFileEntries.value = [];
    matched.clear();
    verifiedDigests = {};
    validated.value = false;
    extraFolders.value = [];
    selectionWarnings.value = [];
    selectionExclusions.value = [];
    fileErrors.value = {};
    caseErrors.value = {};
    caseIssues.value = {};
  }

  function clearContainer() {
    container.value = undefined;
    containerFile.value = undefined;
    pdfMode.value = "auto";
  }

  function clearMixed() {
    mixed.value = undefined;
    mixedFileEntries.value = [];
  }

  function setUploadMode(mode: "folder" | "collection" | "container" | "mixed") {
    if (disposed || working.value || remote.value || mode === uploadMode.value) return;
    uploadMode.value = mode;
    error.value = "";
    notice.value = "";
    forgetFiles();
    if (mode !== "container") clearContainer();
    if (mode !== "mixed") mixed.value = undefined;
  }

  /** 选择混合合集：浏览器只按相对路径收集本地文件，压缩包和 Excel 交给服务端解析。 */
  function selectMixedMaterials(selection: MaterialSelection) {
    if (disposed || working.value || remote.value) return;
    error.value = "";
    notice.value = "";
    const result = mixedSelection(selection);
    if (!result.entries.length) {
      error.value = "没有找到可导入的文件夹、Excel 或压缩包材料";
      selectionExclusions.value = result.excluded;
      mixedFileEntries.value = [];
      return;
    }
    if (result.entries.length > maxBatchFiles) {
      error.value = `单次混合导入最多 ${maxBatchFiles.toLocaleString()} 个文件，请拆分后再选择`;
      return;
    }
    mixed.value = undefined;
    mixedFileEntries.value = result.entries;
    selectionWarnings.value = [];
    selectionExclusions.value = result.excluded;
  }

  async function discardMixed() {
    if (disposed || working.value || remote.value) return;
    const token = mixed.value?.token;
    if (token) {
      try {
        await api.deleteUploadMixed(token);
      } catch { /* 服务端仍会按 TTL 清理；本地先解除选择 */ }
    }
    clearMixed();
    selectionWarnings.value = [];
    selectionExclusions.value = [];
    error.value = "";
    notice.value = token ? "已清除混合合集，未创建任何档案。" : "";
  }

  /** 选择单文件容器：浏览器只做后缀和大小检查，解析、宏隔离与分组在服务端完成。 */
  function selectContainer(file: File | undefined) {
    if (disposed || working.value || remote.value || !file) return;
    error.value = "";
    notice.value = "";
    if (!isContainerFilename(file.name)) {
      error.value = "单文件容器请选择 ZIP、XLSX/XLSM、DOCX 或 PDF 文件";
      return;
    }
    if (!file.size) {
      error.value = "容器文件为空，请重新选择";
      return;
    }
    uploadMode.value = "container";
    forgetFiles();
    container.value = undefined;
    containerFile.value = file;
    pdfMode.value = "auto";
  }

  async function discardContainer() {
    if (disposed || working.value || remote.value) return;
    const token = container.value?.token;
    if (token) {
      try {
        await api.deleteUploadContainer(token);
      } catch { /* 服务端仍会按 TTL 清理；本地先解除选择 */ }
    }
    clearContainer();
    error.value = "";
    notice.value = token ? "已清除容器解析结果，未创建任何档案。" : "";
  }

  /** 选择「公司地址表」xlsx/xlsm：与材料目录并排的第二个上传口。 */
  function selectSheet(file: File | undefined) {
    if (disposed || working.value || sheetParsed.value) return;
    error.value = "";
    if (!file) return;
    if (!/\.(xlsx|xlsm)$/i.test(file.name)) {
      error.value = "公司地址表需要 xlsx 或 xlsm 文件（WPS/Excel 内嵌截图格式），两种任选其一即可";
      return;
    }
    sheetFile.value = file;
  }

  function reset() {
    if (disposed || working.value) return;
    forgetFiles();
    clearContainer();
    clearMixed();
    uploadMode.value = "folder";
    remote.value = undefined;
    caseType.value = "";
    note.value = "";
    batchName.value = "";
    archiveName.value = "";
    sheetFile.value = undefined;
    error.value = "";
    notice.value = "";
    storageNotice.value = "";
    preserveOriginal.value = localRecognition;
  }

  function readRecovery(batch: BatchDetail): { files?: Record<string, string>; preserveOriginal?: boolean } {
    try {
      return JSON.parse(localStorage.getItem(storagePrefix + batch.token) ?? "null") ?? {};
    } catch {
      return {};
    }
  }

  function saveDigests(batch: BatchDetail, files: Record<string, string>) {
    try {
      localStorage.setItem(storagePrefix + batch.token, JSON.stringify({
        expires: batch.expires_at, files, preserveOriginal: preserveOriginal.value
      }));
    } catch {
      storageNotice.value = "浏览器无法保存文件摘要。此页可继续上传，刷新后可能无法验证已有分片。";
    }
  }

  function cleanDigests(batch?: BatchDetail) {
    try {
      if (batch) localStorage.removeItem(storagePrefix + batch.token);
      for (const key of Object.keys(localStorage).filter(key => key.startsWith(storagePrefix))) {
        const expires = JSON.parse(localStorage.getItem(key) ?? "null")?.expires;
        if (expires && Date.parse(expires) < Date.now()) localStorage.removeItem(key);
      }
    } catch { /* The server still controls the batch lifecycle. */ }
  }

  function applyRemote(batch: BatchDetail) {
    const index = available.value.findIndex(item => item.token === batch.token);
    if (index !== -1) available.value.splice(index, 1);
    if (isActive(batch) || localRecognition) available.value.unshift(batch);
    if (!isActive(batch)) cleanDigests(batch);
    remote.value = batch;
    caseType.value = batch.case_type;
    note.value = batch.note || "";
  }

  async function restore(token?: string) {
    if (disposed || working.value || (!token && listed)) return;
    const operation = begin("restoring");
    error.value = "";
    notice.value = "";
    try {
      if (!token) {
        cleanDigests();
        const response = await api.listUploadBatches(operation.signal, localRecognition);
        if (!isCurrent(operation)) return;
        available.value = response.items;
        const containers = await api.listUploadContainers(operation.signal).catch(() => ({ items: [] as BatchContainer[] }));
        const mixedSessions = await api.listUploadMixed(operation.signal).catch(() => ({ items: [] as BatchMixed[] }));
        if (!isCurrent(operation)) return;
        const parsed = containers.items.find(item => item.status === "parsed");
        if (parsed && !remote.value && !container.value) {
          const { container: detail } = await api.getUploadContainer(parsed.token, operation.signal);
          if (!isCurrent(operation)) return;
          uploadMode.value = "container";
          container.value = detail;
          notice.value = "已恢复上次容器解析预览，确认后即可导入。";
        }
        const parsedMixed = mixedSessions.items.find(item => item.status === "parsed");
        if (parsedMixed && !remote.value && !container.value && !mixed.value) {
          const { mixed: detail } = await api.getUploadMixed(parsedMixed.token, operation.signal);
          if (!isCurrent(operation)) return;
          uploadMode.value = "mixed";
          mixed.value = detail;
          notice.value = "已恢复上次混合合集解析预览，确认前可继续调整分组。";
        }
        listed = true;
        return;
      }
      const { batch } = await api.getUploadBatch(token, operation.signal);
      if (!isCurrent(operation)) return;
      forgetFiles();
      applyRemote(batch);
      preserveOriginal.value = readRecovery(batch).preserveOriginal === true;
      if (batch.source === "container") {
        uploadMode.value = "container";
        validated.value = true;
        clearMixed();
        clearContainer();
        if (isActive(batch)) notice.value = "容器材料已导入，点击继续创建档案并排队识别。";
      } else if (batch.source === "mixed") {
        uploadMode.value = "mixed";
        validated.value = true;
        clearContainer();
        clearMixed();
        if (isActive(batch)) notice.value = "混合合集材料已导入，点击继续创建档案并排队识别。";
      } else if (batch.source === "collection") {
        uploadMode.value = "collection";
        clearContainer();
        clearMixed();
        if (isActive(batch)) notice.value = "请重新选择原上级目录，核对后可继续上传。";
      } else {
        uploadMode.value = "folder";
        clearContainer();
        clearMixed();
        if (isActive(batch)) notice.value = "请重新选择原目录，核对后可继续上传。";
      }
      if (batch.status === "expired") {
        error.value = "该批次已过期，已完成分片已清理；所选目录仍保留，可重新创建批次。";
      }
    } catch (failure) {
      if (isCurrent(operation) && !operation.signal.aborted) error.value = message(failure);
    } finally {
      end(operation);
    }
  }

  async function checkDirectory(batch: BatchDetail, groups: DirectoryGroup[], operation: AbortController) {
    phase.value = "checking";
    processing.value = undefined;
    const newMatch = matchResumeBatch(groups, batch);
    const digests = await verifyBatchFiles(newMatch, { ...readRecovery(batch).files, ...verifiedDigests }, operation.signal,
      (name, doneFiles, doneBytes, totalFiles, totalBytes) => {
        if (isCurrent(operation)) processing.value = { name, doneFiles, doneBytes, totalFiles, totalBytes };
      });
    if (!isCurrent(operation) || operation.signal.aborted) return;
    matched = newMatch;
    verifiedDigests = digests;
    saveDigests(batch, digests);
    validated.value = true;
  }

  function pendingDirectories(batch: BatchDetail, groups: DirectoryGroup[]) {
    const keys = new Set(groups.map(group => group.key.trim()));
    return batch.cases.filter(group => group.status !== "queued" && !keys.has(group.folder_key));
  }

  /** Adds confirmed company groups and prepares only the newly selected files. */
  async function selectGroups(incoming: DirectoryGroup[], excluded: MaterialSelection["excluded"] = []) {
    if (disposed || working.value || (remote.value && !active.value)) return;
    const operation = begin("preparing");
    validated.value = false;
    extraFolders.value = [];
    matched.clear();
    error.value = "";
    notice.value = "";
    try {
      const { groups, added, warnings } = mergeIntakeFolders(directory.value, incoming, Boolean(remote.value));
      selectionWarnings.value = warnings;
      selectionExclusions.value = [...selectionExclusions.value, ...excluded];
      const pending = remote.value ? groups.filter(group => group.files.length) : checkNewBatchSize(groups);
      if (!pending.length) {
        directory.value = groups;
        throw new Error("所选目录没有可上传的材料");
      }
      const items = added.flatMap(group => group.files);
      const totalBytes = items.reduce((sum, item) => sum + item.file.size, 0);
      let doneBytes = 0;
      for (let index = 0; index < items.length; index++) {
        const item = items[index];
        operation.signal.throwIfAborted();
        const size = item.file.size;
        processing.value = { name: item.relativePath, doneFiles: index, doneBytes, totalFiles: items.length, totalBytes };
        if (!preserveOriginal.value) item.file = await compressMaterial(item.file);
        operation.signal.throwIfAborted();
        doneBytes += size;
        processing.value = { name: item.relativePath, doneFiles: index + 1, doneBytes, totalFiles: items.length, totalBytes };
        if (index % 32 === 31) await new Promise(resolve => setTimeout(resolve, 0));
      }
      operation.signal.throwIfAborted();
      if (!isCurrent(operation)) return;
      directory.value = groups.slice();
      if (!remote.value) return;
      const { batch } = await api.getUploadBatch(remote.value.token, operation.signal);
      if (!isCurrent(operation)) return;
      applyRemote(batch);
      if (isActive(batch)) {
        extraFolders.value = extraResumeFolders(groups, batch);
        if (extraFolders.value.length) return;
        const missing = pendingDirectories(batch, groups);
        if (missing.length) {
          notice.value = "还需重新选择 " + missing.length + " 个原目录：" + missing.slice(0, 4).map(group => group.folder_name).join("、");
          return;
        }
        await checkDirectory(batch, groups, operation);
        if (isCurrent(operation)) notice.value = "目录和文件内容已核对，将继续上传缺失分片。";
      }
    } catch (failure) {
      if (isCurrent(operation)) {
        if (operation.signal.aborted) notice.value = "已取消文件准备或校验，可重新选择原目录。";
        else error.value = message(failure);
      }
    } finally {
      end(operation);
    }
  }

  function selectFiles(files: File[]) {
    return selectGroups(groupDirectoryFiles(files));
  }

  function selectMaterials(selection: MaterialSelection, mode: FolderSelectionMode) {
    if (disposed || working.value || (remote.value && !active.value)) return;
    try {
      const result = intakeFolders(selection, mode);
      // Older parent selections could also create a case for loose files at the root.
      // Rebuild that original grouping only when the stored manifest expects it.
      const root = pathParts(selection.entries[0]?.path || "")[0];
      if (mode === "parent" && root && remote.value?.cases.some(group => group.folder_key === root) &&
          selection.entries.some(entry => pathParts(entry.path).length === 2)) {
        const legacyByKey = new Map(result.groups.map(group => [group.key, group]));
        const direct = intakeFolders({ entries: selection.entries.filter(entry => pathParts(entry.path).length === 2),
          excluded: [] }, "companies").groups;
        for (const group of direct) legacyByKey.set(group.key, group);
        return selectGroups([...legacyByKey.values()], selection.excluded);
      }
      return selectGroups(result.groups, result.excluded);
    } catch (failure) {
      error.value = message(failure);
    }
  }

  function removeDirectory(key: string) {
    if (disposed || working.value || remote.value) return;
    directory.value = directory.value.filter(group => group.key !== key);
    selectionWarnings.value = [];
  }

  async function confirmOriginalFolders() {
    const batch = remote.value;
    if (disposed || working.value || !batch || !isActive(batch) || !extraFolders.value.length) return;
    const operation = begin("checking");
    const keys = new Set(batch.cases.map(group => group.folder_key));
    const groups = directory.value.filter(group => keys.has(group.key.trim()));
    error.value = "";
    try {
      directory.value = groups;
      extraFolders.value = [];
      const missing = pendingDirectories(batch, groups);
      if (missing.length) {
        notice.value = "还需重新选择 " + missing.length + " 个原目录：" + missing.slice(0, 4).map(group => group.folder_name).join("、");
        return;
      }
      await checkDirectory(batch, groups, operation);
      if (!isCurrent(operation) || operation.signal.aborted) return;
      directory.value = groups;
      extraFolders.value = [];
      notice.value = "已确认仅续传原批次目录，将继续上传缺失分片。";
    } catch (failure) {
      if (isCurrent(operation) && !operation.signal.aborted) error.value = message(failure);
    } finally {
      end(operation);
    }
  }

  async function synchronize(token: string, operation: AbortController) {
    const { batch } = await api.getUploadBatch(token, operation.signal);
    if (isCurrent(operation) && !operation.signal.aborted) applyRemote(batch);
    return batch;
  }

  /** 上传「公司地址表」并等待解析：档案编号顺序与导出截图都依赖它。 */
  async function uploadSheet(token: string, operation: AbortController) {
    const sheet = remote.value?.sheet;
    if (!sheet) {
      if (remote.value?.source === "container" || remote.value?.source === "collection"
          || remote.value?.source === "mixed") return;
      throw new Error("请先选择「公司地址表」（xlsx 或 xlsm 任选其一），两份材料齐全后才能开始分析");
    }
    if (sheet.status === "parsed") return;
    if (remote.value?.source === "container") {
      throw new Error("容器内公司地址表尚未完成解析，请重新解析容器");
    }
    const local = sheetFile.value;
    if (!local) throw new Error("请先选择「公司地址表」（xlsx 或 xlsm 任选其一），两份材料齐全后才能开始分析");
    if (local.size !== sheet.size) throw new Error("公司地址表文件与批次登记的大小不一致，请重新选择");
    activeFile.value = sheet.token;
    // 表格状态与材料分片共用一套续传协议：parsed 视为终态 uploaded。
    const asBatchFile = (state: typeof sheet): BatchFile => ({
      ...(state as unknown as BatchFile), status: state.status === "parsed" ? "uploaded" : state.status
    });
    try {
      const client = {
        getUploadFile: async (_batch: string, _file: string, signal?: AbortSignal) => {
          const { sheet: state } = await api.getUploadSheet(token, signal);
          if (!state) throw new Error("服务端没有公司地址表记录，已暂停上传");
          return { file: asBatchFile(state) };
        },
        putUploadChunk: async (batch: string, _file: string, index: number, blob: Blob, checksum: string,
          signal?: AbortSignal) => {
          const { sheet: state } = await api.putUploadSheetChunk(batch, index, blob, checksum, signal);
          return { file: asBatchFile(state) };
        },
        completeUploadFile: async (batch: string, _file: string, signal?: AbortSignal) => {
          const result = await api.completeUploadSheet(batch, signal);
          return { file: asBatchFile(result.sheet) };
        }
      };
      const uploaded = await uploadBatchFile(client, token, sheet as unknown as BatchFile, local,
        { signal: operation.signal, concurrency: 4, progress(loaded) {
            if (!isCurrent(operation) || operation.signal.aborted) return;
            sheet.uploaded_bytes = loaded;
          } });
      Object.assign(sheet, uploaded);
      // 最后一个分片由服务端就地合并为 uploaded，解析在 complete 里触发。
      if (sheet.status === "uploaded") {
        const result = await api.completeUploadSheet(token, operation.signal);
        if (isCurrent(operation)) Object.assign(sheet, result.sheet);
      }
      if (sheet.status !== "parsed") {
        throw new Error(sheet.error || "公司地址表未完成解析，已暂停批次");
      }
      notice.value = "公司地址表解析完成：" + (remote.value?.cases.length ?? 0) + " 个公司目录将按表格行序建档。";
    } finally {
      if (isCurrent(operation)) activeFile.value = "";
    }
  }

  /** 上传并解析容器文件；确认前只生成预览，不创建公司档案。 */
  async function runContainer() {
    if (disposed || working.value || uploadMode.value !== "container" || !containerFile.value || !caseType.value) return;
    const operation = begin("uploading");
    const signal = operation.signal;
    const local = containerFile.value;
    const selectedType = caseType.value;
    error.value = "";
    notice.value = "";
    try {
      await verifyUploadSession(signal);
      if (!isCurrent(operation)) return;
      let state = container.value;
      if (!state || ["cancelled", "expired", "imported"].includes(state.status)) {
        const created = await api.createUploadContainer({
          name: local.name, size: local.size, case_type: selectedType, pdf_mode: pdfMode.value,
          note: note.value.trim(), batch_name: batchName.value.trim(), archive_name: archiveName.value.trim()
        }, signal);
        if (!isCurrent(operation)) return;
        state = created.container;
        container.value = state;
      }
      const containerToken = state.token;
      const client = {
        getUploadFile: async (_batch: string, _file: string, requestSignal?: AbortSignal) => {
          const { container: fresh } = await api.getUploadContainer(containerToken, requestSignal);
          if (isCurrent(operation)) container.value = fresh;
          return { file: containerAsUploadFile(fresh) };
        },
        putUploadChunk: async (_batch: string, _file: string, index: number, blob: Blob, checksum: string,
          requestSignal?: AbortSignal) => {
          const { container: fresh } = await api.putUploadContainerChunk(containerToken, index, blob, checksum, requestSignal);
          if (isCurrent(operation)) container.value = fresh;
          return { file: containerAsUploadFile(fresh) };
        },
        completeUploadFile: async (_batch: string, _file: string, requestSignal?: AbortSignal) => {
          const { container: fresh } = await api.completeUploadContainer(containerToken, requestSignal);
          if (isCurrent(operation)) container.value = fresh;
          return { file: containerAsUploadFile(fresh) };
        }
      };
      if (state.status !== "parsed") {
        await uploadBatchFile(client, containerToken, containerAsUploadFile(state), local, {
          signal, concurrency: 6, progress(loaded) {
            if (isCurrent(operation) && container.value) container.value.uploaded_bytes = loaded;
          }
        });
        if (!isCurrent(operation)) return;
        // 最后一个分片由服务端就地合并为 uploaded；再调用 complete 做安全解析和分组预览。
        if (container.value?.status !== "parsed") {
          const { container: parsed } = await api.completeUploadContainer(containerToken, signal);
          if (!isCurrent(operation)) return;
          container.value = parsed;
        }
      }
      if (container.value?.status !== "parsed" || !container.value.preview) {
        throw new Error(container.value?.error || "容器未完成解析，请检查文件后重试");
      }
      notice.value = "容器解析完成：" + containerPreviewNotice(container.value.preview);
    } catch (failure) {
      if (!isCurrent(operation)) return;
      if (!signal.aborted) {
        error.value = message(failure);
        if (container.value?.token) {
          try {
            const { container: fresh } = await api.getUploadContainer(container.value.token);
            if (isCurrent(operation)) container.value = fresh;
          } catch { /* 保留当前预览，错误详情已在上方展示 */ }
        }
      } else {
        notice.value = "容器上传已暂停，已接收分片会保留。";
      }
    } finally {
      end(operation);
    }
  }

  /** 保存预览中的公司改名、文件移动和新增分组；只更新暂存清单。 */
  async function updateContainerGroups(cases: { folder_key: string; folder_name: string; file_tokens: string[] }[]) {
    if (disposed || working.value || !container.value || container.value.status !== "parsed") return false;
    const operation = begin("saving");
    const signal = operation.signal;
    error.value = "";
    notice.value = "";
    try {
      await verifyUploadSession(signal);
      if (!isCurrent(operation)) return false;
      const { container: fresh } = await api.updateUploadContainerPreview(container.value.token, { cases }, signal);
      if (!isCurrent(operation)) return false;
      container.value = fresh;
      notice.value = "容器分组调整已保存，请核对预览后再确认导入。";
      return true;
    } catch (failure) {
      if (isCurrent(operation) && !signal.aborted) error.value = message(failure);
      return false;
    } finally {
      end(operation);
    }
  }

  /** 确认容器预览后创建上传批次，再恒用原有逐案建档/识别链路。 */
  async function confirmContainer() {
    if (disposed || working.value || !container.value || container.value.status !== "parsed") return;
    const operation = begin("saving");
    const signal = operation.signal;
    error.value = "";
    notice.value = "";
    let imported = false;
    try {
      await verifyUploadSession(signal);
      if (!isCurrent(operation)) return;
      const { batch } = await api.confirmUploadContainer(container.value.token, signal);
      if (!isCurrent(operation)) return;
      forgetFiles();
      clearContainer();
      uploadMode.value = "container";
      applyRemote(batch);
      validated.value = true;
      notice.value = "容器已导入，正在创建公司档案并排队识别。";
      imported = true;
    } catch (failure) {
      if (isCurrent(operation) && !signal.aborted) error.value = message(failure);
    } finally {
      end(operation);
    }
    if (imported) await run();
  }

  /** 上传本地混合合集文件；服务端完成压缩包/Excel 归一化后返回统一预览。 */
  async function runMixed() {
    if (disposed || working.value || uploadMode.value !== "mixed" || !caseType.value || !mixedFileEntries.value.length) return;
    if (mixed.value?.status === "parsed") return;
    const operation = begin("uploading");
    const signal = operation.signal;
    const localByPath = new Map(mixedFileEntries.value.map(item => [item.path, item.file]));
    const selectedType = caseType.value;
    error.value = "";
    notice.value = "";
    try {
      await verifyUploadSession(signal);
      if (!isCurrent(operation)) return;
      let state = mixed.value;
      if (!state || ["cancelled", "expired", "imported"].includes(state.status)) {
        const created = await api.createUploadMixed({
          case_type: selectedType,
          root_name: mixedRootName(mixedFileEntries.value),
          note: note.value.trim(),
          batch_name: batchName.value.trim(),
          archive_name: archiveName.value.trim(),
          entries: mixedFileEntries.value.map(item => ({ relative_path: item.path, size: item.file.size }))
        }, signal);
        if (!isCurrent(operation)) return;
        state = created.mixed;
        mixed.value = state;
      }
      const mixedToken = state.token;
      const remoteEntries = state.entries ?? [];
      for (const remoteEntry of remoteEntries) {
        if (fileHasIssue(remoteEntry as unknown as BatchFile) || remoteEntry.status === "uploaded") continue;
        const local = localByPath.get(remoteEntry.relative_path);
        if (!local) throw new Error("请重新选择原混合合集目录，缺少文件：" + remoteEntry.relative_path);
        activeFile.value = remoteEntry.token;
        const client = {
          getUploadFile: async (_batch: string, _file: string, requestSignal?: AbortSignal) => {
            const { entry } = await api.getUploadMixedEntry(mixedToken, remoteEntry.token, requestSignal);
            return { file: mixedEntryAsUploadFile(entry) };
          },
          putUploadChunk: async (_batch: string, _file: string, index: number, blob: Blob, checksum: string,
            requestSignal?: AbortSignal) => {
            const { entry } = await api.putUploadMixedChunk(mixedToken, remoteEntry.token, index, blob, checksum, requestSignal);
            return { file: mixedEntryAsUploadFile(entry) };
          },
          completeUploadFile: async (_batch: string, _file: string, requestSignal?: AbortSignal) => {
            const { entry } = await api.getUploadMixedEntry(mixedToken, remoteEntry.token, requestSignal);
            return { file: mixedEntryAsUploadFile(entry) };
          }
        };
        const uploaded = await uploadBatchFile(client, mixedToken, mixedEntryAsUploadFile(remoteEntry), local, {
          signal, concurrency: 6,
          progress(loaded) {
            if (!isCurrent(operation) || !mixed.value) return;
            remoteEntry.uploaded_bytes = loaded;
            mixed.value.uploaded_bytes = remoteEntries.reduce((sum, item) => sum + item.uploaded_bytes, 0);
          }
        });
        if (!isCurrent(operation)) return;
        Object.assign(remoteEntry, uploaded);
        remoteEntry.status = uploaded.status;
        activeFile.value = "";
      }
      const { mixed: parsed } = await api.completeUploadMixed(mixedToken, signal);
      if (!isCurrent(operation)) return;
      mixed.value = parsed;
      if (parsed.status !== "parsed" || !parsed.preview) {
        throw new Error(parsed.error || "混合合集未完成解析，请检查文件后重试");
      }
      notice.value = "混合合集解析完成：" + mixedPreviewNotice(parsed.preview);
    } catch (failure) {
      if (!isCurrent(operation)) return;
      if (!signal.aborted) {
        error.value = message(failure);
        if (mixed.value?.token) {
          try {
            const { mixed: fresh } = await api.getUploadMixed(mixed.value.token);
            if (isCurrent(operation)) mixed.value = fresh;
          } catch { /* 保留当前错误和已接收进度 */ }
        }
      } else {
        notice.value = "混合合集上传已暂停，已接收分片会保留。";
      }
    } finally {
      if (isCurrent(operation)) activeFile.value = "";
      end(operation);
    }
  }

  async function updateMixedGroups(cases: { folder_key: string; folder_name: string; file_tokens: string[] }[]) {
    if (disposed || working.value || !mixed.value || mixed.value.status !== "parsed") return false;
    const operation = begin("saving");
    const signal = operation.signal;
    error.value = "";
    notice.value = "";
    try {
      await verifyUploadSession(signal);
      if (!isCurrent(operation)) return false;
      const { mixed: fresh } = await api.updateUploadMixedPreview(mixed.value.token, { cases }, signal);
      if (!isCurrent(operation)) return false;
      mixed.value = fresh;
      notice.value = "混合合集分组已保存，请核对预览后再确认导入。";
      return true;
    } catch (failure) {
      if (isCurrent(operation) && !signal.aborted) error.value = message(failure);
      return false;
    } finally {
      end(operation);
    }
  }

  async function confirmMixed() {
    if (disposed || working.value || !mixed.value || mixed.value.status !== "parsed") return;
    const operation = begin("saving");
    const signal = operation.signal;
    error.value = "";
    notice.value = "";
    let imported = false;
    try {
      await verifyUploadSession(signal);
      if (!isCurrent(operation)) return;
      const { batch } = await api.confirmUploadMixed(mixed.value.token, signal);
      if (!isCurrent(operation)) return;
      forgetFiles();
      clearMixed();
      uploadMode.value = "mixed";
      applyRemote(batch);
      validated.value = true;
      notice.value = "混合合集已导入，正在创建公司档案并排队识别。";
      imported = true;
    } catch (failure) {
      if (isCurrent(operation) && !signal.aborted) error.value = message(failure);
    } finally {
      end(operation);
    }
    if (imported) await run();
  }

  async function run(stopAtChunk = false) {
    if (disposed || !ready.value) return;
    if (!remote.value && uploadMode.value === "mixed") {
      await runMixed();
      return;
    }
    const operation = begin("saving");
    const signal = operation.signal;
    error.value = "";
    notice.value = "";
    let token = remote.value?.token;
    try {
      await verifyUploadSession(signal);
      if (!isCurrent(operation)) return;
      if (remote.value) {
        const { batch } = await api.getUploadBatch(remote.value.token, signal);
        if (!isCurrent(operation)) return;
        applyRemote(batch);
        if (!isActive(batch)) {
          throw new BondHttpError(409, batch.status === "expired"
            ? "该批次已过期，已完成分片已清理；所选目录仍保留，可重新创建批次。"
            : "批次当前状态不允许继续上传，所选目录仍保留。");
        }
      }
      if (!remote.value && caseType.value) {
        if (uploadMode.value === "folder" && !sheetFile.value) {
          throw new Error("请先选择「公司地址表」（xlsx 或 xlsm 任选其一）：材料目录与地址表都上传后才能进入分析");
        }
        const collection = uploadMode.value === "collection";
        const manifest = batchManifest(note.value, folders.value, caseType.value,
          collection || !sheetFile.value ? undefined : { name: sheetFile.value.name, size: sheetFile.value.size },
          batchName.value, archiveName.value, collection ? "collection" : "folder",
          collection ? collectionSource.value : "");
        const { batch } = await api.createUploadBatch(manifest, signal).catch(failure => {
          if (!(failure instanceof BondHttpError) || failure.status !== 422) throw failure;
          throw new Error(describeManifestErrors(failure.detail, manifest) || failure.message);
        });
        if (!isCurrent(operation)) return;
        token = batch.token;
        applyRemote(batch);
        // Remember the selected file representation even before the first digest finishes.
        saveDigests(batch, {});
        await checkDirectory(batch, directory.value, operation);
      }
      signal.throwIfAborted();
      if (!token || !validated.value || !remote.value) return;
      phase.value = "uploading";
      processing.value = undefined;
      // 先传「公司地址表」并完成解析，建档顺序与导出截图都依赖它。
      await uploadSheet(token, operation);
      // Process folders and files in order, with bounded concurrency within a file.
      for (const groupToken of remote.value.cases.map(group => group.token)) {
        signal.throwIfAborted();
        const group = remote.value.cases.find(group => group.token === groupToken)!;
        if (group.status === "queued") continue;
        activeCase.value = groupToken;
        delete caseErrors.value[groupToken];
        // 单家公司失败只记入该公司的错误并继续其余公司；批次丢失才整体暂停。
        try {
          const pendingFiles = (group.files ?? []).filter(file =>
            !fileHasIssue(file) && file.status !== "uploaded" && file.status !== "finalized");
          let cursor = 0;
          let groupFailure: unknown;
          async function uploadFile(file: BatchFile) {
            const batchToken = token;
            if (!batchToken) throw new Error("批次编号缺失，已暂停上传");
            const local = matched.get(file.token)?.file;
            if (!local) throw new Error("请重新核对原文件：" + file.relative_path);
            activeFile.value = file.token;
            delete fileErrors.value[file.token];
            let result: BatchFile;
            try {
              result = await uploadBatchFile(api, batchToken, file, local, {
                signal, expectedDigest: verifiedDigests[file.token], concurrency: stopAtChunk ? 1 : 6,
                progress(loaded) {
                  if (!isCurrent(operation) || signal.aborted) return;
                  const increased = loaded > file.uploaded_bytes;
                  file.uploaded_bytes = loaded;
                  if (stopAtChunk && increased) pause();
                }
              });
            } catch (failure) {
              const reason = skippableFileReason(failure, file.token);
              if (!reason || !isCurrent(operation) || signal.aborted) throw failure;
              fileErrors.value[file.token] = reason;
              const { file: acknowledged } = await api.skipUploadFile(batchToken, file.token, reason, signal);
              result = checkSkippedFile(acknowledged, file.token);
            }
            if (!isCurrent(operation)) return;
            Object.assign(file, result);
          }
          async function fileWorker() {
            while (!groupFailure && cursor < pendingFiles.length) {
              signal.throwIfAborted();
              const file = pendingFiles[cursor++];
              try {
                await uploadFile(file);
              } catch (failure) {
                groupFailure ||= failure;
              }
            }
          }
          await Promise.all(Array.from(
            { length: Math.min(4, pendingFiles.length) }, fileWorker));
          signal.throwIfAborted();
          if (groupFailure) throw groupFailure;
          activeFile.value = "";
          const result = await api.finalizeUploadCase(token, group.token, signal);
          if (!isCurrent(operation)) return;
          if (result?.status !== "queued" || !result.case_no) throw new Error("服务端未确认档案创建结果，已暂停批次。");
          // 终结回执已确认当前公司。上传期间按回执更新本地状态，避免逐公司重读整批。
          Object.assign(group, {
            status: result.status, case_no: result.case_no, recognition_status: result.job?.status || "queued",
            recognition_job_id: result.job?.id, recognition_message: result.job?.message
          });
          for (const file of group.files ?? []) {
            if (file.status === "uploaded") file.status = "finalized";
          }
          if (result.file_issues?.length) caseIssues.value[group.token] = result.file_issues;
        } catch (failure) {
          if (!isCurrent(operation)) return;
          if (signal.aborted || !(failure instanceof BondHttpError) ||
              ![400, 409, 413, 422].includes(failure.status)) throw failure;
          caseErrors.value[groupToken] = message(failure);
          if (activeFile.value) fileErrors.value[activeFile.value] ||= caseErrors.value[groupToken];
          activeFile.value = "";
          continue;
        }
      }
      // 整批结束后以服务端状态对账。暂停和异常继续走原有恢复同步。
      await synchronize(token, operation);
      if (!isCurrent(operation)) return;
      const failed = remote.value.cases.filter(group => caseErrors.value[group.token]);
      if (failed.length) {
        error.value = `有 ${failed.length} 家公司未完成建档：` +
          failed.slice(0, 5).map(group => group.folder_name).join("、") + (failed.length > 5 ? " 等" : "") +
          "。已在各公司下标注原因，可核对后重试或补充材料。";
      }
      if (remote.value?.status === "completed") notice.value = "本批次档案已创建，可逐案查看识别结果。";
    } catch (failure) {
      if (!isCurrent(operation)) return;
      if (!signal.aborted) {
        error.value = message(failure);
        if (activeFile.value) fileErrors.value[activeFile.value] ||= error.value;
        if (activeCase.value) caseErrors.value[activeCase.value] = error.value;
        if (failure instanceof BondHttpError && failure.status === 404) validated.value = false;
      } else {
        notice.value = phase.value === "checking" ? "已取消校验，请重新选择原目录。" : "上传已暂停，服务端已接收的分片会保留。";
      }
      if (token) {
        const recovery = begin("pausing");
        try {
          await synchronize(token, recovery);
        } catch (recoveryError) {
          if (isCurrent(recovery) && !recovery.signal.aborted && !error.value) error.value = message(recoveryError);
        } finally {
          end(recovery);
        }
      }
    } finally {
      end(operation);
    }
  }

  function pause() {
    if (phase.value !== "uploading") return;
    phase.value = "pausing";
    controller?.abort();
  }

  async function refreshRecognition(jobId?: number) {
    if (!remote.value || disposed || working.value) return;
    const token = remote.value.token;
    const operation = begin("saving");
    error.value = "";
    try {
      if (jobId !== undefined) await api.retryRecognitionJob(jobId, operation.signal);
      await synchronize(token, operation);
    } catch (failure) {
      if (isCurrent(operation) && !operation.signal.aborted) error.value = message(failure);
    } finally {
      end(operation);
    }
  }

  function cancelPreparation() {
    if (processingFiles.value) controller?.abort();
  }

  async function updateBatch(action: "cancel" | "skip", file?: BatchFile) {
    if (disposed || !remote.value || !active.value || working.value || (action === "skip" && (!file || !validated.value))) return;
    const operation = begin("saving");
    const token = remote.value.token;
    error.value = "";
    notice.value = "";
    try {
      if (action === "cancel") {
        const result = await api.cancelUploadBatch(token, operation.signal);
        if (!isCurrent(operation)) return;
        applyRemote(result.batch);
        const summary = result.batch.cases.filter(group => group.status === "queued" && group.case_no).length;
        notice.value = "批次已取消，已创建的 " + summary + " 份档案保留。";
        matched.clear();
        verifiedDigests = {};
        validated.value = false;
      } else if (file) {
        const { file: acknowledged } = await api.skipUploadFile(token, file.token,
          fileErrors.value[file.token] || "用户选择跳过，待补充资料", operation.signal);
        checkSkippedFile(acknowledged, file.token);
        if (!isCurrent(operation)) return;
        Object.assign(file, acknowledged);
        delete fileErrors.value[file.token];
      }
      await synchronize(token, operation);
    } catch (failure) {
      if (isCurrent(operation) && !operation.signal.aborted) error.value = message(failure);
    } finally {
      end(operation);
    }
  }

  /** 删除选中的批次记录：级联清理分片与登记行，已创建的档案保留。 */
  async function deleteBatch(token: string) {
    if (disposed || working.value) return;
    const operation = begin("saving");
    error.value = "";
    notice.value = "";
    try {
      await api.deleteUploadBatch(token, operation.signal);
      if (!isCurrent(operation)) return;
      available.value = available.value.filter(item => item.token !== token);
      cleanDigests({ token } as BatchDetail);
      if (remote.value?.token === token) {
        forgetFiles();
        remote.value = undefined;
        caseType.value = "";
        note.value = "";
        sheetFile.value = undefined;
      }
      notice.value = "批次记录已删除，已创建的档案保留。";
      listed = false;
      void restore();
    } catch (failure) {
      if (isCurrent(operation) && !operation.signal.aborted) error.value = message(failure);
    } finally {
      end(operation);
    }
  }

  /** 批量删除勾选的批次记录：逐条删除后刷新列表，已创建的档案保留。 */
  async function deleteBatches(tokens: string[]) {
    if (disposed || working.value || !tokens.length) return;
    const operation = begin("saving");
    error.value = "";
    notice.value = "";
    try {
      const result = await api.deleteUploadBatches(tokens, operation.signal);
      if (!isCurrent(operation)) return;
      const removed = new Set(result.deleted);
      for (const token of result.deleted) cleanDigests({ token } as BatchDetail);
      if (remote.value?.token && removed.has(remote.value.token)) {
        forgetFiles();
        remote.value = undefined;
        caseType.value = "";
        note.value = "";
        sheetFile.value = undefined;
      }
      available.value = available.value.filter(item => !removed.has(item.token));
      notice.value = result.missing.length
        ? `已删除 ${result.deleted.length} 条，${result.missing.length} 条跳过（无权或已不存在）。`
        : `已删除 ${result.deleted.length} 条批次记录，已创建的档案保留。`;
      listed = false;
      void restore();
    } catch (failure) {
      if (isCurrent(operation) && !operation.signal.aborted) error.value = message(failure);
    } finally {
      end(operation);
    }
  }

  function releasePage() {
    const previous = controller;
    controller = undefined;
    previous?.abort();
    phase.value = "idle";
    processing.value = undefined;
    activeFile.value = "";
    activeCase.value = "";
    listed = false;
    available.value = [];
    reset();
  }

  function dispose() {
    releasePage();
    disposed = true;
  }

  return { available, remote, directory, caseType, note, batchName, archiveName, phase, error, notice, storageNotice, fileErrors, caseErrors, caseIssues, activeFile, activeCase,
    active, working, folders, created, ready, validated, preserveOriginal, extraFolders, selectionWarnings, selectionExclusions,
    processing, processingFiles, received, sheetFile, sheetReady, sheetParsed, selectSheet,
    uploadMode, container, containerFile, containerPreview, pdfMode, selectContainer, setUploadMode, discardContainer, updateContainerGroups, runContainer, confirmContainer,
    mixed, mixedFileEntries, mixedPreview, selectMixedMaterials, discardMixed, runMixed, updateMixedGroups, confirmMixed,
    restore, selectFiles, selectMaterials, selectGroups, removeDirectory,
    confirmOriginalFolders, run, pause, cancelPreparation, updateBatch, refreshRecognition, deleteBatch, deleteBatches, reset, releasePage, dispose };
}

type BatchUpload = ReturnType<typeof createBatchUpload>;
const batchScope: InjectionKey<ShallowRef<BatchUpload | undefined>> = Symbol("bond batch upload");

/** Owns a single authenticated upload store and browser-exit protection. */
export function provideBatchUpload() {
  const current = shallowRef<BatchUpload>();
  provide(batchScope, current);
  watch(() => session.state.epoch, () => {
    current.value?.dispose();
    current.value = session.state.user ? createBatchUpload() : undefined;
  }, { flush: "sync", immediate: true });

  function warnExit(event: BeforeUnloadEvent) {
    event.preventDefault();
    event.returnValue = true;
  }
  function releasePage() { current.value?.releasePage(); }
  function restorePage(event: PageTransitionEvent) { if (event.persisted) void current.value?.restore(); }
  watch(() => current.value?.working.value, working => {
    if (working) window.addEventListener("beforeunload", warnExit);
    else window.removeEventListener("beforeunload", warnExit);
  }, { flush: "sync" });
  window.addEventListener("pagehide", releasePage);
  window.addEventListener("pageshow", restorePage);
  onBeforeUnmount(() => {
    current.value?.dispose();
    window.removeEventListener("beforeunload", warnExit);
    window.removeEventListener("pagehide", releasePage);
    window.removeEventListener("pageshow", restorePage);
  });
  return current;
}

/** Pages read the layout-owned instance, so unmounting a route cannot stop it. */
export function useBatchUpload() {
  const batch = inject(batchScope)?.value;
  if (!batch) throw new Error("批量上传需要已登录的会话");
  return batch;
}
