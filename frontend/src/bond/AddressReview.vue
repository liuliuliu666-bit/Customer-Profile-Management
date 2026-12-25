<script setup lang="ts">
/**
 * 地址核验工作台。外部 Smarty 真实性是主流程，EIN/章程双侧证据仅作文件间辅助。
 * 批量预览、明细和后台进度共用一个页面，最终人工结论引用最近外部回执。
 */
import { computed, nextTick, onBeforeUnmount, reactive, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElDropdown, ElDropdownItem, ElDropdownMenu, ElMessage, ElMessageBox } from "element-plus";
import {
  BondHttpError, type AddressEvidenceActivity, type AddressEvidenceActivityBatch,
  type AddressEvidenceBatch, type AddressControlPreview, type AddressControlReceipt,
  type AddressEvidenceControlScope, type AddressEvidenceVersion,
  type AddressEvidenceDetail, type AddressEvidenceKind, type AddressEvidencePreflight,
  type AddressReviewDetail, type AddressReviewEvidence, type AddressReviewItem, type SmartyBatch,
  type SmartyBatchPreview, caseDetailPath, documentFilePath, formatDateTime, evidenceTime, evidenceDisplayStatus, can
} from "./contract";
import { api, session } from "./session";
import VerificationWindow from "./VerificationWindow.vue";
import SmartySettingsDialog from "./SmartySettingsDialog.vue";
import AddressAutoSettings from "./AddressAutoSettings.vue";

const router = useRouter();
const route = useRoute();
const filters = reactive({ company: "", state: "", status: "unverified,review,different,invalid,not_configured,queued,running" });
const appliedFilters = ref({ ...filters });
const items = ref<AddressReviewItem[]>([]);
const selectedRows = ref<AddressReviewItem[]>([]);
const tableRef = ref<{ clearSelection: () => void; setScrollTop: (top: number) => void } | null>(null);
const counts = ref<Record<string, number>>({});
const total = ref(0);
const page = ref(1);
const pageSize = ref(100);
const pageSizes = [20, 50, 100, 200, 500, 1000];
const pageOffset = computed(() => (page.value - 1) * pageSize.value);
const selected = ref<AddressReviewDetail | null>(null);
const loading = ref(false);
const cleaning = ref(false);
const detailLoading = ref(false);
const error = ref("");
const saving = ref(false);
const form = reactive({ status: "pending" as "same" | "different" | "pending", reason: "" });
const queryField = ref<"company.principal_address" | "company.mailing_address">("company.principal_address");
const verifying = ref(false);
const verifyError = ref("");
const settingsOpen = ref(false);
const autoSettingsOpen = ref(false);
const preview = ref<SmartyBatchPreview | null>(null);
const previewOpen = ref(false);
const pendingCaseNos = ref<string[]>([]);
const batch = ref<SmartyBatch | null>(null);
const batchOpen = ref(false);
const batchBusy = ref(false);
const evidence = ref<AddressEvidenceDetail | null>(null);
const evidenceLoading = ref(false);
const evidenceError = ref("");
const evidenceHistory = ref<Set<string>>(new Set());
const evidencePreview = ref<AddressControlPreview | null>(null);
const evidencePreviewOpen = ref(false);
const evidenceBatch = ref<AddressEvidenceBatch | null>(null);
const evidenceBatchOpen = ref(false);
const evidenceBatchBusy = ref(false);
const controlReceipt = ref<AddressControlReceipt | null>(null);
const stopBusy = ref(false);
const stopOpen = ref(false);
const stopChoice = ref("");
const stopOptions = ref<{ key: string; label: string; ids: number[]; group?: string }[]>([]);
const stopTarget = computed(() => stopOptions.value.find(option => option.key === stopChoice.value));
const evidenceTop = ref<HTMLElement | null>(null);
const evidenceAutoStarting = ref(false);
const evidenceActivity = ref<AddressEvidenceActivity | null>(null);
const activityLoading = ref(false);
const showActivity = ref(false);
const controlStopMessage = ref("");
const rowPreflight = reactive<Record<string, AddressEvidencePreflight>>({});
const rowBusy = ref<Set<string>>(new Set());
const zoomDocumentId = ref<number | null>(null);
const zoomOpen = ref(false);
const challengeReceipts = reactive<Record<string, string>>({});
const challengeBusy = reactive(new Set<string>());
const challengeOpened = reactive(new Set<string>());
let active: AbortController | null = null;
let evidenceActive: AbortController | null = null;
let refreshTimer: ReturnType<typeof setTimeout> | null = null;
let batchTimer: ReturnType<typeof setTimeout> | null = null;
let batchActive: AbortController | null = null;
let evidenceTimer: ReturnType<typeof setTimeout> | null = null;
let evidenceBatchActive: AbortController | null = null;
let activityTimer: ReturnType<typeof setTimeout> | null = null;
let activityActive: AbortController | null = null;

const statusLabels: Record<string, string> = {
  same: "文件间同址", different: "文件间不同", review: "文件间待复核", unprocessed: "识别中", pending: "待补",
  unverified: "未核验",
  valid_commercial: "外部有效商业", valid_noncommercial: "外部有效非商业", invalid: "外部无效",
  queued: "排队中", running: "核验中", not_configured: "未配置 Smarty", auth_failed: "认证失败",
  rate_limited: "频率超限",
  timeout: "核验超时", invalid_json: "返回异常", quota: "额度不足", http_error: "技术失败"
};
const batchStatusLabels: Record<string, string> = {
  queued: "排队", running: "核验中", succeeded: "已完成", review: "待复核", failed: "失败",
  needs_login: "等待人工验证", needs_network: "服务器出口判定为 VPN", needs_review: "待复核",
  cancelled: "已取消", stopped: "已停止", paused: "已暂停", idle: "空闲", stale: "心跳过期",
  unavailable: "不可用", stopped_worker: "Worker 已停止",
};
const selectedEvidence = computed(() => [selected.value?.ein, selected.value?.filing].filter(Boolean) as AddressReviewEvidence[]);
const admin = computed(() => can(session.state.user, "config.smarty"));
const canCollect = computed(() => can(session.state.user, "address.collect"));
const canRetry = computed(() => can(session.state.user, "address.retry"));
const canInvalidate = computed(() => can(session.state.user, "address.invalidate"));
const canManual = computed(() => can(session.state.user, "address.manual"));
const canReview = computed(() => can(session.state.user, "address.review"));
const canTakeover = computed(() => can(session.state.user, "address.takeover"));
const canAuto = computed(() => can(session.state.user, "address.auto"));
const autoBusy = ref(false);
const autoEnabled = ref<boolean | null>(null);
const autoReceipt = ref("");
let autoRevision = 0;
const workerMaintenance = computed(() => evidenceActivity.value?.worker.maintenance ??
  evidenceActivity.value?.worker.reason?.startsWith("cutover maintenance;") ?? false);
const challengeWaits = computed(() => (evidenceActivity.value?.batches || []).flatMap(batch =>
  batch.status === "needs_login" ? batch.items.flatMap(item =>
    item.status === "queued" ? Object.values(item.stations).filter(station => station.status === "needs_login")
      .map(station => ({ ...station, case_no: item.case_no, itemId: item.id, batchId: batch.id, ownerId: batch.owner_id,
        key: `${item.id}:${station.kind}:${station.challenge_id ?? ""}` })) : []) : []));
type WaitingTask = (typeof challengeWaits.value)[number];
const viewer = ref<{ task: WaitingTask; token: string } | null>(null);
const officerWait = computed(() => challengeWaits.value.find(task =>
  task.case_no === selected.value?.item.case_no && task.kind.startsWith("opencorporates_") && task.challenge_id));
const activitySummary = computed(() => evidenceActivity.value?.summary || {
  active_batches: 0, next_case_no: null, waiting_network: 0, completed: 0, succeeded: 0,
  needs_review: 0, failed: 0, waiting_login: 0, waiting_takeover: 0, remaining: 0,
});
// 空闲时只保留详情入口，异常提示和停止操作不随详情折叠。
const showSummary = computed(() => {
  const activity = evidenceActivity.value;
  const summary = activitySummary.value;
  return autoReceipt.value || controlStopMessage.value || workerMaintenance.value ||
    activity?.worker.healthy === false || activity?.batches.length || summary.remaining ||
    summary.failed || summary.waiting_login || summary.waiting_network ||
    activity?.queue_counts.paused || activity?.queue_counts.waiting_takeover;
});
const activeBatchIds = computed(() =>
  (evidenceActivity.value?.batches || []).map(batch => "#" + batch.id).join("、") || "无");
const workerLabel = computed(() => {
  const worker = evidenceActivity.value?.worker;
  if (!worker) return "未连接";
  if (workerMaintenance.value) return "维护中";
  if (worker.healthy === false && ["stale", "unavailable", "failed"].includes(worker.status)) return "异常";
  return batchStatusLabel(worker.status) + (worker.browser_state === "idle" ? " · Chrome 已退出" : "");
});
const runningCases = computed(() => (evidenceActivity.value?.batches || []).flatMap(batch =>
  batch.items.filter(item => !workerMaintenance.value && item.status === "running").map(item => ({
    id: item.id, caseNo: item.case_no,
    stations: Object.values(item.stations).filter(station => station.status === "running")
      .map(station => station.label).join("、"),
  }))));
const controlBatches = computed(() => {
  const byGroup = new Map<string, AddressEvidenceActivityBatch[]>();
  for (const batch of evidenceActivity.value?.batches || []) {
    if (batch.origin !== "control" || !batch.launch_group) continue;
    const group = byGroup.get(batch.launch_group) || [];
    group.push(batch);
    byGroup.set(batch.launch_group, group);
  }
  return [...byGroup].map(([id, batches]) => ({ id, batches }));
});
const defaultReason = computed(() => {
  const missing = selected.value?.missing || [];
  return missing.length ? missing.join("；") : "已对照两侧原件，结论如下";
});
const evidenceAddress = computed(() => selected.value?.address_options[0]?.value || "公司完整地址缺失");
const evidenceProgress = computed(() => {
  const groups = evidence.value?.groups || [];
  const done = groups.filter(group => group.latest &&
    ["succeeded", "needs_review", "failed"].includes(group.latest.status)).length;
  return groups.length ? Math.round(done / groups.length * 100) : 0;
});
const evidencePendingLabel = computed(() => {
  const active = evidence.value?.active_status;
  if (active === "needs_login") return "等待人工验证";
  if (active === "needs_network") return "服务器网络待处理";
  if (active === "queued") return evidence.value?.active_reason ? "等待继续" : "等待采集";
  return active === "running" || evidenceAutoStarting.value ? "正在采集" : "尚未采集";
});
const evidenceOverall = computed<{ label: string; tone: "primary" | "success" | "warning" | "danger" }>(() => {
  const groups = evidence.value?.groups || [];
  if (subjectDecision.value === "blocked") return { label: "主体核验阻断", tone: "danger" };
  if (subjectDecision.value === "failed") return { label: "主体核验失败", tone: "danger" };
  if (groups.some(group => group.latest?.status === "failed")) return { label: "采集失败", tone: "danger" };
  if (groups.some(group => group.latest?.status === "needs_login")) return { label: "等待人工验证", tone: "warning" };
  if (groups.some(group => group.latest?.status === "needs_network")) return { label: "服务器网络待处理", tone: "danger" };
  if (subjectDecision.value === "needs_review" || groups.some(group => group.latest && evidenceDisplayStatus(group.latest) === "needs_review")) {
    return { label: "证据或主体待复核", tone: "warning" };
  }
  if (groups.length && groups.every(group => group.latest?.status === "succeeded" && !group.latest.invalid)) {
    return { label: "地址与主体证据完成", tone: "success" };
  }
  return { label: evidencePendingLabel.value, tone: "primary" };
});
const evidenceCapturedAt = computed(() => {
  const values = (evidence.value?.groups || []).map(group => evidenceTime(group.latest?.captured_at));
  return values.sort().at(-1) || "";
});
const subjectGroup = computed(() => evidence.value?.groups.find(group => group.kind === "subject_verification"));
const subjectMeta = computed(() => subjectGroup.value?.latest?.metadata || {});
const subjectDecision = computed(() => String(subjectMeta.value.decision || ""));
const subjectDecisionLabel = computed(() => ({
  passed: "主体一致", blocked: "主体阻断", needs_review: "主体待审", failed: "主体核验失败",
})[subjectDecision.value] || "尚未形成结论");
const subjectDecisionTone = computed(() => subjectDecision.value === "passed" ? "success" :
  subjectDecision.value === "failed" || subjectDecision.value === "blocked" ? "danger" : "warning");
