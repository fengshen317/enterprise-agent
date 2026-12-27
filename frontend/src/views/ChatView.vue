<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { ApiError } from '../api/client'
import { listProjects } from '../api/conversationLibrary'
import type { BrowserResult } from '../api/browser'
import { listAgents, type Agent } from '../api/agents'
import type { Approval } from '../api/approvals'
import ChatDialog from '../components/chat/ChatDialog.vue'
import ChatMemoryDialog from '../components/chat/ChatMemoryDialog.vue'
import { useChatMemory } from '../components/chat/useChatMemory'
import NavigationIcon from '../components/NavigationIcon.vue'
import { useComposerOptions } from '../components/chat/useComposerOptions'
import AgentSelector from '../components/chat/AgentSelector.vue'
import AnswerMessage from '../components/chat/AnswerMessage.vue'
import ApprovalCard from '../components/chat/ApprovalCard.vue'
import CapabilityDrawer from '../components/chat/CapabilityDrawer.vue'
import ChatComposer from '../components/chat/ChatComposer.vue'
import ChatPendingWork from '../components/chat/ChatPendingWork.vue'
import ChatWorkProgress from '../components/chat/ChatWorkProgress.vue'
import { useChatWork } from '../components/chat/useChatWork'
import BrowserReadPanel from '../components/chat/BrowserReadPanel.vue'
import ConnectorConfigDialog from './connectors/ConnectorConfigDialog.vue'
import ChatFileCard from '../components/chat/ChatFileCard.vue'
import type { SourceChunk } from '../components/chat/ChunkSourceCard.vue'
import SourceDrawer from '../components/chat/SourceDrawer.vue'
import QuestionMessage from '../components/chat/QuestionMessage.vue'
import AnswerSelection from '../components/chat/AnswerSelection.vue'
import { buildReplyEntries } from '../utils/replyThreads'
import { bindConversationAgent, cancelRun, clarificationTextLimit, conversationPageSize, createConversation, createRun, createRunWithFiles, getMessages, getRun, isActive, listConversations, watchRun, type ClarificationAnswer, type Conversation, type Message, type Run, type Snapshot } from '../api/chat'
import { isWaitingForChatWorkCard, retryChatWork, type ChatWork } from '../api/chatWork'
import { attachmentAccept, attachmentOnlyQuestion, chatAttachmentUrl, isAttachmentImage, maxAttachmentBytes, maxAttachmentCount, maxTotalAttachmentBytes, type ChatAttachment } from '../api/chatAttachments'
import { getMaterial, materialFileUrl } from '../api/materials'
import { getKnowledgeBase, listAllKnowledgeBases, type KnowledgeBase } from '../api/knowledge'
import { useAuthStore } from '../stores/auth'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const conversations = ref<Conversation[]>([])
const historyFailed = ref(false)
const historyLoading = ref(false)
let historyRevision = 0
const agents = ref<Agent[]>([])
const messages = ref<Message[]>([])
const replyEntries = computed(() => buildReplyEntries(messages.value))
const input = ref('')
interface DraftFile { key: string; filename: string; size: number; preview?: string; file?: File; savedId?: string }
const fileDraft = shallowRef<DraftFile[]>([])
const draftFileIds = computed(() => new Set(fileDraft.value.flatMap(item => item.savedId ? [item.savedId] : [])))
const fileDrafts = new Map<string, DraftFile[]>()
const fileExtensions = new Set(attachmentAccept.split(','))
const run = ref<Run | null>(null)
const approval = ref<Approval | null>(null)
const selectedAgentId = ref<string | null>(null)
const drawerOpen = ref(false)
const mailDialogOpen = ref(false)
const browserPanelOpen = ref(false)
const meetingQuestion = '请在我的 QQ 邮箱里找到最近一封项目会议通知，读取正文并告诉我会议时间。'
const loading = ref(false)
const submitting = ref(false)
const stopping = ref(false)
const switchingAgent = ref(false)
const error = ref('')
const connection = ref('')
const knowledgeId = computed(() => typeof route.query.knowledge_base_id === 'string' ? route.query.knowledge_base_id : '')
const knowledge = ref<KnowledgeBase>()
const knowledgeError = ref('')
const knowledgeOptions = ref<KnowledgeBase[]>([])
const knowledgeOptionsState = ref<'loading' | 'ready' | 'disabled' | 'error'>('loading')
let knowledgeRequest = 0
const more = ref(false)
const transcript = ref<HTMLElement | null>(null)
const readingEarlier = ref(false)
const followThreshold = 72
const composer = ref<InstanceType<typeof ChatComposer> | null>(null)
const currentId = computed(() => typeof route.params.conversationId === 'string' ? route.params.conversationId : '')
const home = computed(() => !currentId.value)
const newProjectId = computed(() => home.value && typeof route.query.project_id === 'string' ? route.query.project_id : undefined)
const loadedProject = ref<{ id: string; name: string }>()
const newProjectName = ref('')
const chatProject = computed(() => newProjectId.value
  ? { id: newProjectId.value, name: newProjectName.value || '项目对话' } : loadedProject.value)
const draftScope = computed(() => auth.session?.user.id && auth.selectedWorkspaceId
  ? [auth.session.user.id, auth.selectedWorkspaceId] : null)
const draftKey = computed(() => getDraftKey(currentId.value))
const fileDraftKey = computed(() => draftKey.value || currentId.value)
const controls = reactive(useComposerOptions(currentId, fileDraftKey, selectedAgentId, input))
const dialog = ref<'models' | 'usage' | 'history' | 'pending-work' | 'knowledge' | null>(null)
const headerTarget = ref<HTMLElement | null>(null)
const newChatTarget = ref<HTMLElement | null>(null)
onMounted(() => {
  headerTarget.value = document.getElementById('chat-agent-target')
  newChatTarget.value = document.getElementById('chat-new-target')
})
const memoryScope = computed(() => JSON.stringify([draftScope.value, currentId.value, newProjectId.value]))
const memory = reactive(useChatMemory(memoryScope, input, () => writeDraft('')))
const meterStyle = computed(() => ({
  '--fill': Math.min(100, controls.percent ?? 0) + '%',
  '--meter-color': (controls.percent ?? 0) >= 90 ? '#a64831' : (controls.percent ?? 0) >= 75 ? '#9c722a' : '#477052',
}))
const sendModeKey = computed(() => auth.session?.user.id ? 'ea-chat-send-mode:' + auth.session.user.id : '')
const sendMode = ref<'enter' | 'modifier'>('enter')
const draftFallback = new Map<string, string>()
const active = computed(() => run.value !== null && isActive(run.value))
const work = useChatWork(computed(() => draftScope.value ? JSON.stringify(draftScope.value) : ''), currentId, active)
const { items: currentWork, error: currentWorkError } = work.current
const { items: pendingWork, loading: pendingWorkLoading, error: pendingWorkError } = work.pending
const selectedWorkId = computed(() => typeof route.query.work === 'string' ? route.query.work : '')
const focusedWorkId = ref('')
const retryingWorkId = ref('')
const workEntries = computed(() => {
  const messagesByRun = new Map<string, Message>()
  for (const { message, priorRuns } of replyEntries.value) {
    for (const previous of priorRuns) messagesByRun.set(previous.runId, message)
    if (message.run_id) messagesByRun.set(message.run_id, message)
  }
  const byMessage = new Map<string, ChatWork[]>()
  const byTask = new Map<string, Message>()
  for (const task of currentWork.value) {
    if (task.conversation_id !== currentId.value) continue
    const message = messagesByRun.get(task.run_id) ?? messagesByRun.get(task.id)
    if (!message) continue
    const tasks = byMessage.get(message.id) ?? []
    tasks.push(task)
    byMessage.set(message.id, tasks)
    byTask.set(task.id, message)
  }
  return { byMessage, byTask }
})
const selectedWorkMessage = computed(() => workEntries.value.byTask.get(selectedWorkId.value)?.id)
const loadedTitle = ref('')
const defaultTitleLimit = 40
const title = computed(() => conversations.value.find(item => item.id === currentId.value)?.title || loadedTitle.value || '新对话')
const displayTitle = computed(() => {
  // 默认标题来自首问的固定长度截取。屏幕上优先显示完整的第一句，保留用户主动命名的标题。
  const first = messages.value[0]
  if (first?.role !== 'user' || Array.from(title.value).length !== defaultTitleLimit
    || !first.content.startsWith(title.value) || title.value === first.content) return title.value
  const sentence = title.value.match(/^.{4,}?[？?。]/u)?.[0]
  return sentence || title.value + '…'
})
const pendingQuestion = computed(() => {
  const latest = messages.value.at(-1)?.clarification
  return latest?.status === 'pending' ? latest : null
})
const newTopic = ref(false)
const waitingBrowserTask = computed(() => Boolean(pendingQuestion.value?.browser_task_id && !newTopic.value))
const historyActionDisabled = computed(() => loading.value || submitting.value || switchingAgent.value
  || controls.compressing || active.value || stopping.value || !!pendingQuestion.value || approval.value?.status === 'pending')
const questions = computed(() => new Map(messages.value.filter(item => item.role === 'user').map(item => [item.sequence, item])))
interface HistoryAction { question: Message; text: string; regenerateFrom?: string }
watch(() => pendingQuestion.value?.id, () => { newTopic.value = false })
const currentAgent = computed(() => agents.value.find(item => item.id === selectedAgentId.value) ?? null)
const retryable = computed(() => run.value?.status === 'failed' || run.value?.status === 'cancelled')
const prompts = computed(() => currentAgent.value?.starter_prompts.length
  ? currentAgent.value.starter_prompts
  : [controls.options?.knowledge_available === false ? '整理成表格' : '检索知识库', '查看运行情况', '总结一份材料'])
