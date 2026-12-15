<script setup lang="ts">
// 注册完成后的静态回执页；账号通过审核前没有会话。
import { useRoute } from "vue-router";

const route = useRoute();
</script>

<template>
  <main class="bond-login">
    <section class="bond-login-brand">
      <div class="brand-lockup"><span class="brand-mark">B</span><strong>BOND</strong></div>
      <div class="login-intro">
        <h1>已提交审核</h1>
        <p>账号创建为待审核状态。管理员启用后即可使用同一用户名和密码登录。</p>
      </div>
    </section>
    <section class="bond-login-form">
      <div class="login-card">
        <div class="login-card-heading">
          <h2>等待管理员审核</h2>
          <p v-if="route.query.username" class="subtle">账号：{{ route.query.username }}</p>
        </div>
        <el-alert title="审核通过前登录会明确提示“账号待审核”" type="warning" :closable="false" show-icon />
        <router-link class="el-button el-button--primary" to="/login">返回登录</router-link>
      </div>
    </section>
  </main>
</template>
