<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { ApiError } from '../../api/client'
import { canSubmitControlRevision, getLibraryWorkflow, listControlActivity, revisionLabels, saveLibraryControlSettings, submitControlledVersion, type ControlActivity, type DocumentControlSettings, type LibraryWorkflow, type RevisionStatus } from '../../api/documentControl'
import { createKnowledgeFolder, deleteKnowledgeFolder, getKnowledgeBase, getKnowledgeVisualProfileChoices, getKnowledgeDocument, listAllKnowledgeBases, listKnowledgeDocuments, listKnowledgeFolders, moveKnowledgeDocument, moveKnowledgeDocuments, renameKnowledgeFolder, reparseAllDocuments, saveNativeParseSettings, type KnowledgeBase, type KnowledgeDocument, type KnowledgeFolder, type KnowledgeVisualProfileChoice } from '../../api/knowledge'
import { createKnowledgeDraft, listKnowledgeDrafts, uploadKnowledgeDraft, type KnowledgeDraft } from '../../api/knowledgeEditing'
import type { LibraryCapability } from '../../api/knowledgePermissions'
import { useAuthStore } from '../../stores/auth'
import { progressLabel, statusLabel, timeLabel } from '../knowledge/knowledgeUi'
import DocumentReadersDialog from '../knowledge/DocumentReadersDialog.vue'
import { documentProcessing, parseStage } from './controlParsing'
import ControlDialog from './ControlDialog.vue'
import ControlDraftEditor from './ControlDraftEditor.vue'
import ControlLibraryAccess from './ControlLibraryAccess.vue'
import ControlRetrievalTest from './ControlRetrievalTest.vue'
import ControlReviewForm from './ControlReviewForm.vue'
import ControlUpload from './ControlUpload.vue'
import ControlWorkflowSettings from './ControlWorkflowSettings.vue'
import ControlVersion from './ControlVersion.vue'
import KnowledgeVectorRebuildPanel from '../knowledge/KnowledgeVectorRebuildPanel.vue'

const props = defineProps<{ kbId: string }>()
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
const workflowTab = ref<'current' | 'working' | 'issues' | 'retrieval' | 'parsing' | 'release' | 'access' | 'logs'>('current')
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
const parseOverlap = ref(64)
const visualParseEnabled = ref(true)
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
const selection = ref<{ id: string; page?: number }>()
const upload = ref<{ parent?: KnowledgeDocument }>()
const readersDocument = ref<KnowledgeDocument>()
const reviewDocumentId = ref<string>()
const reviewBusy = ref(false)
const reviewError = ref('')
const permissionsOpen = ref(false)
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
const controlCounts = computed(() => ({
  all: scopedDocuments.value.length,
  review: scopedDocuments.value.filter(file => controlCategory(file) === 'review').length,
  approved: scopedDocuments.value.filter(file => controlCategory(file) === 'approved').length,
  published: scopedDocuments.value.filter(file => controlCategory(file) === 'published').length,
  draft: scopedDocuments.value.filter(file => controlCategory(file) === 'draft').length,
}))
const filtered = computed(() => {
  const search = query.value.trim().toLowerCase()
  return scopedDocuments.value.filter(item => controlFilter.value === 'all' || controlCategory(item) === controlFilter.value)
    .filter(item => item.name.toLowerCase().includes(search))
})
const folderFileCount = computed(() => new Set([...documents.value, ...working.value]
  .filter(item => !scopedFolderIds.value || (item.folder_id && scopedFolderIds.value.has(item.folder_id)))
  .map(item => item.version_root_id ?? item.id)).size)