const statuses: Record<string, string> = { pending: '等待生成', running: '正在生成', completed: '已完成', failed: '生成失败', cancelled: '已停止' }
let dispose: (() => void) | null = null
let revision = 0
let reconnectAttempt = 0
let pending: { conversationId: string; content: string; fileKeys: string; answerKey: string; key: string } | null = null
let alive = true

function promptDraft(prompt: string): void {
  const defaults: Record<string, string> = {
    检索知识库: '请检索知识库中的差旅报销规范，并标明来源。',
    整理成表格: '请把以下内容整理成表格，保留原始数值和单位，并概括主要差异。\n\n',
    查看运行情况: '请汇总近七天的运行情况，并列出需要关注的异常。',
    总结一份材料: '请总结我附上的材料，列出关键结论和待办事项。',
  }
  usePrompt(defaults[prompt] ?? prompt)
}
function formatTime(stamp: string): string {
  const date = new Date(stamp)
  if (!Number.isFinite(date.getTime())) return ''
  if (date.toDateString() === new Date().toDateString()) return '今天 ' + date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
  return date.toLocaleDateString('zh-CN', { month: 'short', day: 'numeric' })
}
function getDraftKey(id: string): string {
  const target = !id && newProjectId.value ? 'project:' + newProjectId.value : id
  return draftScope.value ? 'ea-chat-draft:' + JSON.stringify([...draftScope.value, target]) : ''
}

function getDraft(key: string): string {
  if (!key) return ''
  const fallback = draftFallback.get(key)
  if (fallback !== undefined) return fallback
  try { return sessionStorage.getItem(key) ?? '' }
  catch { return '' }
}

function writeDraft(value: string, key = draftKey.value): void {
  if (key === draftKey.value) input.value = value
  if (!key) return
  try {
    if (value) sessionStorage.setItem(key, value)
    else sessionStorage.removeItem(key)
    draftFallback.delete(key)
  } catch { draftFallback.set(key, value) }
}

function writeFileDraft(items: DraftFile[], key = fileDraftKey.value): void {
  if (key === fileDraftKey.value) fileDraft.value = items
  if (items.length) fileDrafts.set(key, items)
  else fileDrafts.delete(key)
}

function releaseFile(item: DraftFile): void {
  if (item.file && item.preview) URL.revokeObjectURL(item.preview)
}

function fitsFileDraft(size: number, items: DraftFile[]): boolean {
  if (items.length < maxAttachmentCount && items.reduce((total, item) => total + item.size, size) <= maxTotalAttachmentBytes) return true
  error.value = '每条消息最多 4 个附件，合计最多 16 MB'
  return false
}

function addFiles(files: File[]): void {
  if (submitting.value || loading.value) return
  if (knowledge.value?.control_kind) {
    error.value = '受控库问答不支持会话附件，请先将文件按版本流程上传至知识库。'
    return
  }
  error.value = ''
  const items = [...fileDraft.value]
  for (const file of files) {
    const extension = file.name.slice(file.name.lastIndexOf('.')).toLowerCase()
    if (!fileExtensions.has(extension)) { error.value = `暂不支持「${file.name}」的格式`; continue }
    if (!file.size || file.size > maxAttachmentBytes) { error.value = '附件不能为空，单个文件最多 8 MB'; continue }
    if (!fitsFileDraft(file.size, items)) break
    if (items.some(item => item.file?.name === file.name && item.size === file.size
      && item.file.lastModified === file.lastModified)) continue
    const preview = isAttachmentImage(file.type) && typeof URL.createObjectURL === 'function'
      ? URL.createObjectURL(file) : undefined
    items.push({ key: crypto.randomUUID(), filename: file.name, size: file.size, file, preview })
  }
  writeFileDraft(items)
}

function removeFile(item: DraftFile): void {
  if (submitting.value) return
  releaseFile(item)
  writeFileDraft(fileDraft.value.filter(entry => entry.key !== item.key))
}

function reuseFile(item: ChatAttachment, conversationId?: string): void {
  if (submitting.value || (conversationId !== undefined && currentId.value !== conversationId)
    || fileDraft.value.some(entry => entry.savedId === item.id)) return
  if (!fitsFileDraft(item.size_bytes, fileDraft.value)) return
  error.value = ''
  writeFileDraft([...fileDraft.value, {
    key: item.id, savedId: item.id, filename: item.filename, size: item.size_bytes,
    preview: isAttachmentImage(item.media_type) ? materialFileUrl(item.id) : undefined,
  }])
}

function setSendMode(mode: 'enter' | 'modifier'): void {
  sendMode.value = mode
  if (!sendModeKey.value) return
  try { localStorage.setItem(sendModeKey.value, mode) } catch { return }
}

