<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch, watchEffect } from "vue";
import { onBeforeRouteLeave, useRoute } from "vue-router";
import type { TableInstance } from "element-plus";
import {
  type BatchDeleteResult, type BatchPackageCase, type BatchPackageReport,
  type CaseBatchSummary, type CaseSummary, type CaseStats, type RegistryCounts,
  emptyFilters, isAdmin, can, caseBatchTypeLabel, caseQuality, caseStatus, caseTypeLabel, formatDateTime, caseDetailPath,
  parsePackageSummary, readArchiveList, saveArchiveList
} from "./contract";
import {
  archiveListScope, archiveListScrollTarget, clearArchiveListPosition,
  readArchiveListPosition, saveArchiveListPosition, type ArchiveListPositionSnapshot
} from "./archive-list-position";
import {
  DRAG_THRESHOLD_PX, autoScrollSpeed, isBlockedDragRegion, isInteractiveDragTarget, mergeDraggedSelection,
  rowsInSelectionRect, scrollAnchoredSelectionRects, type DragRowBand, type SelectionRect
} from "./table-drag-selection";
import { api, session } from "./session";
import { localRecognition } from "./recognition-mode";

const route = useRoute();
const listScope = computed(() => archiveListScope(route.name));
const scopedBatchId = computed(() => route.name === "batch-archives" && typeof route.params.batchId === "string"
  ? route.params.batchId : "");
const batchInfo = ref<CaseBatchSummary | null>(null);
const batchChoices = ref<CaseBatchSummary[]>([]);
const batchUngrouped = ref(0);
const batchChoicesLoading = ref(false);
const inBatchView = computed(() => Boolean(scopedBatchId.value));
const effectiveBatchId = computed(() => scopedBatchId.value || applied.value.batchId || "");
const returnBatchPath = computed(() => scopedBatchId.value !== "ungrouped" && batchInfo.value?.day
  ? { name: "batch-day", params: { day: batchInfo.value.day } }
  : { name: "case-batches" });
const pendingPosition = ref<ArchiveListPositionSnapshot | null>(
  readArchiveListPosition(session.state.user, listScope.value)
);
const admin = computed(() => isAdmin(session.state.user));
const canCreate = computed(() => can(session.state.user, "case.create"));
const canPackage = computed(() => can(session.state.user, "case.package"));
const canDelete = computed(() => can(session.state.user, "case.delete"));
const restored = readArchiveList(session.state.user);
const form = ref({ ...emptyFilters(), ...restored?.form });
const applied = ref(restored?.applied ?? emptyFilters());
const extendedFilters = localRecognition || import.meta.env.VITE_BOND_DEMO === "1";
const inTrash = computed(() => applied.value.deleted === true);
const cases = ref<CaseSummary[]>([]);
const stats = ref<CaseStats | null>(null);
const registry = ref<RegistryCounts>({});
const page = ref(restored?.page ?? 1);
const pageSize = ref(restored?.pageSize ?? 20);
const total = ref(0);
const loading = ref(false);
const error = ref("");
const ownerInput = ref<{ focus(): void }>();
const selected = ref<CaseSummary[]>([]);
const caseTable = ref<TableInstance | null>(null);
const dragBox = ref<SelectionRect | null>(null);
const selectedKeys = computed(() => new Set(selected.value.map(row => row.case_no)));
const exporting = ref(false);
const deleting = ref(false);
const restoring = ref("");
const packageReport = ref<BatchPackageReport | null>(null);
const packageReportOpen = ref(false);
const deleteOpen = ref(false);
const deleteResult = ref<BatchDeleteResult | null>(null);
const deleteResultOpen = ref(false);
const progressOpen = ref(false);
const progressExporting = ref(false);
const progressRange = ref<{ start: string; end: string }>({ start: "", end: "" });
const progressBatchIds = ref<string[]>([]);
const progressError = ref("");
let active: AbortController | null = null;
let restoreFrame = 0;
let restoreStarted = false;
let mounted = true;
let batchActive: AbortController | null = null;
let batchChoicesActive: AbortController | null = null;

interface TableDragState {
  pointerId: number;
  startX: number;
  startY: number;
  startDocumentY: number;
  lastX: number;
  lastY: number;
  additive: boolean;
  active: boolean;
  initialRows: CaseSummary[];
  initialKeys: Set<string>;
  rows: DragRowBand[];
  appliedKeys: Set<string>;
  scrollFrame: number;
  lastScrollY: number;
}
let tableDrag: TableDragState | null = null;

const STATUS_META: Record<BatchPackageCase["status"], { tag: "success" | "warning" | "danger"; label: string }> = {
  exported: { tag: "success", label: "已导出" },
  skipped: { tag: "warning", label: "跳过" },
  failed: { tag: "danger", label: "失败" }
};

