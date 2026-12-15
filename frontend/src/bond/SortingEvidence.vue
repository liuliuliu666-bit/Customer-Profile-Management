<script setup lang="ts">
// 分拣证据和人工决定共用一个弹窗。原件按需读取，关闭后释放请求和原文。
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { api } from "./session";
import { sortingReason, type SortingBatch, type SortingDocument, type SortingOriginal, type SortingRegion } from "./sorting-types";

const props = defineProps<{ batch: SortingBatch; document: SortingDocument; saving: boolean; error: string }>();
const emit = defineEmits<{ close: []; review: [body: object] }>();
const viewing = ref(props.document.id);
const current = computed(() => props.batch.documents.find(item => item.id === viewing.value));
const page = ref(1);
const line = ref(1);
const selectedRegion = ref<SortingRegion>();
const original = ref<SortingOriginal>();
const loading = ref(false);
const openError = ref("");
const group = ref(props.document.group || "");
const proofId = ref("");
const position = ref(1);
const proofPosition = ref(1);
const reason = ref("");
const groups = computed(() => props.batch.groups.filter(item => !item.conflict && !item.export && item.proofs.length));
const proofs = computed(() => {
  const ids = new Set(groups.value.find(item => item.id === group.value)?.proofs);
  return props.batch.documents.filter(doc => ids.has(doc.id) && doc.status !== "excluded");
});
const proof = computed(() => proofs.value.find(item => item.id === proofId.value));
const canChange = computed(() => !props.batch.groups.some(item => item.id === props.document.group && item.export) &&
  (props.document.status !== "excluded" || !!props.document.review));
const canAssign = computed(() => canChange.value && props.document.status !== "failed" && !!props.document.pages &&
  !props.document.hard?.length && groups.value.length > 0);
const labels: Record<string, string> = { company: "公司法定名称", ein: "EIN", registration: "州登记号", party: "关联人员",
  kind: "证件类型", holder: "持证人", issue: "签发日期", expiry: "到期日期", address: "公司地址", jurisdiction: "州别" };
let request: AbortController | undefined;

function first(doc?: SortingDocument) {
  const fields = doc?.fields ?? {};
  return (fields.company ?? fields.holder ?? Object.values(fields)[0])?.regions[0];
}

function setViewer(doc: SortingDocument, region?: SortingRegion) {
  viewing.value = doc.id;
  selectedRegion.value = region;
  page.value = region?.page ?? 1;
  line.value = typeof region?.location === "number" ? region.location : 1;
  void load();
}

function chooseRegion(region: SortingRegion) {
  const doc = current.value;
  if (!doc) return;
  const at = typeof region.location === "number" ? region.location : region.page;
  if (doc.id === props.document.id) position.value = at;
  if (doc.id === proofId.value) proofPosition.value = at;
  setViewer(doc, region);
}

function relatedEvidence(documentId: string, region: SortingRegion) {
  const doc = props.batch.documents.find(item => item.id === documentId);
  if (doc) setViewer(doc, region);
}

const highlight = computed(() => {
  const values = selectedRegion.value?.location;
  if (!Array.isArray(values)) return;
  const [x1, y1, x2, y2] = values;
  return { left: x1 * 100 + "%", top: y1 * 100 + "%", width: (x2 - x1) * 100 + "%", height: (y2 - y1) * 100 + "%" };
});

async function load() {
  request?.abort();
  const scope = new AbortController();
  request = scope;
  openError.value = "";
  original.value = undefined;
  if (!current.value?.pages) {
    loading.value = false;
    return;
  }
  loading.value = true;
  try {
    const data = await api.sortEvidence(props.batch.id, current.value.id, page.value, line.value, scope.signal);
    if (request === scope && !scope.signal.aborted) original.value = data;
  } catch (failure) {
    if (!scope.signal.aborted) openError.value = failure instanceof Error ? failure.message : "无法打开证据";
  } finally {
    if (request === scope) loading.value = false;
  }
}

function turn(next: number) {
  page.value = next;
  selectedRegion.value = undefined;
  if (viewing.value === props.document.id) position.value = next;
  void load();
}

function review(decision: "assign" | "exclude" | "reset") {
  emit("review", { version: props.batch.version, document: props.document.id, decision, reason: reason.value,
    group: group.value, position: position.value, proof_document: proofId.value, proof_position: proofPosition.value });
}

watch(group, () => { proofId.value = proofs.value[0]?.id ?? ""; }, { immediate: true });
watch(proof, doc => {
  const region = first(doc);
  proofPosition.value = typeof region?.location === "number" ? region.location : region?.page ?? 1;
}, { immediate: true });
const startRegion = first(props.document);
position.value = typeof startRegion?.location === "number" ? startRegion.location : startRegion?.page ?? 1;
setViewer(props.document, startRegion);
onBeforeUnmount(() => request?.abort());
</script>

