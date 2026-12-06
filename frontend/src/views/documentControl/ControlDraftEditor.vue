<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { ApiError } from '../../api/client'
import { listDocumentVersions, type DocumentVersionDiff, type KnowledgeDocument } from '../../api/knowledge'
import {
  freezeKnowledgeDraft, getDraftComparison, getDraftVersionDiff, getKnowledgeDraft, openOfficeSession, rebaseKnowledgeDraft,
  recoverKnowledgeDraft, updateDraftCollaborators,
  type KnowledgeDraft, type OfficeComparison, type OfficeSession,
} from '../../api/knowledgeEditing'
import { useAuthStore } from '../../stores/auth'
import { timeLabel } from '../knowledge/knowledgeUi'
import ControlDialog from './ControlDialog.vue'
import OfficeEditor from './OfficeEditor.vue'

const props = defineProps<{ initialDraft: KnowledgeDraft }>()
const emit = defineEmits<{ close: []; frozen: [documentId: string] }>()
const auth = useAuthStore()
const draft = ref(props.initialDraft)
const session = ref<OfficeSession>()
const loading = ref(false)
const ready = ref(false)
const dirty = ref(false)
const closeRequested = ref(false)
const waitingForStore = ref(false)
const error = ref('')
const accessLost = ref(false)
const compare = ref<OfficeComparison>()
const spreadsheetDiff = ref<DocumentVersionDiff>()
const compareSavedAt = ref('')
const proposedBaseline = ref<KnowledgeDocument>()
const showCollaborators = ref(false)
const collaboratorIds = ref<string[]>([])
const changeSummary = ref(props.initialDraft.change_summary ?? '')
const canFinish = computed(() => isOwner.value && draft.value.status === 'editing'
  && !!session.value && ready.value && !dirty.value && !proposedBaseline.value)
const isOwner = computed(() => auth.session?.user.id === draft.value.owner_user_id)
const savedStatus = computed(() => {
  if (dirty.value) return '正在同步更改'
  if (waitingForStore.value) return '已同步到编辑器，等待服务器保存确认'
  if (draft.value.saved_at) return `已保存到服务器 · ${timeLabel(draft.value.saved_at)}`
  return '等待首次保存确认'
})
const pollDelay = 2500
let alive = true
let poll: ReturnType<typeof setTimeout> | undefined
let operation = 0

function closeOffice(): void {
  ready.value = false
  dirty.value = false
  closeRequested.value = false
  session.value = undefined
}

function closeWhenSynced(): void {
  if (dirty.value) closeRequested.value = true
  else closeOffice()
}

function apply(data: KnowledgeDraft): void {
  if (data.saved_at && data.saved_at !== draft.value.saved_at) waitingForStore.value = false
  draft.value = data
  if (session.value && (data.status === 'failed' || data.epoch !== session.value.epoch)) {
    closeOffice()
    compare.value = undefined
  }
  if (data.status === 'frozen' && data.document_id) {
    closeOffice()
    emit('frozen', data.document_id)
  }
}

async function refresh(): Promise<void> {
  clearTimeout(poll)
  const generation = operation
  try {
    const value = await getKnowledgeDraft(draft.value.id)
    if (alive && !loading.value && generation === operation) apply(value)
  } catch (value) {
    if (alive && generation === operation && value instanceof ApiError && [401, 403, 404].includes(value.status)) {
      closeOffice()
      compare.value = undefined
      accessLost.value = true
      showCollaborators.value = false
      error.value = '当前账号无法继续访问此工作稿。'
      return
    }
  }
  if (alive && draft.value.status !== 'frozen') poll = setTimeout(() => void refresh(), pollDelay)
}

async function open(): Promise<void> {
  if (accessLost.value || loading.value || session.value || draft.value.status !== 'editing') return
  loading.value = true
  operation++
  error.value = ''
  try {
    const value = await openOfficeSession(draft.value.id)
    if (alive) session.value = value
  } catch (value) {
    if (alive) error.value = value instanceof Error ? value.message : '无法打开工作稿。'
  } finally {
    if (alive) loading.value = false
  }
}

async function finish(): Promise<void> {
  if (!canFinish.value || !session.value || loading.value) return
  loading.value = true
  operation++
  error.value = ''
  try {
    const value = await freezeKnowledgeDraft(draft.value.id, session.value.epoch, changeSummary.value.trim())
    if (alive) {
      apply(value)
      if (value.status === 'finalizing') closeWhenSynced()
    }
  } catch (value) {
    if (alive) {
      error.value = value instanceof Error ? value.message : '无法完成编辑。'
      if (value instanceof ApiError && value.status === 409) await detectBaseline()
    }
  } finally {
    if (alive) loading.value = false
  }
}

