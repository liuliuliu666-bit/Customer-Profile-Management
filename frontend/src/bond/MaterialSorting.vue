<script setup lang="ts">
// 材料分拣入口：从当前清单选择目录并写入，成功后登记导出回执。
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { formatDateTime } from "./contract";
import { api, session } from "./session";
import { pickerMaterials, type MaterialSelection } from "./material-selection";
import MaterialDropArea from "./MaterialDropArea.vue";
import SortingEvidence from "./SortingEvidence.vue";
import { sortingCapability, sortingReason, sortingReviewStageLabels, sortingStatusLabels, type SortingBatch, type SortingDocument,
  type SortingGroup, type SortingStatus, type SortingSummary } from "./sorting-types";
import { directoryPicker, saveSorting } from "./sorting-delivery";

const demo = import.meta.env.VITE_BOND_DEMO === "1";
const acceptance = import.meta.env.VITE_BOND_LOCAL_RECOGNITION === "acceptance";
const route = useRoute();
const router = useRouter();
const folder = ref<HTMLInputElement>();
const loose = ref<HTMLInputElement>();
const files = shallowRef<MaterialSelection["entries"]>([]);
const selectionInfo = ref("");
const list = shallowRef<SortingSummary[]>([]);
const batch = shallowRef<SortingBatch>();
const filter = ref<"all" | "exceptions" | "held" | SortingStatus>("all");
const reading = ref(false);
const uploading = ref("");
const busy = ref(false);
const error = ref("");
const actionError = ref("");
const evidence = shallowRef<SortingDocument>();
const deliveryMessage = ref("");
let selectionBatch: string | undefined;
let task: AbortController | undefined;
let query: AbortController | undefined;
let historyQuery: AbortController | undefined;
let poll: ReturnType<typeof setTimeout> | undefined;
const names = computed(() => new Map(batch.value?.groups.map(group => [group.id, group.name])));
const onHold = (doc: SortingDocument) => !!doc.group && !!(doc.blocks?.length || doc.hard?.length);
const documents = computed(() => (batch.value?.documents ?? []).filter(doc => filter.value === "all" ||
  filter.value === doc.status || (filter.value === "held" && onHold(doc)) ||
  (filter.value === "exceptions" && ["pending", "failed"].includes(doc.status))));
const documentsById = computed(() => new Map(batch.value?.documents.map(doc => [doc.id, doc])));
const labels: Record<string, string> = { ein_notice: "税号信", articles: "公司章程", registration: "公司登记",
  statement: "信息申报表", application_notice: "申请通知书", license: "驾照", passport: "护照", other: "待分类",
  identity_uncertain: "证件待分类", person_photo: "法人照片", contact_note: "联系方式", credit_report: "法人信誉报告",
  customs_bond: "海关保证书", customs_bond_application: "海关保证书申请", residence_card: "永久居民卡",
  identity_photo: "证件照片",
  operating_agreement: "公司经营协议", entity_status_certificate: "公司状态证明", bank_statement: "银行对账单",
  bylaws: "公司章程细则", meeting_minutes: "会议记录", stock_certificate: "股票证书",
  register_of_directors: "董事登记册", register_of_shareholders: "股东登记册",
  company_secretary_card: "公司秘书卡", certified_copy: "核证副本",
  certificate_of_incumbency: "在职证明", power_of_attorney: "授权委托书",
  annual_report: "年度报告", tax_return: "税务申报表",
  license_back: "法人驾照反面", ssn_record: "ssn", search_capture: "查重", property_info: "房产信息",
  street_view: "地址街景", image_unclassified: "图片 · 正文不足" };
const batchLabels = { uploading: "接收材料", scanning: "本地识别与归属", ready: "可复核", failed: "扫描失败" };

function failureMessage(value: unknown) {
  return value instanceof Error ? value.message : "操作失败，请重试";
}

function select(selection: MaterialSelection) {
  if (busy.value || demo) return;
  error.value = "";
  selectionBatch = undefined;
  files.value = [...selection.entries].sort((a, b) => a.path.localeCompare(b.path, "zh-CN", { numeric: true }));
  selectionInfo.value = selection.excluded.length ? `${selection.excluded.length} 个空目录未计入文件数。` : "";
  if (!files.value.length) error.value = "所选目录没有文件";
}

function picked(event: Event) {
  const input = event.target as HTMLInputElement;
  const pickedFiles = Array.from(input.files ?? []);
  input.value = "";
  if (pickedFiles.length) select(pickerMaterials(pickedFiles));
}