const companyStatusLabel = computed(() => ({
  active: "Active", inactive: "Inactive", dissolved: "Dissolved", liquidated: "Liquidated",
  strike_off: "Strike Off", unknown: "未知",
})[String(subjectMeta.value.company_status || evidence.value?.subject_linkage.company_status || "unknown")]);
const companyDetailGroup = computed(() => evidence.value?.groups.find(group => group.kind === "opencorporates_company"));
const officerDetailGroup = computed(() => evidence.value?.groups.find(group => group.kind === "opencorporates_officer"));
// 公司资料仍参与主体裁决，只在展开核对信息时显示其操作和历史链接。
const showCompanyCheck = ref(false);
const visibleEvidenceGroups = computed(() => {
  const groups = evidence.value?.groups || [];
  const order = ["smarty_evidence", "opencorporates_officer", "street_view", "opencorporates_company"];
  return order.flatMap(kind => groups.filter(group => group.kind === kind &&
    (kind !== "opencorporates_company" || showCompanyCheck.value)));
});

// 旧版唯一命中时保存的是详情拼图，不能当作按姓名搜索的任职列表。
function showEvidenceImage(version: AddressEvidenceVersion) {
  if (version.kind === "opencorporates_company") {
    const shots = version.metadata.screenshots as { company_search?: string } | undefined;
    return version.metadata.result_count === 0 && shots?.company_search === "captured";
  }
  if (version.manual) return true;
  // 旧版把失败时的平面地图存成街景附件。保留历史文件，只预览已确认的全景。
  if (version.kind === "street_view") {
    return version.metadata.panorama === true && version.metadata.fallback !== "map";
  }
  if (version.kind === "smarty_evidence" && version.error === "Smarty 结果区边界缺失") return false;
  if (version.kind !== "opencorporates_officer") return true;
  const screenshots = version.metadata.screenshots as { officer_search?: string } | undefined;
  if (screenshots?.officer_search === "captured") return true;
  return !!version.url && /^https:\/\/opencorporates\.com\/officers\/?\?/.test(version.url)
    && version.metadata.result_boundary === true && !version.metadata.detail_url;
}
// 简图取自对应版本，原合并图仍可单独打开，手工补图和无回执的旧记录沿用原图。
const smartySummary = computed(() => {
  const row = evidence.value?.groups.find(group => group.kind === "smarty_evidence")?.latest;
  if (!row?.metadata.summary_available || !evidence.value?.case_no || !showEvidenceImage(row)) return "";
  return "/api/address-evidence/cases/" + encodeURIComponent(evidence.value.case_no) + "/versions/" + row.id + "/summary";
});
const companyDetailUrl = computed(() => String(subjectMeta.value.company_url ||
  companyDetailGroup.value?.latest?.metadata.detail_url || companyDetailGroup.value?.latest?.url || ""));
const officerDetailUrl = computed(() => String(subjectMeta.value.officer_url ||
  officerDetailGroup.value?.latest?.metadata.detail_url || officerDetailGroup.value?.latest?.url || ""));
const officersUrl = computed(() => String(subjectMeta.value.officers_url ||
  officerDetailGroup.value?.latest?.metadata.officers_url || ""));
const subjectHolderCompanies = computed(() => Array.isArray(subjectMeta.value.holder_companies)
  ? subjectMeta.value.holder_companies : []);
const subjectReasons = computed(() => Array.isArray(subjectMeta.value.reasons)
  ? subjectMeta.value.reasons.map(String) : []);

async function load() {
  active?.abort();
  active = new AbortController();
  loading.value = true;
  error.value = "";
  try {
    const data = await api.addressReviews({ ...appliedFilters.value, limit: pageSize.value, offset: pageOffset.value }, active.signal);
    items.value = data.items;
    total.value = data.total;
    counts.value = data.counts;
    if (refreshTimer) clearTimeout(refreshTimer);
    if (data.items.some(item => ["unprocessed", "queued", "running"].includes(item.status))) {
      refreshTimer = setTimeout(load, 2500);
    }
  } catch (failure) {
    if ((failure as Error).name !== "AbortError") error.value = (failure as Error).message;
  } finally {
    loading.value = false;
  }
}

async function loadEvidenceActivity() {
  if (activityTimer) clearTimeout(activityTimer);
  activityActive?.abort();
  activityActive = new AbortController();
  activityLoading.value = true;
  try {
    const caseNo = selected.value?.item.case_no;
    const previousTask = caseNo ? taskFor(caseNo) : undefined;
    const revision = autoRevision;
    evidenceActivity.value = await api.addressEvidenceActivity(
      AbortSignal.any([activityActive.signal, AbortSignal.timeout(10000)]));
    openWaitingChallenge();
    if (caseNo && selected.value?.item.case_no === caseNo && previousTask && evidence.value) {
      const currentTask = taskFor(caseNo);
      if (previousTask.batch_status !== currentTask?.batch_status ||
          ("stations" in previousTask && JSON.stringify(previousTask.stations) !==
            JSON.stringify(currentTask && "stations" in currentTask ? currentTask.stations : undefined))) {
        void loadEvidence(caseNo, false);
      }
    }
    if (revision === autoRevision && !autoBusy.value) {
      autoEnabled.value = evidenceActivity.value.auto_enabled;
    }
    const hasActive = evidenceActivity.value.batches.some(batch =>
      ["queued", "running", "paused", "needs_login", "needs_network"].includes(batch.status));
    if (hasActive) activityTimer = setTimeout(loadEvidenceActivity, 2500);
  } catch (failure) {
    if ((failure as Error).name !== "AbortError") {
      activityLoading.value = false;
      activityTimer = setTimeout(loadEvidenceActivity, 5000);
    }
  } finally {
    activityLoading.value = false;
  }
}

function taskFor(caseNo: string) {
  for (const batch of evidenceActivity.value?.batches || []) {
    const item = batch.items.find(candidate =>
      candidate.case_no === caseNo && !["cancelled"].includes(candidate.status));
    if (item) return { ...item, batch_status: batch.status, batch_id: batch.id, origin: batch.origin };
  }
  const local = evidenceBatch.value;
  const item = local?.items.find(candidate => candidate.case_no === caseNo);
  if (local && item) {
    return { ...item, batch_status: local.status, batch_id: local.id, origin: local.origin || "manual" };
  }
  return undefined;
}

function taskLabel(caseNo: string) {
  const task = taskFor(caseNo);
  if (!task) return "";
  const waitsForLogin = task.batch_status === "needs_login" && task.status === "queued" &&
    challengeWaits.value.some(wait => wait.itemId === task.id);
  const status = waitsForLogin || task.batch_status === "needs_network" || task.batch_status === "paused"
    ? task.batch_status : task.status;
  let statusText = batchStatusLabel(status);
  if (status === "queued" && task.attempts === 0) {
    statusText = workerMaintenance.value ? "采集维护中，任务已排队，尚未开始截图" : "排队未开始";
  }
  return `${caseNo} · 批次 #${task.batch_id} · 任务 #${task.id} · ${statusText}`;
}

async function showTaskProgress(caseNo: string) {
  const task = taskFor(caseNo);
  if (!task) return;
  try {
    evidenceBatch.value = await api.addressEvidenceBatch(task.batch_id);
    evidenceBatchOpen.value = true;
    void pollEvidenceBatch(task.batch_id);
  } catch (failure) {
    ElMessage.error((failure as Error).message);
  }
}

function batchOriginLabel(batch: AddressEvidenceActivityBatch) {
  return ({
    manual: "手动", control: "控制栏", auto: "自动", backfill: "全库补跑", retry: "单站重试",
  } as Record<string, string>)[batch.origin] || batch.origin;
}

function batchScopeLabel(batch: AddressEvidenceActivityBatch) {
  return ({
    selected: "当前选中", current_page: "当前页", first_five_pages: "前五页", all_filtered: "全部筛选结果",
  } as Record<string, string>)[batch.scope || ""] || "未标记";
}

async function collectThisCase(item: AddressReviewItem, event?: Event) {
  event?.stopPropagation();
  if (rowBusy.value.has(item.case_no)) return;
  rowBusy.value = new Set(rowBusy.value).add(item.case_no);
  try {
    const checked = await api.preflightAddressEvidence(item.case_no);
    rowPreflight[item.case_no] = checked;
    if (!checked.eligible) {
      ElMessage.warning(checked.message);
      if (checked.code === "active_task") await loadEvidenceActivity();
      return;
    }
    const created = await api.collectAddressEvidence(item.case_no);
    evidenceBatch.value = created;
    await loadEvidenceActivity();
    pollEvidenceBatch(created.id);
    const label = taskLabel(item.case_no);
    if (workerMaintenance.value) ElMessage.warning(label);
    else ElMessage.success(label);
  } catch (failure) {
    if (failure instanceof BondHttpError && failure.status === 403) {
      rowPreflight[item.case_no] = {
        case_no: item.case_no, eligible: false, code: "permission_denied",
        message: "当前账号没有采集权限", valid_kinds: [],
      };
    }
    ElMessage.error(failure instanceof Error ? failure.message : "单档采集启动失败");
  } finally {
    const next = new Set(rowBusy.value);
    next.delete(item.case_no);
    rowBusy.value = next;
  }
}

async function open(item: AddressReviewItem) {
  detailLoading.value = true;
  error.value = "";
  try {
    selected.value = await api.addressReview(item.case_no);
    showCompanyCheck.value = false;
    form.status = selected.value.item.manual_status || "pending";
    form.reason = selected.value.item.reason || defaultReason.value;
    queryField.value = (selected.value.address_options[0]?.field_key as typeof queryField.value)
      || "company.principal_address";
    evidence.value = null;
    await loadEvidence(item.case_no);
    await nextTick();
    scrollEvidence();
    const loadedEvidence = evidence.value as AddressEvidenceDetail | null;
    if (selected.value?.item.case_no === item.case_no && canCollect.value && loadedEvidence?.auto_start) {
      await collectEvidence(true);
    }
  } catch (failure) {
    error.value = failure instanceof BondHttpError && failure.status === 404 ? "档案不存在或无权查看" : (failure as Error).message;
  } finally {
    detailLoading.value = false;
  }
}

async function loadEvidence(caseNo = selected.value?.item.case_no, showLoading = true) {
  if (!caseNo) return;
  evidenceActive?.abort();
  evidenceActive = new AbortController();
  evidenceLoading.value = showLoading;
  evidenceError.value = "";
  try {
    evidence.value = await api.addressEvidence(caseNo, evidenceActive.signal);
  } catch (failure) {
    if ((failure as Error).name !== "AbortError") evidenceError.value = (failure as Error).message;
  } finally {
    evidenceLoading.value = false;
  }
}

async function collectEvidence(automatic = false) {
  if (!selected.value) return;
  if (automatic) evidenceAutoStarting.value = true;
  evidenceError.value = "";
  try {
    evidenceBatch.value = await api.collectAddressEvidence(selected.value.item.case_no, automatic);
    await loadEvidenceActivity();
    pollEvidenceBatch(evidenceBatch.value.id);
  } catch (failure) {
    if ((failure as BondHttpError).status === 409) {
      await loadEvidence();
    } else {
      evidenceError.value = (failure as Error).message;
    }
  } finally {
    if (automatic) evidenceAutoStarting.value = false;
  }
}

type StreetCandidate = {
  document_id: number; label: string; distance: number; heading: number; score?: number;
  number_check?: string; reason?: string; building?: boolean; blocked?: boolean; road?: boolean;
};
const expandedStreets = reactive(new Set<number>());
function streetCandidates(version: AddressEvidenceVersion) {
  const items = version.metadata.candidates;
  if (!version.metadata.street_rule || !Array.isArray(items)) return [];
  // 展示顺序与附件存储顺序分离。人工确认必须提交原版本中的下标。
  return items.flatMap((shot: StreetCandidate, index) => {
    if (!Number.isInteger(shot?.document_id)) return [];
    const rank = shot.number_check === "conflict" ? 4 :
      shot.document_id === version.document_id || index === version.metadata.selected_index ? 0 :
      shot.blocked || shot.building === false ? 3 : shot.road ? 2 : 1;
    return [{ shot, index, rank }];
  }).sort((a, b) => a.rank - b.rank || (b.shot.score ?? 0) - (a.shot.score ?? 0));
}

function candidateNames(version: AddressEvidenceVersion) {
  const values = version.metadata.candidates;
  return Array.isArray(values) ? values.filter(value => typeof value === "string") : [];
}