const batchDocumentIds = computed(() => filtered.value.filter(item => selectedFiles.value.includes(item.id)).map(item => item.id))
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
      parseCharacters.value = library.native_parse_settings?.max_chunk_characters ?? 512
      parseOverlap.value = library.native_parse_settings?.long_span_overlap_characters ?? 64
      visualParseEnabled.value = library.native_parse_settings?.visual_parse_enabled ?? true
      visualProfileId.value = library.native_parse_settings?.visual_profile_id ?? ''
      parseSettingsLibraryId.value = library.id
      try {
        const choices = await getKnowledgeVisualProfileChoices()
        visualProfiles.value = choices.profiles
        visualActiveProfileId.value = choices.active_profile_id
        visualProfilesError.value = ''
      } catch (cause) {
        visualProfiles.value = []
        visualActiveProfileId.value = null
        visualProfilesError.value = cause instanceof Error ? cause.message : '视觉模型档案加载失败'
      }
      selectedFiles.value = []
      events.value = []
      eventsOffset.value = 0
      eventsStamp++
      eventsBusy.value = false
    }
    if ((workflowTab.value === 'working' && !canSeeWorking.value)
      || (workflowTab.value === 'issues' && !canPublish.value)
      || (['retrieval', 'parsing', 'release', 'access', 'logs'].includes(workflowTab.value) && !canManage.value)) switchTab('current')
    // 正式库能力由服务端返回，避免在仅有旧版权限字段时请求新的编辑端点。
    const draftsRequest = library.capabilities?.includes('contribute')
      ? listKnowledgeDrafts(props.kbId).then(data => ({ data, error: '' })).catch((value: unknown) => ({
        data: undefined,
        error: value instanceof Error ? value.message : '暂时无法读取在线工作稿。',
      })) : Promise.resolve({ data: undefined, error: '' })
    const folderRequest = listKnowledgeFolders(props.kbId)
      .then(data => ({ data, error: '' }))
      .catch((value: unknown) => ({ data: [] as KnowledgeFolder[], error: value instanceof Error ? value.message : '目录暂时不可用' }))
    const libraryRequest = listAllKnowledgeBases().catch(() => [] as KnowledgeBase[])
    const [docs, flow, draftResult, folderResult, libraryRows] = await Promise.all([
      listKnowledgeDocuments(props.kbId), getLibraryWorkflow(props.kbId),
      draftsRequest, folderRequest, libraryRequest,
    ])
    if (!current()) return
    workflow.value = flow
    documents.value = docs
    folders.value = folderResult.data
    folderError.value = folderResult.error
    libraries.value = libraryRows.filter(item => item.control_kind)
    if (selectedFolder.value && !folderResult.data.some(item => item.id === selectedFolder.value)) selectedFolder.value = null
    drafts.value = draftResult.data?.items ?? []
    editorAvailable.value = draftResult.data?.editor_available ?? false
    draftError.value = draftResult.error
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

