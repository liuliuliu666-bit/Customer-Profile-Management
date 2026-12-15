<script setup lang="ts">
// 无权限路由的 403 页面，避免静默重定向掩盖权限边界。
</script>

<template>
  <section class="bond-page">
    <header class="bond-page-heading">
      <div>
        <p class="bond-kicker">HTTP 403</p>
        <h1>无权访问</h1>
        <p class="subtle">当前账号没有此页面要求的权限。导航只显示可用入口，直接修改 URL 也会在这里停下。</p>
      </div>
      <router-link class="el-button" to="/">返回档案列表</router-link>
    </header>
  </section>
</template>
