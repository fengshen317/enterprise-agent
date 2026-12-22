<script setup lang="ts">
import { computed, onBeforeUnmount, ref, useId, watch } from 'vue'
import { confirmingWrite } from '../../api/documentWrites'
import { useDocumentRecovery } from '../knowledge/useDocumentRecovery'
import {
  acknowledgeControlIssue, getLibraryWorkflow, canSubmitControlRevision, decideControlledVersion, reassignControlTask, releaseControlledVersion, resendControlledVersion, sendControlReminder, waiveControlReceipt, revisionLabels, submitControlledVersion,
  type ApprovalNodeProgress, type LibraryWorkflow, type ReceiptTask, type ReviewTask, type RevisionStatus,
} from '../../api/documentControl'
import {
  getDocumentPreviewPageCount, getDocumentVersionDiff, getKnowledgeDocument, listDocumentVersions, parseDocument, parseKnowledgeDocument,
  type DocumentVersionDiff, type KnowledgeDocument,
} from '../../api/knowledge'
import { getOfficeComparison, type OfficeComparison } from '../../api/knowledgeEditing'
import DocumentPreview from '../knowledge/DocumentPreview.vue'
import { useChunkComparison } from '../knowledge/useChunkComparison'
import { progressLabel, timeLabel } from '../knowledge/knowledgeUi'
import ControlChunks from './ControlChunks.vue'
import ParsedText from './ParsedText.vue'
import ControlDialog from './ControlDialog.vue'
import WorkbenchTheme from '../../components/WorkbenchTheme.vue'
import ControlTimeline from './ControlTimeline.vue'
import ControlReviewForm from './ControlReviewForm.vue'
import OfficeEditor from './OfficeEditor.vue'
import { documentProcessing, originalSaveFailed, parseStage } from './controlParsing'