function downloadBlob(data: Blob, filename: string) {
  const url = URL.createObjectURL(data);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 30_000);
}

async function exportSelected() {
  if (!selected.value.length || exporting.value) return;
  exporting.value = true;
  error.value = "";
  try {
    const response = await api.casePackageBatch(selected.value.map(row => row.case_no));
    packageReport.value = parsePackageSummary(response.headers.get("X-Package-Summary"));
    const match = /filename\*=UTF-8''([^;]+)/.exec(response.headers.get("Content-Disposition") || "");
    downloadBlob(await response.blob(), match ? decodeURIComponent(match[1]) : "bond-packages.zip");
    packageReportOpen.value = true;
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "批量导出失败";
  } finally {
    exporting.value = false;
  }
}

async function exportProgress() {
  if (progressExporting.value) return;
  progressError.value = "";
  if (!progressBatchIds.value.length) {
    progressError.value = "请至少选择一个日期批次";
    return;
  }
  progressExporting.value = true;
  try {
    const response = await api.progressSheet({
      start: progressRange.value.start,
      end: progressRange.value.end,
      batchIds: [...progressBatchIds.value]
    });
    const match = /filename\*=UTF-8''([^;]+)/.exec(response.headers.get("Content-Disposition") || "");
    downloadBlob(await response.blob(), match ? decodeURIComponent(match[1]) : "progress.xlsx");
    progressOpen.value = false;
  } catch (failure) {
    progressError.value = failure instanceof Error ? failure.message : "进度表导出失败";
  } finally {
    progressExporting.value = false;
  }
}

function openProgressExport() {
  progressRange.value = { start: "", end: "" };
  progressBatchIds.value = effectiveBatchId.value ? [effectiveBatchId.value] : [];
  progressError.value = "";
  progressOpen.value = true;
  if (!batchChoices.value.length) void loadBatchChoices();
}

async function confirmDelete() {
  if (!selected.value.length || deleting.value) return;
  deleting.value = true;
  try {
    deleteResult.value = await api.deleteCases(selected.value.map(row => row.case_no));
    deleteOpen.value = false;
    selected.value = [];
    deleteResultOpen.value = true;
    await load();
  } catch (failure) {
    deleteOpen.value = false;
    error.value = failure instanceof Error ? failure.message : "批量删除失败";
  } finally {
    deleting.value = false;
  }
}

async function restore(row: CaseSummary) {
  if (restoring.value) return;
  restoring.value = row.case_no;
  error.value = "";
  try {
    await api.restoreCase(row.case_no);
    selected.value = [];
    await load();
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "恢复失败";
  } finally {
    restoring.value = "";
  }
}

const totals = computed(() => [
  { key: "total", label: "档案总数" },
  { key: "archived", label: "已入档" },
  { key: "review", label: "待复核" },
  { key: "field_count", label: "识别字段" }
] as const);
const hasFilters = computed(() => Object.values(applied.value).some(Boolean));
const emptyText = computed(() => hasFilters.value ? "没有符合筛选条件的档案"
  : (admin.value ? "暂无档案" : "你还没有创建档案"));
const pageTitle = computed(() => scopedBatchId.value === "ungrouped" ? "历史未分组档案"
  : scopedBatchId.value ? (batchInfo.value?.name || "子档案") : (admin.value ? "全部档案" : "我的档案"));
const pageDescription = computed(() => {
  if (scopedBatchId.value === "ungrouped") return "升级前未记录上传批次的档案，可继续查看、核验和导出。";
  if (scopedBatchId.value) {
    const type = batchInfo.value?.case_type ? `「${caseBatchTypeLabel(batchInfo.value.case_type)}」` : "该";
    return `当前只显示${type}子档案内的公司档案，搜索、统计和导出均限定在本次上传批次。`;
  }
  return admin.value ? "查看所有用户的档案" : "查看你有权访问的档案";
});

function batchChoiceLabel(batch: CaseBatchSummary) {
  return `${batch.day} · ${caseBatchTypeLabel(batch.case_type)} · ${batch.name}（${batch.total_cases} 档）`;
}

function detailLink(caseNo: string, append = false) {
  const path = caseDetailPath(caseNo, route.name === "owners", scopedBatchId.value);
  return append ? path + (path.includes("?") ? "&" : "?") + "append=1" : path;
}

function completeness(row: CaseSummary) {
  return row.required_total ? Math.min(100, Math.round(100 * (row.required_present || 0) / row.required_total)) : 0;
}
function addressStatus(row: CaseSummary) {
  switch (row.address_check?.conclusion) {
    case "independent": return "success";
    case "residential": return "warning";
    case "shared": case "invalid": case "failed": return "danger";
    default: return "info";
  }
}

