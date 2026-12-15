<script setup lang="ts">
// 超级管理员的地址调度设置与全库补跑控制。保存和创建均走 CSRF API。
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { ElInputNumber, ElMessage, ElMessageBox, ElSwitch } from "element-plus";
import type { AddressEvidenceSettings, BackfillBatch, BackfillPreview } from "./contract";
import { api } from "./session";

const props = defineProps<{ modelValue: boolean; readonly?: boolean }>();
const emit = defineEmits<{ "update:modelValue": [value: boolean]; saved: [] }>();
const settings = ref<AddressEvidenceSettings | null>(null);
const preview = ref<BackfillPreview | null>(null);
const backfill = ref<BackfillBatch | null>(null);
const workerLimit = ref(4);
const busy = ref(false);
const error = ref("");
let timer: number | undefined;
const open = computed({
  get: () => props.modelValue,
  set: value => emit("update:modelValue", value),
});

async function load() {
  error.value = "";
  try {
    settings.value = await api.addressEvidenceSettings();
    workerLimit.value = settings.value.max_workers;
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "读取调度设置失败";
  }
}

async function save() {
  if (!settings.value) return;
  busy.value = true;
  error.value = "";
  try {
    settings.value = await api.saveAddressEvidenceSettings({
      max_workers: settings.value.max_workers,
      smarty_limit: settings.value.smarty_limit,
      opencorporates_limit: settings.value.opencorporates_limit,
      maps_limit: settings.value.maps_limit,
      auto_daily_limit: settings.value.auto_daily_limit,
      pause_on_storage: settings.value.pause_on_storage,
    });
    ElMessage.success("调度设置已保存");
    emit("saved");
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "保存调度设置失败";
  } finally {
    busy.value = false;
  }
}

async function runPreview() {
  busy.value = true;
  error.value = "";
  try {
    preview.value = await api.previewAddressBackfill();
    const excluded = Object.entries(preview.value.excluded)
      .map(([reason, count]) => `${reason} ${count}`).join("；") || "无";
    await ElMessageBox.confirm(
      `符合 ${preview.value.total} 档，排除：${excluded}。预计生成 ${preview.value.artifacts} 项证据，并发 ${preview.value.concurrency}。`,
      "确认全库补跑", { confirmButtonText: "创建补跑", cancelButtonText: "返回检查", type: "warning" }
    );
    backfill.value = await api.createAddressBackfill(preview.value.eligible.map(item => item.case_no));
    ElMessage.success("补跑批次已创建");
    poll();
  } catch (failure) {
    if (failure !== "cancel") {
      error.value = failure instanceof Error ? failure.message : "创建补跑失败";
    }
  } finally {
    busy.value = false;
  }
}

async function command(action: "pause" | "resume" | "cancel") {
  if (!backfill.value) return;
  try {
    backfill.value = await api.commandAddressBackfill(backfill.value.id, action);
    poll();
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "补跑操作失败";
  }
}

async function updateConcurrency() {
  if (!backfill.value) return;
  try {
    backfill.value = await api.setAddressBackfillConcurrency(backfill.value.id, workerLimit.value);
    ElMessage.success("补跑并发已调整");
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "调整并发失败";
  }
}

function poll() {
  window.clearTimeout(timer);
  if (!backfill.value || ["succeeded", "cancelled"].includes(backfill.value.status)) return;
  timer = window.setTimeout(async () => {
    if (!backfill.value) return;
    try {
      backfill.value = await api.addressBackfill(backfill.value.id);
      if (settings.value) settings.value.active_items = backfill.value.completed;
    } catch {
      // 页面关闭或会话失效由全局处理。
    }
    poll();
  }, 2000);
}

watch(() => props.modelValue, value => {
  if (value) void load();
});
onBeforeUnmount(() => window.clearTimeout(timer));
</script>