async function chooseStreet(version: AddressEvidenceVersion, index: number) {
  const number = selected.value?.item.case_no;
  if (!number) return;
  try {
    await ElMessageBox.confirm("请核对建筑位置和门牌。确认后该图将用于导出，自动采集将保留此图。", "设为街景主图");
    const updated = await api.chooseStreetView(number, version.id, index);
    if (selected.value?.item.case_no === number) evidence.value = updated;
    ElMessage.success("已保存人工主图");
  } catch (failure) {
    if (failure instanceof Error) ElMessage.error(failure.message);
  }
}

async function refreshStreets() {
  const numbers = selectedRows.value.map(item => item.case_no);
  if (!numbers.length || evidenceBatchBusy.value) return;
  evidenceBatchBusy.value = true;
  try {
    await ElMessageBox.confirm("仅重采选中 " + numbers.length +
      " 档中缺失、旧版或未通过的 Google 街景。跳过人工主图和采集中档案，保留 Excel 原图。", "重新采集街景");
    const batch = await api.refreshStreetViews(numbers);
    evidenceBatch.value = batch;
    evidenceBatchOpen.value = true;
    pollEvidenceBatch(batch.id);
  } catch (failure) {
    if (failure instanceof Error) ElMessage.error(failure.message);
  } finally {
    evidenceBatchBusy.value = false;
  }
}

async function retryEvidence(kind: AddressEvidenceKind) {
  if (!selected.value) return;
  try {
    evidenceBatch.value = await api.retryAddressEvidence(selected.value.item.case_no, kind);
    void loadEvidenceActivity();
    evidenceBatchOpen.value = true;
    pollEvidenceBatch(evidenceBatch.value.id);
  } catch (failure) {
    evidenceError.value = (failure as Error).message;
  }
}

async function invalidateEvidence(version: number, invalid: boolean) {
  if (!selected.value) return;
  try {
    evidence.value = await api.invalidateAddressEvidence(selected.value.item.case_no, version, invalid);
  } catch (failure) {
    evidenceError.value = (failure as Error).message;
  }
}

async function noteEvidence(version: number, current?: string | null) {
  if (!selected.value) return;
  const note = window.prompt("证据备注", current || "");
  if (note === null) return;
  try {
    evidence.value = await api.noteAddressEvidence(selected.value.item.case_no, version, note);
  } catch (failure) {
    evidenceError.value = (failure as Error).message;
  }
}

async function uploadEvidence(kind: AddressEvidenceKind, event: Event) {
  if (!selected.value) return;
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  try {
    evidence.value = await api.uploadAddressEvidence(selected.value.item.case_no, kind, file);
    ElMessage.success("人工证据已保存为新版本");
  } catch (failure) {
    evidenceError.value = (failure as Error).message;
  } finally {
    input.value = "";
  }
}

function toggleEvidenceHistory(kind: string) {
  const next = new Set(evidenceHistory.value);
  if (next.has(kind)) next.delete(kind); else next.add(kind);
  evidenceHistory.value = next;
}

async function prepareEvidenceBatch(scope: AddressEvidenceControlScope) {
  if (evidenceBatchBusy.value || loading.value) return;
  if (scope === "selected" && !selectedRows.value.length) {
    ElMessage.warning("请先勾选要采集证据的档案");
    return;
  }
  evidenceBatchBusy.value = true;
  try {
    evidencePreview.value = await api.previewAddressControl(scope, appliedFilters.value,
      selectedRows.value.map(item => item.case_no), pageOffset.value, pageSize.value);
    for (const entry of evidencePreview.value.entries) rowPreflight[entry.case_no] = entry;
    controlReceipt.value = null;
    evidencePreviewOpen.value = true;
  } catch (failure) {
    ElMessage.error((failure as Error).message);
  } finally {
    evidenceBatchBusy.value = false;
  }
}

async function createEvidenceBatch() {
  if (!evidencePreview.value?.cases || evidenceBatchBusy.value || controlReceipt.value) return;
  evidenceBatchBusy.value = true;
  try {
    const receipt = await api.confirmAddressControl(evidencePreview.value.token);
    for (const id of receipt.batch_ids) launchedBatches.add(id);
    controlReceipt.value = receipt;
    for (const result of receipt.results) {
      const previous = rowPreflight[result.case_no];
      if (previous) rowPreflight[result.case_no] = {
        ...previous, eligible: result.status === "started", message: result.reason,
      };
    }
    await loadEvidenceActivity();
  } catch (failure) {
    ElMessage.error((failure as Error).message);
  } finally {
    evidenceBatchBusy.value = false;
  }
}

// 打开时固定批次编号，避免轮询期间新启动的任务被“全部停止”误选。
function openStopDialog() {
  const batches = evidenceActivity.value?.batches || [];
  if (!canCollect.value || !batches.length || stopBusy.value) return;
  stopOptions.value = batches.map(batch => ({
    key: String(batch.id), ids: [batch.id],
    label: "#" + batch.id + " · " + batchOriginLabel(batch) + " · " + batchStatusLabel(batch.status)
      + " · " + (batch.total === 1 ? batch.items[0]?.case_no || "单档" : batch.total + " 档"),
  }));
  for (const group of controlBatches.value) {
    if (group.batches.length < 2) continue;
    const ids = group.batches.map(batch => batch.id);
    stopOptions.value.push({ key: "group-" + group.id, group: group.id, ids,
      label: "停止控制组 " + ids.map(id => "#" + id).join("、") });
  }
  if (batches.length > 1) {
    stopOptions.value.push({ key: "all", ids: batches.map(batch => batch.id),
      label: "全部可见批次（" + batches.length + " 个）" });
  }
  stopChoice.value = batches.length === 1 ? String(batches[0].id) : "";
  stopOpen.value = true;
}

async function stopCollection() {
  const target = stopTarget.value;
  if (!target || !canCollect.value || stopBusy.value) return;
  stopBusy.value = true;
  const stopped: number[] = [];
  const failed: number[] = [];
  try {
    if (target.group) {
      const result = await api.stopAddressEvidenceControl(target.group);
      stopped.push(...result.batch_ids);
    } else {
      // 逐批沿用现有权限与审计接口，单批失败不阻断其余批次。
      for (const id of target.ids) {
        try {
          const result = await api.commandAddressEvidenceBatch(id, "cancel");
          if (result.status === "cancelled") stopped.push(id);
          else if (result.status !== "succeeded") failed.push(id);
        } catch {
          failed.push(id);
        }
      }
    }
    const local = evidenceBatch.value;
    if (local && target.ids.includes(local.id) && !failed.includes(local.id)) {
      if (evidenceTimer) clearTimeout(evidenceTimer);
      evidenceBatchActive?.abort();
      evidenceBatch.value = null;
    }
    controlStopMessage.value = stopped.length ? "已停止 " + stopped.map(id => "#" + id).join("、")
      : failed.length ? "" : "所选批次已结束";
    if (failed.length) {
      controlStopMessage.value += " 未能停止 " + failed.map(id => "#" + id).join("、") + "，请刷新后重试";
    }
    stopOpen.value = false;
    await loadEvidenceActivity();
    if (selected.value) await loadEvidence(selected.value.item.case_no, false);
  } catch (failure) {
    ElMessage.error(failure instanceof Error ? failure.message : "停止采集失败");
  } finally {
    stopBusy.value = false;
  }
}

function candidateLocations(entry: AddressEvidencePreflight) {
  return [...new Set((entry.address_candidates || []).flatMap(candidate => candidate.sources.map(source =>
    [source.filename, source.page && ("第 " + source.page + " 页"),
      source.line != null ? "第 " + source.line + " 行" : source.bbox && ("区域 " + source.bbox.join(", ")) ]
      .filter(Boolean).join(" · "))))].filter(Boolean);
}

async function pollEvidenceBatch(id: number) {
  if (evidenceTimer) clearTimeout(evidenceTimer);
  evidenceBatchActive?.abort();
  evidenceBatchActive = new AbortController();
  try {
    evidenceBatch.value = await api.addressEvidenceBatch(id, evidenceBatchActive.signal);
    if (["queued", "running", "needs_login", "needs_network"].includes(evidenceBatch.value.status)) {
      evidenceTimer = setTimeout(() => pollEvidenceBatch(id), 1800);
    } else {
      await load();
      await loadEvidenceActivity();
      if (selected.value) {
        await loadEvidence();
        await nextTick();
        scrollEvidence();
      }
    }
  } catch (failure) {
    if ((failure as Error).name !== "AbortError") evidenceError.value = (failure as Error).message;
  }
}

async function continueRemaining(id: number) {
  if (evidenceBatchBusy.value || workerMaintenance.value) return;
  evidenceBatchBusy.value = true;
  try {
    await ElMessageBox.confirm("将继续本批次剩余档案，已完成的站点不会重采。", "继续剩余档案");
    await api.commandAddressEvidenceBatch(id, "resume");
    await loadEvidenceActivity();
    void pollEvidenceBatch(id);
  } catch (error) {
    if (error instanceof Error) ElMessage.error(error.message);
  } finally {
    evidenceBatchBusy.value = false;
  }
}

async function evidenceBatchCommand(action: "pause" | "resume" | "cancel") {
  if (!evidenceBatch.value) return;
  evidenceBatchBusy.value = true;
  try {
    evidenceBatch.value = await api.commandAddressEvidenceBatch(evidenceBatch.value.id, action);
    await loadEvidenceActivity();
    if (action === "resume") pollEvidenceBatch(evidenceBatch.value.id);
  } catch (failure) {
    evidenceError.value = (failure as Error).message;
  } finally {
    evidenceBatchBusy.value = false;
  }
}

// Worker 只有一个接管窗口。只弹本人当前任务一次，关闭后保留手动入口。
const promptedChallenges = new Set<string>();
const launchedBatches = new Set<number>();
function openWaitingChallenge() {
  if (!canTakeover.value || workerMaintenance.value || viewer.value || challengeBusy.size || document.hidden) return;
  const task = challengeWaits.value.find(item => item.challenge_id && item.kind.startsWith("opencorporates_")
    && item.ownerId === session.state.user?.id && !promptedChallenges.has(item.key)
    && (item.case_no === selected.value?.item.case_no || item.batchId === evidenceBatch.value?.id
      || launchedBatches.has(item.batchId)));
  if (task) void runChallenge(task, "open");
}

async function runChallenge(task: (typeof challengeWaits.value)[number], action: "open" | "resume") {
  if (!task.challenge_id || workerMaintenance.value || challengeBusy.has(task.key)) return;
  promptedChallenges.add(task.key);
  const challenge = task.challenge_id;
  challengeBusy.add(task.key);
  challengeReceipts[task.key] = "等待 Worker 执行验证命令";
  try {
    const command = await api.addressChallengeCommand(task.itemId, challenge, action);
    for (let attempt = 0; attempt < 60; attempt++) {
      const { result } = await api.addressChallengeStatus(task.itemId, challenge, command.id);
      if (result) {
        challengeReceipts[task.key] = result.reason;
        if (action === "open") challengeOpened.clear();
        if (result.status === "opened") {
          challengeOpened.add(task.key);
          viewer.value = command.viewer ? { task, token: command.viewer } : null;
        } else if (result.status === "resumed") {
          viewer.value = null;
          challengeOpened.delete(task.key);
          if (evidenceActivity.value?.batches.some(batch => batch.id === task.batchId && batch.remaining > 1)) {
            showActivity.value = true;
          }
          ElMessage.success(result.reason);
          void loadEvidenceActivity();
          void pollEvidenceBatch(task.batchId);
        } else if (action === "open") {
          ElMessage.warning(result.reason);
        }
        return;
      }
      await new Promise(resolve => setTimeout(resolve, 1000));
    }
    challengeReceipts[task.key] = "Worker 尚未返回结果，请刷新待办后查看";
  } catch (failure) {
    challengeReceipts[task.key] = (failure as Error).message;
  } finally {
    challengeBusy.delete(task.key);
  }
}

function showChallengeList() {
  evidenceBatchOpen.value = false;
  void nextTick(() => document.getElementById("address-login-heading")?.scrollIntoView());
}

async function toggleAuto(enabled: boolean) {
  if (autoBusy.value) return;
  autoBusy.value = true;
  const previous = autoEnabled.value;
  autoRevision++;
  autoReceipt.value = "";
  try {
    const result = await api.setAddressEvidenceAuto(enabled, AbortSignal.timeout(10000));
    autoEnabled.value = result.auto_enabled;
    if (evidence.value) evidence.value.auto_enabled = result.auto_enabled;
    autoReceipt.value = result.auto_enabled ? "已保存，自动采集已开启" : "已保存，自动采集已关闭";
  } catch (failure) {
    autoEnabled.value = previous;
    if (evidence.value && previous !== null) evidence.value.auto_enabled = previous;
    autoReceipt.value = failure instanceof Error ? failure.message : "切换自动采集失败";
  } finally {
    autoRevision++;
    autoBusy.value = false;
    void loadEvidenceActivity();
  }
}

