<script setup lang="ts">
// 邀请码注册入口。成功只建立 pending 账号，不创建登录会话。
import { ref } from "vue";
import { useRouter } from "vue-router";
import { api } from "./session";

const router = useRouter();
const invite = ref("");
const displayName = ref("");
const username = ref("");
const password = ref("");
const confirm = ref("");
const busy = ref(false);
const error = ref("");

async function submit() {
  if (busy.value) return;
  error.value = "";
  if (!invite.value.trim() || !displayName.value.trim() || !username.value.trim()) {
    error.value = "请填写邀请码、姓名和用户名";
    return;
  }
  if (password.value.length < 8 || password.value.length > 128) {
    error.value = "密码需为 8–128 位";
    return;
  }
  if (password.value !== confirm.value) {
    error.value = "两次密码不一致";
    return;
  }
  busy.value = true;
  try {
    const { user } = await api.register({
      invite_code: invite.value.trim(),
      display_name: displayName.value.trim(),
      username: username.value.trim(),
      password: password.value
    });
    await router.replace({ name: "pending", query: { username: user.username } });
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : "注册失败，请重试";
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <main class="bond-login">
    <section class="bond-login-brand">
      <div class="brand-lockup"><span class="brand-mark">B</span><strong>BOND</strong></div>
      <div class="login-intro">
        <h1>受邀加入 BOND</h1>
        <p>使用管理员签发的一次性邀请码注册。提交后需要上一级账号审核，通过前不能登录。</p>
      </div>
    </section>
    <section class="bond-login-form">
      <form class="login-card" aria-labelledby="register-heading" @submit.prevent="submit">
        <div class="login-card-heading">
          <h2 id="register-heading">邀请码注册</h2>
          <p class="subtle">邀请码 7 天内有效且只能使用一次</p>
        </div>
        <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
        <label for="register-invite">邀请码</label>
        <el-input id="register-invite" v-model="invite" autocomplete="off" size="large" />
        <label for="register-name">姓名</label>
        <el-input id="register-name" v-model="displayName" autocomplete="name" maxlength="40" size="large" />
        <label for="register-username">用户名</label>
        <el-input id="register-username" v-model="username" autocomplete="username" maxlength="40" size="large" />
        <label for="register-password">密码</label>
        <el-input id="register-password" v-model="password" type="password" show-password
          autocomplete="new-password" size="large" />
        <label for="register-confirm">确认密码</label>
        <el-input id="register-confirm" v-model="confirm" type="password" show-password
          autocomplete="new-password" size="large" />
        <el-button type="primary" size="large" native-type="submit" :loading="busy">提交审核</el-button>
        <router-link class="login-demo-link" to="/login">已有账号，返回登录</router-link>
      </form>
    </section>
  </main>
</template>
