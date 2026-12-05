<script setup lang="ts">
import { computed, onBeforeUnmount, ref, useId, watch } from 'vue'
import {
  acknowledgeControlIssue, decideControlledVersion, releaseControlledVersion, revisionLabels, submitControlledVersion,
  type LibraryWorkflow, type ReceiptTask, type ReviewTask, type RevisionStatus,
} from '../../api/documentControl'
import {
  getDocumentVersionDiff, getKnowledgeDocument, listDocumentVersions, parseKnowledgeDocument,
  type DocumentVersionDiff, type KnowledgeDocument,
} from '../../api/knowledge'
import DocumentPreview from '../knowledge/DocumentPreview.vue'
import { progressLabel, timeLabel } from '../knowledge/knowledgeUi'
import ControlChunks from './ControlChunks.vue'
import ControlDialog from './ControlDialog.vue'
import { documentProcessing, originalSaveFailed, parseStage } from './controlParsing'

const props = defineProps<{
  documentId: string
  initialPage?: number
  canManage?: boolean
  workflow?: LibraryWorkflow
  review?: ReviewTask
  receipt?: ReceiptTask
}>()
const emit = defineEmits<{ close: []; updated: [message: string]; revise: [parent: KnowledgeDocument]; parseRetried: [] }>()
const versions = ref<KnowledgeDocument[]>([])
const selected = ref<KnowledgeDocument>()
const current = computed(() => versions.value.find(item => item.is_current))
const revision = computed(() => props.workflow?.revisions.find(item => item.document_id === selected.value?.id))
const activeStatus = computed<RevisionStatus>(() => {
  if (props.review) return 'review'
  return revision.value?.status ?? (selected.value?.is_current ? 'released' : 'superseded')
})
const baseline = computed(() => {
  if (props.review) return props.review.expected_current_id
  if (revision.value && ['review', 'approved'].includes(revision.value.status)) return revision.value.expected_current_id
  return current.value?.id !== selected.value?.id ? current.value?.id : undefined
})
const baselineVersion = computed(() => versions.value.find(item => item.id === baseline.value))
const tab = ref<'original' | 'diff'>(props.review?.expected_current_id ? 'diff' : 'original')
const showChunks = ref(false)
const chunksPanelId = useId()
const content = ref<DocumentVersionDiff>()
const contentLoading = ref(false)
const contentError = ref('')
const loading = ref(false)
const loadError = ref('')
const historyError = ref('')
const actionError = ref('')
const parseError = ref('')
const parseNotice = ref('')
const busy = ref(false)
const retryDiff = ref(0)
const reviewerId = ref('')
const comment = ref('')
const recipientIds = ref<string[]>([])
const recipientSearch = ref('')
const members = computed(() => props.workflow?.members ?? [])
const filteredMembers = computed(() => members.value.filter(item => item.display_name.toLowerCase().includes(recipientSearch.value.trim().toLowerCase())))
const canSubmit = computed(() => props.canManage && selected.value?.status === 'ready'
  && ['draft', 'returned'].includes(activeStatus.value))
const canCompare = computed(() => !!selected.value && !!baseline.value && selected.value.id !== baseline.value)
const canReview = computed(() => props.review && selected.value?.id === props.review.document_id && selected.value.status === 'ready')
const canRevise = computed(() => props.canManage && (selected.value?.is_current || ['draft', 'returned'].includes(activeStatus.value)))
const canRetryParse = computed(() => {
  const document = selected.value
  return props.canManage && document && ['ready', 'failed'].includes(document.status)
    && document.original_available !== false && !originalSaveFailed(document)
})
const previewLabels = { pending: '生成中', ready: '已生成', failed: '生成失败，可下载原件' }
const statusRefreshDelay = 5000
let alive = true

async function load(): Promise<void> {
  loading.value = true
  loadError.value = ''
  historyError.value = ''
  try {
    const doc = await getKnowledgeDocument(props.documentId)
    if (!alive) return
    selected.value = doc
    if (props.receipt) return
    const rows = await listDocumentVersions(doc.id).catch((value: unknown) => {
      if (alive) historyError.value = value instanceof Error ? value.message : '无法读取版本记录'
      return [doc]
    })
    if (alive) versions.value = rows
  } catch (value) {
    if (alive) loadError.value = value instanceof Error ? value.message : '无法读取原文'
  } finally {
    loading.value = false
  }
}

function selectVersion(event: Event): void {
  const value = (event.target as HTMLSelectElement).value
  selected.value = versions.value.find(item => item.id === value)
  tab.value = 'original'
  showChunks.value = false
  actionError.value = ''
  parseError.value = ''
  parseNotice.value = ''
  reviewerId.value = ''
  recipientIds.value = []
  recipientSearch.value = ''
}