function findCaseAnchor(caseNo: string) {
  return Array.from(document.querySelectorAll<HTMLElement>("[data-case-no]"))
    .find(element => element.dataset.caseNo === caseNo);
}

function restorePositionAfterRender() {
  const position = pendingPosition.value;
  if (!position || restoreStarted) return;
  restoreStarted = true;
  void nextTick(() => {
    if (!mounted) return;
    restoreFrame = requestAnimationFrame(() => {
      restoreFrame = 0;
      if (!mounted) return;
      const anchor = findCaseAnchor(position.caseNo);
      const anchorDocumentTop = anchor ? window.scrollY + anchor.getBoundingClientRect().top : null;
      window.scrollTo(0, archiveListScrollTarget(anchorDocumentTop, position));
      clearArchiveListPosition(session.state.user, position.scope);
      pendingPosition.value = null;
    });
  });
}

async function load(background = false) {
  active?.abort();
  const request = new AbortController();
  active = request;
  const epoch = session.state.epoch;
  let loaded = false;
  const stillCurrent = () => active === request && !request.signal.aborted && epoch === session.state.epoch;
  if (!background) {
    loading.value = true;
    error.value = "";
  }
  try {
    const result = await api.listCases({ ...applied.value, batchId: effectiveBatchId.value },
      page.value, pageSize.value, admin.value, request.signal);
    if (!stillCurrent()) return;
    const lastPage = Math.max(1, Math.ceil(result.total / pageSize.value));
    if (page.value > lastPage) {
      page.value = lastPage;
      return;
    }
    cases.value = result.items;
    total.value = result.total;
    stats.value = result.stats;
    registry.value = {};
    loaded = true;
    // The existing list obtains registry counts from a separate read-only endpoint.
    void api.registryCounts(request.signal).then(({ counts }) => {
      if (stillCurrent()) registry.value = counts || {};
    }).catch(() => {});
  } catch (failure) {
    if (!stillCurrent() || background) return;
    cases.value = [];
    total.value = 0;
    stats.value = null;
    registry.value = {};
    error.value = failure instanceof Error ? failure.message : "无法读取档案列表";
  } finally {
    if (active === request) {
      loading.value = false;
      if (loaded) restorePositionAfterRender();
    }
  }
}

async function loadBatchChoices() {
  batchChoicesActive?.abort();
  const request = new AbortController();
  batchChoicesActive = request;
  batchChoicesLoading.value = true;
  try {
    const result = await api.listCaseBatches(undefined, request.signal);
    if (request.signal.aborted) return;
    batchChoices.value = result.items;
    batchUngrouped.value = result.ungrouped.total_cases;
  } catch {
    if (!request.signal.aborted) {
      batchChoices.value = [];
      batchUngrouped.value = 0;
    }
  } finally {
    if (batchChoicesActive === request) batchChoicesLoading.value = false;
  }
}

function search() {
  applied.value = { ...form.value };
  if (page.value !== 1) page.value = 1;
  else void load();
}
function reset() {
  form.value = emptyFilters();
  search();
}
function toggleErrors() {
  applied.value = { ...applied.value, hasErrors: form.value.hasErrors };
  if (page.value === 1) void load();
  else page.value = 1;
}
function applyBatchFilter(value: string) {
  form.value.batchId = value;
  applied.value = { ...applied.value, batchId: value };
  selected.value = [];
  if (page.value === 1) void load();
  else page.value = 1;
}
function resize(size: number) {
  pageSize.value = size;
  page.value = 1;
}

function tableRowClassName({ row }: { row: CaseSummary }) {
  return selectedKeys.value.has(row.case_no) ? "batch-row-selected" : "";
}

function tableBodyRows() {
  const root = caseTable.value?.$el as HTMLElement | undefined;
  const wrapper = root?.querySelector<HTMLElement>(".el-table__body-wrapper");
  return wrapper ? Array.from(wrapper.querySelectorAll<HTMLElement>("tbody > tr.el-table__row")) : [];
}

function captureDragRows(): DragRowBand[] {
  const elements = tableBodyRows();
  if (elements.length !== cases.value.length) return [];
  const scrollY = window.scrollY;
  return elements.map((element, index) => {
    const rect = element.getBoundingClientRect();
    return {
      key: cases.value[index]?.case_no ?? "",
      documentTop: rect.top + scrollY,
      documentBottom: rect.bottom + scrollY
    };
  });
}

function restoreInitialSelection(state: TableDragState) {
  const table = caseTable.value;
  if (!table) return;
  table.clearSelection();
  for (const row of state.initialRows) table.toggleRowSelection(row, true);
}

