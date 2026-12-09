<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { getKnowledgeBase, listAllKnowledgeBases, type KnowledgeBase } from '../../api/knowledge'
import DocumentsTab from './DocumentsTab.vue'
import ParserConfigTab from './ParserConfigTab.vue'
import RetrievalTestTab from './RetrievalTestTab.vue'
import KnowledgeVectorRebuildPanel from './KnowledgeVectorRebuildPanel.vue'
import { contentReadOnly, errorLabel, statusLabel } from './knowledgeUi'

type TabKey = 'documents' | 'parser' | 'vector' | 'retrieval'

const route = useRoute()
const router = useRouter()
const kbId = computed(() => String(route.params.kbId ?? ''))
const kb = ref<KnowledgeBase | null>(null)
const directory = ref<KnowledgeBase[]>([])
const directoryError = ref('')
const groups = computed(() => [
  { name: '空间共享', bases: directory.value.filter(item => item.visibility === 'workspace') },
  { name: '我的私有', bases: directory.value.filter(item => item.visibility === 'private') },
])
const loading = ref(false)
const error = ref('')
const tab = ref<TabKey>('documents')
const activeTab = computed(() => {
  if (!kb.value?.can_manage || (contentReadOnly(kb.value.migration_phase) && ['parser', 'vector'].includes(tab.value))) return 'documents'
  return tab.value
})
let alive = true
let revision = 0

const tabs: { key: TabKey; label: string }[] = [
  { key: 'documents', label: '文档管理' },
  { key: 'parser', label: '解析配置' },
  { key: 'vector', label: '向量模型' },
  { key: 'retrieval', label: '检索测试' },
]

function readTab(): TabKey {
  const value = String(route.query.tab ?? '')
  return value === 'parser' || value === 'vector' || value === 'retrieval' ? value : 'documents'
}

async function loadBase(): Promise<void> {
  if (!kbId.value) return
  const token = ++revision
  loading.value = true; error.value = ''
  try {
    const value = await getKnowledgeBase(kbId.value)
    if (!alive || token !== revision) return
    if (value.control_kind) await router.replace({ name: 'controlled-library', params: { kbId: value.id } })
    else kb.value = value
  } catch (value) { if (alive && token === revision) error.value = value instanceof Error ? value.message : '无法读取知识库' }
  finally { if (alive && token === revision) loading.value = false }
}

async function loadDirectory(): Promise<void> {
  directoryError.value = ''
  try {
    const rows = await listAllKnowledgeBases()
    if (alive) directory.value = rows.filter(item => !item.control_kind)
  } catch (value) {
    if (alive) directoryError.value = value instanceof Error ? value.message : '无法读取库目录'
  }
}

function onSettingsChanged(): void {
  void loadBase()
  void loadDirectory()
}

async function selectTab(key: TabKey): Promise<void> {
  tab.value = key
  await router.replace({ query: { ...route.query, tab: key } })
}

watch(() => route.query.tab, () => { tab.value = readTab() }, { immediate: true })
watch(kbId, () => {
  kb.value = null
  void loadBase()
}, { immediate: true })
void loadDirectory()
onBeforeUnmount(() => { alive = false; revision++ })
</script>