const props = withDefaults(defineProps<{
  documentId: string
  initialView?: 'document' | 'workflow'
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
  initialView: undefined, initialPage: undefined, canContribute: undefined, canPublish: undefined, editorError: '',
  actorId: undefined, workflow: undefined, review: undefined, receipt: undefined,
})
const emit = defineEmits<{ close: []; updated: [message: string]; revise: [parent: KnowledgeDocument]; edit: [source: KnowledgeDocument]; parseRetried: [] }>()
const view = ref<'document' | 'workflow'>(props.initialView ?? (props.review || props.receipt ? 'workflow' : 'document'))
const versions = ref<KnowledgeDocument[]>([])
const selected = ref<KnowledgeDocument>()
const current = computed(() => versions.value.find(item => item.is_current))
const reviewWorkflow = ref<LibraryWorkflow>()
const revision = computed(() => (props.workflow ?? reviewWorkflow.value)?.revisions.find(item => item.document_id === selected.value?.id))
const reminderReason = ref('请尽快处理该审批')
const issue = computed(() => props.workflow?.issues.find(item => item.document_id === selected.value?.id))
const issues = computed(() => props.workflow?.issues.filter(item => item.document_id === selected.value?.id) ?? [])
const activeStatus = computed<RevisionStatus>(() => {
  if (props.review) return 'review'
  return revision.value?.status ?? (selected.value?.is_current ? 'released' : 'superseded')
})
const processSteps = computed(() => {
  const status = activeStatus.value
  const recipients = issues.value.flatMap(item => item.recipients)
  if (props.receipt) return [
    { label: '已发放', done: true, current: false },
    { label: props.receipt.acknowledged_at ? '已签收' : '待我签收', done: !!props.receipt.acknowledged_at, current: !props.receipt.acknowledged_at },
  ]
  const effective = ['released', 'superseded'].includes(status)
  const receiptDone = recipients.every(item => item.acknowledged_at || item.waived_at)
  const nodes = revision.value?.approval_nodes ?? []
  const direct = props.workflow?.settings?.publish_mode === 'direct' && !nodes.length && !revision.value?.reviewer_id
  const drafting = status === 'draft' || status === 'returned'
  const steps = [{ label: drafting ? (status === 'returned' ? '退回修改' : '草稿') : '已提交', done: !drafting, current: drafting }]
  if (!direct) {
    if (nodes.length) {
      steps.push(...nodes.map(node => ({
        label: node.name + (node.decision_mode === 'all' ? ' · 会签' : ' · 或签'),
        done: node.status === 'completed' && !drafting,
        current: status === 'review' && ['current', 'needs_reassignment'].includes(node.status),
      })))
    } else {
      steps.push({ label: '审批', done: effective || status === 'approved', current: status === 'review' })
    }
  }
  steps.push(
    { label: status === 'approved' && revision.value?.scheduled_release_status === 'queued' ? '待生效' : '发布',
      done: effective, current: status === 'approved' },
    { label: '正式生效', done: effective, current: false },
  )
  if (recipients.length || (!effective && props.workflow?.settings?.require_acknowledgment)) {
    steps.push({ label: '签收', done: !!recipients.length && receiptDone, current: effective && !receiptDone })
  }
  if (effective && props.workflow) steps.push({ label: status === 'superseded' ? '转入历史' : '已办结', done: receiptDone, current: false })
  return steps
})
const currentNode = computed(() => {
  if (props.receipt) return props.receipt.acknowledged_at ? '已签收' : '待我签收'
  if (activeStatus.value === 'draft') {
    if (selected.value?.original_available === false) return '原件保存失败，请重新上传'
    if (selected.value && documentProcessing(selected.value.status)) return '解析中，完成后可提交'
    return props.workflow?.settings?.publish_mode === 'direct' ? '待提交发布' : '待送审'
  }
  if (activeStatus.value === 'review') {
    if (revision.value?.approval_nodes?.some(node => node.status === 'needs_reassignment')) {
      return `${revision.value.current_node_name || '当前节点'} · 待改派审批人`
    }
    const assignees = revision.value?.current_assignees?.map(item => item.display_name).join('、')
    const node = revision.value?.current_node_name
    return node ? node + (assignees ? ' · 待 ' + assignees : '') : revision.value?.reviewer_name ? '待 ' + revision.value.reviewer_name + ' 审批' : '审批中'
  }
  if (activeStatus.value === 'returned') return '已退回，等待修改后重新送审'
  if (activeStatus.value === 'approved' && revision.value?.scheduled_release_status === 'queued') {
    return `待生效 · ${revision.value.scheduled_release_at ? timeLabel(revision.value.scheduled_release_at) : '预约中'}`
  }
  if (activeStatus.value === 'approved' && revision.value?.scheduled_release_status === 'failed') return '预约生效失败，等待重新处理'
  if (activeStatus.value === 'approved') return '待发布'
  if (activeStatus.value === 'released' && issues.value.some(batch => batch.recipients.some(item => !item.acknowledged_at && !item.waived_at))) return '已生效，等待签收'
  if (activeStatus.value === 'released') return '已生效'
  return '历史版本'
})
const nodeSince = computed(() => activeStatus.value === 'review'
  ? revision.value?.approval_nodes?.find(node => node.status === 'current')?.entered_at ?? revision.value?.submitted_at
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
const full = ref(false)
const anchor = ref<{ index: number; run: string }>()
const reading = computed(() => view.value === 'document' && (full.value || showChunks.value) && tab.value === 'original')
const {
  selectedChunk, selectedChunkNumber, mobilePane,
  selectChunk, clearSelectedChunk, resetComparison, syncSource,
} = useChunkComparison('original')

watch(reading, enabled => {
  if (!enabled) resetComparison()
})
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
const diffText = ref<HTMLElement>()
const changeIndex = ref(-1)
const loading = ref(false)
const loadError = ref('')
const historyError = ref('')
const actionError = ref('')
const parseError = ref('')
const parseNotice = ref('')
const actionRecovery = useDocumentRecovery()
const parseRecovery = useDocumentRecovery()
const { pending: actionPending } = actionRecovery
const { pending: parsePending } = parseRecovery
const retrying = ref(false)
const retryStage = computed(() => {
  if (parsePending.value) return '重新解析待确认'
  if (!retrying.value || !selected.value) return ''
  return confirmingWrite(selected.value.id, 'parse') ? '正在核对重新解析结果…' : '正在提交重新解析…'
})
const busy = ref(false)
const retryDiff = ref(0)
const comment = ref('')
const reassignmentTarget = ref('')
const reassignmentReason = ref('')
const releaseAt = ref('')
const resendReason = ref('')
const waiverReason = ref('')
const recipientIds = ref<string[]>([])
const recipientSearch = ref('')
const members = computed(() => props.workflow?.members ?? [])
const reviewers = computed(() => (props.workflow?.reviewers ?? members.value).filter(member =>
  member.user_id !== props.actorId && !revision.value?.ineligible_reviewer_ids?.includes(member.user_id)))
const filteredMembers = computed(() => members.value.filter(item => item.display_name.toLowerCase().includes(recipientSearch.value.trim().toLowerCase())))
const canSubmit = computed(() => (revision.value?.can_submit ?? props.canContribute ?? props.canManage)
  && selected.value?.original_available !== false
  && canSubmitControlRevision(selected.value?.status, activeStatus.value, false))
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
const staleStatus = ref(false)
const chunkSummary = computed(() => {
  const doc = selected.value
  if (!doc) return ''
  if (retryStage.value || doc.status === 'failed' || documentProcessing(doc.status)) {
    return doc.chunk_count ? '上次成功 ' + doc.chunk_count + ' 个分块' : '暂无成功分块'
  }
  return doc.chunk_count + ' 个分块'
})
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
    if (props.review) {
      // 待办详情也使用后端授权的流程快照，避免把多级审核展示成固定单节点。
      reviewWorkflow.value = await getLibraryWorkflow(props.review.kb_id).catch(() => undefined)
      if (!alive) return
    }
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
  actionRecovery.stop()
  parseRecovery.stop()
  const value = (event.target as HTMLSelectElement).value
  selected.value = versions.value.find(item => item.id === value)
  tab.value = 'original'
  comparedAgainst.value = ''
  comparedTarget.value = ''
  showChunks.value = false
  full.value = false
  anchor.value = undefined
  clearSelectedChunk()
  actionError.value = ''
  parseError.value = ''
  parseNotice.value = ''
  recipientIds.value = []
  recipientSearch.value = ''
  releaseAt.value = ''
  resendReason.value = ''
  waiverReason.value = ''
}

