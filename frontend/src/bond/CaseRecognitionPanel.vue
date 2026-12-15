<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { activeRecognition, selectRecognitionJob, type UploadReceipt } from "./case-upload";
import { BondHttpError, type CaseDetail, type RecognitionJob, can } from "./contract";
import { api, session } from "./session";

type Command = "reprocess" | "force" | "retry" | "cancel" | "simulate";
const props = defineProps<{ caseNo: string; receipt?: UploadReceipt; uploadOpen?: boolean; archived?: boolean }>();
const emit = defineEmits<{ refresh: []; detail: [detail: CaseDetail]; busy: [busy: boolean] }>();
const job = ref<RecognitionJob>();
const readError = ref("");
const actionError = ref("");
const notice = ref("");
const checking = ref(false);
const known = ref(false);
const synchronous = ref(false);
const command = ref<Command>();
const confirmation = ref<"reprocess" | "force">();
const demo = import.meta.env.VITE_BOND_DEMO === "1";
let expected: number | undefined;
let timer: ReturnType<typeof setTimeout> | undefined;
let request: AbortController | undefined;

const statusLabels: Record<string, string> = {
  queued: "识别排队中", running: "正在识别", succeeded: "识别完成", failed: "识别失败", cancelled: "识别已取消"
};
const label = computed(() => {
  if (job.value) return statusLabels[job.value.status] ?? "识别状态待确认";
  if (synchronous.value) return "识别完成（同步）";
  if (checking.value) return "正在查询识别任务";
  return known.value ? "暂无后台识别任务" : "识别状态待确认";
});
const message = computed(() => job.value?.status === "failed" ? job.value.error_message || job.value.message : job.value?.message);
const progress = computed(() => Math.min(100, Math.max(0, job.value?.progress ?? 0)));
const canJob = computed(() => can(session.state.user, "case.job"));
const canAct = computed(() => canJob.value && known.value && !command.value && !props.uploadOpen);
const canStart = computed(() => canAct.value && !activeRecognition(job.value));
const timingLabels = { queue_ms: "排队", read_ms: "读取原件（含 OCR）", ocr_ms: "RapidOCR", extract_ms: "字段提取", total_ms: "整档任务" } as const;
const timingItems = computed(() => Object.entries(timingLabels).flatMap(([key, label]) => {
  const value = job.value?.timings?.[key as keyof typeof timingLabels];
  return value == null ? [] : [{ key, label, value }];
}));

function stop() {
  clearTimeout(timer);
  request?.abort();
  request = undefined;
  checking.value = false;
}

function begin() {
  stop();
  const controller = new AbortController();
  request = controller;
  const epoch = session.state.epoch;
  const caseNo = props.caseNo;
  return { signal: controller.signal, caseNo, current: () =>
    request === controller && !controller.signal.aborted && epoch === session.state.epoch && caseNo === props.caseNo };
}

function follow(next: RecognitionJob) {
  const previous = job.value;
  job.value = next;
  expected = next.id;
  synchronous.value = false;
  if (["succeeded", "failed"].includes(next.status) && (previous?.id !== next.id || previous.status !== next.status)) emit("refresh");
}

async function poll() {
  if (command.value) return;
  const scope = begin();
  checking.value = true;
  let again = false;
  try {
    const result = await api.caseJobs(scope.caseNo, scope.signal);
    if (!scope.current()) return;
    const preferred = selectRecognitionJob(result);
    const latest = expected === undefined ? preferred : selectRecognitionJob(result, expected);
    if (!latest && expected !== undefined) {
      known.value = false;
      readError.value = "暂未查到本次识别任务";
      again = activeRecognition(job.value);
      return;
    }
    readError.value = "";
    known.value = true;
    if (latest && (!synchronous.value || activeRecognition(latest))) follow(latest);
    else job.value = undefined;
    // The legacy queue can hold recognition and reprocess jobs for one case.
    // Finish the tracked job before adopting a different active one.
    if (latest && !activeRecognition(latest) && preferred && preferred.id !== latest.id && activeRecognition(preferred)) {
      notice.value = "任务 #" + latest.id + " " + (statusLabels[latest.status] ?? latest.status);
      if (latest.status === "failed" && latest.error_message) notice.value += " · " + latest.error_message;
      follow(preferred);
    }
    again = activeRecognition(job.value);
  } catch (failure) {
    if (!scope.current()) return;
    known.value = false;
    readError.value = failure instanceof Error ? failure.message : "无法读取识别任务";
    if (failure instanceof BondHttpError && failure.status === 404) emit("refresh");
    else again = activeRecognition(job.value);
  } finally {
    if (scope.current()) {
      checking.value = false;
      request = undefined;
      if (again) timer = setTimeout(poll, 1100);
    }
  }
}

