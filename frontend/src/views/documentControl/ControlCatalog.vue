<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { listAllKnowledgeBases, type KnowledgeBase } from '../../api/knowledge'
import { useAuthStore } from '../../stores/auth'
import CreateLibraryDialog from './CreateLibraryDialog.vue'

const auth = useAuthStore()
const canCreate = computed(() => auth.activeWorkspace?.role === 'admin' && auth.activeWorkspace.status === 'active')
const entries = ref<KnowledgeBase[]>([])
const query = ref('')
const libraries = computed(() => {
  const search = query.value.trim().toLowerCase()
  return entries.value.filter(entry => [entry.name, entry.control_owner].some(value => value?.toLowerCase().includes(search)))
})
const loading = ref(false)
const error = ref('')
const editing = ref(false)
let alive = true

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const rows = await listAllKnowledgeBases()
    if (alive) entries.value = rows.filter(item => item.control_kind)
  } catch (value) {
    if (alive) error.value = value instanceof Error ? value.message : '无法读取知识库。'
  } finally {
    loading.value = false
  }
}

void load()
onBeforeUnmount(() => { alive = false })
</script>

<template>
  <header class="document-control__heading">
    <h1>知识库总览</h1>
    <button
      v-if="canCreate"
      type="button"
      class="document-control__primary"
      @click="editing = true"
    >
      新建知识库
    </button>
  </header>

  <div class="document-control__toolbar">
    <input
      v-model="query"
      type="search"
      placeholder="搜索库名称、部门或项目"
      aria-label="搜索库名称、部门或项目"
    />
    <small
      v-if="!error && !loading"
      role="status"
    >{{ libraries.length }} 个知识库</small>
  </div>
  <p
    v-if="error"
    class="document-control__error"
    role="alert"
  >
    {{ error }} <button
      type="button"
      @click="load"
    >
      重试
    </button>
  </p>
  <p
    v-else-if="loading"
    role="status"
  >
    正在读取知识库…
  </p>
  <div
    v-else-if="libraries.length"
    class="document-control__catalog-grid"
  >
    <RouterLink
      v-for="entry in libraries"
      :key="entry.id"
      class="document-control__catalog-card"
      :to="{ name: 'controlled-library', params: { kbId: entry.id } }"
    >
      <strong>{{ entry.name }}</strong>
      <p v-if="entry.description">{{ entry.description }}</p>
      <small>{{ entry.control_owner }} · {{ entry.document_count }} 份现行文件</small>
    </RouterLink>
  </div>
  <p
    v-else
    class="document-control__empty"
  >
    {{ query.trim() ? '没有找到匹配的知识库。' : '暂无可访问的知识库。' }}
  </p>
  <CreateLibraryDialog
    v-if="editing && canCreate"
    @close="editing = false"
  />
</template>