async function handleAutoSettingsSaved() {
  await loadEvidenceActivity();
  if (selected.value) await loadEvidence();
}

function scrollEvidence() {
  evidenceTop.value?.scrollIntoView({ behavior: "smooth", block: "start" });
}

function zoomEvidence(documentId?: number | null) {
  if (!documentId) return;
  zoomDocumentId.value = documentId;
  zoomOpen.value = true;
}

async function verify(force = false) {
  if (!selected.value) return;
  verifying.value = true;
  verifyError.value = "";
  try {
    selected.value = await api.verifyAddress(selected.value.item.case_no, queryField.value, force);
  } catch (failure) {
    verifyError.value = (failure as Error).message;
  } finally {
    verifying.value = false;
  }
}

async function save() {
  if (!selected.value) return;
  saving.value = true;
  error.value = "";
  try {
    selected.value = await api.saveAddressReview(selected.value.item.case_no, form.status, form.reason);
    await load();
  } catch (failure) {
    error.value = (failure as Error).message;
  } finally {
    saving.value = false;
  }
}

function selectionChanged(rows: AddressReviewItem[]) {
  selectedRows.value = rows;
}

async function prepareBatch(allFiltered: boolean) {
  pendingCaseNos.value = allFiltered ? [] : selectedRows.value.map(item => item.case_no);
  if (!allFiltered && !pendingCaseNos.value.length) {
    ElMessage.warning("请先勾选要核验的档案");
    return;
  }
  try {
    preview.value = await api.previewSmartyBatch(allFiltered ? undefined : pendingCaseNos.value);
    if (!preview.value.configured) {
      ElMessage.warning("Smarty 尚未配置或配置无效，请管理员先处理设置");
      return;
    }
    if (!preview.value.cases) {
      ElMessage.warning("当前范围没有可查询的完整公司地址");
      return;
    }
    previewOpen.value = true;
  } catch (failure) {
    ElMessage.error((failure as Error).message);
  }
}

async function createBatch() {
  if (!preview.value) return;
  batchBusy.value = true;
  try {
    const created = await api.createSmartyBatch(pendingCaseNos.value.length ? pendingCaseNos.value : undefined);
    previewOpen.value = false;
    batch.value = created;
    batchOpen.value = true;
    await load();
    pollBatch(created.id);
  } catch (failure) {
    ElMessage.error((failure as Error).message);
  } finally {
    batchBusy.value = false;
  }
}

async function pollBatch(id: number) {
  if (batchTimer) clearTimeout(batchTimer);
  batchActive?.abort();
  batchActive = new AbortController();
  try {
    batch.value = await api.smartyBatch(id, batchActive.signal);
    if (["queued", "running"].includes(batch.value.status)) batchTimer = setTimeout(() => pollBatch(id), 1800);
    else {
      await load();
      if (selected.value && batch.value.items.some(item => item.case_no === selected.value?.item.case_no)) {
        selected.value = await api.addressReview(selected.value.item.case_no);
      }
    }
  } catch (failure) {
    if ((failure as Error).name !== "AbortError") ElMessage.error((failure as Error).message);
  }
}

async function batchCommand(action: "pause" | "resume" | "cancel") {
  if (!batch.value) return;
  batchBusy.value = true;
  try {
    batch.value = await api.commandSmartyBatch(batch.value.id, action);
    if (action === "resume") pollBatch(batch.value.id);
    await load();
  } catch (failure) {
    ElMessage.error((failure as Error).message);
  } finally {
    batchBusy.value = false;
  }
}

async function openBatchItem(item: { case_no: string }) {
  await open({ case_no: item.case_no } as AddressReviewItem);
}

function pageImage(evidence: AddressReviewEvidence) {
  return "/api/documents/" + evidence.document_id + "/page?page=" + evidence.page;
}

function batchStatusLabel(status: string) {
  return batchStatusLabels[status] || status;
}

function boxStyle(evidence: AddressReviewEvidence) {
  const [left, top, right, bottom] = evidence.bbox || [0, 0, 1, 1];
  return { left: left * 100 + "%", top: top * 100 + "%", width: (right - left) * 100 + "%", height: (bottom - top) * 100 + "%" };
}

function search() {
  appliedFilters.value = { ...filters };
  changePage(1);
}

function changePage(next: number) {
  page.value = next;
  tableRef.value?.setScrollTop(0);
  selectedRows.value = [];
  tableRef.value?.clearSelection();
  load();
}
function reset() {
  filters.company = ""; filters.state = ""; filters.status = "unverified,review,different,invalid,not_configured,queued,running";
  search();
}
async function cleanupInaccessible() {
  if (cleaning.value) return;
  cleaning.value = true;
  const selectedCase = selected.value?.item.case_no;
  const staleSelected = Boolean(selectedCase && rowPreflight[selectedCase]?.code === "permission_denied");
  const before = total.value;
  try {
    await load();
    if (error.value) {
      ElMessage.error(error.value);
      return;
    }
    const current = new Set(items.value.map(item => item.case_no));
    for (const caseNo of Object.keys(rowPreflight)) {
      if (!current.has(caseNo)) delete rowPreflight[caseNo];
    }
    if (staleSelected && selectedCase && !current.has(selectedCase)) {
      selected.value = null;
      evidence.value = null;
      evidenceError.value = "";
    }
    const removed = Math.max(0, before - total.value);
    ElMessage.success(removed ? `已清理 ${removed} 条不可访问档案` : "已清理，当前没有不可访问档案");
  } finally {
    cleaning.value = false;
  }
}

function openCase() { if (selected.value) router.push(caseDetailPath(selected.value.item.case_no)); }

load();
loadEvidenceActivity();
if (typeof route.query.case === "string" && route.query.case) {
  open({ case_no: route.query.case } as AddressReviewItem);
}
onBeforeUnmount(() => {
  active?.abort(); batchActive?.abort(); evidenceActive?.abort(); evidenceBatchActive?.abort();
  activityActive?.abort();
  if (refreshTimer) clearTimeout(refreshTimer);
  if (batchTimer) clearTimeout(batchTimer);
  if (evidenceTimer) clearTimeout(evidenceTimer);
  if (activityTimer) clearTimeout(activityTimer);
});
</script>

