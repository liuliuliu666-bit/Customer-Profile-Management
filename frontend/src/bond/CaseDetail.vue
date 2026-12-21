<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { BondHttpError, type CaseDetail, type CaseDocument, type CaseField, type CaseFieldSource, type CaseUploadResult, can, caseListReturnPath, caseQuality, caseStatus, caseTypeLabel, documentFilePath, formatDateTime, isAdmin } from "./contract";
import { api, session } from "./session";
import DocumentViewer from "./DocumentViewer.vue";
import CaseMaterialForm from "./CaseMaterialForm.vue";
import CaseRecognitionPanel from "./CaseRecognitionPanel.vue";
import CaseFieldEditor from "./CaseFieldEditor.vue";
import CasePackagePanel from "./CasePackagePanel.vue";
import { localRecognition } from "./recognition-mode";
import { takeUpload, type UploadReceipt } from "./case-upload";
import { archiveFieldGroups, fieldConfidence } from "./archive-fields";
import { fieldSourceEntries, isDocumentImage, sourceLocation } from "./document-reader";
import { candidateGroupLabel, candidateReasonLabel } from "./candidate-review";

const props = defineProps<{ caseNo: string }>();
const route = useRoute();
const data = ref<CaseDetail | null>(null);
const phase = ref<"loading" | "ready" | "missing" | "error">("loading");
const error = ref("");
const refreshing = ref(false);
const append = ref(false);
const recognitionBusy = ref(false);
const receipt = ref<UploadReceipt>();
const sensitiveVisible = ref(true);
const editing = ref<CaseField>();
const fieldNotice = ref("");
const materialTypeError = ref("");
const changingMaterialType = ref(false);
const editingName = ref("");
const nameDraft = ref("");
const nameError = ref("");
const savingName = ref(false);
const pendingTypes = ["other", "identity_uncertain", "image_unclassified"];

function startRename(source: "document" | "sheet", id: number, name: string) {
  editingName.value = source + ":" + id;
  nameDraft.value = name;
  nameError.value = "";
}

async function saveName(source: "document" | "sheet", id: number) {
  if (savingName.value) return;
  const number = props.caseNo;
  savingName.value = true;
  nameError.value = "";
  try {
    const result = await api.renameCaseFile(number, source, id, nameDraft.value);
    if (props.caseNo === number) {
      applyDetail(result);
      editingName.value = "";
    }
  } catch (failure) {
    if (props.caseNo === number) nameError.value = failure instanceof Error ? failure.message : "无法重命名文件";
  } finally { savingName.value = false; }
}
const viewer = ref<InstanceType<typeof DocumentViewer>>();
const unavailableThumbnails = ref(new Set<number>());
const imageDocuments = computed(() => (data.value?.documents ?? []).filter(isDocumentImage));
const sheetImageLabels: Record<string, string> = {
  person_check: "法人公司查重", smarty: "smarty截图", street_view: "街景截图", duplicate_check: "查重截图"
};
const sheetImages = computed(() => data.value?.sheet_images ?? []);
function sheetImagePath(position: number) {
  return `/api/cases/${props.caseNo}/sheet-images/${position}`;
}

function openSheetImage(position: number) {
  window.open(sheetImagePath(position), "_blank", "noopener");
}

