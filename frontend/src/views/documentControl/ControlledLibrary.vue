<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { ApiError } from '../../api/client'
import { confirmingWrite, UnconfirmedWrite } from '../../api/documentWrites'
import { useDocumentRecovery } from '../knowledge/useDocumentRecovery'
import { canSubmitControlRevision, getLibraryWorkflow, listControlActivity, releaseControlledVersion, revisionLabels, saveLibraryControlSettings, submitControlledVersion, type ControlActivity, type DocumentControlSettings, type LibraryWorkflow, type RevisionStatus } from '../../api/documentControl'
import { createKnowledgeFolder, deleteKnowledgeFolder, getKnowledgeBase, getKnowledgeVisualProfileChoices, getKnowledgeDocument, listAllKnowledgeBases, listKnowledgeDocuments, listKnowledgeFolders, moveKnowledgeDocument, moveKnowledgeDocuments, renameKnowledgeFolder, reparseAllDocuments, saveNativeParseSettings, type KnowledgeBase, type KnowledgeDocument, type KnowledgeFolder, type KnowledgeVisualProfileChoice } from '../../api/knowledge'
import { createKnowledgeDraft, listKnowledgeDrafts, uploadKnowledgeDraft, type KnowledgeDraft } from '../../api/knowledgeEditing'
import type { LibraryCapability } from '../../api/knowledgePermissions'
import { useAuthStore } from '../../stores/auth'
import { statusLabel, timeLabel } from '../knowledge/knowledgeUi'
import DocumentReadersDialog from '../knowledge/DocumentReadersDialog.vue'
import { documentProcessing, parseStage } from './controlParsing'
import ControlInboxView from './ControlInboxView.vue'
import ControlDialog from './ControlDialog.vue'
import StrategyPreview from './StrategyPreview.vue'
import { previewDocument, type ChunkOptions, type KnowledgeChunkItem, type NativeParseSettings } from '../../api/knowledge'
import ControlDraftEditor from './ControlDraftEditor.vue'
import ControlLibraryAccess from './ControlLibraryAccess.vue'
import ControlRetrievalTest from './ControlRetrievalTest.vue'
import ControlReviewForm from './ControlReviewForm.vue'
import ControlUpload from './ControlUpload.vue'
import ControlWorkflowSettings from './ControlWorkflowSettings.vue'
import ControlVersion from './ControlVersion.vue'
import KnowledgeVectorRebuildPanel from '../knowledge/KnowledgeVectorRebuildPanel.vue'

const props = defineProps<{ kbId: string, editingFailed?: boolean }>()
const auth = useAuthStore()
const kb = ref<KnowledgeBase>()
const documents = ref<KnowledgeDocument[]>([])
const libraries = ref<KnowledgeBase[]>([])
const folders = ref<KnowledgeFolder[]>([])
const selectedFolder = ref<string | null>(null)
const folderName = ref('')
const folderAction = ref<'create' | 'rename' | null>(null)
const folderBusy = ref(false)
const folderError = ref('')
const working = ref<KnowledgeDocument[]>([])
const workflow = ref<LibraryWorkflow>()
const query = ref('')
const controlFilter = ref<'all' | 'review' | 'approved' | 'published' | 'draft'>('all')
const workflowTab = ref<'current' | 'working' | 'issues' | 'retrieval' | 'inbox'>('current')
const inFileWorkspace = computed(() => ['current', 'working', 'issues'].includes(workflowTab.value))
const events = ref<ControlActivity[]>([])
const eventsOffset = ref(0)
const eventsBusy = ref(false)
const eventsError = ref('')
const selectedFiles = ref<string[]>([])
watch(selectedFolder, () => { selectedFiles.value = [] })
const batchTarget = ref('')
const batchBusy = ref(false)
const batchError = ref('')
const parseCharacters = ref(512)
const structured = ref(true)
const parentSize = ref(1500)
const sampleDocument = ref<File>()
const previewChunks = ref<KnowledgeChunkItem[]>([])
const parseFormId = useId()
function defaults(): ChunkOptions {
  return { boundary: 'section', image_sentences: 0, table_sentences: 0, keywords: false, questions: false }
}
const options = ref<ChunkOptions>(defaults())
const trying = ref(false)
const previewErrorText = ref('')
const parseOverlap = ref(64)
const visualParseEnabled = ref(true)
const sampleImage = ref<File>()
const previewBusy = ref(false)
const previewResult = ref('')
const previewError = ref('')
const invalidImages = computed(() => visualParseEnabled.value && policy.value.mode !== 'basic'
  && (!imageRoles.some(selectedImage) || imageRoles.some(r => policy.value[r] && !selectedImage(r))))
async function tryImage(role: 'ocr' | 'vision') {
  const target = selectedImage(role)
  if (!target || previewBusy.value || !sampleImage.value) return
  previewBusy.value = true
  previewResult.value = previewError.value = ''
  try {
    const { previewImage } = await import('../../api/knowledge')
    const result = await previewImage(props.kbId, sampleImage.value, role, { ...policy.value, [role]:target.id })
    previewResult.value = [target.name, result.text || '未识别到文字', result.description && '图表描述 · ' + result.description].filter(Boolean).join('\n')
  } catch (error) {
    previewError.value = error instanceof Error ? error.message : '解析预览失败'
  } finally { previewBusy.value = false }
}
const imageRoles = ['vision', 'ocr'] as const
const capabilities = ref<import('../../api/modelDiscovery').Capabilities>({ options: [], defaults: {} })
function basicPolicy(): import('../../api/knowledge').ImagePolicy {
  return { mode: 'basic', ocr:null, vision:null, multimodal:null, charts:true, tables:true, clean:true, review:true }
}
const policy = ref(basicPolicy())
function eligible(role: string) {
  return capabilities.value.options.filter(o => o.roles.includes(role))
}
function selectedImage(role: typeof imageRoles[number]) {
  return eligible(role).find(o => o.id === (policy.value[role] || defaultImage(role)))
}
function defaultImage(role: typeof imageRoles[number]) {
  const defaults = capabilities.value.defaults
  const vision = defaults.multimodal || defaults.vision
  return role === 'vision' ? vision : defaults.ocr || policy.value.vision || vision
}
const visualProfileId = ref('')
const visualProfiles = ref<KnowledgeVisualProfileChoice[]>([])
const visualActiveProfileId = ref<string | null>(null)
const visualProfilesError = ref('')
const controlSettingsBusy = ref(false)
const controlSettingsError = ref('')
const parseSettingsLibraryId = ref('')
const parseBusy = ref(false)
const reparseBusy = ref(false)
const parseError = ref('')
const loading = ref(false)
const error = ref('')
const notice = ref('')
const selection = ref<{ id: string; page?: number; view?: 'document' | 'workflow' }>()
const upload = ref<{ parent?: KnowledgeDocument }>()
const readersDocument = ref<KnowledgeDocument>()
const reviewDocumentId = ref<string>()
const reviewBusy = ref(false)
const reviewError = ref('')
const publishingId = ref('')
const publishRecovery = useDocumentRecovery()
const reviewRecovery = useDocumentRecovery()
const { pending: publishPending } = publishRecovery
const { pending: reviewPending } = reviewRecovery

const drafts = ref<KnowledgeDraft[]>([])
const draftError = ref('')
const editorAvailable = ref(false)
const draftEditor = ref<KnowledgeDraft>()
const draftForm = ref(false)
const draftName = ref('')
const draftFormat = ref<'docx' | 'xlsx'>('docx')
const draftFile = ref<File>()
const draftBusy = ref(false)
const listRevisionLabels = {
  ...revisionLabels, review: '待审核', approved: '已批准', released: '已发布',
  'ready-for-review': '待送审', 'needs-reassignment': '待改派',
}
const revisions = computed(() => new Map(workflow.value?.revisions.map(item => [item.document_id, item])))
const allDocuments = computed(() => new Map([...documents.value, ...working.value].map(item => [item.id, item])))
const publishedVersionByRoot = computed(() => new Map(documents.value.map(item => [item.version_root_id ?? item.id, item.version_number ?? 1])))
const pendingDocuments = computed(() => working.value.filter(item => {
  const status = revisions.value.get(item.id)?.status
  const published = publishedVersionByRoot.value.get(item.version_root_id ?? item.id)
  return status && status !== 'released' && status !== 'superseded'
    && (!published || (item.version_number ?? 1) > published)
}))
const scopedFolderIds = computed(() => {
  if (!selectedFolder.value) return null
  const ids = new Set([selectedFolder.value])
  // 目录筛选包含所有子目录，与左侧树和原型中的“包含下级目录”一致。
  let changed = true
  while (changed) {
    changed = false
    for (const folder of folders.value) {
      if (folder.parent_id && ids.has(folder.parent_id) && !ids.has(folder.id)) {
        ids.add(folder.id)
        changed = true
      }
    }
  }
  return ids
})
const scopedDocuments = computed(() => {
  const rows = workflowTab.value === 'working' ? pendingDocuments.value
    : [...documents.value, ...(canSeeWorking.value ? pendingDocuments.value : [])]
  return rows.filter(item => !scopedFolderIds.value || (item.folder_id && scopedFolderIds.value.has(item.folder_id)))
})
function controlCategory(file: KnowledgeDocument): 'review' | 'approved' | 'published' | 'draft' {
  const status = listRevisionStatus(file)
  if (status === 'released') return 'published'
  if (status === 'approved') return 'approved'
  if (status === 'review') return 'review'
  return 'draft'
}
function rootOf(file: KnowledgeDocument): string {
  return file.version_root_id ?? file.id
}
const currentFiles = computed(() => new Map(documents.value.map(file => [rootOf(file), file])))
const rowsByRoot = computed(() => {
  const groups = new Map<string, KnowledgeDocument[]>()
  const search = query.value.trim().toLowerCase()
  for (const file of scopedDocuments.value) {
    if (controlFilter.value !== 'all' && controlCategory(file) !== controlFilter.value) continue
    if (!file.name.toLowerCase().includes(search)) continue
    const key = rootOf(file)
    const rows = groups.get(key) ?? []
    rows.push(file)
    groups.set(key, rows)
  }
  for (const rows of groups.values()) rows.sort((a, b) => (b.version_number ?? 1) - (a.version_number ?? 1))
  return groups
})
const filtered = computed(() => Array.from(rowsByRoot.value.values(), rows => rows[0]!))
function countRoots(category?: ReturnType<typeof controlCategory>): number {
  return new Set(scopedDocuments.value.filter(file => !category || controlCategory(file) === category).map(rootOf)).size
}
const controlCounts = computed(() => ({
  all: countRoots(), review: countRoots('review'), approved: countRoots('approved'),
  published: countRoots('published'), draft: countRoots('draft'),
}))
const folderFileCount = computed(() => controlCounts.value.all)
function handlerFor(file: KnowledgeDocument): string {
  const revision = revisions.value.get(file.id)
  if (revision?.status === 'review') return revision.current_assignees?.map(item => item.display_name).join('、')
    || revision.reviewer_name || '待分配'
  if (revision?.status === 'approved') return ['queued', 'processing'].includes(revision.scheduled_release_status ?? '') ? '系统预约' : '发布人'
  if (file.is_current) {
    const pending = workflow.value?.issues.filter(issue => issue.document_id === file.id)
      .flatMap(issue => issue.recipients.filter(item => !item.acknowledged_at && !item.waived_at)) ?? []
    return pending.length ? pending.length + ' 人待签收' : '—'
  }
  return file.uploaded_by_name || '编制人'
}
const directMode = computed(() => workflow.value?.settings?.publish_mode === 'direct')

function directVersion(file: KnowledgeDocument): boolean {
  const revision = revisions.value.get(file.id)
  // 已进入审批的版本保留原流程，即使库后来切换成了直接发布。
  return directMode.value && !revision?.reviewer_id && !revision?.approval_nodes?.length
}

const publishLabels = { blocked: '发布', review: '查看并发布', recipients: '选择签收人', direct: '直接发布', none: '' } as const
function publishAction(file: KnowledgeDocument): keyof typeof publishLabels {
  const revision = revisions.value.get(file.id)
  if (!revision || ['queued', 'processing'].includes(revision.scheduled_release_status ?? '')) return 'none'
  if (revision.status !== 'approved' && !(canPublish.value && directVersion(file) && canSubmitReview(file))) return 'none'
  if (!canPublish.value) return 'blocked'
  if (!directVersion(file) || revision.scheduled_release_status === 'failed') return 'review'
  if (workflow.value?.settings?.require_acknowledgment) return revision.status === 'approved' ? 'recipients' : 'none'
  return 'direct'
}

