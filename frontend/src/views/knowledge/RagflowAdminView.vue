<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { getRagflowAdminAccess, type RagflowAdminAccess } from '../../api/knowledgeModel'

const access = ref<RagflowAdminAccess | null>(null)
const error = ref('')
const localBrowser = ['localhost', '127.0.0.1', '[::1]'].includes(window.location.hostname)
const passwordCommand = 'docker compose exec ragflow cat /var/lib/ea-ragflow-admin/admin-password'

onMounted(async () => {
  try { access.value = await getRagflowAdminAccess() }
  catch (value) { error.value = value instanceof Error ? value.message : '读取后台入口失败' }
})
</script>

<template>
  <section
    class="ragflow-admin"
    aria-labelledby="ragflow-admin-title"
  >
    <h1 id="ragflow-admin-title">
      RAGFlow 管理后台
    </h1>
    <p>用于查看解析任务、模型与服务账号。只有系统管理员能查看此入口说明。</p>
    <RouterLink to="/admin/knowledge-model">管理知识库模型 ↗</RouterLink>
    <p
      v-if="error"
      role="alert"
    >
      {{ error }}
    </p>
    <template v-if="access">
      <section class="ragflow-admin__panel">
        <h2>在部署电脑上访问</h2>
        <p>在运行 Docker 的电脑上打开以下地址。后台使用独立的 RAGFlow 账号登录。</p>
        <code>{{ access.local_url }}</code>
        <a
          v-if="localBrowser"
          :href="access.local_url"
          target="_blank"
          rel="noopener noreferrer"
        >打开本机 RAGFlow 后台 ↗</a>
        <p v-else>
          你正在通过远程地址访问工作台；此处的 127.0.0.1 指部署电脑，不是你当前的电脑。
        </p>
      </section>
      <section class="ragflow-admin__panel">
        <h2>从其他电脑访问</h2>
        <p>可先远程桌面连接部署电脑，或在当前电脑建立 SSH 隧道，再打开上方地址。</p>
        <pre>ssh -N -L {{ access.local_port }}:127.0.0.1:{{ access.local_port }} 部署账号@部署电脑地址</pre>
        <p>部署账号和地址使用你已有的 SSH 配置。Funnel 工作台入口不包含 RAGFlow 后台。</p>
      </section>
      <section class="ragflow-admin__panel">
        <h2>登录账号</h2>
        <p>已有运维账号请直接登录。初始管理员为 admin@ragflow.io，首次部署生成的密码可在部署电脑终端读取：</p>
        <pre>{{ passwordCommand }}</pre>
        <p>如果已经修改过密码，请使用修改后的密码；工作台不会在页面展示服务密钥或后台口令。</p>
        <p>工作台文档和模型属于服务账号的团队。运维账号需加入对应团队后查看，超级管理员页面用于账号与服务管理。</p>
      </section>
    </template>
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.ragflow-admin {
  max-width: 1060px;
  margin: 0 auto;
  padding: clamp(1.5rem, 4vw, 3.25rem);
  color: $ink;
  display: grid;
  gap: 1rem;
  h1 { @include page-title; margin: 0; }
  h2 { font-size: 1.1rem; margin: 0; }
  p { line-height: 1.7; margin: 0; }
  a { color: $green; text-underline-offset: 3px; }
  pre, code { white-space: pre-wrap; overflow-wrap: anywhere; }
  &__panel {
    display: grid;
    gap: .85rem;
    padding: 1.5rem;
    border: 1px solid $line;
    border-radius: $panel-radius;
    background: $surface;
  }
}
</style>
