<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { createKnowledgeBase, type DocumentControlKind } from '../../api/knowledge'
import { loadPermissionSubjects, type LibraryPolicy, type PermissionGroup, type PermissionSubjects } from '../../api/knowledgePermissions'
import { useAuthStore } from '../../stores/auth'
import { defaultParserForm, settingsFromForm } from '../knowledge/knowledgeUi'
import ControlAccessFields from './ControlAccessFields.vue'
import ControlDialog from './ControlDialog.vue'

const emit = defineEmits<{ close: [] }>()
const router = useRouter()
const auth = useAuthStore()
const name = ref('')
const description = ref('')
const team = ref('')
const manualTeam = 'manual'
const manualOwner = ref('')
const manualKind = ref<DocumentControlKind>('department')
const subjects = ref<PermissionSubjects>()
const pending = ref(false)
const saving = ref(false)
const error = ref('')
const creatorId = auth.session?.user.id
const policy = ref<LibraryPolicy>({
  visibility: 'restricted', revision: 0,
  grants: creatorId ? [{ subject_type: 'user', subject_id: creatorId, roles: ['contributor'] }] : [],
})
const creatorCanUpload = computed(() => policy.value.grants.some(grant =>
  grant.subject_type === 'user' && grant.subject_id === creatorId && grant.roles.includes('contributor')))
const teamSections = computed(() => [
  { label: '部门', groups: subjects.value?.groups.filter(group => group.kind === 'department') ?? [] },
  { label: '项目组', groups: subjects.value?.groups.filter(group => group.kind === 'project') ?? [] },
].filter(section => section.groups.length))
const selected = computed(() => subjects.value?.groups.find(group => group.id === team.value))
const accessSummary = computed(() => {
  if (policy.value.visibility === 'workspace') return '工作空间所有成员可读现行文件。'
  const readers = selected.value ? selected.value.name + '成员可读现行文件。'
    : team.value === manualTeam ? '手填归属不会自动向同名团队授权。' : '选择团队后，其成员可读现行文件。'
  const additional = policy.value.grants.filter(grant => grant.subject_type !== 'user' || grant.subject_id !== creatorId)
  return readers + (additional.length ? '另有 ' + additional.length + ' 项成员授权。' : '')
})

async function loadSubjects(): Promise<void> {
  pending.value = true
  error.value = ''
  try {
    subjects.value = await loadPermissionSubjects()
  } catch (value) {
    error.value = value instanceof Error ? value.message : '无法读取归属团队。'
  } finally {
    pending.value = false
  }
}

function updateGroup(group: PermissionGroup): void {
  if (subjects.value) subjects.value.groups = [...subjects.value.groups.filter(item => item.id !== group.id), group]
}

async function create(): Promise<void> {
  if (saving.value || !subjects.value) return
  const group = selected.value
  const owner = team.value === manualTeam ? manualOwner.value.trim() : group?.name
  if (!name.value.trim() || !owner) {
    error.value = '请填写知识库名称和归属团队。'
    return
  }
  saving.value = true
  error.value = ''
  try {
    const grants = [...policy.value.grants]
    if (group) {
      const index = grants.findIndex(item => item.subject_type === 'group' && item.subject_id === group.id)
      if (index < 0) grants.push({ subject_type: 'group', subject_id: group.id, roles: ['reader'] })
      else grants[index] = { ...grants[index], roles: [...new Set([...grants[index].roles, 'reader' as const])] }
    }
    const parser = defaultParserForm()
    const library = await createKnowledgeBase({
      name: name.value.trim(), description: description.value.trim(), visibility: 'workspace',
      control_owner: owner, control_kind: group?.kind ?? manualKind.value, control_group_id: group?.id,
      parser_id: parser.parserId, parser_settings: settingsFromForm(parser), embedding_model: '', language: '',
      permissions: { ...policy.value, grants },
    })
    await router.push({ name: 'controlled-library', params: { kbId: library.id } })
  } catch (value) {
    error.value = value instanceof Error ? value.message : '无法创建知识库。'
  } finally {
    saving.value = false
  }
}

void loadSubjects()
</script>

<template>
  <ControlDialog
    title="新建知识库"
    compact
    :busy="saving"
    @close="emit('close')"
  >
    <form
      class="document-control__form"
      @submit.prevent="create"
    >
      <label>知识库名称
        <input
          v-model="name"
          required
          maxlength="100"
          placeholder="例如：设备维护手册"
          :disabled="saving"
        />
      </label>
      <label>归属团队
        <select
          v-model="team"
          required
          :disabled="saving || !subjects"
        >
          <option
            value=""
            disabled
          >选择部门或项目组</option>
          <optgroup
            v-for="section in teamSections"
            :key="section.label"
            :label="section.label"
          >
            <option
              v-for="group in section.groups"
              :key="group.id"
              :value="group.id"
            >{{ group.name }}</option>
          </optgroup>
          <option :value="manualTeam">手动填写归属…</option>
        </select>
      </label>
      <div
        v-if="team === manualTeam"
        class="document-control__form-grid"
      >
        <label>归属名称<input
          v-model="manualOwner"
          required
          maxlength="100"
          :disabled="saving"
        /></label>
        <label>归属类型
          <select
            v-model="manualKind"
            :disabled="saving"
          >
            <option value="department">部门</option>
            <option value="project">项目</option>
          </select>
        </label>
      </div>
      <details class="library-create__purpose">
        <summary>添加用途说明（选填）</summary>
        <textarea
          v-model="description"
          rows="2"
          maxlength="2000"
          aria-label="用途说明"
          :disabled="saving"
        />
      </details>
      <section
        v-if="subjects"
        class="library-create__access"
      >
        <strong>访问范围</strong>
        <p aria-live="polite">
          {{ creatorCanUpload ? '你管理此库，可上传文件。' : '你管理此库。' }}{{ accessSummary }}
        </p>
        <details>
          <summary>调整访问范围</summary>
          <ControlAccessFields
            v-model="policy"
            :subjects="subjects"
            :busy="saving"
            :owner-id="auth.session?.user.id"
            :inherited-group-id="selected?.id"
            can-manage-groups
            @group="updateGroup"
          />
        </details>
      </section>
      <p
        v-else-if="pending"
        role="status"
      >
        正在读取团队和成员…
      </p>
      <button
        v-else
        type="button"
        @click="loadSubjects"
      >
        重试读取团队和成员
      </button>
      <p
        v-if="error"
        class="document-control__error"
        role="alert"
      >
        {{ error }}
      </p>
      <div class="document-control__actions">
        <button
          type="button"
          :disabled="saving"
          @click="emit('close')"
        >
          取消
        </button>
        <button
          type="submit"
          class="document-control__primary"
          :disabled="saving || !subjects"
        >
          {{ saving ? '正在创建…' : '创建并进入' }}
        </button>
      </div>
    </form>
  </ControlDialog>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;

.library-create {
  &__access { padding: 14px; border-radius: $control-radius; background: $knowledge-tint; }
  &__access p { margin: 4px 0 8px; }
  &__access summary, &__purpose summary { color: $green; cursor: pointer; }
  &__access details[open] summary, &__purpose[open] summary { margin-bottom: 8px; }
}
</style>
