<script setup lang="ts">
import { computed, onBeforeUnmount, ref, useId, watch } from 'vue'
import {
  acknowledgeControlIssue, canSubmitControlRevision, decideControlledVersion, releaseControlledVersion, revisionLabels, submitControlledVersion,
  type LibraryWorkflow, type ReceiptTask, type ReviewTask, type RevisionStatus,
} from '../../api/documentControl'
import {
  getDocumentPreviewPageCount, getDocumentVersionDiff, getKnowledgeDocument, listDocumentVersions, parseKnowledgeDocument,
  type DocumentVersionDiff, type KnowledgeChunkItem, type KnowledgeDocument,
} from '../../api/knowledge'
import { getOfficeComparison, type OfficeComparison } from '../../api/knowledgeEditing'
import DocumentPreview from '../knowledge/DocumentPreview.vue'
import { progressLabel, timeLabel } from '../knowledge/knowledgeUi'
import ControlChunks from './ControlChunks.vue'
import ControlDialog from './ControlDialog.vue'
import ControlReviewForm from './ControlReviewForm.vue'
import OfficeEditor from './OfficeEditor.vue'
import { documentProcessing, originalSaveFailed, parseStage } from './controlParsing'

const props = withDefaults(defineProps<{
  documentId: string
  initialPage?: number
  canManage?: boolean
  canContribute?: boolean
  canPublish?: boolean
  editorAvailable?: boolean
  editorBusy?: boolean
  editorError?: string
  actorId?: string
  workflow?: LibraryWorkflow
  review?: ReviewTask
  receipt?: ReceiptTask
}>(), {
  initialPage: undefined, canContribute: undefined, canPublish: undefined, editorError: '',
  actorId: undefined, workflow: undefined, review: undefined, receipt: undefined,
})
const emit = defineEmits<{ close: []; updated: [message: string]; revise: [parent: KnowledgeDocument]; edit: [source: KnowledgeDocument]; parseRetried: [] }>()
const versions = ref<KnowledgeDocument[]>([])
const selected = ref<KnowledgeDocument>()
const current = computed(() => versions.value.find(item => item.is_current))
const revision = computed(() => props.workflow?.revisions.find(item => item.document_id === selected.value?.id))
const issue = computed(() => props.workflow?.issues.find(item => item.document_id === selected.value?.id))
const activeStatus = computed<RevisionStatus>(() => {
  if (props.review) return 'review'
  return revision.value?.status ?? (selected.value?.is_current ? 'released' : 'superseded')
})
const processSteps = computed(() => {
  const status = activeStatus.value
  const recipients = issue.value?.recipients ?? []
  const receiptNeeded = recipients.length > 0
  const receiptDone = receiptNeeded && recipients.every(item => item.acknowledged_at)
  return [
    { label: '草稿', done: status !== 'draft', current: status === 'draft' },
    { label: '审批', done: ['approved', 'released', 'superseded'].includes(status), current: status === 'review' || status === 'returned' },
    { label: '待发布', done: ['released', 'superseded'].includes(status), current: status === 'approved' },
    { label: '正式生效', done: ['released', 'superseded'].includes(status), current: false },
    { label: '签收', done: receiptDone || !receiptNeeded, current: status === 'released' && receiptNeeded && !receiptDone },
  ]
})
const currentNode = computed(() => {
  if (activeStatus.value === 'draft') return '待送审'
  if (activeStatus.value === 'review') return revision.value?.reviewer_name ? `待 ${revision.value.reviewer_name} 审批` : '审批中'
  if (activeStatus.value === 'returned') return '已退回，等待修改后重新送审'
  if (activeStatus.value === 'approved') return '待发布'
  if (activeStatus.value === 'released' && issue.value?.recipients.some(item => !item.acknowledged_at)) return '已生效，等待签收'
  if (activeStatus.value === 'released') return '已生效'
  return '历史版本'
})
const nodeSince = computed(() => activeStatus.value === 'review' ? revision.value?.submitted_at
  : activeStatus.value === 'approved' || activeStatus.value === 'returned' ? revision.value?.decided_at
    : activeStatus.value === 'released' ? issue.value?.released_at : selected.value?.updated_at)