async function publishFromList(file: KnowledgeDocument): Promise<void> {
  const action = publishAction(file)
  if (action === 'none' || !canPublish.value || reviewBusy.value || loading.value) return
  if (action !== 'direct') return openWorkflow(file.id)
  publishRecovery.stop()
  publishingId.value = file.id
  reviewBusy.value = true
  notice.value = ''
  error.value = ''
  const current = () => alive && props.kbId === file.kb_id
  let submitted = false
  try {
    if (controlCategory(file) !== 'approved') {
      await submitControlledVersion(file.id, '')
      if (!current()) return
      submitted = true
    }
    await releaseControlledVersion(file.id, [])
    if (!current()) return
    notice.value = file.name + ' 已发布为现行版。'
    await load()
  } catch (value) {
    if (!current()) return
    if (value instanceof UnconfirmedWrite) {
      // 迟到的提交流程回执只刷新列表，避免用户离开操作后继续发放文件。
      publishRecovery.track(value, () => {
        if (!current()) return
        notice.value = file.name + (value.operation === 'submit' ? ' 已确认提交，请继续发布。' : ' 已确认发布。')
        void load()
      }, message => { error.value = message })
      return
    }
    // 提交与生效是两次独立事务，刷新后可以从待发布状态继续。
    await load()
    error.value = (submitted ? '已提交，发布未确认。' : '') + (value instanceof Error ? value.message : '请核对文件状态后重试。')
  } finally {
    publishingId.value = ''
    reviewBusy.value = false
  }
}

function progressFor(file: KnowledgeDocument): string {
  const revision = revisions.value.get(file.id)
  if (revision?.status === 'approved' && ['queued', 'processing'].includes(revision.scheduled_release_status ?? '')) return '待生效'
  if (revision?.status === 'approved' && revision.scheduled_release_status === 'failed') return '预约失败'
  if (revision?.status === 'approved' && directVersion(file)) return '待发布'
  if (revision?.status === 'review' && revision.current_node_name) return revision.current_node_name
  if (listRevisionStatus(file) === 'ready-for-review' && workflow.value?.settings?.publish_mode === 'direct') return '待提交'
  return listRevisionLabels[listRevisionStatus(file)]
}
// 归档和授权作用于整条版本链，优先使用现行版的标识。
function fileRecord(file: KnowledgeDocument): KnowledgeDocument {
  return currentFiles.value.get(rootOf(file)) ?? file
}
const batchDocumentIds = computed(() => filtered.value.filter(item => selectedFiles.value.includes(item.id)).map(item => fileRecord(item).id))
const selectedFolderName = computed(() => folders.value.find(item => item.id === selectedFolder.value)?.name ?? '全部文件')
const folderTrail = computed(() => {
  const result: KnowledgeFolder[] = []
  let current = folders.value.find(item => item.id === selectedFolder.value)
  while (current) {
    result.unshift(current)
    current = folders.value.find(item => item.id === current?.parent_id)
  }
  return result
})
const visibleFolders = computed(() => {
  const result: { folder: KnowledgeFolder; depth: number }[] = []
  const visit = (parentId: string | null, depth: number): void => {
    folders.value.filter(item => item.parent_id === parentId).forEach(folder => {
      result.push({ folder, depth })
      visit(folder.id, depth + 1)
    })
  }
  visit(null, 0)
  return result
})
const childFolders = computed(() => folders.value.filter(item => item.parent_id === selectedFolder.value))
const visibleDrafts = computed(() => drafts.value.filter(item => (!scopedFolderIds.value || (item.folder_id && scopedFolderIds.value.has(item.folder_id)))
  && item.name.toLowerCase().includes(query.value.trim().toLowerCase())))
const failedDocuments = computed(() => [...documents.value, ...working.value].filter(item => item.status === 'failed'))
const processingFiles = computed(() => [...new Map([...documents.value, ...working.value]
  .filter(item => documentProcessing(item.status)).map(item => [item.id, item])).values()])
const eventLabels: Record<string, string> = {
  submitted: '提交审批', approved: '批准', returned: '退回', released: '发布',
  replaced: '替版', acknowledged: '签收', reassigned: '改派审批人', resent: '补发文件', waived: '免签',
  policy_updated: '库权限已更新', readers_updated: '文件读者已更新', editor_toggled: '在线编辑设置已更新',
  group_created: '成员组已创建', group_updated: '成员组已更新',
  running: '索引运行中', succeeded: '索引完成', failed: '索引失败', superseded: '索引运行已接管',
}
const reviewTarget = computed(() => pendingDocuments.value.find(file => file.id === reviewDocumentId.value && canSubmitReview(file)))
const reassignReview = computed(() => revisions.value.get(reviewDocumentId.value ?? '')?.can_reassign === true)
const canContribute = computed(() => hasCapability('contribute'))
const canManage = computed(() => hasCapability('manage'))
const canPublish = computed(() => hasCapability('publish'))
const canSeeWorking = computed(() => canContribute.value || canManage.value || canPublish.value)
const showFirstUpload = computed(() => canContribute.value && kb.value?.status === 'ready'
  && workflowTab.value === 'current' && controlFilter.value === 'all' && !selectedFolder.value && !query.value.trim()
  && !error.value && !drafts.value.length && !allDocuments.value.size && !workflow.value?.revisions.length)
const reviewerCandidates = computed(() => {
  const candidates = workflow.value?.reviewers ?? workflow.value?.members ?? []
  const excluded = revisions.value.get(reviewDocumentId.value ?? '')?.ineligible_reviewer_ids ?? []
  return candidates.filter(item => item.user_id !== auth.session?.user.id && !excluded.includes(item.user_id))
})
const pollDelay = 5000
const detailBatchSize = 12
let alive = true
let loadStamp = 0
let eventsStamp = 0
let timer: ReturnType<typeof setTimeout> | undefined

function hasCapability(action: LibraryCapability): boolean {
  return kb.value?.capabilities?.includes(action) ?? !!kb.value?.can_manage
}

function openFolderDialog(action: 'create' | 'rename'): void {
  folderName.value = action === 'rename' ? selectedFolderName.value : ''
  folderError.value = ''
  folderAction.value = action
}

function selectFolder(id: string | null): void {
  selectedFolder.value = id
  switchTab('current')
  controlFilter.value = 'all'
}

function folderPath(folderId: string | null | undefined): string {
  if (!folderId) return '根目录'
  const names: string[] = []
  let current = folders.value.find(item => item.id === folderId)
  while (current) {
    names.unshift(current.name)
    current = folders.value.find(item => item.id === current?.parent_id)
  }
  return names.join(' / ') || '根目录'
}

let profileRevision = 0
async function loadVisualChoices(): Promise<void> {
  const token = ++profileRevision
  const libraryId = props.kbId
  const current = () => alive && token === profileRevision && props.kbId === libraryId && kb.value?.id === libraryId
  try {
    const choices = await getKnowledgeVisualProfileChoices()
    if (!current()) return
    capabilities.value = choices.capabilities ?? {options:[],defaults:{}}
    visualProfiles.value = choices.profiles
    visualActiveProfileId.value = choices.active_profile_id
    visualProfilesError.value = ''
  } catch (cause) {
    if (current()) visualProfilesError.value = cause instanceof Error ? cause.message : '视觉模型档案加载失败'
  }
}

async function load(quiet = false): Promise<void> {
  clearTimeout(timer)
  const stamp = ++loadStamp
  if (!quiet) {
    loading.value = true
    error.value = ''
  }
  const current = (): boolean => alive && stamp === loadStamp
  try {
    const library = await getKnowledgeBase(props.kbId)
    if (!current()) return
    if (!library.control_kind) throw new Error('所选知识库没有启用文控。')
    kb.value = library
    if (parseSettingsLibraryId.value !== library.id) {
      resetParseSettings()
      parseSettingsLibraryId.value = library.id
      capabilities.value = {options:[],defaults:{}}
      visualProfiles.value = []
      visualActiveProfileId.value = null
      visualProfilesError.value = ''
      // 解析配置的可选模型不应阻塞文件列表。
      void loadVisualChoices()
      selectedFiles.value = []
      events.value = []
      eventsOffset.value = 0
      eventsStamp++
      eventsBusy.value = false
    } else if (!quiet && visualProfilesError.value) {
      void loadVisualChoices()
    }
    if ((workflowTab.value === 'working' && !canSeeWorking.value)
      || (workflowTab.value === 'issues' && !canPublish.value)
      || (workflowTab.value === 'retrieval' && !canManage.value)) switchTab('current')
    // 正式库能力由服务端返回，避免在仅有旧版权限字段时请求新的编辑端点。
    const draftsRequest = library.capabilities?.includes('contribute')
      ? listKnowledgeDrafts(props.kbId).then(data => ({ data, error: '' })).catch((value: unknown) => ({
        data: undefined,
        error: value instanceof Error ? value.message : '暂时无法读取在线工作稿。',
      })) : Promise.resolve({ data: undefined, error: '' })
    const folderRequest = listKnowledgeFolders(props.kbId)
      .then(data => ({ data, error: '' }))
      .catch((value: unknown) => ({ data: [] as KnowledgeFolder[], error: value instanceof Error ? value.message : '目录暂时不可用' }))
    // 切换库的候选列表慢时，当前库仍然可以浏览。
    void listAllKnowledgeBases().then(rows => {
      if (current() && kb.value?.id === library.id) libraries.value = rows.filter(item => item.control_kind)
    }).catch(() => { if (current()) libraries.value = [] })
    const flowRequest = getLibraryWorkflow(props.kbId).catch((reason: unknown) => {
      if (reason instanceof ApiError && [401, 403, 404].includes(reason.status)) throw reason
      return undefined
    })
    const [docs, flow, draftResult, folderResult] = await Promise.all([
      listKnowledgeDocuments(props.kbId), flowRequest,
      draftsRequest, folderRequest,
    ])
    if (!current()) return
    workflow.value = flow
    documents.value = docs
    folders.value = folderResult.data
    folderError.value = folderResult.error
    if (selectedFolder.value && !folderResult.data.some(item => item.id === selectedFolder.value)) selectedFolder.value = null
    drafts.value = draftResult.data?.items ?? []
    editorAvailable.value = draftResult.data?.editor_available ?? false
    draftError.value = draftResult.error
    if (!flow) {
      working.value = []
      error.value = '审批流程暂时无法读取，请重试。'
      return
    }
    const knownIds = new Set(docs.map(item => item.id))
    const neededIds = [...new Set([
      ...flow.revisions.filter(item => item.status !== 'released' && item.status !== 'superseded').map(item => item.document_id),
      ...flow.issues.map(item => item.document_id),
    ])].filter(id => !knownIds.has(id))
    const fetched: KnowledgeDocument[] = []
    let incomplete = false
    for (let offset = 0; offset < neededIds.length; offset += detailBatchSize) {
      const rows = await Promise.allSettled(neededIds.slice(offset, offset + detailBatchSize).map(getKnowledgeDocument))
      if (!current()) return
      for (const row of rows) {
        if (row.status === 'fulfilled') fetched.push(row.value)
        else incomplete = true
      }
    }
    working.value = fetched
    error.value = incomplete ? '部分版本资料暂时无法读取，请刷新重试。' : ''
  } catch (value) {
    if (current()) {
      error.value = value instanceof Error ? value.message : '无法读取受控库'
      if (value instanceof ApiError && [401, 403, 404].includes(value.status)) {
        parseSettingsLibraryId.value = ''
        libraries.value = []
        kb.value = undefined
        documents.value = []
        working.value = []
        workflow.value = undefined
        drafts.value = []
        draftEditor.value = undefined
        selection.value = undefined
        editorAvailable.value = false
      }
    }
  } finally {
    if (current()) {
      loading.value = false
      if ([...documents.value, ...pendingDocuments.value].some(item => documentProcessing(item.status))) {
        timer = setTimeout(() => void load(true), pollDelay)
      }
    }
  }
}

async function createFolder(): Promise<void> {
  const name = folderName.value.trim()
  if (!name || folderBusy.value) return
  folderBusy.value = true
  folderError.value = ''
  try {
    const created = await createKnowledgeFolder(props.kbId, name, selectedFolder.value)
    folders.value = [...folders.value, created]
    folderName.value = ''
    selectedFolder.value = created.id
    folderAction.value = null
  } catch (value) {
    folderError.value = value instanceof Error ? value.message : '无法新建目录'
  } finally {
    folderBusy.value = false
  }
}