async function recover(): Promise<void> {
  if (loading.value) return
  loading.value = true
  operation++
  error.value = ''
  try {
    const value = await recoverKnowledgeDraft(draft.value.id, draft.value.epoch)
    if (alive) apply(value)
  } catch (value) {
    if (alive) error.value = value instanceof Error ? value.message : '恢复编辑失败。'
  } finally {
    if (alive) loading.value = false
  }
  if (alive) void open()
}

function selectCollaborators(): void {
  collaboratorIds.value = [...draft.value.collaborator_ids]
  showCollaborators.value = true
}

async function invite(): Promise<void> {
  if (loading.value || !isOwner.value) return
  loading.value = true
  operation++
  error.value = ''
  try {
    const value = await updateDraftCollaborators(draft.value.id, collaboratorIds.value)
    if (!alive) return
    apply(value)
    showCollaborators.value = false
  } catch (value) {
    if (alive) error.value = value instanceof Error ? value.message : '无法更新协作者。'
  } finally {
    if (alive) loading.value = false
  }
}

function dirtyChanged(value: boolean): void {
  dirty.value = value
  if (value) waitingForStore.value = true
  if (!value && closeRequested.value) closeOffice()
}

function officeError(message: string): void {
  ready.value = false
  error.value = message
}

async function reconnect(): Promise<void> {
  closeOffice()
  await refresh()
  if (alive) await open()
}

function confirmUnsaved(event: BeforeUnloadEvent): void {
  if (!dirty.value) return
  event.preventDefault()
  event.returnValue = true
}

async function detectBaseline(): Promise<void> {
  const id = draft.value.source_document_id
  if (!id || !isOwner.value) return
  try {
    const versions = await listDocumentVersions(id)
    if (alive) proposedBaseline.value = versions.find(item => item.is_current && item.id !== draft.value.base_document_id)
  } catch (value) {
    if (alive) error.value = value instanceof Error ? value.message : '无法读取现行版本。'
  }
}

async function rebase(): Promise<void> {
  const target = proposedBaseline.value
  if (!target || loading.value || dirty.value) return
  loading.value = true
  operation++
  error.value = ''
  try {
    const result = await rebaseKnowledgeDraft(draft.value.id, draft.value.epoch, target.id)
    if (!alive) return
    compare.value = undefined
    closeOffice()
    proposedBaseline.value = undefined
    apply(result)
  } catch (value) {
    if (alive) error.value = value instanceof Error ? value.message : '无法更新修订基线。'
  } finally {
    if (alive) loading.value = false
  }
  if (alive) void open()
}

async function showComparison(): Promise<void> {
  const against = proposedBaseline.value?.id ?? draft.value.base_document_id
  const savedAt = draft.value.saved_at
  if (!against || !savedAt || loading.value) return
  loading.value = true
  error.value = ''
  try {
    if (/\.xlsx$/i.test(draft.value.name)) {
      const result = await getDraftVersionDiff(draft.value.id, against)
      if (alive) spreadsheetDiff.value = result
    } else {
      const result = await getDraftComparison(draft.value.id, against)
      if (alive) {
        compare.value = result
        compareSavedAt.value = timeLabel(result.saved_at ?? savedAt)
      }
    }
  } catch (value) {
    if (alive) error.value = value instanceof Error ? value.message : '无法打开编辑中对比。'
  } finally {
    if (alive) loading.value = false
  }
}

void refresh()
void open()
window.addEventListener('beforeunload', confirmUnsaved)
onBeforeUnmount(() => {
  alive = false
  clearTimeout(poll)
  window.removeEventListener('beforeunload', confirmUnsaved)
})
</script>

