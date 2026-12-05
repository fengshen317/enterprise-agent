<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { getKnowledgeDocument, type KnowledgeDocument } from '../../api/knowledge'
import DocumentPreview from './DocumentPreview.vue'

const route = useRoute()
const router = useRouter()
const document = ref<KnowledgeDocument>()
const error = ref('')
const page = computed(() => {
  const number = typeof route.query.page === 'string' ? Number(route.query.page) : 0
  return Number.isSafeInteger(number) && number > 0 ? number : undefined
})

watch(() => String(route.params.documentId ?? ''), async (id, _previous, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  document.value = undefined
  error.value = ''
  try {
    const result = await getKnowledgeDocument(id)
    if (current) document.value = result
  } catch {
    if (current) error.value = '无法打开此版本。如果你从问答进入，可以返回查看已保存的摘录。'
  }
}, { immediate: true })
</script>

<template>
  <section class="knowledge-document">
    <RouterLink :to="document ? '/knowledge/' + document.kb_id : '/knowledge'">
      {{ document ? '← 返回知识库' : '← 库目录' }}
    </RouterLink>
    <DocumentPreview
      v-if="document"
      :key="document.id + ':' + page"
      :document="document"
      :initial-page="page"
      @close="router.push('/knowledge/' + document.kb_id)"
    />
    <p
      v-else-if="error"
      role="alert"
    >
      {{ error }}
    </p>
    <p
      v-else
      role="status"
    >
      正在读取原文…
    </p>
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;

.knowledge-document {
  @include page-frame;
  a { display: inline-flex; align-items: center; min-height: 44px; margin-bottom: 10px; color: $green; font-size: 13px; }
  p { color: $muted; font-size: 14px; }
}
</style>
