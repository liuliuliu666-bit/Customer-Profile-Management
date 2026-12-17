<script setup lang="ts">
// 日期大档案内的子档案入口：同账号同日按公司类型隔离，客户公司与自有公司各自保留独立批次。
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { ElMessage } from "element-plus";
import { can, caseBatchTypeLabel, type CaseBatchList, type CaseBatchSummary } from "./contract";
import { api, session } from "./session";

const route = useRoute();
const day = computed(() => typeof route.params.day === "string" ? route.params.day : "");
const data = ref<CaseBatchList | null>(null);
const loading = ref(false);
const error = ref("");
const canCreate = computed(() => can(session.state.user, "case.create"));
const canEdit = computed(() => can(session.state.user, "case.edit"));
const canDelete = computed(() => can(session.state.user, "case.delete"));
const daySummary = computed(() => data.value?.days.find(item => item.day === day.value) ?? null);
const archiveName = computed(() => daySummary.value?.name || day.value);
const dayRenameOpen = ref(false);
const dayRenameName = ref("");
const dayRenameSaving = ref(false);
const dayRenameError = ref("");
const batchRenameOpen = ref(false);
const batchRenameTarget = ref<CaseBatchSummary | null>(null);
const batchRenameName = ref("");
const batchRenameSaving = ref(false);
const batchRenameError = ref("");
const batchDeleteOpen = ref(false);
const batchDeleteTarget = ref<CaseBatchSummary | null>(null);
const batchDeleteSaving = ref(false);
const batchDeleteError = ref("");
let active: AbortController | null = null;