function elapsedSince(value?: string | null): string {
  if (!value) return '时间不可用'
  const seconds = Math.max(0, Math.floor((Date.now() - Date.parse(value)) / 1000))
  if (seconds < 3600) return `已等待 ${Math.max(1, Math.floor(seconds / 60))} 分钟`
  if (seconds < 86400) return `已等待 ${Math.floor(seconds / 3600)} 小时`
  return `已等待 ${Math.floor(seconds / 86400)} 天`
}
const comparedAgainst = ref('')
const comparedTarget = ref('')
const comparisonTarget = computed(() => versions.value.find(item => item.id === comparedTarget.value) ?? selected.value)
const pinnedComparison = computed(() => props.review || (revision.value && ['review', 'approved'].includes(revision.value.status)))
const baseline = computed(() => {
  if (props.review) return props.review.expected_current_id
  if (revision.value && ['review', 'approved'].includes(revision.value.status)) return revision.value.expected_current_id
  const target = comparisonTarget.value
  if (comparedAgainst.value && comparedAgainst.value !== target?.id) return comparedAgainst.value
  if (current.value && current.value.id !== target?.id) return current.value.id
  return versions.value.find(item => item.id !== target?.id)?.id
})
const baselineVersion = computed(() => versions.value.find(item => item.id === baseline.value))
const tab = ref<'original' | 'diff'>(props.review?.expected_current_id ? 'diff' : 'original')
const showChunks = ref(false)
const selectedChunk = ref<KnowledgeChunkItem>()
const selectedChunkNumber = ref<number | null>(null)
const mobilePane = ref<'original' | 'chunks'>('original')
const chunksPanelId = useId()
const content = ref<DocumentVersionDiff>()
const contentLoading = ref(false)
const contentError = ref('')
const showOriginals = ref(false)
const baselinePages = ref<number | null>(null)
const targetPages = ref<number | null>(null)
const paginationChanged = computed(() => baselinePages.value !== null && targetPages.value !== null
  && baselinePages.value !== targetPages.value)
const office = ref<OfficeComparison>()
const officeBusy = ref(false)
const officeError = ref('')
const diffText = ref<HTMLPreElement>()
const changeIndex = ref(-1)
const loading = ref(false)
const loadError = ref('')
const historyError = ref('')
const actionError = ref('')
const parseError = ref('')
const parseNotice = ref('')
const busy = ref(false)
const retryDiff = ref(0)
const comment = ref('')
const recipientIds = ref<string[]>([])
const recipientSearch = ref('')
const members = computed(() => props.workflow?.members ?? [])
const reviewers = computed(() => (props.workflow?.reviewers ?? members.value).filter(member =>
  member.user_id !== props.actorId && !revision.value?.ineligible_reviewer_ids?.includes(member.user_id)))
const filteredMembers = computed(() => members.value.filter(item => item.display_name.toLowerCase().includes(recipientSearch.value.trim().toLowerCase())))
const canSubmit = computed(() => (revision.value?.can_submit ?? props.canContribute ?? props.canManage)
  && selected.value?.original_available !== false
  && canSubmitControlRevision(selected.value?.status, activeStatus.value, revision.value?.can_reassign))
const canCompare = computed(() => !!comparisonTarget.value && !!baseline.value && comparisonTarget.value.id !== baseline.value)
const canReview = computed(() => props.review && selected.value?.id === props.review.document_id
  && selected.value.original_available !== false && ['ready', 'failed'].includes(selected.value.status))