function apply(result: SortingBatch) {
  batch.value = result;
  clearTimeout(poll);
  if (result.status === "scanning") poll = setTimeout(() => void load(result.id), 900);
}

async function load(id: string) {
  clearTimeout(poll);
  query?.abort();
  const scope = new AbortController();
  query = scope;
  try {
    const result = await api.sortGet(id, scope.signal);
    if (!scope.signal.aborted) {
      apply(result.batch);
      if (result.batch.status !== "scanning") void loadHistory();
    }
  } catch (failure) {
    if (!scope.signal.aborted) error.value = failureMessage(failure);
  }
}

async function loadHistory() {
  historyQuery?.abort();
  const scope = new AbortController();
  historyQuery = scope;
  try {
    const result = await api.sortList(scope.signal);
    if (!scope.signal.aborted) list.value = result.items;
  } catch (failure) {
    if (!scope.signal.aborted) error.value = failureMessage(failure);
  }
}

function present(result: SortingBatch) {
  apply(result);
  void router.replace({ name: "sorting", query: { batch: result.id } });
  void loadHistory();
}

async function run(fn: (signal: AbortSignal) => Promise<void>, modal = false) {
  if (busy.value) return;
  const scope = new AbortController();
  task = scope;
  busy.value = true;
  const message = modal ? actionError : error;
  message.value = "";
  try {
    await fn(scope.signal);
  } catch (failure) {
    if (!scope.signal.aborted) message.value = failureMessage(failure);
  } finally {
    if (task === scope) {
      task = undefined;
      busy.value = false;
      uploading.value = "";
    }
  }
}

async function start() {
  await run(async signal => {
    if (demo) {
      const { batch: result } = await api.sortDemo(signal);
      if (!signal.aborted) present(result);
      return;
    }
    if (!files.value.length) return;
    const byPath = new Map(files.value.map(item => [item.path.replaceAll("\\", "/"), item.file]));
    if (byPath.size !== files.value.length) throw new Error("有材料的相对路径重复，请只选择一个混装目录或分别导入。");
    const result = selectionBatch
      ? await api.sortGet(selectionBatch, signal)
      : await api.sortCreate([...byPath].map(([path, file]) => ({ path, size: file.size })), signal);
    if (signal.aborted) return;
    selectionBatch = result.batch.id;
    present(result.batch);
    const pending = result.batch.documents.filter(doc => doc.status === "waiting");
    for (const [index, doc] of pending.entries()) {
      signal.throwIfAborted();
      const file = byPath.get(doc.path);
      if (!file) throw new Error("材料选择已变化，请重新选择创建批次");
      uploading.value = `正在接收 ${index + 1} / ${pending.length} 份 · ${doc.path}`;
      await api.sortFile(result.batch.id, doc.id, file, signal);
    }
    const started = await api.sortStart(result.batch.id, signal);
    if (!signal.aborted) {
      files.value = [];
      selectionBatch = undefined;
      selectionInfo.value = "";
      present(started.batch);
    }
  });
}

function openEvidence(doc: SortingDocument) {
  actionError.value = "";
  evidence.value = doc;
}

function showProof(group: SortingGroup) {
  const first = (group.anchors?.length ? group.anchors : group.proofs).find(id => documentsById.value.has(id));
  const document = first && documentsById.value.get(first);
  if (document) openEvidence(document);
}

function showEinEvidence(group: SortingGroup) {
  const first = (group.ein_evidence ?? []).find(item => documentsById.value.has(item.document_id));
  const document = first && documentsById.value.get(first.document_id);
  if (document) openEvidence(document);
}

function rescan(mode: "local" | "approved") {
  const id = batch.value?.id;
  if (!id) return;
  void run(async signal => {
    const result = await api.sortRescan(id, mode, signal);
    if (!signal.aborted) {
      filter.value = "all";
      present(result.batch);
    }
  });
}

function decide(body: object) {
  const id = batch.value?.id;
  if (!id) return;
  void run(async signal => {
    const result = await api.sortReview(id, body, signal);
    if (!signal.aborted) {
      apply(result.batch);
      evidence.value = undefined;
    }
  }, true);
}

