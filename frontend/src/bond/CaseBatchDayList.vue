<script setup lang="ts">
// 日期大档案入口：每天一个大档案，内部按客户公司和自有公司分别保存独立子档案。
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { ElMessage } from "element-plus";
import { can, type CaseBatchDaySummary, type CaseBatchList } from "./contract";
import { api, session } from "./session";

const data = ref<CaseBatchList | null>(null);
const loading = ref(false);
const error = ref("");
const canCreate = computed(() => can(session.state.user, "case.create"));
const canEdit = computed(() => can(session.state.user, "case.edit"));
const renameOpen = ref(false);
const renameTarget = ref<CaseBatchDaySummary | null>(null);
const renameName = ref("");
const renameSaving = ref(false);
const renameError = ref("");
let active: AbortController | null = null;

const stats = computed(() => {
  const days = data.value?.days ?? [];
  const batches = data.value?.items ?? [];
  return [
    { label: "日期大档案", value: days.length },
    { label: "子档案", value: batches.length },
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

function openRename(row: CaseBatchDaySummary) {
  renameTarget.value = row;
  renameName.value = row.custom_name || "";
  renameError.value = "";
  renameOpen.value = true;
}

async function saveRename() {
  if (!renameTarget.value || renameSaving.value) return;
  renameSaving.value = true;
  renameError.value = "";
  try {
    await api.renameCaseBatchDay(renameTarget.value.day, renameName.value);
    renameOpen.value = false;
    ElMessage.success("大档案名称已保存");
    await load();
  } catch (failure) {
    renameError.value = failure instanceof Error ? failure.message : "无法保存大档案名称";
  } finally {
    renameSaving.value = false;
  }
}

onMounted(load);
onBeforeUnmount(() => active?.abort());
</script>

<template>
  <section class="archives-page" aria-labelledby="case-batch-days-heading">
    <header class="page-heading">
      <div>
        <h1 id="case-batch-days-heading">大档案</h1>
        <p class="subtle">每天一个日期大档案；客户公司和自有公司分别进入当天大档案下的独立子档案。大档案和子档案名称均可自定义。</p>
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
          <p class="subtle">点击日期进入当天大档案，再选择客户公司或自有公司子档案。</p>
        </div>
        <router-link v-if="data?.ungrouped.total_cases" class="archive-detail-link"
                     :to="{ name: 'batch-archives', params: { batchId: 'ungrouped' } }">
          查看历史未分组档案（{{ data.ungrouped.total_cases }}）
        </router-link>
      </header>
      <el-table v-loading="loading" :data="data?.days ?? []" row-key="day"
                :empty-text="loading ? '正在读取大档案' : '还没有日期大档案，请从新建批量入档开始'">
        <el-table-column label="大档案名称" min-width="240">
          <template #default="{ row }">
            <router-link class="archive-detail-link" :to="dayPath(row)">{{ row.name }}</router-link>
            <small class="cell-secondary">{{ row.custom_name ? `日期：${row.day}` : "每天一个大档案" }}</small>
          </template>
        </el-table-column>
        <el-table-column prop="batch_count" label="子档案数" width="130" />
        <el-table-column prop="total_cases" label="公司档案" width="100" />
        <el-table-column prop="needs_review" label="待复核" width="92" />
        <el-table-column prop="recognized" label="已识别" width="92" />
        <el-table-column prop="issue_cases" label="有问题" width="92" />
        <el-table-column label="操作" width="180" fixed="right">
          <template #default="{ row }">
            <div class="archive-row-actions">
              <el-button v-if="canEdit" link type="primary" @click="openRename(row)">重命名</el-button>
              <router-link class="archive-detail-link" :to="dayPath(row)">进入大档案</router-link>
            </div>
          </template>
        </el-table-column>
      </el-table>
    </section>

    <el-dialog v-model="renameOpen" title="自定义大档案名称" width="min(460px, 92vw)" @closed="renameError = ''">
      <div class="bond-rename-field">
        <label for="bond-day-archive-name">大档案名称</label>
        <el-input id="bond-day-archive-name" v-model="renameName" maxlength="120" clearable show-word-limit
                  placeholder="留空恢复使用日期" @keyup.enter="saveRename" />
        <p class="subtle">{{ renameTarget?.day }} · 留空则恢复显示日期。</p>
      </div>
      <el-alert v-if="renameError" :title="renameError" type="error" :closable="false" show-icon />
      <template #footer>
        <el-button :disabled="renameSaving" @click="renameOpen = false">取消</el-button>
        <el-button type="primary" :loading="renameSaving" @click="saveRename">保存名称</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.archive-row-actions { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.bond-rename-field { display: grid; gap: 8px; }
.bond-rename-field > label { font-weight: 600; }
</style>
