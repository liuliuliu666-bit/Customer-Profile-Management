<script setup lang="ts">
import { useRouter } from "vue-router";
import CaseMaterialForm from "./CaseMaterialForm.vue";
import BatchUpload from "./BatchUpload.vue";
import { caseDetailPath, type CaseUploadResult } from "./contract";
import { handOffUpload } from "./case-upload";
import { session } from "./session";

const router = useRouter();
defineProps<{ mode: "single" | "batch" }>();

function created(result: CaseUploadResult) {
  const number = result.case.case_no;
  handOffUpload(number, session.state.epoch, result);
  void router.replace(caseDetailPath(number, false, result.case.batch_id ? String(result.case.batch_id) : ""));
}
</script>

<template>
  <section class="bond-intake" aria-labelledby="new-case-heading">
    <header class="page-heading bond-intake-heading">
      <div>
        <h1 id="new-case-heading">新建入档</h1>
        <p class="subtle">上传公司材料，建档后可在档案详情查看识别进度。</p>
      </div>
      <router-link class="el-button" to="/">返回列表</router-link>
    </header>
    <nav class="bond-intake-modes" aria-label="入档模式">
      <router-link :to="{ name: 'new-case' }" :aria-current="mode === 'single' ? 'page' : undefined">单档案上传</router-link>
      <router-link :to="{ name: 'batch-upload' }" :aria-current="mode === 'batch' ? 'page' : undefined">批量上传（文件夹 / 混合合集 / 容器）</router-link>
    </nav>
    <div class="bond-intake-grid">
      <div class="bond-intake-main">
        <div v-if="mode === 'single'" class="archive-card case-panel bond-upload-card">
          <h2>单档案上传</h2>
          <CaseMaterialForm @completed="created" @cancel="router.push('/')" />
        </div>
        <BatchUpload v-else />
      </div>
      <aside class="bond-intake-aside" aria-label="上传帮助">
        <section class="archive-card case-panel">
          <h2>{{ mode === "single" ? "建议上传" : "整理公司目录、文件夹合集、混合合集与单文件容器" }}</h2>
          <ol v-if="mode === 'single'">
            <li>公司注册文件（Articles / Certificate）</li>
            <li>EIN 税号信（CP575 / CP575G）</li>
            <li>证件正面与反面</li>
            <li>邮箱或电话说明</li>
          </ol>
          <ol v-else>
            <li>每家公司使用一个文件夹，保留内部子目录。</li>
            <li>没有地址表时使用「文件夹合集（无需地址表）」，选择直接包含公司子目录的上级文件夹，例如 11.4。</li>
            <li>可同时拖入多个公司目录，也可逐个添加；有公司地址表时继续使用「文件夹 + 公司地址表」。</li>
            <li>文件夹里同时有公司目录、Excel、压缩包时使用「混合合集」；服务端自动展开压缩包、解析 Excel 并生成统一预览。</li>
            <li>如果只有单个文件，使用「单个容器文件」；支持 ZIP 公司目录、XLSX/XLSM 与 DOCX 内嵌附件、PDF EmbeddedFiles 或按页拆分。</li>
          </ol>
        </section>
        <section class="archive-card case-panel">
          <h2>{{ mode === "single" ? "识别与校验" : "上传和续传" }}</h2>
          <p class="subtle">{{ mode === "single" ? "提交后在档案详情核对字段和来源。缺件或有冲突的材料可转人工复核。"
            : "文件夹批次和文件夹合集在后台切换页面可继续上传，刷新后重新选择原目录可续传；ZIP/Office/PDF 容器先给出解析预览，可调整公司分组，确认后才建档和识别。" }}</p>
        </section>
      </aside>
    </div>
  </section>
</template>