function confirmStart(action: "reprocess" | "force") {
  if (canStart.value) confirmation.value = action;
}

function acceptConfirmation() {
  const action = confirmation.value;
  confirmation.value = undefined;
  if (action) void act(action);
}

async function act(action: Command) {
  const target = job.value;
  if (!canAct.value || (action === "retry" && target?.status !== "failed") ||
      (action === "cancel" && target?.status !== "queued") ||
      ((action === "reprocess" || action === "force" || action === "simulate") && !canStart.value)) return;
  command.value = action;
  const scope = begin();
  readError.value = "";
  actionError.value = "";
  notice.value = "";
  let query = action !== "simulate";
  try {
    if (action === "simulate") {
      await api.armDemoRecognitionFailure(scope.caseNo, scope.signal);
      if (scope.current()) notice.value = "合成设置已生效，下次重新识别会失败一次。";
    } else if (action === "reprocess" || action === "force") {
      const detail = await api.reprocessCase(scope.caseNo, action === "force", scope.signal);
      if (!scope.current()) return;
      if (detail.case?.case_no !== scope.caseNo || (detail.job !== null &&
          (!detail.job?.id || (detail.job.case_no && detail.job.case_no !== scope.caseNo)))) {
        throw new Error("后端未返回本次档案的识别结果，请重新查询任务。");
      }
      const operation = action === "force" ? "强制 OCR" : "重新识别";
      if (detail.job === null) {
        job.value = undefined;
        expected = undefined;
        synchronous.value = true;
        notice.value = operation + "已同步完成，字段和校验已更新。";
        emit("detail", detail);
      } else {
        follow(detail.job);
        notice.value = operation + "任务已提交。";
      }
    } else if (target) {
      const result = action === "retry"
        ? await api.retryRecognitionJob(target.id, scope.signal)
        : await api.cancelRecognitionJob(target.id, scope.signal);
      if (!scope.current()) return;
      if (result.job?.id !== target.id || (result.job.case_no && result.job.case_no !== scope.caseNo)) {
        throw new Error("后端未返回本次任务，请重新查询。");
      }
      follow(result.job);
      notice.value = action === "retry" ? "任务已重新排队。" : "排队任务已取消，已有识别结果仍可查看。";
    }
  } catch (failure) {
    if (!scope.current()) return;
    const detail = failure instanceof Error ? failure.message : "识别操作失败";
    actionError.value = detail;
    if (failure instanceof BondHttpError) {
      if (failure.status === 409) actionError.value = "任务状态已变化，正在重新查询。 " + detail;
      if (failure.status === 404) {
        expected = undefined;
        emit("refresh");
        query = true;
      }
    }
  } finally {
    if (scope.current()) {
      request = undefined;
      command.value = undefined;
      if (query) void poll();
    }
  }
}

function recheck() {
  if (readError.value === "暂未查到本次识别任务") expected = undefined;
  void poll();
}

watch(() => props.receipt, receipt => {
  if (command.value) return;
  notice.value = "";
  readError.value = "";
  actionError.value = "";
  const incoming = receipt?.job;
  if (!activeRecognition(job.value) || !incoming) {
    job.value = incoming ?? undefined;
    expected = incoming?.id;
    synchronous.value = receipt?.job === null;
  }
  void poll();
}, { immediate: true });
watch(command, value => emit("busy", Boolean(value)), { flush: "sync" });

