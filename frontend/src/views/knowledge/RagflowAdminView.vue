<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { openRagflowAdmin } from '../../api/knowledgeModel'

const error = ref('')
const opening = ref(false)

async function enter() {
  if (opening.value) return
  opening.value = true
  error.value = ''
  try {
    const url = await openRagflowAdmin()
    window.location.replace(url)
  } catch (value) {
    error.value = value instanceof Error ? value.message : '打开 RAGFlow 后台失败'
  } finally {
    opening.value = false
  }
}

onMounted(enter)
</script>

<template>
  <section
    class="ragflow-admin"
    aria-labelledby="ragflow-admin-title"
  >
    <h1 id="ragflow-admin-title">
      RAGFlow 管理后台
    </h1>
    <p>使用工作台管理员身份进入，无需再次输入 RAGFlow 账号密码。</p>
    <p
      v-if="error"
      role="alert"
    >
      {{ error }}
    </p>
    <p
      v-else
      role="status"
    >
      正在打开 RAGFlow 后台…
    </p>
    <button
      :disabled="opening"
      @click="enter"
    >
      {{ opening ? '正在打开…' : '重新打开后台' }}
    </button>
    <RouterLink to="/account/models?section=embedding">返回向量模型配置</RouterLink>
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
  p { line-height: 1.7; margin: 0; }
  a { color: $green; text-underline-offset: 3px; }
  button { justify-self: start; padding: .8rem 1.2rem; cursor: pointer; }
}
</style>
