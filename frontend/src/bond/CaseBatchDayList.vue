<script setup lang="ts">
// 日期大档案入口：按北京时间把上传批次归入每日大档案，批次日作为子档案。
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { can, type CaseBatchDaySummary, type CaseBatchList } from "./contract";
import { api, session } from "./session";

const data = ref<CaseBatchList | null>(null);
const loading = ref(false);
const error = ref("");
const canCreate = computed(() => can(session.state.user, "case.create"));
let active: AbortController | null = null;

const stats = computed(() => {
  const days = data.value?.days ?? [];
  const batches = data.value?.items ?? [];
  return [
    { label: "日期大档案", value: days.length },
    { label: "子档案（批次）", value: batches.length },
    { label: "公司档案", value: days.reduce((sum, item) => sum + item.total_cases, 0) },
    { label: "历史未分组", value: data.value?.ungrouped.total_cases ?? 0 }
  ];
});

async function load() {
  active?.abort();
  const request = new AbortController();
  active = request;
  loading.value = true;
  error.value = "";
  try {
    data.value = await api.listCaseBatches(undefined, request.signal);
  } catch (failure) {
    if (!request.signal.aborted) error.value = failure instanceof Error ? failure.message : "无法读取大档案";
  } finally {
    if (active === request) loading.value = false;
  }
}

function dayPath(day: CaseBatchDaySummary | string) {
  return { name: "batch-day", params: { day: typeof day === "string" ? day : day.day } };
}

onMounted(load);
onBeforeUnmount(() => active?.abort());
</script>

<template>
  <section class="archives-page" aria-labelledby="case-batch-days-heading">
    <header class="page-heading">
      <div>
        <h1 id="case-batch-days-heading">大档案</h1>
        <p class="subtle">每天一个日期大档案；大档案内按每次上传批次建立子档案，子档案内保存公司档案。</p>
      </div>
      <div class="bond-actions">
        <el-button :loading="loading" @click="load">刷新</el-button>
        <router-link class="el-button" to="/">全部档案</router-link>
        <router-link v-if="canCreate" class="el-button el-button--primary" :to="{ name: 'batch-upload' }">新建批量入档</router-link>
      </div>
    </header>

    <div class="archive-stats" aria-label="大档案统计">
      <div v-for="item in stats" :key="item.label">
        <span>{{ item.label }}</span>
        <strong>{{ item.value }}</strong>
      </div>
    </div>

    <div v-if="error" class="list-error">
      <el-alert :title="error" type="error" show-icon :closable="false" />
      <el-button @click="load">重试</el-button>
    </div>

    <section class="archive-card" aria-label="日期大档案清单">
      <header class="archive-card-head">
        <div>
          <h2>日期大档案</h2>
          <p class="subtle">点击日期进入当天大档案，再选择本次上传形成的子档案。</p>
        </div>
        <router-link v-if="data?.ungrouped.total_cases" class="archive-detail-link"
                     :to="{ name: 'batch-archives', params: { batchId: 'ungrouped' } }">
          查看历史未分组档案（{{ data.ungrouped.total_cases }}）
        </router-link>
      </header>
      <el-table v-loading="loading" :data="data?.days ?? []" row-key="day"
                :empty-text="loading ? '正在读取大档案' : '还没有日期大档案，请从新建批量入档开始'">
        <el-table-column label="日期大档案" min-width="220">
          <template #default="{ row }">
            <router-link class="archive-detail-link" :to="dayPath(row)">{{ row.day }}</router-link>
            <small class="cell-secondary">每天一个大档案</small>
          </template>
        </el-table-column>
        <el-table-column prop="batch_count" label="子档案（批次）" width="130" />
        <el-table-column prop="total_cases" label="公司档案" width="100" />
        <el-table-column prop="needs_review" label="待复核" width="92" />
        <el-table-column prop="recognized" label="已识别" width="92" />
        <el-table-column prop="issue_cases" label="有问题" width="92" />
        <el-table-column label="操作" width="120" fixed="right">
          <template #default="{ row }">
            <router-link class="archive-detail-link" :to="dayPath(row)">进入大档案</router-link>
          </template>
        </el-table-column>
      </el-table>
    </section>
  </section>
</template>