function downloadSheetImage(position: number, name: string) {
  const link = document.createElement("a");
  link.href = sheetImagePath(position);
  link.download = name;
  link.click();
  link.remove();
}
let active: AbortController | null = null;
const listPath = computed(() => caseListReturnPath(route.query.from, session.state.user, route.query.batch_id));
const listLabel = computed(() => route.query.from === "batch" ? "返回子档案" : "返回档案列表");
const canEdit = computed(() => can(session.state.user, "case.edit"));
const canPackage = computed(() => can(session.state.user, "case.package"));
const canCreate = computed(() => can(session.state.user, "case.create"));
const checkNames: Record<string, string> = { error: "错误", warn: "警告", info: "提示", pass: "通过" };
const classificationBasisLabels: Record<string, string> = {
  single_dominant_face: "单人近景", no_identity_signals: "无证件信号", short_background_text: "含少量背景文字",
  no_text: "无正文", explicit_filename: "明确命名", portrait_visual: "人像检测"
};
const personLinkLabels: Record<string, string> = {
  exact_person_match: "姓名与出生日期一致", fuzzy_person_match: "姓名 OCR 容错匹配",
  unique_case_identity: "本档唯一证件", dob_mismatch: "出生日期不一致", name_mismatch: "姓名不一致",
  identity_fields_missing: "证件姓名或出生日期缺失", ssn_person_record_missing: "SSN 未读出姓名与出生日期"
};
function classificationBasis(doc: CaseDocument) {
  return (doc.classification_basis || []).map(item => classificationBasisLabels[item] || item).join(" · ");
}
const documentOCRLabels = {
  processing_limit: "超出处理限制", unreadable: "文件损坏、加密或无法安全解码",
  ocr_failed: "本地 OCR 执行失败", original_changed: "原件缺失或摘要已变化",
  no_text: "OCR 无正文", no_fields: "读出文字，未提取到字段",
  review_required: "已定位字段，主体或来源待归属", fields_found: "已提取字段"
};
const groups = computed(() => archiveFieldGroups(data.value?.fields).map(group => ({
  ...group,
  rows: group.fields.map(field => ({
    field,
    confidence: fieldConfidence(field),
    sources: fieldSourceEntries(field.sources, data.value?.documents),
    rejectedSources: fieldSourceEntries(field.candidates?.filter(candidate => candidate.rejected)
      .flatMap(candidate => candidate.sources), data.value?.documents)
  }))
})));
const labels = computed(() => new Map((data.value?.fields ?? []).map(field => [field.key, field.label])));
const sensitiveKeys = computed(() => new Set(data.value?.fields?.filter(field => field.sensitive).map(field => field.key)));
const issues = computed(() => (data.value?.validations ?? []).filter(item => item.status !== "pass"));
const passed = computed(() => (data.value?.validations ?? []).filter(item => item.status === "pass"));
const heading = computed(() => data.value?.fields?.find(field => field.key === "company.name" && !field.sensitive)?.value
  || data.value?.case.company_name || data.value?.case.case_no || "档案详情");

async function classifyMaterial(doc: CaseDocument, change: Event | string) {
  const select = typeof change === "string" ? undefined : change.target as HTMLSelectElement;
  const kind = typeof change === "string" ? change : select?.value;
  if (!kind) return;
  const number = props.caseNo;
  changingMaterialType.value = true;
  materialTypeError.value = "";
  try {
    const updated = await api.setCaseMaterialType(number, doc.id, kind);
    if (props.caseNo === number) data.value = updated;
  } catch (failure) {
    if (select) select.value = pendingTypes.includes(doc.doc_type || "other") ? "" : doc.doc_type || "other";
    if (props.caseNo === number) materialTypeError.value = failure instanceof Error ? failure.message : "无法修正类型";
  } finally { changingMaterialType.value = false; }
}

function formatSize(bytes?: number) {
  if (bytes == null || !Number.isFinite(bytes)) return "—";
  if (bytes === 0) return "0 B";
  return bytes < 1024 * 1024 ? Math.max(1, Math.round(bytes / 1024)) + " KB" : (bytes / (1024 * 1024)).toFixed(1) + " MB";
}

async function load(reset = false) {
  active?.abort();
  const request = new AbortController();
  active = request;
  const epoch = session.state.epoch;
  const current = () => active === request && !request.signal.aborted && epoch === session.state.epoch;
  if (reset) {
    data.value = null;
    sensitiveVisible.value = true;
    editing.value = undefined;
    fieldNotice.value = "";
    append.value = route.query.append === "1";
    recognitionBusy.value = false;
    receipt.value = takeUpload(props.caseNo, epoch);
  }
  if (!data.value) phase.value = "loading";
  error.value = "";
  refreshing.value = true;
  try {
    const result = await api.caseDetail(props.caseNo, request.signal);
    if (!current()) return;
    if (!result?.case?.case_no) {
      throw new Error("BOND 后端缺少档案概要");
    }
    data.value = result;
    phase.value = "ready";
  } catch (failure) {
    if (!current()) return;
    if (failure instanceof BondHttpError && failure.status === 404) {
      data.value = null;
      phase.value = "missing";
      return;
    }
    error.value = failure instanceof Error ? failure.message : "暂时无法读取档案详情";
    if (!data.value) phase.value = "error";
  } finally {
    if (active === request) refreshing.value = false;
  }
}

