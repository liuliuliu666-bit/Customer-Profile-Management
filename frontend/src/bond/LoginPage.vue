<script setup lang="ts">
import { computed, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { routeAfterLogin } from "./contract";
import { session } from "./session";
import { localRecognition, recognitionLabel } from "./recognition-mode";

const route = useRoute();
const router = useRouter();
const username = ref("");
const password = ref("");
const loading = ref(false);
const error = ref("");
const demo = import.meta.env.VITE_BOND_DEMO === "1";
const message = computed(() => error.value || (route.query.logout === "unconfirmed" ? "本机已清除页面会话，后端退出请求未获确认"
  : route.query.expired === "1" ? "会话已过期，请重新登录"
  : session.state.phase === "unavailable" ? "暂时无法连接 BOND 后端，请检查本机服务后重试" : ""));

async function signIn() {
  if (loading.value) return;
  error.value = "";
  if (!username.value.trim() || !password.value) {
    error.value = "请输入用户名和密码";
    return;
  }
  loading.value = true;
  try {
    const user = await session.login(username.value.trim(), password.value);
    password.value = "";
    await router.replace(routeAfterLogin(route.query.next, user));
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "登录失败，请重试";
  } finally {
    loading.value = false;
  }
}
</script>

<template>
  <main class="bond-login">
    <section class="bond-login-brand">
      <div class="brand-lockup"><span class="brand-mark">B</span><strong>BOND</strong></div>
      <div class="login-intro">
        <h1>公司档案管理</h1>
        <p>集中管理美国公司注册和开户档案，查询材料识别、审核与入档进度。</p>
      </div>
      <ul class="login-capabilities">
        <li><strong>档案查询</strong><span>按档案编号、公司名称或法人查找</span></li>
        <li><strong>进度跟踪</strong><span>查看识别、待复核和已入档状态</span></li>
        <li><strong>资料核对</strong><span>查看必填资料完整度和校验问题</span></li>
      </ul>
    </section>
    <section class="bond-login-form">
      <form class="login-card" aria-labelledby="login-heading" @submit.prevent="signIn">
        <div class="login-card-heading">
          <h2 id="login-heading">登录 BOND</h2>
          <p class="subtle">{{ localRecognition ? recognitionLabel : demo ? "本机体验 · 仅含合成档案" : "使用现有 BOND 账号访问档案工作台" }}</p>
          <p v-if="localRecognition" class="subtle">使用本地识别账号。原件、OCR 和人工复核均保存在此电脑。</p>
        </div>
        <el-alert v-if="message" :title="message" :type="error ? 'error' : 'warning'" :closable="false" show-icon />
        <label for="bond-username">用户名</label>
        <el-input id="bond-username" v-model="username" autocomplete="username" size="large" />
        <label for="bond-password">密码</label>
        <el-input id="bond-password" v-model="password" type="password" show-password autocomplete="current-password" size="large" />
        <el-button type="primary" size="large" native-type="submit" :loading="loading">登录</el-button>
        <router-link class="login-demo-link" to="/register">使用邀请码注册</router-link>
        <a v-if="demo" class="login-demo-link" href="/api/demo/start">直接进入合成档案体验</a>
        <a v-else class="login-demo-link" href="http://127.0.0.1:5182/login">打开本机合成档案体验</a>
      </form>
    </section>
  </main>
</template>
