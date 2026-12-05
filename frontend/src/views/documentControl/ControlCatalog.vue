<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { createKnowledgeBase, listAllKnowledgeBases, type DocumentControlKind, type KnowledgeBase } from '../../api/knowledge'
import NavigationIcon from '../../components/NavigationIcon.vue'
import { useAuthStore } from '../../stores/auth'
import { defaultParserForm, settingsFromForm } from '../knowledge/knowledgeUi'
import ControlDialog from './ControlDialog.vue'

const router = useRouter()
const auth = useAuthStore()
const canCreate = computed(() => auth.activeWorkspace?.role === 'admin' && auth.activeWorkspace.status === 'active')
const groups = [
  { kind: 'department', label: '部门库' },
  { kind: 'project', label: '项目库' },
] as const
const entries = ref<KnowledgeBase[]>([])
const filter = ref<DocumentControlKind | ''>('')
const query = ref('')
const sections = computed(() => {
  const search = query.value.trim().toLowerCase()
  return groups.filter(group => !filter.value || group.kind === filter.value).map(group => ({
    ...group,
    libraries: entries.value.filter(entry => entry.control_kind === group.kind &&
      [entry.name, entry.control_owner].some(value => value?.toLowerCase().includes(search))),
  }))
})
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const formError = ref('')
const editing = ref(false)
const name = ref('')
const owner = ref('')
const description = ref('')
const kind = ref<DocumentControlKind>('department')
let alive = true

function startCreate(): void {
  editing.value = true
  formError.value = ''
  kind.value = filter.value || 'department'
  name.value = ''
  owner.value = ''
  description.value = ''
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const rows = await listAllKnowledgeBases()
    if (alive) entries.value = rows.filter(item => item.control_kind)
  } catch (value) {
    if (alive) error.value = value instanceof Error ? value.message : '无法读取受控文件库'
  } finally {
    loading.value = false
  }
}

async function create(): Promise<void> {
  if (saving.value || !canCreate.value) return
  if (!name.value.trim() || !owner.value.trim()) {
    formError.value = '请填写库名称和负责部门。'
    return
  }
  const parserForm = defaultParserForm()
  saving.value = true
  formError.value = ''
  try {
    const created = await createKnowledgeBase({
      name: name.value.trim(), description: description.value.trim(), visibility: 'workspace',
      control_kind: kind.value, control_owner: owner.value.trim(), parser_id: parserForm.parserId,
      parser_settings: settingsFromForm(parserForm), embedding_model: '', language: '',
    })
    if (!alive) return
    await router.push({ name: 'controlled-library', params: { kbId: created.id } })
  } catch (value) {
    if (alive) formError.value = value instanceof Error ? value.message : '无法创建受控库'
  } finally {
    saving.value = false
  }
}

void load()
onBeforeUnmount(() => { alive = false })
</script>

<template>
  <header class="document-control__heading document-control__heading--catalog">
    <div>
      <h1>受控文件库</h1>
      <p>按部门或项目查阅现行文件。</p>
    </div>
    <button
      v-if="canCreate"
      type="button"
      class="document-control__primary"
      @click="startCreate"
    >
      新建受控库
    </button>
  </header>

  <div class="document-control__toolbar">
    <div
      class="document-control__segments"
      aria-label="按库类别筛选"
    >
      <button
        type="button"
        :aria-pressed="filter === ''"
        @click="filter = ''"
      >
        全部库
      </button>
      <button
        v-for="group in groups"
        :key="group.kind"
        type="button"
        :aria-pressed="filter === group.kind"
        @click="filter = group.kind"
      >
        {{ group.label }}
      </button>
    </div>
    <input
      v-model="query"
      type="search"
      placeholder="搜索库名称或负责部门"
      aria-label="搜索库名称或负责部门"
    />
  </div>

  <p
    v-if="error"
    class="document-control__error"
    role="alert"
  >
    {{ error }} <button
      type="button"
      :disabled="loading"
      @click="load"
    >
      重试
    </button>
  </p>
  <p
    v-else-if="loading"
    role="status"
  >
    正在读取受控文件库…
  </p>
  <template v-else>
    <section
      v-for="section in sections"
      :key="section.kind"
      class="document-control__catalog-section"
    >
      <h2>{{ section.label }}</h2>
      <div
        v-if="section.libraries.length"
        class="document-control__catalog-grid"
      >
        <RouterLink
          v-for="entry in section.libraries"
          :key="entry.id"
          class="document-control__catalog-card"
          :to="{ name: 'controlled-library', params: { kbId: entry.id } }"
        >
          <span class="document-control__catalog-icon"><NavigationIcon icon="documentControl" /></span>
          <div>
            <strong>{{ entry.name }}</strong>
            <small>{{ entry.control_owner }} · {{ entry.document_count }} 份现行文件</small>
            <p v-if="entry.description">{{ entry.description }}</p>
          </div>
          <span
            class="document-control__chevron"
            aria-hidden="true"
          >›</span>
        </RouterLink>
      </div>
      <p
        v-else
        class="document-control__empty"
      >
        {{ query.trim() ? '未找到匹配的受控库。' : `暂无${section.label}。` }}
      </p>
    </section>
  </template>

  <ControlDialog
    v-if="editing"
    title="新建受控库"
    :busy="saving"
    @close="editing = false"
  >
    <form
      class="document-control__form"
      @submit.prevent="create"
    >
      <div class="document-control__form-grid">
        <label>建库类别
          <select
            v-model="kind"
            :disabled="saving"
          >
            <option
              v-for="group in groups"
              :key="group.kind"
              :value="group.kind"
            >{{ group.label }}</option>
          </select>
        </label>
        <label>负责部门
          <input
            v-model="owner"
            maxlength="100"
            required
            :disabled="saving"
          />
        </label>
      </div>
      <label>库名称
        <input
          v-model="name"
          maxlength="100"
          required
          :disabled="saving"
        />
      </label>
      <label>用途（选填）
        <textarea
          v-model="description"
          rows="2"
          maxlength="2000"
          :disabled="saving"
        />
      </label>
      <p
        v-if="formError"
        class="document-control__error"
        role="alert"
      >
        {{ formError }}
      </p>
      <div class="document-control__actions">
        <button
          type="submit"
          class="document-control__primary"
          :disabled="saving"
        >
          {{ saving ? '正在创建…' : '创建并进入' }}
        </button>
      </div>
    </form>
  </ControlDialog>
</template>
