<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { type CaseDocument, type CaseFieldSource } from "./contract";
import { api, session } from "./session";
import { createDocumentRequest, inspectDocumentFile, readDocumentPreview, sourceLocation } from "./document-reader";

const props = defineProps<{ documents: CaseDocument[] }>();
type Action = "preview" | "download" | "ocr";
type Phase = "loading" | "image" | "pdf" | "text" | "empty" | "downloaded" | "error";
const documentId = ref<number>();
const selected = computed(() => props.documents.find(doc => doc.id === documentId.value));
const visible = ref(false);
const mode = ref<Action>("preview");
const phase = ref<Phase>("loading");
const text = ref("");
const error = ref("");
const objectUrl = ref("");
const evidence = ref<CaseFieldSource>();
const sourceLine = ref("");
const region = computed(() => {
  const box = evidence.value?.bbox;
  if (!box) return;
  const [x1, y1, x2, y2] = box;
  return { left: x1 * 100 + "%", top: y1 * 100 + "%", width: (x2 - x1) * 100 + "%", height: (y2 - y1) * 100 + "%" };
});
const requests = createDocumentRequest(() => session.state.epoch);

function resetContent() {
  requests.cancel();
  if (objectUrl.value) URL.revokeObjectURL(objectUrl.value);
  objectUrl.value = "";
  text.value = "";
  sourceLine.value = "";
  error.value = "";
}

function close() {
  resetContent();
  visible.value = false;
  documentId.value = undefined;
  evidence.value = undefined;
}

function startDownload(file: Blob, filename: string) {
  const href = URL.createObjectURL(file);
  const anchor = document.createElement("a");
  anchor.href = href;
  anchor.download = filename;
  document.body.append(anchor);
  try {
    anchor.click();
  } finally {
    anchor.remove();
    // Allow the browser to take ownership of the download before revocation.
    setTimeout(() => URL.revokeObjectURL(href), 1000);
  }
}

async function show(doc: CaseDocument, action: Action, source?: CaseFieldSource) {
  resetContent();
  const request = requests.start();
  documentId.value = doc.id;
  evidence.value = source;
  mode.value = action;
  phase.value = "loading";
  visible.value = true;

  try {
    if (action === "ocr" || (action === "preview" && source?.line)) {
      const data = await api.documentText(doc.id, request.signal);
      if (!request.current()) return;
      text.value = data.text;
      const line = source?.line;
      const value = data.lines?.find(([number]) => number === line)?.[1] ?? "";
      sourceLine.value = line && data.locations?.[line] ? data.locations[line] + " · " + value : value;
      phase.value = text.value ? "text" : "empty";
      return;
    }

    if (action === "preview" && source?.bbox && source.page) {
      const response = await api.documentPage(doc.id, source.page, request.signal);
      const blob = await response.blob();
      if (!request.current()) return;
      if (!blob.size || !blob.type.startsWith("image/")) throw new Error("无法读取证据页，可打开原件查看。");
      objectUrl.value = URL.createObjectURL(blob);
      phase.value = "image";
      return;
    }

    const response = await api.documentFile(doc.id, request.signal);
    if (!request.current()) return;
    if (action === "download") {
      const file = await response.blob();
      if (!request.current()) return;
      startDownload(file, doc.display_name || inspectDocumentFile(response.headers, doc.filename).filename);
      phase.value = "downloaded";
      return;
    }
    const preview = await readDocumentPreview(response, doc.filename);
    if (!request.current()) return;
    objectUrl.value = URL.createObjectURL(preview.blob);
    phase.value = preview.format;
  } catch (failure) {
    if (!request.current()) return;
    error.value = failure instanceof Error ? failure.message : "无法读取文件";
    phase.value = "error";
  }
}

function switchDocument(id: number) {
  const doc = props.documents.find(item => item.id === id);
  if (doc) void show(doc, mode.value === "download" ? "preview" : mode.value);
}

function switchMode(action: Action) {
  if (selected.value) void show(selected.value, action);
}

function previewFailed(event: Event) {
  if ((event.target as HTMLImageElement | HTMLIFrameElement | null)?.getAttribute("src") !== objectUrl.value) return;
  resetContent();
  error.value = "浏览器无法预览此文件，可下载原件查看";
  phase.value = "error";
}

watch(() => session.state.epoch, close, { flush: "sync" });
onBeforeUnmount(close);
defineExpose({ show });
</script>

<template>
  <el-dialog
    title="源文件"
    class="bond-document-dialog"
    :model-value="visible"
    width="min(92vw, 920px)"
    destroy-on-close
    @close="close"
  >
    <div v-if="selected" class="bond-document-toolbar">
      <label>文件
        <el-select :model-value="selected.id" aria-label="切换源文件" @change="switchDocument">
          <el-option v-for="doc in documents" :key="doc.id" :value="doc.id" :label="doc.filename" />
        </el-select>
      </label>
      <div>
        <el-button :type="mode === 'preview' ? 'primary' : 'default'" @click="switchMode('preview')">预览</el-button>
        <el-button @click="switchMode('download')">下载原件</el-button>
        <el-button :type="mode === 'ocr' ? 'primary' : 'default'" @click="switchMode('ocr')">OCR 文本</el-button>
      </div>
    </div>
    <div v-if="evidence" class="bond-evidence-heading">
      <strong>字段证据 · {{ sourceLocation(evidence) }}</strong>
      <el-button link type="primary" @click="switchMode('preview')">打开完整原件</el-button>
    </div>
    <p v-if="phase === 'loading'" class="bond-document-message" role="status">正在读取文件</p>
    <el-alert v-else-if="phase === 'error'" :title="error" type="error" :closable="false" show-icon />
    <p v-else-if="phase === 'downloaded'" class="bond-document-message" role="status">已发起原件下载</p>
    <p v-else-if="phase === 'empty'" class="bond-document-message">该文件没有识别到文本</p>
    <template v-else-if="phase === 'text'">
      <pre v-if="sourceLine" class="bond-evidence-line">{{ sourceLine }}</pre>
      <pre class="bond-ocr-text">{{ text }}</pre>
    </template>
    <div v-else-if="phase === 'image'" class="bond-evidence-image">
      <img :key="objectUrl" class="bond-document-image" :src="objectUrl" :alt="selected?.filename" @error="previewFailed" />
      <div v-if="region" class="bond-evidence-region" :style="region" aria-label="字段证据区域"></div>
    </div>
    <template v-else-if="phase === 'pdf'">
      <iframe :key="objectUrl" class="bond-document-pdf" :src="objectUrl" :title="selected?.filename || 'PDF 原件预览'" @error="previewFailed" />
      <p class="subtle">预览无法显示时，可下载原件查看。</p>
    </template>
  </el-dialog>
</template>