<template>
  <section class="address-page">
    <header class="address-head">
      <div class="address-title">
        <h1>地址核验</h1>
        <span>共 {{ total }} 档</span>
        <span v-if="!canAuto && autoEnabled">自动采集已开启</span>
        <el-button link type="primary" :aria-expanded="showActivity" aria-controls="address-activity"
          @click="showActivity = !showActivity">{{ showActivity ? "收起详情" : "采集详情" }} {{ showActivity ? "⌃" : "⌄" }}</el-button>
      </div>
      <div class="address-head-actions">
        <el-button v-if="canAuto" class="address-auto-master"
          :type="autoEnabled ? 'danger' : 'default'" plain
          title="只控制后续自动入队，手动批次单独停止"
          :loading="autoBusy"
          :disabled="autoEnabled === null"
          :aria-pressed="autoEnabled === true"
          @click="toggleAuto(!autoEnabled)">
          {{ autoEnabled === null ? "等待自动采集状态" : autoEnabled ? "关闭自动采集" : "开启自动采集" }}
        </el-button>
        <el-dropdown v-if="canCollect" trigger="click" @command="prepareEvidenceBatch">
          <el-button type="primary" :disabled="loading" :loading="evidenceBatchBusy">
            批量采集{{ selectedRows.length ? " (" + selectedRows.length + ")" : "" }} ▾
          </el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="selected" :disabled="!selectedRows.length">当前选中（{{ selectedRows.length }}）</el-dropdown-item>
              <el-dropdown-item command="current_page">当前页</el-dropdown-item>
              <el-dropdown-item command="first_five_pages">前五页</el-dropdown-item>
              <el-dropdown-item command="all_filtered">全部筛选结果（{{ total }}）</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <el-dropdown trigger="click">
          <el-button :loading="cleaning">更多 ▾</el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item v-if="canCollect && canRetry" :disabled="!selectedRows.length || evidenceBatchBusy"
                @click="refreshStreets">重采选中档案的旧版及不合格街景</el-dropdown-item>
              <el-dropdown-item v-if="canCollect" :disabled="!selectedRows.length" @click="prepareBatch(false)">Smarty API 核验选中档案</el-dropdown-item>
              <el-dropdown-item v-if="canCollect" @click="prepareBatch(true)">Smarty API 核验筛选结果</el-dropdown-item>
              <el-dropdown-item v-if="admin" @click="settingsOpen = true">Smarty 设置</el-dropdown-item>
              <el-dropdown-item :divided="canCollect || admin" :disabled="loading || cleaning" @click="cleanupInaccessible">清理不可访问</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>
    </header>
    <div v-if="showSummary"
      class="collection-summary" role="status">
      <span v-if="autoReceipt">{{ autoReceipt }}</span>
      <span v-if="controlStopMessage">{{ controlStopMessage }}</span>
      <span v-if="workerMaintenance">开启后新任务会入队，Worker 恢复后才开始采集。</span>
      <span v-else-if="evidenceActivity?.worker.healthy === false">采集服务{{ workerLabel }}</span>
      <span v-if="runningCases.length">正在采集 {{ runningCases[0].caseNo }}</span>
      <span v-if="evidenceActivity?.batches.length || activitySummary.remaining">
        已完成 {{ activitySummary.completed }} · 剩余 {{ activitySummary.remaining }}
      </span>
      <strong v-if="activitySummary.waiting_login">等待登录 {{ activitySummary.waiting_login }}</strong>
      <strong v-if="activitySummary.waiting_network">等待网络 {{ activitySummary.waiting_network }}</strong>
      <strong v-if="activitySummary.failed">失败 {{ activitySummary.failed }}</strong>
      <strong v-if="evidenceActivity?.queue_counts.paused">暂停 {{ evidenceActivity.queue_counts.paused }}</strong>
      <strong v-if="evidenceActivity?.queue_counts.waiting_takeover">等待接管 {{ evidenceActivity.queue_counts.waiting_takeover }}</strong>
      <el-button v-if="canCollect && evidenceActivity?.batches.length" type="danger" plain
        :loading="stopBusy" @click="openStopDialog">停止采集</el-button>
    </div>
    <div v-show="showActivity || challengeWaits.length" class="address-activity-panel">
    <section v-show="showActivity" id="address-activity" class="address-live-status" aria-label="地址采集实时状态">
      <div class="live-status-primary">
        <el-tag :type="autoEnabled ? 'success' : 'info'" effect="dark">
          自动采集：{{ autoEnabled === null ? "状态未读取" : autoEnabled ? "已开启" : "已关闭" }}
        </el-tag>
        <el-tag :type="evidenceActivity?.worker.healthy ? 'success' : 'warning'" effect="plain">
          Worker：{{ workerLabel }}
        </el-tag>
        <span>活动批次 {{ activeBatchIds }}</span>
        <span v-if="!runningCases.length">当前无档案正在采集</span>
        <span v-for="item in runningCases" :key="item.id">
          正在采集 {{ item.caseNo }} · {{ item.stations || "等待站点许可" }}
        </span>
        <span>下一档 {{ activitySummary.next_case_no || "—" }}</span>
      </div>
      <div class="live-status-counts">
        <span>完成 <strong>{{ activitySummary.completed }}</strong></span>
        <span>成功 <strong>{{ activitySummary.succeeded }}</strong></span>
        <span>待复核 <strong>{{ activitySummary.needs_review }}</strong></span>
        <span>失败 <strong>{{ activitySummary.failed }}</strong></span>
        <span>等待登录 <strong>{{ activitySummary.waiting_login }}</strong></span>
        <span>等待网络 <strong>{{ activitySummary.waiting_network || 0 }}</strong></span>
        <span>剩余 <strong>{{ activitySummary.remaining }}</strong></span>
        <span>可执行 {{ evidenceActivity?.queue_counts.executable || 0 }}</span>
        <span>暂停 {{ evidenceActivity?.queue_counts.paused || 0 }}</span>
        <span>等待接管 {{ evidenceActivity?.queue_counts.waiting_takeover || 0 }}</span>
      </div>
    </section>
    <section v-if="challengeWaits.length" class="active-batches archive-card" aria-labelledby="address-login-heading">
      <h2 id="address-login-heading">外站等待登录或验证码</h2>
      <p v-if="workerMaintenance" class="address-missing">Worker 维护中，恢复后才能打开验证窗口或继续采集。</p>
      <div class="active-batch-list">
        <article v-for="task in challengeWaits" :key="task.key" class="active-batch-card">
          <strong>{{ task.case_no }} · {{ task.label }}</strong>
          <p>批次 #{{ task.batchId }} · 任务 #{{ task.itemId }} · {{ task.reason || "站点需要人工验证" }}</p>
          <div class="evidence-actions">
            <el-button link type="primary" @click="openBatchItem(task)">查看档案证据</el-button>
            <el-button v-if="canTakeover && task.challenge_id" type="primary" size="small"
              :disabled="workerMaintenance || challengeBusy.has(task.key)" @click="runChallenge(task, 'open')">
              打开验证窗口
            </el-button>
            <el-button v-if="canTakeover && challengeOpened.has(task.key)" size="small"
              :disabled="workerMaintenance || challengeBusy.has(task.key)" @click="runChallenge(task, 'resume')">
              已完成验证，继续此档
            </el-button>
          </div>
          <p v-if="!task.challenge_id">缺少该任务的站点挑战记录，请联系采集操作人。</p>
          <p v-if="challengeReceipts[task.key]" role="status">{{ challengeReceipts[task.key] }}</p>
        </article>
      </div>
    </section>
    <section v-if="showActivity" class="active-batches archive-card" v-loading="activityLoading">
      <header>
        <div>
          <h2>当前批次</h2>
          <small>站点独立执行；一个站点等待登录时，其他站点已完成的结果会保留。</small>
        </div>
        <div>
          <el-button size="small" @click="loadEvidenceActivity">刷新批次</el-button>
        </div>
      </header>
      <div v-if="evidenceActivity?.batches.length" class="active-batch-list">
        <article v-for="batch in evidenceActivity.batches" :key="batch.id" class="active-batch-card">
          <div class="active-batch-heading">
            <strong>#{{ batch.id }} · {{ batchOriginLabel(batch) }}</strong>
            <el-tag :type="batch.status === 'needs_login' || batch.status === 'needs_network' ?
              'warning' : batch.status === 'running' ? 'primary' : 'info'" effect="plain">
              {{ batchStatusLabel(batch.status) }}
            </el-tag>
          </div>
          <p>范围：{{ batchScopeLabel(batch) }} · 当前 {{ batch.current_case_no || "—" }}</p>
          <p>完成 {{ batch.completed }}/{{ batch.total }} · 成功 {{ batch.succeeded }} ·
            待复核 {{ batch.needs_review }} · 失败 {{ batch.failed }} · 剩余 {{ batch.remaining }}</p>
          <p class="active-batch-time">更新 {{ formatDateTime(new Date(batch.updated_at * 1000).toISOString()) }}</p>
          <p v-if="batch.pause_reason" class="address-missing">{{ batch.pause_reason }}</p>
          <el-button v-if="batch.status === 'paused' && canCollect && batch.origin !== 'backfill'" :disabled="workerMaintenance"
            :loading="evidenceBatchBusy" type="primary" size="small" @click="continueRemaining(batch.id)">
            继续剩余档案
          </el-button>
          <div v-if="batch.items[0]" class="station-row">
            <span v-for="station in Object.values(batch.items[0].stations || {})" :key="station.kind"
              :class="['station-chip', 'is-' + station.status]">
              {{ station.label }} · {{ station.status === "queued" && station.reason ? station.reason :
                station.status === "needs_review" ? "证据需要人工复核" : batchStatusLabel(station.status) }}
            </span>
          </div>
        </article>
      </div>
      <p v-else class="active-batches-empty">当前没有活动批次。</p>
    </section>
    <div v-if="showActivity" class="address-counts">
      <span>仅比较同一公司 EIN 税号信与章程或登记材料中的主要办公地址。</span>
      <span>自动采集只控制后续自动入队，手动批次单独停止。</span>
    </div>
    <div v-if="showActivity" class="address-counts">
      <span>待复核 {{ counts.review || 0 }}</span><span>外部无效 {{ counts.invalid || 0 }}</span>
      <span>排队 {{ (counts.queued || 0) + (counts.running || 0) }}</span><span>明确不同 {{ counts.different || 0 }}</span>
    </div>
    </div>
    <form class="address-filters" @submit.prevent="search">
      <el-input v-model="filters.company" clearable placeholder="公司名称" />
      <el-input v-model="filters.state" clearable maxlength="2" placeholder="州别，如 CA" />
      <el-select v-model="filters.status">
        <el-option label="待处理" value="unverified,review,different,invalid,not_configured,queued,running" /><el-option label="全部" value="all" />
        <el-option label="未核验" value="unverified" />
        <el-option label="待复核" value="review" /><el-option label="外部无效" value="invalid" />
        <el-option label="有效商业" value="valid_commercial" /><el-option label="有效非商业" value="valid_noncommercial" />
        <el-option label="排队/核验中" value="queued,running" /><el-option label="未配置" value="not_configured" />
        <el-option label="文件间不同" value="different" />
      </el-select>
      <el-button type="primary" native-type="submit">查询</el-button><el-button text @click="reset">重置</el-button>
    </form>
    <p v-if="error" class="address-error" role="alert">{{ error }}</p>
    <div class="address-workspace">
      <section class="address-list archive-card">
        <el-table ref="tableRef" v-loading="loading" :data="items" row-key="case_no" height="100%" @row-click="open"
          @selection-change="selectionChanged">
          <el-table-column type="selection" width="42" />
          <el-table-column label="档案" min-width="150">
            <template #default="{ row }"><strong>{{ row.company_name || row.case_no }}</strong><small>{{ row.case_no }} · {{ row.company_state || "州未知" }}</small></template>
          </el-table-column>
          <el-table-column label="状态" width="96">
            <template #default="{ row }"><el-tag :type="row.status === 'different' || row.status === 'invalid' ? 'danger' : ['same', 'valid_commercial', 'valid_noncommercial'].includes(row.status) ? 'success' : 'warning'">{{ statusLabels[row.status] }}</el-tag></template>
          </el-table-column>
          <el-table-column label="采集" width="110">
            <template #default="{ row }">
              <el-button v-if="canCollect" size="small" type="primary" plain
                :loading="rowBusy.has(row.case_no)" @click="collectThisCase(row, $event)">
                采集此档
              </el-button>
              <div v-if="taskLabel(row.case_no)">
                <small class="row-task-label" role="status">{{ taskLabel(row.case_no) }}</small>
                <el-button link type="primary" size="small" @click.stop="showTaskProgress(row.case_no)">查看采集进度</el-button>
              </div>
              <small v-if="rowPreflight[row.case_no] && !rowPreflight[row.case_no].eligible"
                class="row-preflight-failure">{{ rowPreflight[row.case_no].message }}
                <span v-for="location in candidateLocations(rowPreflight[row.case_no])" :key="location">
                  <br>{{ location }}
                </span>
              </small>
            </template>
          </el-table-column>
        </el-table>
        <div class="address-pagination">
          <el-select v-model="pageSize" aria-label="每页档案数" style="width: 140px" @change="changePage(1)">
            <el-option v-for="size in pageSizes" :key="size" :value="size" :label="`每页 ${size} 条`" />
          </el-select>
          <el-pagination :current-page="page" :page-size="pageSize" :total="total" :pager-count="5"
            layout="prev, pager, next" @update:current-page="changePage" />
        </div>
      </section>
      <section class="address-detail archive-card" aria-label="地址核验详情" tabindex="0">
        <p v-if="detailLoading">正在读取证据</p>
        <p v-else-if="!selected" class="address-empty">从左侧选择档案查看两侧原件证据</p>
        <template v-else>
          <header>
            <div><h2>{{ selected.item.company_name || selected.item.case_no }}</h2>
              <small>外部 {{ selected.item.external_status ? statusLabels[selected.item.external_status] : "未核验" }} · 文件间 {{ statusLabels[selected.item.file_relation || "review"] }}</small>
            </div>
            <el-button link type="primary" @click="openCase">打开档案</el-button>
          </header>
          <p v-if="selected.item.auto_changed" class="address-changed">自动证据已变化</p>
          <p v-if="selected.item.conclusion_conflict" class="address-changed">外部真实性与文件间一致性冲突，请人工核对</p>
          <p v-if="selected.item.smarty_stale" class="address-changed">Smarty 判定口径已更新，旧回执已标记过期；再次核验会重新判定且不重复计费。</p>
          <p v-if="selected.missing.length" class="address-missing">{{ selected.missing.join("；") }}</p>
          <section class="smarty-box">
            <h3>外部 Smarty 核验</h3>
            <el-tag v-if="selected.mode === 'mock'" type="warning" effect="plain">验收模拟模式，未查询真实 Smarty</el-tag>
            <label v-if="selected.address_options.length">查询地址
              <el-select v-model="queryField" :disabled="verifying">
                <el-option v-for="option in selected.address_options" :key="option.field_key"
                  :label="(option.field_key.endsWith('mailing_address') ? '通讯地址：' : '主要办公地址：') + option.value"
                  :value="option.field_key" />
              </el-select>
            </label>
            <p v-else class="address-missing">公司地址缺失，请先打开档案字段证据补全，不消耗 API。</p>
            <div class="smarty-actions">
              <el-button type="primary" :loading="verifying" :disabled="!selected.configured || !selected.address_options.length"
                @click="verify(false)">{{ selected.external?.cache_hit ? "使用缓存重新判定" : "外部核验" }}</el-button>
              <el-button v-if="selected.external" :disabled="verifying" @click="verify(true)">重新核验</el-button>
              <small v-if="selected.config_state === 'not_configured'">未配置 SMARTY_AUTH_ID / TOKEN</small>
              <small v-else-if="selected.config_state === 'invalid_config'">Smarty 配置无效，请管理员检查设置</small>
            </div>
            <p v-if="verifyError" class="address-error">{{ verifyError }}</p>
            <div v-if="selected.external">
              <small>Smarty {{ selected.external.checked_at ? formatDateTime(selected.external.checked_at) : "—" }}
                · HTTP {{ selected.external.http_status || "—" }} · {{ selected.external.elapsed_ms || 0 }} ms
                · {{ selected.external.cache_hit ? "缓存回执" : "外部回执" }}
                · {{ selected.external.mode === "mock" ? "模拟" : "真实接口" }}</small>
              <p v-if="selected.external.delivery_line_1"><strong>{{ selected.external.delivery_line_1 }}</strong><br>{{ selected.external.last_line }}</p>
              <dl class="smarty-checks">
                <div v-for="check in selected.external.checks" :key="check.key">
                  <dt>{{ check.label }}：<strong>{{ check.pass ? "通过" : "未通过" }}</strong></dt><dd>{{ check.reason }}</dd>
                </div>
              </dl>
            </div>
          </section>
          <section ref="evidenceTop" class="evidence-box">
            <header class="evidence-heading">
              <div>
                <h3>地址证据</h3>
                <strong>{{ evidenceAddress }}</strong>
                <small>结构化字段优先。失败和待复核在原位保留原因。</small>
              </div>
              <div class="evidence-session">
                <el-tag :type="evidenceOverall.tone" effect="dark">{{ evidenceOverall.label }}</el-tag>
                <el-button v-if="admin" link type="primary" @click="autoSettingsOpen = true">
                  {{ canAuto ? "调度设置" : "调度状态" }}
                </el-button>
                <a v-if="challengeWaits.some(task => task.case_no === selected?.item.case_no)"
                  href="#address-login-heading">查看此外站验证待办</a>
              </div>
            </header>
            <div class="evidence-progress">
              <el-progress :percentage="evidenceProgress" :status="evidenceOverall.tone === 'danger' ? 'exception' :
                evidenceOverall.tone === 'success' ? 'success' : undefined" />
              <span>证据完成 {{ evidenceProgress }}%</span>
              <span>采集时间 {{ evidenceCapturedAt ? formatDateTime(evidenceCapturedAt) : "—" }}</span>
            </div>
            <div class="evidence-tone-bar" :class="'is-' + evidenceOverall.tone"></div>
            <div class="evidence-actions">
              <el-button v-if="canCollect" type="primary" :loading="evidenceAutoStarting || ['queued', 'running'].includes(evidenceBatch?.status || '')"
                @click="collectEvidence(false)">重新采集此档</el-button>
              <span>自动开关只影响未来自动入队，不停止已运行或显式补跑。地址按主要办公、通讯、结构化字段、税号信和登记正文依次恢复。</span>
            </div>
            <p v-if="taskLabel(selected.item.case_no)" class="row-task-label" role="status">
              {{ taskLabel(selected.item.case_no) }}
              <el-button link type="primary" @click="showTaskProgress(selected.item.case_no)">查看采集进度</el-button>
            </p>
            <p v-if="evidenceError" class="address-error">{{ evidenceError }}</p>
            <p v-if="evidenceLoading" class="evidence-loading">正在读取最近有效证据版本</p>
            <section v-if="evidence && !evidenceLoading" class="subject-verification" aria-labelledby="subject-heading">
              <header>
                <div>
                  <h4 id="subject-heading">主体核验</h4>
                  <small>持证人、人员详情与公司 Officers 独立核对；地址商业结果不替代主体规则。</small>
                </div>
                <el-tag :type="subjectDecisionTone">{{ subjectDecisionLabel }}</el-tag>
              </header>
              <div class="subject-facts">
                <div><span>公司状态</span><strong>{{ companyStatusLabel }}</strong></div>
                <div><span>人员归属</span><strong>{{ subjectHolderCompanies.length || "—" }} 家</strong></div>
                <div><span>法人身份</span><strong>{{ subjectMeta.legal_representative === true ? "是" :
                  subjectMeta.legal_representative === false ? "否" : "—" }}</strong></div>
                <div><span>主体一致性</span><strong>{{ subjectMeta.subject_consistent === true ? "一致" : "待确认" }}</strong></div>
              </div>
              <div class="subject-linkage">
                <span>同址公司 {{ evidence.subject_linkage?.same_address_companies ?? "—" }}</span>
                <span>地址商业结果 {{ evidence.subject_linkage?.address_commercial || "unknown" }}</span>
                <span>RDI {{ evidence.subject_linkage?.address_rdi || "—" }}</span>
                <span>人员证据 v{{ subjectMeta.person_evidence_version || "—" }}</span>
                <router-link v-if="subjectMeta.role_policy_version_id"
                  :to="{ name: 'roles', query: { policyVersion: String(subjectMeta.role_policy_version_id) } }">
                  策略 v{{ subjectMeta.role_policy_version }} · {{ subjectMeta.matched_state }}/{{ subjectMeta.matched_company_type }}
                </router-link>
              </div>
              <ul v-if="subjectReasons.length" class="subject-reasons">
                <li v-for="reason in subjectReasons" :key="reason">{{ reason }}</li>
              </ul>
              <div class="evidence-links">
                <a v-if="companyDetailUrl" :href="companyDetailUrl" target="_blank" rel="noopener">公司详情</a>
                <a v-if="officerDetailUrl" :href="officerDetailUrl" target="_blank" rel="noopener">人员详情</a>
                <a v-if="officersUrl" :href="officersUrl" target="_blank" rel="noopener">公司 Officers</a>
              </div>
            </section>
            <div v-if="!evidenceLoading" class="evidence-groups">
              <el-button v-if="companyDetailGroup" link type="primary" :aria-expanded="showCompanyCheck"
                @click="showCompanyCheck = !showCompanyCheck">
                {{ showCompanyCheck ? "收起公司核对记录" : "查看公司核对记录" }}
                {{ companyDetailGroup.latest ? batchStatusLabel(companyDetailGroup.latest.status) : "" }}
              </el-button>
              <article v-for="group in visibleEvidenceGroups"
                :key="group.kind" class="evidence-group">
                <header>
                  <strong>{{ group.kind === "opencorporates_officer" ? "OpenCorporates Officers · 法人关联公司" : group.label }}</strong>
                  <el-tag v-if="group.latest" :type="group.latest.invalid ? 'danger' :
                    evidenceDisplayStatus(group.latest) === 'succeeded' ? 'success' :
                    ['failed', 'needs_network'].includes(evidenceDisplayStatus(group.latest)) ? 'danger' : 'warning'"
                    effect="plain">
                    {{ group.latest.invalid ? "已标无效" : batchStatusLabel(evidenceDisplayStatus(group.latest)) }}
                  </el-tag>
                  <el-tag v-else-if="evidence?.active_status"
                    :type="evidence.active_status === 'needs_network' ? 'danger' : 'warning'" effect="plain">
                    {{ batchStatusLabel(evidence.active_status) }}
                  </el-tag>
                  <span v-else>尚未采集</span>
                </header>
                <template v-if="group.latest">
                  <p class="evidence-result">
                    {{ group.kind === "opencorporates_company" && group.latest.metadata.result_count === 0
                      ? "未查询到匹配公司" : evidenceDisplayStatus(group.latest) === "succeeded" ? "结果通过" :
                      evidenceDisplayStatus(group.latest) === "needs_review" ? "结果待人工复核" :
                      evidenceDisplayStatus(group.latest) === "needs_login" ? "站点要求人工验证" :
                      evidenceDisplayStatus(group.latest) === "needs_network" ? "服务器出口判定为 VPN" : "采集失败" }}
                    · {{ group.latest.metadata.selected_from ? "人工选图" : group.latest.manual ? "人工补图" : "站点采集" }}
                  </p>
                  <p v-if="group.kind === 'street_view' && group.latest.metadata.place_matched === false"
                    class="address-missing">地图地点未匹配，请打开原文核对门牌、街道、城市、州和邮编。</p>
                  <p v-else-if="group.kind === 'street_view' && group.latest.metadata.street_entry === false"
                    class="address-missing">未能打开街景入口，请重试街景或打开原文核对。</p>
                  <p v-else-if="group.latest.error" class="address-missing">{{ group.latest.error }}</p>
                  <p v-else-if="evidenceDisplayStatus(group.latest) === 'needs_review'" class="address-missing">
                    {{ group.kind === "opencorporates_officer" && group.latest.metadata.result_count === 0
                      ? "未查到匹配的任职记录，请核对法人姓名或重新采集。" : "证据需要人工复核。" }}
                  </p>
                </template>
                <template v-else>
                  <p v-if="evidence?.active_reason || ['needs_login', 'needs_network'].includes(evidence?.active_status || '')" class="address-missing">
                    {{ evidence?.active_reason || "登录或验证码需要人工接管" }}
                  </p>
                </template>
                <template v-if="group.kind === 'opencorporates_officer'">
                  <el-button v-if="canTakeover && officerWait" type="primary"
                    :disabled="workerMaintenance" :loading="challengeBusy.has(officerWait.key)"
                    @click="runChallenge(officerWait, 'open')">打开验证窗口</el-button>
                  <p v-if="officerWait && challengeReceipts[officerWait.key]" role="status">{{ challengeReceipts[officerWait.key] }}</p>
                  <p v-if="group.latest?.query && !/^\s*\d/.test(group.latest.query)">查询姓名 · {{ group.latest.query }}</p>
                  <p v-if="group.latest?.metadata.query_fallback">补查姓名 · {{ group.latest.metadata.query_fallback }}</p>
                  <small>同名任职记录仅供核对，不代表持股或已确认归属。</small>
                  <p v-if="group.latest?.document_id && !showEvidenceImage(group.latest)" class="address-missing">
                    该版本没有 Officers 搜索结果截图，请重新采集。
                  </p>
                </template>
                <template v-if="group.kind === 'street_view' && group.latest">
                  <p v-if="group.latest.document_id && !group.latest.invalid && group.latest.metadata.street_rule">
                    {{ group.latest.manual ? "人工主图" : "默认主图 · 最高分" }} · 导出使用此图
                    <span v-if="group.latest.status === 'needs_review'">，楼栋仍需核对</span>
                  </p>
                  <small v-if="!group.latest.manual && group.latest.document_id && group.latest.metadata.panorama === true &&
                    !group.latest.metadata.street_rule">旧版街景未经建筑复核，重采通过后可导出。</small>
                  <details v-if="streetCandidates(group.latest).length" :open="group.latest.status !== 'succeeded'">
                    <summary>已拍到 {{ streetCandidates(group.latest).length }} 张街景，点击图片可放大</summary>
                    <div class="street-options">
                      <div v-for="{ shot, index } in streetCandidates(group.latest).slice(0, expandedStreets.has(group.latest.id) ? undefined : 3)"
                        :key="shot.document_id">
                        <button type="button" @click="zoomEvidence(shot.document_id)">
                          <img :src="documentFilePath(shot.document_id)" :alt="shot.label + '街景'" loading="lazy" />
                        </button>
                        <strong>{{ shot.label }} · {{ shot.distance }} 米 · {{ shot.score == null ? "未评分" : shot.score + " 分" }}</strong>
                        <el-tag v-if="shot.document_id === group.latest.document_id && !group.latest.invalid" size="small">
                          {{ group.latest.manual ? "人工主图" : "默认主图" }}
                        </el-tag>
                        <small>{{ shot.number_check === "match" ? "门牌一致" : shot.number_check === "conflict" ? "门牌冲突" : "门牌未确认" }}
                          · {{ shot.heading }}°</small>
                        <small v-if="shot.reason">{{ shot.reason }}</small>
                        <el-button v-if="canManual && !group.latest.invalid" size="small"
                          :disabled="shot.number_check === 'conflict' || (group.latest.manual && group.latest.document_id === shot.document_id)"
                          @click="chooseStreet(group.latest, index)">{{ group.latest.document_id === shot.document_id ?
                            (group.latest.manual ? "人工主图" : "确认当前主图") : "设为主图" }}</el-button>
                      </div>
                    </div>
                    <el-button v-if="streetCandidates(group.latest).length > 3" link type="primary"
                      @click="expandedStreets.has(group.latest.id) ? expandedStreets.delete(group.latest.id) : expandedStreets.add(group.latest.id)">
                      {{ expandedStreets.has(group.latest.id) ? "收起更多图片" : "查看全部街景" }}
                    </el-button>
                  </details>
                </template>
                <template v-if="group.kind === 'smarty_evidence' && group.latest?.document_id && smartySummary">
                  <img class="smarty-delivery" :src="smartySummary" alt="Smarty 投递核验简图" />
                  <div class="evidence-actions">
                    <a :href="smartySummary" download="Smarty.png">下载简图</a>
                    <el-button link type="primary" @click="zoomEvidence(group.latest.document_id)">查看完整核验图</el-button>
                    <small v-if="group.latest.metadata.rdi">RDI · {{ group.latest.metadata.rdi }}</small>
                  </div>
                </template>
                <button v-else-if="group.latest?.document_id && showEvidenceImage(group.latest)" type="button" class="evidence-image-frame"
                  :aria-label="'放大' + group.label" @click="zoomEvidence(group.latest.document_id)">
                  <img :src="documentFilePath(group.latest.document_id)" :alt="group.label + '证据大图'"
                    loading="eager" decoding="async" fetchpriority="high" />
                </button>
                <p v-else-if="group.kind === 'street_view' && group.latest && !group.latest.error && group.latest.status === 'succeeded'" class="address-missing">
                  暂无有效街景，可打开原文核对或重新采集。
                </p>
                <div v-else-if="group.kind !== 'opencorporates_company' && !group.latest?.document_id && !group.latest?.error &&
                  !(group.kind === 'street_view' && group.latest && streetCandidates(group.latest).length)" class="evidence-image-frame evidence-placeholder">
                  {{ group.latest ? "本版本无图片" : evidencePendingLabel }}
                </div>
                <template v-if="group.latest">
                  <p v-if="group.latest.note" class="evidence-note">{{ group.latest.note }}</p>
                  <p v-if="!group.latest.metadata.name_mismatch && typeof group.latest.metadata.result_count === 'number'" class="evidence-count">
                    命中 {{ group.latest.metadata.result_count }} 条
                  </p>
                  <ul v-if="group.kind !== 'street_view' && !group.latest.metadata.name_mismatch && candidateNames(group.latest).length"
                    class="evidence-candidates">
                    <li v-for="(candidate, index) in candidateNames(group.latest)" :key="index">{{ candidate }}</li>
                  </ul>
                  <small v-if="group.kind !== 'opencorporates_officer'">来源 {{ group.latest.query || "—" }}</small>
                  <small>版本 #{{ group.latest.id }} · {{ group.latest.captured_at ?
                    formatDateTime(evidenceTime(group.latest.captured_at)) : "采集未完成" }} · 第 {{ group.latest.attempts }} 次</small>
                  <div class="evidence-links">
                    <a v-if="group.latest.url" :href="group.latest.url" target="_blank" rel="noopener">打开原文 URL</a>
                    <a v-if="group.latest.document_id" :href="documentFilePath(group.latest.document_id)"
                      target="_blank" rel="noopener">打开证据文件</a>
                  </div>
                  <div class="evidence-group-actions">
                    <el-button v-if="canRetry" size="small" type="primary" plain
                      :disabled="['queued', 'running'].includes(group.latest.status)"
                      @click="retryEvidence(group.kind)">{{ group.kind === "opencorporates_officer" ? "重新采集 Officers" : "重试" + group.label }}</el-button>
                    <label v-if="canManual" class="evidence-upload">人工补图
                      <input type="file" accept=".png,.jpg,.jpeg" hidden
                        @change="uploadEvidence(group.kind, $event)" />
                    </label>
                    <el-button v-if="canReview" size="small" link @click="noteEvidence(group.latest.id, group.latest.note)">备注</el-button>
                    <el-button v-if="canInvalidate" size="small" link :type="group.latest.invalid ? 'success' : 'danger'"
                      @click="invalidateEvidence(group.latest.id, !group.latest.invalid)">
                      {{ group.latest.invalid ? "恢复" : "标无效" }}
                    </el-button>
                    <el-button v-if="group.history.length > 1" size="small" link
                      @click="toggleEvidenceHistory(group.kind)">
                      {{ evidenceHistory.has(group.kind) ? "收起历史" : "历史 " + group.history.length }}
                    </el-button>
                  </div>
                  <ol v-if="evidenceHistory.has(group.kind)" class="evidence-history">
                    <li v-for="version in group.history" :key="version.id">
                      #{{ version.id }} · {{ batchStatusLabel(evidenceDisplayStatus(version)) }} ·
                      {{ version.captured_at ? formatDateTime(evidenceTime(version.captured_at)) : "—" }}
                      <a v-if="version.url" :href="version.url" target="_blank" rel="noopener">URL</a>
                      <a v-if="version.document_id" :href="documentFilePath(version.document_id)"
                        target="_blank" rel="noopener">证据</a>
                    </li>
                  </ol>
                </template>
                <template v-else>
                  <div class="evidence-group-actions">
                    <el-button v-if="canRetry" size="small" type="primary" plain :disabled="evidence?.active_status === 'running'"
                      @click="retryEvidence(group.kind)">{{ group.kind === "opencorporates_officer" ? "重新采集 Officers" : "重试" + group.label }}</el-button>
                    <label v-if="canManual" class="evidence-upload">人工补图
                      <input type="file" accept=".png,.jpg,.jpeg" hidden @change="uploadEvidence(group.kind, $event)" />
                    </label>
                  </div>
                </template>
              </article>
            </div>
          </section>
          <div class="address-evidence">
            <article v-for="evidence in selectedEvidence" :key="evidence.document_id + evidence.field_key">
              <h3>{{ evidence === selected.ein ? "EIN 税号信地址" : "登记材料主要办公地址" }}</h3>
              <p>{{ evidence.value }}<small v-if="evidence.confidence"> · 评分 {{ evidence.confidence }}</small></p>
              <div class="address-image">
                <img :src="pageImage(evidence)" :alt="evidence.value" />
                <i v-if="evidence.bbox" :style="boxStyle(evidence)" />
              </div>
              <a :href="documentFilePath(evidence.document_id)" target="_blank" rel="noopener">打开完整原件</a>
            </article>
          </div>
          <form class="address-review-form" @submit.prevent="save">
            <el-radio-group v-model="form.status">
              <el-radio-button value="same">同址</el-radio-button><el-radio-button value="different">明确不同</el-radio-button><el-radio-button value="pending">待补</el-radio-button>
            </el-radio-group>
            <el-input v-model="form.reason" type="textarea" :rows="3" maxlength="500" show-word-limit placeholder="填写中文原因" />
            <el-button v-if="canReview" type="primary" native-type="submit" :loading="saving" :disabled="form.reason.trim().length < 5">保存人工结论</el-button>
            <small v-if="selected.item.manual_external_receipt_id">最近人工结论引用了外部回执 #{{ selected.item.manual_external_receipt_id }}</small>
            <small v-if="selected.item.updated_at">上次保存 {{ formatDateTime(selected.item.updated_at) }}</small>
          </form>
        </template>
      </section>
    </div>
    <el-dialog v-model="stopOpen" title="停止采集" width="min(460px, 92vw)" :show-close="!stopBusy"
      :close-on-click-modal="false" :close-on-press-escape="!stopBusy">
      <el-select v-model="stopChoice" aria-label="停止范围" placeholder="请选择要停止的批次" :disabled="stopBusy">
        <el-option v-for="option in stopOptions" :key="option.key" :label="option.label" :value="option.key" />
      </el-select>
      <p v-if="stopTarget && stopTarget.ids.length > 1" class="stop-batch-ids">
        {{ stopTarget.ids.map(id => "#" + id).join("、") }}
      </p>
      <p>停止所选批次中所有未完成的档案，保留已保存的证据。已发出的站点请求可能稍后结束。</p>
      <p v-if="autoEnabled">自动采集仍会接收新任务。如需停止自动入队，请另行关闭自动采集。</p>
      <template #footer>
        <el-button :disabled="stopBusy" @click="stopOpen = false">返回</el-button>
        <el-button type="danger" :disabled="!stopTarget" :loading="stopBusy" @click="stopCollection">确认停止</el-button>
      </template>
    </el-dialog>
    <el-dialog v-model="previewOpen" title="确认批量外部核验" width="560px">
      <template v-if="preview">
        <el-descriptions :column="2" border>
          <el-descriptions-item label="本次档案">{{ preview.cases }}</el-descriptions-item>
          <el-descriptions-item label="缓存命中">{{ preview.cached }}</el-descriptions-item>
          <el-descriptions-item label="预计外部调用">{{ preview.calls }}</el-descriptions-item>
          <el-descriptions-item label="今日剩余额度">{{ preview.remaining }}</el-descriptions-item>
          <el-descriptions-item v-if="preview.unsupported" label="范围外/不可访问" :span="2">{{ preview.unsupported }}</el-descriptions-item>
        </el-descriptions>
        <p class="preview-note">外部调用只发送公司地址字段；查询地址取主要办公地址，缺失时才取通讯地址。单档最多 2 次，每批最多 20 次。</p>
        <p v-if="preview.calls > 20" class="address-missing">本批超过 20 次的部分会在预算处暂停，可继续下一次批量。</p>
      </template>
      <template #footer>
        <el-button @click="previewOpen = false">返回核对</el-button>
        <el-button type="primary" :loading="batchBusy" @click="createBatch">确认发起 {{ preview?.calls || 0 }} 次调用</el-button>
      </template>
    </el-dialog>
    <el-dialog v-model="batchOpen" title="批量外部核验" width="760px" @closed="batch = null">
      <template v-if="batch">
        <div class="batch-summary">
          <strong>{{ batch.status === "paused" ? "已暂停" : batch.status === "cancelled" ? "已取消" : batch.status === "succeeded" ? "已结束" : "核验中" }}</strong>
          <span>进度 {{ batch.completed }} / {{ batch.total }} · 外部调用 {{ batch.calls }}</span>
        </div>
        <p v-if="batch.pause_reason" class="address-missing">{{ batch.pause_reason }}</p>
        <el-progress :percentage="batch.total ? Math.round(batch.completed / batch.total * 100) : 0" />
        <el-table :data="batch.items" height="330">
          <el-table-column prop="case_no" label="档案" min-width="170" />
          <el-table-column label="状态" width="100">
            <template #default="{ row }">
              <el-tag :type="row.status === 'succeeded' ? 'success' : row.status === 'failed' ? 'danger' : 'warning'">
                {{ batchStatusLabel(row.status) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="attempts" label="尝试" width="65" />
          <el-table-column prop="reason" label="结果/原因" min-width="170" />
          <el-table-column label="" width="70">
            <template #default="{ row }"><el-button link type="primary" @click="openBatchItem(row)">打开</el-button></template>
          </el-table-column>
        </el-table>
      </template>
      <template #footer>
        <el-button v-if="batch && ['queued', 'running'].includes(batch.status)" :loading="batchBusy" @click="batchCommand('pause')">暂停</el-button>
        <el-button v-if="batch?.status === 'paused'" :loading="batchBusy" @click="batchCommand('resume')">继续</el-button>
        <el-button v-if="batch && ['queued', 'running', 'paused'].includes(batch.status)" :loading="batchBusy" @click="batchCommand('cancel')">取消</el-button>
        <el-button @click="batchOpen = false">收起</el-button>
      </template>
    </el-dialog>
    <el-dialog v-model="evidencePreviewOpen" :title="controlReceipt ? '采集确认结果' : '确认三站地址证据采集'"
      width="min(760px, 94vw)">
      <template v-if="controlReceipt">
        <p>实际入队 {{ controlReceipt.results.filter(item => item.status === "started").length }} 档 ·
          跳过 {{ controlReceipt.results.filter(item => item.status === "skipped").length }} 档 ·
          失败 {{ controlReceipt.results.filter(item => item.status === "failed").length }} 档</p>
        <el-table :data="controlReceipt.results" max-height="360">
          <el-table-column prop="case_no" label="档号" min-width="130" />
          <el-table-column label="结果" min-width="100">
            <template #default="{ row }">
              {{ { started: "已启动", skipped: "跳过", failed: "失败" }[row.status as string] }}
              {{ row.batch_id ? "#" + row.batch_id : "" }}
            </template>
          </el-table-column>
          <el-table-column prop="reason" label="原因" min-width="170" />
        </el-table>
      </template>
      <template v-else-if="evidencePreview">
        <p>范围共 {{ evidencePreview.total }} 档，可采集 {{ evidencePreview.cases }} 档，
          预计跳过 {{ evidencePreview.unsupported }} 档。</p>
        <p v-if="evidencePreview.batch_sizes.length">
          预计 {{ evidencePreview.batch_sizes.length }} 批，每批档数 {{ evidencePreview.batch_sizes.join("、") }}。
          确认时重新检查每档状态。
        </p>
        <el-table :data="evidencePreview.entries" max-height="360">
          <el-table-column prop="case_no" label="档号" min-width="130" />
          <el-table-column label="预检结果" min-width="180">
            <template #default="{ row }">
              {{ row.message }}
              <template v-if="!row.eligible">
                <div v-for="location in candidateLocations(row)" :key="location">{{ location }}</div>
              </template>
            </template>
          </el-table-column>
        </el-table>
      </template>
      <template #footer>
        <el-button @click="evidencePreviewOpen = false">{{ controlReceipt ? "关闭" : "返回核对" }}</el-button>
        <el-button v-if="!controlReceipt" type="primary" :disabled="!evidencePreview?.cases"
          :loading="evidenceBatchBusy" @click="createEvidenceBatch">开始采集</el-button>
      </template>
    </el-dialog>
    <el-dialog v-model="evidenceBatchOpen" title="地址证据队列" width="760px" @closed="evidenceBatch = null">
      <template v-if="evidenceBatch">
        <div class="batch-summary">
          <strong>{{ batchStatusLabel(evidenceBatch.status) }}</strong>
          <span>进度 {{ evidenceBatch.completed }} / {{ evidenceBatch.total }} · 待复核 {{ evidenceBatch.needs_review }}</span>
        </div>
        <p v-if="evidenceBatch.pause_reason" class="address-missing">{{ evidenceBatch.pause_reason }}</p>
        <el-progress :percentage="evidenceBatch.total ? Math.round(evidenceBatch.completed / evidenceBatch.total * 100) : 0" />
        <el-table :data="evidenceBatch.items" height="300">
          <el-table-column prop="case_no" label="档案" min-width="160" />
          <el-table-column prop="id" label="任务号" width="95" />
          <el-table-column label="状态" width="110">
            <template #default="{ row }"><el-tag :type="row.status === 'succeeded' ? 'success' :
              row.status === 'failed' ? 'danger' : 'warning'">{{ batchStatusLabel(row.status) }}</el-tag></template>
          </el-table-column>
          <el-table-column prop="reason" label="原因" min-width="180" />
        </el-table>
      </template>
      <template #footer>
        <el-button v-if="evidenceBatch && ['queued', 'running'].includes(evidenceBatch.status)"
          :loading="evidenceBatchBusy" @click="evidenceBatchCommand('pause')">暂停</el-button>
        <el-button v-if="evidenceBatch?.status === 'needs_login'" link
          @click="showChallengeList">查看外站验证待办</el-button>
        <el-button v-if="evidenceBatch?.status === 'paused' && canCollect && evidenceBatch.origin !== 'backfill'" :disabled="workerMaintenance"
          :loading="evidenceBatchBusy" type="primary" @click="continueRemaining(evidenceBatch.id)">继续剩余档案</el-button>
        <el-button v-if="canTakeover && evidenceBatch?.status === 'needs_network'" :loading="evidenceBatchBusy"
          :disabled="workerMaintenance" type="primary" @click="evidenceBatchCommand('resume')">出口已处理，继续批次</el-button>
        <el-button v-if="canCollect && evidenceBatch && !['succeeded', 'cancelled'].includes(evidenceBatch.status)"
          :loading="evidenceBatchBusy" @click="evidenceBatchCommand('cancel')">停止采集</el-button>
        <el-button @click="evidenceBatchOpen = false">收起</el-button>
      </template>
    </el-dialog>
    <el-dialog v-model="zoomOpen" title="地址证据大图" width="90vw" append-to-body>
      <img v-if="zoomDocumentId" class="evidence-zoom-image" :src="documentFilePath(zoomDocumentId)" alt="地址证据大图" />
    </el-dialog>
    <VerificationWindow v-if="viewer && canTakeover && viewer.task.challenge_id" :key="viewer.task.key"
      :token="viewer.token" :case-no="viewer.task.case_no" :item="viewer.task.itemId"
      :challenge="viewer.task.challenge_id" :busy="challengeBusy.has(viewer.task.key)"
      :receipt="challengeReceipts[viewer.task.key] || ''" @close="viewer = null"
      @resume="runChallenge(viewer.task, 'resume')" />
    <SmartySettingsDialog v-if="admin" v-model="settingsOpen" @saved="load" />
    <AddressAutoSettings v-if="admin" v-model="autoSettingsOpen" :readonly="!canAuto" @saved="handleAutoSettingsSaved" />
  </section>
</template>

<style scoped>
.smarty-delivery { display:block; width:100%; max-width:820px; height:auto; background:white; }
.address-pagination { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 8px; }
.address-page { display:grid; gap:14px; min-width:0; padding-bottom:20px }
.address-head,.address-title,.address-head-actions,.collection-summary,.address-counts {
  display:flex; align-items:center; gap:10px; flex-wrap:wrap;
}
.address-head { justify-content:space-between; padding:4px 2px 2px }
.address-title h1 { margin:0; font-size:24px }
.address-title span,.address-counts { font-size:13px; color:#58677c }
.collection-summary { position:sticky; top:0; z-index:12; padding:9px 14px; background:#edf4ff; color:#28496e; border-radius:8px; font-size:13px }
.stop-batch-ids { max-height:100px; overflow:auto; overflow-wrap:anywhere }
.collection-summary strong { color:#a04e0b }
.address-filters { display:grid; grid-template-columns:minmax(220px,1fr) 120px 190px auto auto; gap:8px; padding:10px; border:1px solid #e2e8f0; border-radius:10px; background:#f8fafc }
.address-filters .el-button { margin:0 }
.address-activity-panel { display:grid; gap:12px; min-width:0 }
.address-workspace { display:grid; grid-template-columns:minmax(340px,.78fr) minmax(0,1.22fr); gap:14px }
.address-list,.address-detail { padding:14px; min-height:0 }
.address-list { display:grid; grid-template-rows:640px auto; grid-template-columns:minmax(0,1fr) }
.address-detail { overflow-wrap:anywhere }
/* 仅在地址核验双栏模式下分配剩余高度。导航、筛选、批次提示的高度会随内容改变。 */
@media (min-width: 901px) {
  :global(.bond-layout:has(.address-page)) { height:100dvh; grid-template-rows:minmax(0,1fr) }
  :global(.bond-layout:has(.address-page) > .bond-sidebar) { overflow-y:auto }
  :global(.bond-main:has(.address-page)), :global(.bond-content:has(> .address-page)), .address-page {
    display:flex; flex-direction:column; min-height:0;
  }
  :global(.bond-content:has(> .address-page)) { width:100%; flex:1; padding-block:16px }
  .address-page { flex:1; padding-bottom:0 }
  .address-activity-panel { max-height:30dvh; overflow-y:auto; overscroll-behavior-y:contain }
  .address-workspace { flex:1; min-height:0; grid-template-rows:minmax(0,1fr) }
  .address-list { grid-template-rows:minmax(0,1fr) auto }
  .address-list :deep(.el-table__body-wrapper .el-scrollbar__wrap),
  .address-detail { overscroll-behavior-y:contain }
  .address-detail { overflow-y:auto; scrollbar-gutter:stable }
}
.address-list small,.address-detail small{display:block;color:#68717d}.address-detail>header{display:flex;justify-content:space-between;gap:12px;align-items:flex-start}.address-evidence{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin:10px 0}.address-evidence article{min-width:0}
 /* 归一化坐标相对于整页原图。容器随图像高度变化，避免竖版原件的留白偏移。 */
.address-image{position:relative;background:#eef1f5;overflow:hidden}
.address-image img{display:block;width:100%;height:auto}
.address-image i{position:absolute;box-sizing:border-box;pointer-events:none;border:2px solid #d94841;background:#d9484133}.address-error,.address-changed,.address-missing{background:#fff3df;border-left:3px solid #d98a20;padding:8px}.address-review-form{display:grid;gap:8px;border-top:1px solid #dfe3e8;padding-top:10px}.address-empty{padding:80px 20px;text-align:center;color:#68717d}.preview-note{color:#68717d}.batch-summary{display:flex;justify-content:space-between;margin-bottom:10px}@media(max-width:900px){.address-head{align-items:start;flex-direction:column}.address-filters{grid-template-columns:1fr 1fr}.address-workspace{grid-template-columns:1fr}.address-evidence{grid-template-columns:1fr}}
.smarty-box{display:grid;gap:8px;border:1px solid #d9e0e8;border-radius:6px;padding:10px;margin:10px 0}.smarty-box h3{margin:0}.smarty-box label{display:grid;gap:4px}.smarty-actions{display:flex;align-items:center;gap:8px}.smarty-checks{display:grid;gap:5px;margin:0}.smarty-checks div{display:grid;grid-template-columns:180px 1fr;gap:8px}.smarty-checks dt,.smarty-checks dd{margin:0}
.evidence-box{display:grid;gap:12px;border:1px solid #d9e0e8;border-radius:10px;padding:14px;margin:10px 0;scroll-margin-top:12px;background:#fff}.evidence-heading{display:flex;justify-content:space-between;gap:16px}.evidence-heading h3,.evidence-heading small{margin:0}.evidence-heading strong{display:block;margin:4px 0;font-size:16px;color:#263442;overflow-wrap:anywhere}.evidence-session{display:flex;align-items:center;gap:6px;flex-wrap:wrap;justify-content:flex-end}.evidence-progress{display:grid;grid-template-columns:minmax(180px,1fr) auto auto;align-items:center;gap:12px;padding:9px 11px;background:#f5f7fa;border-radius:7px;font-size:12px;color:#596574}.evidence-actions{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.evidence-actions span{color:#68717d;font-size:12px;flex:1 1 260px}.evidence-loading{min-height:80px;display:grid;place-items:center;background:#eef1f5}.evidence-groups{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.evidence-group{display:flex;flex-direction:column;gap:7px;border:1px solid #e1e5ea;border-radius:8px;padding:11px;min-width:0}.evidence-group header{display:flex;justify-content:space-between;align-items:flex-start;gap:8px}.evidence-group header strong{overflow-wrap:anywhere}.evidence-image-frame{display:grid;place-items:center;width:100%;aspect-ratio:16/10;max-height:min(72vh,760px);overflow:hidden;border:0;border-radius:5px;background:#eef1f5;padding:0}.evidence-image-frame img{width:100%;height:100%;object-fit:contain}.evidence-placeholder{color:#68717d;font-size:13px}.evidence-result{font-weight:600;margin:0}.evidence-group-actions{display:flex;gap:4px;align-items:center;flex-wrap:wrap}.evidence-upload{display:inline-flex;padding:5px 11px;border:1px solid #dcdfe6;border-radius:4px;cursor:pointer;font-size:12px}.evidence-links{display:flex;gap:10px;flex-wrap:wrap}.evidence-note{background:#eef5ff;padding:5px}.evidence-history{max-height:160px;overflow:auto;font-size:12px;padding-left:20px}.evidence-zoom-image{display:block;max-width:100%;max-height:82vh;margin:auto;object-fit:contain}
@media(max-width:1180px){.evidence-groups{grid-template-columns:1fr}}
@media(min-width:901px) and (max-width:1250px){
  .address-workspace { grid-template-columns:minmax(295px, 40%) minmax(0,1fr) }
  .evidence-progress,.smarty-checks div { grid-template-columns:minmax(0,1fr) }
  .evidence-heading { flex-wrap:wrap }
  .subject-facts { grid-template-columns:1fr 1fr }
  .address-filters { grid-template-columns:minmax(0,1fr) 110px 150px auto auto }
}
@media(max-width:900px){.address-workspace{height:auto;min-height:0;overflow:visible}.address-list,.address-detail{position:static;height:auto;min-height:0;max-height:none;overflow:visible}.evidence-heading{flex-direction:column}.evidence-session{justify-content:flex-start}.evidence-progress{grid-template-columns:1fr}.evidence-actions{align-items:flex-start;flex-direction:column}.evidence-image-frame{max-height:60vh}}
.evidence-tone-bar{height:5px;border-radius:999px;background:#7a8b9d}.evidence-tone-bar.is-success{background:#2da44e}.evidence-tone-bar.is-warning{background:#d98a20}.evidence-tone-bar.is-danger{background:#d94841}.evidence-tone-bar.is-primary{background:#3f7fbf}
.evidence-count{margin:0;font-weight:600}.evidence-candidates{margin:0;padding-left:20px;font-size:12px;color:#4b5563}
.subject-verification{display:grid;gap:10px;padding:12px;border:1px solid #c8d2df;border-radius:8px;background:#f8fafc}.subject-verification>header{display:flex;justify-content:space-between;gap:12px}.subject-verification h4{margin:0}.subject-facts{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px}.subject-facts>div{display:grid;gap:4px;padding:9px;border:1px solid #dfe5ec;border-radius:6px;background:white}.subject-facts span,.subject-linkage{color:#64748b;font-size:13px}.subject-facts strong{font-size:17px}.subject-linkage{display:flex;gap:8px 16px;flex-wrap:wrap}.subject-reasons{margin:0;padding-left:20px;color:#b4232c}
@media(max-width:900px){.subject-facts{grid-template-columns:1fr 1fr}}
.address-live-status{display:grid;gap:8px;padding:12px 14px;border:1px solid #c9d4e2;border-radius:10px;background:rgba(248,250,252,.97);box-shadow:0 6px 20px rgba(31,45,61,.12);backdrop-filter:blur(8px)}
.live-status-primary,.live-status-counts{display:flex;align-items:center;gap:10px 18px;flex-wrap:wrap;min-width:0}.live-status-primary span{color:#3f4c5c;font-size:13px}.live-status-counts span{padding-right:14px;border-right:1px solid #dbe2ea;color:#637083;font-size:12px}.live-status-counts span:last-child{border-right:0}.live-status-counts strong{color:#1f2d3d;font-size:14px}
.active-batches{padding:12px}.active-batches>header{display:flex;align-items:center;justify-content:space-between;gap:12px}.active-batches h2{margin:0;font-size:17px}.active-batches header small{display:block;color:#68717d}.active-batch-list{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:10px;margin-top:10px}.active-batch-card{display:grid;gap:5px;min-width:0;padding:10px;border:1px solid #dfe6ee;border-radius:8px;background:#fff}.active-batch-card p{margin:0;color:#526071;font-size:13px}.active-batch-heading{display:flex;align-items:center;justify-content:space-between;gap:8px}.active-batch-time{color:#8491a1!important;font-size:11px!important}.active-batches-empty{margin:8px 0 0;color:#68717d}.station-row{display:flex;gap:5px;flex-wrap:wrap}.station-chip{padding:3px 7px;border-radius:999px;background:#eef1f5;color:#5d6978;font-size:11px}.station-chip.is-succeeded{background:#e7f6ec;color:#18773a}.station-chip.is-needs_review,.station-chip.is-needs_login{background:#fff3df;color:#996315}.station-chip.is-failed,.station-chip.is-needs_network{background:#fdeaea;color:#a32929}.row-task-label{color:#3f6f9f!important}.row-preflight-failure{color:#b4232c!important;margin-top:3px}
@media(max-width:700px){.address-live-status{padding:9px}.live-status-primary,.live-status-counts{gap:6px 10px;overflow-wrap:anywhere}.live-status-counts span{padding-right:8px}.active-batch-list{grid-template-columns:1fr}.active-batches>header{align-items:flex-start;flex-direction:column}.address-filters .el-select{grid-column:1/-1}}
.street-options{display:grid;grid-template-columns:repeat(auto-fit,minmax(165px,1fr));gap:12px;margin-top:10px}
.street-options>div{display:flex;flex-direction:column;gap:6px;align-items:flex-start}
.street-options button[type=button]:has(img){padding:0;border:none;background:none;cursor:zoom-in}
.street-options img{display:block;width:100%;aspect-ratio:16/10;object-fit:contain;background:#eef2f6}
</style>