<template>
  <ControlDialog
    :title="draft.name"
    :busy="loading || dirty"
    wide
    @close="emit('close')"
  >
    <div class="document-control__form">
      <header class="document-control__heading">
        <div class="document-control__meta">
          <strong>在线工作稿</strong>
          <span role="status">{{ savedStatus }}</span>
          <span v-if="draft.collaborator_ids.length">{{ draft.collaborator_ids.length }} 位协作者</span>
        </div>
        <div
          v-if="!accessLost && draft.status === 'editing'"
          class="document-control__actions"
        >
          <button
            v-if="draft.base_document_id && draft.saved_at"
            type="button"
            :disabled="loading || !!compare || !!spreadsheetDiff"
            @click="showComparison"
          >
            与基线对比
          </button>
          <button
            v-if="isOwner"
            type="button"
            :disabled="loading"
            @click="selectCollaborators"
          >
            邀请协作者
          </button>
          <button
            v-if="isOwner"
            type="button"
            class="document-control__primary"
            aria-label="完成编辑"
            :disabled="loading || !canFinish"
            @click="finish"
          >
            {{ dirty ? '等待更改同步…' : '完成编辑' }}
          </button>
        </div>
      </header>
      <section
        v-if="!accessLost && proposedBaseline"
        class="document-control__form"
        aria-label="更新修订基线"
      >
        <p class="document-control__notice">
          现行版已更新到 V{{ proposedBaseline.version_number }}。请对比当前工作稿，再确认新的修订基线。
        </p>
        <div class="document-control__actions">
          <button
            type="button"
            :disabled="loading || !draft.saved_at"
            @click="showComparison"
          >
            与新现行版对比
          </button>
          <button
            type="button"
            :disabled="loading || dirty"
            @click="rebase"
          >
            确认以 V{{ proposedBaseline.version_number }} 为基线
          </button>
        </div>
      </section>
      <label v-if="!accessLost && isOwner && draft.status === 'editing'">本版变更说明
        <input
          v-model="changeSummary"
          maxlength="1000"
          placeholder="记录主要改动，便于审批人核对"
        />
      </label>
      <fieldset
        v-if="showCollaborators && draft.status === 'editing'"
        class="document-control__members"
      >
        <legend>协作编辑成员</legend>
        <div class="document-control__member-grid">
          <label
            v-for="member in draft.eligible_collaborators ?? []"
            :key="member.user_id"
          >
            <input
              v-model="collaboratorIds"
              type="checkbox"
              :value="member.user_id"
            />
            {{ member.display_name }}
          </label>
          <p v-if="!draft.eligible_collaborators?.length">
            当前没有符合条件的协作者。
          </p>
        </div>
        <div class="document-control__actions">
          <button
            type="button"
            :disabled="loading"
            @click="showCollaborators = false"
          >
            取消
          </button>
          <button
            type="button"
            :disabled="loading"
            @click="invite"
          >
            保存协作者
          </button>
        </div>
      </fieldset>
      <p
        v-if="draft.status === 'finalizing'"
        class="document-control__notice"
        role="status"
      >
        {{ session && dirty
          ? '还有更改正在同步。同步完成后才能关闭编辑器。'
          : '正在等待当前编辑者结束会话和最终保存。保存成功后将生成待送审版本。' }}
        <button
          v-if="session"
          type="button"
          :disabled="closeRequested"
          @click="closeWhenSynced"
        >
          {{ closeRequested ? '正在等待同步' : '同步后关闭编辑器' }}
        </button>
      </p>
      <p
        v-if="draft.error || error"
        class="document-control__error"
        role="alert"
      >
        {{ error || draft.error }}
        <button
          v-if="error && session && !ready && draft.status === 'editing'"
          type="button"
          :disabled="loading || dirty"
          @click="reconnect"
        >
          重新连接编辑器
        </button>
      </p>
      <template v-if="compare">
        <div class="document-control__actions">
          <span class="document-control__muted">编辑中预览 · 已保存稿件 {{ compareSavedAt }}</span>
          <button
            type="button"
            @click="compare = undefined"
          >
            关闭对比
          </button>
        </div>
        <OfficeEditor
          :configuration="compare"
          :comparison="compare.comparison"
          @error="error = $event"
        />
      </template>
      <section
        v-if="spreadsheetDiff"
        aria-label="已保存工作稿的单元格差异"
      >
        <div class="document-control__actions">
          <strong>已保存工作稿的单元格差异</strong>
          <button
            type="button"
            @click="spreadsheetDiff = undefined"
          >
            关闭对比
          </button>
        </div>
        <p class="document-control__muted">
          {{ spreadsheetDiff.coverage }}
        </p>
        <p
          v-if="spreadsheetDiff.truncated"
          class="document-control__muted"
        >
          显示了部分差异，请同时核对原件。
        </p>
        <pre v-if="spreadsheetDiff.lines.length">{{ spreadsheetDiff.lines.join('\n') }}</pre>
        <p v-else-if="spreadsheetDiff.source === 'spreadsheet_structure' && !spreadsheetDiff.truncated">
          未检测到单元格变化。
        </p>
      </section>
      <OfficeEditor
        v-if="session"
        v-show="!compare"
        :configuration="session"
        @ready="ready = true"
        @dirty="dirtyChanged"
        @error="officeError"
      />
      <div
        v-else-if="!accessLost && draft.status === 'failed' && isOwner"
        class="document-control__actions"
      >
        <button
          type="button"
          :disabled="loading"
          @click="recover"
        >
          从上次保存恢复工作稿
        </button>
      </div>
      <button
        v-else-if="!accessLost && draft.status === 'editing'"
        type="button"
        :disabled="loading"
        @click="open"
      >
        {{ loading ? '正在打开…' : '重新打开编辑器' }}
      </button>
    </div>
  </ControlDialog>
</template>
