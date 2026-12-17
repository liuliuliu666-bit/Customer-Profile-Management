<script setup lang="ts">
// 日期大档案内的子档案入口：每次新建入档的上传批次作为一个子档案。
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { can, type CaseBatchList, type CaseBatchSummary } from "./contract";
import { api, session } from "./session";

const route = useRoute();
const day = computed(() => typeof route.params.day === "string" ? route.params.day : "");
const data = ref<CaseBatchList | null>(null);
const loading = ref(false);
const error = ref("");
const canCreate = computed(() => can(session.state.user, "case.create"));
let active: AbortController | null = null;

const stats = computed(() => {
  const items = data.value?.items ?? [];
  return [
    { label: "子档案（批次）", value: items.length },
    { label: "公司档案", value: items.reduce((sum, item) => sum + item.total_cases, 0) },
    { label: "待复核", value: items.reduce((sum, item) => sum + item.needs_review, 0) },
    { label: "有问题", value: items.reduce((sum, item) => sum + item.issue_cases, 0) }
  ];
});

async function load() {
  active?.abort();
  const request = new AbortController();
  active = request;
  loading.value = true;
  error.value = "";
  try {
    data.value = await api.listCaseBatches(day.value, request.signal);
  } catch (failure) {
    if (!request.signal.aborted) error.value = failure instanceof Error ? failure.message : "无法读取批次档案";
  } finally {
    if (active === request) loading.value = false;
  }
}

function batchPath(batch: CaseBatchSummary | number) {
  return { name: "batch-archives", params: { batchId: String(typeof batch === "number" ? batch : batch.id) } };
}

watch(day, load, { immediate: true });
onBeforeUnmount(() => active?.abort());
</script>

<template>
  <section class="archives-page" aria-labelledby="case-batches-heading">
    <header class="page-heading">
      <div>
        <h1 id="case-batches-heading">{{ day }} 大档案</h1>
        <p class="subtle">本日期内每次新建入档会生成一个子档案，子档案内保存本次批次的公司档案。</p>
      </div>
      <div class="bond-actions">
        <router-link class="el-button" :to="{ name: 'case-batches' }">返回大档案列表</router-link>
        <el-button :loading="loading" @click="load">刷新</el-button>
        <router-link class="el-button" to="/">全部档案</router-link>
        <router-link v-if="canCreate" class="el-button el-button--primary" :to="{ name: 'new-case' }">新建入档</router-link>
      </div>
    </header>

    <div class="archive-stats" aria-label="日期大档案统计">
      <div v-for="item in stats" :key="item.label">
        <span>{{ item.label }}</span>
        <strong>{{ item.value }}</strong>
      </div>
    </div>

    <div v-if="error" class="list-error">
      <el-alert :title="error" type="error" show-icon :closable="false" />
      <el-button @click="load">重试</el-button>
    </div>

    <section class="archive-card case-batch-list" aria-label="子档案清单">
      <header class="archive-card-head">
        <div>
          <h2>子档案（上传批次）</h2>
          <p class="subtle">点击子档案进入后，只显示该次上传创建的公司档案。</p>
        </div>
      </header>
      <el-table v-loading="loading" :data="data?.items ?? []" row-key="id"
                :empty-text="loading ? '正在读取子档案' : '这一天还没有上传批次，请从新建入档开始上传'">
        <el-table-column label="子档案名称" min-width="280">
          <template #default="{ row }">
            <router-link class="archive-detail-link" :to="batchPath(row)">{{ row.name }}</router-link>
            <small v-if="row.note" class="cell-secondary">{{ row.note }}</small>
          </template>
        </el-table-column>
        <el-table-column label="创建时间" min-width="170">
          <template #default="{ row }">{{ row.created_at ? new Date(row.created_at).toLocaleString('zh-CN', { hour12: false }) : '—' }}</template>
        </el-table-column>
        <el-table-column prop="owner_username" label="创建用户" min-width="120">
          <template #default="{ row }">{{ row.owner_username || '—' }}</template>
        </el-table-column>
        <el-table-column prop="total_cases" label="公司档案" width="100" />
        <el-table-column prop="needs_review" label="待复核" width="92" />
        <el-table-column prop="recognized" label="已识别" width="92" />
        <el-table-column prop="issue_cases" label="有问题" width="92" />
        <el-table-column label="操作" width="110" fixed="right">
          <template #default="{ row }">
            <router-link class="archive-detail-link" :to="batchPath(row)">进入子档案</router-link>
          </template>
        </el-table-column>
      </el-table>
    </section>
  </section>
</template>

<style scoped>
.case-batch-list :deep(.archive-card-head) { align-items: flex-start; }
.case-batch-list :deep(.archive-card-head h2) { margin-bottom: 4px; }
</style>