function kind(line: string): string {
  if (line.startsWith('+++') || line.startsWith('---') || line.startsWith('@@')) return 'heading'
  if (line.startsWith('+')) return 'added'
  if (line.startsWith('-')) return 'removed'
  return 'context'
}

async function perform(action: () => Promise<void>, notice: string): Promise<void> {
  if (busy.value) return
  busy.value = true
  actionError.value = ''
  try {
    await action()
    if (alive) emit('updated', notice)
  } catch (value) {
    if (alive) actionError.value = value instanceof Error ? value.message : '操作失败，请重试'
  } finally {
    busy.value = false
  }
}

function submit(): void {
  const doc = selected.value
  if (doc && reviewerId.value && canSubmit.value) {
    void perform(() => submitControlledVersion(doc.id, reviewerId.value), '已提交审批。')
  }
}

function decide(decision: 'approve' | 'return'): void {
  const task = props.review
  if (!task || !canReview.value) return
  const note = comment.value.trim()
  if (decision === 'return' && !note) {
    actionError.value = '请填写退回理由。'
    return
  }
  const message = decision === 'approve' ? '审批已通过，等待文控管理员发布。' : '已退回，请文控管理员处理。'
  void perform(() => decideControlledVersion(task.document_id, decision, note), message)
}

function release(): void {
  const doc = selected.value
  if (doc && props.canManage && activeStatus.value === 'approved' && recipientIds.value.length) {
    void perform(() => releaseControlledVersion(doc.id, recipientIds.value), '已发布为现行版，并向所选成员发放。')
  }
}

function acknowledge(): void {
  const receipt = props.receipt
  if (receipt && !receipt.acknowledged_at && selected.value?.id === receipt.document_id) {
    void perform(() => acknowledgeControlIssue(receipt.issue_id), '已签收此版本。')
  }
}

function updateDocument(document: KnowledgeDocument): void {
  // 刷新同一版本的解析状态时保留正在填写的表单。
  if (selected.value?.id === document.id) selected.value = document
  versions.value = versions.value.map(item => item.id === document.id ? document : item)
}

async function retryParse(): Promise<void> {
  const doc = selected.value
  if (!doc || !canRetryParse.value || busy.value) return
  busy.value = true
  parseError.value = ''
  parseNotice.value = ''
  try {
    const updated = await parseKnowledgeDocument(doc.id)
    if (alive) {
      updateDocument(updated)
      parseNotice.value = '已提交重新解析。'
      emit('parseRetried')
    }
  } catch (value) {
    if (alive) parseError.value = value instanceof Error ? value.message : '重新解析失败，请重试。'
  } finally {
    busy.value = false
  }
}

watch([() => selected.value?.id, baseline, tab, retryDiff], async ([id, against, section], _previous, onCleanup) => {
  let currentRequest = true
  onCleanup(() => { currentRequest = false })
  content.value = undefined
  contentError.value = ''
  contentLoading.value = false
  if (section !== 'diff' || !id || !against || id === against) return
  contentLoading.value = true
  try {
    const diff = await getDocumentVersionDiff(id, against)
    if (currentRequest) content.value = diff
  } catch (value) {
    if (currentRequest) contentError.value = value instanceof Error ? value.message : '无法读取正文差异'
  } finally {
    if (currentRequest) contentLoading.value = false
  }
})

watch([() => selected.value?.id, () => selected.value?.status, () => selected.value?.preview_status], ([selectedId, status, preview], _previous, onCleanup) => {
  if (!selectedId || !status || (!documentProcessing(status) && preview !== 'pending')) return
  const id = selectedId
  let timer: ReturnType<typeof setTimeout>
  let currentSelection = true
  onCleanup(() => {
    currentSelection = false
    clearTimeout(timer)
  })
  async function refreshStatus(): Promise<void> {
    const updated = await getKnowledgeDocument(id).catch(() => undefined)
    if (!currentSelection || selected.value?.id !== id) return
    if (updated) updateDocument(updated)
    if (!updated || (updated.status === status && updated.preview_status === preview)) {
      timer = setTimeout(() => void refreshStatus(), statusRefreshDelay)
    }
  }
  timer = setTimeout(() => void refreshStatus(), statusRefreshDelay)
})

void load()
onBeforeUnmount(() => { alive = false })
</script>