function showError(value: unknown): void {
  error.value = value instanceof Error ? value.message : '操作失败，请重试'
  if (value instanceof ApiError && value.requestId) error.value += ' · 请求标识：' + value.requestId
}
function selectModel(key: string): void {
  // 接续询问时，显式选择默认模型要覆盖原运行中的选择。
  const model = key === controls.defaultModel && !pendingQuestion.value ? undefined : key
  controls.save({ ...controls.selection, model })
  dialog.value = null
}
async function refreshList(append = false): Promise<void> {
  const key = draftScope.value?.join(':')
  const token = ++historyRevision
  const current = () => alive && token === historyRevision && key === draftScope.value?.join(':')
  historyLoading.value = true
  historyFailed.value = false
  try {
    const items = await listConversations(append ? conversations.value.length : 0, 'active')
    if (!current()) return
    conversations.value = append ? [...conversations.value, ...items] : items
    more.value = items.length === conversationPageSize
  } catch {
    // 历史列表刷新失败不能让已成功发送的问题显示为发送失败。
    if (current()) historyFailed.value = true
  } finally {
    if (token === historyRevision) historyLoading.value = false
  }
}
function rememberedAgent(): string | null {
  try {
    const saved = sessionStorage.getItem('ea-last-agent:' + JSON.stringify(draftScope.value))
    return agents.value.some(item => item.id === saved && item.status === 'active') ? saved : null
  } catch { return null }
}
async function loadAgents(): Promise<void> {
  try {
    const all: Agent[] = []
    for (;;) {
      const page = await listAgents(all.length)
      if (!alive) return
      all.push(...page)
      if (page.length < 50) break
    }
    agents.value = all.filter(item => item.status === 'active' || item.id === selectedAgentId.value)
    if (!currentId.value && !route.query.agent) selectedAgentId.value = rememberedAgent()
  } catch (value) { showError(value) }
}
async function switchAgent(value: string | null): Promise<void> {
  if (active.value || loading.value || submitting.value || switchingAgent.value) return
  if (!currentId.value) {
    selectedAgentId.value = value
    if (value) sessionStorage.setItem('ea-last-agent:' + JSON.stringify(draftScope.value), value)
    else sessionStorage.removeItem('ea-last-agent:' + JSON.stringify(draftScope.value))
    return
  }
  if (selectedAgentId.value === value) return
  if (messages.value.length && !confirm('切换后仅影响后续回答，已有消息保留。继续切换？')) return
  const id = currentId.value
  switchingAgent.value = true
  try {
    const conversation = await bindConversationAgent(id, value)
    if (!alive) return
    const index = conversations.value.findIndex(item => item.id === conversation.id)
    if (index >= 0) conversations.value[index] = conversation
    if (id !== currentId.value) return
    selectedAgentId.value = value
    if (value) sessionStorage.setItem('ea-last-agent:' + JSON.stringify(draftScope.value), value)
    else sessionStorage.removeItem('ea-last-agent:' + JSON.stringify(draftScope.value))
  } catch (value) { if (alive && id === currentId.value) showError(value) }
  finally { switchingAgent.value = false }
}
async function applyDecision(updated: Approval): Promise<void> {
  if (run.value?.id !== updated.run_id || approval.value?.id !== updated.id) return
  approval.value = updated
  await reconnect()
}
function usePrompt(text: string): void {
  writeDraft(text)
  void composer.value?.focus()
}
async function resumeMailQuestion(): Promise<void> {
  mailDialogOpen.value = false
  if (!input.value.trim()) writeDraft(meetingQuestion)
  await nextTick()
  void composer.value?.focus()
}
function insertBrowserResult(result: BrowserResult): boolean {
  // 页面文字来自外部站点，草稿只引用服务端保存的结果编号。
  const reference = '（浏览器结果编号：' + result.id + '）'
  if (input.value.includes(reference)) return true
  const wasEmpty = !input.value.trim()
  const added = composer.value?.appendDraft('请读取浏览器结果并概括表格内容' + reference) ?? false
  if (added && wasEmpty && pendingQuestion.value) newTopic.value = true
  return added
}
function closeBrowserPanel(): void {
  browserPanelOpen.value = false
  void composer.value?.focus()
}
const sourceSelection = ref<{ chunks: SourceChunk[]; index: number | null } | null>(null)
let sourceTrigger: HTMLElement | null = null
function closeSources(restoreFocus = true): void {
  sourceSelection.value = null
  if (restoreFocus && sourceTrigger?.isConnected) sourceTrigger.focus({ preventScroll: true })
  sourceTrigger = null
}
function openSources(chunks: SourceChunk[], index: number | null, trigger: HTMLElement): void {
  drawerOpen.value = false
  sourceTrigger = trigger
  sourceSelection.value = { chunks, index }
}
function toggleCapabilities(): void {
  closeSources(false)
  drawerOpen.value = !drawerOpen.value
}
function quoteSelection(text: string): void {
  if (historyActionDisabled.value) return
  const prompt = '> ' + text.replaceAll('\n', '\n> ') + '\n\n' + input.value
  if (prompt.length > (knowledge.value?.control_kind ? 2000 : 20_000)) {
    error.value = '选中的文字和草稿合计过长，请缩短选区后重试。'
    return
  }
  usePrompt(prompt)
}
function locateOriginal(id: string): void {
  const entry = document.getElementById('reply-' + id)
  if (!entry || !transcript.value?.contains(entry)) return
  entry.scrollIntoView?.({ block: 'start' })
  entry.focus({ preventScroll: true })
}
function regenerate(message: Message): void {
  const question = questions.value.get(message.execution?.input_sequence ?? -1)
  if (!question || !message.run_id || !message.can_regenerate || historyActionDisabled.value) return
  void send(undefined, { question, text: question.content, regenerateFrom: message.run_id })
}
function followUp(message: Message): void {
  if (input.value.trim() || loading.value || submitting.value || switchingAgent.value) return
  const context = message.content.trim() || message.reports?.map(report => report.title).join('、') || ''
  const excerpt = context.replace(/\s+/g, ' ').trim()
  const limit = 180
  if (!excerpt) return
  usePrompt('关于这条回答「' + excerpt.slice(0, limit) + (excerpt.length > limit ? '…' : '') + '」，我想追问：')
}
function hasWorkActionCard(task: ChatWork, message: Message): boolean {
  return isWaitingForChatWorkCard(task.status) && task.run_id === message.run_id
    && message.clarification?.status === 'pending' && message.clarification.id === pendingQuestion.value?.id
}
function focusWork(taskId: string): void {
  const task = currentWork.value.find(item => item.id === taskId)
  const message = workEntries.value.byTask.get(taskId)
  if (!task || !message) return
  const actionCard = hasWorkActionCard(task, message)
  if (actionCard) newTopic.value = false
  const progress = document.getElementById('work-progress-' + taskId)
  const target = (actionCard && document.getElementById('work-action-' + message.id)) || progress
  if (!target || !transcript.value?.contains(target)) return
  for (let parent = target.parentElement; parent && parent !== transcript.value; parent = parent.parentElement) {
    if (parent instanceof HTMLDetailsElement) parent.open = true
  }
  target.scrollIntoView?.({ block: 'nearest' })
  target.focus({ preventScroll: true })
  focusedWorkId.value = taskId
}
function openPendingWork(): void {
  dialog.value = 'pending-work'
  void work.pending.refresh()
}
async function selectPendingWork(task: ChatWork): Promise<void> {
  dialog.value = null
  if (task.conversation_id !== currentId.value) return
  void work.current.refresh()
  if (task.id !== selectedWorkId.value) return
  await nextTick()
  focusWork(task.id)
}
function trackScroll(): void {
  const el = transcript.value
  if (el) readingEarlier.value = el.scrollHeight - el.clientHeight - el.scrollTop > followThreshold
}
async function scrollToEnd(): Promise<void> {
  await nextTick()
  if (!transcript.value || sourceSelection.value) return
  readingEarlier.value = false
  transcript.value.scrollTop = transcript.value.scrollHeight
}
function applySnapshot(snapshot: Snapshot): void {
  if (snapshot.run.conversation_id !== currentId.value) return
  const previousActive = active.value
  run.value = snapshot.run
  connection.value = ''
  approval.value = snapshot.approval ?? null
  const index = messages.value.findIndex(item => item.id === snapshot.message.id)
  if (index < 0) messages.value.push(snapshot.message)
  else {
    // 报表一旦挂到消息上就会保留，较早的快照可能尚未携带这份引用。
    const reports = new Map(messages.value[index]?.reports?.map(report => [report.id, report]))
    for (const report of snapshot.message.reports ?? []) reports.set(report.id, report)
    const previous = messages.value[index]
    messages.value[index] = {
      ...previous, ...snapshot.message,
      agent_name: snapshot.message.agent_name || previous?.agent_name,
      model: snapshot.message.model || previous?.model || snapshot.run.model,
      reports: [...reports.values()],
    }
  }
  if (!isActive(snapshot.run)) {
    dispose?.(); dispose = null
    void refreshList().catch(showError)
    if (previousActive || submitting.value) void controls.refreshUsage()
  }
  // 用户上滑回看时保留阅读位置，靠近末尾才继续跟随流式正文。
  if (!readingEarlier.value) void scrollToEnd()
}
async function restoreSubmittedRun(snapshot: Snapshot): Promise<void> {
  // 历史加载已恢复最新正文及订阅，只在历史缺少本轮时使用提交回执。
  const latest = messages.value.find(message => message.run_id && message.run_id === run.value?.id)
  if (latest && latest.sequence >= snapshot.message.sequence) return
  applySnapshot(snapshot)
  if (isActive(snapshot.run)) await reconnect()
}
async function reconnect(): Promise<void> {
  if (!run.value || !active.value) return
  const id = run.value.id
  const context = revision
  const attempt = ++reconnectAttempt
  // 断线查询可能晚于停止、切换会话或下一次重连返回。
  const isCurrent = () => alive && revision === context && reconnectAttempt === attempt && run.value?.id === id && active.value
  dispose?.(); dispose = null
  try {
    const snapshot = await getRun(id)
    if (!isCurrent()) return
    applySnapshot(snapshot)
    if (isActive(snapshot.run)) {
      dispose = watchRun(id, applySnapshot, message => { connection.value = message })
    }
  } catch (value) {
    if (isCurrent()) connection.value = value instanceof Error ? value.message : '未能恢复回答，请重新连接'
  }
}
async function loadConversation(): Promise<void> {
  const token = ++revision
  readingEarlier.value = false
  closeSources(false)
  dispose?.(); dispose = null
  run.value = null; approval.value = null; messages.value = []; error.value = ''; connection.value = ''; pending = null
  const currentConversation = conversations.value.find(item => item.id === currentId.value)
  if (currentId.value) selectedAgentId.value = currentConversation?.agent_profile_id ?? null
  loadedTitle.value = ''
  loadedProject.value = undefined
  if (!currentId.value) { selectedAgentId.value = rememberedAgent(); loading.value = false; return }
  const id = currentId.value
  loading.value = true
  try {
    let after = 0
    while (alive && token === revision) {
      const page = await getMessages(id, after)
      if (!alive || token !== revision) return
      if (page.title) loadedTitle.value = page.title
      loadedProject.value = page.project_id ? { id: page.project_id, name: page.project_name || '项目对话' } : undefined
      if (page.agent_profile_id !== undefined) selectedAgentId.value = page.agent_profile_id
      messages.value.push(...page.items)
      if (!page.has_more) {
        if (page.active_run_id) {
          const snapshot = await getRun(page.active_run_id)
          if (token !== revision || !alive) return
          applySnapshot(snapshot)
          if (isActive(snapshot.run)) dispose = watchRun(snapshot.run.id, applySnapshot, message => { connection.value = message })
        } else {
          const latest = [...messages.value].reverse().find(item => item.run_id)
          if (latest?.run_id) {
            const snapshot = await getRun(latest.run_id)
            if (token === revision && alive) applySnapshot(snapshot)
          }
        }
        break
      }
      const last = page.items.at(-1)
      if (!last || last.sequence <= after) throw new Error('历史消息分页异常')
      after = last.sequence
    }
    if (token === revision) await scrollToEnd()
  } catch (value) { if (token === revision && alive) showError(value) }
  finally { if (token === revision && alive) loading.value = false }
}
function sendDraft(): void {
  if (!historyActionDisabled.value && !fileDraft.value.length && !knowledge.value?.control_kind && memory.propose()) return
  void send()
}
async function send(cardAnswer?: ClarificationAnswer, action?: HistoryAction): Promise<void> {
  if (action && (historyActionDisabled.value || action.question.conversation_id !== currentId.value || !action.text.trim())) return
  if (cardAnswer && cardAnswer.question_id !== pendingQuestion.value?.id) return
  if (knowledgeId.value && (knowledge.value?.id !== knowledgeId.value || knowledge.value.status !== 'ready')) return
  if (submitting.value || loading.value || stopping.value || switchingAgent.value || active.value
    || (!action && !cardAnswer && (waitingBrowserTask.value || (!input.value.trim() && !fileDraft.value.length) || input.value === '/'))) return
  const original = action?.text ?? input.value
  const content = cardAnswer ? [...cardAnswer.selected_options, cardAnswer.text].filter(Boolean).join('\n')
    : original.trim() ? original : attachmentOnlyQuestion
  const answer = cardAnswer ?? (pendingQuestion.value && !newTopic.value
    ? { question_id: pendingQuestion.value.id, selected_options: [], text: content.trim() } : undefined)
  if (answer && answer.text.length > clarificationTextLimit) {
    error.value = '补充回答最多 ' + clarificationTextLimit + ' 字'
    return
  }
  submitting.value = true; error.value = ''; connection.value = ''
  // 卡片有自己的输入区，同时存在的聊天草稿和待发附件应当保留。
  const attachments: DraftFile[] = action ? (action.question.attachments ?? []).map(file => ({
    key: file.id, savedId: file.id, filename: file.filename, size: file.size_bytes,
  })) : cardAnswer ? [] : fileDraft.value
  if (knowledge.value?.control_kind && attachments.length) {
    error.value = '受控库问答不支持会话附件，请先移除附件。'
    submitting.value = false
    return
  }
  const memoryForTurn = action?.regenerateFrom || knowledge.value?.control_kind ? undefined : memory.state.choice
  const answerKey = JSON.stringify([answer, action?.question.id, action?.regenerateFrom, memoryForTurn])
  const selection = controls.payload()
  const choices = action?.regenerateFrom ? (selection.model ? { model: selection.model } : {}) : {
    ...(!knowledge.value?.control_kind ? (cardAnswer ? (selection.model ? { model: selection.model } : {}) : selection) : {}),
    ...(knowledgeId.value ? { knowledge_base_id: knowledgeId.value } : {}),
  }
  const hasChoices = Object.keys(choices).length > 0
  const fileKeys = JSON.stringify([attachments.map(item => item.key), choices])
  let submissionKey = draftKey.value
  let uploadKey = fileDraftKey.value
  let id = currentId.value
  try {
    if (!id) {
      const projectId = newProjectId.value
      const conversation = await createConversation('新对话', selectedAgentId.value, projectId ?? null)
      if (!alive || id !== currentId.value || submissionKey !== draftKey.value || newProjectId.value !== projectId) return
      conversations.value.unshift(conversation)
      const nextKey = getDraftKey(conversation.id)
      if (await router.replace({ path: '/chat/' + conversation.id, query: { knowledge_base_id: choices.knowledge_base_id } })
        || !alive || currentId.value !== conversation.id || draftKey.value !== nextKey) return
      controls.save(selection)
      // 从项目首页迁入新对话时，即便后续请求超时，重试也要保留本轮排除项。
      memory.state.choice = memoryForTurn
      controls.save({}, 'ea-chat-selection:' + uploadKey)
      writeDraft(original, nextKey)
      if (submissionKey && submissionKey !== nextKey) writeDraft('', submissionKey)
      submissionKey = nextKey
      const migratedUploadKey = nextKey || conversation.id
      writeFileDraft(attachments, migratedUploadKey)
      if (uploadKey !== migratedUploadKey) writeFileDraft([], uploadKey)
      uploadKey = migratedUploadKey
      id = conversation.id
      // 等路由触发的历史加载完成，再向该对话提交，避免旧请求覆盖新消息。
      await nextTick()
      while (loading.value && alive && currentId.value === id && draftKey.value === submissionKey) {
        await new Promise(resolve => setTimeout(resolve, 20))
      }
    }
    if (!alive || currentId.value !== id || draftKey.value !== submissionKey) return
    if (!pending || pending.conversationId !== id || pending.content !== content || pending.fileKeys !== fileKeys || pending.answerKey !== answerKey) {
      pending = { conversationId: id, content, fileKeys, answerKey, key: crypto.randomUUID() }
    }
    const attempt = pending
    const files = attachments.flatMap(item => item.file ? [item.file] : [])
    const refs = attachments.flatMap(item => item.savedId ? [item.savedId] : [])
    const selected = hasChoices ? choices : undefined
    const runOptions: [selection?: typeof choices, clarification?: ClarificationAnswer] =
      answer ? [selected, answer] : selected ? [selected] : []
    let snapshot: Snapshot
    if (action?.regenerateFrom) {
      snapshot = await createRun(id, content, attempt.key, refs, selected, undefined, action.regenerateFrom)
    } else if (files.length) {
      snapshot = memoryForTurn
        ? await createRunWithFiles(id, content, attempt.key, files, refs, selected, answer, memoryForTurn)
        : await createRunWithFiles(id, content, attempt.key, files, refs, ...runOptions)
    } else if (memoryForTurn) {
      snapshot = await createRun(id, content, attempt.key, refs, selected, answer, undefined, memoryForTurn)
    } else {
      snapshot = refs.length || runOptions.length ? await createRun(id, content, attempt.key, refs, ...runOptions)
        : await createRun(id, content, attempt.key)
    }
    if (memoryForTurn && memory.state.choice === memoryForTurn && currentId.value === id && draftKey.value === submissionKey) {
      memory.state.choice = undefined
    }
    // 首次发送成功才会生成标题，在这里刷新可避免侧栏一直留着“新对话”。
    if (snapshot.message.sequence === 2) window.dispatchEvent(new Event('conversation-library-changed'))
    if (!action && !cardAnswer && alive && currentId.value === id && draftKey.value === submissionKey) {
      controls.save(choices.model ? { model: choices.model } : {})
    }
    if (pending === attempt) pending = null
    if (!action && !cardAnswer && (submissionKey ? getDraft(submissionKey) === original : currentId.value === id && input.value === original)) writeDraft('', submissionKey)
    if (alive && fileDrafts.get(uploadKey) === attachments) {
      attachments.forEach(releaseFile)
      writeFileDraft([], uploadKey)
    }
    if (currentId.value === id && draftKey.value === submissionKey && alive) {
      await loadConversation()
      if (!alive || currentId.value !== id || draftKey.value !== submissionKey) return
      await restoreSubmittedRun(snapshot)
      await refreshList()
    }
  } catch (value) {
    if (alive && currentId.value === id && draftKey.value === submissionKey) {
      // 另一标签页可能已消费该询问，重新读取服务端状态后再允许继续操作。
      if (answer && value instanceof ApiError && value.status === 409) await loadConversation()
      if (alive && currentId.value === id && draftKey.value === submissionKey) showError(value)
    }
  }
  finally { submitting.value = false }
}
async function stop(): Promise<boolean> {
  const target = run.value
  if (!target || !active.value || stopping.value) return false
  const context = draftKey.value
  stopping.value = true; error.value = ''
  try {
    const snapshot = await cancelRun(target.id)
    if (!alive || draftKey.value !== context || run.value?.id !== target.id) return false
    applySnapshot(snapshot)
    return !isActive(snapshot.run)
  } catch (value) {
    if (alive && draftKey.value === context && run.value?.id === target.id) showError(value)
    return false
  }
  finally { stopping.value = false }
}
function retry(): void {
  if (!retryable.value || input.value.trim() || fileDraft.value.length || submitting.value) return
  const previous = [...messages.value].reverse().find(message => message.role === 'user')
  if (previous) {
    usePrompt(previous.content)
    for (const item of previous.attachments ?? []) reuseFile(item, previous.conversation_id)
  }
}
async function retryWork(task: ChatWork): Promise<void> {
  if (task.status !== 'retryable' || task.conversation_id !== currentId.value || active.value
    || submitting.value || loading.value || stopping.value || switchingAgent.value || controls.compressing) return
  const context = draftKey.value
  let revisionForRetry = revision
  const stillHere = () => alive && revision === revisionForRetry && draftKey.value === context
    && currentId.value === task.conversation_id
  submitting.value = true
  retryingWorkId.value = task.id
  error.value = ''
  try {
    const snapshot = await retryChatWork(task.id, task.run_id)
    if (!stillHere()) return
    const reload = loadConversation()
    revisionForRetry = revision
    await reload
    if (stillHere()) await restoreSubmittedRun(snapshot)
  } catch (value) {
    if (!stillHere()) return
    if (value instanceof ApiError && value.status === 409) {
      const reload = loadConversation()
      revisionForRetry = revision
      await reload
    }
    if (stillHere()) showError(value)
  } finally {
    submitting.value = false
    retryingWorkId.value = ''
    if (stillHere()) work.refresh()
  }
}
async function supplement(): Promise<void> {
  if (await stop()) await send()
}
async function clearKnowledge(): Promise<void> {
  await router.replace({ query: { ...route.query, knowledge_base_id: undefined } })
  void composer.value?.focus()
}

