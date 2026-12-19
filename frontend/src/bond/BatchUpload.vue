<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from "vue";
import { maxBatchCases, syntheticBatchFiles, type DirectoryGroup } from "./batch-directory";
import { containerExtensions, containerPreviewNotice, containerStatusLabel } from "./batch-container";
import { mixedPreviewNotice, mixedStatusLabel } from "./batch-mixed";
import { describeRecognitionFailure } from "./batch-errors";
import { fileIsReady } from "./batch-transfer";
import { caseDetailPath, caseTypeLabel, formatDateTime } from "./contract";
import { useBatchUpload } from "./use-batch-upload";
import MaterialDropArea from "./MaterialDropArea.vue";
import BatchFolderPicker from "./BatchFolderPicker.vue";
import { groupExclusions, intakeFolders, pickerMaterials, type FolderSelectionMode, type MaterialSelection } from "./material-selection";
import { localRecognition } from "./recognition-mode";
import type { BatchContainerCase } from "./batch-types";

const { available, remote, directory, caseType, note, batchName, archiveName, phase, error, notice, storageNotice, fileErrors, caseErrors, caseIssues, activeFile, activeCase,
  active, working, folders, created, ready, validated, preserveOriginal, extraFolders, selectionWarnings, selectionExclusions, processing, processingFiles, received,
  sheetFile, sheetReady, sheetParsed, selectSheet, uploadMode, container, containerFile, containerPreview, pdfMode, selectContainer, setUploadMode, discardContainer, updateContainerGroups, runContainer, confirmContainer,
  mixed, mixedFileEntries, mixedPreview, selectMixedMaterials, discardMixed, runMixed, updateMixedGroups, confirmMixed,
  restore, selectFiles, selectMaterials, selectGroups, removeDirectory, confirmOriginalFolders, run, pause, cancelPreparation, updateBatch, refreshRecognition, deleteBatch, deleteBatches, reset } = useBatchUpload();
const demo = import.meta.env.VITE_BOND_DEMO === "1";
const acceptance = import.meta.env.VITE_BOND_LOCAL_RECOGNITION === "acceptance";
const cancelConfirm = ref(false);
const deleteConfirm = ref(false);
const deleteTarget = ref<string>();
const bulkDeleteOpen = ref(false);
const bulkChecked = ref<string[]>([]);

function openBulkDelete() {
  bulkChecked.value = [];
  bulkDeleteOpen.value = true;
}

const bulkAll = computed({
  get: () => available.value.length > 0 && bulkChecked.value.length === available.value.length,
  set: (checked: boolean) => { bulkChecked.value = checked ? available.value.map(batch => batch.token) : []; }
});

async function confirmBulkDelete() {
  const tokens = [...bulkChecked.value];
  bulkDeleteOpen.value = false;
  bulkChecked.value = [];
  if (tokens.length) await deleteBatches(tokens);
}
const selectionMode = ref<FolderSelectionMode>("companies");
const reading = ref(false);
const dropError = ref("");
const folderPicker = ref<HTMLInputElement>();
const parentPicker = ref<HTMLInputElement>();
const sheetPicker = ref<HTMLInputElement>();
const containerPicker = ref<HTMLInputElement>();
const mixedPicker = ref<HTMLInputElement>();
const mixedFilePicker = ref<HTMLInputElement>();
const containerAccept = containerExtensions.join(",");
const previewDraft = ref<BatchContainerCase[]>([]);
const newGroupName = ref("");
const groupEditError = ref("");
const mixedPreviewDraft = ref<BatchContainerCase[]>([]);
const mixedNewGroupName = ref("");
const mixedGroupEditError = ref("");
let customGroupSeq = 0;
const parentSelection = shallowRef<ReturnType<typeof intakeFolders>>();
const expandedFiles = ref(new Set<string>());
const compactFiles = computed(() => (remote.value?.total_cases ?? Math.max(previewDraft.value.length, mixedPreviewDraft.value.length) ?? folders.value.length) >= 500);
const headingRef = ref<HTMLElement>();
const operationRef = ref<HTMLElement>();
const showJumpControls = ref(false);
const atTop = ref(true);
const atBottom = ref(false);
const operationHeight = ref(0);
let jumpFrame = 0;
let operationObserver: ResizeObserver | undefined;
watch(() => remote.value?.token, () => expandedFiles.value.clear());

function toggleFiles(key: string) {
  if (expandedFiles.value.has(key)) expandedFiles.value.delete(key);
  else expandedFiles.value.add(key);
}

function clonePreviewCases(cases: BatchContainerCase[] = []) {
  return cases.map(group => ({ ...group, files: group.files.map(file => ({ ...file })) }));
}

function previewSignature(cases: BatchContainerCase[]) {
  return JSON.stringify(cases.map(group => [
    group.folder_key, group.folder_name.trim(), group.files.map(file => file.token)
  ]));
}

const previewDirty = computed(() => previewSignature(previewDraft.value) !==
  previewSignature(containerPreview.value?.cases ?? []));

watch(containerPreview, preview => {
  previewDraft.value = clonePreviewCases(preview?.cases ?? []);
  newGroupName.value = "";
  groupEditError.value = "";
}, { immediate: true });

function refreshPreviewGroup(group: BatchContainerCase) {
  group.file_count = group.files.length;
  group.total_bytes = group.files.reduce((sum, file) => sum + file.size, 0);
}

function movePreviewFile(fromKey: string, fileToken: string, event: Event) {
  const targetKey = (event.target as HTMLSelectElement).value;
  const from = previewDraft.value.find(group => group.folder_key === fromKey);
  const target = previewDraft.value.find(group => group.folder_key === targetKey);
  if (!from || !target || from === target) return;
  const index = from.files.findIndex(file => file.token === fileToken);
  if (index < 0) return;
  const [file] = from.files.splice(index, 1);
  target.files.push(file);
  refreshPreviewGroup(from);
  refreshPreviewGroup(target);
}

function addPreviewGroup() {
  const name = newGroupName.value.trim();
  if (!name) {
    groupEditError.value = "请输入新公司分组名称";
    return;
  }
  if (previewDraft.value.some(group => group.folder_name.trim().toLowerCase() === name.toLowerCase())) {
    groupEditError.value = "已存在同名公司分组";
    return;
  }
  previewDraft.value.push({
    folder_key: "custom-" + Date.now() + "-" + (++customGroupSeq),
    folder_name: name,
    file_count: 0,
    total_bytes: 0,
    files: []
  });
  newGroupName.value = "";
  groupEditError.value = "";
}

async function savePreviewGroups() {
  if (working.value || !container.value) return;
  groupEditError.value = "";
  const cases = previewDraft.value.filter(group => group.files.length);
  if (!cases.length) {
    groupEditError.value = "至少保留一个含材料的公司分组";
    return;
  }
  if (cases.some(group => !group.folder_name.trim())) {
    groupEditError.value = "公司分组名称不能为空";
    return;
  }
  if (new Set(cases.map(group => group.folder_name.trim().toLowerCase())).size !== cases.length) {
    groupEditError.value = "公司分组名称不能重复";
    return;
  }
  await updateContainerGroups(cases.map(group => ({
    folder_key: group.folder_key,
    folder_name: group.folder_name.trim(),
    file_tokens: group.files.map(file => file.token)
  })));
}

const mixedPreviewDirty = computed(() => previewSignature(mixedPreviewDraft.value) !==
  previewSignature(mixedPreview.value?.cases ?? []));

watch(mixedPreview, preview => {
  mixedPreviewDraft.value = clonePreviewCases(preview?.cases ?? []);
  mixedNewGroupName.value = "";
  mixedGroupEditError.value = "";
}, { immediate: true });

