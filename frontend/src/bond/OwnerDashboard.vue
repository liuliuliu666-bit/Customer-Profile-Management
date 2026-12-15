<script setup lang="ts">
// 仪表盘：四项业务结论、趋势、待处置与团队安全条带，一屏完成。
import { computed, onMounted, onUnmounted, ref } from "vue";
import { useRouter } from "vue-router";
import { caseDetailPath, type DashboardSnapshot } from "./contract";
import { api } from "./session";

const router = useRouter();
const data = ref<DashboardSnapshot | null>(null);
const loading = ref(false);
const error = ref("");
const trendDays = ref<"7" | "30">("7");
let timer: ReturnType<typeof setInterval>;

const STATUS: Record<string, string> = {
  running: "运行中",
  needs_login: "需人工验证",
  needs_network: "网络异常",
  stale: "心跳超时",
  paused: "已暂停",
  queued: "排队中",
  failed: "失败",
};

const trend = computed(() => data.value?.trends[trendDays.value] ?? []);
const trendMax = computed(() => Math.max(1, ...trend.value.map(item => item.cases)));
const yesterday = computed(() => data.value?.trends["7"]?.at(-2)?.cases ?? 0);
const delta = computed(() => (data.value?.today.new_cases ?? 0) - yesterday.value);
const completion = computed(() => {
  const total = data.value?.today.new_cases ?? 0;
  return total ? Math.round((data.value?.today.recognized ?? 0) / total * 100) : 0;
});
const addressChecked = computed(() => (data.value?.address.commercial ?? 0) + (data.value?.address.noncommercial ?? 0));
const commercialRate = computed(() => addressChecked.value
  ? Math.round((data.value?.address.commercial ?? 0) / addressChecked.value * 100) : 0);
const updated = computed(() => data.value
  ? new Date(data.value.generated_at * 1000).toLocaleTimeString("zh-CN", { hour12: false }) : "—");
const disk = computed(() => {
  const value = data.value?.worker.disk_free_bytes ?? 0;
  return value > 1024 ** 3 ? (value / 1024 ** 3).toFixed(1) + " GB" : Math.round(value / 1024 ** 2) + " MB";
});
const latestPermission = computed(() => data.value?.permission_changes[0]);
const conclusion = computed(() => {
  if (!data.value) return "";
  if (!data.value.today.new_cases && !data.value.stuck_tasks.length) return "今日尚无入档，系统运行平稳";
  const base = `今日入档 ${data.value.today.new_cases} 家 · 完成 ${completion.value}% · 待人工 ${data.value.today.pending_reviews}`;
  if (!addressChecked.value) return `${base} · 地址证据待采集`;
  return `${base} · 商业地址 ${data.value.address.commercial}/${addressChecked.value}${data.value.stuck_tasks.length ? ` · ${data.value.stuck_tasks.length} 项待处置` : ""}`;
});
const chart = computed(() => {
  const values = trend.value;
  const width = 1000;
  const height = 170;
  if (!values.length) return { line: "", area: "", labels: [] as { x: number; text: string }[] };
  const x = (index: number) => values.length === 1 ? width / 2 : index / (values.length - 1) * width;
  const y = (value: number) => height - value / trendMax.value * (height - 18) - 6;
  const points = values.map((item, index) => `${x(index).toFixed(1)},${y(item.cases).toFixed(1)}`);
  const labels = values.map((item, index) => ({ x: x(index), text: item.day.slice(5) }))
    .filter((_, index) => index % Math.max(1, Math.ceil(values.length / 6)) === 0 || index === values.length - 1);
  return {
    line: `M ${points.join(" L ")}`,
    area: `M ${x(0).toFixed(1)},${height} L ${points.join(" L ")} L ${x(values.length - 1).toFixed(1)},${height} Z`,
    labels,
  };
});

function statusLabel(value: string) {
  return STATUS[value] || value;
}

async function load() {
  if (loading.value) return;
  loading.value = true;
  error.value = "";
  try {
    data.value = await api.dashboard();
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "读取仪表盘失败";
  } finally {
    loading.value = false;
  }
}

onMounted(() => {
  void load();
  timer = globalThis.setInterval(load, 30_000);
});
onUnmounted(() => globalThis.clearInterval(timer));
</script>