async function openKnowledgeDialog(): Promise<void> {
  const request = ++knowledgeRequest
  dialog.value = 'knowledge'
  knowledgeOptions.value = []
  if (controls.options?.knowledge_available === false) {
    knowledgeOptionsState.value = 'disabled'
    return
  }
  knowledgeOptionsState.value = 'loading'
  try {
    const bases = await listAllKnowledgeBases()
    if (request !== knowledgeRequest) return
    knowledgeOptions.value = bases.filter(base => base.status === 'ready')
    knowledgeOptionsState.value = 'ready'
  } catch (cause) {
    if (request !== knowledgeRequest) return
    knowledgeOptionsState.value = cause instanceof ApiError && cause.apiCode === 'KNOWLEDGE_DISABLED'
      ? 'disabled' : 'error'
  }
}

watch(draftScope, () => {
  // 切换身份时清理可读列表，忽略上一工作空间仍在途的响应。
  ++knowledgeRequest
  knowledgeOptions.value = []
  if (dialog.value === 'knowledge') dialog.value = null
})

async function chooseKnowledge(id?: string): Promise<void> {
  await router.replace({ query: { ...route.query, knowledge_base_id: id } })
  dialog.value = null
  void composer.value?.focus()
}

watch([knowledgeId, () => auth.selectedWorkspaceId], async ([id], _previous, onCleanup) => {
  knowledge.value = undefined
  knowledgeError.value = ''
  if (!id) return
  let current = true
  onCleanup(() => { current = false })
  try {
    const base = await getKnowledgeBase(id)
    if (!current) return
    knowledge.value = base
    if (base.status !== 'ready') knowledgeError.value = '这个知识库暂不可用，移除后可以继续提问。'
  } catch {
    if (current) knowledgeError.value = '无法读取所选知识库。请确认访问权限，或移除后继续提问。'
  }
}, { immediate: true })
watch(draftKey, key => { input.value = getDraft(key) }, { immediate: true, flush: 'sync' })
watch(fileDraftKey, key => { fileDraft.value = fileDrafts.get(key) ?? [] }, { immediate: true, flush: 'sync' })
watch(sendModeKey, key => {
  try { sendMode.value = key && localStorage.getItem(key) === 'modifier' ? 'modifier' : 'enter' }
  catch { sendMode.value = 'enter' }
}, { immediate: true })
watch(newProjectId, async (id, _, onCleanup) => {
  newProjectName.value = ''
  if (!id) return
  let stale = false
  onCleanup(() => { stale = true })
  try {
    const rows = await listProjects()
    if (!stale) newProjectName.value = rows.find(row => row.id === id)?.name ?? ''
  } catch {
    // 名称读取失败时仍保留目标项目，创建对话和写入记忆时均由服务端重新核权。
  }
}, { immediate: true })
watch(currentId, loadConversation, { immediate: true })
watch(() => run.value ? run.value.id + ':' + run.value.status : '', value => {
  if (value) work.refresh()
})
watch([currentId, selectedWorkId], () => { focusedWorkId.value = '' }, { flush: 'sync' })
watch([selectedWorkId, selectedWorkMessage, loading], ([id, messageId, busy]) => {
  if (id && messageId && !busy && focusedWorkId.value !== id) focusWork(id)
}, { flush: 'post' })
watch(fileDraftKey, () => {
  mailDialogOpen.value = false
  browserPanelOpen.value = false
}, { flush: 'sync' })
watch(() => route.query.history, async value => {
  if (value !== '1') return
  dialog.value = 'history'
  await router.replace({ query: { ...route.query, history: undefined } })
}, { immediate: true })
watch(() => route.query.agent, async value => {
  if (typeof value !== 'string' || !value || currentId.value) return
  await loadAgents()
  if (!alive || route.query.agent !== value) return
  if (agents.value.some(item => item.id === value)) await switchAgent(value)
  else error.value = '此智能体当前不可用'
  await router.replace({ query: { ...route.query, agent: undefined } })
}, { immediate: true })
watch(() => [route.query.plugin, route.query.skill, route.query.prompt], async ([plugin, skill, prompt]) => {
  if (typeof plugin !== 'string' && typeof skill !== 'string' && typeof prompt !== 'string') return
  const context = fileDraftKey.value
  if (!input.value.trim()) {
    if (typeof prompt === 'string' && prompt.trim()) writeDraft(prompt)
    else if (plugin === 'qq_mail') writeDraft(meetingQuestion)
  }
  if (typeof skill === 'string' || typeof plugin === 'string') {
    await controls.refreshOptions()
    if (!alive || fileDraftKey.value !== context || route.query.plugin !== plugin || route.query.skill !== skill || route.query.prompt !== prompt) return
    const kind = typeof skill === 'string' ? 'skills' : 'connectors'
    const key = kind === 'skills' ? skill : plugin
    if (typeof key === 'string' && controls.options?.[kind].some(item => item.key === key) && !controls.selection[kind]?.includes(key)) controls.toggle(kind, key)
  }
  await router.replace({ query: { ...route.query, plugin: undefined, skill: undefined, prompt: undefined } })
  await nextTick()
  if (alive && fileDraftKey.value === context) void composer.value?.focus()
}, { immediate: true })
watch(() => route.query.material, async (id) => {
  if (typeof id !== 'string' || !id) return
  const context = fileDraftKey.value
  try {
    const item = await getMaterial(id)
    if (!alive || fileDraftKey.value !== context || route.query.material !== id) return
    reuseFile(item)
    void composer.value?.focus()
  } catch (value) {
    if (alive && fileDraftKey.value === context && route.query.material === id) showError(value)
  } finally {
    if (alive && fileDraftKey.value === context && route.query.material === id) {
      await router.replace({ query: { ...route.query, material: undefined } })
    }
  }
}, { immediate: true })
void refreshList().catch(showError)
void loadAgents()
onBeforeUnmount(() => {
  alive = false; revision++; dispose?.()
  for (const items of fileDrafts.values()) items.forEach(releaseFile)
  fileDrafts.clear()
})
</script>