function refreshMixedPreviewGroup(group: BatchContainerCase) {
  group.file_count = group.files.length;
  group.total_bytes = group.files.reduce((sum, file) => sum + file.size, 0);
}

function moveMixedPreviewFile(fromKey: string, fileToken: string, event: Event) {
  const targetKey = (event.target as HTMLSelectElement).value;
  const from = mixedPreviewDraft.value.find(group => group.folder_key === fromKey);
  const target = mixedPreviewDraft.value.find(group => group.folder_key === targetKey);
  if (!from || !target || from === target) return;
  const index = from.files.findIndex(file => file.token === fileToken);
  if (index < 0) return;
  const [file] = from.files.splice(index, 1);
  target.files.push(file);
  refreshMixedPreviewGroup(from);
  refreshMixedPreviewGroup(target);
}

function addMixedPreviewGroup() {
  const name = mixedNewGroupName.value.trim();
  if (!name) {
    mixedGroupEditError.value = "请输入新公司分组名称";
    return;
  }
  if (mixedPreviewDraft.value.some(group => group.folder_name.trim().toLowerCase() === name.toLowerCase())) {
    mixedGroupEditError.value = "已存在同名公司分组，可选择合并或使用不同名称";
    return;
  }
  mixedPreviewDraft.value.push({
    folder_key: "mixed-custom-" + Date.now() + "-" + (++customGroupSeq),
    folder_name: name,
    file_count: 0,
    total_bytes: 0,
    files: []
  });
  mixedNewGroupName.value = "";
  mixedGroupEditError.value = "";
}

function mergeMixedPreviewTarget(sourceKey: string, event: Event) {
  const select = event.target as HTMLSelectElement;
  const targetKey = select.value;
  if (!targetKey || targetKey === sourceKey) return;
  const source = mixedPreviewDraft.value.find(group => group.folder_key === sourceKey);
  const target = mixedPreviewDraft.value.find(group => group.folder_key === targetKey);
  if (!source || !target) return;
  target.files.push(...source.files);
  refreshMixedPreviewGroup(target);
  mixedPreviewDraft.value = mixedPreviewDraft.value.filter(group => group.folder_key !== sourceKey);
  mixedGroupEditError.value = "";
}

function mergeDuplicateMixedGroups() {
  const groups: BatchContainerCase[] = [];
  const byName = new Map<string, BatchContainerCase>();
  for (const group of mixedPreviewDraft.value) {
    const key = group.folder_name.trim().toLowerCase();
    const existing = key ? byName.get(key) : undefined;
    if (existing) {
      existing.files.push(...group.files);
      refreshMixedPreviewGroup(existing);
    } else {
      if (key) byName.set(key, group);
      groups.push(group);
    }
  }
  if (groups.length === mixedPreviewDraft.value.length) {
    mixedGroupEditError.value = "没有同名公司分组需要合并";
    return;
  }
  for (const group of groups) refreshMixedPreviewGroup(group);
  mixedPreviewDraft.value = groups;
  mixedGroupEditError.value = "";
}

function resetMixedPreviewDraft() {
  mixedPreviewDraft.value = clonePreviewCases(mixedPreview.value?.cases ?? []);
  mixedNewGroupName.value = "";
  mixedGroupEditError.value = "";
}

async function saveMixedPreviewGroups() {
  if (working.value || !mixed.value) return;
  mixedGroupEditError.value = "";
  const cases = mixedPreviewDraft.value.filter(group => group.files.length);
  if (!cases.length) {
    mixedGroupEditError.value = "至少保留一个含材料的公司分组";
    return;
  }
  if (cases.some(group => !group.folder_name.trim())) {
    mixedGroupEditError.value = "公司分组名称不能为空";
    return;
  }
  if (new Set(cases.map(group => group.folder_name.trim().toLowerCase())).size !== cases.length) {
    mixedGroupEditError.value = "仍有同名公司分组，请先合并同名分组或改名后再保存";
    return;
  }
  await updateMixedGroups(cases.map(group => ({
    folder_key: group.folder_key,
    folder_name: group.folder_name.trim(),
    file_tokens: group.files.map(file => file.token)
  })));
}

function chooseMixed(event: Event) {
  const input = event.target as HTMLInputElement;
  const files = Array.from(input.files ?? []);
  input.value = "";
  if (!files.length) return;
  dropError.value = "";
  selectMixedMaterials(pickerMaterials(files));
}

const selected = computed(() => ({
  files: folders.value.reduce((count, group) => count + group.files.length, 0),
  bytes: folders.value.reduce((sum, group) => sum + group.files.reduce((bytes, item) => bytes + item.file.size, 0), 0)
}));
const excluded = computed(() => [
  ...(containerPreview.value?.excluded ?? []),
  ...(mixedPreview.value?.excluded ?? []),
  ...selectionExclusions.value,
  ...directory.value.flatMap(group => group.rejected.map(item => ({
    path: group.key + "/" + item.relativePath, reason: item.reason
  })))
]);
const containerSummary = computed(() => containerPreview.value ? containerPreviewNotice(containerPreview.value) : "");
const mixedSummary = computed(() => mixedPreview.value ? mixedPreviewNotice(mixedPreview.value) : "");
const isPdfContainer = computed(() => /\.pdf$/i.test(containerFile.value?.name || container.value?.original_name || ""));
const sheetKindLabels: Record<string, string> = { smarty: "地址查验截图", street_view: "街景截图", duplicate_check: "查重截图" };
const busyText = computed(() => ({
  idle: "", restoring: "正在读取可恢复批次", preparing: "正在整理目录和准备图片",
  checking: "正在核对文件 SHA-256",
  uploading: uploadMode.value === "container" ? "正在分片上传并解析容器" : uploadMode.value === "mixed" ? "正在分片上传并解析混合合集" : "正在分片上传并逐案创建档案",
  pausing: "正在同步服务端进度", saving: "正在提交批次操作"
})[phase.value]);
const batchLabels: Record<string, string> = { uploading: "可继续上传", failed: "待恢复", completed: "批次已完成", cancelled: "批次已取消", expired: "批次已过期" };
const caseLabels: Record<string, string> = { uploading: "待完成", failed: "待恢复", finalizing: "正在创建档案", queued: "上传完成 · 已建档", cancelled: "已取消" };
const recognitionLabels: Record<string, string> = { queued: "识别排队", running: "正在识别", succeeded: "识别完成",
  needs_review: "识别完成 · 待复核", failed: "识别失败", cancelled: "识别取消" };
const fileLabels: Record<string, string> = { pending: "待上传", uploading: "待继续", uploaded: "文件已合并", finalized: "已纳入档案",
  problem: "待补充", skipped: "已跳过", missing: "文件缺失" };

function sizeLabel(bytes: number) {
  if (bytes >= 1024 ** 3) return (bytes / 1024 ** 3).toFixed(2) + " GB";
  if (bytes >= 1024 ** 2) return (bytes / 1024 ** 2).toFixed(1) + " MB";
  if (bytes >= 1024) return (bytes / 1024).toFixed(1) + " KB";
  return bytes + " B";
}

function percent(loaded: number, total: number) {
  return total ? Math.min(100, Math.round(loaded / total * 100)) : 0;
}

const sheetLabels: Record<string, string> = { uploading: "待上传", uploaded: "已合并 · 待解析", parsed: "已解析", problem: "解析失败" };
const sheetStatus = computed(() => remote.value?.sheet?.status);
const sheetSummary = computed(() => {
  if (sheetFile.value) return sheetFile.value.name + " · " + sizeLabel(sheetFile.value.size);
  const status = sheetStatus.value;
  if (status === "parsed") return (remote.value?.sheet?.original_name ?? "公司地址表") + " · 已解析";
  if (status && status !== "uploading") return (remote.value?.sheet?.original_name ?? "公司地址表") + " · " + (sheetLabels[status] || status);
  return "";
});

