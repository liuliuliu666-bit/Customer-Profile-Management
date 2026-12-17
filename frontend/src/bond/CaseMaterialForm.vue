<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { type CaseBatchSummary, type CaseType, type CaseUploadResult, type MaterialRole } from "./contract";
import { sampleMaterial, validCaseNumber } from "./case-upload";
import MaterialDropArea from "./MaterialDropArea.vue";
import { materialAccept, pickerMaterials, singleMaterials, type MaterialSelection } from "./material-selection";
import { compressMaterial } from "./compress-material";
import { api, session, verifyUploadSession } from "./session";
import { localRecognition } from "./recognition-mode";

const props = defineProps<{ target?: string }>();
const emit = defineEmits<{ completed: [result: CaseUploadResult]; cancel: [] }>();
const caseNo = ref("");
const note = ref("");
const batches = ref<CaseBatchSummary[]>([]);
const batchChoice = ref("new");
const batchName = ref("");
const batchError = ref("");
const caseType = ref<CaseType | "">("");
const role = ref<MaterialRole>("primary");
const files = ref<ReturnType<typeof singleMaterials>["files"]>([]);
const excluded = ref<MaterialSelection["excluded"]>([]);
const currentFolder = computed(() => files.value.find(item => item.folder)?.folder);
const totalSize = computed(() => files.value.reduce((sum, item) => sum + item.file.size, 0));
const busy = ref(false);
const reading = ref(false);
const preparing = ref(false);
const progress = ref(0);
const error = ref("");
const selectionMessage = ref("");
const filePicker = ref<HTMLInputElement>();
const folderPicker = ref<HTMLInputElement>();
const demo = import.meta.env.VITE_BOND_DEMO === "1";
function localFileLimit(name: string) {
  return (/\.xlsx$/i.test(name) ? 96 : 40) * 1024 ** 2;
}
let request: AbortController | undefined;
let batchRequest: AbortController | undefined;

async function loadBatches() {
  batchRequest?.abort();
  const controller = new AbortController();
  batchRequest = controller;
  batchError.value = "";
  try {
    const result = await api.listCaseBatches(undefined, controller.signal);
    if (!controller.signal.aborted) batches.value = result.items;
  } catch (failure) {
    if (!controller.signal.aborted) batchError.value = failure instanceof Error ? failure.message : "无法读取已有批次";
  }
}

function addFiles(selection: MaterialSelection) {
  if (busy.value) return;
  error.value = "";
  selectionMessage.value = "";
  try {
    const incoming = singleMaterials(selection, currentFolder.value);
    const duplicateFolder = currentFolder.value && incoming.files.some(item => item.folder);
    if (duplicateFolder) selectionMessage.value = "已选择一个公司文件夹。如需重新选择，请先移除原目录的材料。";
    const rejected = [...incoming.excluded];
    for (const item of incoming.files) {
      if (duplicateFolder && item.folder) continue;
      if (localRecognition && (item.file.size === 0 || item.file.size > localFileLimit(item.file.name))) {
        rejected.push({ path: item.relativePath, reason: "本地材料为空或超过单份上限" });
        continue;
      }
      files.value.push(item);
    }
    excluded.value.push(...rejected);
  } catch (failure) {
    selectionMessage.value = failure instanceof Error ? failure.message : "无法整理所选材料";
  }
}

function choose(event: Event) {
  const input = event.target as HTMLInputElement;
  addFiles(pickerMaterials(Array.from(input.files ?? [])));
  input.value = "";
}

function addSample() {
  const sample = sampleMaterial(role.value);
  addFiles(pickerMaterials([sample]));
}

function sizeLabel(size: number) {
  if (size < 1024) return size + " B";
  if (size < 1024 * 1024) return (size / 1024).toFixed(1) + " KB";
  return (size / (1024 * 1024)).toFixed(1) + " MB";
}