function applyDraggedSelection(state: TableDragState) {
  const table = caseTable.value;
  if (!table) return;
  const scrollY = window.scrollY;
  const rects = scrollAnchoredSelectionRects(
    state.startX, state.startDocumentY, state.lastX, state.lastY, scrollY);
  dragBox.value = rects.visual;
  const hits = rowsInSelectionRect(state.rows, rects.document, 0);
  const desired = mergeDraggedSelection(state.initialKeys, hits, state.additive);
  for (const row of cases.value) {
    const want = desired.has(row.case_no);
    const had = state.appliedKeys.has(row.case_no);
    if (want === had) continue;
    table.toggleRowSelection(row, want);
    if (want) state.appliedKeys.add(row.case_no);
    else state.appliedKeys.delete(row.case_no);
  }
  state.lastScrollY = window.scrollY;
}

function startAutoScroll(state: TableDragState) {
  const step = () => {
    if (tableDrag !== state || !state.active) return;
    const speed = autoScrollSpeed(state.lastY);
    if (speed) window.scrollBy(0, speed);
    if (window.scrollY !== state.lastScrollY) applyDraggedSelection(state);
    state.scrollFrame = requestAnimationFrame(step);
  };
  state.scrollFrame = requestAnimationFrame(step);
}

function endDragTracking(restore: boolean) {
  const state = tableDrag;
  if (!state) return;
  cancelAnimationFrame(state.scrollFrame);
  window.removeEventListener("pointermove", onDragPointerMove);
  window.removeEventListener("pointerup", onDragPointerUp);
  window.removeEventListener("pointercancel", onDragPointerCancel);
  window.removeEventListener("keydown", onDragKeydown);
  window.removeEventListener("blur", onDragWindowBlur);
  document.body.classList.remove("batch-dragging");
  dragBox.value = null;
  tableDrag = null;
  if (restore) restoreInitialSelection(state);
}

function suppressFollowingClick() {
  const block = (event: MouseEvent) => {
    event.preventDefault();
    event.stopImmediatePropagation();
    window.removeEventListener("click", block, true);
  };
  window.addEventListener("click", block, true);
  window.setTimeout(() => window.removeEventListener("click", block, true), 0);
}

function onTablePointerDown(event: PointerEvent) {
  if (event.button !== 0 || inTrash.value || !cases.value.length || !caseTable.value) return;
  if (isInteractiveDragTarget(event.target)) return;
  if (isBlockedDragRegion(event.target)) return;
  const target = event.target as Element | null;
  if (!target?.closest?.(".bond-content")) return;
  const initialRows = selected.value.slice();
  tableDrag = {
    pointerId: event.pointerId,
    startX: event.clientX, startY: event.clientY,
    startDocumentY: event.clientY + window.scrollY,
    lastX: event.clientX, lastY: event.clientY,
    additive: event.ctrlKey || event.metaKey,
    active: false,
    initialRows,
    initialKeys: new Set(initialRows.map(row => row.case_no)),
    rows: [],
    appliedKeys: new Set(initialRows.map(row => row.case_no)),
    scrollFrame: 0,
    lastScrollY: window.scrollY
  };
  window.addEventListener("pointermove", onDragPointerMove, { passive: false });
  window.addEventListener("pointerup", onDragPointerUp);
  window.addEventListener("pointercancel", onDragPointerCancel);
  window.addEventListener("keydown", onDragKeydown);
  window.addEventListener("blur", onDragWindowBlur);
}

function onDragPointerMove(event: PointerEvent) {
  const state = tableDrag;
  if (!state || event.pointerId !== state.pointerId) return;
  state.lastX = event.clientX;
  state.lastY = event.clientY;
  if (!state.active) {
    if (Math.hypot(state.lastX - state.startX, state.lastY - state.startY) < DRAG_THRESHOLD_PX) return;
    state.rows = captureDragRows();
    if (!state.rows.length) {
      endDragTracking(false);
      return;
    }
    state.active = true;
    state.appliedKeys = new Set(state.additive ? state.initialKeys : []);
    if (!state.additive) caseTable.value?.clearSelection();
    document.body.classList.add("batch-dragging");
    window.getSelection()?.removeAllRanges();
    state.lastScrollY = window.scrollY;
    startAutoScroll(state);
  }
  event.preventDefault();
  applyDraggedSelection(state);
}

function onDragPointerUp(event: PointerEvent) {
  const state = tableDrag;
  if (!state || event.pointerId !== state.pointerId) return;
  const changed = state.active;
  endDragTracking(false);
  if (changed) suppressFollowingClick();
}

