<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { createKnowledgeBase, listAllKnowledgeBases, type DocumentControlKind, type KnowledgeBase } from '../../api/knowledge'
import { loadPermissionSubjects, type LibraryPolicy, type PermissionGroup, type PermissionSubjects } from '../../api/knowledgePermissions'
import NavigationIcon from '../../components/NavigationIcon.vue'
import { useAuthStore } from '../../stores/auth'
import { defaultParserForm, settingsFromForm } from '../knowledge/knowledgeUi'
import ControlDialog from './ControlDialog.vue'
import ControlAccessFields from './ControlAccessFields.vue'

const router = useRouter()
const route = useRoute()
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
const dataSource = ref<PermissionSubjects>()
const subjectsPending = ref(false)
const ownerGroup = ref('')
const policy = ref<LibraryPolicy>({ visibility: 'restricted', revision: 0, grants: [] })
const matchingGroups = computed(() => dataSource.value?.groups.filter(group => group.kind === kind.value) ?? [])
let alive = true

function startCreate(): void {
  editing.value = true
  formError.value = ''
  kind.value = filter.value || 'department'
  name.value = ''
  owner.value = ''
  ownerGroup.value = ''
  description.value = ''
  policy.value = { visibility: 'restricted', revision: 0, grants: [] }
  void loadSubjects()
}

async function loadSubjects(): Promise<void> {
  subjectsPending.value = true
  formError.value = ''
  try {
    const result = await loadPermissionSubjects()
    if (alive) dataSource.value = result
  } catch (value) {
    if (alive) formError.value = value instanceof Error ? value.message : '无法读取授权成员。'
  } finally {
    subjectsPending.value = false
  }
}

function selectOwner(): void {
  const id = ownerGroup.value
  const group = matchingGroups.value.find(item => item.id === id)
  if (group) owner.value = group.name
}

function updateGroup(group: PermissionGroup): void {
  if (!dataSource.value) return
  dataSource.value.groups = [...dataSource.value.groups.filter(item => item.id !== group.id), group]
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const rows = await listAllKnowledgeBases()
    if (!alive) return
    entries.value = rows.filter(item => item.control_kind)
    // 文控入口直接进入可访问的库；显式打开库目录时仍可新建和管理库。
    if (entries.value.length && route.query.view !== 'all') {
      await router.replace({ name: 'controlled-library', params: { kbId: entries.value[0]!.id } })
    }
  } catch (value) {
    if (alive) error.value = value instanceof Error ? value.message : '无法读取受控文件库'
  } finally {
    loading.value = false
  }
}

async function create(): Promise<void> {
  if (saving.value || !canCreate.value || !dataSource.value) return
  if (!name.value.trim() || !owner.value.trim()) {
    formError.value = kind.value === 'project' ? '请填写库名称和负责项目。' : '请填写库名称和负责部门。'
    return
  }
  const parserForm = defaultParserForm()
  saving.value = true
  formError.value = ''
  try {
    const grants = [...policy.value.grants]
    const group = matchingGroups.value.find(item => item.id === ownerGroup.value)
    if (group) {
      const prior = grants.findIndex(item => item.subject_type === 'group' && item.subject_id === group.id)
      if (prior === -1) grants.push({ subject_type: 'group', subject_id: group.id, roles: ['reader'] })
      else grants[prior] = { ...grants[prior], roles: [...new Set([...grants[prior].roles, 'reader' as const])] }
    }
    const created = await createKnowledgeBase({
      name: name.value.trim(), description: description.value.trim(), visibility: 'workspace',
      control_kind: kind.value, control_owner: owner.value.trim(), parser_id: parserForm.parserId,
      control_group_id: group?.id,
      parser_settings: settingsFromForm(parserForm), embedding_model: '', language: '',
      permissions: { ...policy.value, grants },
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
      <h1>文控中心</h1>
      <p>按部门或项目管理受控文件，知识检索只使用获准的现行版本。</p>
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
            @change="ownerGroup = ''"
          >
            <option
              v-for="group in groups"
              :key="group.kind"
              :value="group.kind"
            >{{ group.label }}</option>
          </select>
        </label>
        <label>{{ kind === 'project' ? '负责项目' : '负责部门' }}
          <input
            v-model="owner"
            maxlength="100"
            required
            :disabled="saving"
          />
        </label>
      </div>
      <label v-if="matchingGroups.length">关联成员组（关联组默认可读）
        <select
          v-model="ownerGroup"
          :disabled="saving"
          @change="selectOwner"
        >
          <option value="">手工填写归属</option>
          <option
            v-for="group in matchingGroups"
            :key="group.id"
            :value="group.id"
          >{{ group.name }}</option>
        </select>
      </label>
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
      <ControlAccessFields
        v-if="dataSource"
        v-model="policy"
        :subjects="dataSource"
        :busy="saving || subjectsPending"
        :owner-id="auth.session?.user.id"
        :inherited-group-id="ownerGroup"
        can-manage-groups
        @group="updateGroup"
      />
      <p
        v-else-if="subjectsPending"
        role="status"
      >
        正在读取授权成员…
      </p>
      <button
        v-else
        type="button"
        @click="loadSubjects"
      >
        重试读取成员
      </button>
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
          :disabled="saving || subjectsPending || !dataSource"
        >
          {{ saving ? '正在创建…' : '创建并进入' }}
        </button>
      </div>
    </form>
  </ControlDialog>
</template>