function exportGroup(group: SortingGroup) {
  const current = batch.value;
  if (!current || busy.value) return;
  deliveryMessage.value = "";
  void run(async signal => {
    if (demo) {
      const input = { version: current.version, group: group.id };
      const { plan } = await api.sortPreview(current.id, input, signal);
      const result = await api.sortExport(current.id, { ...input, revision: plan.revision, confirmed: true }, signal);
      if (!signal.aborted) apply(result.batch);
      return;
    }
    let location: FileSystemDirectoryHandle | undefined;
    try {
      location = await directoryPicker();
    } catch (failure) {
      if (failure instanceof DOMException && failure.name === "AbortError") return;
      if (!(failure instanceof DOMException) || failure.name !== "SecurityError") throw failure;
    }
    const result = await saveSorting(current.id, group.id, current.version, location, signal);
    if (signal.aborted) return;
    if (result) apply(result);
    else deliveryMessage.value = "ZIP 已交给浏览器下载。请在下载列表核对；网页无法确认写入完成，批次保留未导出状态。";
  });
}

function download(group?: SortingGroup) {
  const id = batch.value?.id;
  if (!id) return;
  void run(async signal => {
    const response = group ? await api.sortManifest(id, group.id, signal) : await api.sortReconciliation(id, signal);
    const blob = await response.blob();
    if (signal.aborted) return;
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = group ? "manifest-" + (group.export?.folder || group.id) + ".json" : "sorting-review-" + id + ".json";
    anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
}

function chooseBatch(id: string) {
  void router.replace({ name: "sorting", query: { batch: id } });
}

function dispose() {
  clearTimeout(poll);
  task?.abort();
  query?.abort();
  historyQuery?.abort();
  files.value = [];
  evidence.value = undefined;
  deliveryMessage.value = "";
}

watch(() => route.query.batch, id => {
  if (typeof id !== "string" || !/^[a-f0-9]{32}$/.test(id) || batch.value?.id === id) return;
  clearTimeout(poll);
  task?.abort();
  files.value = [];
  evidence.value = undefined;
  deliveryMessage.value = "";
  batch.value = undefined;
  error.value = "";
  filter.value = "all";
  void load(id);
}, { immediate: true });
watch(() => session.state.epoch, dispose, { flush: "sync" });
onMounted(() => void loadHistory());
onBeforeUnmount(dispose);
</script>

<template>
  <section class="bond-sorting-page" aria-labelledby="sorting-heading">
    <header class="page-heading bond-sort-heading">
      <div><h1 id="sorting-heading">材料分拣</h1><p class="subtle">按正文证据分公司，核对归属后导出标准目录。</p></div>
      <el-tag :type="demo || acceptance ? 'warning' : 'success'">{{ demo ? "模拟结果" : acceptance ? "本地真实引擎 · 合成验收" : "本地真实分拣" }}</el-tag>
    </header>
    <section class="archive-card case-panel bond-sort-import">
      <div class="case-panel-title">
        <h2>导入混装材料</h2>
        <label v-if="list.length" class="bond-sort-history">查看已有批次
          <el-select :model-value="batch?.id" :disabled="busy" placeholder="选择一个批次" @change="chooseBatch">
            <el-option v-for="item in list" :key="item.id" :value="item.id"
              :label="formatDateTime(item.created) + ' · ' + item.counts.total + ' 份 · ' + batchLabels[item.status] +
                (item.mode === 'local' ? ' · 纯本地重跑' : item.mode === 'approved' ? ' · 获准补读' : '')" />
          </el-select>
        </label>
      </div>
      <div v-if="demo" class="bond-sort-demo">
        <p>5182 使用固定模拟结果。导出按钮展示回执，不在本机生成目录。</p>
        <el-button type="primary" :loading="busy" @click="start">载入模拟结果</el-button>
      </div>
      <template v-else>
        <MaterialDropArea :disabled="busy || reading" label="拖入一个混装文件夹或多份材料" picker-label="选择文件夹"
          hint="PDF、JPG、PNG、WebP、BMP、TIFF 和 TXT 在本机识别。格式不支持、空文件和重复材料会列在清单中。"
          @pick="folder?.click()" @selected="select" @error="error = $event" @reading="reading = $event">
          <input ref="folder" name="sorting-folder" type="file" webkitdirectory hidden @change="picked" />
          <input ref="loose" name="sorting-files" type="file" multiple hidden @change="picked" />
          <el-button native-type="button" :disabled="busy || reading" @click="loose?.click()">选择多份文件</el-button>
        </MaterialDropArea>
        <div v-if="files.length" class="bond-sort-selection" role="status">
          <span>{{ files.length }} 份待导入 {{ selectionInfo }}</span>
          <el-button type="primary" :loading="busy" @click="start">{{ selectionBatch ? "继续接收本批材料" : "导入并开始分拣" }}</el-button>
        </div>
      </template>
      <p v-if="uploading" class="subtle bond-sort-path" role="status">{{ uploading }}</p>
      <el-alert v-if="error" :title="error" type="warning" :closable="false" show-icon />
    </section>

    <template v-if="batch">
      <section class="archive-card case-panel">
        <div class="case-panel-title">
          <h2>本批对账 <small>{{ batchLabels[batch.status] }}</small></h2>
          <div class="bond-actions">
            <el-button v-if="!demo && (batch.status === 'ready' || batch.status === 'failed')" :disabled="busy" @click="rescan('local')">纯本地重跑</el-button>
            <el-button v-if="!demo && batch.status === 'ready' && batch.vision_available" :disabled="busy" @click="rescan('approved')">用获准脱敏页补读</el-button>
            <el-button v-if="batch.status === 'ready'" :disabled="busy" @click="download()">下载本批对账</el-button>
            <el-button :disabled="busy" @click="load(batch.id)">{{ batch.status === "scanning" ? "刷新进度" : "刷新本批" }}</el-button>
          </div>
        </div>
        <p v-if="batch.status === 'scanning'" role="status" class="subtle">正在本机读取材料并核对正文，完成后会自动刷新。</p>
        <p v-if="batch.status === 'uploading' && !files.length" class="subtle">本批接收未完成。可重新选择原目录创建批次。</p>
        <el-alert v-if="batch.error" :title="batch.error" type="warning" :closable="false" />
        <dl class="bond-sort-counts">
          <div><dt>导入总数</dt><dd>{{ batch.counts.total }}</dd></div>
          <div><dt>扫描文件</dt><dd>{{ batch.scanned }}</dd></div>
          <div><dt>已建议归属</dt><dd>{{ batch.counts.suggested }}</dd></div>
          <div><dt>人工确认</dt><dd>{{ batch.counts.confirmed }}</dd></div>
          <div><dt>归属待确认</dt><dd>{{ batch.counts.pending }}</dd></div>
          <div><dt>已归组但暂缓导出</dt><dd>{{ batch.assigned_blocked ?? batch.documents.filter(onHold).length }}</dd></div>
          <div><dt>已排除</dt><dd>{{ batch.counts.excluded }}</dd></div>
          <div><dt>识别失败</dt><dd>{{ batch.counts.failed }}</dd></div>
        </dl>
        <p class="subtle">版本 {{ batch.version }}<template v-if="batch.elapsed_ms != null"> · 扫描与分组 {{ (batch.elapsed_ms / 1000).toFixed(2) }} 秒</template>
          <template v-if="batch.vision"> · 外部调用 {{ batch.vision.external_calls }} 次</template>
          <template v-if="batch.vision?.elapsed_ms != null"> · 补读等待 {{ (batch.vision.elapsed_ms / 1000).toFixed(2) }} 秒</template>
          <template v-if="batch.vision?.documents_with_candidates"> · {{ batch.vision.documents_with_candidates }} 份获得补读候选</template>
        </p>
        <p v-if="batch.capabilities" class="subtle">本批运行能力 · PDF417 {{ sortingCapability(batch.capabilities.barcode) }} · 人物照片检测 {{ sortingCapability(batch.capabilities.portrait) }}</p>
      </section>

      <section v-if="batch.groups.length" class="archive-card case-panel">
        <div class="case-panel-title"><h2>公司分组与导出</h2></div>
        <p v-if="deliveryMessage" role="status" class="subtle">{{ deliveryMessage }}</p>
        <ul class="bond-sort-groups">
          <li v-for="group in batch.groups" :key="group.id">
            <div>
              <strong>{{ group.name }}</strong>
              <p class="subtle">{{ sortingReason(group.basis) }} · 已归组 {{ batch.documents.filter(doc => doc.group === group.id).length }} 份 · 暂缓 {{ batch.documents.filter(doc => doc.group === group.id && onHold(doc)).length }} 份</p>
              <p v-if="group.anchors?.length" class="subtle">主体依据 {{ group.anchors.length }} 份<template v-if="group.state"> · 登记州 {{ group.state }}</template></p>
              <p class="subtle">EIN 主体法定名：{{ group.ein_name || "未读出" }}<template v-if="group.ein_name_status === 'ok'"> · 用于导出目录</template></p>
              <p v-if="group.ein_name_status !== 'ok'" class="bond-sort-error">EIN 税号信未读出可用的完整公司法定名，核对主体证据后再按标准名称导出。</p>
              <p v-if="group.export" class="bond-sort-path"><strong>{{ demo ? "模拟已导出" : "已导出" }}</strong> · {{ group.export.path }} · {{ group.export.count }} 份</p>
            </div>
            <div class="bond-actions">
              <el-button v-if="group.proofs.length" link type="primary" :disabled="busy" @click="showProof(group)">查看主体依据</el-button>
              <el-button v-if="group.ein_name_status !== 'ok'" link type="warning" :disabled="busy || !group.ein_evidence?.length" @click="showEinEvidence(group)">查看 EIN 主体证据</el-button>
              <el-button v-if="group.export" link type="primary" :disabled="busy" @click="download(group)">下载清单</el-button>
              <el-button v-else plain type="primary" :disabled="busy || group.conflict || group.ein_name_status !== 'ok'" @click="exportGroup(group)">{{ demo ? "模拟导出" : "导出" }}</el-button>
            </div>
          </li>
        </ul>
      </section>

      <section class="archive-card case-panel">
        <div class="case-panel-title">
          <h2>材料清单 <small>{{ documents.length }} 份</small></h2>
          <label class="bond-sort-filter">去向
            <select v-model="filter"><option value="all">全部</option><option value="exceptions">归属例外</option><option value="held">已归组但暂缓导出</option>
              <option v-for="(label, value) in sortingStatusLabels" :key="value" :value="value">{{ label }}</option>
            </select>
          </label>
        </div>
        <el-table :data="documents" row-key="id" empty-text="此去向没有材料">
          <el-table-column label="材料" min-width="240" show-overflow-tooltip>
            <template #default="{ row }">{{ row.path }} <small class="subtle"> · {{ row.id }}</small></template>
          </el-table-column>
          <el-table-column label="类型" width="108">
            <template #default="{ row }">{{ labels[row.kind] || "—" }}</template>
          </el-table-column>
          <el-table-column label="去向与原因" min-width="245">
            <template #default="{ row }">
              <strong>{{ onHold(row) ? "已归组但暂缓导出" : row.kind === 'person_photo' && row.status === 'pending' ? '待关联' : row.status === 'pending' ? '归属待确认' : sortingStatusLabels[row.status as SortingStatus] }}</strong><span v-if="row.group"> · {{ names.get(row.group) }}</span>
              <div v-if="row.review_stage" class="subtle">{{ sortingReviewStageLabels[row.review_stage as keyof typeof sortingReviewStageLabels] }}</div>
              <div class="subtle">{{ row.review?.reason || sortingReason(row.association?.basis || row.reason) }}</div>
              <div v-if="row.candidates?.length" class="subtle">候选公司：{{ row.candidates.map((item: { name?: string | null; group: string }) => item.name || item.group).join("、") }}
                <el-button link type="primary" :disabled="busy" @click="openEvidence(row)">查看候选证据</el-button>
              </div>
              <div v-if="row.candidates?.length && row.status === 'pending'" class="subtle">缺失依据：{{ sortingReason(row.reason) }}</div>
              <div v-else-if="row.status === 'pending' || row.status === 'failed'" class="subtle">候选公司：无 · 缺失依据：{{ sortingReason(row.reason) }}</div>
              <div v-if="onHold(row)" class="subtle">{{ [...(row.hard || []), ...(row.blocks || [])].map(sortingReason).join("、") }}</div>
              <div v-if="row.date_blocks?.length" class="subtle">证件日期完整性：{{ row.date_blocks.map((item: string) => sortingReason(item)).join("、") }} · 人员归属：{{ row.group ? names.get(row.group) : '未归属' }}</div>
              <div v-else-if="row.kind === 'passport' || row.kind === 'license'" class="subtle">证件日期完整性：签发与到期已读出 · 人员归属：{{ row.group ? names.get(row.group) : '待确认' }}</div>
              <div v-if="row.barcode_status" class="subtle">PDF417 · {{ sortingCapability(row.barcode_status) }}</div>
              <div v-if="row.person" class="subtle">正文人员：{{ row.person.value }} · 原件定位见“核对证据”</div>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="124">
            <template #default="{ row }"><el-button v-if="batch.status === 'ready'" link type="primary" :disabled="busy" @click="openEvidence(row)">核对证据</el-button></template>
          </el-table-column>
        </el-table>
      </section>
    </template>

    <SortingEvidence v-if="evidence && batch" :key="evidence.id" :batch="batch" :document="evidence" :saving="busy" :error="actionError"
      @close="evidence = undefined" @review="decide" />

  </section>
</template>