<template>
  <section class="knowledge-detail">
    <nav
      class="knowledge-detail__directory"
      aria-label="库目录"
    >
      <RouterLink
        class="knowledge-detail__catalog-link"
        to="/knowledge"
      >库目录 <span aria-hidden="true">↗</span></RouterLink>
      <template
        v-for="group in groups"
        :key="group.name"
      >
        <div
          v-if="group.bases.length"
          class="knowledge-detail__group"
        >
          <h2>{{ group.name }}</h2>
          <ul>
            <li
              v-for="item in group.bases"
              :key="item.id"
            >
              <RouterLink :to="'/knowledge/' + item.id">
                {{ item.name }}
              </RouterLink>
            </li>
          </ul>
        </div>
      </template>
      <p
        v-if="directoryError"
        class="knowledge-detail__error"
        role="alert"
      >
        {{ directoryError }}
        <button
          type="button"
          @click="loadDirectory"
        >
          重试
        </button>
      </p>
    </nav>
    <div class="knowledge-detail__workspace">
      <header class="knowledge-detail__heading">
        <div>
          <RouterLink
            class="knowledge-detail__back"
            to="/knowledge"
          >← 库目录</RouterLink>
          <h1>{{ kb?.name ?? '知识库' }}</h1>
          <p
            v-if="kb?.description"
            class="knowledge-detail__description"
          >
            {{ kb.description }}
          </p>
        </div>
        <div
          v-if="kb"
          class="knowledge-detail__actions"
        >
          <button
            v-if="activeTab !== 'documents'"
            class="knowledge-detail__ask"
            type="button"
            @click="selectTab('documents')"
          >
            返回文档
          </button>
          <RouterLink
            v-if="kb.status === 'ready'"
            class="knowledge-detail__ask"
            :to="{ path: '/chat', query: { knowledge_base_id: kb.id } }"
          >
            用这个库提问 <span aria-hidden="true">↗</span>
          </RouterLink>
          <details
            v-if="kb.can_manage"
            class="knowledge-detail__maintenance"
          >
            <summary>维护设置</summary>
            <nav
              class="knowledge-detail__tabs"
              aria-label="知识库操作"
            >
              <button
                v-for="item in tabs.filter(option => !contentReadOnly(kb?.migration_phase) || option.key !== 'parser')"
                :key="item.key"
                type="button"
                :aria-current="activeTab === item.key ? 'page' : undefined"
                @click="selectTab(item.key); ($event.currentTarget as HTMLButtonElement).closest('details')?.removeAttribute('open')"
              >
                {{ item.label }}
              </button>
              <dl class="knowledge-detail__metrics">
                <div><dt>文档</dt><dd>{{ kb.document_count }}</dd></div>
                <div><dt>分块</dt><dd>{{ kb.chunk_count }}</dd></div>
                <div v-if="kb.engine">
                  <dt>检索引擎</dt>
                  <dd>{{ kb.engine === 'native' && kb.migration_phase !== 'replay_legacy' ? 'Qdrant' : 'RAGFlow' }}</dd>
                </div>
              </dl>
            </nav>
          </details>
        </div>
      </header>
      <p
        v-if="error"
        class="knowledge-detail__error"
        role="alert"
      >
        {{ error }}
        <button
          type="button"
          @click="loadBase"
        >
          重试
        </button>
      </p>
      <p
        v-if="kb && kb.status !== 'ready'"
        class="knowledge-detail__error"
        role="status"
      >
        {{ errorLabel(kb.error_code) || statusLabel(kb.status) }}
      </p>
      <p
        v-if="contentReadOnly(kb?.migration_phase)"
        class="knowledge-detail__hint"
        role="status"
      >
        {{ kb?.migration_phase === 'replay_legacy' ? '问答暂由 RAGFlow 回放索引提供。'
          : kb?.migration_phase === 'replay' ? '知识库正在核对回放目标。' : '知识库正在试切。' }}
        阅读、提问和成员授权仍可用，文档暂时只读。
      </p>
      <p
        v-if="loading && !kb"
        class="knowledge-detail__hint"
        role="status"
      >
        正在读取知识库…
      </p>
      <template
        v-else-if="kb"
      >
        <DocumentsTab
          v-show="activeTab === 'documents'"
          :key="kb.id"
          :kb="kb"
          @changed="loadBase"
        />
        <ParserConfigTab
          v-if="activeTab === 'parser'"
          :kb="kb"
          @updated="onSettingsChanged"
        />
        <KnowledgeVectorRebuildPanel
          v-if="activeTab === 'vector' && kb.can_manage"
          :kb="kb"
          @updated="onSettingsChanged"
        />
        <RetrievalTestTab
          v-if="activeTab === 'retrieval'"
          :kb="kb"
        />
      </template>
    </div>
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
@use '../../styles/knowledge';
.knowledge-detail {
  display: grid;
  grid-template-columns: clamp(158px, 16vw, 208px) minmax(0, 1fr);
  min-height: calc(100dvh - #{$header-height});
  width: 100%;
  &__directory { padding: 28px 14px; border-right: 1px solid $line; background: $sidebar; }
  &__catalog-link { display: flex; justify-content: space-between; padding: 4px 10px; color: $green; font-size: 15px; font-weight: 650; text-decoration: none; }
  &__group {
    margin-top: 23px;
    h2 { padding-inline: 10px; margin-bottom: 5px; color: $muted; font-size: 12px; font-weight: 600; }
    ul { list-style: none; margin: 0; padding: 0; }
    a { display: block; padding: 9px 10px; border-radius: $control-radius; color: $ink; font-size: 13px; text-decoration: none; overflow-wrap: anywhere; }
    a:hover, a[aria-current='page'] { background: $selection; color: $green; }
    a[aria-current='page'] { font-weight: 650; }
  }
  &__workspace { min-width: 0; padding: 26px clamp(14px, 2.2vw, 34px) 44px; }
  &__back { display: none; color: $green; font-size: 13px; }
  &__heading { display: flex; align-items: start; justify-content: space-between; flex-wrap: wrap; gap: 12px 18px; margin-bottom: 19px; }
  &__heading h1 { @include page-title; font-size: clamp(26px, 2.65vw, 36px); margin: 0; overflow-wrap: anywhere; }
  &__description { color: $log-muted; font-size: 13px; line-height: 1.55; margin: 5px 0 0; overflow-wrap: anywhere; }
  &__actions { display: flex; align-items: center; flex-wrap: wrap; gap: 7px; }
  &__ask { @include knowledge.row-action; gap: 6px; text-decoration: none; }
  &__maintenance { @include knowledge.disclosure; position: relative; }
  &__metrics {
    display: grid; gap: 5px; padding: 9px 7px 1px; margin: 6px 0 0; border-top: 1px solid $line; color: $log-muted; font-size: 12px;
    div { display: flex; justify-content: space-between; gap: 8px; }
    dd { margin: 0; color: $ink; font-variant-numeric: tabular-nums; }
  }
  &__tabs {
    position: absolute; z-index: 5; inset: calc(100% + 5px) 0 auto auto;
    width: 145px; display: grid; gap: 2px; padding: 6px;
    background: $surface; border: 1px solid $line; border-radius: $control-radius;
    box-shadow: 0 8px 22px rgba($ink, .12);
    button {
      min-height: 36px; border: 0; border-radius: 4px; background: none;
      color: $ink; text-align: start; padding: 6px 7px; font-size: 13px;
      &:hover, &[aria-current='page'] { background: $sidebar; color: $green; }
    }
  }
  &__error { padding: 9px 12px; margin-bottom: 12px; border-radius: 5px; font-size: 12px; background: $log-error-bg; color: $log-error; button { @include knowledge.row-action; margin-left: 5px; } }
  &__hint { color: $muted; font-size: 12px; }
}
@media (max-width: $knowledge-stack-width) {
  .knowledge-detail {
    display: block;
    &__directory { display: none; }
    &__back { display: inline-flex; align-items: center; min-height: 42px; margin: -8px 0 3px; }
    &__workspace { padding-top: 15px; }
  }
}
</style>