<template>
  <ControlDialog
    :title="review ? '审批工作单' : receipt ? '收文详情' : '文件详情'"
    :busy="busy"
    @close="emit('close')"
  >
    <p
      v-if="loadError"
      class="document-control__error"
      role="alert"
    >
      {{ loadError }} <button
        type="button"
        :disabled="loading"
        @click="load"
      >
        重试
      </button>
    </p>
    <p
      v-else-if="!selected"
      role="status"
    >
      正在读取文件…
    </p>
    <template v-if="selected">
      <div class="document-control__version-head">
        <div>
          <h3>{{ selected.name }}</h3>
          <div class="document-control__meta">
            <span>V{{ selected.version_number ?? 1 }}</span>
            <span
              class="document-control__badge"
              :data-status="activeStatus"
            >{{ revisionLabels[activeStatus] }}</span>
            <span v-if="selected.published_at">生效于 {{ timeLabel(selected.published_at) }}</span>
            <span v-if="revision?.reviewer_name">审批人 {{ revision.reviewer_name }}</span>
          </div>
        </div>
        <button
          v-if="canRevise"
          type="button"
          :disabled="busy"
          @click="emit('revise', selected)"
        >
          上传新版
        </button>
      </div>
      <p
        v-if="historyError"
        class="document-control__error"
        role="alert"
      >
        {{ historyError }}
      </p>
      <p
        v-if="revision?.comment"
        class="document-control__comment"
      >
        {{ activeStatus === 'returned' ? '退回理由' : '审批意见' }} · {{ revision.comment }}
      </p>
      <p
        v-if="selected.change_summary"
        class="document-control__comment"
      >
        变更说明 · {{ selected.change_summary }}
      </p>
      <section
        v-if="canManage"
        class="document-control__parsing"
        aria-label="解析诊断"
      >
        <header class="document-control__parsing-head">
          <div>
            <h3>解析诊断</h3>
            <div
              class="document-control__meta"
              role="status"
            >
              <strong
                class="document-control__parse-stage"
                :data-status="selected.status"
              >{{ parseStage(selected) }}</strong>
              <span>{{ progressLabel(selected.progress) }}</span>
            </div>
          </div>
          <div class="document-control__actions">
            <button
              type="button"
              :aria-expanded="showChunks"
              :aria-controls="showChunks ? chunksPanelId : undefined"
              @click="showChunks = !showChunks"
            >
              {{ showChunks ? '收起分块明细' : '查看分块明细' }}
            </button>
            <button
              v-if="canRetryParse"
              type="button"
              :disabled="busy"
              @click="retryParse"
            >
              重新解析
            </button>
          </div>
        </header>
        <progress
          max="1"
          :value="selected.progress"
          aria-label="解析进度"
        />
        <div class="document-control__meta">
          <span>分块 {{ selected.chunk_count }} 个</span>
          <span v-if="selected.searchable !== undefined">{{ selected.searchable ? '当前可检索' : '当前不可检索' }}</span>
          <span v-if="selected.preview_status">预览{{ previewLabels[selected.preview_status] }}</span>
        </div>
        <div
          v-if="selected.status === 'failed' || selected.error_code || selected.error_message"
          class="document-control__parse-error"
        >
          <p>{{ selected.status === 'failed' ? '失败原因' : '最近一次处理异常' }} · {{ selected.error_message || '未返回详细原因' }}</p>
          <p v-if="selected.error_code">
            错误码 <code>{{ selected.error_code }}</code>
          </p>
          <p v-if="originalSaveFailed(selected) || (selected.status === 'failed' && selected.original_available === false)">
            请重新上传原件。
          </p>
        </div>
        <p
          v-if="parseNotice"
          class="document-control__muted"
          role="status"
        >
          {{ parseNotice }}
        </p>
        <p
          v-if="parseError"
          class="document-control__error"
          role="alert"
        >
          {{ parseError }}
        </p>
        <ControlChunks
          v-if="showChunks"
          :id="chunksPanelId"
          :key="selected.id"
          :document-id="selected.id"
          :version-number="selected.version_number ?? 1"
        />
      </section>
      <div class="document-control__toolbar document-control__toolbar--version">
        <div
          class="document-control__segments"
          aria-label="文件详情视图"
        >
          <button
            type="button"
            :aria-pressed="tab === 'original'"
            @click="tab = 'original'"
          >
            文件原文
          </button>
          <button
            v-if="canCompare"
            type="button"
            :aria-pressed="tab === 'diff'"
            @click="tab = 'diff'"
          >
            版本比对
          </button>
        </div>
        <label
          v-if="!review && !receipt && versions.length > 1"
          class="document-control__version-select"
        >版本记录
          <select
            :value="selected.id"
            :disabled="busy"
            @change="selectVersion"
          >
            <option
              v-for="version in versions"
              :key="version.id"
              :value="version.id"
            >
              V{{ version.version_number ?? 1 }}{{ version.is_current ? ' · 现行版' : '' }} · {{ timeLabel(version.created_at) }}
            </option>
          </select>
        </label>
      </div>

      <DocumentPreview
        v-if="tab === 'original'"
        :key="selected.id"
        :document="selected"
        :initial-page="selected.id === documentId ? initialPage : undefined"
        embedded
      />
      <section
        v-else
        class="document-control__diff"
        aria-label="正文差异"
        :aria-busy="contentLoading"
      >
        <h3>{{ baselineVersion?.version_number ? `V${baselineVersion.version_number}` : '比对基线' }} → V{{ selected.version_number ?? 1 }}</h3>
        <p
          v-if="contentLoading"
          role="status"
        >
          正在读取正文差异…
        </p>
        <p
          v-else-if="contentError"
          class="document-control__error"
          role="alert"
        >
          {{ contentError }} <button
            type="button"
            @click="retryDiff++"
          >
            重试
          </button>
        </p>
        <template v-else-if="content">
          <p
            v-if="content.truncated"
            class="document-control__muted"
          >
            显示了部分提取正文，请同时核对原件。
          </p>
          <pre v-if="content.lines.length"><span