<template>
  <div
    class="chat"
    :class="{ 'chat--home': home }"
  >
    <section
      class="chat__workspace"
      aria-label="问答工作区"
    >
      <div class="chat__top">
        <Teleport
          :to="headerTarget || 'body'"
          :disabled="!headerTarget"
        >
          <AgentSelector
            :agents="agents"
            :model-value="selectedAgentId"
            :disabled="active || loading || submitting || switchingAgent || controls.compressing"
            :current="currentAgent"
            @update:model-value="switchAgent"
          />
        </Teleport>
        <Teleport
          v-if="newChatTarget && !home && !loading"
          :to="newChatTarget"
        >
          <RouterLink
            :to="{ path: '/chat', query: loadedProject ? { project_id: loadedProject.id } : {} }"
            :title="loadedProject ? '在「' + loadedProject.name + '」中新建对话' : '新建对话'"
          >＋ 新对话</RouterLink>
        </Teleport>
        <RouterLink
          v-if="chatProject"
          class="chat__project"
          :to="'/conversation-projects/' + chatProject.id"
          :title="chatProject.name"
        >
          <svg
            viewBox="0 0 24 24"
            aria-hidden="true"
          ><path d="M3 7V5a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM3 10h18" /></svg>
          <span>{{ chatProject.name }}</span>
        </RouterLink>
        <span
          v-if="chatProject && !home"
          class="chat__separator"
          aria-hidden="true"
        >/</span>
        <h1
          v-if="!home"
          :title="title"
        >
          {{ displayTitle }}
        </h1>
        <div class="chat__top-actions">
          <button
            v-if="!home && pendingWork.length"
            type="button"
            class="chat__pending"
            aria-haspopup="dialog"
            @click="openPendingWork"
          >
            待处理
            <span v-if="pendingWork.length">{{ pendingWork.length }}</span>
          </button>
        </div>
      </div>
      <div class="chat__stage">
        <AnswerSelection
          :root="transcript"
          :disabled="historyActionDisabled"
          @quote="quoteSelection"
        />
        <div
          ref="transcript"
          class="chat__transcript"
          :aria-busy="loading"
          @scroll.passive="trackScroll"
        >
          <div
            v-if="loading"
            class="chat__hint"
          >
            正在读取对话…
          </div>
          <div
            v-else-if="home"
            class="chat__welcome"
          >
            <svg
              class="chat__symbol"
              width="43"
              height="43"
              viewBox="0 0 40 40"
              fill="none"
              stroke="currentColor"
              stroke-width="3.2"
              stroke-linecap="round"
              aria-hidden="true"
            >
              <path d="M4 13C15 13 17 2 26 3h10M4 20C15 20 17 9 26 10h10M4 27C15 27 17 16 26 17h10" />
            </svg>
            <h1>今天，先处理哪件事？</h1>
          </div>
          <article
            v-for="{ message, priorRuns, inputAttachments, activityContinues } in replyEntries"
            :id="message.run_id ? 'reply-' + message.run_id : undefined"
            :key="message.id"
            :tabindex="message.run_id ? -1 : undefined"
            :data-streaming="message.status === 'streaming'"
            class="chat__message"
            :class="'chat__message--' + message.role"
          >
            <QuestionMessage
              v-if="message.role === 'user'"
              :message="message"
              :disabled="historyActionDisabled"
              :submitting="submitting"
              :can-remember="!knowledge?.control_kind && !submitting"
              @remember="memory.open({ proposal: message.content })"
              @submit="send(undefined, { question: message, text: $event })"
              @locate="locateOriginal"
            />
            <AnswerMessage
              v-else
              :message="message"
              :prior-runs="priorRuns"
              :input-attachments="inputAttachments"
              :activity-continues="activityContinues"
              :run="run && run.id === message.run_id ? run : undefined"
              :has-work="workEntries.byMessage.has(message.id)"
              :can-regenerate="message.can_regenerate && questions.has(message.execution?.input_sequence ?? -1) && !knowledge?.control_kind"
              :regenerate-disabled="historyActionDisabled"
              :status-label="run && run.id === message.run_id ? statuses[run.status] : undefined"
              :follow-up-disabled="loading || submitting || switchingAgent || Boolean(input.trim())"
              :clarification-disabled="loading || submitting || stopping || switchingAgent || active || message.clarification?.id !== pendingQuestion?.id || (newTopic && Boolean(message.clarification?.browser_task_id))"
              :reuse-files-disabled="submitting || loading"
              :draft-file-ids="draftFileIds"
              @sources="openSources"
              @answer="send"
              @follow-up="followUp(message)"
              @regenerate="regenerate(message)"
              @memory="memory.open({ refs: message.memory_refs ?? [], skipped: message.memory_skipped })"
              @reuse-file="reuseFile($event, message.conversation_id); composer?.focus()"
            >
              <template #work-progress>
                <ChatWorkProgress
                  v-for="task in workEntries.byMessage.get(message.id)"
                  :key="task.id"
                  :task="task"
                  :selected="selectedWorkId === task.id"
                  :has-action-card="hasWorkActionCard(task, message)"
                  :retrying="retryingWorkId === task.id"
                  :retry-disabled="loading || submitting || stopping || switchingAgent || active || controls.compressing"
                  @locate="focusWork(task.id)"
                  @retry="retryWork(task)"
                />
              </template>
              <template
                v-if="retryable && run?.id === message.run_id && !workEntries.byMessage.has(message.id)"
                #actions
              >
                <button
                  type="button"
                  :disabled="submitting || loading || Boolean(input.trim()) || !!fileDraft.length"
                  :title="input.trim() || fileDraft.length ? '请先处理当前草稿' : '将原问题和附件带回草稿'"
                  @click="retry"
                >
                  编辑后重试
                </button>
              </template>
            </AnswerMessage>
            <div
              v-if="message.role === 'user' && message.attachments?.length"
              class="chat__files"
              aria-label="消息附件"
            >
              <ChatFileCard
                v-for="item in message.attachments"
                :key="item.id"
                :filename="item.filename"
                :size="item.size_bytes"
                :preview="isAttachmentImage(item.media_type) ? chatAttachmentUrl(message.conversation_id, item.id) : undefined"
                :download="chatAttachmentUrl(message.conversation_id, item.id, true)"
                :note="item.text_truncated ? '已读取部分文字' : !item.text_available && !isAttachmentImage(item.media_type) ? '未提取到文字' : undefined"
              >
                <button
                  type="button"
                  :disabled="submitting || loading || draftFileIds.has(item.id)"
                  :aria-label="'再次附加 ' + item.filename"
                  @click="reuseFile(item, message.conversation_id); composer?.focus()"
                >
                  再次附加
                </button>
              </ChatFileCard>
            </div>
          </article>
          <p
            v-if="currentWorkError"
            class="chat__connection"
            role="status"
          >
            任务进度暂不可用。
            <button
              class="chat__link"
              type="button"
              @click="work.current.refresh()"
            >
              重新读取任务进度
            </button>
          </p>
        </div>
        <button
          v-if="readingEarlier && !home && !sourceSelection && !drawerOpen"
          type="button"
          class="chat__to-bottom"
          aria-label="回到底部"
          title="回到底部"
          @click="scrollToEnd"
        >
          <svg
            viewBox="0 0 24 24"
            aria-hidden="true"
          ><path d="M12 4v16m-7-7 7 7 7-7" /></svg>
        </button>
        <CapabilityDrawer
          :agent="currentAgent"
          :open="drawerOpen"
          @close="drawerOpen = false"
        />
        <SourceDrawer
          v-if="sourceSelection"
          :chunks="sourceSelection.chunks"
          :index="sourceSelection.index"
          @close="closeSources()"
        />
      </div>
      <div class="chat__composer">
        <ApprovalCard
          v-if="approval?.status === 'pending' && run"
          :key="approval.id"
          :approval="approval"
          :run-id="run.id"
          @decided="applyDecision"
        />
        <div
          v-if="error"
          class="chat__error"
          role="alert"
        >
          {{ error }}
        </div>
        <div
          v-if="run?.error_message"
          class="chat__run"
          role="status"
        >
          {{ statuses[run.status] }} · {{ run.error_message }}
        </div>
        <div
          v-if="connection"
          class="chat__connection"
        >
          {{ connection }} <button
            type="button"
            class="chat__link"
            @click="reconnect"
          >
            重新连接
          </button>
        </div>
        <div
          v-if="pendingQuestion"
          class="chat__reply-mode"
        >
          <span>{{ newTopic ? '发送新话题' : waitingBrowserTask ? '在浏览器任务卡中继续' : '回复序列的询问' }}</span>
          <button
            type="button"
            :disabled="submitting || loading"
            @click="newTopic = !newTopic; composer?.focus()"
          >
            {{ newTopic ? (pendingQuestion.browser_task_id ? '返回浏览器任务' : '返回询问') : '另起话题' }}
          </button>
        </div>
        <div
          v-if="memory.state.notice"
          class="chat__memory-notice"
          role="status"
        >
          {{ memory.state.notice }}
          <button
            type="button"
            class="chat__link"
            aria-haspopup="dialog"
            @click="memory.open()"
          >
            管理记忆
          </button>
        </div>
        <ChatComposer
          ref="composer"
          :model-value="input"
          :context-key="draftKey || currentId"
          :active="active"
          :loading="loading || switchingAgent || controls.compressing || !!(knowledgeId && (!knowledge || knowledgeError))"
          :send-blocked="waitingBrowserTask"
          :placeholder="home ? undefined : '继续追问…'"
          :submitting="submitting"
          :stopping="stopping"
          :send-mode="sendMode"
          :attachment-count="fileDraft.length"
          @update:model-value="writeDraft"
          @update:send-mode="setSendMode"
          @send="sendDraft"
          @stop="stop"
          @supplement="supplement"
          @attach="addFiles"
        >
          <template #attachments>
            <div
              v-if="memory.state.choice && !knowledge?.control_kind"
              class="chat__chips"
            >
              <button
                type="button"
                aria-label="撤销本次记忆设置"
                :disabled="submitting"
                @click="memory.choose()"
              >
                {{ memory.caption }} ×
              </button>
            </div>
            <div
              v-if="knowledgeId"
              class="chat__chips"
              aria-label="问答知识库"
            >
              <button
                type="button"
                :disabled="submitting"
                :aria-label="'移除知识库' + (knowledge ? ' ' + knowledge.name : '')"
                @click="clearKnowledge"
              >
                {{ knowledge ? '知识库 · ' + knowledge.name : knowledgeError ? '移除所选知识库' : '正在读取知识库…' }} ×
              </button>
              <p
                v-if="knowledgeError"
                class="chat__error"
                role="alert"
              >
                {{ knowledgeError }}
              </p>
              <p
                v-if="knowledge?.control_kind && !knowledgeError"
                class="chat__hint"
              >
                受控资料仅使用专用模型或原文摘录回答。
              </p>
            </div>
            <div
              v-if="controls.chosen.length && !knowledge?.control_kind"
              class="chat__chips"
              aria-label="本轮已选能力"
            >
              <button
                v-for="item in controls.chosen"
                :key="item.kind + item.key"
                type="button"
                :aria-label="'移除 ' + item.name"
                :disabled="submitting"
                @click="controls.toggle(item.kind, item.key)"
              >
                {{ item.name }} ×
              </button>
            </div>
            <div
              v-if="fileDraft.length"
              class="chat__files chat__files--draft"
              aria-label="待发送附件"
            >
              <ChatFileCard
                v-for="item in fileDraft"
                :key="item.key"
                :filename="item.filename"
                :size="item.size"
                :preview="item.preview"
                :note="submitting ? '提交中…' : undefined"
              >
                <button
                  type="button"
                  :disabled="submitting"
                  :aria-label="'移除 ' + item.filename"
                  @click="removeFile(item)"
                >
                  移除
                </button>
              </ChatFileCard>
            </div>
          </template>
          <template #controls>
            <button
              type="button"
              class="chat__model-pick"
              :disabled="submitting || controls.compressing || active || !!knowledge?.control_kind"
              :aria-label="'切换模型：' + controls.modelName"
              @click="dialog = 'models'; controls.refreshModels()"
            >
              {{ knowledge?.control_kind ? '受控问答' : controls.modelName + (!home && controls.models && controls.modelKey === controls.defaultModel ? '（默认）' : '') }}
            </button>
            <button
              v-if="!home || input.trim()"
              type="button"
              class="chat__meter"
              :aria-label="'上下文用量 ' + (controls.percent === null ? '待读取' : controls.percent + '%')"
              @click="dialog = 'usage'; controls.refreshUsage()"
            >
              <i
                aria-hidden="true"
                :style="meterStyle"
              />
              {{ controls.percent === null ? '—' : controls.percent + '%' }}
            </button>
          </template>
          <template #tools="{ close }">
            <button
              v-if="home && pendingWork.length"
              type="button"
              @click="close(); openPendingWork()"
            >
              待处理 · {{ pendingWork.length }}
            </button>
            <button
              type="button"
              aria-haspopup="dialog"
              :disabled="submitting || active"
              @click="close(); openKnowledgeDialog()"
            >
              资料范围 · {{ knowledge?.name ?? (controls.options?.knowledge_available === false ? '不指定知识库' : '全部可读资料') }}
            </button>
            <button
              v-if="!knowledge?.control_kind"
              type="button"
              aria-haspopup="dialog"
              :disabled="submitting"
              @click="close(); memory.open()"
            >
              长期记忆
            </button>
            <button
              v-if="home"
              type="button"
              @click="close(); dialog = 'usage'; controls.refreshUsage()"
            >
              上下文用量 · {{ controls.percent === null ? '待读取' : controls.percent + '%' }}
            </button>
            <p v-if="knowledge?.control_kind">
              受控库问答固定使用已发布资料与专用模型。
            </p>
            <template v-else>
              <template
                v-for="kind in (['skills', 'connectors'] as const)"
                :key="kind"
              >
                <p>{{ kind === 'skills' ? '已配置的技能' : '已配置的连接器' }}</p>
                <button
                  v-for="item in controls.options?.[kind]"
                  :key="item.key"
                  type="button"
                  class="chat__resource"
                  :disabled="active"
                  :aria-pressed="!!controls.selection[kind]?.includes(item.key)"
                  @click="controls.toggle(kind, item.key)"
                >
                  {{ item.name }} <span>{{ controls.selection[kind]?.includes(item.key) ? '✓' : '＋' }}</span>
                </button>
                <small v-if="!controls.options?.[kind].length">{{ controls.options ? '暂无可用项' : controls.optionError || '正在读取…' }}</small>
              </template>
              <button
                v-if="controls.optionError"
                type="button"
                @click="controls.refreshOptions()"
              >
                重试读取能力
              </button>
              <p>对话</p>
              <button
                type="button"
                :disabled="active || !controls.usage?.can_compress"
                @click="close(); dialog = 'usage'; controls.compress()"
              >
                压缩上下文
              </button>
              <button
                type="button"
                class="chat__mail-shortcut"
                :disabled="active || loading || submitting"
                @click="close(); mailDialogOpen = true"
              >
                查邮箱里的会议通知
              </button>
              <button
                type="button"
                :disabled="active || loading || submitting"
                aria-haspopup="dialog"
                @click="close(); browserPanelOpen = true"
              >
                浏览器读取
              </button>
              <RouterLink
                class="chat__material-link"
                to="/materials"
                @click="close()"
              >
                我的材料 ↗
              </RouterLink>
              <button
                type="button"
                class="chat__capabilities"
                :aria-expanded="drawerOpen"
                @click="toggleCapabilities(); close()"
              >
                查看能力
              </button>
            </template>
          </template>
        </ChatComposer>
        <div
          v-if="home"
          class="chat__prompts"
        >
          <button
            v-for="(prompt, index) in prompts"
            :key="prompt"
            type="button"
            :disabled="!!input.trim() || submitting"
            @click="promptDraft(prompt)"
          >
            <NavigationIcon :icon="(['knowledge', 'schedules', 'materials'] as const)[index % 3] || 'chat'" /> {{ prompt }}
          </button>
        </div>
      </div>
      <section
        v-if="home"
        class="chat__recent"
      >
        <header>
          <h2>最近对话</h2><button
            type="button"
            @click="dialog = 'history'"
          >
            查看全部 ›
          </button>
        </header>
        <RouterLink
          v-for="item in conversations.slice(0, 3)"
          :key="item.id"
          :to="'/chat/' + item.id"
          class="chat__row"
        >
          <NavigationIcon icon="chat" /><strong>{{ item.title }}</strong><time>{{ formatTime(item.updated_at) }}</time><span>›</span>
        </RouterLink>
        <p
          v-if="historyFailed"
          class="chat__hint"
        >
          最近对话暂时无法读取。
          <button
            type="button"
            @click="refreshList()"
          >
            重试加载对话
          </button>
        </p>
        <p
          v-else-if="!historyLoading && !conversations.length"
          class="chat__hint"
        >
          还没有对话，发送第一个问题后会保存在这里。
        </p>
      </section>
    </section>
    <ChatMemoryDialog
      v-if="memory.state.panel"
      :key="memoryScope"
      v-bind="memory.state.panel"
      :choice="memory.state.choice"
      :conversation-id="currentId"
      :project-id="newProjectId"
      @close="memory.close"
      @saved="memory.saved"
      @choose="memory.choose"
      @send="memory.close(); send()"
    />
    <ChatPendingWork
      v-if="dialog === 'pending-work'"
      :tasks="pendingWork"
      :loading="pendingWorkLoading"
      :error="pendingWorkError"
      @close="dialog = null"
      @refresh="work.pending.refresh()"
      @select="selectPendingWork"
    />
    <ChatDialog
      v-if="dialog === 'knowledge'"
      title="选择资料范围"
      @close="dialog = null"
    >
      <p
        v-if="knowledgeOptionsState === 'disabled'"
        class="chat__hint"
      >
        知识库未启用，仍可直接提问或上传附件。
      </p>
      <p
        v-else
        class="chat__hint"
      >
        仅显示当前账号可访问、已就绪的知识库。受控文件按当前发布版本和文件权限检索。
      </p>
      <button
        type="button"
        class="chat__choice"
        :aria-pressed="!knowledgeId"
        @click="chooseKnowledge()"
      >
        {{ knowledgeOptionsState === 'disabled' ? '不指定知识库' : '全部可读资料' }} <span v-if="!knowledgeId">✓</span>
      </button>
      <p
        v-if="knowledgeOptionsState === 'loading'"
        class="chat__hint"
      >
        正在读取知识库…
      </p>
      <p
        v-else-if="knowledgeOptionsState === 'error'"
        role="alert"
      >
        无法读取可用知识库，请重试。
        <button
          type="button"
          @click="openKnowledgeDialog"
        >
          重试
        </button>
      </p>
      <p
        v-else-if="knowledgeOptionsState === 'ready' && !knowledgeOptions.length"
        class="chat__hint"
      >
        当前工作空间暂无可选知识库。
      </p>
      <button
        v-for="base in knowledgeOptions"
        :key="base.id"
        type="button"
        class="chat__choice"
        :aria-pressed="knowledgeId === base.id"
        @click="chooseKnowledge(base.id)"
      >
        {{ base.name }} · {{ base.control_kind ? '受控库' : '普通库' }} <span v-if="knowledgeId === base.id">✓</span>
      </button>
    </ChatDialog>
    <ChatDialog
      v-if="dialog === 'history'"
      title="历史对话"
      @close="dialog = null"
    >
      <RouterLink
        v-for="item in conversations"
        :key="item.id"
        :to="'/chat/' + item.id"
        class="chat__row"
        @click="dialog = null"
      >
        <strong>{{ item.title }}</strong><time>{{ formatTime(item.updated_at) }}</time><span>›</span>
      </RouterLink>
      <p
        v-if="historyFailed"
        class="chat__hint"
      >
        历史对话暂时无法读取。
        <button
          type="button"
          @click="refreshList()"
        >
          重试加载对话
        </button>
      </p>
      <p
        v-else-if="!historyLoading && !conversations.length"
        class="chat__hint"
      >
        还没有对话记录。
      </p>
      <button
        v-if="more"
        type="button"
        class="chat__choice"
        @click="refreshList(true).catch(showError)"
      >
        加载更多
      </button>
    </ChatDialog>
    <ChatDialog
      v-if="dialog === 'models'"
      title="模型选择"
      @close="dialog = null"
    >
      <p
        v-if="controls.modelError"
        role="alert"
      >
        {{ controls.modelError }} <button
          type="button"
          @click="controls.refreshModels()"
        >
          重试
        </button>
      </p>
      <template v-if="controls.models">
        <p class="chat__hint">
          点击模型仅切换当前对话。受控资料沿用知识库指定的模型。
        </p>
        <small>个人模型</small>
        <p
          v-if="!controls.models.profiles.length"
          class="chat__hint"
        >
          尚未添加个人模型
        </p>
        <button
          v-for="profile in controls.models.profiles"
          :key="profile.id"
          class="chat__choice"
          type="button"
          :aria-pressed="controls.modelKey === profile.id"
          @click="selectModel(profile.id)"
        >
          {{ profile.model_id }} · {{ profile.name }} <span v-if="controls.modelKey === profile.id">✓</span>
        </button>
        <small>企业默认模型</small>
        <button
          class="chat__choice"
          type="button"
          :aria-pressed="controls.modelKey === 'shared'"
          @click="selectModel('shared')"
        >
          {{ controls.models.shared_default.model_id }} <span v-if="controls.modelKey === 'shared'">✓</span>
        </button>
        <template v-if="controls.models.enterprise_models?.length">
          <small>企业模型池</small>
          <button
            v-for="profile in controls.models.enterprise_models"
            :key="profile.id"
            class="chat__choice"
            type="button"
            :aria-pressed="controls.modelKey === controls.enterpriseModelKey(profile.id)"
            @click="selectModel(controls.enterpriseModelKey(profile.id))"
          >
            {{ profile.name }}<template v-if="profile.name !== profile.model_id">
              · {{ profile.model_id }}
            </template>
            <span v-if="controls.modelKey === controls.enterpriseModelKey(profile.id)">✓</span>
          </button>
        </template>
      </template>
      <label
        v-if="controls.models?.profiles.length"
        class="chat__choice"
      >
        我的默认语言模型
        <select
          aria-label="我的默认语言模型"
          :value="controls.defaultModel"
          :disabled="controls.savingDefault"
          @change="controls.changeDefault"
        >
          <option value="shared">跟随企业默认</option>
          <option
            v-for="profile in controls.models.profiles"
            :key="profile.id"
            :value="profile.id"
          >
            {{ profile.name }} · {{ profile.model_id }}
          </option>
        </select>
      </label>
      <RouterLink
        to="/account/models?section=personal"
        class="chat__choice"
      >管理模型 ›</RouterLink>
    </ChatDialog>
    <ChatDialog
      v-if="dialog === 'usage'"
      title="上下文用量"
      @close="dialog = null"
    >
      <div class="chat__usage-summary">
        <div
          class="chat__usage-ring"
          :style="meterStyle"
        >
          <b>{{ controls.percent === null ? '—' : controls.percent + '%' }}</b>
        </div>
        <strong>{{ controls.modelName }}</strong>
      </div>
      <p class="chat__hint">
        按服务端问答字符预算估算。统计历史摘要、未压缩的成功问答及当前输入，不含待上传附件、系统提示及工具调用。
      </p>
      <dl
        v-if="controls.percent !== null"
        class="chat__stats"
      >
        <div><dt>历史对话</dt><dd>{{ (controls.usage?.characters ?? 0).toLocaleString() }} 字符</dd></div>
        <div><dt>当前输入</dt><dd>{{ controls.inputCharacters.toLocaleString() }} 字符</dd></div>
        <div><dt>剩余容量</dt><dd>{{ Math.max(0, controls.capacity - controls.used).toLocaleString() }} 字符</dd></div>
        <div><dt>已用 / 容量</dt><dd>{{ controls.used.toLocaleString() }} / {{ controls.capacity.toLocaleString() }}</dd></div>
      </dl>
      <p
        v-if="controls.usageError || (!controls.capacity && controls.optionError)"
        role="alert"
      >
        {{ controls.usageError || controls.optionError }} <button
          type="button"
          @click="controls.refreshUsage(); controls.refreshOptions()"
        >
          重试
        </button>
      </p>
      <p
        v-if="controls.notice"
        role="status"
        class="chat__hint"
      >
        {{ controls.notice }}
      </p>
      <button
        class="chat__choice"
        type="button"
        :disabled="!controls.usage?.can_compress || controls.compressing || active || submitting"
        @click="controls.compress()"
      >
        {{ controls.compressing ? '正在压缩…' : '压缩上下文' }}
      </button>
    </ChatDialog>
    <BrowserReadPanel
      v-if="browserPanelOpen"
      :use-result="insertBrowserResult"
      @close="closeBrowserPanel"
    />
    <ConnectorConfigDialog
      v-if="mailDialogOpen"
      connector-key="qq_mail"
      member-mode
      @close="mailDialogOpen = false; composer?.focus()"
      @mail-ready="resumeMailQuestion"
    />
  </div>
