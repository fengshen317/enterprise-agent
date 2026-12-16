<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  libraryRoleLabels, savePermissionGroup,
  type LibraryGrant, type LibraryPolicy, type LibraryRole, type PermissionGroup,
  type PermissionSubjects,
} from '../../api/knowledgePermissions'

const props = defineProps<{
  subjects: PermissionSubjects
  busy?: boolean
  ownerId?: string
  canManageGroups?: boolean
  inheritedGroupId?: string
}>()
const policy = defineModel<LibraryPolicy>({ required: true })
const emit = defineEmits<{ group: [value: PermissionGroup] }>()
const roles = Object.entries(libraryRoleLabels) as [LibraryRole, string][]
const definitions: Record<LibraryRole, string> = {
  reader: '查阅现行文件、分块与问答',
  contributor: '上传、修订和送审',
  reviewer: '办理分配给本人的审批',
  publisher: '发布已批准的版本与发放签收',
  manager: '配置成员和管理解析',
  history: '读取已发布历史并比较',
}
const subject = ref('')
const selectedRoles = ref<LibraryRole[]>(['reader'])
const person = ref('')
const groupEditing = ref<PermissionGroup>()
const editingGroup = ref(false)
const groupName = ref('')
const groupKind = ref<PermissionGroup['kind']>('department')
const groupPeople = ref<string[]>([])
const groupError = ref('')
const groupBusy = ref(false)
const preview = computed(() => {
  const id = person.value
  if (!id) return []
  const memberships = new Set(props.subjects.groups.filter(group => group.member_ids.includes(id)).map(group => group.id))
  const matched = policy.value.grants.filter(grant => grant.subject_type === 'user'
    ? grant.subject_id === id : memberships.has(grant.subject_id)).flatMap(grant => grant.roles)
  if (policy.value.visibility === 'workspace' || matched.length || id === props.ownerId
    || (props.inheritedGroupId && memberships.has(props.inheritedGroupId))) matched.push('reader')
  if (id === props.ownerId) matched.push('manager')
  return roles.filter(([role]) => matched.includes(role))
})

function label(grant: LibraryGrant): string {
  if (grant.subject_type === 'group') return props.subjects.groups.find(item => item.id === grant.subject_id)?.name ?? '成员组'
  return props.subjects.users.find(item => item.user_id === grant.subject_id)?.display_name ?? '空间成员'
}

const beforeManager = ref<LibraryRole[]>()

function toggleRole(role: LibraryRole): void {
  const selected = selectedRoles.value
  if (role === 'manager' && !selected.includes(role)) {
    beforeManager.value = [...selected]
    selectedRoles.value = roles.map(([key]) => key)
  } else if (role === 'manager' && beforeManager.value) {
    selectedRoles.value = beforeManager.value
    beforeManager.value = undefined
  } else {
    selectedRoles.value = selected.includes(role) ? selected.filter(item => item !== role) : [...selected, role]
  }
}

function modify(grant: LibraryGrant): void {
  beforeManager.value = undefined
  subject.value = `${grant.subject_type}:${grant.subject_id}`
  selectedRoles.value = [...grant.roles]
}

function loadSelectedRoles(): void {
  beforeManager.value = undefined
  const grant = policy.value.grants.find(item => `${item.subject_type}:${item.subject_id}` === subject.value)
  selectedRoles.value = grant ? [...grant.roles] : ['reader']
}

function remove(type: LibraryGrant['subject_type'], id: string): void {
  policy.value = {
    ...policy.value,
    grants: policy.value.grants.filter(grant => grant.subject_type !== type || grant.subject_id !== id),
  }
}

function setGrant(): void {
  if (props.busy || !selectedRoles.value.length) return
  const [type, id] = subject.value.split(':')
  if (!id || (type !== 'user' && type !== 'group')) return
  remove(type, id)
  policy.value = { ...policy.value, grants: [...policy.value.grants, { subject_type: type, subject_id: id, roles: [...selectedRoles.value] }] }
  subject.value = ''
  selectedRoles.value = ['reader']
}

function editGroup(group?: PermissionGroup): void {
  groupEditing.value = group
  groupName.value = group?.name ?? ''
  groupKind.value = group?.kind ?? 'department'
  groupPeople.value = [...(group?.member_ids ?? [])]
  groupError.value = ''
  editingGroup.value = true
}

async function submitGroup(): Promise<void> {
  if (groupBusy.value || props.busy || !groupName.value.trim()) return
  groupBusy.value = true
  groupError.value = ''
  try {
    const group = await savePermissionGroup({
      name: groupName.value.trim(), kind: groupKind.value, member_ids: groupPeople.value,
    }, groupEditing.value?.id)
    emit('group', group)
    editingGroup.value = false
  } catch (value) {
    groupError.value = value instanceof Error ? value.message : '无法保存成员组。'
  } finally {
    groupBusy.value = false
  }
}
</script>