async function submit() {
  if (busy.value || reading.value) return;
  error.value = "";
  const requestedType = caseType.value;
  const number = caseNo.value.trim();
  if (!props.target && !requestedType) {
    error.value = "请选择公司类型";
    return;
  }
  if (!props.target && !validCaseNumber(number)) {
    error.value = "档案编号只能包含字母、数字、- 和 _，首字符须为字母或数字，长度 1–40";
    return;
  }
  if (localRecognition && (files.value.length > 80 || totalSize.value > 96 * 1024 ** 2)) {
    error.value = "单次最多 200 份材料，总大小不超过 512 MiB";
    return;
  }
  if (!files.value.length) {
    error.value = "请至少选择一份材料";
    return;
  }
  const selectedBatch = batchChoice.value === "new" ? undefined : Number(batchChoice.value);
  if (batchChoice.value !== "new" && (!Number.isInteger(selectedBatch) || !selectedBatch)) {
    error.value = "请选择有效的档案批次";
    return;
  }
  const controller = new AbortController();
  request = controller;
  const epoch = session.state.epoch;
  const current = () => request === controller && !controller.signal.aborted && epoch === session.state.epoch;
  const update = (value: number) => { if (current()) progress.value = value; };
  busy.value = true;
  preparing.value = true;
  progress.value = 0;
  try {
    const selected: { file: File; relativePath: string }[] = [];
    for (const item of files.value) {
      const file = localRecognition ? item.file : await compressMaterial(item.file);
      if (!current()) return;
      const directory = item.relativePath.slice(0, item.relativePath.lastIndexOf("/") + 1);
      selected.push({ file, relativePath: directory + file.name });
    }
    preparing.value = false;
    await verifyUploadSession(controller.signal);
    if (!current()) return;
    const clientExcluded = localRecognition ? excluded.value.slice(0, 80).map(item => ({
      path: item.path.slice(-480), reason: item.reason.slice(0, 80)
    })) : undefined;
    const result = props.target
      ? await api.addDocuments(props.target, { files: selected, role: role.value, excluded: clientExcluded }, update, controller.signal)
      : await api.createCase({ files: selected, caseNo: number, note: note.value, caseType: requestedType as CaseType,
        batchId: selectedBatch, batchName: batchChoice.value === "new" ? batchName.value : undefined,
        excluded: clientExcluded }, update, controller.signal);
    if (!current()) return;
    if (!result.case?.case_no || (props.target && result.case.case_no !== props.target)) {
      error.value = "后端未返回预期的档案编号。请先返回列表确认上传结果。";
      return;
    }
    files.value = [];
    excluded.value = [];
    emit("completed", result);
  } catch (failure) {
    if (current()) error.value = failure instanceof Error ? failure.message : "无法上传材料";
  } finally {
    if (request === controller) {
      request = undefined;
      preparing.value = false;
      busy.value = false;
    }
  }
}

function abortUpload() { request?.abort(); }
watch(() => session.state.epoch, abortUpload, { flush: "sync" });
onMounted(() => { if (!props.target) void loadBatches(); });
onBeforeUnmount(() => { abortUpload(); batchRequest?.abort(); });
</script>