function applyDetail(result: CaseDetail) {
  if (result.case.case_no !== props.caseNo) return;
  active?.abort();
  active = null;
  refreshing.value = false;
  error.value = "";
  data.value = result;
}

function uploaded(result: CaseUploadResult) {
  if (result.case.case_no !== props.caseNo) return;
  applyDetail(result);
  receipt.value = { upload: result.upload, job: result.job };
  append.value = false;
}

function openField(field: CaseField) {
  if (!field.kind || append.value || recognitionBusy.value) return;
  fieldNotice.value = "";
  editing.value = field;
}

function fieldSaved(result: CaseDetail) {
  if (!editing.value || result.case.case_no !== props.caseNo) return;
  fieldNotice.value = "「" + editing.value.label + "」已保存并重新校验";
  applyDetail(result);
  editing.value = undefined;
}

function validationMessage(item: NonNullable<CaseDetail["validations"]>[number]) {
  return !sensitiveVisible.value && item.field_key && sensitiveKeys.value.has(item.field_key)
    ? "敏感字段的校验详情已隐藏" : item.message;
}

function openFieldSource(doc: CaseDocument, source?: CaseFieldSource) {
  void viewer.value?.show(doc, "preview", source);
}

function openCandidateSource(source: CaseFieldSource) {
  const doc = data.value?.documents?.find(item => item.id === source.document_id);
  if (doc) openFieldSource(doc, source);
}

watch(() => props.caseNo, () => {
  unavailableThumbnails.value.clear();
  editingName.value = "";
  nameError.value = "";
  void load(true);
}, { immediate: true });
watch(() => session.state.epoch, () => active?.abort(), { flush: "sync" });
onBeforeUnmount(() => active?.abort());
</script>