function onDragPointerCancel(event: PointerEvent) {
  if (tableDrag?.pointerId === event.pointerId) endDragTracking(Boolean(tableDrag.active));
}

function onDragKeydown(event: KeyboardEvent) {
  if (event.key !== "Escape" || !tableDrag) return;
  event.preventDefault();
  endDragTracking(tableDrag.active);
}

function onDragWindowBlur() {
  if (tableDrag) endDragTracking(tableDrag.active);
}

watch([page, pageSize], () => load(), { immediate: true });
onMounted(() => document.addEventListener("pointerdown", onTablePointerDown));
watch(scopedBatchId, () => {
  batchInfo.value = null;
  selected.value = [];
  if (page.value !== 1) page.value = 1;
  else void load();
}, { flush: "post" });
watch(() => route.name, () => { void loadBatchChoices(); }, { immediate: true });
watchEffect(onCleanup => {
  if (!localRecognition || !cases.value.some(row => row.materials?.state === "processing") || loading.value) return;
  const timer = window.setInterval(() => { if (!document.hidden) void load(true); }, 4000);
  onCleanup(() => window.clearInterval(timer));
});
watch([form, applied, page, pageSize], () => {
  const user = session.state.user;
  if (user) saveArchiveList(user, { form: form.value, applied: applied.value, page: page.value, pageSize: pageSize.value });
}, { deep: true });
watchEffect(() => {
  if (route.name === "owners") ownerInput.value?.focus();
}, { flush: "post" });
watch(scopedBatchId, async value => {
  batchActive?.abort();
  if (!/^\d+$/.test(value)) return;
  const request = new AbortController();
  batchActive = request;
  try {
    const result = await api.getCaseBatch(value, request.signal);
    if (!request.signal.aborted) batchInfo.value = result.batch;
  } catch {
    // 标题回退为“批次档案”；档案请求仍会按批次范围校验和返回错误。
  }
}, { immediate: true });
onBeforeRouteLeave(to => {
  if (to.name !== "case-detail" || !session.state.user) return;
  const caseNo = typeof to.params.caseNo === "string" ? to.params.caseNo : "";
  if (!caseNo) return;
  const anchor = findCaseAnchor(caseNo);
  saveArchiveListPosition(session.state.user, listScope.value, {
    caseNo,
    viewportTop: anchor ? anchor.getBoundingClientRect().top : null,
    fallbackScrollY: window.scrollY
  });
});
onBeforeUnmount(() => {
  document.removeEventListener("pointerdown", onTablePointerDown);
  endDragTracking(false);
  mounted = false;
  if (restoreFrame) cancelAnimationFrame(restoreFrame);
  batchActive?.abort();
  batchChoicesActive?.abort();
  active?.abort();
});
</script>