async function moveFile(file: KnowledgeDocument, event: Event): Promise<void> {
  const target = (event.target as HTMLSelectElement).value || null
  folderError.value = ''
  try {
    await moveKnowledgeDocument(file.id, target)
    await load(true)
  } catch (value) {
    folderError.value = value instanceof Error ? value.message : '无法移动文件'
    ;(event.target as HTMLSelectElement).value = file.folder_id ?? ''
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

async function saveParseSettings(): Promise<void> {
  if (parseBusy.value || !kb.value) return
  parseBusy.value = true
  parseError.value = ''
  try {
    kb.value = await saveNativeParseSettings(props.kbId, {
      max_chunk_characters: parseCharacters.value,
      long_span_overlap_characters: parseOverlap.value,
      visual_parse_enabled: visualParseEnabled.value,
      visual_profile_id: visualProfileId.value || null,
    })
    notice.value = '解析策略已保存；新索引和手动重试使用新参数。'
  } catch (value) {
    parseError.value = value instanceof Error ? value.message : '解析策略保存失败'
  } finally {
    parseBusy.value = false
  }
}

async function reparseCurrentDocuments(): Promise<void> {
  if (reparseBusy.value || parseBusy.value || !kb.value) return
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
  workflowTab.value = tab
  selectedFiles.value = []
  query.value = ''
  if (tab === 'logs') void loadEvents(0)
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
  switchTab('working')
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
    openVersion(file.id)
    return
  }
  reviewDocumentId.value = file.id
}

async function submitReview(reviewerId: string): Promise<void> {
  const file = reviewTarget.value
  if (!file || reviewBusy.value) return
  const reassigning = reassignReview.value
  reviewBusy.value = true
  reviewError.value = ''
  try {
    await submitControlledVersion(file.id, reviewerId)
    if (!alive) return
    reviewDocumentId.value = undefined
    notice.value = reassigning ? '已改派审批人。'
      : workflow.value?.settings?.publish_mode === 'direct' ? '已提交待发布。' : '已提交审批。'
    await load()
  } catch (value) {
    if (alive) reviewError.value = value instanceof Error ? value.message : '提交文件流程失败，请重试。'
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
  permissionsOpen.value = false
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
    <header class="document-control__heading">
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
        <RouterLink :to="{ name: 'document-control-inbox' }">我的待办</RouterLink>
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
      v-if="notice"
      class="document-control__notice"
      role="status"
    >
      {{ notice }}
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
      <nav
        v-if="libraries.length > 1"
        class="document-control__explorer-libraries"
        aria-label="受控文件库"
      >
        <h3>受控库</h3>
        <RouterLink
          v-for="library in libraries"
          :key="library.id"
          :to="{ name: 'controlled-library', params: { kbId: library.id } }"
          :aria-current="library.id === kbId ? 'page' : undefined"
        >{{ library.name }} <small>{{ library.control_kind === 'project' ? '项目' : '部门' }}</small></RouterLink>
      </nav>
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
        <RouterLink :to="{ name: 'document-control-inbox' }">我的待办</RouterLink>
        <RouterLink :to="{ path: '/chat', query: { knowledge_base_id: kb.id } }">在此库提问</RouterLink>
        <button
          v-if="canManage"
          type="button"
          :aria-current="workflowTab === 'parsing' ? 'page' : undefined"
          @click="switchTab('parsing')"
        >
          模型与解析
        </button>
        <button
          v-if="canContribute && editorAvailable"
          type="button"
          @click="openDraftForm"
        >
          新建在线文档
        </button>
        <details
          v-if="canManage"
          class="document-control__tree-settings"
          :open="['retrieval', 'release', 'access', 'logs'].includes(workflowTab)"
        >
          <summary>库设置</summary>
          <nav aria-label="知识库配置">
            <button
              type="button"
              @click="switchTab('retrieval')"
            >
              检索与问答
            </button>
            <button
              type="button"
              @click="switchTab('release')"
            >
              发布与审批
            </button>
            <button
              type="button"
              @click="switchTab('access')"
            >
              库权限
            </button>
            <button
              type="button"
              @click="permissionsOpen = true"
            >
              成员与权限
            </button>
            <button
              type="button"
              @click="switchTab('logs')"
            >
              运行日志
            </button>
          </nav>
        </details>
      </div>
    </section>
    <div
      v-if="inFileWorkspace"
      class="document-control__workflow-strip"
      aria-label="受控文件流程"
    >
      <span>草稿</span><span>送审</span><span>审核</span><span>批准</span><span>发布</span><span>版本留痕</span>
    </div>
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
          v-for="filter in ([['all', '全部'], ['review', '待审核'], ['approved', '已批准'], ['published', '已发布'], ['draft', '草稿']] as const)"
          :key="filter[0]"
          type="button"
          :aria-pressed="controlFilter === filter[0]"
          @click="controlFilter = filter[0]; switchTab('current')"
        >
          {{ filter[1] }} <span>{{ controlCounts[filter[0]] }}</span>
        </button>
      </div>
      <div
        v-if="!['retrieval', 'parsing', 'release', 'access', 'logs'].includes(workflowTab)"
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
      v-if="!kb"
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

  <ControlRetrievalTest
    v-if="kb && canManage"
    v-show="workflowTab === 'retrieval'"
    :kb="kb"
    :current-documents="documents"
    @open="openVersion"
  />
  <section
    v-if="kb && canManage && workflowTab === 'parsing'"
    class="document-control__panel document-control__settings"
    aria-label="解析配置"
  >
    <h2>解析与索引</h2>
    <p class="document-control__muted">
      本库在这里选择向量模型、视觉 OCR 模型和分块策略。系统管理员可在
      <RouterLink to="/account/models?section=embedding">模型配置 → 向量模型</RouterLink>
      配置模型服务地址并测试连接。
    </p>
    <p>引擎：{{ kb.engine === 'native' ? '原生文档解析与向量索引' : kb.engine }} · 解析器：{{ kb.parser_id }}</p>
    <p>嵌入模型：{{ kb.embedding_model || '部署配置中的模型' }} <span v-if="kb.embedding_revision">· {{ kb.embedding_revision }}</span></p>
    <p class="document-control__muted">
      原生库按文件格式提取正文。以下设置仅作用于之后的索引；已有索引保持原参数，可在文件详情的分块明细查看。可批量重解析有原件的现行文件，历史版本与待审稿请在文件详情单独重试。解析与索引不影响原件和审批记录。
    </p>
    <KnowledgeVectorRebuildPanel
      v-if="kb.engine === 'native'"
      :kb="kb"
      @updated="load()"
    />
    <form
      class="document-control__folder-form"
      @submit.prevent="saveParseSettings"
    >
      <label>最大分块字符数
        <input
          v-model.number="parseCharacters"
          type="number"
          min="256"
          max="2048"
          required
          :disabled="parseBusy"
        />
      </label>
      <label>长段重叠字符数
        <input
          v-model.number="parseOverlap"
          type="number"
          min="0"
          max="128"
          required
          :disabled="parseBusy"
        />
      </label>
      <label class="document-control__check-setting">
        <input
          v-model="visualParseEnabled"
          type="checkbox"
          :disabled="parseBusy"
        />
        对扫描页和图文混排页启用视觉 OCR
      </label>
      <label>视觉 OCR 模型
        <select
          v-model="visualProfileId"
          :disabled="parseBusy || !visualProfiles.length"
        >
          <option value="">跟随系统默认（{{ visualProfiles.find(item => item.id === visualActiveProfileId)?.model || '当前默认档案' }}）</option>
          <option
            v-for="profile in visualProfiles"
            :key="profile.id"
            :value="profile.id"
            :disabled="!profile.enabled && profile.id !== visualProfileId"
          >
            {{ profile.model }} · {{ profile.revision }}{{ profile.source === 'deployment' ? ' · 部署配置' : '' }}{{ profile.enabled ? '' : ' · 已停用（已绑定文件继续使用）' }}
          </option>
        </select>
      </label>
      <p
        v-if="visualProfilesError"
        role="alert"
      >
        视觉模型档案加载失败：{{ visualProfilesError }}
      </p>
      <p
        v-else-if="!visualProfiles.length"
        class="document-control__muted"
      >
        暂无可选视觉模型档案。请系统管理员前往
        <RouterLink to="/account/models?section=visual">配置视觉解析模型</RouterLink>
        配置并测试视觉解析服务；保存后重新进入本库。
      </p>
      <button
        type="submit"
        :disabled="parseBusy"
      >
        保存解析策略
      </button>
    </form>
    <button
      type="button"
      :disabled="parseBusy || reparseBusy || !documents.length"
      @click="reparseCurrentDocuments"
    >
      {{ reparseBusy ? '正在安排重新解析…' : '重新解析全部现行文件' }}
    </button>
    <p
      v-if="parseError"
      class="document-control__error"
      role="alert"
    >
      {{ parseError }}
    </p>
    <h3>解析失败文件（{{ failedDocuments.length }}）</h3>
    <ul
      v-if="failedDocuments.length"
      class="document-control__receipt-list"
    >
      <li
        v-for="file in failedDocuments"
        :key="file.id"
      >
        <div><strong>{{ file.name }}</strong><small>{{ file.error_message || file.error_code || '解析失败' }}</small></div>
        <button
          type="button"
          @click="openVersion(file.id)"
        >
          查看原文与重试
        </button>
      </li>
    </ul>
    <p
      v-else
      class="document-control__empty"
    >
      当前没有解析失败的可见文件。
    </p>
  </section>
  <section
    v-if="kb && canManage && workflowTab === 'access'"
    class="document-control__panel document-control__settings"
    aria-label="权限设置"
  >
    <h2>库与文件权限</h2>
    <p>库权限决定成员能否读取、编制、审核、发行与管理。文件可以在库权限之内进一步指定读者。</p>
    <p class="document-control__muted">
      目录只负责归档，不改变库角色或文件读者名单。文件读取权限请在文件行中设置。
    </p>
    <button
      type="button"
      class="document-control__primary"
      @click="permissionsOpen = true"
    >
      管理成员与库权限
    </button>
  </section>
  <ControlWorkflowSettings
    v-if="kb && canManage && workflowTab === 'release'"
    :reviewers="workflow?.reviewers ?? []"
    :members="workflow?.members ?? []"
    :initial="workflow?.settings"
    :busy="controlSettingsBusy"
    @save="saveControlSettings"
  />
  <p
    v-if="controlSettingsError && workflowTab === 'release'"
    class="document-control__error"
    role="alert"
  >
    {{ controlSettingsError }}
  </p>
  <section
    v-if="kb && canManage && workflowTab === 'logs'"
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
          <span>已签 {{ issue.recipients.filter(item => item.acknowledged_at).length }} / {{ issue.recipients.length }}</span>
        </summary>
        <ul class="document-control__receipt-list">
          <li
            v-for="recipient in issue.recipients"
            :key="recipient.user_id"
          >
            <strong>{{ recipient.display_name }}</strong>
            <span>{{ recipient.acknowledged_at ? `签收于 ${timeLabel(recipient.acknowledged_at)}` : '待签收' }}</span>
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
              文控状态
            </th>
            <th scope="col">
              版本
            </th>
            <th scope="col">
              责任部门
            </th>
            <th scope="col">
              知识能力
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
              >{{ listRevisionLabels[listRevisionStatus(file)] }}</span>
            </td>
            <td>V{{ file.version_number ?? 1 }}</td>
            <td>{{ kb?.control_owner || '未设置' }}</td>
            <td>
              <span
                v-if="file.original_available === false"
                class="document-control__parse-stage"
                data-status="failed"
              >原件保存失败</span>
              <span
                v-else-if="controlCategory(file) !== 'published' && file.status !== 'failed'"
                class="document-control__muted"
              >发布后检索</span>
              <span
                v-else
                class="document-control__parse-stage"
                :data-status="file.status"
              >{{ parseStage(file) }}</span>
              <small
                v-if="file.status === 'failed'"
                class="document-control__file-meta"
              >原文可查看</small>
              <small
                v-if="controlCategory(file) === 'published' && documentProcessing(file.status)"
                class="document-control__meta"
              >{{ progressLabel(file.progress) }}</small>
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
                <details
                  v-if="canManage || canSubmitReview(file)"
                  class="document-control__row-more"
                >
                  <summary :aria-label="`${file.name} 更多操作`">
                    ···
                  </summary>
                  <div>
                    <button
                      v-if="canManage && kb?.visibility === 'workspace' && file.original_available && auth.session?.user.id"
                      type="button"
                      @click="readersDocument = file"
                    >
                      读取权限
                    </button>
                    <button
                      v-if="canSubmitReview(file)"
                      type="button"
                      class="document-control__primary"
                      :disabled="reviewBusy || loading"
                      @click="openReview(file)"
                    >
                      {{ submitActionLabel(file) }}
                    </button>
                    <label
                      v-if="canManage"
                      class="document-control__move"
                    >目录
                      <select
                        :value="file.folder_id ?? ''"
                        :aria-label="`移动 ${file.name} 到目录`"
                        @change="moveFile(file, $event)"
                      >
                        <option value="">根目录</option>
                        <option
                          v-for="entry in visibleFolders"
                          :key="entry.folder.id"
                          :value="entry.folder.id"
                        >{{ '—'.repeat(entry.depth) }}{{ entry.folder.name }}</option>
                      </select>
                    </label>
                  </div>
                </details>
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
      <span>{{ scopedDocuments.length }} 份文件 · {{ controlCounts.review }} 份待审核</span>
      <span>上传保存原文；发布后生成检索分块</span>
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
    @close="reviewDocumentId = undefined"
  >
    <p class="document-control__review-target">
      <strong>{{ reviewTarget.name }}</strong>
      <span class="document-control__badge">V{{ reviewTarget.version_number ?? 1 }}</span>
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
  <ControlLibraryAccess
    v-if="permissionsOpen"
    :kb-id="kbId"
    @close="permissionsOpen = false"
    @saved="permissionsSaved"
    @editing-changed="load(true)"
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