function chooseSheet(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  selectSheet(file);
}

function syntheticContainerFile() {
  return new File(["SYNTHETIC ZIP CONTAINER — mock backend preview"], "BOND合成容器.zip",
    { type: "application/zip", lastModified: 1 });
}

function chooseContainer(event: Event) {
  const input = event.target as HTMLInputElement;
  const files = Array.from(input.files ?? []);
  input.value = "";
  if (!files.length) return;
  if (files.length !== 1) {
    dropError.value = "一次只能选择一个容器文件";
    return;
  }
  dropError.value = "";
  selectContainer(files[0]);
}

function useContainerSelection(selection: MaterialSelection) {
  dropError.value = "";
  if (selection.entries.length !== 1) {
    dropError.value = "一次只能选择一个容器文件";
    return;
  }
  selectContainer(selection.entries[0]?.file);
}

function switchUploadMode(mode: "folder" | "collection" | "container" | "mixed") {
  dropError.value = "";
  parentSelection.value = undefined;
  selectionMode.value = mode === "collection" ? "collection" : "companies";
  setUploadMode(mode);
}

function choose(event: Event) {
  const input = event.target as HTMLInputElement;
  const files = Array.from(input.files ?? []);
  input.value = "";
  if (!files.length) return;
  const selection = pickerMaterials(files);
  if (!remote.value && (input === parentPicker.value || selectionMode.value === "parent")) {
    previewParent(selection);
  } else {
    useSelection(selection);
  }
}

// Defer file preparation until the user confirms the company subdirectories.
function previewParent(selection: MaterialSelection) {
  if (working.value || remote.value) return;
  dropError.value = "";
  try {
    const candidate = intakeFolders(selection, selectionMode.value === "collection" ? "collection" : "parent");
    if (!candidate.groups.some(group => group.files.length)) {
      dropError.value = "没有找到含可上传材料的公司子目录，请选择包含公司文件夹的上级目录。";
      return;
    }
    parentSelection.value = candidate;
  } catch (failure) {
    dropError.value = failure instanceof Error ? failure.message : "无法读取公司子目录";
  }
}

function closeParent() {
  parentSelection.value = undefined;
}

function addCheckedFolders(groups: DirectoryGroup[]) {
  if (!parentSelection.value || remote.value || working.value || !groups.length) return;
  const excluded = [...parentSelection.value.excluded, ...groupExclusions(groups)];
  closeParent();
  void selectGroups(groups, excluded);
}

function useSelection(selection: MaterialSelection) {
  dropError.value = "";
  if (!remote.value && uploadMode.value === "mixed") {
    selectMixedMaterials(selection);
    return;
  }
  if (!remote.value && selectionMode.value !== "companies") previewParent(selection);
  else void selectMaterials(selection, selectionMode.value);
}

async function cancelBatch() {
  cancelConfirm.value = false;
  await updateBatch("cancel");
}

async function removeBatch() {
  const token = deleteTarget.value;
  deleteConfirm.value = false;
  deleteTarget.value = undefined;
  if (token) await deleteBatch(token);
}

function formatBulkBatch(token: string) {
  const batch = available.value.find(item => item.token === token);
  if (!batch) return token;
  return `${formatDateTime(batch.created_at)} · ${batch.total_cases} 个档案 · ${batch.note || "无备注"}`;
}

function updateJumpState() {
  cancelAnimationFrame(jumpFrame);
  jumpFrame = requestAnimationFrame(() => {
    const root = document.scrollingElement || document.documentElement;
    operationHeight.value = operationRef.value?.getBoundingClientRect().height ?? 0;
    const titleTop = headingRef.value ? root.scrollTop + headingRef.value.getBoundingClientRect().top : 0;
    showJumpControls.value = root.scrollHeight > innerHeight + 100;
    atTop.value = root.scrollTop <= titleTop + 2;
    atBottom.value = root.scrollTop + innerHeight >= root.scrollHeight - 2;
  });
}

function jumpTop() {
  const root = document.scrollingElement || document.documentElement;
  const top = headingRef.value ? root.scrollTop + headingRef.value.getBoundingClientRect().top : 0;
  root.scrollTo({ top: Math.max(0, top), behavior: "smooth" });
}

function jumpBottom() {
  const root = document.scrollingElement || document.documentElement;
  root.scrollTo({ top: root.scrollHeight, behavior: "smooth" });
}

onMounted(() => {
  void restore();
  updateJumpState();
  if (operationRef.value) {
    operationObserver = new ResizeObserver(() => {
      operationHeight.value = operationRef.value?.getBoundingClientRect().height ?? 0;
    });
    operationObserver.observe(operationRef.value);
  }
  addEventListener("scroll", updateJumpState, { passive: true });
  addEventListener("resize", updateJumpState);
  addEventListener("wheel", updateJumpState, { passive: true });
  addEventListener("keydown", updateJumpState);
  addEventListener("pointerup", updateJumpState);
});
onBeforeUnmount(() => {
  cancelAnimationFrame(jumpFrame);
  operationObserver?.disconnect();
  removeEventListener("scroll", updateJumpState);
  removeEventListener("resize", updateJumpState);
  removeEventListener("wheel", updateJumpState);
  removeEventListener("keydown", updateJumpState);
  removeEventListener("pointerup", updateJumpState);
});
watch(() => remote.value?.token, token => {
  if (token) selectionMode.value = remote.value?.source === "collection" ? "collection"
    : remote.value?.source === "mixed" ? "companies"
      : remote.value?.cases.some(group => group.folder_key.includes("/")) ? "parent" : "companies";
}, { immediate: true });
watch(uploadMode, mode => {
  if (mode === "collection") selectionMode.value = "collection";
  else if (mode === "mixed" || selectionMode.value === "collection") selectionMode.value = "companies";
}, { immediate: true });
</script>

