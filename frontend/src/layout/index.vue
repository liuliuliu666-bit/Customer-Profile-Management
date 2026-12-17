<script setup lang="ts">
import { computed, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { menuFor, roleLabel } from "@/bond/contract";
import { session } from "@/bond/session";
import { provideBatchUpload } from "@/bond/use-batch-upload";
import { localRecognition, recognitionLabel } from "@/bond/recognition-mode";

const route = useRoute();
const router = useRouter();
const user = computed(() => session.state.user);
const busy = ref(false);
const demo = import.meta.env.VITE_BOND_DEMO === "1";
const menu = computed(() => menuFor(user.value, demo || localRecognition));
const batch = provideBatchUpload();
const batchProgress = computed(() => {
  const upload = batch.value;
  if (!upload || (!upload.working.value && !upload.remote.value)) return;
  const remote = upload.remote.value;
  const phase = upload.phase.value;
  const processing = upload.processing.value;
  const labels = { restoring: "读取批次", preparing: "准备材料", checking: "校验摘要",
    uploading: "上传中", pausing: "暂停并同步", saving: "正在提交", idle: "等待继续" };
  const status = remote?.status === "completed" ? "已完成" : remote?.status === "cancelled" ? "已取消"
    : remote?.status === "expired" ? "已过期" : labels[phase];
  const bytes = processing?.doneBytes ?? upload.received.value;
  const total = processing?.totalBytes ?? remote?.total_bytes ?? 0;
  return { status, bytes, total, percent: total ? Math.min(100, Math.round(bytes / total * 100)) : 0,
    error: Boolean(upload.error.value) };
});
const pageTitle = computed(() => ({
  dashboard: "仪表盘", accounts: "账号管理", roles: "角色权限", audit: "审计记录",
  owners: "按创建用户查看", "case-batches": "大档案", "batch-day": "日期大档案", "batch-archives": "子档案",
  "case-detail": "档案详情", forbidden: "无权访问"
})[String(route.name)] || "档案管理");

function bytesLabel(bytes: number) {
  return bytes < 1024 ? bytes + " B" : bytes < 1024 ** 2
    ? (bytes / 1024).toFixed(1) + " KB" : (bytes / 1024 ** 2).toFixed(1) + " MB";
}

async function signOut() {
  if (busy.value) return;
  busy.value = true;
  let unconfirmed = false;
  try {
    await session.logout();
  } catch {
    unconfirmed = true;
  } finally {
    busy.value = false;
    await router.replace({ name: "login", query: unconfirmed ? { logout: "unconfirmed" } : {} });
  }
}
</script>

<template>
  <div v-if="user" class="bond-layout">
    <aside class="bond-sidebar" aria-label="工作区导航">
      <router-link class="brand-lockup" to="/"><span class="brand-mark">B</span><strong>BOND</strong></router-link>
      <el-menu :default-active="route.name === 'batch-upload' ? '/new'
        : ['batch-day', 'batch-archives'].includes(String(route.name)) ? '/batches' : route.path" router class="bond-menu">
        <el-menu-item v-for="item in menu" :key="item.path" :index="item.path">{{ item.label }}</el-menu-item>
      </el-menu>
    </aside>
    <div class="bond-main">
      <header class="bond-navbar">
        <div class="account">
          <span>{{ pageTitle }}</span>
          <el-tag v-if="demo" effect="plain">合成档案体验</el-tag>
          <el-tag v-if="localRecognition" effect="plain" type="success">{{ recognitionLabel }}</el-tag>
        </div>
        <div class="account">
          <strong>{{ user.display_name || user.username }}</strong>
          <el-tag :type="user.role === 'superadmin' ? 'danger' : user.role === 'admin' ? 'warning' : 'info'"
            effect="plain">{{ roleLabel(user.role) }}</el-tag>
          <el-button text :loading="busy" @click="signOut">退出登录</el-button>
        </div>
      </header>
      <main class="bond-content">
        <section v-if="batchProgress && route.name !== 'batch-upload'" class="bond-global-batch" aria-label="全局批量上传进度">
          <div>
            <strong>批量上传 · {{ batchProgress.error && batchProgress.status === "等待继续" ? "已暂停，待处理" : batchProgress.status }}</strong>
            <span v-if="batchProgress.total">{{ bytesLabel(batchProgress.bytes) }} / {{ bytesLabel(batchProgress.total) }}</span>
          </div>
          <el-progress v-if="batchProgress.total" :percentage="batchProgress.percent" />
          <router-link class="archive-detail-link" :to="{ name: 'batch-upload' }">返回批量上传</router-link>
        </section>
        <router-view :key="session.state.epoch" />
      </main>
    </div>
  </div>
</template>
