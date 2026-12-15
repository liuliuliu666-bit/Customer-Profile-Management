<script setup lang="ts">
// 档案详情的材料包预览及本机保存。所有预览和文件均通过当前会话获取。
import { ref } from "vue";
import type { CasePackage } from "./contract";
import { api } from "./session";
import { directoryPicker, downloadCaseManifest, saveCasePackage } from "./sorting-delivery";

const props = defineProps<{ caseNo: string; types?: Record<string, string> }>();
const plan = ref<CasePackage>();
const busy = ref(false);
const open = ref(false);
const error = ref("");
const feedback = ref("");

const SOURCE: Record<CasePackage["name_source"], string> = {
  case_number: "目录前段沿用档案编号里的日期与当日序号。",
  legacy_number: "目录前段完整沿用旧档案编号，包括类型字母。",
  case_number_fallback: "旧编号无法解析日期与序号，回退使用档案编号作为目录前段。"
};

async function preview() {
  open.value = true;
  busy.value = true;
  error.value = "";
  feedback.value = "";
  plan.value = undefined;
  try { plan.value = await api.casePackage(props.caseNo); }
  catch (failure) { error.value = failure instanceof Error ? failure.message : "无法预览材料包"; }
  finally { busy.value = false; }
}

async function save(directory: boolean) {
  if (!plan.value || busy.value || !plan.value.ready) return;
  busy.value = true;
  error.value = "";
  try {
    const target = directory ? await directoryPicker() : undefined;
    await saveCasePackage(props.caseNo, plan.value, target);
    feedback.value = target ? "已写入目录并核对原件摘要。" : "已交给浏览器下载。";
  } catch (failure) {
    if (!(failure instanceof DOMException && failure.name === "AbortError")) {
      error.value = failure instanceof Error ? failure.message : "保存失败";
    }
  } finally { busy.value = false; }
}

async function downloadManifest() {
  if (!plan.value || busy.value) return;
  busy.value = true;
  error.value = "";
  try { await downloadCaseManifest(props.caseNo, plan.value); }
  catch (failure) { error.value = failure instanceof Error ? failure.message : "无法下载导出清单"; }
  finally { busy.value = false; }
}

async function openOriginal(documentId: number) {
  try {
    const data = await (await api.documentFile(documentId)).blob();
    const url = URL.createObjectURL(data);
    window.open(url, "_blank");
    setTimeout(() => URL.revokeObjectURL(url), 30_000);
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "无法打开原件";
  }
}
</script>

<template>
  <el-button @click="preview">导出标准材料包</el-button>
  <el-dialog v-model="open" title="标准材料包预览">
    <p v-if="busy && !plan">正在读取接收清单…</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="feedback" role="status">{{ feedback }}</p>
    <template v-if="plan">
      <p v-if="plan.folder">{{ plan.folder }}</p>
      <p>{{ plan.items.length }} 份原件 + {{ plan.manifest_count }} 份导出清单 · {{ plan.rejected.length }} 项拒收</p>
      <p v-if="plan.name_basis === 'company' || plan.name_basis === 'manual'">{{ SOURCE[plan.name_source] }}</p>
      <p v-else role="status">未确认公司法定名，目录仅用档案编号，导出不受影响。</p>
      <p v-if="plan.exceptions.length" role="status">以下 {{ plan.exceptions.length }} 件材料类型或归属未确认，已按原文件名一并导出，可稍后在材料类型处修正。</p>
      <p>导出清单 manifest.json 记录原文件名、导出名、材料类型、核对状态、拒收原因和 SHA-256 摘要，可用于追溯改名、查漏件并核对导出副本与原件一致。清单留在系统，单独下载，不放进成品目录或 ZIP。</p>
      <p v-if="plan.historical">包含历史档案。早期去重记录仅按现存可追溯原件导出。</p>
      <ol>
        <li v-for="item in plan.items" :key="item.export_name">
          {{ item.original_name }} → {{ item.export_name }} · {{ types?.[item.kind] || item.kind }}
          · {{ { automatic: "自动分类", manual: "人工确认", pending: "待复核" }[item.review] }}
        </li>
      </ol>
      <template v-if="plan.exceptions.length">
        <p>未确认类型或归属的材料（已按原文件名一并导出）</p>
        <ul>
          <li v-for="item in plan.exceptions" :key="item.document_id">
            {{ item.original_name }} · {{ item.message }}
            <el-button link type="primary" @click="openOriginal(item.document_id)">打开原件</el-button>
          </li>
        </ul>
      </template>
      <template v-if="plan.rejected.length">
        <p>拒收材料</p>
        <ul><li v-for="(item, index) in plan.rejected" :key="index">{{ item.original_name }} · {{ item.reason }}</li></ul>
      </template>
      <el-button type="primary" :disabled="busy || !plan.ready" @click="save(true)">选目录保存</el-button>
      <el-button :disabled="busy || !plan.ready" @click="save(false)">下载 ZIP</el-button>
      <el-button :disabled="busy" @click="downloadManifest">下载导出清单</el-button>
    </template>
  </el-dialog>
</template>