<template>
  <section class="archives-page" aria-labelledby="archives-heading">
    <header class="page-heading">
      <div>
        <h1 id="archives-heading">{{ pageTitle }}</h1>
        <p class="subtle">{{ pageDescription }}</p>
      </div>
      <div class="bond-actions">
        <router-link v-if="inBatchView" class="el-button" :to="returnBatchPath">返回子档案列表</router-link>
        <el-button :loading="loading" @click="load()">刷新</el-button>
        <el-button v-if="canPackage && !inTrash" @click="openProgressExport">导出进度表</el-button>
        <el-button v-if="canPackage && !inTrash" type="primary" plain :disabled="!selected.length"
                   :loading="exporting" @click="exportSelected">批量导出</el-button>
        <el-button v-if="canDelete && !inTrash" type="danger" plain :disabled="!selected.length"
                   @click="deleteOpen = true">批量删除</el-button>
        <router-link v-if="canCreate" class="el-button el-button--primary" :to="{ name: 'new-case' }">新建入档</router-link>
      </div>
    </header>
    <div class="archive-stats" aria-label="档案统计">
      <div v-for="item in totals" :key="item.key">
        <span>{{ item.label }}</span>
        <strong>{{ stats?.[item.key] ?? "—" }}</strong>
      </div>
    </div>
    <section class="archive-card" aria-label="档案清单">
      <header class="archive-card-head">
        <h2>{{ inTrash ? "回收站" : "档案清单" }}</h2>
        <div class="card-head-options">
          <el-checkbox v-if="canDelete" v-model="form.deleted" @change="search">回收站</el-checkbox>
          <el-checkbox v-model="form.hasErrors" :disabled="inTrash" @change="toggleErrors">只看有错误数据</el-checkbox>
        </div>
      </header>
      <form class="archive-filters" @submit.prevent="search">
        <label v-if="!inBatchView">日期批次
          <el-select v-model="form.batchId" :loading="batchChoicesLoading" filterable clearable
                     placeholder="全部日期批次" @change="applyBatchFilter">
            <el-option label="全部日期批次" value="" />
            <el-option v-if="batchUngrouped" label="历史未分组档案" value="ungrouped" />
            <el-option v-for="batch in batchChoices" :key="batch.id"
                       :label="batchChoiceLabel(batch)" :value="String(batch.id)" />
          </el-select>
        </label>
        <label>档案编号<el-input v-model="form.caseNo" placeholder="输入编号" clearable maxlength="60" /></label>
        <label>公司名称<el-input v-model="form.company" placeholder="输入名称" clearable maxlength="200" /></label>
        <label>法人<el-input v-model="form.person" placeholder="输入姓名" clearable maxlength="120" /></label>
        <label v-if="admin">创建用户<el-input ref="ownerInput" v-model="form.owner" placeholder="输入用户名" clearable maxlength="120" /></label>
        <label>公司类型
          <el-select v-model="form.type">
            <el-option label="全部类型" value="" />
            <el-option label="自有公司" value="own" />
            <el-option label="客户公司" value="client" />
          </el-select>
        </label>
        <label v-if="extendedFilters">注册州
          <el-input v-model="form.state" placeholder="州缩写，如 CA" maxlength="2" clearable />
        </label>
        <label v-if="extendedFilters">档案状态
          <el-select v-model="form.status">
            <el-option label="全部状态" value="" />
            <el-option label="草稿" value="draft" />
            <el-option label="已识别" value="recognized" />
            <el-option label="待复核" value="needs_review" />
            <el-option v-if="!localRecognition" label="已入档" value="archived" />
          </el-select>
        </label>
        <label v-if="extendedFilters">资料情况
          <el-select v-model="form.quality">
            <el-option label="全部质量" value="" />
            <el-option label="完整" value="complete" />
            <el-option label="信息不完整" value="incomplete" />
            <el-option label="待复核" value="review" />
            <el-option label="技术失败" value="technical_failure" />
          </el-select>
        </label>
        <label v-if="extendedFilters">资料分类
          <el-select v-model="form.completeness">
            <el-option label="全部档案" value="" />
            <el-option label="必填已齐" value="complete" />
            <el-option label="必填缺项" value="incomplete" />
            <el-option label="公司名未填写" value="missing_company" />
          </el-select>
        </label>
        <div class="filter-actions">
          <el-button type="primary" native-type="submit">搜索</el-button>
          <el-button @click="reset">重置</el-button>
        </div>
      </form>
      <div v-if="error" class="list-error">
        <el-alert :title="error" type="error" show-icon :closable="false" />
        <el-button @click="load()">重试</el-button>
      </div>
      <el-table v-else ref="caseTable" v-loading="loading" :data="cases" :empty-text="loading ? '正在读取档案' : emptyText"
                row-key="case_no" :row-class-name="tableRowClassName" @selection-change="rows => selected = rows"
                >
        <el-table-column v-if="!inTrash" type="selection" width="44" reserve-selection />
        <el-table-column prop="case_no" label="档案编号" min-width="150">
          <template #default="{ row }">
            <router-link v-if="!inTrash" class="archive-detail-link" :data-case-no="row.case_no"
                         :to="detailLink(row.case_no)">{{ row.case_no }}</router-link>
            <span v-else>{{ row.display_no || row.case_no }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="company_name" label="公司名称" min-width="186" show-overflow-tooltip>
          <template #default="{ row }">{{ row.company_name || "未识别公司名称" }}</template>
        </el-table-column>
        <el-table-column label="日期批次" min-width="190" show-overflow-tooltip>
          <template #default="{ row }">{{ row.batch_name || "历史未分组档案" }}</template>
        </el-table-column>
        <el-table-column prop="archive_date" label="档案日期" min-width="114">
          <template #default="{ row }">{{ row.archive_date || "—" }}</template>
        </el-table-column>
        <el-table-column prop="batch_seq" label="批次序号" min-width="88">
          <template #default="{ row }">{{ row.batch_seq || "—" }}</template>
        </el-table-column>
        <el-table-column v-if="admin" label="归属用户" min-width="113" show-overflow-tooltip>
          <template #default="{ row }">{{ row.owner_display_name || row.owner_username || "未分配" }}</template>
        </el-table-column>
        <el-table-column v-if="admin" label="公司类型" min-width="96">
          <template #default="{ row }">{{ caseTypeLabel(row.case_type) }}</template>
        </el-table-column>
        <el-table-column label="州" width="64">
          <template #default="{ row }">{{ row.company_state || "—" }}</template>
        </el-table-column>
        <el-table-column label="状态" width="94">
          <template #default="{ row }"><el-tag :type="(caseQuality(row.quality) || caseStatus(row.status)).type" effect="light">{{ (caseQuality(row.quality) || caseStatus(row.status)).label }}</el-tag></template>
        </el-table-column>
        <el-table-column label="邮箱状态" min-width="120" show-overflow-tooltip>
          <template #default="{ row }">
            <el-tag :type="['agent', 'field'].includes(row.mail_status) ? 'primary' : 'info'" effect="plain">
              {{ ['agent', 'field'].includes(row.mail_status) ? "客户发" : "未设置" }}
            </el-tag>
            <small v-if="row.sender_mailbox" class="cell-secondary">{{ row.sender_mailbox }}</small>
          </template>
        </el-table-column>
        <el-table-column label="地址核验" min-width="124" show-overflow-tooltip>
          <template #default="{ row }"><el-tag :type="addressStatus(row)" effect="plain">{{ row.address_check?.conclusion_label || "未核验" }}</el-tag></template>
        </el-table-column>
        <el-table-column label="必填完整度" min-width="132">
          <template #default="{ row }"><el-progress :percentage="completeness(row)" :stroke-width="5" /></template>
        </el-table-column>
        <el-table-column label="问题" min-width="96">
          <template #default="{ row }">
            <div class="quality-reasons">
              <el-tag v-for="item in (row.materials?.missing || []).slice(0, 2)" :key="'m-' + item" type="danger" effect="plain">缺 {{ item }}</el-tag>
              <el-tag v-for="item in (row.materials?.review || []).slice(0, 2)" :key="'r-' + item" type="warning" effect="plain">{{ item }}</el-tag>
              <el-tag v-if="row.error_count" type="danger" effect="plain">{{ row.error_count }} 错误</el-tag>
              <el-tag v-else-if="row.warn_count" type="warning" effect="plain">{{ row.warn_count }} 警告</el-tag>
              <span v-if="!(row.materials?.missing?.length || row.materials?.review?.length || row.error_count || row.warn_count)">无</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="文件" prop="doc_count" width="66" />
        <el-table-column v-if="extendedFilters" label="材料核对" min-width="215">
          <template #default="{ row }">
            <template v-if="row.materials?.state === 'processing'"><el-tag>识别中</el-tag></template>
            <template v-else-if="row.materials">
              <div v-if="row.materials.missing.length"><el-tag type="danger">缺 {{ row.materials.missing.join('、') }}</el-tag></div>
              <div v-for="item in row.materials.review" :key="item"><el-tag type="warning">{{ item }}</el-tag></div>
              <div v-if="row.materials.unclassified">{{ row.materials.unclassified }} 份材料类型待确认</div>
              <div v-if="row.materials.auto_archive?.state === 'ready'"><el-tag type="success" effect="plain">自动归档就绪</el-tag></div>
              <div v-else-if="row.materials.auto_archive?.state === 'blocked'"><el-tag type="danger" effect="plain">自动归档阻断</el-tag></div>
              <span v-if="row.materials.state === 'complete'">材料齐全</span>
              <router-link v-else :data-case-no="row.case_no" :to="detailLink(row.case_no, true)">补传材料</router-link>
            </template>
          </template>
        </el-table-column>
        <el-table-column label="登记" min-width="138">
          <template #default="{ row }">
            <span v-if="registry[row.case_no]">地址 {{ registry[row.case_no].address || 0 }} · 法人 {{ registry[row.case_no].officer || 0 }}</span>
            <span v-else>—</span>
          </template>
        </el-table-column>
        <el-table-column label="更新时间" min-width="160">
          <template #default="{ row }">{{ formatDateTime(row.updated_at) }}</template>
        </el-table-column>
        <el-table-column v-if="inTrash" label="操作" width="90">
          <template #default="{ row }">
            <el-button link type="primary" :loading="restoring === row.case_no" @click="restore(row)">恢复</el-button>
          </template>
        </el-table-column>
      </el-table>
      <div v-if="dragBox" class="batch-drag-box" aria-hidden="true"
           :style="{ left: dragBox.left + 'px', top: dragBox.top + 'px', width: dragBox.width + 'px', height: dragBox.height + 'px' }" />
      <footer v-if="!error && total" class="archive-pagination">
        <el-pagination
          v-model:current-page="page" :page-size="pageSize" :page-sizes="[10, 20, 50, 100, 200, 500, 1000]"
          :total="total" layout="total, sizes, prev, pager, next" :pager-count="5" background @size-change="resize"
        />
      </footer>
    </section>
    <el-dialog v-model="packageReportOpen" title="批量导出结果">
      <p v-if="packageReport">
        {{ packageReport.counts.exported }} 档已导出 · {{ packageReport.counts.skipped }} 档跳过 ·
        {{ packageReport.counts.failed }} 档失败。逐条目的原名、导出名与 SHA-256 见 ZIP 内 manifest.json。
      </p>
      <ul class="batch-report-list">
        <li v-for="item in packageReport?.cases" :key="item.case_no">
          <el-tag :type="STATUS_META[item.status].tag" effect="plain">{{ STATUS_META[item.status].label }}</el-tag>
          <span>{{ item.case_no }}</span>
          <span v-if="item.reason" class="cell-secondary">{{ item.reason }}</span>
        </li>
      </ul>
    </el-dialog>
    <el-dialog v-model="deleteOpen" title="批量删除档案" width="420">
      <p>将选中的 {{ selected.length }} 个档案移入回收站：默认所有页面不再可见，原件保留，可由有删除权限的账号在回收站恢复。</p>
      <template #footer>
        <el-button @click="deleteOpen = false">取消</el-button>
        <el-button type="danger" :loading="deleting" @click="confirmDelete">确认删除</el-button>
      </template>
    </el-dialog>
    <el-dialog v-model="deleteResultOpen" title="批量删除结果">
      <p v-if="deleteResult">
        {{ deleteResult.deleted.length }} 档已删除 · {{ deleteResult.skipped.length }} 档因有任务在处理被跳过 ·
        {{ deleteResult.denied.length }} 档不存在或无权访问。
      </p>
      <ul class="batch-report-list">
        <li v-for="no in deleteResult?.deleted" :key="'d-' + no">
          <el-tag type="success" effect="plain">已删除</el-tag><span>{{ no }}</span>
        </li>
        <li v-for="item in deleteResult?.skipped" :key="'s-' + item.case_no">
          <el-tag type="warning" effect="plain">跳过</el-tag><span>{{ item.case_no }}</span>
          <span class="cell-secondary">{{ item.reason }}</span>
        </li>
        <li v-for="no in deleteResult?.denied" :key="'x-' + no">
          <el-tag type="danger" effect="plain">未删除</el-tag><span>{{ no }}</span>
        </li>
      </ul>
    </el-dialog>
    <el-dialog v-model="progressOpen" title="导出进度表" width="520">
      <p class="subtle">先选择一个或多个日期子档案（日期批次），再按可选建档日期区间导出。同一天客户公司和自有公司分别列出，不会默认导出全部。</p>
      <form class="progress-range" @submit.prevent="exportProgress">
        <label class="progress-batches">日期批次（可多选）
          <el-select v-model="progressBatchIds" multiple filterable collapse-tags collapse-tags-tooltip
                     :loading="batchChoicesLoading" placeholder="请选择至少一个日期批次" style="width: 100%">
            <el-option v-for="batch in batchChoices" :key="batch.id"
                       :label="batchChoiceLabel(batch)" :value="String(batch.id)" />
            <el-option v-if="batchUngrouped" label="历史未分组档案" value="ungrouped" />
          </el-select>
        </label>
        <label>开始日期<el-date-picker v-model="progressRange.start" type="date" value-format="YYYY-MM-DD"
                                       placeholder="不限" clearable style="width: 100%" /></label>
        <label>结束日期<el-date-picker v-model="progressRange.end" type="date" value-format="YYYY-MM-DD"
                                       placeholder="不限" clearable style="width: 100%" /></label>
      </form>
      <el-alert v-if="progressError" :title="progressError" type="error" show-icon :closable="false" />
      <template #footer>
        <el-button @click="progressOpen = false">取消</el-button>
        <el-button type="primary" :loading="progressExporting" @click="exportProgress">导出 xlsx</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.quality-reasons { display: flex; flex-wrap: wrap; gap: 4px; }
.batch-report-list { display: flex; flex-direction: column; gap: 6px; max-height: 46vh; overflow: auto; margin: 0; padding: 0; list-style: none; }
.batch-report-list li { display: flex; align-items: center; gap: 8px; }
.card-head-options { display: flex; align-items: center; gap: 16px; }
.progress-batches { grid-column: 1 / -1; }
.batch-drag-box { position: fixed; z-index: 3000; pointer-events: none; border: 1px solid #409eff;
  border-radius: 2px; background: rgba(64, 158, 255, .14); box-shadow: inset 0 0 0 1px rgba(255, 255, 255, .45); }
:deep(.el-table__row.batch-row-selected > td.el-table__cell) { background-color: #e8f2ff !important; }
:global(body.batch-dragging) { user-select: none !important; }
:global(body.batch-dragging .el-table__row) { cursor: crosshair; }
</style>