<template>
  <section class="bond-batch-page" aria-labelledby="batch-upload-heading"
    :style="{ '--bond-operation-height': operationHeight + 'px' }">
    <el-alert v-if="error || dropError" class="bond-batch-error-top" :title="error || dropError"
      type="error" :closable="false" show-icon />
    <div class="archive-card case-panel bond-batch-settings">
      <h2 id="batch-upload-heading" ref="headingRef" class="bond-batch-form-title">批量上传</h2>
      <div v-if="available.length || remote" class="bond-batch-actions">
        <label v-if="available.length">{{ localRecognition ? "上传批次记录" : "可恢复批次" }}
          <select :value="remote?.token ?? ''" :disabled="working" @change="restore(($event.target as HTMLSelectElement).value)">
            <option disabled value="">选择批次</option>
            <option v-for="batch in available" :key="batch.token" :value="batch.token">
              {{ formatDateTime(batch.created_at) }} · {{ caseTypeLabel(batch.case_type) }} · {{ batch.total_cases }} 个档案 · {{ sizeLabel(batch.uploaded_bytes) }} 已接收 · {{ batch.note || "无备注" }} · 有效至 {{ formatDateTime(batch.expires_at) }}
            </option>
          </select>
        </label>
        <el-button :disabled="working || reading" @click="reset">准备新批次</el-button>
        <el-button v-if="available.length" :disabled="working" @click="openBulkDelete">批量删除…</el-button>
        <el-button v-if="remote && localRecognition" :disabled="working" @click="refreshRecognition()">刷新识别状态</el-button>
        <el-button v-if="remote" type="danger" plain :disabled="working" @click="deleteTarget = remote.token; deleteConfirm = true">删除此批次</el-button>
      </div>
      <p v-if="available.length && !remote" class="subtle">请选择一个批次续传，或选择上传方式准备新批次。</p>
      <div class="bond-upload-fields">
        <label>公司类型
          <select v-model="caseType" name="case_type" :disabled="working || !!remote || Boolean(container) || Boolean(mixed)">
            <option disabled value="">请选择</option>
            <option value="own">自有公司</option>
            <option value="client">客户公司</option>
          </select>
        </label>
        <label>批次备注
          <input v-model="note" :disabled="working || !!remote || Boolean(container) || Boolean(mixed)" maxlength="500" placeholder="选填，随来源目录名一起保存" />
        </label>
        <label v-if="!remote">首次日期大档案名称
          <input v-model="archiveName" name="archive_name" maxlength="120" :disabled="working || Boolean(container) || Boolean(mixed)" placeholder="当天首次生效，留空使用日期" />
        </label>
        <label v-if="!remote">首次日期批次名称
          <input v-model="batchName" name="batch_name" maxlength="120" :disabled="working || Boolean(container) || Boolean(mixed)" placeholder="当天该类型首次生效，留空自动生成" />
        </label>
      </div>
      <p v-if="!remote" class="subtle">客户公司和自有公司会进入当天大档案下的不同子档案；批次名称只对当前公司类型生效。</p>
      <fieldset v-if="!remote" class="bond-folder-mode" :disabled="working || reading">
        <legend>上传方式</legend>
        <label><input type="radio" name="batch-source" value="folder" :checked="uploadMode === 'folder'" :disabled="working || reading" @change="switchUploadMode('folder')" /> 文件夹 + 公司地址表</label>
        <label><input type="radio" name="batch-source" value="collection" :checked="uploadMode === 'collection'" :disabled="working || reading" @change="switchUploadMode('collection')" /> 文件夹合集（无需地址表）</label>
        <label><input type="radio" name="batch-source" value="mixed" :checked="uploadMode === 'mixed'" :disabled="working || reading" @change="switchUploadMode('mixed')" /> 混合合集（文件夹 / Excel / 压缩包）</label>
        <label><input type="radio" name="batch-source" value="container" :checked="uploadMode === 'container'" :disabled="working || reading" @change="switchUploadMode('container')" /> 单个容器文件</label>
      </fieldset>
      <template v-if="(!remote || active) && uploadMode === 'folder'">
        <fieldset class="bond-folder-mode" :disabled="working || reading">
          <legend>按什么方式分组</legend>
          <label><input v-model="selectionMode" type="radio" name="batch-folder-mode" value="companies" /> 独立公司目录</label>
          <label><input v-model="selectionMode" type="radio" name="batch-folder-mode" value="parent" /> 含多家公司的上级目录</label>
        </fieldset>
        <div>
          <MaterialDropArea :disabled="working" :label="selectionMode === 'companies'
            ? '拖入公司文件夹，或点击选择' : '拖入上级文件夹，或点击选择'"
            :picker-label="remote ? '重新选择原目录' : selectionMode === 'parent' ? '选择上级文件夹' : directory.length ? '继续添加文件夹' : '选择单个公司文件夹'"
            :hint="remote ? '分次选齐原目录后核对摘要。' : '每家公司对应一个档案，保留公司内部的子目录。'"
            @pick="folderPicker?.click()" @selected="useSelection" @error="dropError = $event" @reading="reading = $event">
            <input ref="folderPicker" type="file" name="batch-folder" webkitdirectory multiple hidden :disabled="working || reading" @change="choose" />
            <input v-if="!remote" ref="parentPicker" type="file" name="batch-parent-folder" webkitdirectory hidden
              :disabled="working || reading" @change="choose" />
            <el-button v-if="!remote" :disabled="working || reading" @click="parentPicker?.click()">一次选择多个公司文件夹</el-button>
          </MaterialDropArea>
        </div>
        <div>
          <MaterialDropArea :disabled="working || sheetParsed" label="拖入公司地址表（xlsx/xlsm），或点击选择"
            picker-label="选择公司地址表 xlsx/xlsm"
            hint="第二个必选上传口：档案编号按表格公司行序排列，每行四张截图随档导出。两份材料都上传后才能进入分析。"
            @pick="sheetPicker?.click()" @selected="selection => selectSheet(selection.entries[0]?.file)" @error="dropError = $event">
            <input ref="sheetPicker" type="file" name="company-sheet" accept=".xlsx,.xlsm" hidden
              :disabled="working || sheetParsed" @change="chooseSheet" />
          </MaterialDropArea>
          <p v-if="sheetSummary" class="subtle">公司地址表：{{ sheetSummary }}</p>
          <p v-else-if="!remote" class="subtle">尚未选择公司地址表。材料目录和地址表都传齐后才能创建批次。</p>
        </div>
        <div v-if="demo" class="bond-batch-demo-actions">
          <el-button link type="primary" :disabled="working || reading" @click="selectFiles(syntheticBatchFiles())">使用合成批次</el-button>
          <el-button link type="primary" :disabled="working || reading" @click="selectFiles(syntheticBatchFiles(false, true))">使用含坏文件的合成批次</el-button>
          <el-button v-if="active" link type="primary" :disabled="working || reading" @click="selectFiles(syntheticBatchFiles(true))">选择修改过的合成批次</el-button>
        </div>
      </template>
      <template v-else-if="(!remote || active) && uploadMode === 'collection'">
        <div>
          <MaterialDropArea :disabled="working || reading"
            :label="remote ? '重新选择原公司文件夹合集，或点击选择' : '拖入公司文件夹合集，或点击选择'"
            picker-label="选择公司文件夹合集根目录"
            hint="选择直接包含公司子目录的上级文件夹，例如 11.4，也可选择包含 11.4、11.5 等月份目录的总文件夹；系统按日期序号或公司后缀识别公司目录，无需公司地址表。"
            @pick="parentPicker?.click()" @selected="useSelection" @error="dropError = $event" @reading="reading = $event">
            <input ref="parentPicker" type="file" name="batch-collection-folder" webkitdirectory hidden
              :disabled="working || reading" @change="choose" />
          </MaterialDropArea>
          <p class="subtle">每家公司对应一个档案；公司目录内的子目录和标准文件名会原样保留，查重、地址查验、街景等截图继续随档归档。</p>
        </div>
      </template>
      <template v-else-if="!remote && uploadMode === 'mixed'">
        <div>
          <MaterialDropArea :disabled="working || reading || Boolean(mixedPreview)"
            label="拖入混合合集文件夹，或点击选择" picker-label="选择混合合集总文件夹"
            hint="选择包含公司文件夹、Excel 地址表/工作簿和 ZIP/TAR/7Z/RAR 压缩包的本地总文件夹；上传后先解析预览，确认后才创建档案。"
            @pick="mixedPicker?.click()" @selected="useSelection" @error="dropError = $event" @reading="reading = $event">
            <input ref="mixedPicker" type="file" name="batch-mixed-folder" webkitdirectory multiple hidden
              :disabled="working || reading || Boolean(mixedPreview)" @change="chooseMixed" />
            <input ref="mixedFilePicker" type="file" name="batch-mixed-files" multiple hidden
              :disabled="working || reading || Boolean(mixedPreview)" @change="chooseMixed" />
          </MaterialDropArea>
          <div class="bond-batch-demo-actions">
            <el-button :disabled="working || reading || Boolean(mixedPreview)" @click="mixedFilePicker?.click()">选择混合文件（不含目录）</el-button>
          </div>
          <p v-if="mixedFileEntries.length" class="subtle">
            已选择 {{ mixedFileEntries.length }} 个本地文件 · {{ sizeLabel(mixedFileEntries.reduce((sum, item) => sum + item.file.size, 0)) }}；上传后由服务端自动展开压缩包并解析 Excel，可在预览中合并同名公司或处理「待确认公司」。
          </p>
          <p v-else-if="mixedPreview" class="subtle">已恢复上次混合合集解析预览，可继续调整分组并确认导入。</p>
          <p v-else class="subtle">支持公司文件夹、公司地址表 xlsx/xlsm、其他 Excel 工作簿、ZIP/TAR/GZ/BZ2/XZ 压缩包；服务器装有 7z 时同时支持 7Z/RAR。</p>
        </div>
      </template>
      <template v-else-if="!remote && uploadMode === 'container'">
        <div>
          <MaterialDropArea :disabled="working || reading" label="拖入 ZIP / Excel / Word / PDF 容器，或点击选择"
            picker-label="选择容器文件"
            hint="ZIP 按公司目录分组；XLSX/XLSM、DOCX 提取内嵌附件和图片；PDF 提取 EmbeddedFiles 或按页拆分。上传后先预览，确认后才创建档案。"
            @pick="containerPicker?.click()" @selected="useContainerSelection" @error="dropError = $event" @reading="reading = $event">
            <input ref="containerPicker" type="file" name="batch-container" :accept="containerAccept" hidden
              :disabled="working || reading" @change="chooseContainer" />
          </MaterialDropArea>
          <p v-if="containerFile" class="subtle">容器文件：{{ containerFile.name }} · {{ sizeLabel(containerFile.size) }}<template v-if="container"> · {{ containerStatusLabel(container.status) }} · 已接收 {{ sizeLabel(container.uploaded_bytes) }}</template></p>
          <p v-else class="subtle">外层文件只做安全解析和预览；识别、归属、地址证据、人工复核与材料包导出继续复用现有链路。</p>
          <div v-if="demo" class="bond-batch-demo-actions">
            <el-button link type="primary" :disabled="working || reading" @click="selectContainer(syntheticContainerFile())">使用合成容器文件</el-button>
          </div>
        </div>
        <div v-if="isPdfContainer && !containerPreview" class="bond-upload-fields" style="max-width: 460px;">
          <label>PDF 处理方式
            <select v-model="pdfMode" name="pdf_mode" :disabled="working || Boolean(container) || Boolean(mixed)">
              <option value="auto">自动：优先内嵌附件，否则按页拆分</option>
              <option value="attachments">仅提取内嵌附件</option>
              <option value="pages">按页拆分每页为一份材料</option>
            </select>
          </label>
        </div>
      </template>
      <label v-if="(!remote && (uploadMode === 'folder' || uploadMode === 'collection')) || (remote && active)" class="bond-batch-original">
        <input v-model="preserveOriginal" type="checkbox" :disabled="localRecognition || working || !!remote || !!directory.length" /> 原样上传图片
      </label>
      <ul v-if="selectionWarnings.length" class="bond-selection-warnings" aria-label="目录选择提示">
        <li v-for="(warning, index) in selectionWarnings" :key="index">{{ warning }}</li>
      </ul>
    </div>

    <nav v-if="showJumpControls" class="bond-batch-jump" aria-label="批量列表跳转">
      <el-button circle :disabled="atTop" aria-label="回到批量上传标题" title="回到顶部" @click="jumpTop">↑</el-button>
      <el-button circle :disabled="atBottom" aria-label="前往上传操作区" title="去到底部" @click="jumpBottom">↓</el-button>
    </nav>

    <div v-if="excluded.length" class="archive-card case-panel">
      <h2>已排除 <small>{{ excluded.length }} 项</small></h2>
      <ul class="bond-batch-files bond-batch-exclusions">
        <li v-for="(item, index) in excluded" :key="index"><span>{{ item.path }}</span><span>{{ item.reason }}</span></li>
      </ul>
    </div>

    <template v-if="!remote && uploadMode !== 'container'">
      <section v-for="group in folders" :key="group.key" class="archive-card case-panel bond-batch-group">
        <div class="case-panel-title">
          <div><h2>{{ group.name }}</h2><span class="subtle">{{ group.files.length }} 份 · {{ sizeLabel(group.files.reduce((sum, item) => sum + item.file.size, 0)) }}</span></div>
          <el-button link :disabled="working || reading" :aria-label="'移除目录 ' + group.name" @click="removeDirectory(group.key)">移除目录</el-button>
        </div>
        <el-button v-if="compactFiles" link type="primary" :aria-expanded="expandedFiles.has(group.key)"
          @click="toggleFiles(group.key)">{{ expandedFiles.has(group.key) ? "收起文件明细" : "查看文件明细" }}</el-button>
        <ul v-if="!compactFiles || expandedFiles.has(group.key)" class="bond-batch-files">
          <li v-for="(item, index) in group.files" :key="index">
            <span>{{ item.relativePath }}</span>
            <span>{{ item.file.size ? sizeLabel(item.file.size) : "0 B · 空文件，上传后记为待补充" }}</span>
          </li>
        </ul>
      </section>
    </template>

    <template v-if="!remote && uploadMode === 'mixed' && mixedPreview">
      <section class="archive-card case-panel bond-batch-group">
        <div class="case-panel-title">
          <div><h2>混合合集解析预览</h2><span class="subtle">{{ mixedSummary }}</span></div>
          <el-tag :type="mixed?.status === 'problem' ? 'danger' : 'info'">{{ mixedStatusLabel(mixed?.status || "") }}</el-tag>
        </div>
        <ul v-if="mixedPreview.warnings.length" class="bond-selection-warnings" aria-label="混合合集预览提示">
          <li v-for="(warning, index) in mixedPreview.warnings" :key="index">{{ warning }}</li>
        </ul>
        <p v-if="mixedPreview.sheet" class="subtle">
          公司地址表：{{ mixedPreview.sheet.original_name }}<template v-if="mixedPreview.sheet.origin_path">（{{ mixedPreview.sheet.origin_path }}）</template> · {{ mixedPreview.sheet.rows }} 行；将按表格行序建档，并把行内截图随档保存。
        </p>
        <p v-else class="subtle">未识别公司地址表：将按当前公司分组顺序建档；无法归属的材料集中在「待确认公司」。</p>
        <div class="bond-batch-demo-actions">
          <input v-model="mixedNewGroupName" maxlength="255" placeholder="新增公司分组名称" :disabled="working" @keyup.enter="addMixedPreviewGroup" />
          <el-button :disabled="working || !mixedNewGroupName.trim()" @click="addMixedPreviewGroup">新增分组</el-button>
          <el-button :disabled="working || mixedPreviewDraft.length < 2" @click="mergeDuplicateMixedGroups">合并同名分组</el-button>
          <el-button :disabled="working || !mixedPreviewDirty" @click="resetMixedPreviewDraft">恢复原分组</el-button>
          <el-button type="primary" :disabled="working || !mixedPreviewDirty" @click="saveMixedPreviewGroups">
            {{ working ? "正在保存…" : mixedPreviewDirty ? "应用分组调整" : "分组已保存" }}
          </el-button>
          <span v-if="mixedPreviewDirty" class="subtle">修改需应用后再确认导入</span>
        </div>
        <p v-if="mixedGroupEditError" class="bond-batch-file-error">{{ mixedGroupEditError }}</p>
        <p class="subtle">可修改公司名称、把文件移到其他分组、合并同名公司或新增分组；同名分组合并后再确认导入。待确认公司也会作为独立分组保留。</p>
      </section>
      <section v-for="group in mixedPreviewDraft" :key="group.folder_key" class="archive-card case-panel bond-batch-group">
        <div class="case-panel-title">
          <div>
            <input v-model="group.folder_name" class="bond-batch-group-name" :disabled="working"
              aria-label="混合合集公司分组名称" placeholder="请输入公司名称" />
            <el-tag v-if="group.folder_name.trim() === '待确认公司'" type="warning" size="small">待确认</el-tag>
            <span class="subtle">{{ group.file_count }} 份 · {{ sizeLabel(group.total_bytes) }}</span>
          </div>
          <div class="bond-actions">
            <select value="" :disabled="working || mixedPreviewDraft.length < 2"
              aria-label="合并公司分组" @change="mergeMixedPreviewTarget(group.folder_key, $event)">
              <option value="">合并到其他分组…</option>
              <option v-for="target in mixedPreviewDraft" :key="target.folder_key" :value="target.folder_key"
                :disabled="target.folder_key === group.folder_key">{{ target.folder_name || target.folder_key }}</option>
            </select>
          </div>
        </div>
        <el-button v-if="compactFiles" link type="primary" :aria-expanded="expandedFiles.has(group.folder_key)"
          @click="toggleFiles(group.folder_key)">{{ expandedFiles.has(group.folder_key) ? "收起文件明细" : "查看文件明细" }}</el-button>
        <ul v-if="!compactFiles || expandedFiles.has(group.folder_key)" class="bond-batch-files">
          <li v-for="file in group.files" :key="file.token">
            <div>
              <strong>{{ file.relative_path }}</strong>
              <p v-if="file.origin_path && file.origin_path !== file.relative_path" class="subtle">来源：{{ file.origin_path }}</p>
            </div>
            <span class="bond-batch-file-target">
              <select :value="group.folder_key" :disabled="working || mixedPreviewDraft.length < 2"
                aria-label="移动混合合集材料" @change="moveMixedPreviewFile(group.folder_key, file.token, $event)">
                <option v-for="target in mixedPreviewDraft" :key="target.folder_key" :value="target.folder_key"
                  :disabled="target.folder_key === group.folder_key">{{ target.folder_name || target.folder_key }}</option>
              </select>
              {{ file.status === "problem" ? (file.error || "待补充") : sizeLabel(file.size) }}<template v-if="file.sheet_kind"> · {{ sheetKindLabels[file.sheet_kind] }}</template>
            </span>
          </li>
        </ul>
      </section>
      <section v-if="mixedPreview.duplicates.length" class="archive-card case-panel">
        <h2>重复内容 <small>{{ mixedPreview.duplicates.length }} 组</small></h2>
        <p class="subtle">这些材料字节相同；跨公司重复会保留归属，同公司重复在入档时按现有流程去重并留回执。</p>
        <ul class="bond-batch-files">
          <li v-for="duplicate in mixedPreview.duplicates" :key="duplicate.sha256">
            <span>{{ duplicate.paths.join(" / ") }}</span>
            <span>SHA-256 {{ duplicate.sha256.slice(0, 12) }}…</span>
          </li>
        </ul>
      </section>
    </template>

    <template v-if="!remote && uploadMode === 'container' && containerPreview">
      <section class="archive-card case-panel bond-batch-group">
        <div class="case-panel-title">
          <div><h2>容器解析预览</h2><span class="subtle">{{ containerSummary }}</span></div>
          <el-tag :type="container?.status === 'problem' ? 'danger' : 'info'">{{ containerStatusLabel(container?.status || "") }}</el-tag>
        </div>
        <ul v-if="containerPreview.warnings.length" class="bond-selection-warnings" aria-label="容器预览提示">
          <li v-for="(warning, index) in containerPreview.warnings" :key="index">{{ warning }}</li>
        </ul>
        <p v-if="containerPreview.sheet" class="subtle">公司地址表：{{ containerPreview.sheet.original_name }} · {{ containerPreview.sheet.rows }} 行；将按表格行序建档，并把行内截图随档保存。</p>
        <p v-else class="subtle">未包含公司地址表：将按公司目录顺序建档；各公司目录里的查重、地址查验、街景截图会同步归档。</p>
        <div class="bond-batch-demo-actions">
          <input v-model="newGroupName" maxlength="255" placeholder="新增公司分组名称" :disabled="working" @keyup.enter="addPreviewGroup" />
          <el-button :disabled="working || !newGroupName.trim()" @click="addPreviewGroup">新增分组</el-button>
          <el-button type="primary" :disabled="working || !previewDirty" @click="savePreviewGroups">
            {{ working ? "正在保存…" : previewDirty ? "应用分组调整" : "分组已保存" }}
          </el-button>
          <span v-if="previewDirty" class="subtle">修改需应用后再确认导入</span>
        </div>
        <p v-if="groupEditError" class="bond-batch-file-error">{{ groupEditError }}</p>
        <p class="subtle">可在下方修改公司分组名称、把文件移到其他分组，或新增公司分组；应用调整后再确认导入。</p>
      </section>
      <section v-for="group in previewDraft" :key="group.folder_key" class="archive-card case-panel bond-batch-group">
        <div class="case-panel-title">
          <div>
            <input v-model="group.folder_name" class="bond-batch-group-name" :disabled="working"
              aria-label="公司分组名称" placeholder="请输入公司名称" />
            <span class="subtle">{{ group.file_count }} 份 · {{ sizeLabel(group.total_bytes) }}</span>
          </div>
        </div>
        <el-button v-if="compactFiles" link type="primary" :aria-expanded="expandedFiles.has(group.folder_key)"
          @click="toggleFiles(group.folder_key)">{{ expandedFiles.has(group.folder_key) ? "收起文件明细" : "查看文件明细" }}</el-button>
        <ul v-if="!compactFiles || expandedFiles.has(group.folder_key)" class="bond-batch-files">
          <li v-for="file in group.files" :key="file.token">
            <span>{{ file.relative_path }}</span>
            <span class="bond-batch-file-target">
              <select :value="group.folder_key" :disabled="working || previewDraft.length < 2"
                aria-label="移动到公司分组" @change="movePreviewFile(group.folder_key, file.token, $event)">
                <option v-for="target in previewDraft" :key="target.folder_key" :value="target.folder_key"
                  :disabled="target.folder_key === group.folder_key">{{ target.folder_name || target.folder_key }}</option>
              </select>
              {{ file.status === "problem" ? (file.error || "待补充") : sizeLabel(file.size) }}<template v-if="file.sheet_kind"> · {{ sheetKindLabels[file.sheet_kind] }}</template>
            </span>
          </li>
        </ul>
      </section>
      <section v-if="containerPreview.duplicates.length" class="archive-card case-panel">
        <h2>重复内容 <small>{{ containerPreview.duplicates.length }} 组</small></h2>
        <p class="subtle">这些成员字节相同；导入后仍按原公司归属，同档重复由现有入档流程去重并留回执。</p>
        <ul class="bond-batch-files">
          <li v-for="duplicate in containerPreview.duplicates" :key="duplicate.sha256">
            <span>{{ duplicate.paths.join(" / ") }}</span>
            <span>SHA-256 {{ duplicate.sha256.slice(0, 12) }}…</span>
          </li>
        </ul>
      </section>
    </template>

    <section v-for="group in remote?.cases" :key="group.token" class="archive-card case-panel bond-batch-group">
      <div class="case-panel-title">
        <div><h2>{{ group.folder_name }}</h2><span class="subtle">{{ group.file_count }} 份 · {{ sizeLabel(group.total_bytes) }}<template v-if="group.case_no"> · 挂载 {{ group.mounted_count ?? 0 }} 份<template v-if="group.dedupe_count"> · 同档重复 {{ group.dedupe_count }} 份</template></template><template v-else-if="group.received_count != null && group.received_count !== group.file_count"> · 已接收 {{ group.received_count }} 份</template></span></div>
        <div class="bond-actions">
          <el-tag :type="group.case_no && group.status === 'queued' ? 'success' : caseErrors[group.token] ? 'danger' : 'info'">
            {{ caseErrors[group.token] ? "待处理" : activeCase === group.token && group.status !== "queued" ? "正在处理" : caseLabels[group.status] || group.status }}
          </el-tag>
          <el-tag v-if="group.recognition_status" :type="group.recognition_status === 'failed' ? 'danger' : 'info'">
            {{ recognitionLabels[group.recognition_status] || group.recognition_status }}
          </el-tag>
          <el-tag v-if="group.core_total" :type="group.core_present === group.core_total ? 'success' : 'warning'" effect="plain">
            核心字段 {{ group.core_present }} / {{ group.core_total }}
          </el-tag>
          <el-button v-if="group.recognition_status === 'failed' && group.recognition_job_id" :disabled="working"
            link type="primary" @click="refreshRecognition(group.recognition_job_id)">重试识别</el-button>
          <router-link v-if="group.case_no && group.status === 'queued'" class="archive-detail-link batch-case-link" :to="caseDetailPath(group.case_no)">
            打开档案 {{ group.case_no }}
          </router-link>
        </div>
      </div>
      <p v-if="caseErrors[group.token]" class="bond-batch-file-error">{{ caseErrors[group.token] }}</p>
      <p v-if="group.recognition_status === 'failed'" class="bond-batch-file-error">
        {{ describeRecognitionFailure(group.recognition_message) }}
      </p>
      <ul v-if="caseIssues[group.token]?.length" class="bond-batch-case-issues" aria-label="建档资料问题">
        <li v-for="(issue, index) in caseIssues[group.token]" :key="index">{{ issue.name }} · {{ issue.reason }}</li>
      </ul>
      <el-progress :percentage="group.status === 'queued' ? 100 : percent(group.files?.reduce((sum, file) => sum + file.uploaded_bytes, 0) ?? group.uploaded_bytes, group.total_bytes)" />
      <el-button v-if="compactFiles && group.files?.length" link type="primary"
        :aria-expanded="expandedFiles.has(group.token)" @click="toggleFiles(group.token)">
        {{ expandedFiles.has(group.token) ? "收起文件明细" : "查看文件明细" }}
      </el-button>
      <ul v-if="group.files?.length && (!compactFiles || expandedFiles.has(group.token))" class="bond-batch-files">
        <li v-for="file in group.files" :key="file.token">
          <div>
            <strong>{{ file.relative_path }}</strong>
            <p class="subtle">{{ sizeLabel(file.size) }} · {{ file.token === activeFile ? "正在处理" : fileLabels[file.status] || file.status }}</p>
            <p v-if="fileErrors[file.token] || file.error" class="bond-batch-file-error">{{ fileErrors[file.token] || file.error }}</p>
          </div>
          <div class="bond-batch-file-progress">
            <el-progress v-if="file.size" :percentage="percent(file.uploaded_bytes, file.size)" />
            <el-button v-if="active && validated && !working && group.status !== 'queued' && !fileIsReady(file)"
              link type="warning" @click="updateBatch('skip', file)">跳过此文件</el-button>
          </div>
        </li>
      </ul>
    </section>

    <div ref="operationRef" class="bond-batch-operation">
      <div v-if="busyText" class="bond-batch-busy" role="status">{{ busyText }}</div>
      <div v-if="processingFiles && processing" class="bond-batch-work-progress" aria-label="准备和摘要进度">
        <span>{{ processing.name }} · {{ processing.doneFiles }} / {{ processing.totalFiles }} 份 · {{ sizeLabel(processing.doneBytes) }} / {{ sizeLabel(processing.totalBytes) }}</span>
        <el-progress :percentage="percent(processing.doneBytes, processing.totalBytes)" />
      </div>
      <div v-if="!remote && uploadMode === 'container' && container" class="bond-batch-work-progress" aria-label="容器上传进度">
        <span>{{ containerStatusLabel(container.status) }} · 已接收 {{ sizeLabel(container.uploaded_bytes) }} / {{ sizeLabel(container.size) }}</span>
        <el-progress :percentage="percent(container.uploaded_bytes, container.size)" />
      </div>
      <div v-if="!remote && uploadMode === 'mixed' && mixed" class="bond-batch-work-progress" aria-label="混合合集上传进度">
        <span>{{ mixedStatusLabel(mixed.status) }} · {{ mixed.uploaded_files }} / {{ mixed.total_files }} 个文件 · 已接收 {{ sizeLabel(mixed.uploaded_bytes) }} / {{ sizeLabel(mixed.total_bytes) }}</span>
        <el-progress :percentage="percent(mixed.uploaded_bytes, mixed.total_bytes)" />
      </div>
      <div v-else-if="!remote && uploadMode === 'mixed' && mixedFileEntries.length" class="bond-batch-summary">
        已选择 {{ mixedFileEntries.length }} 个本地文件 · {{ sizeLabel(mixedFileEntries.reduce((sum, item) => sum + item.file.size, 0)) }}
      </div>
      <p v-if="error" class="bond-batch-error-summary" role="alert">{{ error }}</p>
      <a v-if="error.includes('新标签页')" href="/login" target="_blank" rel="noopener">打开登录页</a>
      <el-alert v-if="notice" :title="notice" type="info" :closable="false" show-icon />
      <el-alert v-if="storageNotice" :title="storageNotice" type="warning" :closable="false" show-icon />
      <div v-if="extraFolders.length" class="bond-batch-file-error">
        <p>所选目录多出 {{ extraFolders.length }} 个档案目录。{{ extraFolders.slice(0, 4).join("、") }}</p>
        <el-button :disabled="working" @click="confirmOriginalFolders">确认仅续传原批次目录</el-button>
      </div>
      <div v-if="!remote && uploadMode !== 'container' && selected.files" class="bond-batch-summary">
        拟创建 {{ folders.length }} 个档案 · {{ selected.files }} 份材料 · {{ sizeLabel(selected.bytes) }}
        <span>已选 {{ folders.length }} / {{ maxBatchCases }}</span>
      </div>
      <div v-if="remote" class="bond-batch-summary" aria-label="批次进度">
        <strong>{{ batchLabels[remote.status] || remote.status }}</strong>
        <span v-if="remote.source === 'container'">容器文件：{{ remote.source_name || "已导入" }} · </span>
        <span v-else-if="remote.source === 'collection'">文件夹合集：{{ remote.source_name || "已导入" }} · </span>
        <span v-else-if="remote.source === 'mixed'">混合合集：{{ remote.source_name || "已导入" }} · </span>
        <span>已创建 {{ created }} / {{ remote.total_cases }} 个档案 · 已接收 {{ sizeLabel(received) }} / {{ sizeLabel(remote.total_bytes) }}</span>
      </div>
      <div v-if="remote?.accounting" class="bond-batch-summary" aria-label="批次对账">
        <span>清单 {{ remote.accounting.manifest_files }} 份 · 实际接收 {{ remote.accounting.received_files }} 份 · 同档重复去重 {{ remote.accounting.deduped_files }} 份 · 实际挂载 {{ remote.accounting.mounted_files }} 份</span>
        <span>已建档 {{ remote.accounting.built_cases }} / {{ remote.accounting.cases }} · 识别完成 {{ remote.accounting.recognized_cases }} · 待复核 {{ remote.accounting.needs_review }}<template v-if="remote.accounting.recognition_failed"> · 识别失败 {{ remote.accounting.recognition_failed }}</template><template v-if="remote.accounting.recognition_pending"> · 识别排队 {{ remote.accounting.recognition_pending }}</template></span>
        <span>核心字段已填 {{ remote.accounting.core_present }} / {{ remote.accounting.core_total }} · 信息不完整 {{ remote.accounting.incomplete_cases }}</span>
        <span>来源不足 {{ remote.accounting.source_insufficient_cases }} · 低置信 {{ remote.accounting.low_confidence_fields }} · 主体冲突 {{ remote.accounting.subject_conflicts }} · 值冲突 {{ remote.accounting.value_conflicts }}</span>
        <span v-if="remote.accounting.agent_calls">视觉补读 {{ remote.accounting.agent_calls }} 次 · 成功 {{ remote.accounting.agent_success }} · 超时 {{ remote.accounting.agent_timeout }} · {{ remote.accounting.agent_ms }} ms</span>
        <div v-if="Object.keys(remote.accounting.quality_reasons || {}).length" class="quality-reasons">
          <el-tag v-for="(count, reason) in remote.accounting.quality_reasons" :key="reason" size="small" type="warning" effect="plain">{{ reason }} {{ count }}</el-tag>
        </div>
      </div>
      <div class="bond-actions">
        <router-link v-if="remote?.archive_batch_id && remote.accounting?.built_cases" class="el-button"
                     :to="{ name: 'batch-archives', params: { batchId: String(remote.archive_batch_id) } }">
          查看本批次档案
        </router-link>
        <p v-if="!remote && uploadMode === 'folder' && directory.length && (!sheetReady || !caseType)" class="subtle" role="note" style="margin-right: auto;">
          {{ !caseType
            ? "还差一步：请先在上方「公司类型」下拉框选择类型，才能创建批次。"
            : "还差一份材料：请在上方「公司地址表」窗口选择地址表文件（xlsx 或 xlsm 任选其一），材料目录与地址表都传齐后才能创建批次。" }}
        </p>
        <p v-if="!remote && uploadMode === 'collection' && !caseType" class="subtle" role="note" style="margin-right: auto;">
          还差一步：请先在上方「公司类型」下拉框选择类型，再选择或确认文件夹合集。
        </p>
        <p v-if="!remote && uploadMode === 'collection' && caseType && !directory.length" class="subtle" role="note" style="margin-right: auto;">
          请选择直接包含公司子目录的上级文件夹，例如 11.4。
        </p>
        <p v-if="!remote && uploadMode === 'container' && !caseType" class="subtle" role="note" style="margin-right: auto;">
          还差一步：请先在上方「公司类型」下拉框选择类型，再上传或确认容器文件。
        </p>
        <p v-if="!remote && uploadMode === 'mixed' && !caseType" class="subtle" role="note" style="margin-right: auto;">
          还差一步：请先在上方「公司类型」下拉框选择类型，再选择混合合集。
        </p>
        <p v-if="!remote && uploadMode === 'mixed' && caseType && !mixedFileEntries.length && !mixed" class="subtle" role="note" style="margin-right: auto;">
          请选择包含文件夹、Excel、压缩包的总文件夹，或选择混合文件。
        </p>
        <el-button v-if="!remote && uploadMode === 'container' && (containerFile || container)" :disabled="working || reading" @click="discardContainer">清空容器</el-button>
        <el-button v-if="!remote && uploadMode === 'mixed' && (mixedFileEntries.length || mixed)" :disabled="working || reading" @click="discardMixed">清空混合合集</el-button>
        <el-button v-if="!remote && uploadMode !== 'container' && uploadMode !== 'mixed' && directory.length" :disabled="working || reading" @click="reset">清空选择</el-button>
        <el-button v-if="processingFiles" @click="cancelPreparation">取消准备或校验</el-button>
        <el-button v-if="phase === 'uploading'" @click="pause">暂停上传</el-button>
        <el-button v-if="active && !working" type="danger" plain @click="cancelConfirm = true">取消批次</el-button>
        <el-button v-if="(demo || acceptance) && !remote && uploadMode === 'folder' && selected.files" :disabled="!ready || reading" @click="run(true)">上传一个分片后暂停</el-button>
        <el-button v-if="remote && active" type="primary" :disabled="!ready || reading" @click="run()">
          {{ remote.source === "container" || remote.source === "mixed" ? "继续建档并识别" : "继续断点上传" }}
        </el-button>
        <el-button v-if="!remote && (uploadMode === 'folder' || uploadMode === 'collection')" type="primary" :disabled="!ready || reading" @click="run()">
          {{ uploadMode === "collection" ? "创建合集批次并上传" : "创建批次并上传" }}
        </el-button>
        <el-button v-if="!remote && uploadMode === 'mixed' && !mixedPreview" type="primary" :disabled="!ready || reading" @click="runMixed()">
          {{ mixed?.status === "problem" ? "重新解析混合合集" : "上传并解析混合合集" }}
        </el-button>
        <el-button v-if="!remote && uploadMode === 'mixed' && mixedPreview" type="primary" :disabled="working || reading || mixedPreviewDirty || mixed?.status !== 'parsed'" @click="confirmMixed()">确认导入并开始建档</el-button>
        <el-button v-if="!remote && uploadMode === 'container' && !containerPreview" type="primary" :disabled="!ready || reading" @click="runContainer()">
          {{ container?.status === "problem" ? "重新解析容器" : "上传并解析容器" }}
        </el-button>
        <el-button v-if="!remote && uploadMode === 'container' && containerPreview" type="primary" :disabled="working || reading || previewDirty" @click="confirmContainer()">确认导入并开始建档</el-button>
      </div>
    </div>

    <BatchFolderPicker v-if="parentSelection" :groups="parentSelection.groups" :added="folders"
      @close="closeParent" @confirm="addCheckedFolders" />

    <el-dialog v-model="cancelConfirm" title="取消这个批次？" width="min(440px, 92vw)">
      <p>未完成的服务器分片将被清理，此批次无法续传。</p>
      <p><strong>已创建的 {{ created }} 份档案会保留，仍可从档案列表查看。</strong></p>
      <template #footer>
        <el-button @click="cancelConfirm = false">返回批次</el-button>
        <el-button type="danger" @click="cancelBatch">确认取消批次</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="deleteConfirm" title="删除这条批次记录？" width="min(440px, 92vw)">
      <p>批次的上传记录与未完成分片将从服务器删除，之后无法再从「上传批次记录」中选中它。</p>
      <p><strong>已创建的档案不受影响，仍保留在档案列表。</strong></p>
      <template #footer>
        <el-button @click="deleteConfirm = false">返回</el-button>
        <el-button type="danger" @click="removeBatch">确认删除</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="bulkDeleteOpen" title="批量删除批次记录" width="min(560px, 94vw)">
      <p class="subtle">勾选要删除的批次记录；已创建的档案不受影响，仍保留在档案列表。</p>
      <el-checkbox v-model="bulkAll" class="bond-batch-bulk-all">全选（{{ available.length }} 条）</el-checkbox>
      <el-checkbox-group v-model="bulkChecked" class="bond-batch-bulk-list">
        <el-checkbox v-for="batch in available" :key="batch.token" :value="batch.token" class="bond-batch-bulk-item">
          {{ formatBulkBatch(batch.token) }}
        </el-checkbox>
      </el-checkbox-group>
      <template #footer>
        <el-button @click="bulkDeleteOpen = false">返回</el-button>
        <el-button type="danger" :disabled="!bulkChecked.length" @click="confirmBulkDelete">
          删除选中的 {{ bulkChecked.length || "" }} 条批次
        </el-button>
      </template>
    </el-dialog>
  </section>
</template>