function openText(): void {
  tab.value = 'original'
  full.value = true
  showChunks.value = false
  resetComparison()
}

function jumpToChunk(index: number, run?: string): void {
  if (!run) return
  anchor.value = { index, run }
  full.value = false
  showChunks.value = true
  mobilePane.value = 'chunks'
}

function toggleChunks(): void {
  if (full.value && anchor.value) {
    jumpToChunk(anchor.value.index, anchor.value.run)
    return
  }
  tab.value = 'original'
  anchor.value = undefined
  full.value = false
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
  if (line.startsWith('@@')) return 'heading'
  if (line.startsWith('+')) return 'added'
  if (line.startsWith('-')) return 'removed'
  return 'context'
}

const diffRows = computed(() => {
  const rows: { before: string, after: string, change: boolean, heading?: boolean }[] = []
  const lines = content.value?.lines ?? []
  let index = lines[0]?.startsWith('--- ') && lines[1]?.startsWith('+++ ') ? 2 : 0
  while (index < lines.length) {
    const line = lines[index]
    if (kind(line) === 'heading' || kind(line) === 'context') {
      rows.push({ before: line, after: line, change: false, heading: kind(line) === 'heading' })
      index++
      continue
    }
    // 相邻删除、插入属于同一段修改，缺失一侧留空，后文重新对齐。
    const removed: string[] = []
    const added: string[] = []
    while (lines[index]?.startsWith('-')) removed.push(lines[index++])
    while (lines[index]?.startsWith('+')) added.push(lines[index++])
    for (let i = 0; i < Math.max(removed.length, added.length); i++) {
      rows.push({ before: removed[i] ?? '', after: added[i] ?? '', change: true })
    }
  }
  return rows
})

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
  const id = selected.value?.id
  actionRecovery.stop()
  busy.value = true
  actionError.value = ''
  try {
    await action()
    if (alive && selected.value?.id === id) emit('updated', notice)
  } catch (value) {
    if (!alive || selected.value?.id !== id) return
    if (!actionRecovery.track(value, () => emit('updated', notice), message => { actionError.value = message })) {
      actionError.value = value instanceof Error ? value.message : '操作失败，请重试'
    }
  } finally {
    busy.value = false
  }
}