<template>
  <section class="case-detail-page" aria-labelledby="case-detail-heading">
    <nav class="case-detail-nav" aria-label="档案详情导航">
      <router-link class="archive-detail-link" :to="listPath">{{ listLabel }}</router-link>
      <a v-if="phase === 'ready'" class="archive-detail-link" href="#case-source-files">查看原件</a>
      <el-button v-if="phase === 'ready'" :loading="refreshing" @click="load()">刷新</el-button>
    </nav>

    <div v-if="phase === 'loading'" class="archive-card case-state" role="status">正在读取档案详情</div>
    <div v-else-if="phase === 'missing'" class="archive-card case-state">
      <h1 id="case-detail-heading">档案不存在</h1>
      <p class="subtle">请核对档案编号，或从档案列表重新打开。</p>
    </div>
    <div v-else-if="phase === 'error'" class="archive-card case-state">
      <h1 id="case-detail-heading">无法读取档案详情</h1>
      <el-alert :title="error" type="error" :closable="false" show-icon />
      <el-button @click="load()">重试</el-button>
    </div>

    <template v-else-if="data">
      <header class="page-heading">
        <div>
          <h1 id="case-detail-heading">{{ heading }}</h1>
          <p class="subtle">{{ data.case.case_no }}</p>
        </div>
        <el-tag :type="(caseQuality(data.case.quality) || caseStatus(data.case.status)).type">{{ (caseQuality(data.case.quality) || caseStatus(data.case.status)).label }}</el-tag>
      </header>

      <el-alert v-if="error" class="bond-detail-refresh-error" :title="error" type="error" :closable="false" show-icon />
      <CaseRecognitionPanel :key="caseNo" :case-no="caseNo" :receipt="receipt" :upload-open="append || !!editing" :archived="data.case.status === 'archived'"
        @refresh="load()" @detail="applyDetail" @busy="recognitionBusy = $event" />

      <section class="archive-card case-panel">
        <h2>档案概要</h2>
        <dl class="case-overview">
          <div><dt>档案编号</dt><dd>{{ data.case.case_no }}</dd></div>
          <div><dt>注册州</dt><dd>{{ data.case.company_state || "—" }}</dd></div>
          <div v-if="data.address_check"><dt>地址核验</dt><dd>{{ data.address_check.conclusion_label || "已返回核验结果" }}</dd></div>
          <div><dt>公司类型</dt><dd>{{ caseTypeLabel(data.case.case_type) }}</dd></div>
          <div v-if="isAdmin(session.state.user)"><dt>归属用户</dt><dd>{{ data.case.owner_name || "未分配" }}</dd></div>
          <div><dt>档案日期</dt><dd>{{ data.case.archive_date || "—" }}</dd></div>
          <div><dt>批次序号</dt><dd>{{ data.case.batch_seq || "—" }}</dd></div>
          <div><dt>所属批次</dt><dd>
            <router-link v-if="data.case.batch_id" class="archive-detail-link"
                         :to="{ name: 'batch-archives', params: { batchId: String(data.case.batch_id) } }">
              {{ data.case.batch_name || `批次 #${data.case.batch_id}` }}
            </router-link>
            <span v-else>历史未分组档案</span>
          </dd></div>
          <div><dt>创建时间</dt><dd>{{ formatDateTime(data.case.created_at) }}</dd></div>
          <div><dt>更新时间</dt><dd>{{ formatDateTime(data.case.updated_at) }}</dd></div>
          <div><dt>正式入档时间</dt><dd>{{ formatDateTime(data.case.archived_at) }}</dd></div>
          <div><dt>必填完整度</dt><dd v-if="data.summary?.required_total">{{ data.summary.required_present ?? 0 }} / {{ data.summary.required_total }}</dd><dd v-else>—</dd></div>
          <div v-if="data.case.note" class="case-full-row"><dt>备注</dt><dd>{{ data.case.note }}</dd></div>
          <div v-if="data.agent_review" class="case-full-row">
            <dt>视觉补读</dt>
            <dd>
              调用 {{ data.agent_review.calls }} · 成功 {{ data.agent_review.success }} · 超时 {{ data.agent_review.timeout }}
              · 不可用 {{ data.agent_review.unavailable }} · 缓存 {{ data.agent_review.cache_hits }}
              · {{ data.agent_review.elapsed_ms }} ms
              <template v-if="data.agent_review.improved.length"> · 改善 {{ data.agent_review.improved.length }} 字段</template>
            </dd>
          </div>
        </dl>
      </section>

      <div class="case-review-grid">
        <section class="archive-card case-panel">
          <div class="case-panel-title">
            <h2>识别字段 <small>{{ groups.reduce((total, group) => total + group.populated, 0) }} 项有值</small></h2>
            <el-button v-if="data.fields?.some(field => field.sensitive && field.value)" size="small" @click="sensitiveVisible = !sensitiveVisible">
              {{ sensitiveVisible ? "隐藏敏感值" : "显示敏感值" }}
            </el-button>
          </div>
          <div v-if="fieldNotice" class="bond-field-notice" role="status">
            <span>{{ fieldNotice }}</span>
            <a class="archive-detail-link" href="#case-validation-heading">查看校验结果</a>
          </div>
          <div v-for="group in groups" :key="group.key" class="case-field-group">
            <header class="case-field-group-heading">
              <h3>{{ group.name }}</h3>
              <span class="subtle">{{ group.populated }} / {{ group.fields.length }} 项有值</span>
            </header>
            <dl class="case-field-list">
              <div v-for="{ field, confidence, sources, rejectedSources } in group.rows" :key="field.key" class="case-field-row">
                <div class="case-field-content">
                  <dt>
                    {{ field.label }}
                    <span v-if="field.required" class="case-field-required" aria-label="必填">*</span>
                    <el-tag v-if="field.status === 'conflict'" size="small" type="warning">来源冲突</el-tag>
                    <el-tag v-else-if="field.status === 'ownership_review'" size="small" type="warning">归属待核对</el-tag>
                    <el-tag v-else-if="field.status === 'low_confidence'" size="small" type="warning">低置信候选</el-tag>
                    <el-tag v-else-if="field.status === 'multiple_candidates'" size="small" type="warning">多候选竞争</el-tag>
                    <el-tag v-else-if="field.status === 'subject_mismatch'" size="small" type="warning">主体不一致</el-tag>
                    <el-tag v-else-if="field.status === 'unextracted'" size="small" type="info">规则未覆盖</el-tag>
                    <el-tag v-else-if="field.status === 'not_present'" size="small" type="info">材料明确无此值</el-tag>
                  </dt>
                  <dd :class="{ subtle: !field.value }">
                    {{ field.sensitive && field.value && !sensitiveVisible ? "••••••"
                      : field.value || (field.status === "not_present" ? "材料声明无此值" : "未识别") }}
                  </dd>
                  <dd v-if="sources.length" class="case-field-sources" aria-label="来源证据">
                    <template v-for="(source, index) in sources" :key="index">
                      <el-button v-if="source.document" link type="primary" @click="openFieldSource(source.document, source.evidence)">
                        {{ source.name }}{{ sourceLocation(source.evidence) ? " · " + sourceLocation(source.evidence) : "" }}
                      </el-button>
                      <span v-else>{{ source.name }}</span>
                    </template>
                  </dd>
                  <dd v-if="field.value && rejectedSources.length" class="case-field-sources" aria-label="未采纳候选原件">
                    <span>未采纳候选</span>
                    <template v-for="(source, index) in rejectedSources" :key="index">
                      <el-button v-if="source.document" link type="primary" @click="openFieldSource(source.document, source.evidence)">
                        {{ source.name }}{{ sourceLocation(source.evidence) ? " · " + sourceLocation(source.evidence) : "" }}
                      </el-button>
                      <span v-else>{{ source.name }}</span>
                    </template>
                  </dd>
                  <dd v-if="field.candidate_groups?.length" class="case-field-candidates" aria-label="主体候选分组">
                    <div v-for="(candidate, index) in field.candidate_groups" :key="candidate.group_key || candidate.value"
                      class="case-field-candidate" :class="{ 'is-rejected': candidate.rejected && !candidate.agent_recommended }">
                      <span><b>候选 {{ index + 1 }}：</b>{{ candidate.normalized_value || candidate.value }}</span>
                      <el-tag size="small" :type="candidate.agent_recommended ? 'success' : candidate.rejected ? 'danger' : 'primary'">
                        {{ candidateGroupLabel(candidate) }}
                      </el-tag>
                      <span v-if="candidate.variants && candidate.variants.length > 1" class="subtle">
                        已合并 {{ candidate.variants.length }} 个变体
                      </span>
                      <template v-for="(source, sourceIndex) in candidate.sources" :key="'candidate-' + sourceIndex">
                        <el-button link type="primary" @click="openCandidateSource(source)">
                          {{ source.filename || '原件' }}{{ sourceLocation(source) ? ' · ' + sourceLocation(source) : '' }}
                        </el-button>
                      </template>
                      <template v-if="candidate.rejected_sources?.length">
                        <span class="subtle">被拒来源</span>
                        <el-button v-for="(source, sourceIndex) in candidate.rejected_sources" :key="'rejected-' + sourceIndex"
                          link type="warning" @click="openCandidateSource(source)">
                          {{ source.filename || '原件' }}{{ sourceLocation(source) ? ' · ' + sourceLocation(source) : '' }}
                        </el-button>
                      </template>
                    </div>
                    <p v-if="field.agent_recommendation" class="subtle">
                      模型复核建议：{{ field.agent_recommendation.value }}（不自动写入）
                    </p>
                    <p v-for="(reason, index) in field.conflict_reasons" :key="reason.code + '-' + index"
                      class="case-field-conflict-reason">
                      <strong>{{ candidateReasonLabel(reason.code) }}</strong> · {{ reason.message }}
                    </p>
                  </dd>
                  <dd v-if="field.reason && field.status !== 'verified'" class="subtle">{{ field.reason }}</dd>
                </div>
                <div class="case-field-score subtle">
                  <template v-if="confidence.score != null">
                    <meter min="0" max="100" :value="confidence.score" :aria-label="field.label + ' ' + confidence.label"></meter>
                    {{ confidence.label }} {{ confidence.score }}%<template v-if="confidence.sources"> · {{ confidence.sources }} 份独立来源</template>
                  </template>
                  <span v-else-if="field.value || ['conflict', 'ownership_review', 'unextracted', 'not_present'].includes(field.status || '')">{{ confidence.label }}</span>
                  <small v-if="confidence.modelScore != null">提取置信度 {{ confidence.modelScore }}%</small>
                </div>
                <el-button v-if="field.kind && canEdit" type="primary" link :data-field-key="field.key" :aria-label="'编辑' + field.label"
                  :disabled="append || recognitionBusy || !!editing" @click="openField(field)">编辑</el-button>
              </div>
            </dl>
          </div>
        </section>
        <aside id="case-source-files" aria-label="原件证据">
          <section v-if="imageDocuments.length" class="archive-card case-panel" aria-labelledby="case-images-heading">
            <h2 id="case-images-heading">源文件图片</h2>
            <ul class="case-image-gallery">
              <li v-for="doc in imageDocuments" :key="doc.id">
                <button v-if="!unavailableThumbnails.has(doc.id)" type="button" class="case-document-thumbnail"
                  :aria-label="'放大预览：' + doc.filename" @click="viewer?.show(doc, 'preview')">
                  <img :src="documentFilePath(doc.id)" alt="" loading="lazy" decoding="async"
                    @error="unavailableThumbnails.add(doc.id)" />
                </button>
                <div v-else class="case-document-thumbnail-unavailable subtle">缩略图不可用</div>
                <span class="case-image-name" :title="doc.filename">{{ doc.filename }}</span>
              </li>
            </ul>
          </section>
          <section v-if="sheetImages.length" class="archive-card case-panel" aria-labelledby="case-sheet-heading">
            <h2 id="case-sheet-heading">公司地址表截图 <small>{{ sheetImages.length }} 张</small></h2>
            <p class="subtle">来自「99公司地址」表格中该公司行的核查截图，导出材料包时同步携带。</p>
            <ul class="case-image-gallery">
              <li v-for="image in sheetImages" :key="image.position">
                <a class="case-document-thumbnail" :href="sheetImagePath(image.position)" target="_blank" rel="noopener"
                  :aria-label="'打开大图：' + (sheetImageLabels[image.kind] || image.kind)">
                  <img :src="sheetImagePath(image.position)" :alt="sheetImageLabels[image.kind] || image.kind"
                    loading="lazy" decoding="async" />
                </a>
                <span class="case-image-name">{{ sheetImageLabels[image.kind] || image.kind }}</span>
              </li>
            </ul>
          </section>
          <section class="archive-card case-panel">
            <div class="case-panel-title">
              <h2>源文件 <small>{{ (data.documents?.length || 0) + sheetImages.length }} 份<template v-if="sheetImages.length">（含公司地址表截图 {{ sheetImages.length }} 张）</template></small></h2>
              <CasePackagePanel v-if="localRecognition && canPackage" :key="caseNo" :case-no="caseNo" :types="data.meta?.doc_types" />
              <el-button v-if="!append && canCreate" type="primary" plain :disabled="recognitionBusy || !!editing" @click="append = true">追加材料</el-button>
            </div>
            <CaseMaterialForm v-if="append" :key="caseNo" class="bond-append-form" :target="caseNo" @completed="uploaded" @cancel="append = false" />
            <div v-if="data.case.materials" class="case-material-alerts" aria-live="polite">
              <p v-if="data.case.materials.state === 'processing'" class="case-material-alert is-processing">正在识别，结束后自动复查材料。</p>
              <template v-else>
                <p v-if="data.case.materials.missing.length" class="case-material-alert is-missing">缺 {{ data.case.materials.missing.join('、') }}</p>
                <p v-if="data.case.materials.review.length" class="case-material-alert is-review">{{ data.case.materials.review.join('、') }}</p>
                <p v-if="data.case.materials.unclassified" class="case-material-alert is-unclassified">{{ data.case.materials.unclassified }} 份材料类型待确认，仍会随包导出。</p>
                <p v-if="data.case.materials.auto_archive" class="case-material-archive-state">
                  <el-tag v-if="data.case.materials.auto_archive.state === 'ready'" class="case-material-archive-tag" type="success" effect="dark">可自动归档</el-tag>
                  <el-tag v-else-if="data.case.materials.auto_archive.state === 'blocked'" class="case-material-archive-tag" type="danger" effect="dark">自动归档阻断</el-tag>
                  <el-tag v-else-if="data.case.materials.auto_archive.state === 'review'" class="case-material-archive-tag" type="warning" effect="dark">自动归档前需复核</el-tag>
                </p>
              </template>
            </div>
            <DocumentViewer :key="caseNo" ref="viewer" :documents="data.documents || []" />
            <p v-if="materialTypeError" role="alert">{{ materialTypeError }}</p>
            <p v-if="nameError" role="alert">{{ nameError }}</p>
            <p v-if="!data.documents?.length && !sheetImages.length" class="subtle">暂无源文件</p>
              <ul v-else class="case-source-list">
                <li v-for="image in sheetImages" :key="'sheet-' + image.position">
                  <div class="case-file-heading">
                    <strong>{{ image.display_name || (sheetImageLabels[image.kind] || image.kind) + ".png" }}</strong>
                    <el-button v-if="canEdit && localRecognition" link type="primary"
                      :aria-label="'重命名 ' + (image.display_name || (sheetImageLabels[image.kind] || image.kind) + '.png')"
                      @click="startRename('sheet', image.position, image.display_name || (sheetImageLabels[image.kind] || image.kind) + '.png')">重命名</el-button>
                  </div>
                  <form v-if="editingName === 'sheet:' + image.position" class="case-file-rename" @submit.prevent="saveName('sheet', image.position)">
                    <input v-model="nameDraft" aria-label="新文件名" maxlength="255" :disabled="savingName" />
                    <el-button native-type="submit" type="primary" size="small" :loading="savingName">保存</el-button>
                    <el-button size="small" :disabled="savingName" @click="editingName = ''; nameError = ''">取消</el-button>
                  </form>
                  <small class="subtle">公司地址表截图 · 主档案 · 随材料包同步导出</small>
                  <div class="case-document-actions">
                    <el-button link type="primary" @click="openSheetImage(image.position)">预览</el-button>
                    <el-button link type="primary" @click="downloadSheetImage(image.position, image.display_name || (sheetImageLabels[image.kind] || image.kind) + '.png')">下载</el-button>
                  </div>
                </li>
                <li v-for="doc in data.documents" :key="doc.id">
                  <div class="case-file-heading">
                    <strong>{{ doc.display_name || doc.filename }}</strong>
                    <el-button v-if="canEdit && localRecognition" link type="primary"
                      :aria-label="'重命名 ' + (doc.display_name || doc.filename)"
                      @click="startRename('document', doc.id, doc.display_name || doc.filename)">重命名</el-button>
                  </div>
                  <form v-if="editingName === 'document:' + doc.id" class="case-file-rename" @submit.prevent="saveName('document', doc.id)">
                    <input v-model="nameDraft" aria-label="新文件名" maxlength="255" :disabled="savingName" />
                    <el-button native-type="submit" type="primary" size="small" :loading="savingName">保存</el-button>
                    <el-button size="small" :disabled="savingName" @click="editingName = ''; nameError = ''">取消</el-button>
                  </form>
                  <small class="subtle">
                    {{ data.meta?.doc_types?.[doc.doc_type || ""] || doc.doc_type || "未分类" }}
                    · {{ doc.role === "witness" ? "见证人" : doc.role === "primary" ? "主档案" : doc.role || "—" }}
                    · {{ formatSize(doc.size) }}
                    <template v-if="doc.page_count"> · {{ doc.page_count }} 页</template>
                  </small>
                  <small v-if="doc.engine || doc.created_at" class="subtle">
                    {{ [doc.engine, doc.created_at && formatDateTime(doc.created_at)].filter(Boolean).join(" · ") }}
                  </small>
                  <small v-if="doc.ocr_status" class="subtle">{{ documentOCRLabels[doc.ocr_status] }}</small>
                  <small v-if="doc.classification_confidence != null" class="subtle">
                    自动分类 {{ Math.round(doc.classification_confidence * 100) }}%
                    <template v-if="classificationBasis(doc)"> · {{ classificationBasis(doc) }}</template>
                  </small>
                  <small v-if="doc.person_link_basis" class="subtle">
                    人员归属：{{ personLinkLabels[doc.person_link_basis] || doc.person_link_basis }}
                    <template v-if="doc.person_link_confidence != null">（{{ Math.round(doc.person_link_confidence * 100) }}%）</template>
                  </small>
                  <el-tag v-if="doc.other_subject" size="small" type="warning" effect="plain">同档其他主体材料</el-tag>
                  <div class="case-document-actions">
                    <select v-if="localRecognition" :value="pendingTypes.includes(doc.doc_type || 'other') ? '' : doc.doc_type" :disabled="changingMaterialType"
                      :aria-label="pendingTypes.includes(doc.doc_type || 'other') ? '手动选择分类' : '修正材料类型'"
                      :class="{ 'is-pending': pendingTypes.includes(doc.doc_type || 'other') }" @change="classifyMaterial(doc, $event)">
                      <option v-if="pendingTypes.includes(doc.doc_type || 'other')" value="" disabled>手动选择分类</option>
                      <option v-for="(label, kind) in data.meta?.doc_types" :key="kind" :value="kind">{{ label }}</option>
                    </select>
                    <el-button v-if="canEdit && localRecognition && doc.role === 'primary' && !doc.reviewed_type && !doc.person_link &&
                      (doc.doc_type === 'ssn_record' || doc.doc_type === 'person_photo')"
                      link type="warning" :disabled="changingMaterialType" @click="classifyMaterial(doc, doc.doc_type)">确认法人归属</el-button>
                    <el-button link type="primary" @click="viewer?.show(doc, 'preview')">预览</el-button>
                    <el-button link type="primary" @click="viewer?.show(doc, 'download')">下载</el-button>
                    <el-button link type="primary" @click="viewer?.show(doc, 'ocr')">OCR 文本</el-button>
                  </div>
                </li>
              </ul>
          </section>
        </aside>
      </div>

      <section class="archive-card case-panel">
        <div class="case-panel-title">
          <h2 id="case-validation-heading">校验结果</h2>
          <div class="case-validation-counts">
            <el-tag type="danger">{{ data.summary?.errors ?? issues.filter(item => item.status === "error").length }} 错误</el-tag>
            <el-tag type="warning">{{ data.summary?.warnings ?? issues.filter(item => item.status === "warn").length }} 警告</el-tag>
            <el-tag type="success">{{ data.summary?.passed ?? passed.length }} 通过</el-tag>
          </div>
        </div>
        <p v-if="!data.validations?.length" class="subtle">暂无校验记录</p>
        <p v-else-if="!issues.length" class="subtle">当前校验未发现问题</p>
        <ul v-if="issues.length" class="case-validations">
          <li v-for="(item, index) in issues" :key="item.code + ':' + index">
            <el-tag :type="item.status === 'error' ? 'danger' : item.status === 'warn' ? 'warning' : 'info'" effect="plain">
              {{ checkNames[item.status] || item.status }}
            </el-tag>
            <span>{{ validationMessage(item) }}<small>{{ labels.get(item.field_key || "") || item.field_key || "通用" }} · {{ item.code }}</small></span>
          </li>
        </ul>
        <details v-if="passed.length" class="case-passed">
          <summary>查看通过的 {{ passed.length }} 项校验</summary>
          <ul class="case-validations">
            <li v-for="(item, index) in passed" :key="item.code + ':' + index">
              <el-tag type="success" effect="plain">通过</el-tag>
              <span>{{ validationMessage(item) }}<small>{{ labels.get(item.field_key || "") || item.field_key || "通用" }} · {{ item.code }}</small></span>
            </li>
          </ul>
        </details>
      </section>
      <CaseFieldEditor v-if="editing" :key="caseNo + ':' + editing.key" :case-no="caseNo" :field="editing"
        :documents="data.documents || []" :archived="data.case.status === 'archived'"
        @close="editing = undefined" @saved="fieldSaved" @open-original="openFieldSource" @inaccessible="load()" />
    </template>
  </section>
</template>
