<script setup lang="ts">
// 只读审计列表；服务端按普通账号、管理员和超级管理员范围过滤。
import { onMounted, reactive, ref } from "vue";
import type { AuditEntry } from "./contract";
import { api, session } from "./session";

const rows = ref<AuditEntry[]>([]);
const total = ref(0);
const loading = ref(false);
const error = ref("");
const filters = reactive({ action: "", account: "", case_no: "" });
const page = ref(1);
const pageSize = 50;
const actionLabels: Record<string, string> = {
  "auth.login.success": "登录成功", "auth.login.failure": "登录失败", "auth.logout": "退出",
  "account.register": "注册", "account.approve": "审核通过", "account.disable": "禁用",
  "account.enable": "启用", "account.password_reset": "重置密码", "account.unlock": "解锁",
  "account.role_change": "角色变化", "account.permission_change": "权限变化",
  "case.access_cross": "跨账号读取", "case.access_denied": "越权尝试", "case.create": "创建档案",
  "case.reprocess": "重跑识别", "address.collect": "采集证据", "address.retry": "重试证据",
  "address.manual": "人工补图", "address.invalidate": "标无效", "address.batch_resume": "恢复队列",
  "address.takeover_open": "打开接管", "address.takeover_resume": "恢复接管",
  "address.collect_auto": "打开档案触发自动采集",
  "address.auto": "切换自动采集", "address.auto_settings": "修改调度设置",
  "address.backfill_create": "创建全库补跑", "address.backfill_pause": "暂停全库补跑",
  "address.backfill_resume": "恢复全库补跑", "address.backfill_cancel": "取消全库补跑",
  "address.backfill_concurrency": "调整补跑并发",
  "config.smarty": "修改 Smarty", "role_policy.publish": "发布主体角色策略"
};

const label = (action: string) => actionLabels[action] || action;
const date = (value: number) => new Date(value * 1000).toLocaleString("zh-CN", { hour12: false });

async function load() {
  loading.value = true;
  error.value = "";
  try {
    const result = await api.audit({ ...filters, limit: pageSize, offset: (page.value - 1) * pageSize });
    rows.value = result.items;
    total.value = result.total;
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "读取审计失败";
  } finally {
    loading.value = false;
  }
}

function search() {
  page.value = 1;
  void load();
}

onMounted(load);
</script>

<template>
  <section class="bond-page">
    <header class="bond-page-heading">
      <div>
        <p class="bond-kicker">只追加记录</p>
        <h1>审计记录</h1>
        <p class="subtle">
          {{ session.state.user?.role === "user" ? "仅本人相关" :
            session.state.user?.role === "admin" ? "普通账号范围" : "全量记录" }}
        </p>
      </div>
    </header>
    <div class="account-toolbar">
      <el-input v-model="filters.account" clearable placeholder="账号" @keyup.enter="search" />
      <el-input v-model="filters.case_no" clearable placeholder="档案编号" @keyup.enter="search" />
      <el-select v-model="filters.action" clearable placeholder="动作">
        <el-option v-for="(text, key) in actionLabels" :key="key" :label="text" :value="key" />
      </el-select>
      <el-button @click="search">查询</el-button>
      <span class="subtle">共 {{ total }} 条</span>
    </div>
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
    <el-table v-loading="loading" :data="rows" row-key="id">
      <el-table-column label="时间" width="170"><template #default="{ row }">{{ date(row.created_at) }}</template></el-table-column>
      <el-table-column prop="actor" label="操作者" min-width="120" />
      <el-table-column prop="target" label="目标账号" min-width="120" />
      <el-table-column label="动作" min-width="130"><template #default="{ row }">{{ label(row.action) }}</template></el-table-column>
      <el-table-column prop="case_no" label="档案" min-width="120" />
      <el-table-column prop="resource" label="资源" min-width="180" show-overflow-tooltip />
      <el-table-column label="结果" width="90">
        <template #default="{ row }"><el-tag :type="row.outcome === 'success' ? 'success' : 'danger'">{{ row.outcome }}</el-tag></template>
      </el-table-column>
      <el-table-column prop="ip" label="IP" width="130" />
    </el-table>
    <el-pagination v-if="total > pageSize" v-model:current-page="page" :page-size="pageSize" :total="total"
      layout="prev, pager, next" @current-change="load" />
  </section>
</template>