<template>
  <section class="owner-dashboard">
    <header class="owner-hero">
      <div class="owner-hero-copy">
        <h1>运营总览</h1>
        <p>{{ conclusion }}</p>
      </div>
      <div class="owner-hero-status">
        <span :class="data?.worker.healthy ? 'status-good' : 'status-bad'">
          {{ data?.worker.healthy ? "系统正常" : statusLabel(data?.worker.status || "stale") }}
        </span>
        <small>{{ updated }} 更新</small>
        <button class="owner-refresh" :disabled="loading" @click="load">刷新</button>
      </div>
    </header>

    <p v-if="error" class="owner-error">{{ error }}</p>
    <div v-if="!data" class="owner-skeleton" aria-label="仪表盘正在加载">
      <div class="owner-skeleton-metrics"><span v-for="item in 4" :key="item" /></div>
      <span class="owner-skeleton-chart" />
    </div>
    <template v-else>
      <div class="owner-metrics">
        <article>
          <span>今日入档</span>
          <strong>{{ data.today.new_cases }}</strong>
          <small>上传 {{ data.today.uploaded_files }} · <b :class="delta >= 0 ? 'delta-up' : 'delta-down'">{{ delta >= 0 ? "↑" : "↓" }} {{ Math.abs(delta) }}</b> 较昨日</small>
        </article>
        <article>
          <span>今日完成率</span>
          <strong>{{ completion }}%</strong>
          <small>{{ data.today.recognized }} 档已完成</small>
        </article>
        <article :class="{ 'metric-warn': data.today.pending_reviews }">
          <span>待人工</span>
          <strong>{{ data.today.pending_reviews }}</strong>
          <small>主体冲突 {{ data.quality.subject_conflicts }}</small>
        </article>
        <article>
          <span>商业地址通过</span>
          <strong>{{ commercialRate }}%</strong>
          <small>{{ data.address.commercial }}/{{ addressChecked }} 商业 · 无街景 {{ data.address.no_street }}</small>
        </article>
      </div>

      <div class="owner-core">
        <section class="owner-panel owner-trend">
          <div class="owner-panel-title">
            <div><h2>入档趋势</h2><small>按小时缓存</small></div>
            <div class="owner-segment">
              <button :class="{ active: trendDays === '7' }" @click="trendDays = '7'">7 天</button>
              <button :class="{ active: trendDays === '30' }" @click="trendDays = '30'">30 天</button>
            </div>
          </div>
          <svg class="owner-area-chart" viewBox="0 0 1000 170" preserveAspectRatio="none" role="img" aria-label="档案入档趋势">
            <line v-for="line in [40, 85, 130]" :key="line" x1="0" x2="1000" :y1="line" :y2="line" class="owner-gridline" />
            <path :d="chart.area" class="owner-area" />
            <path :d="chart.line" class="owner-line" />
            <text v-for="label in chart.labels" :key="label.x" :x="label.x" y="166" text-anchor="middle">{{ label.text }}</text>
          </svg>
        </section>

        <section class="owner-panel owner-stuck">
          <div class="owner-panel-title"><h2>待处置</h2><small>{{ data.stuck_tasks.length }} 项</small></div>
          <div v-if="data.stuck_tasks.length" class="owner-list">
            <button v-for="item in data.stuck_tasks.slice(0, 5)" :key="item.kind + item.case_no"
              type="button" @click="router.push(caseDetailPath(item.case_no))">
              <strong>{{ item.case_no }}</strong><span>{{ item.kind }} · {{ statusLabel(item.status) }}</span>
            </button>
          </div>
          <p v-else class="owner-empty">当前无卡住任务</p>
          <div class="owner-worker">
            <span>{{ statusLabel(data.worker.status) }}</span>
            <span v-if="data.worker.queue_counts">地址队列 · 可执行 {{ data.worker.queue_counts.executable }}
              · 已暂停 {{ data.worker.queue_counts.paused }} · 等待接管 {{ data.worker.queue_counts.waiting_takeover }}</span>
            <span v-else>队列 {{ data.worker.queue }}</span>
            <span>磁盘 {{ disk }}</span>
          </div>
        </section>

        <section class="owner-panel owner-risk">
          <div class="owner-panel-title"><h2>损耗分布</h2><small>需处置</small></div>
          <div class="owner-risk-list">
            <div>
              <span>字段覆盖率</span><b>{{ data.quality.field_coverage }}%</b>
              <i><em :style="{ width: Math.min(100, data.quality.field_coverage) + '%' }" /></i>
            </div>
            <div>
              <span>待复核字段</span><b>{{ data.quality.pending_fields }}</b>
              <i><em :style="{ width: Math.min(100, data.quality.pending_fields / Math.max(1, data.quality.pending_fields + 20) * 100) + '%' }" /></i>
            </div>
            <div>
              <span>主体冲突</span><b>{{ data.quality.subject_conflicts }}</b>
              <i><em class="risk-warn" :style="{ width: Math.min(100, data.quality.subject_conflicts / Math.max(1, data.quality.subject_conflicts + 10) * 100) + '%' }" /></i>
            </div>
            <div>
              <span>材料包例外</span><b>{{ data.quality.package_exceptions }}</b>
              <i><em class="risk-warn" :style="{ width: Math.min(100, data.quality.package_exceptions / Math.max(1, data.quality.package_exceptions + 10) * 100) + '%' }" /></i>
            </div>
            <div>
              <button type="button" class="owner-inline-link" @click="router.push('/address-reviews')">地址挑战</button>
              <b>{{ data.address.challenge }}</b>
              <i><em class="risk-bad" :style="{ width: Math.min(100, data.address.challenge / Math.max(1, data.address.challenge + 8) * 100) + '%' }" /></i>
            </div>
          </div>
        </section>
      </div>

      <section class="owner-team">
        <h2>团队</h2>
        <div v-if="data.admin_ranking.length" class="owner-team-list">
          <button v-for="item in data.admin_ranking.slice(0, 4)" :key="item.admin"
            type="button" @click="router.push('/accounts')">
            <strong>{{ item.admin }}</strong> 管理账号 {{ item.accounts }} · 建档 {{ item.processed }} · 待办 {{ item.pending }}
          </button>
        </div>
        <p v-else class="owner-empty">暂无管理员处理记录</p>
      </section>

      <section class="owner-security">
        <span>安全</span>
        <span>登录失败 {{ data.accounts.failed_logins_today }}</span>
        <span>锁定 {{ data.accounts.locked }}</span>
        <span>待审 {{ data.accounts.pending_review }}</span>
        <button type="button" class="owner-inline-link" @click="router.push('/audit')">
          权限变化 {{ data.permission_changes.length }}
        </button>
        <span v-if="latestPermission">{{ latestPermission.action }} · {{ latestPermission.actor }} →
          {{ latestPermission.target || "系统" }}</span>
        <span>平均处理 {{ Math.round(data.quality.avg_processing_ms / 1000) }}s</span>
      </section>
    </template>
  </section>
</template>