v-for="(line, index) in content.lines"
                                                 :key="index"
:data-kind="kind(line)"
          >{{ line }}{{ '\n' }}</span></pre>
          <p v-else-if="!content.truncated">
            已提取的正文没有差异。
          </p>
        </template>
      </section>
      <p
        v-if="review && !review.expected_current_id"
        class="document-control__muted"
      >
        这是首版文件，请核对原文。
      </p>
      <p
        v-if="!canManage && documentProcessing(selected.status)"
        class="document-control__muted"
        role="status"
      >
        文件正在解析，完成后自动更新此页。
      </p>

      <div
        v-if="receipt?.acknowledged_at"
        class="document-control__notice"
        role="status"
      >
        已签收于 {{ timeLabel(receipt.acknowledged_at) }}
      </div>
      <div
        v-else-if="receipt"
        class="document-control__actions document-control__actions--footer"
      >
        <button
          type="button"
          class="document-control__primary"
          :disabled="busy"
          @click="acknowledge"
        >
          确认签收
        </button>
      </div>
      <div
        v-else-if="canReview"
        class="document-control__form document-control__form--workflow"
      >
        <label>审批意见（退回时必填）
          <textarea
            v-model="comment"
            rows="2"
            maxlength="1000"
            :disabled="busy"
          />
        </label>
        <div class="document-control__actions">
          <button
            type="button"
            :disabled="busy"
            @click="decide('return')"
          >
            退回补正
          </button>
          <button
            type="button"
            class="document-control__primary"
            :disabled="busy || contentLoading"
            @click="decide('approve')"
          >
            批准待发布
          </button>
        </div>
      </div>
      <form
        v-else-if="canSubmit"
        class="document-control__form document-control__form--workflow"
        @submit.prevent="submit"
      >
        <label>指定审批人
          <select
            v-model="reviewerId"
            required
            :disabled="busy || members.length < 2"
          >
            <option
              disabled
              value=""
            >请选择审批人</option>
            <option
              v-for="member in members"
              :key="member.user_id"
              :value="member.user_id"
            >{{ member.display_name }}</option>
          </select>
        </label>
        <p
          v-if="members.length < 2"
          class="document-control__muted"
        >
          当前空间暂无其他可用审批人。
        </p>
        <p
          v-else
          class="document-control__muted"
        >
          请选择一位未上传此版本的成员。
        </p>
        <div class="document-control__actions">
          <button
            type="submit"
            class="document-control__primary"
            :disabled="busy || !reviewerId"
          >
            提交审批
          </button>
        </div>
      </form>
      <form
        v-else-if="canManage && activeStatus === 'approved'"
        class="document-control__form document-control__form--workflow"
        @submit.prevent="release"
      >
        <fieldset class="document-control__members">
          <legend>发放接收人</legend>
          <input
            v-model="recipientSearch"
            type="search"
            aria-label="搜索接收人"
            placeholder="搜索接收人"
            :disabled="busy"
          />
          <div class="document-control__member-grid">
            <label
              v-for="member in filteredMembers"
              :key="member.user_id"
            >
              <input
                v-model="recipientIds"
                type="checkbox"
                :value="member.user_id"
                :disabled="busy"
              />
              {{ member.display_name }}
            </label>
            <p
              v-if="!filteredMembers.length"
              class="document-control__muted"
            >
              暂无匹配成员。
            </p>
          </div>
        </fieldset>
        <div class="document-control__actions">
          <span class="document-control__muted">已选 {{ recipientIds.length }} 人，发布后立即生效。</span>
          <button
            type="submit"
            class="document-control__primary"
            :disabled="busy || !recipientIds.length"
          >
            发布并发放
          </button>
        </div>
      </form>
      <p
        v-if="actionError"
        class="document-control__error"
        role="alert"
      >
        {{ actionError }}
      </p>
    </template>
  </ControlDialog>
</template>