const canRevise = computed(() => (props.canContribute ?? props.canManage) && (selected.value?.is_current || ['draft', 'returned'].includes(activeStatus.value)))
const canEdit = computed(() => props.editorAvailable && (props.canContribute ?? props.canManage) && !props.review && !props.receipt
  && selected.value?.original_available !== false && /\.(docx|xlsx)$/i.test(selected.value?.name ?? '')
  && ['released', 'superseded', 'returned'].includes(activeStatus.value))
const canUseOfficeComparison = computed(() => canCompare.value && isWordDocument(comparisonTarget.value)
  && (!baselineVersion.value || isWordDocument(baselineVersion.value)))
const canPublish = computed(() => props.canPublish ?? props.canManage)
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
    if (!alive) return
    versions.value = rows
    const listed = rows.find(item => item.id === doc.id)
    if (listed?.uploaded_by_name) selected.value = { ...doc, uploaded_by_name: listed.uploaded_by_name }
    const pinned = props.review?.expected_current_id ?? revision.value?.expected_current_id
    if (pinned && !rows.some(item => item.id === pinned)) {
      // 当列表只返回当前可列出的版本时，仍通过权限接口请求审批记录明确绑定的基线。
      const source = await getKnowledgeDocument(pinned).catch(() => undefined)
      if (alive && source?.id === pinned) versions.value = [...versions.value, source]
    }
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
  comparedAgainst.value = ''
  comparedTarget.value = ''
  showChunks.value = false
  clearSelectedChunk()
  actionError.value = ''
  parseError.value = ''
  parseNotice.value = ''
  recipientIds.value = []
  recipientSearch.value = ''
}

function clearSelectedChunk(): void {
  selectedChunk.value = undefined
  selectedChunkNumber.value = null
}

function selectChunk(chunk: KnowledgeChunkItem, number: number): void {
  selectedChunk.value = chunk
  selectedChunkNumber.value = number
  mobilePane.value = 'original'
}

function toggleChunks(): void {
  showChunks.value = !showChunks.value
  mobilePane.value = showChunks.value ? 'chunks' : 'original'
  if (!showChunks.value) clearSelectedChunk()
}

function selectComparisonVersion(side: 'baseline' | 'target', event: Event): void {
  const id = (event.target as HTMLSelectElement).value
  const previousBaseline = baseline.value ?? ''
  const previousTarget = comparisonTarget.value?.id ?? ''
  if (side === 'baseline') {
    comparedAgainst.value = id
    if (id === previousTarget) comparedTarget.value = previousBaseline
  } else {
    comparedTarget.value = id
    if (id === previousBaseline) comparedAgainst.value = previousTarget
  }
}

function isWordDocument(document?: KnowledgeDocument): boolean {
  return !!document && document.original_available !== false
    && (document.mime === 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
      || document.name.toLowerCase().endsWith('.docx'))
}

async function openOfficeComparison(): Promise<void> {
  const targetId = comparisonTarget.value?.id
  const against = baseline.value
  if (!targetId || !against || !canUseOfficeComparison.value || officeBusy.value) return
  officeBusy.value = true
  officeError.value = ''
  try {
    const configuration = await getOfficeComparison(targetId, against)
    if (alive && comparisonTarget.value?.id === targetId && baseline.value === against && tab.value === 'diff') {
      office.value = configuration
      showOriginals.value = false
    }
  } catch (value) {
    if (alive && comparisonTarget.value?.id === targetId && baseline.value === against) {
      officeError.value = value instanceof Error ? value.message : '无法打开 Word 红线对比。'
    }
  } finally {
    if (alive) officeBusy.value = false
  }
}

function kind(line: string): string {
  if (line.startsWith('+++') || line.startsWith('---') || line.startsWith('@@')) return 'heading'
  if (line.startsWith('+')) return 'added'
  if (line.startsWith('-')) return 'removed'
  return 'context'
}