async function renameSelectedFolder(): Promise<void> {
  if (!selectedFolder.value || !folderName.value.trim() || folderBusy.value) return
  folderBusy.value = true
  folderError.value = ''
  try {
    const changed = await renameKnowledgeFolder(props.kbId, selectedFolder.value, folderName.value.trim())
    folders.value = folders.value.map(item => item.id === changed.id ? changed : item)
    folderName.value = ''
    folderAction.value = null
  } catch (value) {
    folderError.value = value instanceof Error ? value.message : '无法重命名目录'
  } finally {
    folderBusy.value = false
  }
}

async function deleteSelectedFolder(): Promise<void> {
  if (!selectedFolder.value || folderBusy.value) return
  folderBusy.value = true
  folderError.value = ''
  try {
    const folderId = selectedFolder.value
    await deleteKnowledgeFolder(props.kbId, folderId)
    selectedFolder.value = folders.value.find(item => item.id === folderId)?.parent_id ?? null
    folders.value = folders.value.filter(item => item.id !== folderId)
  } catch (value) {
    folderError.value = value instanceof Error ? value.message : '无法删除目录'
  } finally {
    folderBusy.value = false
  }
}

const settingsOpen = ref(false)
const accessBusy = ref(false)
const retrievalBusy = ref(false)
const settingsTabs = {
  basic: '基础设置', models: '模型配置', parsing: '解析与分块', retrieval: '检索与问答',
  release: '发布与审批', access: '成员与权限', logs: '运行日志', advanced: '高级设置',
}
type SettingsTab = keyof typeof settingsTabs
const settingsTab = ref<SettingsTab>('basic')
const settingsBody = ref<HTMLElement>()
const visited = ref(new Set<SettingsTab>())
function showSettings(tab: SettingsTab): void {
  if (!settingsOpen.value) {
    visited.value.clear()
    accessBusy.value = retrievalBusy.value = false
  }
  settingsOpen.value = true
  visited.value.add(tab)
  settingsTab.value = tab
  trialOpen.value = false
  if (settingsBody.value) settingsBody.value.scrollTop = 0
  if (tab === 'logs') void loadEvents(0)
}
function closeSettings(): void {
  if (trialOpen.value) {
    void returnFromTrial()
    return
  }
  settingsOpen.value = false
}
const trialOpen = ref(false)
let parsingOffset = 0
function startTrial(): void {
  parsingOffset = settingsBody.value?.scrollTop ?? 0
  trialOpen.value = true
  if (settingsBody.value) settingsBody.value.scrollTop = 0
}
async function returnFromTrial(): Promise<void> {
  trialOpen.value = false
  await nextTick()
  if (settingsBody.value) settingsBody.value.scrollTop = parsingOffset
}
const actionFile = ref<KnowledgeDocument>()
const moveTarget = ref('')
const moving = ref(false)
const moveError = ref('')

function openFileActions(file: KnowledgeDocument): void {
  actionFile.value = fileRecord(file)
  moveTarget.value = actionFile.value.folder_id ?? ''
  moveError.value = ''
}

async function moveFile(): Promise<void> {
  const file = actionFile.value
  if (!file || moving.value || !canManage.value || moveTarget.value === (file.folder_id ?? '')) return
  moving.value = true
  moveError.value = ''
  try {
    await moveKnowledgeDocument(file.id, moveTarget.value || null)
    if (actionFile.value?.id !== file.id) return
    actionFile.value = undefined
    await load(true)
  } catch (value) {
    moveError.value = value instanceof Error ? value.message : '无法移动文件'
  } finally {
    moving.value = false
  }
}

function toggleSelectedFile(id: string, checked: boolean): void {
  selectedFiles.value = checked ? [...selectedFiles.value, id].slice(0, 100) : selectedFiles.value.filter(item => item !== id)
}

async function moveSelectedFiles(): Promise<void> {
  if (!batchDocumentIds.value.length || batchBusy.value) return
  batchBusy.value = true
  batchError.value = ''
  try {
    const count = await moveKnowledgeDocuments(props.kbId, batchDocumentIds.value, batchTarget.value || null)
    selectedFiles.value = []
    notice.value = `已归档 ${count} 份文件及其全部版本。`
    await load(true)
  } catch (value) {
    batchError.value = value instanceof Error ? value.message : '批量归档失败'
  } finally {
    batchBusy.value = false
  }
}

const presets = [
  { id: 'detail', name: '精细', usage: '条款、检验标准', size: 320, overlap: 32 },
  { id: 'balanced', name: '均衡', usage: '制度、作业指导书', size: 512, overlap: 64 },
  { id: 'long', name: '长段', usage: '手册、技术报告', size: 1024, overlap: 96 },
]
const activePreset = computed(() => presets.find(p => p.size === parseCharacters.value && p.overlap === parseOverlap.value))
const visualChoice = computed(() => visualProfiles.value.find(item => item.id === (visualProfileId.value || visualActiveProfileId.value)))
const engines = {
  native: ['原生文本', '直接提取正文与表格，适合可选中文字的文档。'],
  deepdoc: ['DeepDOC', '在本地识别 PDF 分栏、表格与插图，保留版面结构。'],
  external: ['外部版面服务', '使用「模型配置」中绑定的版面服务，可能发送页面图像。'],
}
const boundaries = {
  section: ['通用分块', '优先保留章节和自然段，超长内容按句切分。'],
  step: ['操作规程与手册', '遇到编号步骤和条款时另起一块。'],
  figure: ['图表独立分块', 'PDF 和 Word 中识别出的图表与正文分别建立父块。'],
  project: ['简历与项目', '按项目名称、项目编号和起止时间划分经历。'],
  paragraph: ['逐段分块', '每个自然段独立成块，长段仍按上限切分。'],
}
const scopes = {
  smart: ['智能增强', '优先复核模糊文字、流程图和复杂表格。'],
  precise: ['全部图表', '分批复核可用图表，入库支持断点续跑。用量和耗时可能增加。'],
  deep: ['整页解析', '包含纯文字 PDF 页，向视觉服务发送整页图像，可能增加费用。'],
}
const engine = computed({
  get: () => options.value.engine ?? (options.value.deepdoc ? 'deepdoc'
    : visualParseEnabled.value && (visualProfileId.value || visualActiveProfileId.value) ? 'external' : 'native'),
  set: (value: keyof typeof engines) => {
    options.value.engine = value
    options.value.deepdoc = value === 'deepdoc'
    if (value === 'external') {
      visualParseEnabled.value = true
      options.value.image_ocr = true
    }
  },
})
const imageOcr = computed({
  get: () => options.value.image_ocr ?? true,
  set: (enabled: boolean) => { options.value.image_ocr = enabled },
})
type Mode = typeof policy.value.mode
const lastMode = ref<Mode>('smart')
const enhanced = computed({
  get: () => visualParseEnabled.value && policy.value.mode !== 'basic',
  set: (enabled: boolean) => {
    if (enabled) {
      // 旧库总开关关闭时不能因开启视觉复核额外启用企业版面服务。
      if (!visualParseEnabled.value) options.value.engine = engine.value
      visualParseEnabled.value = true
      policy.value.mode = lastMode.value
    } else {
      lastMode.value = policy.value.mode
      policy.value.mode = 'basic'
    }
  },
})
function changeScope(mode: keyof typeof scopes) {
  policy.value.mode = mode
  options.value.page_vision = mode === 'deep'
}
const legacyDeep = computed(() => policy.value.mode === 'deep' && !options.value.page_vision)
const boundary = computed({
  get: () => options.value.boundary,
  set: (value: ChunkOptions['boundary']) => {
    options.value.boundary = value
    if (value === 'figure') structured.value = true
  },
})
function toggleTokens() {
  const enable = options.value.token_target == null
  options.value.token_target = enable ? 512 : null
  options.value.overlap_percent = enable ? 10 : 0
}
const pasteMode = ref(false)
const pastedText = ref('')
const uploadedSample = ref<File>()
function updateSample() {
  sampleDocument.value = pasteMode.value
    ? pastedText.value.trim() ? new File([pastedText.value], '粘贴文本.txt', { type: 'text/plain' }) : undefined
    : uploadedSample.value
}
function chooseSample(event: Event) {
  const input = event.target as HTMLInputElement
  if (input.files?.length) uploadedSample.value = input.files[0]
  input.value = ''
  updateSample()
}
const textSample = computed(() => sampleDocument.value?.name.toLowerCase().endsWith('.txt'))
const skipLayout = computed(() => engine.value !== 'external' || !imageOcr.value
  || (enhanced.value && options.value.page_vision && policy.value.mode === 'deep'))
const invalidLayout = computed(() => !skipLayout.value && !visualChoice.value?.enabled)
const invalidModels = computed(() => invalidImages.value || invalidLayout.value)
const trialBlocked = computed(() => !textSample.value && invalidModels.value)
function savedImagePolicy() {
  // 旧版独立的多模态绑定参与同一份基线比较，打开弹窗时不会产生未保存更改。
  const image = kb.value?.native_parse_settings?.image_policy ?? basicPolicy()
  return { ...image, vision: image.multimodal || image.vision, multimodal: null }
}
const parseDirty = computed(() => {
  const saved = kb.value?.native_parse_settings
  return JSON.stringify(options.value) !== JSON.stringify({ ...defaults(), ...saved?.chunk_options })
    || parseCharacters.value !== (saved?.max_chunk_characters ?? 512)
    || structured.value !== (saved?.structure_enabled ?? true)
    || parentSize.value !== (saved?.parent_characters ?? 1500)
    || parseOverlap.value !== (saved?.long_span_overlap_characters ?? 64)
    || visualParseEnabled.value !== (saved?.visual_parse_enabled ?? true)
    || visualProfileId.value !== (saved?.visual_profile_id ?? '')
    || JSON.stringify(policy.value) !== JSON.stringify(savedImagePolicy())
})
const validTokenTarget = computed(() => {
  const value = options.value.token_target
  return value == null || (Number.isInteger(value) && value >= 64 && value <= 2048
    && Number.isInteger(options.value.overlap_percent ?? 0) && (options.value.overlap_percent ?? 0) >= 0
    && (options.value.overlap_percent ?? 0) <= 50)
})
const validChunks = computed(() => validTokenTarget.value && [options.value.image_sentences, options.value.table_sentences]
  .every(n => Number.isInteger(n) && n >= 0 && n <= 2) && Number.isInteger(parseCharacters.value) && parseCharacters.value >= 256
  && Number.isInteger(parentSize.value) && parentSize.value >= 512 && parentSize.value <= 6000
  && parseCharacters.value <= 2048 && Number.isInteger(parseOverlap.value) && parseOverlap.value >= 0 && parseOverlap.value <= 128)
const parseLocked = computed(() => parseBusy.value || reparseBusy.value || kb.value?.status !== 'ready' || kb.value?.engine !== 'native')
const confirmReparse = ref(false)
const parseSaved = ref(false)
function resetParseSettings(): void {
  const saved = kb.value?.native_parse_settings
  options.value = { ...defaults(), ...saved?.chunk_options }
  parseCharacters.value = saved?.max_chunk_characters ?? 512
  structured.value = saved?.structure_enabled ?? true
  parentSize.value = saved?.parent_characters ?? 1500
  parseOverlap.value = saved?.long_span_overlap_characters ?? 64
  visualParseEnabled.value = saved?.visual_parse_enabled ?? true
  visualProfileId.value = saved?.visual_profile_id ?? ''
  policy.value = savedImagePolicy()
  lastMode.value = 'smart'
  parseError.value = ''
  parseSaved.value = false
}

function parsePayload(): NativeParseSettings {
  return {
      ...(kb.value?.native_parse_settings?.chunk_options || JSON.stringify(options.value) !== JSON.stringify(defaults())
        ? { chunk_options: { ...options.value } } : {}),
      ...(structured.value && parentSize.value === 1500 ? {} : {
        structure_enabled: structured.value, parent_characters: parentSize.value,
      }),
      max_chunk_characters: parseCharacters.value,
      long_span_overlap_characters: parseOverlap.value,
      visual_parse_enabled: visualParseEnabled.value,
      visual_profile_id: visualProfileId.value || null,
      ...(policy.value.mode !== 'basic' || imageRoles.some(role => policy.value[role]) || kb.value?.native_parse_settings?.image_policy
        ? { image_policy: visualParseEnabled.value ? policy.value : { ...policy.value, mode: 'basic' as const } } : {}),
  }
}