const stats = computed(() => {
  const items = data.value?.items ?? [];
  return [
    { label: "子档案", value: items.length },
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

function batchTypeTag(value?: string): "success" | "warning" | "info" {
  return value === "own" ? "success" : value === "client" ? "warning" : "info";
}

function openDayRename() {
  if (!daySummary.value) return;
  dayRenameName.value = daySummary.value.custom_name || "";
  dayRenameError.value = "";
  dayRenameOpen.value = true;
}

async function saveDayRename() {
  if (dayRenameSaving.value) return;
  dayRenameSaving.value = true;
  dayRenameError.value = "";
  try {
    await api.renameCaseBatchDay(day.value, dayRenameName.value);
    dayRenameOpen.value = false;
    ElMessage.success("大档案名称已保存");
    await load();
  } catch (failure) {
    dayRenameError.value = failure instanceof Error ? failure.message : "无法保存大档案名称";
  } finally {
    dayRenameSaving.value = false;
  }
}

function openBatchRename(row: CaseBatchSummary) {
  batchRenameTarget.value = row;
  batchRenameName.value = row.name;
  batchRenameError.value = "";
  batchRenameOpen.value = true;
}

async function saveBatchRename() {
  if (!batchRenameTarget.value || batchRenameSaving.value) return;
  batchRenameSaving.value = true;
  batchRenameError.value = "";
  try {
    await api.renameCaseBatch(batchRenameTarget.value.id, batchRenameName.value);
    batchRenameOpen.value = false;
    ElMessage.success("日期批次名称已保存");
    await load();
  } catch (failure) {
    batchRenameError.value = failure instanceof Error ? failure.message : "无法保存日期批次名称";
  } finally {
    batchRenameSaving.value = false;
  }
}

function openBatchDelete(row: CaseBatchSummary) {
  batchDeleteTarget.value = row;
  batchDeleteError.value = "";
  batchDeleteOpen.value = true;
}

function clearBatchDelete() {
  batchDeleteTarget.value = null;
  batchDeleteError.value = "";
}

async function confirmBatchDelete() {
  const target = batchDeleteTarget.value;
  if (!target || batchDeleteSaving.value) return;
  batchDeleteSaving.value = true;
  batchDeleteError.value = "";
  try {
    const result = await api.deleteCaseBatch(target.id);
    batchDeleteOpen.value = false;
    ElMessage.success(result.deleted_cases.length
      ? `子档案已删除，${result.deleted_cases.length} 个公司档案已移入回收站`
      : "子档案已删除");
    await load();
  } catch (failure) {
    batchDeleteError.value = failure instanceof Error ? failure.message : "无法删除子档案";
  } finally {
    batchDeleteSaving.value = false;
  }
}

watch(day, load, { immediate: true });
onBeforeUnmount(() => active?.abort());
</script>

<template>
  <section class="archives-page" aria-labelledby="case-batches-heading">
    <header class="page-heading">
      <div>
        <h1 id="case-batches-heading">{{ archiveName }}</h1>
        <p class="subtle">{{ daySummary?.custom_name ? `日期：${day} · ` : "" }}同一账号在当天按公司类型分别归入客户公司、自有公司子档案，彼此隔离并保留独立名称。</p>
      </div>
      <div class="bond-actions">
        <router-link class="el-button" :to="{ name: 'case-batches' }">返回大档案列表</router-link>
        <el-button v-if="canEdit && daySummary" @click="openDayRename">重命名大档案</el-button>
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

    <section class="archive-card case-batch-list" aria-label="日期批次清单">
      <header class="archive-card-head">
        <div>
          <h2>子档案（日期批次）</h2>
          <p class="subtle">客户公司和自有公司分别显示为独立子档案；点击后只显示该子档案内的公司档案。</p>
        </div>
      </header>
      <el-table v-loading="loading" :data="data?.items ?? []" row-key="id"
                :empty-text="loading ? '正在读取子档案' : '这一天还没有子档案，请从新建入档开始上传'">
        <el-table-column label="子档案名称" min-width="280">
          <template #default="{ row }">
            <router-link class="archive-detail-link" :to="batchPath(row)">{{ row.name }}</router-link>
            <small v-if="row.note" class="cell-secondary">{{ row.note }}</small>
          </template>
        </el-table-column>
        <el-table-column label="公司类型" width="120">
          <template #default="{ row }">
            <el-tag :type="batchTypeTag(row.case_type)" effect="plain">{{ caseBatchTypeLabel(row.case_type) }}</el-tag>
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
        <el-table-column label="操作" width="240" fixed="right">
          <template #default="{ row }">
            <div class="archive-row-actions">
              <el-button v-if="canEdit" link type="primary" @click="openBatchRename(row)">重命名</el-button>
              <el-button v-if="canDelete" link type="danger" @click="openBatchDelete(row)">删除</el-button>
              <router-link class="archive-detail-link" :to="batchPath(row)">进入子档案</router-link>
            </div>
          </template>
        </el-table-column>
      </el-table>
    </section>

    <el-dialog v-model="dayRenameOpen" title="自定义大档案名称" width="min(460px, 92vw)" @closed="dayRenameError = ''">
      <div class="bond-rename-field">
        <label for="bond-day-archive-name">大档案名称</label>
        <el-input id="bond-day-archive-name" v-model="dayRenameName" maxlength="120" clearable show-word-limit
                  placeholder="留空恢复使用日期" @keyup.enter="saveDayRename" />
        <p class="subtle">{{ day }} · 留空则恢复显示日期。</p>
      </div>
      <el-alert v-if="dayRenameError" :title="dayRenameError" type="error" :closable="false" show-icon />
      <template #footer>
        <el-button :disabled="dayRenameSaving" @click="dayRenameOpen = false">取消</el-button>
        <el-button type="primary" :loading="dayRenameSaving" @click="saveDayRename">保存名称</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="batchDeleteOpen" title="删除子档案" width="min(480px, 92vw)" @closed="clearBatchDelete">
      <p v-if="batchDeleteTarget">
        <template v-if="batchDeleteTarget.total_cases > 0">
          将删除子档案「{{ batchDeleteTarget.name }}」，其下 {{ batchDeleteTarget.total_cases }} 个公司档案会同时移入回收站，原件保留；
          原编号未被占用时，可从回收站恢复并重新归入同类型子档案。
        </template>
        <template v-else>
          该子档案下没有有效公司档案，删除后不再显示在当天大档案中。
        </template>
      </p>
      <el-alert v-if="batchDeleteError" :title="batchDeleteError" type="error" :closable="false" show-icon />
      <template #footer>
        <el-button :disabled="batchDeleteSaving" @click="batchDeleteOpen = false">取消</el-button>
        <el-button type="danger" :loading="batchDeleteSaving" @click="confirmBatchDelete">确认删除</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="batchRenameOpen" title="自定义日期批次名称" width="min(460px, 92vw)" @closed="batchRenameError = ''">
      <div class="bond-rename-field">
        <label for="bond-date-batch-name">日期批次（子档案）名称</label>
        <el-input id="bond-date-batch-name" v-model="batchRenameName" maxlength="120" clearable show-word-limit
                  placeholder="留空恢复自动名称" @keyup.enter="saveBatchRename" />
        <p class="subtle">留空则按日期和公司类型自动生成，例如「{{ day }} 客户公司批次」或「{{ day }} 自有公司批次」。</p>
      </div>
      <el-alert v-if="batchRenameError" :title="batchRenameError" type="error" :closable="false" show-icon />
      <template #footer>
        <el-button :disabled="batchRenameSaving" @click="batchRenameOpen = false">取消</el-button>
        <el-button type="primary" :loading="batchRenameSaving" @click="saveBatchRename">保存名称</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.case-batch-list :deep(.archive-card-head) { align-items: flex-start; }
.case-batch-list :deep(.archive-card-head h2) { margin-bottom: 4px; }
.archive-row-actions { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.bond-rename-field { display: grid; gap: 8px; }
.bond-rename-field > label { font-weight: 600; }
</style>