function moveChange(direction: -1 | 1): void {
  const list = diffText.value?.querySelectorAll<HTMLElement>('[data-change="start"]')
  if (!list?.length) return
  const from = changeIndex.value < 0 && direction < 0 ? 0 : changeIndex.value
  changeIndex.value = (from + direction + list.length) % list.length
  const target = list[changeIndex.value]
  target.scrollIntoView({ block: 'center' })
  target.focus({ preventScroll: true })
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

function submit(reviewerId: string): void {
  const doc = selected.value
  if (doc && canSubmit.value) {
    void perform(() => submitControlledVersion(doc.id, reviewerId), revision.value?.can_reassign ? '已改派审批人。' : '已提交审批。')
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
  if (doc && canPublish.value && activeStatus.value === 'approved' && recipientIds.value.length) {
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
  if (selected.value?.id === document.id) selected.value = {
    ...document, uploaded_by_name: document.uploaded_by_name ?? selected.value.uploaded_by_name,
  }
  versions.value = versions.value.map(item => item.id === document.id
    ? { ...document, uploaded_by_name: document.uploaded_by_name ?? item.uploaded_by_name } : item)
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

watch([() => comparisonTarget.value?.id, baseline, tab, retryDiff], async ([id, against, section], _previous, onCleanup) => {
  let currentRequest = true
  onCleanup(() => { currentRequest = false })
  content.value = undefined
  contentError.value = ''
  contentLoading.value = false
  office.value = undefined
  officeError.value = ''
  showOriginals.value = false
  changeIndex.value = -1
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

watch(tab, section => {
  if (section === 'diff') clearSelectedChunk()
})

watch([
  showOriginals,
  () => baselineVersion.value?.preview_status === 'ready' ? baselineVersion.value.id : undefined,
  () => comparisonTarget.value?.preview_status === 'ready' ? comparisonTarget.value.id : undefined,
], async ([visible, baselineId, targetId], _previous, onCleanup) => {
  baselinePages.value = null
  targetPages.value = null
  if (!visible) return
  const request = new AbortController()
  onCleanup(() => request.abort())
  const [before, after] = await Promise.allSettled([
    baselineId ? getDocumentPreviewPageCount(baselineId, request.signal) : null,
    targetId ? getDocumentPreviewPageCount(targetId, request.signal) : null,
  ])
  if (!request.signal.aborted) {
    baselinePages.value = before.status === 'fulfilled' ? before.value : null
    targetPages.value = after.status === 'fulfilled' ? after.value : null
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
    :wide="showChunks && tab === 'original'"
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
            <span v-if="selected.uploaded_by_name">编制人 {{ selected.uploaded_by_name }}</span>
            <span v-if="revision?.reviewer_name">审批人 {{ revision.reviewer_name }}</span>
          </div>
        </div>
        <div class="document-control__actions">
          <button
            v-if="canEdit"
            type="button"
            :disabled="busy || editorBusy"
            @click="emit('edit', selected)"
          >
            {{ selected.is_current ? '发起在线修订' : '从此版创建在线工作稿' }}
          </button>
          <button
            v-if="canRevise"
            type="button"
            :disabled="busy"
            @click="emit('revise', selected)"
          >
            上传新版
          </button>
        </div>
      </div>
      <section
        class="document-control__flow"
        aria-label="文件发布流程"
      >
        <div class="document-control__flow-current">
          <strong>当前节点：{{ currentNode }}</strong>
          <span>{{ elapsedSince(nodeSince) }}</span>
        </div>
        <ol>
          <li
            v-for="step in processSteps"
            :key="step.label"
            :data-state="step.current ? 'current' : step.done ? 'done' : 'pending'"
          >
            <span>{{ step.done ? '✓' : step.current ? '●' : '○' }}</span>
            {{ step.label }}
          </li>
        </ol>
        <p v-if="selected.status === 'failed'">
          解析失败不阻止查看原件和审批；发布后解析完成前，该版本暂不可用于问答。
        </p>
      </section>
      <p
        v-if="editorError"
        class="document-control__error"
        role="alert"
      >
        {{ editorError }}
      </p>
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
            v-if="!receipt"
            type="button"
            :aria-expanded="showChunks"
            :aria-controls="showChunks ? chunksPanelId : undefined"
            @click="toggleChunks"
          >
            {{ showChunks ? '收起分块明细' : '查看分块明细' }}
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
      <div
        v-if="tab === 'original'"
        class="document-control__source-review"
        :class="{ 'document-control__source-review--split': showChunks }"
        :data-mobile-pane="mobilePane"
      >
        <div
          v-if="showChunks"
          class="document-control__source-review-switch"
          aria-label="原文与分块视图"
        >
          <button
            type="button"
            :aria-pressed="mobilePane === 'original'"
            @click="mobilePane = 'original'"
          >
            原文
          </button>
          <button
            type="button"
            :aria-pressed="mobilePane === 'chunks'"
            @click="mobilePane = 'chunks'"
          >
            分块
          </button>
        </div>
        <DocumentPreview
          :key="selected.id"
          :document="selected"
          :initial-page="selected.id === documentId ? initialPage : undefined"
          :selected-chunk="selectedChunk"
          :interactive-pdf="showChunks"
          embedded
        />
        <ControlChunks
          v-if="showChunks"
          :id="chunksPanelId"
          :key="selected.id"
          :document-id="selected.id"
          :version-number="selected.version_number ?? 1"
          :selected-number="selectedChunkNumber"
          @select="selectChunk"
          @clear="clearSelectedChunk"
        />
      </div>
      <section
        v-else
        class="document-control__diff"
        aria-label="正文差异"
        :aria-busy="contentLoading"
      >
        <h3>{{ baselineVersion?.version_number ? `V${baselineVersion.version_number}` : '比对基线' }} → V{{ comparisonTarget?.version_number ?? 1 }}</h3>
        <div
          v-if="!pinnedComparison && versions.length > 1"
          class="document-control__form-grid"
        >
          <label class="document-control__version-select">基线版本
            <select
              :value="baseline"
              @change="selectComparisonVersion('baseline', $event)"
            >
              <option
                v-for="version in versions"
                :key="version.id"
                :value="version.id"
              >V{{ version.version_number ?? 1 }}</option>
            </select>
          </label>
          <label class="document-control__version-select">目标版本
            <select
              :value="comparisonTarget?.id"
              @change="selectComparisonVersion('target', $event)"
            >
              <option
                v-for="version in versions"
                :key="version.id"
                :value="version.id"
              >V{{ version.version_number ?? 1 }}</option>
            </select>
          </label>
        </div>
        <div class="document-control__actions">
          <button
            v-if="canUseOfficeComparison"
            type="button"
            :disabled="officeBusy"
            @click="office ? office = undefined : openOfficeComparison()"
          >
            {{ office ? '收起 Word 红线' : '查看 Word 红线' }}
          </button>
          <button
            v-if="baselineVersion && comparisonTarget"
            type="button"
            :aria-expanded="showOriginals"
            @click="showOriginals = !showOriginals"
          >
            {{ showOriginals ? '收起两版原文' : '并排核对原文' }}
          </button>
        </div>
        <p
          v-if="officeError"
          class="document-control__error"
          role="alert"
        >
          {{ officeError }}
        </p>
        <OfficeEditor
          v-if="office"
          :configuration="office"
          :comparison="office.comparison"
          @error="officeError = $event"
        />
        <p
          v-if="showOriginals && paginationChanged"
          class="document-control__notice"
          role="status"
        >
          预览页数从 {{ baselinePages }} 页变为 {{ targetPages }} 页，请核对分页和引用页码。
        </p>
        <div
          v-if="showOriginals && baselineVersion && comparisonTarget"
          class="document-control__compare-originals"
        >
          <div>
            <h4>V{{ baselineVersion.version_number ?? 1 }} 原文<span v-if="baselinePages !== null"> · {{ baselinePages }} 页</span></h4>
            <DocumentPreview
              :key="baselineVersion.id"
              :document="baselineVersion"
              embedded
            />
          </div>
          <div>
            <h4>V{{ comparisonTarget.version_number ?? 1 }} 原文<span v-if="targetPages !== null"> · {{ targetPages }} 页</span></h4>
            <DocumentPreview
              :key="comparisonTarget.id"
              :document="comparisonTarget"
              embedded
            />
          </div>
        </div>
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
            v-if="content.coverage"
            class="document-control__muted"
          >
            {{ content.coverage }}
          </p>
          <p
            v-if="content.truncated"
            class="document-control__muted"
          >
            显示了部分差异，请同时核对原件。
          </p>
          <div
            v-if="content.lines.some(line => line.startsWith('@@'))"
            class="document-control__actions"
          >
            <button
              type="button"
              @click="moveChange(-1)"
            >
              上一处变更
            </button>
            <button
              type="button"
              @click="moveChange(1)"
            >
              下一处变更
            </button>
          </div>
          <pre
            v-if="content.lines.length"
            ref="diffText"
          ><span
v-for="(line, index) in content.lines"
                                                 :key="index"
:data-kind="kind(line)"
:data-change="line.startsWith('@@') ? 'start' : undefined"
:tabindex="line.startsWith('@@') ? -1 : undefined"
          >{{ line }}{{ '\n' }}</span></pre>
          <p v-else-if="content.source === 'identical'">
            两份原件内容完全相同。
          </p>
          <p v-else-if="content.source === 'visual_only'">
            请并排核对两份原文。
          </p>
          <p v-else-if="!content.truncated">
            在本次比较覆盖的内容中未发现差异。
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
      <ControlReviewForm
        v-else-if="canSubmit"
        :key="selected.id"
        class="document-control__form--workflow"
        :members="reviewers"
        :busy="busy"
        :reassign="revision?.can_reassign"
        @submit="submit"
      />
      <form
        v-else-if="canPublish && activeStatus === 'approved'"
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

<style scoped lang="scss">
@use '../../styles/variables' as *;

.document-control__source-review {
  min-width: 0;
  margin-top: 12px;

  &--split {
    display: grid;
    grid-template-columns: minmax(0, 1.7fr) minmax(310px, 1fr);
    gap: 16px;
    align-items: start;
  }
  &--split :deep(.document-preview__reader) { height: min(68dvh, 820px); }
  &--split :deep(.control-chunks) { min-width: 0; padding: 0; border: 0; }
  &--split :deep(.control-chunks__list) { max-height: min(54dvh, 690px); }
  &-switch { display: none; }
}

.document-control__flow {
  margin: 12px 0 16px;
  padding: 12px 14px;
  border: 1px solid $line;
  border-radius: 10px;
  background: $surface;

  &-current { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px; color: $ink; }
  &-current span, p { color: $muted; font-size: 12px; }
  ol { display: flex; flex-wrap: wrap; gap: 8px 18px; padding: 0; margin: 12px 0 0; list-style: none; }
  li { display: inline-flex; gap: 6px; align-items: center; color: $muted; font-size: 12px; }
  li[data-state='done'] { color: $green; }
  li[data-state='current'] { color: $ink; font-weight: 700; }
  p { margin: 10px 0 0; }
}

@media (max-width: 900px) {
  .document-control__source-review--split { display: block; }
  .document-control__source-review-switch {
    display: flex; gap: 6px; margin-bottom: 10px;
    button { min-height: 42px; padding: 7px 14px; border: 1px solid $line; border-radius: 6px; background: $surface; color: $ink; }
    button[aria-pressed='true'] { background: $selection; border-color: $green; color: $green; }
  }
  .document-control__source-review--split[data-mobile-pane='original'] :deep(.control-chunks),
  .document-control__source-review--split[data-mobile-pane='chunks'] :deep(.document-preview) { display: none; }
}
</style>
