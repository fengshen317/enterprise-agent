<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import {
  getLibraryPermissions, setLibraryOnlineEditing, updateLibraryPermissions,
  type LibraryPolicy, type PermissionGroup, type PermissionSubjects,
} from '../../api/knowledgePermissions'
import { ApiError } from '../../api/client'
import { useAuthStore } from '../../stores/auth'
import ControlAccessFields from './ControlAccessFields.vue'


const props = defineProps<{ kbId: string }>()
const auth = useAuthStore()
const emit = defineEmits<{ busy: [value: boolean]; saved: []; editingChanged: [] }>()
const subjects = ref<PermissionSubjects>()
const ownerId = ref<string>()
const policy = ref<LibraryPolicy>({ visibility: 'restricted', revision: 0, grants: [] })
const loading = ref(false)
const saving = ref(false)
const onlineEditingEnabled = ref(false)
const updatingEditing = ref(false)
const busy = computed(() => saving.value || updatingEditing.value)
watch(busy, value => emit('busy', value), { flush: 'sync' })
const conflict = ref(false)
const error = ref('')
let alive = true

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const value = await getLibraryPermissions(props.kbId)
    if (!alive) return
    subjects.value = { users: value.users, groups: value.groups }
    ownerId.value = value.owner_user_id
    onlineEditingEnabled.value = value.online_editing_enabled
    policy.value = { visibility: value.visibility, revision: value.revision, grants: value.grants }
    conflict.value = false
  } catch (value) {
    if (alive) error.value = value instanceof Error ? value.message : '无法读取成员权限。'
  } finally {
    if (alive) loading.value = false
  }
}

function updateGroup(group: PermissionGroup): void {
  if (!subjects.value) return
  subjects.value.groups = [...subjects.value.groups.filter(item => item.id !== group.id), group]
}

async function save(): Promise<void> {
  if (busy.value || !subjects.value || conflict.value) return
  saving.value = true
  error.value = ''
  try {
    await updateLibraryPermissions(props.kbId, policy.value)
    if (alive) emit('saved')
  } catch (value) {
    if (alive) {
      conflict.value = value instanceof ApiError && value.status === 409
      error.value = value instanceof Error ? value.message : '权限设置保存失败。'
    }
  } finally {
    if (alive) saving.value = false
  }
}

async function toggleEditing(): Promise<void> {
  if (busy.value || loading.value || !subjects.value) return
  const enabled = !onlineEditingEnabled.value
  updatingEditing.value = true
  if (!conflict.value) error.value = ''
  try {
    await setLibraryOnlineEditing(props.kbId, enabled)
    if (!alive) return
    onlineEditingEnabled.value = enabled
    emit('editingChanged')
  } catch (value) {
    if (alive) error.value = value instanceof Error ? value.message : '在线编辑设置保存失败。'
  } finally {
    if (alive) updatingEditing.value = false
  }
}

void load()
onBeforeUnmount(() => { alive = false })
</script>

<template>
  <section aria-label="成员与权限">
    <h2>成员与权限</h2>
    <p class="document-control__muted">
      库角色决定成员的操作范围。单个文件可在文件列表中进一步限制读者。
    </p>
    <form
      class="document-control__form"
      @submit.prevent="save"
    >
      <ControlAccessFields
        v-if="subjects"
        v-model="policy"
        :subjects="subjects"
        :owner-id="ownerId"
        :busy="loading || busy || conflict"
        :can-manage-groups="auth.activeWorkspace?.role === 'admin'"
        @group="updateGroup"
      />
      <section
        v-if="subjects"
        class="document-control__form"
        aria-label="在线编辑设置"
      >
        <strong>在线编辑</strong>
        <p
          class="document-control__muted"
          role="status"
        >
          {{ onlineEditingEnabled ? '本库已开放在线编辑。暂停后，已打开的会话仍可完成保存。' : '本库未开放在线编辑。启用后，资料员可新建或打开在线工作稿。' }}
        </p>
        <div class="document-control__actions">
          <button
            type="button"
            :disabled="loading || busy"
            @click="toggleEditing"
          >
            {{ onlineEditingEnabled ? '暂停在线编辑' : '启用在线编辑' }}
          </button>
        </div>
      </section>
      <p
        v-if="loading"
        role="status"
      >
        正在读取成员与权限…
      </p>
      <p
        v-if="error"
        class="document-control__error"
        role="alert"
      >
        {{ error }}
      </p>
      <div class="document-control__actions">
        <button
          v-if="conflict || !subjects"
          type="button"
          :disabled="loading || busy"
          @click="load"
        >
          重新读取权限
        </button>
        <button
          v-else
          class="document-control__primary"
          type="submit"
          :disabled="loading || busy"
        >
          {{ saving ? '正在保存…' : '保存权限' }}
        </button>
      </div>
    </form>
  </section>
</template>
