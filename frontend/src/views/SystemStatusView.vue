<script setup lang="ts">
import { RouterLink } from 'vue-router'
import { useAuthStore } from '../stores/auth'
import SystemHealthPanel from '../components/SystemHealthPanel.vue'

const auth = useAuthStore()
</script>

<template>
  <section class="system-overview">
    <header><h1>系统概览</h1><p>检查 API 服务、数据库连接和迁移状态。</p></header>
    <SystemHealthPanel />
    <RouterLink
      v-if="auth.activeWorkspace?.role === 'admin' && auth.activeWorkspace.status === 'active'"
      to="/admin/system-logs"
    >查看运行日志 →</RouterLink>
  </section>
</template>

<style scoped lang="scss">
@use '../styles/variables' as *;
.system-overview {
  max-width: 1080px; margin: 0 auto; padding: clamp(24px, 4vw, 52px) clamp(18px, 4.3vw, 58px) 44px;
  h1 { @include page-title; margin: 0 0 7px; }
  header p { color: $muted; margin: 0 0 1.5rem; }
  > a { display: inline-block; margin-top: 18px; color: $green; font-weight: 600; }
}
</style>
