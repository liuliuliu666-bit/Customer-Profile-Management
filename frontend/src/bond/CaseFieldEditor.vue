<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { BondHttpError, type CaseDetail, type CaseDocument, type CaseField, type CaseFieldSource } from "./contract";
import { createDocumentRequest, fieldSourceEntries, isDocumentImage, readDocumentPreview, sourceLocation } from "./document-reader";
import { api, session } from "./session";

const props = defineProps<{ caseNo: string; field: CaseField; documents: CaseDocument[]; archived?: boolean }>();
const emit = defineEmits<{ close: []; saved: [result: CaseDetail]; openOriginal: [doc: CaseDocument, source?: CaseFieldSource]; inaccessible: [] }>();
const value = ref(props.field.value ?? "");
const revealed = ref(false);
const saving = ref(false);
const error = ref("");
const evidenceError = ref("");
const loading = ref(false);
const preview = ref<{ url: string; format: "image" | "pdf" }>();
const selected = ref<CaseDocument>();
const selectedEvidence = ref<CaseFieldSource>();
const sourceLine = ref("");
const sources = computed(() => fieldSourceEntries(props.field.sources, props.documents));
const otherImages = computed(() => props.documents.filter(doc => isDocumentImage(doc) &&
  !sources.value.some(source => source.document?.id === doc.id)));
const addressFields = new Set(["company.principal_address", "company.registered_agent_address",
  "company.mailing_address", "person.address", "witness.address"]);
const demo = import.meta.env.VITE_BOND_DEMO === "1";
const saveRequests = createDocumentRequest(() => session.state.epoch);
const evidenceRequests = createDocumentRequest(() => session.state.epoch);

function releasePreview() {
  evidenceRequests.cancel();
  if (preview.value) URL.revokeObjectURL(preview.value.url);
  preview.value = undefined;
  sourceLine.value = "";
}

async function showSource(doc?: CaseDocument, evidence?: CaseFieldSource) {
  releasePreview();
  selected.value = doc;
  selectedEvidence.value = evidence;
  evidenceError.value = "";
  if (!doc) return;
  const request = evidenceRequests.start();
  loading.value = true;
  try {
    if (evidence?.line) {
      const data = await api.documentText(doc.id, request.signal);
      if (request.current()) {
        const line = evidence.line;
        const value = data.lines?.find(([number]) => number === line)?.[1] ?? "";
        sourceLine.value = data.locations?.[line] ? data.locations[line] + " · " + value : value;
      }
      return;
    }
    if (evidence?.bbox && evidence.page) {
      const response = await api.documentPage(doc.id, evidence.page, request.signal);
      const blob = await response.blob();
      if (request.current()) preview.value = { url: URL.createObjectURL(blob), format: "image" };
      return;
    }
    const response = await api.documentFile(doc.id, request.signal);
    if (!request.current()) return;
    const result = await readDocumentPreview(response, doc.filename);
    if (request.current()) preview.value = { url: URL.createObjectURL(result.blob), format: result.format };
  } catch (failure) {
    if (request.current()) evidenceError.value = failure instanceof Error ? failure.message : "无法读取来源文件";
  } finally {
    if (request.current()) loading.value = false;
  }
}

function imageFailed(event: Event) {
  if ((event.target as HTMLImageElement | HTMLIFrameElement).getAttribute("src") !== preview.value?.url) return;
  releasePreview();
  evidenceError.value = "浏览器无法预览此文件。";
}

function discard() {
  saveRequests.cancel();
  releasePreview();
  saving.value = false;
  value.value = "";
  revealed.value = false;
  error.value = "";
  evidenceError.value = "";
  loading.value = false;
  selected.value = undefined;
  selectedEvidence.value = undefined;
}

function close() {
  if (saving.value) return;
  discard();
  emit("close");
}

async function save() {
  if (saving.value) return;
  saving.value = true;
  error.value = "";
  const request = saveRequests.start();
  const caseNo = props.caseNo;
  try {
    const result = await api.updateField(caseNo, props.field.key, value.value, request.signal);
    if (!request.current() || caseNo !== props.caseNo) return;
    if (result.case?.case_no !== caseNo) throw new Error("后端未返回当前档案，无法确认本次保存结果。");
    discard();
    emit("saved", result);
  } catch (failure) {
    if (!request.current()) return;
    error.value = failure instanceof Error ? failure.message : "无法保存字段";
    if (failure instanceof BondHttpError && failure.status === 404 && failure.message === "档案不存在") {
      emit("inaccessible");
    }
  } finally {
    if (request.current()) saving.value = false;
  }
}