<template>
  <form class="bond-material-form" @submit.prevent="submit">
    <fieldset :disabled="busy || reading">
      <div v-if="!target" class="bond-upload-fields">
        <label v-if="!localRecognition">档案编号
          <input v-model="caseNo" name="case_no" maxlength="40" placeholder="留空自动生成" />
        </label>
        <p v-else class="subtle">档案编号由系统按北京时间和当日顺序生成。</p>
        <label>备注
          <input v-model="note" name="note" placeholder="档案业务说明（选填）" />
        </label>
        <label v-if="!target">档案批次
          <select v-model="batchChoice" name="batch_id">
            <option value="new">新建批次（本次上传单独隔离）</option>
            <option v-for="batch in batches" :key="batch.id" :value="String(batch.id)">
              加入：{{ batch.name }}（{{ batch.total_cases }} 档）
            </option>
          </select>
        </label>
        <label v-if="!target && batchChoice === 'new'">批次名称
          <input v-model="batchName" name="batch_name" maxlength="120" placeholder="留空自动生成，例如：2026-12-16 批次 001" />
        </label>
        <p v-if="batchError" class="subtle">已有批次暂时无法读取：{{ batchError }}。仍可创建新批次上传。</p>
        <label><span>公司类型 <span class="bond-required" aria-hidden="true">*</span></span>
          <select v-model="caseType" name="case_type" required>
            <option disabled value="">请选择公司类型</option>
            <option value="own">自有公司</option>
            <option value="client">客户公司</option>
          </select>
        </label>
      </div>
      <label v-else class="bond-upload-role">材料归属
        <select v-model="role" name="role">
          <option value="primary">主档材料</option>
          <option value="witness">见证人材料</option>
        </select>
      </label>

      <MaterialDropArea :disabled="busy" :drop-disabled="!!target" :label="target ? '点击选择要追加的材料' : '拖入材料或公司文件夹，也可点击选择文件'"
        picker-label="选择文件" :hint="localRecognition ? '支持 PDF、图片（含 JFIF、WebP、BMP、TIFF、HEIC）、Word、RTF、Excel 和文本。单份 40 MiB，XLSX 和单次合计上限 512 MiB。' : '支持 PDF、图片、DOCX、TXT 和 MD。默认单份 80 MB、单次 200 MB。'" @pick="filePicker?.click()"
        @selected="addFiles" @error="selectionMessage = $event" @reading="reading = $event">
        <input ref="filePicker" type="file" name="files" :accept="localRecognition ? undefined : materialAccept" multiple hidden @change="choose" />
        <input v-if="!target" ref="folderPicker" type="file" name="folder" webkitdirectory multiple hidden @change="choose" />
        <el-button v-if="!target" native-type="button" :disabled="busy || reading" @click="folderPicker?.click()">选择公司文件夹</el-button>
      </MaterialDropArea>
      <el-button v-if="demo" link type="primary" class="bond-sample-action" native-type="button" :disabled="busy || reading" @click="addSample">使用合成样例</el-button>
      <el-alert v-if="selectionMessage" :title="selectionMessage" type="warning" :closable="false" show-icon />
      <p v-if="files.length" class="subtle">{{ currentFolder ? currentFolder + " · " : "" }}{{ files.length }} 份材料 · {{ sizeLabel(totalSize) }}</p>
      <ul v-if="files.length" class="bond-upload-files" aria-label="待上传材料">
        <li v-for="(item, index) in files" :key="item.relativePath">
          <span>{{ item.relativePath }} <small class="subtle">{{ sizeLabel(item.file.size) }}</small></span>
          <el-button link native-type="button" :aria-label="'移除 ' + item.relativePath" :disabled="busy" @click="files.splice(index, 1)">移除</el-button>
        </li>
      </ul>
      <details v-if="excluded.length" open class="bond-selection-exclusions">
        <summary>已排除 {{ excluded.length }} 项</summary>
        <ul><li v-for="(item, index) in excluded" :key="index">{{ item.path }} · {{ item.reason }}</li></ul>
      </details>
    </fieldset>
    <div v-if="busy" class="bond-upload-progress" role="status">
      <p>{{ preparing ? "正在准备材料" : progress < 100 ? `正在上传材料 · ${progress}%` : "材料已发送，等待后端确认" }}</p>
      <el-progress v-if="!preparing" :percentage="progress" :show-text="false" />
    </div>
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
    <a v-if="error.includes('新标签页')" href="/login" target="_blank" rel="noopener">打开登录页</a>
    <div class="bond-actions">
      <el-button native-type="button" :disabled="busy" @click="emit('cancel')">取消</el-button>
      <el-button type="primary" native-type="submit" :loading="busy" :disabled="busy || reading || !files.length">
        {{ target ? "上传追加材料" : "创建并上传" }}
      </el-button>
    </div>
  </form>
</template>