const previewKey = computed(() => {
  // 保存后接口会补齐默认字段并重排键，不能因此丢弃已经核对的同一份试解析。
  const { chunk_options, image_policy, ...rest } = parsePayload()
  return JSON.stringify([props.kbId, rest, { ...basicPolicy(), ...image_policy }, {
    ...defaults(), token_target: null, overlap_percent: 0, engine: null, image_ocr: true,
    deepdoc: false, page_vision: false, ...chunk_options,
  }])
})
const maxSampleBytes = 20 * 1024 * 1024
const fileError = computed(() => {
  const file = sampleDocument.value
  if (!file) return ''
  if (!/\.(pdf|docx|txt)$/i.test(file.name)) return '请选择 PDF、DOCX 或 TXT 文件。'
  if (!file.size || file.size > maxSampleBytes) return '文件为空或超过 20 MB，请重新选择。'
  return ''
})

watch([previewKey, sampleDocument], () => {
  previewChunks.value = []
  previewErrorText.value = ''
  if (trialOpen.value) void returnFromTrial()
})
watch(() => props.kbId, () => {
  publishRecovery.stop()
  reviewRecovery.stop()
  uploadedSample.value = undefined
  pasteMode.value = false
  pastedText.value = ''
  sampleDocument.value = undefined
  sampleImage.value = undefined
  previewResult.value = previewError.value = ''
  actionFile.value = undefined
  trialOpen.value = settingsOpen.value = false
})

async function tryDocument(): Promise<void> {
  const file = sampleDocument.value
  const key = previewKey.value
  if (!file || fileError.value || trying.value || parseLocked.value || !validChunks.value || trialBlocked.value) return
  trying.value = true
  previewErrorText.value = ''
  previewChunks.value = []
  try {
    const chunks = await previewDocument(props.kbId, file, parsePayload())
    if (key === previewKey.value && file === sampleDocument.value) {
      previewChunks.value = chunks
      if (!chunks.length) previewErrorText.value = '未提取到分块，请检查原文或调整识别方式。'
    }
  } catch (error) {
    if (key === previewKey.value && file === sampleDocument.value) previewErrorText.value = error instanceof Error ? error.message : '试解析失败'
  } finally {
    trying.value = false
  }
}

async function saveParseSettings(): Promise<void> {
  if (parseLocked.value || !parseDirty.value || !validChunks.value || invalidModels.value) return
  parseBusy.value = true
  parseError.value = ''
  try {
    kb.value = await saveNativeParseSettings(props.kbId, parsePayload())
    resetParseSettings()
    parseSaved.value = true
  } catch (value) {
    parseError.value = value instanceof Error ? value.message : '解析策略保存失败'
  } finally {
    parseBusy.value = false
  }
}

async function reparseCurrentDocuments(): Promise<void> {
  if (parseLocked.value || parseDirty.value || !kb.value) return
  reparseBusy.value = true
  parseError.value = ''
  try {
    // 只请求服务端授权范围内的现行原件；每份新索引仍由后台任务独立处理。
    const rows = await reparseAllDocuments(props.kbId)
    notice.value = `已为 ${rows.filter(item => item.status === 'uploaded').length} 份现行文件安排重新解析。`
    await load(true)
  } catch (value) {
    parseError.value = value instanceof Error ? value.message : '批量重新解析失败'
  } finally {
    reparseBusy.value = false
  }
}

function switchTab(tab: typeof workflowTab.value): void {
  const returning = workflowTab.value === 'inbox' && tab === 'current'
  workflowTab.value = tab
  selectedFiles.value = []
  if (!returning && tab !== 'inbox') controlFilter.value = 'all'

}

async function loadEvents(offset: number): Promise<void> {
  if ((eventsBusy.value && offset !== 0) || !canManage.value) return
  const stamp = ++eventsStamp
  eventsBusy.value = true
  eventsError.value = ''
  try {
    const rows = await listControlActivity(props.kbId, offset)
    if (!alive || stamp !== eventsStamp) return
    events.value = offset === 0 ? rows : [...events.value, ...rows]
    eventsOffset.value = offset + rows.length
  } catch (value) {
    if (alive && stamp === eventsStamp) eventsError.value = value instanceof Error ? value.message : '无法读取操作日志'
  } finally {
    if (alive && stamp === eventsStamp) eventsBusy.value = false
  }
}

function uploaded(document: KnowledgeDocument): void {
  upload.value = undefined
  switchTab('current')
  query.value = ''
  selectedFolder.value = document.folder_id ?? null
  notice.value = `V${document.version_number ?? 1} 已保存为草稿。`
  void load()
}

function workflowChanged(message: string): void {
  selection.value = undefined
  notice.value = message
  void load()
}

function openVersion(id: string, page?: number): void {
  selection.value = { id, page }
}

function openWorkflow(id: string): void {
  selection.value = { id, view: 'workflow' }
}

function canSubmitReview(file: KnowledgeDocument): boolean {
  const revision = revisions.value.get(file.id)
  return file.original_available !== false && (revision?.can_submit ?? canContribute.value)
    && canSubmitControlRevision(file.status, revision?.status, revision?.can_reassign)
}

function listRevisionStatus(file: KnowledgeDocument): RevisionStatus | 'ready-for-review' | 'needs-reassignment' {
  const revision = revisions.value.get(file.id)
  const status = revision?.status ?? 'released'
  if (revision?.can_reassign && canSubmitReview(file)) return 'needs-reassignment'
  return status === 'draft' && canSubmitReview(file) ? 'ready-for-review' : status
}

function submitActionLabel(file: KnowledgeDocument): string {
  if (listRevisionStatus(file) === 'needs-reassignment') return '改派审批人'
  return workflow.value?.settings?.publish_mode === 'direct' ? '提交发布' : '提交审批'
}

function openReview(file: KnowledgeDocument): void {
  reviewError.value = ''
  if (revisions.value.get(file.id)?.can_reassign) {
    // 改派需要挑选具体的失效待办并填写原因，因此在版本流程详情内操作。
    openWorkflow(file.id)
    return
  }
  reviewDocumentId.value = file.id
}

async function submitReview(reviewerId: string): Promise<void> {
  const file = reviewTarget.value
  if (!file || reviewBusy.value) return
  const reassigning = reassignReview.value
  reviewRecovery.stop()
  reviewBusy.value = true
  reviewError.value = ''
  function accepted(): void {
    if (!alive || reviewDocumentId.value !== file?.id) return
    reviewDocumentId.value = undefined
    notice.value = reassigning ? '已改派审批人。'
      : workflow.value?.settings?.publish_mode === 'direct' ? '已提交待发布。' : '已提交审批。'
    void load()
  }
  try {
    await submitControlledVersion(file.id, reviewerId)
    accepted()
  } catch (value) {
    if (alive && !reviewRecovery.track(value, accepted, message => { reviewError.value = message })) {
      reviewError.value = value instanceof Error ? value.message : '提交文件流程失败，请重试。'
    }
  } finally {
    reviewBusy.value = false
  }
}

async function saveControlSettings(settings: DocumentControlSettings): Promise<void> {
  if (controlSettingsBusy.value) return
  controlSettingsBusy.value = true
  controlSettingsError.value = ''
  try {
    await saveLibraryControlSettings(props.kbId, settings, workflow.value?.settings_version ?? 0)
    notice.value = '发布流程已保存，新送审版本将使用该模板。'
    await load(true)
  } catch (value) {
    controlSettingsError.value = value instanceof Error ? value.message : '发布流程保存失败。'
  } finally {
    controlSettingsBusy.value = false
  }
}

function readersSaved(): void {
  readersDocument.value = undefined
  notice.value = '已更新文件读取权限。'
  void load()
}

function startVersion(parent: KnowledgeDocument): void {
  selection.value = undefined
  upload.value = { parent }
}

async function startDraft(source?: KnowledgeDocument): Promise<void> {
  if (draftBusy.value || !canContribute.value || !editorAvailable.value) return
  const name = draftName.value.trim()
  if (!source && !name && !draftFile.value) return
  draftError.value = ''
  draftBusy.value = true
  try {
    const result = !source && draftFile.value
      ? await uploadKnowledgeDraft(props.kbId, draftFile.value, selectedFolder.value)
      : await createKnowledgeDraft(props.kbId, source ? { source_document_id: source.id }
        : { name: `${name.replace(/\.(docx|xlsx)$/i, '')}.${draftFormat.value}`, folder_id: selectedFolder.value })
    if (!alive) return
    selection.value = undefined
    draftForm.value = false
    draftEditor.value = result
  } catch (value) {
    if (alive) draftError.value = value instanceof Error ? value.message : '无法创建在线工作稿。'
  } finally {
    if (alive) draftBusy.value = false
  }
}

function openDraftForm(): void {
  draftName.value = ''
  draftFormat.value = 'docx'
  draftFile.value = undefined
  draftError.value = ''
  draftForm.value = true
}

function closeDraft(): void {
  draftEditor.value = undefined
  switchTab('working')
  void load(true)
}

function draftFrozen(): void {
  notice.value = '已生成候选版本，解析完成后可在待处理版本中送审。'
  closeDraft()
}

function permissionsSaved(): void {
  settingsOpen.value = false
  notice.value = '已保存成员与权限。'
  void load()
}

void load()
onBeforeUnmount(() => { alive = false; clearTimeout(timer) })
</script>