</template>

<style scoped lang="scss">
@use '../styles/variables' as *;
.chat {
  width: min(100%, 880px); margin: 0 auto; padding: 0 24px; color: $ink;
  &:not(&--home), &__workspace { display: flex; flex: 1; flex-direction: column; min-height: 0; min-width: 0; }
  &__top { display: flex; align-items: center; gap: 12px; padding: 18px 0 8px; }
  &__top h1 { min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; font-size: 16px; }
  &__project {
    display: inline-flex; align-items: center; gap: 6px; min-width: 0; max-width: 40%; flex: none;
    font-size: 13px; text-decoration: none; color: $muted;
    span { white-space: nowrap; text-overflow: ellipsis; overflow: hidden; }
    svg { width: 16px; height: 16px; stroke: currentColor; stroke-width: 1.6; fill: none; flex: none; stroke-linejoin: round; }
    &:hover { color: $ink; }
  }
  &--home &__project { max-width: 100%; }
  &__separator { color: $muted; }
  &__top-actions { display: flex; flex: none; align-items: center; justify-content: flex-end; gap: 4px 8px; margin-inline-start: auto; }
  &__top-actions:empty { display: none; }
  &__pending {
    @include secondary-action;
    gap: 6px;
    flex: none;
    padding-inline: 9px;
    font-size: 12px;
    white-space: nowrap;
  }
  &__pending span { padding: 0 5px; border-radius: 6px; background: $selection; font-variant-numeric: tabular-nums; }
  &__pending:focus-visible, &__message :deep([id^='work-action-']:focus) {
    outline: 2px solid $green;
    outline-offset: 2px;
  }
  &__stage { position: relative; flex: 1; display: flex; min-height: 0; min-width: 0; }
  &__to-bottom {
    position: absolute; inset: auto auto 10px 50%; transform: translateX(-50%); z-index: 2;
    display: grid; place-items: center; background: $surface; border: 1px solid $line; color: $ink;
    border-radius: 50%; width: 36px; height: 36px; box-shadow: var(--shadow);
    &:hover { background: $sidebar; }
    svg { width: 18px; height: 18px; fill: none; stroke: currentColor; stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; }
  }
  &__transcript { overflow-y: auto; overscroll-behavior-y: contain; flex: 1; min-width: 0; scrollbar-width: thin; padding: 4px 3px 24px; }
  &__welcome { text-align: center; padding-top: clamp(48px, 25dvh, 320px); }
  &__symbol { display: none; }
  &__welcome h1 { margin: 0 0 27px; font-family: inherit; font-weight: 500; font-size: clamp(24px, 3vw, 30px); letter-spacing: -.035em; line-height: 1.35; }
  &__prompts, &__chips { display: flex; flex-wrap: wrap; gap: 8px; }
  &__prompts { margin-top: 16px; flex-direction: column; align-items: stretch; }
  &--home &__prompts button { padding: 12px 14px; border: none; text-align: left; background: transparent; color: $muted; }
  &--home &__prompts button:hover { background: $surface; color: $ink; }
  &__prompts button, &__chips button { display: inline-flex; align-items: center; gap: 7px; padding: 7px 12px; border: 1px solid $line;
    border-radius: 999px; color: $muted; background: $surface; font-size: 12px; }
  &__prompts svg { width: 15px; height: 15px; }
  &__chips { padding: 4px; }
  &__memory-notice { display: flex; justify-content: center; align-items: center; gap: 12px; margin: 6px 0 10px; font-size: 13px; color: $muted; }
  &__chips button { padding: 4px 9px; background: $selection; color: $green; }
  &__message { margin: 22px 0 32px; min-width: 0; scroll-margin-top: 16px; }
  &__message--user { margin-bottom: 12px; }
  &__message--user .chat__files { max-width: 85%; margin-inline-start: auto; }
  &__message--assistant:focus-visible { outline: 1px solid $line; outline-offset: 2px; border-radius: $panel-radius; }
  &__files { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(235px, 100%), 1fr)); gap: 7px; margin-top: 8px; }
  &__files--draft { margin: 0 0 8px; max-height: 125px; overflow-y: auto; }
  &__material-link { padding: 8px; color: $green; font-size: 12px; }
  &__composer { padding: 6px 0 20px; }
  &__recent { margin-top: clamp(38px, 7vh, 68px); padding-bottom: 35px; }
  &__recent header { display: flex; align-items: center; justify-content: space-between; padding-bottom: 14px; border-bottom: 1px solid $line; }
  &__recent h2 { font-size: 17px; }
  &__recent header button, &__model-pick, &__meter { border: 0; background: transparent; color: $muted; font-size: 13px; padding: 5px 7px; }
  &__model-pick { max-width: min(43vw, 320px); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: $green; }
  &__meter { margin-inline-start: auto; display: inline-flex; align-items: center; gap: 5px; font-size: 11px; }
  &__meter i { display: block; width: 21px; height: 21px; border-radius: 50%; background: conic-gradient(var(--meter-color, $muted) var(--fill), $line 0);
    mask: radial-gradient(circle at center, transparent 46%, #000 49%); }
  &__row { display: flex; align-items: center; gap: 12px; min-height: 53px; border-bottom: 1px solid $line; color: $ink; text-decoration: none; font-size: 14px; }
  &__row strong { min-width: 0; text-overflow: ellipsis; overflow: hidden; white-space: nowrap; font-weight: 550; }
  &__row time { margin-inline-start: auto; white-space: nowrap; font-size: 12px; color: $muted; }
  &__row svg { flex: none; width: 16px; color: $green; }
  &__resource, &__choice { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  &__choice { width: 100%; text-align: left; border: 1px solid $line; background: $surface; padding: 10px 12px; border-radius: 7px; margin: 8px 0; color: $ink; font-size: 14px; text-decoration: none; }
  &__choice[aria-pressed='true'] { color: $green; border-color: $green; }
  &__usage-summary { display: flex; gap: 16px; align-items: center; }
  &__usage-ring { display: grid; place-items: center; width: 64px; height: 64px; flex: none; border-radius: 50%;
    background: conic-gradient(var(--meter-color) var(--fill), $line 0); }
  &__usage-ring b { display: grid; place-items: center; width: 53px; height: 53px; border-radius: 50%; background: $surface; font-size: 14px; }
  &__stats div { display: flex; justify-content: space-between; padding: 9px 0; border-bottom: 1px solid $line; font-size: 13px; }
  &__reply-mode {
    display: flex; align-items: baseline; gap: 10px; margin-bottom: 6px; color: $muted; font-size: 12px;
    button { border: 0; background: transparent; color: $green; padding: 4px; text-decoration: underline; }
  }
  &__error { color: $log-error; background: $log-error-bg; padding: 10px 12px; border-radius: $control-radius; font-size: 12px; margin-bottom: 10px; overflow-wrap: anywhere; }
  &__run { color: $log-error; font-size: 12px; margin-bottom: 8px; overflow-wrap: anywhere; }
  &__connection, &__hint { font-size: 12px; color: $muted; line-height: 1.9; margin: 8px 0; }
  &__link { background: none; border: 0; color: $green; text-decoration: underline; padding: 5px; font-size: 12px; }
  &--home { max-width: 816px; }
  &--home &__stage { flex: none; }
  &--home &__top:has(.chat__top-actions:only-child) { padding: 0; }
  &--home &__transcript { overflow: visible; padding: 0; }
  &--home &__composer { padding: 0; }
  :deep(.chat-composer__toolbar) {
    .chat-composer__tools { order: 0; }
    .chat__meter { order: 1; margin-left: auto; }
    .chat__model-pick { order: 2; }
    .chat-composer__actions { order: 3; margin-left: auto; }
    &:has(.chat__meter) .chat-composer__actions { margin-left: 0; }
  }
  // 空白首页把工具与输入框排成一行，添加资料或输入长文后恢复多行布局。
  @media (min-width: 480px) {
    &--home :deep(.chat-composer:has(.chat-composer__editor:placeholder-shown):not(:has(.chat__chips, .chat__files))) {
      display: grid;
      grid-template-columns: auto minmax(0, 1fr) auto auto;
      align-items: center;
      padding: 7px 10px;
      gap: 4px;
      .chat-composer__toolbar { display: contents; }
      .chat-composer__tools { grid-column: 1; grid-row: 1; border: 0; padding: 0; }
      .chat-composer__editor { grid-column: 2; grid-row: 1; height: 36px !important; min-height: 36px; padding-block: 0; line-height: 36px; overflow: hidden; }
      .chat__model-pick { grid-column: 3; grid-row: 1; max-width: min(135px, 22vw); }
      .chat-composer__actions { grid-column: 4; grid-row: 1; margin: 0; }
      .chat-composer__limit { grid-column: 1 / -1; }
    }
  }
}
@media (max-width: 700px) {
  .chat { padding: 0 18px; }
  .chat__top { padding-top: 10px; }
  .chat:not(.chat--home) :deep(.chat-composer__toolbar) {
    gap: 2px; padding-inline: 0;
    &:not(:has(.chat-composer__stop)) { flex-wrap: nowrap; }
    .chat-composer__actions { flex: none; max-width: 100%; }
    .chat-composer__tools { padding-right: 0; border: 0; }
    .chat__meter, .chat__model-pick { padding-inline: 5px; }
    .chat__model-pick { min-width: 0; }
  }
  .chat__welcome { padding-top: 38px; }
  .chat__top h1 { font-size: 14px; }
  .chat__prompts { gap: 5px; }
  .chat__prompts button { padding: 7px 8px; }
}
</style>