<template>
  <fieldset
    class="control-access"
    :disabled="busy"
  >
    <legend>访问范围</legend>
    <label>
      <input
        v-model="policy.visibility"
        type="radio"
        value="restricted"
      />
      仅指定成员
    </label>
    <label>
      <input
        v-model="policy.visibility"
        type="radio"
        value="workspace"
      />
      工作空间全员可读现行文件
    </label>
    <fieldset class="control-access">
      <legend>成员与权限</legend>
      <ul
        v-if="policy.grants.length"
        class="control-access__grants"
      >
        <li
          v-for="grant in policy.grants"
          :key="`${grant.subject_type}:${grant.subject_id}`"
        >
          <strong>{{ label(grant) }}</strong>
          <span>{{ grant.roles.map(role => libraryRoleLabels[role]).join('、') }}</span>
          <div class="document-control__actions">
            <button
              type="button"
              @click="modify(grant)"
            >
              编辑授权
            </button>
            <button
              type="button"
              @click="remove(grant.subject_type, grant.subject_id)"
            >
              移除
            </button>
          </div>
        </li>
      </ul>
      <label>授权对象
        <select
          v-model="subject"
          @change="loadSelectedRoles"
        >
          <option value="">选择成员或成员组</option>
          <optgroup label="成员">
            <option
              v-for="user in subjects.users"
              :key="user.user_id"
              :value="`user:${user.user_id}`"
            >{{ user.display_name }}</option>
          </optgroup>
          <optgroup label="成员组">
            <option
              v-for="group in subjects.groups"
              :key="group.id"
              :value="`group:${group.id}`"
            >{{ group.name }}</option>
          </optgroup>
        </select>
      </label>
      <small>勾选库管理员会预选全部角色，可逐项取消。只有文控员可以发布文件。</small>
      <div class="document-control__member-grid">
        <label
          v-for="[role, name] in roles"
          :key="role"
          :title="definitions[role]"
        >
          <input
            :checked="selectedRoles.includes(role)"
            type="checkbox"
            :value="role"
            @change="toggleRole(role)"
          />
          {{ name }}
        </label>
      </div>
      <div class="document-control__actions">
        <button
          type="button"
          :disabled="!subject || selectedRoles.length === 0"
          @click="setGrant"
        >
          应用成员授权
        </button>
      </div>
    </fieldset>
    <details
      v-if="canManageGroups"
      class="control-access__details"
    >
      <summary>管理本地成员组</summary>
      <p class="document-control__muted">
        组成员的变动会同步应用到使用该组的知识库。
      </p>
      <div class="document-control__actions">
        <button
          v-for="group in subjects.groups"
          :key="group.id"
          type="button"
          @click="editGroup(group)"
        >
          {{ group.name }}
        </button>
        <button
          type="button"
          @click="editGroup()"
        >
          新建成员组
        </button>
      </div>
      <fieldset
        v-if="editingGroup"
        class="control-access"
        :disabled="groupBusy"
      >
        <legend>{{ groupEditing ? '编辑成员组' : '新建成员组' }}</legend>
        <label>组名称
          <input
            v-model="groupName"
            maxlength="100"
          />
        </label>
        <label>组类型
          <select v-model="groupKind">
            <option value="department">部门</option>
            <option value="project">项目</option>
          </select>
        </label>
        <div class="document-control__member-grid">
          <label
            v-for="user in subjects.users"
            :key="user.user_id"
          >
            <input
              v-model="groupPeople"
              type="checkbox"
              :value="user.user_id"
            />
            {{ user.display_name }}
          </label>
        </div>
        <p
          v-if="groupError"
          class="document-control__error"
          role="alert"
        >
          {{ groupError }}
        </p>
        <div class="document-control__actions">
          <button
            type="button"
            :disabled="!groupName.trim()"
            @click="submitGroup"
          >
            保存成员组
          </button>
          <button
            type="button"
            @click="editingGroup = false"
          >
            取消
          </button>
        </div>
      </fieldset>
    </details>
    <label>保存后的成员权限预览
      <select v-model="person">
        <option value="">选择成员查看权限</option>
        <option
          v-for="user in subjects.users"
          :key="user.user_id"
          :value="user.user_id"
        >{{ user.display_name }}</option>
      </select>
    </label>
    <div
      v-if="person"
      role="status"
      class="document-control__muted"
    >
      {{ preview.length ? preview.map(([role, name]) => `${name} · ${definitions[role]}`).join('；') : '根据当前配置，无法访问此库。' }}
    </div>
  </fieldset>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;

.control-access {
  min-width: 0;
  display: grid;
  gap: 9px;
  margin: 0;
  padding: 10px 12px;
  border: 1px solid $line;
  border-radius: $control-radius;
  legend { padding-inline: 4px; font-weight: 650; color: $ink; }
  label:has(input[type='radio']) { display: flex; gap: 6px; align-items: center; }
  &__grants { display: grid; gap: 8px; padding: 0; margin: 0; list-style: none; }
  &__grants li { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; padding-bottom: 7px; border-bottom: 1px solid $line; }
  &__grants li .document-control__actions { margin-left: auto; }
  &__details > * + * { margin-top: 9px; }
}
</style>
