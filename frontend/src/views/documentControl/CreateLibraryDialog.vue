<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  createKnowledgeBase, getKnowledgeEmbeddingOptions, type DocumentControlKind, type KnowledgeEmbeddingOptions,
} from '../../api/knowledge'
import { loadPermissionSubjects, setLibraryOnlineEditing, type LibraryPolicy, type PermissionGroup, type PermissionSubjects } from '../../api/knowledgePermissions'
import { useAuthStore } from '../../stores/auth'
import { defaultParserForm, settingsFromForm } from '../knowledge/knowledgeUi'
import ControlAccessFields from './ControlAccessFields.vue'
import ControlDialog from './ControlDialog.vue'

const emit = defineEmits<{ close: [] }>()
const router = useRouter()
const auth = useAuthStore()
const steps = ['库信息', '成员与权限', '审批与发布']
const step = ref(0)
const enableOffice = ref(false)
const name = ref('')
const description = ref('')
const publishMode = ref<'direct' | 'approval'>('approval')
const embeddings = ref<KnowledgeEmbeddingOptions>()
const embeddingKey = ref('')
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
    const [directory, options] = await Promise.all([loadPermissionSubjects(), getKnowledgeEmbeddingOptions()])
    subjects.value = directory
    embeddings.value = options
    embeddingKey.value = `${options.default_model}\u0000${options.default_revision}`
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
  if (step.value < steps.length - 1) {
    step.value++
    error.value = ''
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
      control_publish_mode: publishMode.value,
      parser_id: parser.parserId, parser_settings: settingsFromForm(parser),
      embedding_model: embeddingKey.value.split('\u0000')[0] ?? '',
      embedding_revision: embeddingKey.value.split('\u0000')[1] ?? '', language: '',
      permissions: { ...policy.value, grants },
    })
    // 建库与启用编辑是两次独立授权，第二步失败也不能重复创建库。
    let editingFailed = false
    if (enableOffice.value) {
      try {
        await setLibraryOnlineEditing(library.id, true)
      } catch {
        editingFailed = true
      }
    }
    await router.push({ name: 'controlled-library', params: { kbId: library.id },
      ...(editingFailed ? { query: { editing: 'failed' } } : {}) })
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
      <ol class="library-create__steps">
        <li
          v-for="(item, index) in steps"
          :key="item"
          :aria-current="step === index ? 'step' : undefined"
        >
          {{ index < step ? '✓' : index + 1 }} {{ item }}
        </li>
      </ol>
      <div
        v-show="step === 0"
        class="document-control__form"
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
      </div>
      <div
        v-show="step === 2"
        class="document-control__form"
      >
        <strong>{{ name }} · {{ selected?.name || manualOwner }}</strong>
        <p>{{ accessSummary }}</p>
        <fieldset class="library-create__publish-mode">
          <legend>文件发布方式</legend>
          <label>
            <input
              v-model="publishMode"
              type="radio"
              value="approval"
              :disabled="saving"
            />
            审批后发布
          </label>
          <label>
            <input
              v-model="publishMode"
              type="radio"
              value="direct"
              :disabled="saving"
            />
            直接发布
          </label>
          <p>部门库和项目库都可独立选择；需要审批节点时可在库设置里配置。</p>
        </fieldset>
        <label>
          向量模型
          <select
            v-model="embeddingKey"
            required
            :disabled="saving || !embeddings?.profiles.length"
          >
            <option
              v-for="profile in embeddings?.profiles ?? []"
              :key="`${profile.model}::${profile.revision}`"
              :value="`${profile.model}\u0000${profile.revision}`"
            >{{ profile.model }} · 修订 {{ profile.revision }} · {{ profile.dimensions }} 维{{ profile.is_default ? ' · 默认' : '' }}</option>
          </select>
        </label>
        <p
          v-if="embeddings && !embeddings.profiles.length"
          class="document-control__error"
        >
          系统还没有可用的向量模型档案，请先到模型配置完成连接测试和保存。
        </p>
        <label class="library-create__office">
          <input
            v-model="enableOffice"
            type="checkbox"
          />
          启用 ONLYOFFICE 在线编辑（Word / Excel）
        </label>
        <small>{{ publishMode === 'approval' ? '送审时选择审核人，通过后由发布人发放。' : '提交后由发布人直接发放。' }}请在成员权限中安排发布人。</small>
      </div>
      <section
        v-if="subjects"
        v-show="step === 1"
        class="library-create__access"
      >
        <strong>访问范围</strong>
        <p aria-live="polite">
          {{ creatorCanUpload ? '你管理此库，可上传文件。' : '你管理此库。' }}{{ accessSummary }}
        </p>
        <details open>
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
          @click="step ? step-- : emit('close')"
        >
          {{ step ? '上一步' : '取消' }}
        </button>
        <button
          type="submit"
          class="document-control__primary"
          :disabled="saving || !subjects || (step === 2 && !embeddings?.profiles.length)"
        >
          {{ step < 2 ? '下一步' : saving ? '正在创建…' : '创建并进入' }}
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
  &__publish-mode { display: grid; gap: 8px; border: 1px solid $line; border-radius: $control-radius; padding: 14px; }
  &__publish-mode label { display: flex; align-items: center; gap: 8px; }
  &__publish-mode p { margin: 0; color: $muted; font-size: 13px; }
  &__access summary, &__purpose summary { color: $green; cursor: pointer; }
  &__access details[open] summary, &__purpose[open] summary { margin-bottom: 8px; }
}
</style>