<template>
  <el-dialog v-model="open" title="地址调度设置" width="min(820px, 96vw)">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
    <div v-if="settings" class="schedule-layout">
      <section class="schedule-section">
        <header><strong>并发上限</strong><span v-if="settings.queue_counts">活动 {{ settings.active_items }} · 可执行 {{ settings.queue_counts.executable }}
          · 已暂停 {{ settings.queue_counts.paused }} · 等待接管 {{ settings.queue_counts.waiting_takeover }}</span>
          <span v-else>活动 {{ settings.active_items }} · 自动排队 {{ settings.auto_queued }}</span></header>
        <el-form label-position="top">
          <div class="schedule-grid" :class="{ readonly: props.readonly }">
            <el-form-item label="总 Worker"><el-input-number v-model="settings.max_workers" :min="1" :max="8" /></el-form-item>
            <el-form-item label="Smarty"><el-input-number v-model="settings.smarty_limit" :min="1" :max="4" /></el-form-item>
            <el-form-item label="OpenCorporates"><el-input-number v-model="settings.opencorporates_limit" :min="1" :max="4" /></el-form-item>
            <el-form-item label="Google Maps"><el-input-number v-model="settings.maps_limit" :min="1" :max="4" /></el-form-item>
            <el-form-item label="自动每日上限（0 不限）">
              <el-input-number v-model="settings.auto_daily_limit" :min="0" :max="10000" />
            </el-form-item>
            <el-form-item label="存储不足暂停自动">
              <el-switch v-model="settings.pause_on_storage" />
            </el-form-item>
          </div>
          <el-button v-if="!readonly" :loading="busy" type="primary" @click="save">保存设置</el-button>
        </el-form>
      </section>

      <section class="schedule-section">
        <header><strong>站点冷却</strong><span>{{ settings.auto_pause_reason || "自动队列可领取" }}</span></header>
        <div class="site-grid">
          <article v-for="(site, key) in settings.sites" :key="key">
            <strong>{{ key === "maps" ? "Google Maps" : key }}</strong>
            <p>{{ site.active }} / {{ site.current_limit }} 活动</p>
            <p v-if="site.cooldown_remaining > 0" class="cooldown">
              冷却 {{ site.cooldown_remaining }} 秒 · {{ site.reason }}
            </p>
            <p v-else>正常 · 间隔 {{ site.interval }} 秒</p>
          </article>
        </div>
      </section>

      <section class="schedule-section">
        <header><strong>全库补跑</strong><span>仅自动开启时允许</span></header>
        <el-button v-if="!readonly" :loading="busy" type="warning" @click="runPreview">预览并创建</el-button>
        <div v-if="backfill" class="backfill-state">
          <strong>批次 {{ backfill.id }} · {{ backfill.status }}</strong>
          <span>总 {{ backfill.total }} · 完成 {{ backfill.completed }} · 成功 {{ backfill.succeeded }}
            · 待审 {{ backfill.needs_review }} · 失败 {{ backfill.failed }} · 剩余 {{ backfill.estimated_remaining }}</span>
          <div v-if="!readonly" class="backfill-actions">
            <el-button v-if="['queued','running'].includes(backfill.status)" @click="command('pause')">暂停</el-button>
            <el-button v-if="['paused','cancelled'].includes(backfill.status)" @click="command('resume')">继续</el-button>
            <el-button v-if="!['succeeded','cancelled'].includes(backfill.status)" type="danger" plain
              @click="command('cancel')">取消</el-button>
            <el-input-number v-model="workerLimit" :min="1" :max="8" />
            <el-button @click="updateConcurrency">调整并发</el-button>
          </div>
        </div>
      </section>
    </div>
  </el-dialog>
</template>

<style scoped>
.schedule-layout{display:grid;gap:14px}.schedule-section{display:grid;gap:12px;padding:14px;border:1px solid #dce3eb;border-radius:8px;background:#f8fafc}
.schedule-section>header{display:flex;justify-content:space-between;gap:12px}.schedule-section>header span{color:#64748b;font-size:13px}
.schedule-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}.site-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}
.site-grid article{padding:10px;border:1px solid #e2e8f0;border-radius:6px;background:white}.site-grid p{margin:4px 0;color:#64748b;font-size:13px}
.site-grid .cooldown{color:#b42318}.backfill-state{display:grid;gap:8px;padding:10px;background:white;border:1px solid #e2e8f0;border-radius:6px}
.backfill-actions{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.readonly :deep(.el-input-number){width:100%}
@media(max-width:760px){.schedule-grid,.site-grid{grid-template-columns:1fr}}
</style>