function dispose() {
  stop();
  confirmation.value = undefined;
  command.value = undefined;
}

watch(() => session.state.epoch, dispose, { flush: "sync" });
onBeforeUnmount(dispose);
</script>

<template>
  <section class="archive-card case-panel bond-recognition" aria-label="上传与识别状态">
    <div class="case-panel-title bond-recognition-title">
      <h2>识别任务</h2>
      <div class="bond-actions">
        <el-button v-if="canJob" :disabled="!canStart" @click="confirmStart('reprocess')">重新识别</el-button>
        <el-button v-if="canJob" :disabled="!canStart" @click="confirmStart('force')">强制重新 OCR</el-button>
      </div>
    </div>
    <div v-if="receipt" class="bond-upload-receipt" role="status">
      <strong>上传完成</strong>
      <span v-if="receipt.upload?.accepted != null">接收 {{ receipt.upload.accepted }} 份 · 内容去重 {{ receipt.upload.deduped }} 份 · 拒收 {{ receipt.upload.rejected }} 份</span>
      <span v-else-if="receipt.upload">新增 {{ receipt.upload.added }} 份 · 跳过 {{ receipt.upload.skipped.length }} 份</span>
      <ul v-if="receipt.upload?.skipped.length" class="bond-upload-skipped">
        <li v-for="(name, index) in receipt.upload.skipped" :key="index">跳过：{{ name }}</li>
      </ul>
    </div>
    <div class="bond-job-status" :data-status="job?.status" role="status">
      <div class="bond-job-status-line">
        <strong>{{ label }}</strong>
        <span v-if="job">任务 #{{ job.id }}</span>
      </div>
      <span v-if="message">{{ message }}</span>
      <dl v-if="timingItems.length" class="bond-job-timings" aria-label="识别耗时">
        <div v-for="timing in timingItems" :key="timing.key"><dt>{{ timing.label }}</dt><dd>{{ timing.value }} ms</dd></div>
      </dl>
      <span v-if="job?.status === 'failed' || job?.status === 'cancelled'">已有识别结果仍可查看。</span>
      <el-progress v-if="activeRecognition(job)" :percentage="progress" />
      <div v-if="job?.status === 'failed' || job?.status === 'queued'" class="bond-actions">
        <el-button v-if="job.status === 'failed'" size="small" type="primary" :disabled="!canAct" @click="act('retry')">重试</el-button>
        <el-button v-if="job.status === 'queued'" size="small" :disabled="!canAct" @click="act('cancel')">取消</el-button>
      </div>
    </div>
    <p v-if="command" class="subtle" role="status">正在提交操作…</p>
    <p v-if="notice" class="subtle bond-recognition-notice" role="status">{{ notice }}</p>
    <el-alert v-if="actionError" :title="actionError" type="warning" :closable="false" show-icon />
    <div v-if="readError" class="bond-job-error">
      <span>无法确认识别状态 · {{ readError }}</span>
      <el-button size="small" :disabled="checking || !!command" @click="recheck">重新查询</el-button>
    </div>
    <div v-if="demo" class="bond-recognition-demo">
      <span class="subtle">合成测试</span>
      <el-button v-if="canJob" link size="small" :disabled="!canStart" @click="act('simulate')">让下次识别失败</el-button>
    </div>

    <el-dialog :model-value="!!confirmation" @close="confirmation = undefined"
      :title="confirmation === 'force' ? '强制重新 OCR' : '重新识别'" width="min(480px, 92vw)">
      <p v-if="confirmation === 'force'">强制重新 OCR 会重新读取全部原始文件，并重新调用需要的识别模型，耗时更长。人工修订的字段会保留。</p>
      <p v-else>重新识别会重新抽取字段并执行校验。人工修订的字段会保留。</p>
      <p v-if="archived">重新识别完成后，档案将退出已入档状态，并按新校验结果更新状态。</p>
      <template #footer>
        <el-button @click="confirmation = undefined">返回</el-button>
        <el-button type="primary" :disabled="!canStart" @click="acceptConfirmation">确认执行</el-button>
      </template>
    </el-dialog>
  </section>
</template>