function submit(reviewerId: string): void {
  const doc = selected.value
  if (doc && canSubmit.value) {
    const direct = props.workflow?.settings?.publish_mode === 'direct'
    void perform(
      () => submitControlledVersion(doc.id, reviewerId),
      revision.value?.can_reassign ? '已改派审批人。' : direct ? '已提交待发布。' : '已提交审批。',
    )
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
  void perform(() => decideControlledVersion(
    task.document_id, decision, note, revision.value?.state_version,
  ), message)
}

function reassign(task: ApprovalNodeProgress['tasks'][number]): void {
  const current = revision.value
  if (!current?.state_version || !task.task_id || !reassignmentTarget.value || !reassignmentReason.value.trim()) {
    actionError.value = '请选择新审批人并填写改派原因。'
    return
  }
  void perform(() => reassignControlTask(
    current.document_id, task.task_id!, reassignmentTarget.value, reassignmentReason.value.trim(), current.state_version!,
  ), '审批人已改派，原因和原任务已留档。')
}

function remind(task: ApprovalNodeProgress['tasks'][number]): void {
  const doc = selected.value
  if (!doc || !task.task_id || !reminderReason.value.trim()) {
    actionError.value = '请填写催办内容。'
    return
  }
  void perform(
    () => sendControlReminder(doc.id, task.task_id!, reminderReason.value.trim()),
    `已催办 ${task.display_name}；同一待办两小时内不能重复催办。`,
  )
}

function release(): void {
  const doc = selected.value
  const acknowledgmentRequired = props.workflow?.settings?.require_acknowledgment === true
  if (doc && canPublish.value && activeStatus.value === 'approved'
    && (recipientIds.value.length || !acknowledgmentRequired)) {
    const scheduledAt = releaseAt.value ? new Date(releaseAt.value).toISOString() : null
    const success = scheduledAt
      ? `已预约于 ${timeLabel(scheduledAt)} 生效，系统会在到期后复核并执行。`
      : recipientIds.value.length ? '已发布为现行版，并向所选成员发放。' : '版本已发布为现行版。'
    void perform(() => releaseControlledVersion(doc.id, recipientIds.value, scheduledAt), success)
  }
}

function acknowledge(): void {
  const receipt = props.receipt
  if (receipt && !receipt.acknowledged_at && selected.value?.id === receipt.document_id) {
    void perform(() => acknowledgeControlIssue(receipt.issue_id), '已签收此版本。')
  }
}

function resend(): void {
  const doc = selected.value
  const previouslyIssued = new Set(issues.value.flatMap(batch => batch.recipients.map(person => person.user_id)))
  const freshRecipients = recipientIds.value.filter(id => !previouslyIssued.has(id))
  if (!doc || !canPublish.value || !freshRecipients.length || !resendReason.value.trim()) {
    actionError.value = '请选择未收到此版本的成员，并填写补发原因。'
    return
  }
  void perform(
    () => resendControlledVersion(doc.id, freshRecipients, resendReason.value.trim()),
    '补发批次已建立，原有签收记录保持不变。',
  )
}

function waive(issueId: string, userId: string): void {
  if (!waiverReason.value.trim()) {
    actionError.value = '请填写免签原因。'
    return
  }
  void perform(
    () => waiveControlReceipt(issueId, userId, waiverReason.value.trim()),
    '已记录免签原因，此记录不会计入实际签收。',
  )
}

function updateDocument(document: KnowledgeDocument): void {
  // 刷新同一版本的解析状态时保留正在填写的表单。
  if (selected.value?.id === document.id) selected.value = {
    ...document, uploaded_by_name: document.uploaded_by_name ?? selected.value.uploaded_by_name,
  }
  versions.value = versions.value.map(item => item.id === document.id
    ? { ...document, uploaded_by_name: document.uploaded_by_name ?? item.uploaded_by_name } : item)
}

async function retryParse(basicOnce = false): Promise<void> {
  const doc = selected.value
  if (!doc || !canRetryParse.value || busy.value) return
  busy.value = true
  retrying.value = true
  parseRecovery.stop()
  parseError.value = ''
  parseNotice.value = ''
  const accepted = (updated: KnowledgeDocument) => {
    if (!alive || selected.value?.id !== doc.id) return
    updateDocument(updated)
    parseNotice.value = basicOnce ? '已提交单次基础解析，库配置保持不变。' : '已按知识库最新配置提交重新解析。'
    emit('parseRetried')
  }
  try {
    accepted(basicOnce ? await parseKnowledgeDocument(doc.id, undefined, true) : await parseKnowledgeDocument(doc.id))
  } catch (value) {
    if (!alive || selected.value?.id !== doc.id) return
    if (!parseRecovery.track(value, data => accepted(parseDocument(data)), message => { parseError.value = message })) {
      parseError.value = value instanceof Error ? value.message : '重新解析失败，请重试。'
    }
  } finally {
    retrying.value = false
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

watch([
  () => selected.value?.id, () => selected.value?.status, () => selected.value?.preview_status, () => !!retryStage.value,
], ([selectedId, status, preview, awaitingReceipt], _previous, onCleanup) => {
  staleStatus.value = false
  // 提交期间暂停旧版本的预览轮询，防止迟到的旧进度覆盖刚核对过的入队结果。
  if (awaitingReceipt || !selectedId || !status || (!documentProcessing(status) && preview !== 'pending')) return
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
    staleStatus.value = !updated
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
    :class="{ 'control-dialog--reader': reading, 'control-dialog--workflow': view === 'workflow' }"
    :title="view === 'workflow' ? receipt ? '收文签收' : '审批流程' : reading ? (full ? '解析全文 · ' : '原文与分块 · ') + selected?.name : '文件阅读'"
    :busy="busy"
    wide
    @close="emit('close')"
  >
    <template #actions>
      <WorkbenchTheme v-if="view === 'workflow'" />
      <button
        v-if="selected"
        type="button"
        class="document-control__leave-reader"
        :disabled="busy"
        @click="view = view === 'document' ? 'workflow' : 'document'"
      >
        {{ view === 'document' ? '审批流程' : '查看文档' }}
      </button>
      <template v-if="reading">
        <button
          type="button"
          class="document-control__leave-reader"
          @click="full = false; showChunks = false; anchor = undefined"
        >
          文件原文
        </button>
        <button
          v-if="showChunks"
          type="button"
          class="document-control__leave-reader"
          @click="openText"
        >
          解析全文
        </button>
      </template>
      <button
        v-if="reading"
        type="button"
        class="document-control__leave-reader"
        @click="toggleChunks"
      >
        {{ full ? '查看分块明细' : '收起分块明细' }}
      </button>
    </template>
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
      <div
        v-show="!reading"
        class="document-control__version-head"
      >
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
        <div
          v-if="view === 'workflow'"
          class="document-control__actions"
        >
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
        v-if="view === 'workflow'"
        class="document-control__flow"
        aria-label="文件发布流程"
      >
        <div class="document-control__flow-current">
          <span v-if="current">现行 V{{ current.version_number ?? 1 }} · {{ current.searchable ? '可检索' : '检索未就绪' }}</span>
          <span v-if="revision?.approval_round">第 {{ revision.approval_round }} 轮</span>
          <span v-if="nodeSince && !['released', 'superseded'].includes(activeStatus)">{{ elapsedSince(nodeSince) }}</span>
        </div>
        <ol>
          <li
            v-for="(step, index) in processSteps"
            :key="step.label"
            :data-state="step.current ? 'current' : step.done ? 'done' : 'pending'"
          >
            <span>{{ step.done ? '✓' : index + 1 }}</span>
            {{ step.label }}
          </li>
        </ol>
        <details v-if="revision?.approval_nodes?.length">
          <summary>流程记录 · {{ revision.approval_nodes.length }} 个审批节点</summary>
          <div class="document-control__flow-details">
            <article
              v-for="node in revision.approval_nodes"
              :key="node.index"
              :data-state="node.status"
            >
              <strong>节点 {{ node.index + 1 }} · {{ node.name }}</strong>
              <span>{{ node.status === 'completed' ? '已完成' : node.status === 'current' ? '当前处理' : node.status === 'returned' ? '已退回' : node.status === 'needs_reassignment' ? '待改派' : '尚未开始' }}</span>
              <small v-if="node.entered_at">进入 {{ timeLabel(node.entered_at) }}<template v-if="node.due_at"> · 截止 {{ timeLabel(node.due_at) }}</template></small>
              <small v-else>等待前序节点通过</small>
              <ul>
                <li
                  v-for="task in node.tasks"
                  :key="task.user_id"
                >
                  {{ task.display_name }} · {{ task.status === 'approved' ? '已同意' : task.status === 'returned' ? '已退回' : task.status === 'closed' ? '无需处理' : '待处理' }}
                  <small v-if="task.comment">{{ task.comment }}</small>
                  <button
                    v-if="canManage && node.status === 'current' && task.status === 'pending' && task.task_id"
                    type="button"
                    :disabled="busy || !reminderReason.trim()"
                    @click="remind(task)"
                  >
                    催办
                  </button>
                </li>
              </ul>
              <label
                v-if="canManage && node.status === 'current'"
                class="document-control__reminder-reason"
              >
                催办内容
                <input
                  v-model.trim="reminderReason"
                  maxlength="500"
                  :disabled="busy"
                />
              </label>
              <div
                v-if="canManage && node.status === 'needs_reassignment'"
                class="document-control__reassignment"
              >
                <label>
                  新审批人
                  <select
                    v-model="reassignmentTarget"
                    :disabled="busy"
                  >
                    <option value="">选择有效审批成员</option>
                    <option
                      v-for="member in reviewers"
                      :key="member.user_id"
                      :value="member.user_id"
                    >
                      {{ member.display_name }}
                    </option>
                  </select>
                </label>
                <label>
                  改派原因
                  <input
                    v-model.trim="reassignmentReason"
                    maxlength="1000"
                    :disabled="busy"
                    placeholder="例如：原审批人已调离该部门"
                  />
                </label>
                <button
                  v-for="task in node.tasks.filter(item => item.status === 'pending' && item.task_id && !item.eligible)"
                  :key="task.task_id ?? task.user_id"
                  type="button"
                  class="document-control__primary"
                  :disabled="busy || !reassignmentTarget || !reassignmentReason.trim()"
                  @click="reassign(task)"
                >
                  改派 {{ task.display_name }}
                </button>
              </div>
            </article>
          </div>
        </details>
        <details
          v-if="issues.length"
          class="document-control__receipt-batches"
          aria-label="发布和签收批次"
        >
          <summary>发布与签收批次 · {{ issues.length }} 批</summary>
          <article
            v-for="batch in issues"
            :key="batch.id"
          >
            <strong>第 {{ batch.batch_number }} 批 · {{ batch.batch_reason || '首次发布' }}</strong>
            <small>{{ batch.released_at ? timeLabel(batch.released_at) : '时间不可用' }}</small>
            <ul>
              <li
                v-for="person in batch.recipients"
                :key="person.user_id"
              >
                {{ person.display_name }} · {{ person.acknowledged_at ? '已签收' : person.waived_at ? '已免签' : '待签收' }}
                <small v-if="person.waiver_reason">
                  免签原因：{{ person.waiver_reason }}<template v-if="person.waived_by_name"> · 操作人：{{ person.waived_by_name }}</template>
                </small>
                <button
                  v-if="canPublish && !person.acknowledged_at && !person.waived_at"
                  type="button"
                  :disabled="busy || !waiverReason.trim()"
                  @click="waive(batch.id, person.user_id)"
                >
                  记录免签
                </button>
              </li>
            </ul>
          </article>
          <template v-if="canPublish && selected?.is_current">
            <label class="document-control__scheduled-release">
              补发原因
              <input
                v-model.trim="resendReason"
                maxlength="1000"
                :disabled="busy"
                placeholder="例如：新员工入职或原收件名单遗漏"
              />
            </label>
            <div class="document-control__member-grid">
              <label
                v-for="member in members.filter(person => !issues.some(batch => batch.recipients.some(entry => entry.user_id === person.user_id)))"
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
            </div>
            <button
              type="button"
              class="document-control__primary"
              :disabled="busy || !recipientIds.length || !resendReason.trim()"
              @click="resend"
            >
              创建补发批次
            </button>
          </template>
          <label
            v-if="canPublish && issues.some(batch => batch.recipients.some(person => !person.acknowledged_at && !person.waived_at))"
            class="document-control__scheduled-release"
          >
            免签原因
            <input
              v-model.trim="waiverReason"
              maxlength="1000"
              :disabled="busy"
              placeholder="填写审批或业务原因"
            />
          </label>
        </details>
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
        v-if="view === 'workflow' && revision?.comment"
        class="document-control__comment"
      >
        {{ activeStatus === 'returned' ? '退回理由' : '审批意见' }} · {{ revision.comment }}
      </p>
      <p
        v-if="view === 'workflow' && selected.change_summary"
        class="document-control__comment"
      >
        变更说明 · {{ selected.change_summary }}
      </p>
      <details
        v-if="view === 'document' && canManage"
        v-show="!reading"
        :open="selected.status === 'failed'"
        class="document-control__parsing"
        aria-label="解析诊断"
      >
        <summary>知识解析 · {{ retryStage || parseStage(selected) }} · {{ chunkSummary }}</summary>
        <header class="document-control__parsing-head">
          <div>
            <h3>解析诊断</h3>
            <div
              class="document-control__meta"
              role="status"
            >
              <strong
                class="document-control__parse-stage"
                :data-status="retryStage ? 'uploaded' : selected.status"
              >{{ retryStage || parseStage(selected) }}</strong>
              <span v-if="!retryStage">{{ progressLabel(selected.progress) }}</span>
            </div>
          </div>
          <div class="document-control__actions">
            <button
              v-if="canRetryParse"
              type="button"
              :disabled="busy"
              title="使用知识库最新解析策略和模型配置"
              @click="retryParse()"
            >
              重新解析
            </button>
            <button
              v-if="canRetryParse && selected.status === 'failed'"
              type="button"
              :disabled="busy"
              title="仅这份文件使用本地 OCR，不更改库配置"
              @click="retryParse(true)"
            >
              仅本次使用基础解析
            </button>
          </div>
        </header>
        <progress
          v-if="!retryStage"
          max="1"
          :value="selected.progress"
          aria-label="解析进度"
        />
        <div class="document-control__meta">
          <span>{{ chunkSummary }}</span>
          <span
            v-if="staleStatus"
            role="status"
          >暂时无法刷新，显示上次状态，正在自动重试。</span>
          <span v-if="selected.searchable !== undefined">{{ selected.searchable ? '当前可检索' : '当前不可检索' }}</span>
          <span v-if="selected.preview_status">预览{{ previewLabels[selected.preview_status] }}</span>
        </div>
        <div
          v-if="!retryStage && (selected.status === 'failed' || selected.error_code || selected.error_message)"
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
          v-if="parseNotice || parsePending"
          class="document-control__muted"
          role="status"
        >
          {{ parsePending || parseNotice }}
        </p>
        <p
          v-if="parseError"
          class="document-control__error"
          role="alert"
        >
          {{ parseError }}
        </p>
      </details>
      <div
        class="document-control__workspace"
        :data-reading="reading"
        :class="{ 'document-control__workspace--workflow': view === 'workflow' }"
      >
        <ControlTimeline
          v-if="view === 'workflow' && !receipt && (canManage || canPublish || review || revision)"
          :kb-id="selected.kb_id"
          :document-id="selected.id"
        />
        <div
          v-if="view === 'document'"
          class="document-control__reading"
        >
          <div
            v-show="!reading"
            class="document-control__toolbar document-control__toolbar--version"
          >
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
                :disabled="!selected.chunk_count"
                :title="selected.chunk_count ? '阅读上次成功的解析结果' : '解析成功后可查看'"
                @click="openText"
              >
                解析全文
              </button>
              <button
                v-if="!receipt"
                type="button"
                :aria-expanded="showChunks"
                :aria-controls="showChunks ? chunksPanelId : undefined"
                @click="toggleChunks"
              >
                查看分块明细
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
          <ParsedText
            v-if="full && tab === 'original'"
            :key="selected.id"
            :doc="selected"
            :name="selected.name"
            :start="anchor?.index"
            :expected-run="anchor?.run"
            @locate="(index, run) => { if (run) anchor = { index, run } }"
            @jump="jumpToChunk"
          />
          <div
            v-else-if="tab === 'original'"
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
              :selected-number="selectedChunkNumber"
              :comparing="reading"
              interactive-pdf
              embedded
              @source-page="syncSource"
            />
            <ControlChunks
              v-if="showChunks"
              :id="chunksPanelId"
              :key="selected.id"
              :document-id="selected.id"
              :version-number="selected.version_number ?? 1"
              :anchor="anchor"
              :selected-number="selectedChunkNumber"
              @anchor="(index, run) => anchor = { index, run }"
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
              <div
                v-if="content.lines.length"
                ref="diffText"
                class="document-control__parallel"
                aria-label="并排正文差异"
              >
                <strong>修改前 · V{{ baselineVersion?.version_number ?? '—' }}</strong>
                <strong>修改后 · V{{ comparisonTarget?.version_number ?? '—' }}</strong>
                <template
                  v-for="(row, index) in diffRows"
                  :key="index"
                >
                  <small
                    v-if="row.heading"
                    data-change="start"
                    tabindex="-1"
                  >{{ row.before }}</small>
                  <template v-else>
                    <span :data-kind="row.change && row.before ? 'removed' : 'context'">{{ row.before }}</span>
                    <span :data-kind="row.change && row.after ? 'added' : 'context'">{{ row.after }}</span>
                  </template>
                </template>
              </div>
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
        </div>
        <div
          v-if="view === 'workflow'"
          class="document-control__decision"
        >
          <p class="document-control__muted">
            当前节点
          </p>
          <strong>{{ currentNode }}</strong>
          <h3 v-if="canReview || canSubmit || receipt || (canPublish && activeStatus === 'approved')">
            {{ receipt ? '收文确认' : canReview ? '处理审批' : canSubmit ? '提交版本' : '发布与发放' }}
          </h3>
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
            :confirming="confirmingWrite(selected.id, 'submit')"
            :reassign="revision?.can_reassign"
            :configured="!!workflow?.settings"
            :publish-mode="workflow?.settings?.publish_mode"
            @submit="submit"
          />
          <form
            v-else-if="canPublish && activeStatus === 'approved'"
            class="document-control__form document-control__form--workflow"
            @submit.prevent="release"
          >
            <fieldset class="document-control__members">
              <legend>签收对象</legend>
              <p class="document-control__muted">
                发布后会收到此版本并可签收；名单不授予文件阅读权限。
              </p>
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
            <label
              v-if="workflow?.settings?.allow_scheduled_release !== false"
              class="document-control__scheduled-release"
            >
              预约生效时间（留空表示立即生效）
              <input
                v-model="releaseAt"
                type="datetime-local"
                :disabled="busy"
              />
              <small v-if="revision?.scheduled_release_status === 'failed'">
                上次预约失败（{{ revision.scheduled_release_error || '执行条件发生变化' }}）。请检查现行基线和权限后重新安排。
              </small>
            </label>
            <div class="document-control__actions">
              <span class="document-control__muted">已选 {{ recipientIds.length }} 人，{{ releaseAt ? '按预约时间生效' : '立即生效' }}。签收{{ workflow?.settings?.require_acknowledgment ? '必需' : '按需' }}。</span>
              <button
                type="submit"
                class="document-control__primary"
                :disabled="busy || (!recipientIds.length && workflow?.settings?.require_acknowledgment === true)"
              >
                {{ confirmingWrite(selected.id, 'release') ? '正在核对…' : busy ? '处理中…' : releaseAt ? '预约发布' : recipientIds.length ? '发布并发放' : '直接发布' }}
              </button>
            </div>
          </form>
          <p
            v-if="actionPending"
            class="document-control__muted"
            role="status"
          >
            {{ actionPending }}
          </p>
          <p
            v-if="actionError"
            class="document-control__error"
            role="alert"
          >
            {{ actionError }}
          </p>
        </div>
      </div>
    </template>
  </ControlDialog>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
@use '../../styles/chunk-comparison';

.document-control__leave-reader {
  flex: none; border: 1px solid $line; color: $green; background: $surface;
  border-radius: $control-radius; padding: 7px 12px; cursor: pointer;
}
.document-control__source-review {
  min-width: 0;
  margin-top: 12px;

  &--split {
    @include chunk-comparison.panes;
    margin-top: 0;
    min-height: 320px;
  }
  &-switch { @include chunk-comparison.switcher; }
}

.document-control__workspace[data-reading='true'] {
  &, .document-control__reading { display: flex; flex-direction: column; flex: 1; min-height: 0; }
  .document-control__toolbar--version { margin: 0 0 8px; }
}

.document-control__workspace {
  min-width: 0;
  &--workflow {
    display: grid;
    gap: 24px;
    align-items: start;
    @media (min-width: 801px) {
      &:has(.timeline) { grid-template-columns: minmax(0, 1fr) minmax(300px, 35%); }
    }
    .document-control__decision {
      min-width: 0;
      overflow-wrap: anywhere;
      border: 1px solid $line;
      padding: 16px;
      border-radius: 16px;
      background: $surface;
      > strong { display: block; margin: 6px 0; font-size: 18px; }
      .document-control__form--workflow { background: transparent; border: 0; padding: 0; }
      textarea { background: $paper; border-radius: 12px; min-height: 90px; }
      .document-control__actions button { border-radius: 22px; flex: 1; justify-content: center; }
    }
  }
}
.document-control__reading { min-width: 0; }
.document-control__parallel {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  max-height: 50dvh;
  overflow: auto;
  border: 1px solid $line;
  margin-top: 12px;
  line-height: 1.7;
  > * { padding: 6px 10px; white-space: pre-wrap; overflow-wrap: anywhere; border-inline-end: 1px solid $line; }
  strong { position: sticky; top: 0; background: $paper; }
  small { grid-column: 1 / -1; color: $muted; }
  [data-kind='removed'] { color: #963b2b; background: #ffefeb; }
  [data-kind='added'] { color: #155d41; background: #e6f6e9; }
}
.control-dialog.control-dialog--workflow {
  width: min(1080px, 96vw);
  background: $paper;
  border-radius: 18px;
  :deep(.control-dialog__header) { background: $paper; gap: 8px; }
  :deep(.workspace__theme) { background: transparent; border: 0; color: $muted; display: inline-flex; align-items: center; gap: 6px; }
  @media (max-width: 540px) {
    :deep(.workspace__theme) { font-size: 0; gap: 0; padding: 5px; }
  }
}
.document-control__flow {
  margin: 12px 0 16px;
  padding: 12px 14px;
  border: 1px solid $line;
  border-radius: 10px;
  background: $surface;

  &-current { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px; color: $ink; }
  &-current span, p { color: $muted; font-size: 12px; }
  summary { cursor: pointer; margin-top: 14px; color: $green; }
  ol { display: flex; gap: 6px; padding: 6px 0; margin: 12px 0 0; overflow-x: auto; list-style: none; }
  li { flex: 1 0 100px; display: grid; justify-items: center; gap: 6px; color: $muted; text-align: center; font-size: 13px; }
  li span { display: grid; place-items: center; width: 28px; height: 28px; border-radius: 50%; background: $paper; }
  @media (min-width: 801px) {
    ol > li { display: flex; align-items: center; flex: 1 0 auto; }
    ol > li:last-child { flex: 0 0 auto; }
    ol > li:not(:last-child)::after { content: ''; flex: 1; min-width: 16px; margin-inline: 8px; height: 1px; background: $line; }
  }
  li[data-state='done'] { color: $green; }
  li[data-state='done'] span { background: $selection; }
  li[data-state='current'] { color: $green; font-weight: 700; }
  li[data-state='current'] span { background: $green; color: $on-green; box-shadow: 0 0 0 4px $selection; }
  p { margin: 10px 0 0; }
}

.document-control__flow-details {
  display: grid;
  gap: 8px;
  margin-top: 12px;

  article { display: grid; grid-template-columns: 1fr auto; gap: 5px 12px; padding: 9px 10px; border: 1px solid $line; border-radius: 7px; }
  article[data-state='current'] { border-color: $green; background: $selection; }
  strong { color: $ink; font-size: 12px; }
  span, small { color: $muted; font-size: 11px; }
  article > small, ul { grid-column: 1 / -1; }
  ul { display: flex; flex-wrap: wrap; gap: 5px 14px; padding: 0; margin: 0; list-style: none; }
  li { display: grid; gap: 2px; color: $ink; font-size: 11px; }
}

</style>