watch(() => props.caseNo, discard, { flush: "sync" });
watch(() => session.state.epoch, discard, { flush: "sync" });
onBeforeUnmount(discard);
const initialSource = sources.value.find(source => source.document);
void showSource(initialSource?.document ?? otherImages.value[0], initialSource?.evidence);
</script>

<template>
  <el-dialog class="bond-field-editor" :model-value="true" :title="'编辑 · ' + field.label" width="min(960px, 94vw)"
    :close-on-click-modal="false" :close-on-press-escape="!saving" :show-close="!saving" @close="close">
    <div class="bond-field-editor-layout">
      <form id="bond-field-editor-form" class="bond-field-editor-form" autocomplete="off" @submit.prevent="save">
        <label for="bond-field-input">字段值</label>
        <div class="bond-field-editor-input">
          <input id="bond-field-input" v-model="value" :type="field.sensitive && !revealed ? 'password' : 'text'"
            :disabled="saving" autocomplete="off" :spellcheck="false" />
          <el-button v-if="field.sensitive" native-type="button" :disabled="saving" @click="revealed = !revealed">
            {{ revealed ? "隐藏值" : "显示值" }}
          </el-button>
        </div>
        <p class="subtle">保存后会标记为人工确认，并重新校验。</p>
        <p v-if="field.status === 'conflict'" class="bond-field-review-warning">来源有冲突，请对照原件确认后再保存。</p>
        <p v-if="archived" class="bond-field-review-warning">保存后，档案将退出已入档状态并按新校验结果更新。</p>
        <p v-if="addressFields.has(field.key)" class="subtle">
          保存可能重新核验地址。{{ demo ? "本次为模拟核验。" : "" }}
        </p>
        <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
      </form>

      <section class="bond-field-evidence" aria-label="字段来源和原件">
        <h3>字段来源</h3>
        <p v-if="!sources.some(item => item.document)" class="subtle">此字段缺少关联原件。可从档案的源图片继续复核。</p>
        <ul v-if="sources.length" class="bond-field-source-list">
          <li v-for="(source, index) in sources" :key="index">
            <el-button v-if="source.document" link type="primary" :aria-pressed="selected?.id === source.document.id"
              @click="showSource(source.document, source.evidence)">{{ source.name }}{{ source.evidence ? " · " + sourceLocation(source.evidence) : "" }}</el-button>
            <span v-else>{{ source.name }}</span>
          </li>
        </ul>
        <template v-if="otherImages.length">
          <h4>档案其他源图片</h4>
          <ul class="bond-field-source-list">
            <li v-for="doc in otherImages" :key="doc.id">
              <el-button link type="primary" :aria-pressed="selected?.id === doc.id" @click="showSource(doc)">{{ doc.filename }}</el-button>
            </li>
          </ul>
        </template>
        <p v-if="loading" class="subtle" role="status">正在读取原件</p>
        <p v-else-if="evidenceError" class="subtle">{{ evidenceError }}</p>
        <pre v-else-if="sourceLine" class="bond-evidence-line">{{ sourceLine }}</pre>
        <img v-else-if="preview?.format === 'image'" class="bond-field-evidence-image" :src="preview.url"
          :alt="selected?.filename" @error="imageFailed" />
        <iframe v-else-if="preview?.format === 'pdf'" class="bond-field-evidence-pdf" :src="preview.url"
          :title="selected?.filename || '来源 PDF'" @error="imageFailed" />
        <el-button v-if="selected" link type="primary" @click="emit('openOriginal', selected, selectedEvidence)">打开原件查看器</el-button>
      </section>
    </div>
    <template #footer>
      <el-button :disabled="saving" @click="close">取消</el-button>
      <el-button type="primary" native-type="submit" form="bond-field-editor-form" :loading="saving" :disabled="saving">保存并校验</el-button>
    </template>
  </el-dialog>
</template>
