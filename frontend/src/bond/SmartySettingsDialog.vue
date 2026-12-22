<script setup lang="ts">
/** 管理员 Smarty 设置。密钥只提交到本地 API，回显仅使用掩码。 */
import { computed, reactive, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import type { SmartySettings } from "./contract";
import { api } from "./session";

const props = defineProps<{ modelValue: boolean }>();
const emit = defineEmits<{ "update:modelValue": [value: boolean]; saved: [] }>();

const settings = ref<SmartySettings | null>(null);
const loading = ref(false);
const saving = ref(false);
const testing = ref(false);
const testResult = ref("");
const error = ref("");
const form = reactive({
  auth_id: "", auth_token: "", endpoint: "", daily_budget: 200, concurrency: 2, interval: 0.5,
});

const sourceLabels: Record<string, string> = {
  environment: "进程环境变量（优先级最高）", settings: "本地设置", default: "默认值",
};
const configuredText = computed(() => settings.value?.config_state === "valid" ? "配置可用"
  : settings.value?.config_state === "invalid_config" ? "配置无效" : "尚未配置");

async function load() {
  loading.value = true;
  error.value = "";
  testResult.value = "";
  try {
    settings.value = await api.smartySettings();
    form.auth_id = "";
    form.auth_token = "";
    form.endpoint = settings.value.endpoint;
    form.daily_budget = settings.value.daily_budget;
    form.concurrency = settings.value.concurrency;
    form.interval = settings.value.interval;
  } catch (failure) {
    error.value = (failure as Error).message;
  } finally {
    loading.value = false;
  }
}

async function save() {
  saving.value = true;
  error.value = "";
  try {
    const body = {
      endpoint: form.endpoint, daily_budget: form.daily_budget,
      concurrency: form.concurrency, interval: form.interval,
      ...(form.auth_id.trim() ? { auth_id: form.auth_id.trim() } : {}),
      ...(form.auth_token.trim() ? { auth_token: form.auth_token.trim() } : {}),
    };
    settings.value = await api.saveSmartySettings(body);
    form.auth_id = "";
    form.auth_token = "";
    ElMessage.success("Smarty 设置已保存");
    emit("saved");
  } catch (failure) {
    error.value = (failure as Error).message;
  } finally {
    saving.value = false;
  }
}

async function test() {
  testing.value = true;
  testResult.value = "";
  error.value = "";
  try {
    const result = await api.testSmarty();
    const reachable = typeof result.http_status === "number" && result.http_status >= 200 && result.http_status < 300
      && !["invalid_json", "not_configured", "auth_failed", "quota", "rate_limited", "timeout", "http_error",
        "invalid_config"].includes(result.status);
    if (reachable) {
      const detail = result.reason || result.status;
      testResult.value = result.status === "valid_commercial"
        ? `连接成功 · HTTP ${result.http_status} · ${result.elapsed_ms || 0} ms · DPV ${result.checks?.find(item => item.label === "DPV")?.value || "—"}`
        : `接口连通 · HTTP ${result.http_status} · ${result.elapsed_ms || 0} ms · 测试地址判定：${detail}`;
    } else {
      testResult.value = `未通过：${result.reason || result.status}`;
    }
  } catch (failure) {
    error.value = (failure as Error).message;
  } finally {
    testing.value = false;
  }
}

watch(() => props.modelValue, value => { if (value) load(); });
</script>

<template>
  <el-dialog :model-value="modelValue" title="Smarty 设置" width="620px"
    @update:model-value="emit('update:modelValue', $event)" @closed="settings = null">
    <p v-if="loading">正在读取设置</p>
    <template v-else>
      <el-alert :title="configuredText" :type="settings?.config_state === 'valid' ? 'success' : 'warning'"
        :closable="false" show-icon />
      <el-alert v-if="settings?.mode === 'mock'" title="当前为验收模拟模式，不访问真实 Smarty" type="warning"
        :closable="false" show-icon />
      <p class="settings-note">环境变量存在时覆盖本地设置。测试连接使用固定合成地址，不占业务日预算。</p>
      <el-form label-position="top">
        <el-form-item label="Auth ID">
          <el-input v-model="form.auth_id" autocomplete="off"
            :placeholder="settings?.auth_id.set ? `已设置 ${settings.auth_id.masked}，留空不修改` : '输入 Auth ID'" />
          <small>{{ sourceLabels[settings?.sources.auth_id || "default"] }}</small>
        </el-form-item>
        <el-form-item label="Auth Token">
          <el-input v-model="form.auth_token" type="password" show-password autocomplete="new-password"
            :placeholder="settings?.auth_token.set ? '已设置，留空不修改' : '输入 Auth Token'" />
          <small>{{ sourceLabels[settings?.sources.auth_token || "default"] }}</small>
        </el-form-item>
        <el-form-item label="API 端点">
          <el-input v-model="form.endpoint" />
          <small>{{ sourceLabels[settings?.sources.endpoint || "default"] }}</small>
        </el-form-item>
        <div class="settings-grid">
          <el-form-item label="每日预算">
            <el-input-number v-model="form.daily_budget" :min="1" :max="1000" />
          </el-form-item>
          <el-form-item label="并发">
            <el-input-number v-model="form.concurrency" :min="1" :max="4" />
          </el-form-item>
          <el-form-item label="最小间隔（秒）">
            <el-input-number v-model="form.interval" :min="0" :max="10" :step="0.1" />
          </el-form-item>
        </div>
      </el-form>
      <p v-if="error" class="settings-error">{{ error }}</p>
      <p v-if="testResult" class="settings-test">{{ testResult }}</p>
    </template>
    <template #footer>
      <el-button :loading="testing" :disabled="saving || !settings?.configured" @click="test">测试连接</el-button>
      <el-button @click="emit('update:modelValue', false)">关闭</el-button>
      <el-button type="primary" :loading="saving" :disabled="testing" @click="save">保存设置</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.settings-note{margin:10px 0;color:#68717d}.settings-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}.settings-error,.settings-test{padding:8px;border-left:3px solid #d94841;background:#fff0ef}.settings-test{border-color:#2c8b57;background:#edf8f1}small{color:#68717d}
</style>