<template>
  <div class="document-control__topbar">
    <div class="document-control__breadcrumb">
      <span>知识库</span><span aria-hidden="true">›</span>
      <button
        type="button"
        @click="selectFolder(null)"
      >
        {{ kb?.name ?? '受控文件库' }}
      </button>
      <template
        v-for="folder in folderTrail"
        :key="folder.id"
      >
        <span aria-hidden="true">›</span>
        <button
          type="button"
          @click="selectFolder(folder.id)"
        >
          {{ folder.name }}
        </button>
      </template>
    </div>
    <RouterLink :to="{ name: 'document-control' }">全部知识库</RouterLink>
  </div>
  <template v-if="kb">
    <header
      v-if="workflowTab !== 'inbox'"
      class="document-control__heading"
    >
      <div>
        <h1>{{ kb.name }}</h1>
        <p>按目录归档受控文件。原文、审批、版本与知识检索归属同一份文件。</p>
      </div>
      <div class="document-control__actions">
        <RouterLink
          v-if="kb.status === 'ready'"
          class="document-control__ask"
          :to="{ path: '/chat', query: { knowledge_base_id: kb.id } }"
        >
          在此库提问
        </RouterLink>
        <button
          v-else
          type="button"
          disabled
        >
          在此库提问
        </button>
        <button
          v-if="canContribute"
          type="button"
          @click="openFolderDialog('create')"
        >
          新建目录
        </button>
        <button
          v-if="canContribute && editorAvailable"
          type="button"
          @click="openDraftForm"
        >
          新建在线文档
        </button>
        <button
          v-else-if="canManage"
          type="button"
          @click="showSettings('access')"
        >
          在线编辑设置
        </button>
        <button
          v-if="canContribute"
          type="button"
          class="document-control__primary"
          :disabled="kb.status !== 'ready'"
          @click="upload = {}"
        >
          上传到目录
        </button>
      </div>
    </header>
    <div
      class="document-control__summary"
      aria-label="当前库概况"
    >
      <span>{{ kb.name }} · {{ kb.control_kind === 'project' ? '项目库' : '部门库' }} · {{ kb.control_owner }}</span>
      <span>库权限：{{ kb.visibility === 'workspace' ? '工作空间' : '受限成员' }}</span>
      <span>现行文件 {{ documents.length }}</span>
      <span>可检索 {{ documents.filter(file => file.searchable).length }}</span>
      <span>目录 {{ folders.length }}</span>
    </div>
    <p
      v-if="publishPending || notice"
      class="document-control__notice"
      role="status"
    >
      {{ publishPending || notice }}
    </p>
    <p
      v-if="kb.status !== 'ready'"
      class="document-control__empty"
    >
      知识库状态为{{ statusLabel(kb.status) }}。
    </p>
    <section
      class="document-control__explorer"
      aria-label="文件库和目录"
    >
      <h2 class="document-control__tree-title">
        {{ kb.name }}
      </h2>
      <details
        v-if="libraries.length > 1"
        class="document-control__explorer-libraries"
      >
        <summary>切换知识库 · {{ libraries.length }}</summary>
        <RouterLink
          v-for="library in libraries"
          :key="library.id"
          :to="{ name: 'controlled-library', params: { kbId: library.id } }"
          :aria-current="library.id === kbId ? 'page' : undefined"
        >{{ library.name }} <small>{{ library.control_kind === 'project' ? '项目' : '部门' }}</small></RouterLink>
      </details>
      <div class="document-control__explorer-folders">
        <h3>文件目录 <span>{{ folders.length }}</span></h3>
        <div
          class="document-control__folder-list"
          role="group"
          aria-label="目录树"
        >
          <button
            type="button"
            :aria-pressed="selectedFolder === null"
            @click="selectFolder(null)"
          >
            全部文件
          </button>
          <button
            v-for="entry in visibleFolders"
            :key="entry.folder.id"
            type="button"
            :aria-pressed="selectedFolder === entry.folder.id"
            :style="{ paddingLeft: `${12 + entry.depth * 12}px` }"
            @click="selectFolder(entry.folder.id)"
          >
            📁 {{ entry.folder.name }}
          </button>
        </div>
        <div
          v-if="canManage && selectedFolder"
          class="document-control__folder-tools"
        >
          <button
            type="button"
            @click="openFolderDialog('rename')"
          >
            重命名
          </button>
          <button
            type="button"
            :disabled="folderBusy"
            @click="deleteSelectedFolder"
          >
            删除空目录
          </button>
        </div>
        <p
          v-if="folderError"
          class="document-control__error"
          role="alert"
        >
          {{ folderError }}
        </p>
      </div>
      <div class="document-control__tree-views">
        <h3>工作视图</h3>
        <button
          type="button"
          :aria-current="workflowTab === 'current' ? 'page' : undefined"
          @click="switchTab('current')"
        >
          文件与文控
        </button>
        <button
          v-if="canSeeWorking"
          type="button"
          :aria-current="workflowTab === 'working' ? 'page' : undefined"
          @click="switchTab('working'); controlFilter = 'all'"
        >
          待处理版本 <span class="document-control__tree-count">{{ pendingDocuments.length }}</span>
        </button>
        <button
          v-if="canPublish"
          type="button"
          :aria-current="workflowTab === 'issues' ? 'page' : undefined"
          @click="switchTab('issues')"
        >
          分发与签收
        </button>
        <button
          type="button"
          :aria-current="workflowTab === 'inbox' ? 'page' : undefined"
          @click="switchTab('inbox')"
        >
          我的待办
        </button>
        <button
          v-if="canManage"
          type="button"
          :aria-current="workflowTab === 'retrieval' ? 'page' : undefined"
          @click="switchTab('retrieval')"
        >
          检索测试
        </button>
      </div>
      <div
        v-if="canManage"
        class="document-control__tree-settings"
      >
        <button
          type="button"
          aria-haspopup="dialog"
          @click="showSettings('basic')"
        >
          库设置
          <svg
            width="16"
            height="16"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.7"
            aria-hidden="true"
          ><path d="M3 7h5m4 0h9M3 17h9m4 0h5" /><circle
            cx="10"
            cy="7"
            r="2"
          /><circle
            cx="14"
            cy="17"
            r="2"
          /></svg>
        </button>
      </div>
    </section>
    <p
      v-if="editingFailed && !editorAvailable"
      class="document-control__error"
    >
      库已创建，在线编辑未能启用。请在成员与权限中检查并重试。
    </p>
    <template v-if="inFileWorkspace">
      <div
        v-if="childFolders.length"
        class="document-control__folder-heading"
      >
        <h2>下级目录</h2><span>点击继续进入</span>
      </div>
      <div
        v-if="childFolders.length"
        class="document-control__folder-cards"
        aria-label="下级目录"
      >
        <button
          v-for="folder in childFolders"
          :key="folder.id"
          type="button"
          @click="selectFolder(folder.id)"
        >
          📁 <span>{{ folder.name }}</span> <span aria-hidden="true">›</span>
        </button>
      </div>
      <div class="document-control__folder-heading">
        <h2>{{ selectedFolderName }} · 文件</h2>
        <span>包含下级目录 · {{ folderFileCount }} 份文件</span>
      </div>
      <p
        v-if="scopedDocuments.some(file => file.status === 'failed')"
        class="document-control__parse-notice"
        role="status"
      >
        该目录有文件解析失败，原文和文控记录仍可查。
      </p>
    </template>
    <div
      v-if="inFileWorkspace"
      class="document-control__toolbar"
    >
      <div
        class="document-control__segments"
        aria-label="按文控状态筛选"
      >
        <button
          v-for="filter in ([['all', '全部'], ['review', '待审核'], ['approved', directMode ? '待发布' : '已批准'], ['published', '已发布'], ['draft', '草稿']] as const)"
          :key="filter[0]"
          type="button"
          :aria-pressed="controlFilter === filter[0]"
          @click="controlFilter = filter[0]; selectedFiles = []"
        >
          {{ filter[1] }} <span>{{ controlCounts[filter[0]] }}</span>
        </button>
      </div>
      <div
        v-if="inFileWorkspace"
        class="document-control__actions"
      >
        <input
          v-if="workflowTab !== 'issues'"
          v-model="query"
          type="search"
          aria-label="搜索文件名称"
          placeholder="当前目录内搜索"
        />
        <button
          type="button"
          :disabled="loading"
          @click="load()"
        >
          刷新
        </button>
      </div>
    </div>
  </template>
  <p
    v-if="error"
    class="document-control__error"
    role="alert"
  >
    {{ error }} <button
      type="button"
      :disabled="loading"
      @click="load()"
    >
      重试
    </button>
  </p>
  <p
    v-if="loading"
    role="status"
  >
    正在读取文件与工作流…
  </p>

  <section
    v-if="kb && workflowTab === 'inbox'"
    aria-label="我的待办"
  >
    <ControlInboxView
      embedded
      @updated="load(true)"
    />
  </section>
  <ControlDialog
    v-if="actionFile && canManage && kb"
    title="文件操作"
    compact
    :busy="moving"
    @close="actionFile = undefined"
  >
    <div class="document-control__file-actions">
      <div>
        <strong>{{ actionFile.name }}</strong>
        <p>当前目录 · {{ folderPath(actionFile.folder_id) }}</p>
      </div>
      <div
        v-if="kb.visibility === 'workspace' && actionFile.original_available && auth.session?.user.id"
        class="document-control__access-row"
      >
        <button
          type="button"
          :disabled="moving"
          @click="readersDocument = actionFile; actionFile = undefined"
        >
          读取权限
        </button>
        <small>{{ actionFile.restricted ? '指定读者' : '继承库权限' }}</small>
      </div>
      <label>移动到
        <select
          v-model="moveTarget"
          :disabled="moving || !folders.length"
          :aria-label="'移动 ' + actionFile.name + ' 到目录'"
        >
          <option value="">根目录</option>
          <option
            v-for="entry in visibleFolders"
            :key="entry.folder.id"
            :value="entry.folder.id"
          >{{ '—'.repeat(entry.depth) }}{{ entry.folder.name }}</option>
        </select>
      </label>
      <small v-if="!folders.length">本库只有根目录。新建目录后即可移动文件。</small>
      <p
        v-if="moveError"
        role="alert"
      >
        {{ moveError }}
      </p>
      <div class="document-control__actions">
        <button
          type="button"
          :disabled="moving"
          @click="actionFile = undefined"
        >
          取消
        </button>
        <button
          type="button"
          class="document-control__primary"
          :disabled="moving || moveTarget === (actionFile.folder_id ?? '')"
          @click="moveFile"
        >
          {{ moving ? '移动中…' : '确认移动' }}
        </button>
      </div>
    </div>
  </ControlDialog>
  <ControlRetrievalTest
    v-if="kb && canManage && workflowTab === 'retrieval'"
    :key="[kb.id,kb.retrieval_top_k,kb.retrieval_threshold].join()"
    test-only
    :kb="kb"
    :current-documents="documents"
    @open="openVersion"
  />
  <ControlDialog
    v-if="settingsOpen && kb && canManage"
    class="library-settings"
    wide
    :title="(trialOpen ? '试解析' : '库设置') + ' · ' + kb.name"
    :busy="parseBusy || controlSettingsBusy || accessBusy || retrievalBusy"
    @close="closeSettings"
  >
    <div
      class="library-settings__layout"
      :class="{ 'library-settings__layout--preview': trialOpen }"
    >
      <nav
        v-if="!trialOpen"
        aria-label="库设置分类"
        class="library-settings__tabs"
      >
        <button
          v-for="(label, key) in settingsTabs"
          :key="key"
          type="button"
          :aria-current="settingsTab === key ? 'page' : undefined"
          @click="showSettings(key)"
        >
          {{ label }}
          <i
            v-if="key === 'parsing' && parseDirty"
            aria-label="未保存"
          />
        </button>
      </nav>
      <div
        ref="settingsBody"
        class="library-settings__body"
      >
        <p
          v-if="notice && !trialOpen"
          role="status"
          class="document-control__notice"
        >
          {{ notice }}
        </p>
        <section
          v-if="settingsTab === 'basic'"
          class="library-settings__basic"
        >
          <h2>基础设置</h2>
          <dl>
            <div><dt>知识库名称</dt><dd>{{ kb.name }}</dd></div>
            <div><dt>可见范围</dt><dd>{{ kb.visibility === 'workspace' ? '工作空间' : '个人' }}</dd></div>
            <div><dt>现行文件</dt><dd>{{ documents.length }} 份，已可检索 {{ documents.filter(item => item.searchable).length }} 份</dd></div>
            <div><dt>向量模型</dt><dd>{{ kb.embedding_model || '暂无' }}</dd></div>
          </dl>
          <h3>常用操作</h3>
          <button
            type="button"
            @click="showSettings('parsing')"
          >
            调整解析策略与分块大小 <span>→</span>
          </button>
          <button
            type="button"
            @click="showSettings('access')"
          >
            管理库权限与在线编辑 <span>→</span>
          </button>
        </section>
        <ControlRetrievalTest
          v-if="visited.has('retrieval') || visited.has('models')"
          v-show="settingsTab === 'retrieval' || settingsTab === 'models'"
          :models="settingsTab === 'models'"
          :kb="kb"
          :current-documents="documents"
          @saved="kb = $event"
          @busy="retrievalBusy = $event"
        />
        <p v-if="parseDirty && settingsTab === 'models'">
          请先保存或撤销解析策略更改，再切换向量模型。
        </p>
        <KnowledgeVectorRebuildPanel
          v-if="kb.engine === 'native' && visited.has('models')"
          v-show="settingsTab === 'models'"
          inline
          :kb="kb"
          :locked="parseDirty || parseLocked"
          :manage-models="auth.session?.system_admin"
          @updated="load(true)"
        />
        <section
          v-show="['parsing', 'models', 'advanced'].includes(settingsTab)"
          class="parse-config"
          :class="{ 'parse-config--split': settingsTab === 'parsing' && !trialOpen }"
          aria-label="解析配置"
        >
          <div
            v-if="settingsTab === 'parsing'"
            class="parse-config__preview"
          >
            <button
              v-if="trialOpen"
              type="button"
              class="library-settings__back"
              @click="returnFromTrial"
            >
              返回解析设置
            </button>
            <fieldset
              v-else
              class="parse-config__card parse-config__sample"
              :disabled="parseLocked || trying"
            >
              <div class="parse-config__line">
                <h2>分块预览</h2>
                <button
                  v-if="previewChunks.length"
                  type="button"
                  @click="previewChunks = []"
                >
                  {{ pasteMode ? '编辑文本' : '更换文档' }}
                </button>
                <button
                  v-else
                  type="button"
                  @click="pasteMode = !pasteMode; updateSample()"
                >
                  {{ pasteMode ? '选择文档' : '粘贴文本' }}
                </button>
              </div>
              <small v-if="previewChunks.length">{{ sampleDocument?.name }} · 试解析结果未入库</small>
              <textarea
                v-else-if="pasteMode"
                :value="pastedText"
                aria-label="粘贴文本"
                rows="5"
                placeholder="粘贴正文，保留空行和段落。仅测试文本分块。"
                @input="pastedText = ($event.target as HTMLTextAreaElement).value; updateSample()"
              />
              <label
                v-else
                class="parse-config__drop"
                :class="{ 'parse-config__drop--compact': sampleDocument }"
              >
                <input
                  :key="kbId"
                  aria-label="试解析文件"
                  type="file"
                  accept=".pdf,.docx,.txt"
                  @change="chooseSample"
                />
                <svg
                  width="24"
                  height="24"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="1.6"
                  aria-hidden="true"
                >
                  <path d="M12 16V3m-5 5 5-5 5 5M4 14v6h16v-6" />
                </svg>
                <strong>{{ sampleDocument?.name || '拖入文档，或点击选择文件' }}</strong>
                <small>{{ sampleDocument ? '点击更换文件' : 'PDF / DOCX / TXT · 最大 20 MB' }}</small>
              </label>
              <small
                v-if="!previewChunks.length && !textSample && (enhanced || !skipLayout)"
                class="parse-config__warn"
              >
                {{ enhanced && policy.mode === 'precise' ? '试解析最多在 180 秒内启动复核批次。' : '' }}点击开始后，图像可能发送到所选服务并产生费用。
              </small>
              <div
                v-if="!previewChunks.length"
                class="parse-config__line"
              >
                <small>{{ trialBlocked ? '请检查模型配置' : !validChunks ? '请检查分块参数' : textSample ? '仅测试文本分块 · 不入库' : '使用当前设置 · 不入库' }}</small>
                <button
                  type="button"
                  class="document-control__primary"
                  :disabled="!sampleDocument || !!fileError || !validChunks || trialBlocked"
                  @click="tryDocument"
                >
                  {{ trying ? '正在试解析…' : '开始试解析' }}
                </button>
              </div>
              <p
                v-if="fileError || previewErrorText"
                role="alert"
                class="parse-config__warn"
              >
                {{ fileError || previewErrorText }}
              </p>
            </fieldset>
            <StrategyPreview
              v-if="sampleDocument && previewChunks.length"
              :file="sampleDocument"
              :chunks="previewChunks"
              :structured="structured"
              :compact="!trialOpen"
              @compare="startTrial"
            />
            <details v-if="!trialOpen && enhanced && imageRoles.some(selectedImage)">
              <summary>单张图片测试</summary>
              <p>选择 PNG 或 JPEG（最多 5 MB）。点击试用会将样图发送到所选服务，可能产生费用。结果不入库。</p>
              <input
                type="file"
                accept="image/png,image/jpeg"
                aria-label="预览样图"
                :disabled="previewBusy"
                @change="sampleImage = ($event.target as HTMLInputElement).files?.[0]; previewResult = previewError = ''"
              />
              <div class="parse-config__options">
                <button
                  v-for="role in imageRoles.filter(r => selectedImage(r) && (r === 'vision' || selectedImage(r)?.id !== selectedImage('vision')?.id))"
                  :key="role"
                  type="button"
                  :disabled="!sampleImage || previewBusy"
                  @click="tryImage(role)"
                >
                  试用 {{ selectedImage(role)?.name }}
                </button>
              </div>
              <p
                v-if="previewError"
                role="alert"
              >
                {{ previewError }}
              </p>
              <pre
                v-if="previewResult || previewBusy"
                class="parse-config__result"
              >{{ previewBusy ? '正在解析…' : previewResult }}</pre>
            </details>
          </div>
          <form
            v-show="!trialOpen && (settingsTab === 'parsing' || settingsTab === 'models')"
            :id="parseFormId"
            class="parse-config__main"
            @submit.prevent="saveParseSettings"
          >
            <div class="parse-config__settings">
              <fieldset
                v-if="settingsTab === 'parsing'"
                class="parse-config__card parse-config__strategy"
                :disabled="parseLocked"
              >
                <h2>解析策略</h2>
                <div class="parse-config__group">
                  <label class="parse-config__choice">
                    <strong><svg
                      viewBox="0 0 24 24"
                      aria-hidden="true"
                    ><path d="M3 8V4h5m8 0h5v4M3 16v4h5m8 0h5v-4M7 9h10M7 13h7m-7 3h4" /></svg>解析引擎</strong>
                    <select
                      v-model="engine"
                      aria-label="解析引擎"
                    >
                      <option
                        v-for="([label], key) in engines"
                        :key="key"
                        :value="key"
                        :disabled="key === 'external' && !visualProfiles.length && engine !== key"
                      >{{ label }}</option>
                    </select>
                  </label>
                  <small>{{ engines[engine][1] }}</small>
                  <label class="parse-config__line">图片 OCR
                    <span class="parse-config__switch"><input
                      v-model="imageOcr"
                      aria-label="图片 OCR"
                      type="checkbox"
                      role="switch"
                    /><i /></span>
                  </label>
                  <small v-if="!imageOcr">关闭图片文字提取，扫描件可能缺少正文。视觉增强单独控制。</small>
                  <small v-if="engine === 'external' && skipLayout">当前设置跳过外部版面服务。</small>
                  <button
                    v-else-if="invalidLayout"
                    type="button"
                    @click="showSettings('models')"
                  >
                    请选择有效的版面服务 →
                  </button>
                </div>
                <div class="parse-config__group">
                  <label class="parse-config__line">
                    <strong><svg
                      viewBox="0 0 24 24"
                      aria-hidden="true"
                    ><path d="M10 3Q10 12 1 12Q10 12 10 21Q10 12 19 12Q10 12 10 3M19 1v7m-3.5-3.5h7" /></svg>视觉增强</strong>
                    <span class="parse-config__switch"><input
                      v-model="enhanced"
                      type="checkbox"
                      role="switch"
                      aria-label="视觉增强"
                    /><i /></span>
                  </label>
                  <small v-if="!enhanced">开启后可用视觉模型复核图片、流程图和扫描页。</small>
                  <template v-else>
                    <label class="parse-config__choice">视觉模型
                      <select
                        id="image-vision"
                        v-model="policy.vision"
                        aria-label="视觉模型"
                      >
                        <option :value="null">企业默认 · {{ eligible('vision').find(o => o.id === defaultImage('vision'))?.name || '未配置' }}</option>
                        <option
                          v-if="policy.vision && !selectedImage('vision')"
                          :value="policy.vision"
                          disabled
                        >档案已不可用</option>
                        <option
                          v-for="item in eligible('vision')"
                          :key="item.id"
                          :value="item.id"
                        >{{ item.name }}{{ eligible('vision').some(o => o.id !== item.id && o.name === item.name) ? ' · ' + item.id.slice(0, 8) : '' }}</option>
                      </select>
                    </label>
                    <div class="parse-config__scope">
                      <label
                        v-for="([label], key) in scopes"
                        :key="key"
                      >
                        <input
                          type="radio"
                          name="image-mode"
                          :value="key"
                          :checked="policy.mode === key && !legacyDeep"
                          @change="changeScope(key)"
                        />
                        {{ label }}
                      </label>
                    </div>
                    <small v-if="legacyDeep">沿用深度图片复核，尚未开启整页解析。</small>
                    <small v-else-if="policy.mode !== 'basic' && policy.mode !== 'custom'">{{ scopes[policy.mode][1] }}</small>
                    <details :open="policy.mode === 'custom'">
                      <summary>自定义复核</summary>
                      <button
                        v-if="policy.mode !== 'custom'"
                        type="button"
                        @click="policy.mode = 'custom'"
                      >
                        使用自定义规则
                      </button>
                      <div
                        v-if="policy.mode === 'custom'"
                        class="parse-config__options"
                      >
                        <label><input
                          v-model="policy.charts"
                          type="checkbox"
                        />解读图表</label>
                        <label><input
                          v-model="policy.tables"
                          type="checkbox"
                        />还原表格</label>
                        <label><input
                          v-model="policy.clean"
                          type="checkbox"
                        />忽略水印和页眉页脚</label>
                        <label><input
                          v-model="policy.review"
                          type="checkbox"
                        />复核低质量 OCR</label>
                      </div>
                    </details>
                    <button
                      v-if="invalidImages"
                      type="button"
                      @click="showSettings('models')"
                    >
                      请配置可用的视觉或 OCR 模型 →
                    </button>
                    <small v-else-if="selectedImage('ocr')?.id !== selectedImage('vision')?.id">文档识别使用 {{ selectedImage('ocr')?.name || '视觉模型' }}</small>
                  </template>
                </div>
                <div class="parse-config__group">
                  <label class="parse-config__choice">
                    <strong><svg
                      viewBox="0 0 24 24"
                      aria-hidden="true"
                    ><path d="m2 7 10-5 10 5-10 5ZM2 12l10 5 10-5M2 17l10 5 10-5" /></svg>分块方法</strong>
                    <select
                      v-model="boundary"
                      aria-label="分块方法"
                    >
                      <option
                        v-for="([label], key) in boundaries"
                        :key="key"
                        :value="key"
                      >{{ label }}</option>
                    </select>
                  </label>
                  <small>{{ boundaries[boundary][1] }}</small>
                  <label class="parse-config__line">按 Token 合并
                    <span class="parse-config__switch"><input
                      type="checkbox"
                      role="switch"
                      aria-label="按 token 合并"
                      :checked="options.token_target != null"
                      @change="toggleTokens"
                    /><i /></span>
                  </label>
                  <div
                    v-if="options.token_target != null"
                    class="parse-config__pair"
                  >
                    <label>目标 Token 数<input
                      v-model.number="options.token_target"
                      type="number"
                      min="64"
                      max="2048"
                      required
                    /></label>
                    <label>重叠比例（%）<input
                      v-model.number="options.overlap_percent"
                      aria-label="重叠比例"
                      type="number"
                      min="0"
                      max="50"
                      required
                    /></label>
                  </div>
                  <small v-if="options.token_target != null">目标 64–2048 Token，上限 {{ parseCharacters }} 字符。重叠 0–50% 用作检索上下文，引用只显示原文。</small>
                  <small v-else>当前按字符切分，每块最多 {{ parseCharacters }} 字符。</small>
                  <details>
                    <summary>图表上下文 · 图片 {{ options.image_sentences }} 句 · 表格 {{ options.table_sentences }} 句</summary>
                    <div class="parse-config__pair">
                      <label>图片前后各（句）<input
                        v-model.number="options.image_sentences"
                        type="number"
                        min="0"
                        max="2"
                        required
                      /></label>
                      <label>表格前后各（句）<input
                        v-model.number="options.table_sentences"
                        type="number"
                        min="0"
                        max="2"
                        required
                      /></label>
                    </div>
                  </details>
                </div>
              </fieldset>
              <fieldset
                v-if="settingsTab === 'models'"
                class="parse-config__card"
                :disabled="parseLocked"
              >
                <h2>视觉与文档识别</h2>
                <p v-if="!visualParseEnabled || policy.mode === 'basic'">
                  可预先绑定模型。当前未启用增强解析，保存后不会自动调用这些模型。
                </p>
                <template
                  v-for="role in imageRoles"
                  :key="role"
                >
                  <label :for="'image-' + role">{{ role === 'vision' ? '视觉模型 VLM' : '文档识别 OCR' }}</label>
                  <select
                    :id="'image-' + role"
                    v-model="policy[role]"
                  >
                    <option :value="null">
                      {{ role === 'ocr' && !capabilities.defaults.ocr ? '自动复用视觉模型' : '跟随企业默认' }}
                      · {{ eligible(role).find(o => o.id === defaultImage(role))?.name || '未配置' }}
                    </option>
                    <option
                      v-if="policy[role] && !selectedImage(role)"
                      :value="policy[role]"
                      disabled
                    >
                      档案已不可用
                    </option>
                    <option
                      v-for="item in eligible(role)"
                      :key="item.id"
                      :value="item.id"
                    >
                      {{ item.name }}{{ eligible(role).some(other => other.id !== item.id && other.name === item.name) ? ' · ' + item.id.slice(0, 8) : '' }}
                    </option>
                  </select>
                </template>
                <p
                  v-if="invalidImages"
                  class="parse-config__warn"
                >
                  请至少选择一个可用的 OCR 或视觉模型。
                </p>
                <p v-if="options.engine === 'native' || options.deepdoc || !imageOcr || (options.page_vision && policy.mode === 'deep')">
                  本次不使用外部版面服务，已保存的档案保持不变。
                </p>
                <template v-else>
                  <label for="visual-profile">版面识别 OCR</label>
                  <select
                    id="visual-profile"
                    v-model="visualProfileId"
                    :disabled="!visualProfiles.length && !visualProfileId"
                  >
                    <option value="">
                      跟随系统默认{{ visualActiveProfileId ? ' · ' + (visualProfiles.find(p => p.id === visualActiveProfileId)?.model || '未找到档案') : ' · 未配置' }}
                    </option>
                    <option
                      v-if="visualProfileId && !visualChoice"
                      :value="visualProfileId"
                      disabled
                    >
                      已绑定的模型不可用
                    </option>
                    <option
                      v-for="profile in visualProfiles"
                      :key="profile.id"
                      :value="profile.id"
                      :disabled="!profile.enabled"
                    >
                      {{ profile.model }} · {{ profile.revision.slice(0, 10) }}{{ profile.enabled ? '' : ' · 已停用' }}
                    </option>
                  </select>
                  <p
                    v-if="visualProfilesError"
                    role="alert"
                    class="parse-config__warn"
                  >
                    {{ visualProfilesError }}
                  </p>
                  <div
                    v-else-if="!visualChoice?.enabled"
                    class="parse-config__warn"
                  >
                    {{ !visualProfiles.length ? '暂无可选版面识别档案。' : '当前未选中可用的视觉模型。' }}
                    <RouterLink
                      v-if="auth.session?.system_admin"
                      to="/account/models?section=visual"
                    >配置视觉模型 ↗</RouterLink>
                    <template v-else>
                      请联系系统管理员配置。
                    </template>
                  </div>
                  <small v-else>已选 {{ visualChoice.model }} · {{ visualProfileId ? '固定使用此档案' : '跟随系统默认' }}</small>
                </template>
              </fieldset>
              <details
                v-show="settingsTab === 'parsing'"
                class="parse-config__advanced"
              >
                <summary>高级设置 · 父子分块、字符上限与信息提取</summary>
                <fieldset
                  v-show="settingsTab === 'parsing'"
                  class="parse-config__card"
                  :disabled="parseLocked"
                >
                  <div class="parse-config__line">
                    <h2>分块策略</h2>
                    <small>{{ activePreset ? '结构化分块 · ' + activePreset.name : '结构化分块 · 自定义' }}</small>
                  </div>
                  <div class="parse-config__presets">
                    <button
                      v-for="preset in presets"
                      :key="preset.id"
                      type="button"
                      :data-preset="preset.id"
                      :aria-pressed="activePreset?.id === preset.id"
                      @click="parseCharacters = preset.size; parseOverlap = preset.overlap"
                    >
                      <strong>{{ preset.name }}</strong>
                      <small>{{ preset.usage }}</small>
                    </button>
                  </div>
                  <div class="parse-config__numbers">
                    <label>文档结构
                      <select v-model="structured">
                        <option :value="true">父子分块</option>
                        <option
                          :value="false"
                          :disabled="boundary === 'figure'"
                        >仅正文分块</option>
                      </select>
                    </label>
                    <label v-if="structured">父块目标（字符）
                      <input
                        v-model.number="parentSize"
                        type="number"
                        min="512"
                        max="6000"
                        required
                      />
                    </label>
                    <label>每块最多（字符）
                      <input
                        v-model.number="parseCharacters"
                        type="number"
                        min="256"
                        max="2048"
                        required
                      />
                    </label>
                    <label>长段重叠（字符）
                      <input
                        v-model.number="parseOverlap"
                        type="number"
                        min="0"
                        max="128"
                        required
                      />
                    </label>
                  </div>
                  <div
                    v-if="validChunks"
                    aria-label="分块示意"
                    class="parse-config__diagram"
                  >
                    <div class="parse-config__line">
                      <strong>长段切分示意</strong><small>相邻块重叠 {{ parseOverlap }} 字符</small>
                    </div>
                    <div
                      class="parse-config__bars"
                      :style="{ '--share': (parseCharacters * 100 / (2 * parseCharacters - parseOverlap)) + '%' }"
                    >
                      <span>第 1 块 · 1 – {{ parseCharacters }}</span>
                      <span>第 2 块 · {{ parseCharacters - parseOverlap + 1 }} – {{ 2 * parseCharacters - parseOverlap }}</span>
                    </div>
                    <p>优先保留文档结构，超长段落才按上限拆分。</p>
                  </div>
                  <p
                    v-else
                    class="parse-config__warn"
                    role="alert"
                  >
                    请输入整数。父块目标为 512–6000，子块上限为 256–2048，重叠为 0–128。
                  </p>
                </fieldset>
                <fieldset
                  v-show="settingsTab === 'parsing'"
                  class="parse-config__card"
                  :disabled="parseLocked"
                >
                  <h2>信息提取</h2>
                  <p>根据章节标题或首行在本地提取，作为辅助检索线索，保留原文供引用。</p>
                  <label class="parse-config__line parse-config__recognition">
                    <strong>提取标题关键词</strong>
                    <span class="parse-config__switch"><input
                      v-model="options.keywords"
                      type="checkbox"
                      role="switch"
                      aria-label="提取标题关键词"
                    /><i /></span>
                  </label>
                  <label class="parse-config__line parse-config__recognition">
                    <strong>生成标题检索问题</strong>
                    <span class="parse-config__switch"><input
                      v-model="options.questions"
                      type="checkbox"
                      role="switch"
                      aria-label="生成标题检索问题"
                    /><i /></span>
                  </label>
                  <small>无需语言模型。修改后重新试解析可查看结果。</small>
                </fieldset>
              </details>
            </div>
          </form>
          <div v-if="settingsTab === 'advanced'">
            <div class="parse-config__index">
              <p
                v-if="parseError"
                role="alert"
                class="document-control__error"
              >
                {{ parseError }}
              </p>
              <section class="parse-config__card">
                <h2>索引状态</h2>
                <div class="parse-config__line">
                  现行文件 <strong>{{ documents.length }} 份</strong>
                </div>
                <div class="parse-config__line">
                  可检索 <strong>{{ documents.filter(item => item.searchable).length }} 份</strong>
                </div>
                <details :open="processingFiles.length > 0">
                  <summary>解析队列（{{ processingFiles.length }}）</summary>
                  <div
                    v-for="file in processingFiles"
                    :key="file.id"
                    class="parse-config__line"
                  >
                    <button
                      type="button"
                      @click="openVersion(file.id)"
                    >
                      {{ file.name }} · V{{ file.version_number ?? 1 }}
                    </button>
                    <span>{{ parseStage(file) }} · {{ Math.round(file.progress * 100) }}%</span>
                    <progress
                      :value="file.progress"
                      max="1"
                      :aria-label="file.name"
                    />
                  </div>
                  <p v-if="!processingFiles.length">
                    当前没有排队或处理中的文件。
                  </p>
                </details>
                <details :open="failedDocuments.length > 0">
                  <summary>解析失败文件（{{ failedDocuments.length }}）</summary>
                  <div
                    v-for="file in failedDocuments"
                    :key="file.id"
                  >
                    <strong>{{ file.name }} · V{{ file.version_number ?? 1 }}</strong>
                    <p>{{ file.error_message || file.error_code || '解析失败' }}</p>
                    <button
                      type="button"
                      @click="openVersion(file.id)"
                    >
                      查看原文与重试
                    </button>
                  </div>
                  <p v-if="!failedDocuments.length">
                    当前没有解析失败的可见文件。
                  </p>
                </details>
                <p>已有索引保留原策略。需要应用新设置时，可单独重试或批量更新现行文件。</p>
                <button
                  type="button"
                  :disabled="parseLocked || parseDirty || !documents.length"
                  @click="confirmReparse = true"
                >
                  {{ reparseBusy ? '正在安排重新解析…' : '重新解析全部现行文件' }}
                </button>
                <small v-if="parseDirty">请先保存或撤销解析策略更改。</small>
              </section>
            </div>
          </div>
          <ControlDialog
            v-if="confirmReparse"
            title="确认重新解析"
            compact
            @close="confirmReparse = false"
          >
            <p>将使用已保存的策略重新解析本库有原件的现行文件（最多 {{ documents.length }} 份）。历史版本、待审稿、原件及审批记录不变。</p>
            <div class="document-control__actions">
              <button
                type="button"
                @click="confirmReparse = false"
              >
                取消
              </button>
              <button
                type="button"
                class="document-control__primary"
                @click="confirmReparse = false; reparseCurrentDocuments()"
              >
                确认重新解析
              </button>
            </div>
          </ControlDialog>
        </section>
        <ControlLibraryAccess
          v-if="visited.has('access')"
          v-show="settingsTab === 'access'"
          :kb-id="kbId"
          @busy="accessBusy = $event"
          @saved="permissionsSaved"
          @editing-changed="load(true)"
        />
        <p v-if="settingsTab === 'release' && !workflow">
          审批流程暂时无法读取，请返回文件列表重试。
        </p>
        <ControlWorkflowSettings
          v-if="workflow && visited.has('release')"
          v-show="settingsTab === 'release'"
          :reviewers="workflow?.reviewers ?? []"
          :members="workflow?.members ?? []"
          :initial="workflow?.settings"
          :busy="controlSettingsBusy"
          @save="saveControlSettings"
        />
        <p
          v-if="controlSettingsError && settingsTab === 'release'"
          class="document-control__error"
          role="alert"
        >
          {{ controlSettingsError }}
        </p>
        <section
          v-if="settingsTab === 'logs'"
          class="document-control__panel document-control__settings"
          aria-label="操作日志"
        >
          <div class="document-control__toolbar">
            <h2>文控与索引日志</h2><button
              type="button"
              :disabled="eventsBusy"
              @click="loadEvents(0)"
            >
              刷新
            </button>
          </div>
          <p
            v-if="eventsError"
            class="document-control__error"
            role="alert"
          >
            {{ eventsError }}
          </p>
          <ul
            v-if="events.length"
            class="document-control__receipt-list"
          >
            <li
              v-for="event in events"
              :key="event.id"
            >
              <div>
                <strong>{{ eventLabels[event.event_type] ?? event.event_type }} · {{ event.subject }}</strong>
                <small>{{ event.actor_name }} · {{ timeLabel(event.occurred_at) }} <span v-if="event.comment">· {{ event.comment }}</span></small>
              </div>
              <button
                v-if="event.document_id"
                type="button"
                @click="openVersion(event.document_id!)"
              >
                查看版本
              </button>
            </li>
          </ul>
          <p
            v-else-if="!eventsBusy && !eventsError"
            class="document-control__empty"
          >
            暂无操作记录。
          </p>
          <button
            v-if="events.length && eventsOffset % 50 === 0"
            type="button"
            :disabled="eventsBusy"
            @click="loadEvents(eventsOffset)"
          >
            加载更多
          </button>
        </section>
      </div>
      <div
        v-if="!trialOpen && (settingsTab === 'parsing' || settingsTab === 'models')"
        class="parse-config__save"
      >
        <p
          v-if="parseError"
          class="document-control__error"
          role="alert"
        >
          {{ parseError }}
        </p>
        <p
          v-else
          role="status"
        >
          {{ invalidModels ? '请选择可用的模型' : !validChunks ? '请检查分块参数' : parseDirty ? '有未保存的更改' : parseSaved ? '策略已保存' : '保存后用于新索引和手动重试' }}
        </p>
        <div class="document-control__actions">
          <button
            type="button"
            :disabled="!parseDirty || parseLocked"
            @click="resetParseSettings"
          >
            撤销更改
          </button>
          <button
            :form="parseFormId"
            type="submit"
            class="document-control__primary"
            :disabled="parseLocked || !validChunks || !parseDirty || invalidModels"
          >
            {{ parseBusy ? '保存中…' : settingsTab === 'models' ? '保存识别配置' : '保存解析策略' }}
          </button>
        </div>
      </div>
    </div>
  </ControlDialog>
  <section
    v-if="workflowTab === 'working' && canContribute && (drafts.length || draftError)"
    class="document-control__panel"
    aria-label="在线工作稿"
  >
    <p
      v-if="draftError"
      class="document-control__error"
      role="alert"
    >
      {{ draftError }}
    </p>
    <p
      v-if="drafts.length && !editorAvailable && !draftError"
      class="document-control__muted"
    >
      在线编辑暂不可用，已有工作稿保留在这里。
    </p>
    <ul class="document-control__receipt-list">
      <li
        v-for="draft in visibleDrafts"
        :key="draft.id"
      >
        <strong>{{ draft.name }}</strong>
        <span>{{ draft.status === 'finalizing' ? '等待最终保存' : draft.status === 'failed' ? '待恢复' : '编辑中' }}</span>
        <button
          type="button"
          :disabled="!editorAvailable"
          @click="draftEditor = draft"
        >
          打开工作稿
        </button>
      </li>
    </ul>
  </section>
  <template v-if="kb && !loading && ['current', 'working', 'issues'].includes(workflowTab)">
    <section
      v-if="workflowTab === 'issues'"
      class="document-control__panel"
      aria-label="分发与签收台账"
    >
      <p
        v-if="!workflow?.issues.length"
        class="document-control__empty"
      >
        暂无发放批次。
      </p>
      <details
        v-for="issue in workflow?.issues"
        :key="issue.id"
        class="document-control__issue"
      >
        <summary>
          <span>{{ allDocuments.get(issue.document_id)?.name ?? '已发放文件' }}
            <template v-if="allDocuments.get(issue.document_id)?.version_number">
              · V{{ allDocuments.get(issue.document_id)?.version_number }}
            </template>
          </span>
          <span>已签 {{ issue.recipients.filter(item => item.acknowledged_at).length }} · 免签 {{ issue.recipients.filter(item => item.waived_at).length }} · 共 {{ issue.recipients.length }} 人</span>
        </summary>
        <ul class="document-control__receipt-list">
          <li
            v-for="recipient in issue.recipients"
            :key="recipient.user_id"
          >
            <strong>{{ recipient.display_name }}</strong>
            <span>{{ recipient.acknowledged_at ? `签收于 ${timeLabel(recipient.acknowledged_at)}` : recipient.waived_at ? '已免签' : '待签收' }}</span>
          </li>
        </ul>
      </details>
    </section>
    <section
      v-else
      class="document-control__panel document-control__table-wrap"
      :aria-label="workflowTab === 'working' ? '待处理版本' : '当前目录文控文件'"
    >
      <div
        v-if="canManage && filtered.length && selectedFiles.length"
        class="document-control__folder-form"
      >
        <span>已选 {{ batchDocumentIds.length }} 份文件（最多 100）</span>
        <button
          type="button"
          :disabled="filtered.length > 100"
          @click="selectedFiles = filtered.map(file => file.id)"
        >
          全选当前结果
        </button>
        <label>归档到
          <select
            v-model="batchTarget"
            aria-label="批量归档目标目录"
          >
            <option value="">根目录</option>
            <option
              v-for="entry in visibleFolders"
              :key="entry.folder.id"
              :value="entry.folder.id"
            >{{ '—'.repeat(entry.depth) }}{{ entry.folder.name }}</option>
          </select>
        </label>
        <button
          type="button"
          :disabled="!batchDocumentIds.length || batchBusy"
          @click="moveSelectedFiles"
        >
          批量移动
        </button>
      </div>
      <p
        v-if="batchError"
        class="document-control__error"
        role="alert"
      >
        {{ batchError }}
      </p>
      <table
        v-if="filtered.length"
        class="document-control__table"
        :class="{ 'document-control__table--working': workflowTab === 'working' }"
      >
        <thead>
          <tr>
            <th scope="col">
              文件名称 / 归档路径
            </th>
            <th scope="col">
              当前进度
            </th>
            <th scope="col">
              现行版
            </th>
            <th scope="col">
              当前处理人
            </th>
            <th scope="col">
              知识检索
            </th>
            <th scope="col">
              操作
            </th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="file in filtered"
            :key="file.id"
          >
            <td>
              <div class="document-control__file-cell">
                <input
                  v-if="canManage"
                  type="checkbox"
                  :aria-label="`选择 ${file.name}`"
                  :checked="selectedFiles.includes(file.id)"
                  :disabled="selectedFiles.length >= 100 && !selectedFiles.includes(file.id)"
                  @change="toggleSelectedFile(file.id, ($event.target as HTMLInputElement).checked)"
                />
                <span
                  class="document-control__file-icon"
                  aria-hidden="true"
                >▤</span>
                <div>
                  <button
                    type="button"
                    class="document-control__file-link"
                    @click="openVersion(file.id)"
                  >
                    {{ file.name }}
                  </button>
                  <small>{{ folderPath(file.folder_id) }} · {{ file.restricted ? '指定读者' : '继承库权限' }}</small>
                </div>
              </div>
            </td>
            <td>
              <span
                class="document-control__badge"
                :data-status="listRevisionStatus(file)"
              >V{{ file.version_number ?? 1 }} · {{ progressFor(file) }}</span>
              <button
                v-for="other in rowsByRoot.get(rootOf(file))?.slice(1).filter(item => !item.is_current)"
                :key="other.id"
                type="button"
                @click="openVersion(other.id)"
              >
                V{{ other.version_number }} · {{ progressFor(other) }}
              </button>
            </td>
            <td>
              <button
                v-if="currentFiles.has(rootOf(file))"
                type="button"
                class="document-control__file-link"
                @click="openVersion(currentFiles.get(rootOf(file))!.id)"
              >
                V{{ currentFiles.get(rootOf(file))?.version_number ?? 1 }}
              </button>
              <span v-else>暂无</span>
            </td>
            <td>{{ handlerFor(file) }}</td>
            <td>
              <span v-if="currentFiles.get(rootOf(file))?.searchable">可检索</span>
              <span v-else-if="currentFiles.has(rootOf(file))">{{ parseStage(currentFiles.get(rootOf(file))!) }}</span>
              <span v-else>未生效</span>
              <small v-if="file.original_available === false">原件保存失败</small>
              <small v-else-if="!file.is_current && file.status !== 'ready'">{{ parseStage(file) }}</small>
            </td>
            <td>
              <div class="document-control__row-actions">
                <button
                  type="button"
                  class="document-control__open-original"
                  @click="openVersion(file.id)"
                >
                  查看原文
                </button>
                <button
                  type="button"
                  @click="openWorkflow(file.id)"
                >
                  审批流程
                </button>
                <div v-if="publishAction(file) !== 'none'">
                  <button
                    class="document-control__primary document-control__publish"
                    type="button"
                    :disabled="!canPublish || reviewBusy || loading"
                    @click="publishFromList(file)"
                  >
                    {{ publishingId === file.id ? confirmingWrite(file.id) ? '正在核对…' : '正在发布…' : publishLabels[publishAction(file)] }}
                  </button>
                  <small v-if="!canPublish">需文控员权限</small>
                </div>
                <button
                  v-else-if="canSubmitReview(file)"
                  type="button"
                  class="document-control__primary"
                  :disabled="reviewBusy || loading"
                  @click="openReview(file)"
                >
                  {{ submitActionLabel(file) }}
                </button>
                <button
                  v-else-if="canContribute && editorAvailable && file.is_current && /\.(docx|xlsx)$/i.test(file.name)"
                  type="button"
                  :disabled="draftBusy"
                  @click="startDraft(file)"
                >
                  发起修订
                </button>
                <button
                  v-if="canManage"
                  class="document-control__row-more"
                  type="button"
                  :aria-label="file.name + ' 更多操作'"
                  aria-haspopup="dialog"
                  title="更多操作"
                  @click="openFileActions(file)"
                >
                  <svg
                    width="18"
                    height="18"
                    viewBox="0 0 18 18"
                    fill="currentColor"
                    aria-hidden="true"
                  >
                    <circle
                      cx="3"
                      cy="9"
                      r="1.6"
                    /><circle
                      cx="9"
                      cy="9"
                      r="1.6"
                    /><circle
                      cx="15"
                      cy="9"
                      r="1.6"
                    />
                  </svg>
                </button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
      <div
        v-else-if="showFirstUpload"
        class="document-control__empty"
      >
        <strong>还没有文件</strong>
        <p>上传后先保存为草稿，审批发布并完成解析后即可用于知识检索。</p>
        <button
          type="button"
          class="document-control__primary"
          @click="upload = {}"
        >
          上传第一份文件
        </button>
      </div>
      <p
        v-else
        class="document-control__empty"
      >
        {{ query.trim() ? '没有匹配的文件。' : workflowTab === 'working' ? '暂无待处理版本。' : '该目录当前没有匹配文件；可切换目录或筛选条件。' }}
      </p>
    </section>
    <div
      v-if="workflowTab !== 'issues'"
      class="document-control__table-footer"
    >
      <span>{{ folderFileCount }} 份文件 · {{ controlCounts.review }} 份待审核</span>
      <span>点击现行版查看员工正在使用的原文</span>
    </div>
    <p
      v-if="workflowTab !== 'issues'"
      class="document-control__bottom-note"
    >
      目录决定归档位置；审批流程和检索状态跟随文件，不会因解析失败丢失原文。
    </p>
  </template>

  <ControlDialog
    v-if="folderAction"
    :title="folderAction === 'create' ? '新建目录' : '重命名目录'"
    :busy="folderBusy"
    compact
    @close="folderAction = null"
  >
    <form
      class="document-control__form"
      @submit.prevent="folderAction === 'create' ? createFolder() : renameSelectedFolder()"
    >
      <p>所属库：{{ kb?.name }} · 上级目录：{{ selectedFolderName }}</p>
      <label>目录名称
        <input
          v-model="folderName"
          aria-label="目录名称"
          maxlength="100"
          required
          :disabled="folderBusy"
        />
      </label>
      <p
        v-if="folderError"
        class="document-control__error"
        role="alert"
      >
        {{ folderError }}
      </p>
      <div class="document-control__actions">
        <button
          type="button"
          :disabled="folderBusy"
          @click="folderAction = null"
        >
          取消
        </button>
        <button
          type="submit"
          class="document-control__primary"
          :disabled="folderBusy || !folderName.trim()"
        >
          {{ folderAction === 'create' ? '创建目录' : '保存名称' }}
        </button>
      </div>
    </form>
  </ControlDialog>
  <ControlUpload
    v-if="upload"
    :kb-id="kbId"
    :parent="upload.parent"
    :folder-id="selectedFolder"
    :access-user-id="kb?.visibility === 'workspace' ? auth.session?.user.id : undefined"
    @close="upload = undefined"
    @uploaded="uploaded"
  />
  <DocumentReadersDialog
    v-if="readersDocument && auth.session?.user.id"
    :kb-id="kbId"
    :document="readersDocument"
    :current-user-id="auth.session.user.id"
    @close="readersDocument = undefined"
    @saved="readersSaved"
  />
  <ControlDialog
    v-if="reviewTarget"
    :title="reassignReview ? '改派审批人' : workflow?.settings?.publish_mode === 'direct' ? '提交发布' : '提交审批'"
    compact
    :busy="reviewBusy"
    @close="reviewRecovery.stop(); reviewDocumentId = undefined"
  >
    <p class="document-control__review-target">
      <strong>{{ reviewTarget.name }}</strong>
      <span class="document-control__badge">V{{ reviewTarget.version_number ?? 1 }}</span>
    </p>
    <p
      v-if="reviewPending"
      class="document-control__muted"
      role="status"
    >
      {{ reviewPending }}
    </p>
    <p
      v-if="reviewError"
      class="document-control__error"
      role="alert"
    >
      {{ reviewError }}
    </p>
    <ControlReviewForm
      :key="reviewTarget.id"
      :members="reviewerCandidates"
      :busy="reviewBusy"
      :confirming="confirmingWrite(reviewTarget.id)"
      :reassign="reassignReview"
      :configured="!!workflow?.settings"
      :publish-mode="workflow?.settings?.publish_mode"
      @submit="submitReview"
    />
  </ControlDialog>
  <ControlVersion
    v-if="selection"
    :key="selection.id"
    :document-id="selection.id"
    :initial-page="selection.page"
    :initial-view="selection.view"
    :workflow="workflow"
    :can-manage="canManage"
    :can-contribute="canContribute"
    :can-publish="canPublish"
    :editor-available="editorAvailable"
    :actor-id="auth.session?.user.id"
    :editor-busy="draftBusy"
    :editor-error="draftError"
    @close="selection = undefined"
    @parse-retried="load(true)"
    @updated="workflowChanged"
    @revise="startVersion"
    @edit="startDraft"
  />
  <ControlDialog
    v-if="draftForm"
    title="新建在线文档"
    :busy="draftBusy"
    compact
    @close="draftForm = false"
  >
    <form
      class="document-control__form"
      @submit.prevent="startDraft()"
    >
      <label>文件类型
        <select
          v-model="draftFormat"
          :disabled="!!draftFile || draftBusy"
        >
          <option value="docx">Word 文档（.docx）</option>
          <option value="xlsx">Excel 工作簿（.xlsx）</option>
        </select>
      </label>
      <label>名称
        <input
          v-model="draftName"
          :required="!draftFile"
          :disabled="!!draftFile"
          maxlength="150"
          :placeholder="draftFormat === 'xlsx' ? '例如 来料检验记录' : '例如 来料检验规范'"
        />
      </label>
      <label>从现有 Word 或 Excel 文件开始
        <input
          type="file"
          accept=".docx,.xlsx"
          :disabled="draftBusy"
          @change="draftFile = ($event.target as HTMLInputElement).files?.[0]"
        />
      </label>
      <p
        v-if="draftError"
        class="document-control__error"
        role="alert"
      >
        {{ draftError }}
      </p>
      <div class="document-control__actions">
        <button
          type="submit"
          class="document-control__primary"
          :disabled="draftBusy || (!draftName.trim() && !draftFile)"
        >
          {{ draftBusy ? '正在创建…' : '创建并编辑' }}
        </button>
      </div>
    </form>
  </ControlDialog>
  <ControlDraftEditor
    v-if="draftEditor"
    :key="draftEditor.id"
    :initial-draft="draftEditor"
    @close="closeDraft"
    @frozen="draftFrozen"
  />
</template>