<template>
  <el-dialog :model-value="true" title="核对证据与归属" width="min(1000px, 95vw)" :close-on-click-modal="false"
    :show-close="!saving" :close-on-press-escape="!saving" @update:model-value="!$event && emit('close')">
    <div class="bond-sort-evidence-layout">
      <section>
        <div class="case-panel-title">
          <strong class="bond-sort-path">{{ current?.path }}</strong>
          <el-button v-if="viewing !== document.id" link type="primary" @click="setViewer(document, first(document))">返回原材料</el-button>
        </div>
        <div v-for="(field, name) in current?.fields" :key="name" class="bond-sort-field">
          <span>{{ labels[name] || name }} · {{ field.value }}
            <small v-if="current?.vision_fields?.includes(name)" class="subtle">获准脱敏页补读</small>
          </span>
          <el-button v-for="(region, index) in field.regions" :key="index" link type="primary" @click="chooseRegion(region)">
            {{ typeof region.location === "number" ? `第 ${region.location} 行` : `第 ${region.page} 页` }}
          </el-button>
        </div>
        <div v-if="current?.last_line" class="bond-sort-evidence-steps">
          <label>定位到行 <el-input-number v-model="line" size="small" :min="1" :max="current.last_line" /></label>
          <el-button size="small" @click="load">查看</el-button>
        </div>
        <div v-else-if="(current?.pages ?? 0) > 1" class="bond-sort-evidence-steps">
          <el-button size="small" :disabled="page <= 1" @click="turn(page - 1)">上一页</el-button>
          <span>{{ page }} / {{ current?.pages }}</span>
          <el-button size="small" :disabled="page >= (current?.pages ?? 1)" @click="turn(page + 1)">下一页</el-button>
        </div>
        <p v-if="loading" class="subtle" role="status">正在读取原件证据</p>
        <el-alert v-else-if="openError" :title="openError" type="warning" :closable="false" />
        <div v-else-if="original?.image" class="bond-evidence-image">
          <img class="bond-document-image" :src="'data:image/jpeg;base64,' + original.image" alt="原件证据页" />
          <div v-if="highlight" class="bond-evidence-region" :style="highlight" aria-label="字段证据区域"></div>
        </div>
        <div v-else-if="original?.lines?.length" class="bond-sort-original-lines" aria-label="原件行">
          <div v-for="[at, text] in original.lines" :key="at" :class="{ 'bond-evidence-line': at === line }">
            <small>{{ at }}</small> {{ text }}
          </div>
        </div>
        <p v-else class="subtle">此材料暂无可定位的原件证据。</p>
      </section>
      <section class="bond-sort-review">
        <h3>人工复核</h3>
        <p>{{ sortingReason(document.association?.basis || document.reason) }}</p>
        <div v-if="document.address_vision_evidence?.length" class="bond-actions">
          <el-button v-for="(region, index) in document.address_vision_evidence" :key="index" link type="primary"
            @click="relatedEvidence(region.document_id, region)">获准裁图补读 · 第 {{ region.page }} 页</el-button>
        </div>
        <div v-if="!document.association && document.observations?.length" class="bond-actions">
          <el-button v-for="(region, index) in document.observations" :key="index" link type="primary"
            @click="relatedEvidence(region.document_id, region)">
            {{ typeof region.location === "number" ? "已读证据 · 第 " + region.location + " 行" : "已读证据 · 第 " + region.page + " 页" }}
          </el-button>
        </div>
        <div v-for="candidate in document.candidates" :key="candidate.group" class="bond-sort-field">
          <strong>{{ candidate.name || candidate.group }}</strong>
          <span class="subtle">{{ sortingReason(candidate.basis || 'person_name_only') }}</span>
          <el-button v-for="(region, index) in candidate.evidence" :key="index" link type="primary"
            @click="relatedEvidence(region.document_id, region)">
            {{ region.document_id === document.id ? "材料" : "公司证明" }} ·
            {{ typeof region.location === "number" ? "第 " + region.location + " 行" : "第 " + region.page + " 页" }}
          </el-button>
          <el-button v-if="canAssign && groups.some(item => item.id === candidate.group)" link type="primary" @click="group = candidate.group">选择此公司</el-button>
        </div>
        <div v-if="document.association?.references?.length" class="bond-actions">
          <el-button v-for="(region, index) in document.association.references" :key="index" link type="primary"
            @click="relatedEvidence(region.document_id, region)">
            {{ typeof region.location === "number" ? "关系证据 · 第 " + region.location + " 行" : "关系证据 · 第 " + region.page + " 页" }}
          </el-button>
        </div>
        <p v-if="document.blocks?.length" class="subtle">{{ document.blocks.map(sortingReason).join(" · ") }}</p>
        <p v-if="document.review" class="subtle">上次复核 · {{ document.review.by }} · {{ document.review.reason }}</p>
        <template v-if="canChange">
          <template v-if="canAssign">
            <label>目标公司
              <el-select v-model="group" placeholder="选择证据对应的公司">
                <el-option v-for="item in groups" :key="item.id" :value="item.id" :label="item.name" />
              </el-select>
            </label>
            <label>材料{{ document.last_line ? '行号' : '页码' }}
              <el-input-number v-model="position" :min="1" :max="document.last_line || document.pages || 1" />
            </label>
            <label>公司证明
              <el-select v-model="proofId" placeholder="选择登记或税号材料">
                <el-option v-for="item in proofs" :key="item.id" :value="item.id" :label="item.path" />
              </el-select>
            </label>
            <label>证明{{ proof?.last_line ? '行号' : '页码' }}
              <el-input-number v-model="proofPosition" :min="1" :max="proof?.last_line || proof?.pages || 1" />
              <el-button v-if="proof" link type="primary" @click="setViewer(proof, first(proof))">查看公司证明</el-button>
            </label>
          </template>
          <label>复核理由
            <el-input v-model="reason" type="textarea" :rows="3" :maxlength="400" placeholder="说明证据怎样支持本次决定" />
          </label>
          <el-alert v-if="error" :title="error" type="warning" :closable="false" show-icon />
          <div class="bond-actions">
            <el-button v-if="canAssign" type="primary" :loading="saving" :disabled="!proof || reason.trim().length < 3" @click="review('assign')">确认归属</el-button>
            <el-button :disabled="saving || reason.trim().length < 3" @click="review('exclude')">排除材料</el-button>
            <el-button v-if="document.review" link :disabled="saving" @click="review('reset')">撤销人工决定</el-button>
          </div>
        </template>
        <p v-else class="subtle">该材料已导出或已按规则排除。</p>
      </section>
    </div>
  </el-dialog>
</template>
