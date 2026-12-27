<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { createdObjectLink } from './chat/authoringTools'
import ExecutionProgress from './chat/ExecutionProgress.vue'
import { getToolCalls, type ToolCall } from '../api/tools'
import { copyDiagnosticId } from '../utils/diagnosticClipboard'
import type { SourceChunk } from './chat/ChunkSourceCard.vue'

import type { Clarification } from '../api/chat'
import type { ChatAttachment } from '../api/chatAttachments'
import { activityLabel, timelineRows, type ActivityIcon, type TimelineRun } from './chat/executionTimeline'

const props = withDefaults(defineProps<{
  runId: string
  messageStatus: string
  preload?: boolean
  summary?: string
  hasActivity?: boolean
  priorRuns?: TimelineRun[]
  inputAttachments?: ChatAttachment[]
  clarification?: Clarification | null
  hasWork?: boolean
}>(), {
  hasActivity: undefined, summary: '', priorRuns: () => [], inputAttachments: () => [], clarification: null,
})
const emit = defineEmits<{ 'auto-chunks': [chunks: SourceChunk[]] }>()
const calls = ref<ToolCall[]>([])
const opened = ref(false)
const loading = ref(false)
const error = ref('')
const previousCalls = ref<Record<string, ToolCall[]>>({})
const historyError = ref('')
const hasLoaded = ref(false)
let historyGeneration = 0
const runs = computed(() => [
  ...(props.priorRuns ?? []),
  { runId: props.runId, clarification: props.clarification, attachments: props.inputAttachments },
])
const callsByRun = computed(() => ({ ...previousCalls.value, [props.runId]: calls.value }))
const orderedCalls = computed(() => runs.value.flatMap(run => callsByRun.value[run.runId] ?? []))
const timeline = computed(() => timelineRows(runs.value, callsByRun.value))
const unsuccessful = computed(() => timeline.value.filter(item => item.call
  && ['failed', 'denied', 'expired', 'cancelled'].includes(item.call.status)).length)
const showProcess = computed(() => Boolean(timeline.value.length || props.priorRuns.length || props.hasWork || steps.value.length || agents.value.length ||
  error.value || historyError.value || (!hasLoaded.value && props.hasActivity !== false)))
const icons: Record<ActivityIcon, string> = {
  attachment: 'M6 3h8l4 4v14H6zM14 3v5h4M9 12h6M9 16h5',
  search: 'M16 16l5 5M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0',
  question: 'M4 4h16v12H9l-5 4z', notice: 'M5 6h14M5 11h14M5 16h8',
  check: 'm4 12 5 5L20 6', work: 'M5 7h14M5 12h10M5 17h7',
  warning: 'm12 3 9 17H3zM12 9v5m0 3v.1',
}

const copyFeedback = ref<{ id: string; message: string } | null>(null)
const POLL_MS = 1000
let timer: ReturnType<typeof setTimeout> | undefined
let generation = 0
let alive = true
const statuses: Record<ToolCall['status'], string> = {
  awaiting_approval: '等待审批', running: '正在执行', completed: '执行成功', failed: '执行失败',
  cancelled: '已停止', denied: '已拒绝', expired: '已过期',
}
const errors: Record<string, string> = {
  TOOL_TIMEOUT: '查询超时', TOOL_INVALID_ARGUMENTS: '工具参数无效', TOOL_CALL_LIMIT: '本次回答可用的工具调用次数已达上限',
  TOOL_NO_PROGRESS: '重复查询没有新信息，已停止该查询路径',
  PROGRESS_SOURCE_INVALID: '进展缺少本轮已完成的工作记录', PROGRESS_ALREADY_REPORTED: '这项进展已记录',
  TOOL_EXECUTION_FAILED: '查询服务暂时不可用', PROCESS_RESTARTED: '服务重启中断了查询',
  WORKSPACE_ACCESS_DENIED: '空间权限已失效', WORKSPACE_ARCHIVED: '空间已归档', ACCESS_REVOKED: '执行权限已失效',
  KNOWLEDGE_ACCESS_DENIED: '没有可访问的知识库', KNOWLEDGE_DISABLED: '知识库未启用',
  KNOWLEDGE_RETRIEVAL_TIMEOUT: '知识库检索超时', KNOWLEDGE_RETRIEVAL_FAILED: '知识库检索失败',
  RAGFLOW_NOT_CONFIGURED: '知识库服务未配置', RAGFLOW_UNAVAILABLE: '知识库服务不可用',
  RAGFLOW_TIMEOUT: '知识库服务超时', RAGFLOW_REJECTED: '知识库服务拒绝了操作',
  PERSONAL_CONNECTOR_UNBOUND: '请在当前空间的连接器页面绑定我的账号',
  PERSONAL_CREDENTIAL_INVALID: '请在连接器页面重新绑定我的账号',
  CONNECTOR_KEY_UNAVAILABLE: '请联系管理员配置个人凭证加密密钥',
  CONNECTOR_NOT_LOGGED_IN: '账号授权无效，请在连接器页面检查凭证',
  CONNECTOR_NOT_CONFIGURED: '连接器缺少运行依赖，请联系管理员',
  CONNECTOR_RECORD_NOT_FOUND: '来源已失效，请重新搜索',
  CONNECTOR_COMMAND_FAILED: '连接器命令执行失败，可检查连接器状态和配置',
  CONNECTOR_PERMISSION_DENIED: '连接器账号没有访问权限，请检查授权范围',
  CONNECTOR_INVALID_OUTPUT: '连接器返回格式异常',
  CONNECTOR_NETWORK_ERROR: '连接器请求遇到网络异常',
  CONNECTOR_UPSTREAM_ERROR: '上游服务未能完成请求',
  CONNECTOR_OUTCOME_UNKNOWN: '请先核对外部状态，避免重复执行',
  CONNECTOR_APPROVAL_TARGET_CHANGED: '审批期间账号或操作目标已变化，请核对后重新发起审批',
  CONNECTOR_MEETING_UNSUPPORTED: '当前仅支持改期或取消普通单次会议',
  CONNECTOR_MEETING_NOT_UPCOMING: '会议须尚未开始，请核对会议状态和时间',
  CONNECTOR_RECIPIENT_REJECTED: 'QQ 邮箱拒绝了至少一个收件地址，本次邮件未提交',
  CONNECTOR_MESSAGE_REJECTED: 'QQ 邮箱发信服务器拒绝了本次邮件',
  WEB_SEARCH_TIMEOUT: '联网搜索超时',
  WEB_SEARCH_FAILED: '联网搜索服务未能完成请求',
  APPROVAL_REJECTED: '用户拒绝了该操作', APPROVAL_EXPIRED: '审批已过期', APPROVAL_CANCELLED: '审批已取消',
  APPROVAL_UNAVAILABLE: '当前环境未启用写操作审批', SCHEDULE_DISABLED: '定时任务未启用',
}
function statusText(call: ToolCall): string {
  if (call.tool_name === 'ask_user' && call.status === 'completed') return '已询问'
  if (call.error_code === 'CONNECTOR_OUTCOME_UNKNOWN') return '执行结果待核对'
  if (call.tool_name === 'ima__import_knowledge' && call.status === 'completed') {
    const outcome = data(call).status
    if (outcome === 'note_created_only') return '部分完成'
    if (outcome === 'import_outcome_unknown') return '入库结果待核对'
  }
  return statuses[call.status]
}
async function copyId(id: string, event: MouseEvent): Promise<void> {
  const field = (event.currentTarget as HTMLElement).parentElement?.querySelector<HTMLElement>('code[data-diagnostic-id]') ?? null
  const runId = props.runId
  const message = await copyDiagnosticId(id, field)
  if (alive && props.runId === runId) copyFeedback.value = { id, message }
}
interface Progress { title?: string; status?: string; role?: string; output?: string; steps?: { title: string; status: string }[]; attempt?: number; max_attempts?: number; next_retry_at?: string }
function data(call: ToolCall): Progress {
  try { return call.result ? (JSON.parse(call.result) as Progress | null) ?? {} : {} } catch { return {} }
}
const steps = computed(() => {
  const plan = [...orderedCalls.value].reverse().find(call => call.tool_name === 'update_plan' && call.status === 'completed')
  const items = plan ? data(plan).steps : undefined
  return Array.isArray(items) ? items.filter(step => typeof step?.title === 'string' && typeof step.status === 'string') : []
})
const agents = computed(() => orderedCalls.value.filter(call => call.tool_name === 'delegate_agent').map(call => {
  const { title, role, output } = data(call)
  return {
    id: call.id, status: call.status, title, role, output,
    error: call.error_code && (errors[call.error_code] ?? '子任务未完成，请参考主 Agent 的说明'),
  }
}))
const objectLinks = computed(() => orderedCalls.value.flatMap(call => {
  const link = createdObjectLink(call)
  return link ? [{ ...link, callId: call.id }] : []
}))
const activeStage = computed(() => {
  if (props.messageStatus !== 'streaming') return ''
  const call = [...calls.value].reverse().find(item => item.status === 'running' || item.status === 'awaiting_approval')
  if (!call) return ''
  if (call.status === 'awaiting_approval') return '等待审批'
  if (call.tool_name === 'delegate_agent') return '子 Agent 协作中'
  if (call.tool_name === 'model_request') return data(call).next_retry_at ? '等待重试' : '正在生成'
  return activityLabel(call) + '中'
})
function legacySources(call: ToolCall): SourceChunk[] {
  if (!call.result) return []
  try {
    const parsed = JSON.parse(call.result) as { chunks?: unknown }
    const unique = new Map<number, SourceChunk>()
    if (Array.isArray(parsed?.chunks)) {
      for (const chunk of parsed.chunks) {
        if (chunk && Number.isSafeInteger(chunk.index) && chunk.index > 0
          && typeof chunk.content === 'string' && chunk.content.trim() && typeof chunk.document_name === 'string'
          && !unique.has(chunk.index)) {
          unique.set(chunk.index, {
            index: chunk.index, content: chunk.content, document_name: chunk.document_name || '未命名文档',
            similarity: typeof chunk.similarity === 'number' ? chunk.similarity : null,
          })
        }
      }
    }
    return [...unique.values()]
  } catch { return [] }
}
const sourceChunks = computed(() => {
  const unique = new Map<number, SourceChunk>()
  for (const call of calls.value) {
    if (call.status !== 'completed') continue
    const sources = call.tool_name === 'auto_knowledge_retrieval' ? legacySources(call) : call.source_chunks ?? []
    for (const chunk of sources) {
      if (!unique.has(chunk.index)) unique.set(chunk.index, chunk)
    }
  }
  return [...unique.values()].sort((first, second) => first.index - second.index)
})
watch(sourceChunks, chunks => emit('auto-chunks', chunks), { immediate: true })
const now = ref(Date.now())
const waitingRetry = computed(() => calls.value.some(call => call.tool_name === 'model_request' && call.status === 'running' && data(call).next_retry_at))
watch(waitingRetry, (waiting, _, onCleanup) => {
  if (!waiting) return
  now.value = Date.now()
  const clock = setInterval(() => { now.value = Date.now() }, POLL_MS)
  onCleanup(() => clearInterval(clock))
})
function remaining(call: ToolCall): number {
  return Math.max(0, Math.ceil((Date.parse(data(call).next_retry_at ?? '') - now.value) / 1000)) || 0
}
async function load(): Promise<void> {
  clearTimeout(timer)
  const token = ++generation
  loading.value = true
  error.value = ''
  try {
    const rows = await getToolCalls(props.runId)
    if (!alive || token !== generation) return
    calls.value = rows
    hasLoaded.value = true
  } catch (value) {
    if (alive && token === generation) {
      calls.value = []
      error.value = value instanceof Error ? value.message : '暂时无法读取工具记录'
    }
  } finally {
    if (alive && token === generation) {
      loading.value = false
      // 仅轮询活动消息，收起或没有业务事件时也能发现新的进展。
      if (props.messageStatus === 'streaming' && !error.value) {
        timer = setTimeout(() => { void load() }, POLL_MS)
      }
    }
  }
}
const priorIds = computed(() => (props.priorRuns ?? []).map(run => run.runId).join(','))
async function loadHistory(): Promise<void> {
  const token = ++historyGeneration
  historyError.value = ''
  previousCalls.value = {}
  if (!opened.value || !props.priorRuns?.length) return
  const ids = props.priorRuns.map(run => run.runId)
  const results = await Promise.allSettled(ids.map(id => getToolCalls(id)))
  if (!alive || historyGeneration !== token) return
  const records: Record<string, ToolCall[]> = {}
  results.forEach((result, index) => {
    if (result.status === 'fulfilled') records[ids[index]] = result.value
    else historyError.value = '部分前序执行记录未能读取'
  })
  previousCalls.value = records
}
function retry(): void {
  if (error.value) void load()
  if (historyError.value) void loadHistory()
}
function collapse(event: KeyboardEvent): void {
  const details = event.currentTarget as HTMLDetailsElement
  details.open = false
  opened.value = false
  details.querySelector('summary')?.focus({ preventScroll: true })
}
function toggle(event: Event): void {
  if (event.target !== event.currentTarget) return
  const open = (event.target as HTMLDetailsElement).open
  if (open === opened.value) return
  opened.value = open
  if (open && props.hasActivity !== false && !hasLoaded.value && !loading.value) void load()
}
watch([opened, priorIds], () => { void loadHistory() }, { immediate: true })
function shouldLoad(): boolean {
  return props.messageStatus === 'streaming' ||
    (props.hasActivity !== false && Boolean(opened.value || props.preload))
}
onMounted(() => { if (shouldLoad()) void load() })
watch(() => [props.messageStatus, props.preload, props.hasActivity] as const, (_, [previous]) => {
  if (shouldLoad() || previous === 'streaming') void load()
})
onBeforeUnmount(() => { alive = false; generation++; historyGeneration++; clearTimeout(timer) })
</script>

<template>
  <details
    v-if="showProcess"
    class="tool-calls"
    :open="opened"
    @toggle="toggle"
    @keydown.esc.stop="collapse"
  >
    <summary class="tool-calls__heading">
      <span v-if="activeStage || summary">{{ activeStage || summary }} · </span>
      <span v-if="steps.length">计划 {{ steps.filter(step => step.status === 'completed').length }}/{{ steps.length }} · </span>
      <span v-if="agents.length">子 Agent {{ agents.length }} · </span>
      <span v-if="error || historyError">记录读取失败 · </span>
      <span v-else-if="unsuccessful">{{ unsuccessful }} 步未完成 · </span>
      <span v-else-if="timeline.length && (!priorRuns.length || opened)">{{ timeline.length }} 步 · </span>
      {{ opened ? '收起执行过程' : '查看执行过程' }}
      <i
        aria-hidden="true"
        class="tool-calls__chevron"
      />
    </summary>
    <p
      v-if="error || historyError"
      class="tool-calls__error"
      role="alert"
    >
      {{ error || historyError }}
      <button
        type="button"
        @click="retry"
      >
        重新读取
      </button>
    </p>
    <p
      v-if="loading && !timeline.length"
      class="tool-calls__hint"
    >
      正在读取执行记录…
    </p>
    <p
      v-else-if="!timeline.length && !error && !historyError && !hasWork && !steps.length && !agents.length"
      class="tool-calls__hint"
    >
      本次回答尚无工具调用记录。
    </p>
    <ExecutionProgress
      :steps="steps"
      :agents="agents"
    />
    <ol
      v-if="timeline.length"
      class="tool-calls__list"
      aria-label="执行时间线"
    >
      <li
        v-for="item in timeline"
        :key="item.id"
        class="tool-calls__item"
        :data-icon="item.icon"
      >
        <span
          class="tool-calls__icon"
          aria-hidden="true"
        >
          <svg
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.6"
            stroke-linejoin="round"
            stroke-linecap="round"
          ><path :d="icons[item.icon]" /></svg>
        </span>
        <div class="tool-calls__entry">
          <div class="tool-calls__line">
            <strong>{{ item.title }}</strong>
            <small v-if="item.call && (item.call.status !== 'completed' || item.call.approval_required || item.title === activityLabel(item.call))">
              {{ statusText(item.call) }}<template v-if="item.duration"> · {{ item.duration }}</template><template v-if="item.call.approval_required"> · 需审批</template>
            </small>
          </div>
          <p
            v-if="item.detail"
            class="tool-calls__result"
          >
            {{ item.detail }}
          </p>
          <a
            v-if="item.meetingInvite"
            class="tool-calls__meeting-invite"
            :href="item.meetingInvite"
            target="_blank"
            rel="noopener noreferrer"
          >打开腾讯会议邀请</a>
          <ul
            v-if="item.sources?.length"
            class="tool-calls__sources"
            aria-label="网页来源"
          >
            <li
              v-for="source in item.sources"
              :key="source.url"
            >
              <a
                :href="source.url"
                target="_blank"
                rel="noopener noreferrer"
              >{{ source.title }}</a>
            </li>
          </ul>
          <div
            v-if="item.choices?.length || item.note"
            class="tool-calls__confirmation"
          >
            <span
              v-for="choice in item.choices"
              :key="choice"
              class="tool-calls__choice"
            ><span aria-hidden="true">✓ </span>{{ choice }}</span>
            <span v-if="item.note">补充：{{ item.note }}</span>
          </div>
          <p
            v-if="item.call?.tool_name === 'model_request' && item.call.status === 'running'"
            class="tool-calls__hint"
            role="status"
          >
            网络异常，{{ remaining(item.call) }} 秒后重试 · 已请求 {{ data(item.call).attempt }}/{{ data(item.call).max_attempts }} 次
          </p>
          <p
            v-else-if="item.call?.error_code && (item.call.status !== 'cancelled' || item.call.error_code === 'CONNECTOR_OUTCOME_UNKNOWN')"
            class="tool-calls__hint"
          >
            {{ errors[item.call.error_code] ?? (item.call.tool_name === 'model_request' ? '模型请求失败，可在当前对话重试。' : '操作未完成') }}
          </p>
          <details
            v-if="item.call?.status === 'failed' || item.call?.error_code === 'CONNECTOR_OUTCOME_UNKNOWN'"
            class="tool-calls__diagnostic"
          >
            <summary>诊断信息</summary>
            <div>
              <span v-if="item.call.error_code">错误码 <code>{{ item.call.error_code }}</code></span>
              <span>诊断编号 <code data-diagnostic-id>{{ item.id }}</code></span>
              <button
                type="button"
                @click="copyId(item.id, $event)"
              >
                复制诊断编号
              </button>
              <span
                v-if="copyFeedback?.id === item.id"
                role="status"
              >{{ copyFeedback.message }}</span>
            </div>
          </details>
        </div>
      </li>
    </ol>
    <slot />
  </details>
  <p
    v-else-if="messageStatus === 'interrupted'"
    class="tool-calls__hint"
    role="status"
  >
    {{ summary || '本轮生成已中断' }}
  </p>
  <div
    v-if="objectLinks.length"
    class="tool-calls__objects"
    aria-label="操作结果"
  >
    <RouterLink
      v-for="link in objectLinks"
      :key="link.callId"
      :to="link.to"
    >
      {{ link.label }}
    </RouterLink>
  </div>
</template>

<style scoped lang="scss">
@use '../styles/variables' as *;
.tool-calls {
  margin: 10px 0 16px; min-width: 0; font-size: 13px;
  &[open] { padding-bottom: 10px; border-bottom: 1px solid $line; }
  &__heading {
    display: flex; flex-wrap: wrap; align-items: center; gap: 4px; min-height: 28px; width: fit-content;
    color: $muted; cursor: pointer; list-style: none;
    &::-webkit-details-marker { display: none; }
    &:focus-visible { outline: 2px solid $green; outline-offset: 3px; }
  }
  &__chevron { width: 7px; height: 7px; margin: 0 3px 3px 6px; border: solid currentColor; border-width: 0 1.5px 1.5px 0; transform: rotate(45deg); }
  &[open] > &__heading &__chevron { margin-bottom: -3px; transform: rotate(225deg); }
  &__list { padding: 0; margin: 12px 0 0; list-style: none; }
  &__heading:hover { color: $ink; }
  &__item { position: relative; display: grid; grid-template-columns: 26px minmax(0, 1fr); gap: 12px; }
  &__item:not(:last-child) { padding-bottom: 18px; }
  &__item:not(:last-child)::after { position: absolute; inset: 24px auto 0 12px; width: 2px; content: ''; background: $line; }
  &__icon { display: grid; place-items: center; align-self: start; width: 26px; height: 26px; color: $green; background: $sidebar; border-radius: 50%; }
  &__icon svg { width: 16px; height: 16px; }
  &__item[data-icon="warning"] &__icon { color: $log-warning; background: $log-warning-bg; }
  &__entry { align-self: center; min-width: 0; overflow-wrap: anywhere; }
  &__line { display: flex; flex-wrap: wrap; gap: 3px 9px; align-items: baseline; color: $ink; line-height: 1.75; strong { font-size: 14px; } small { color: $muted; } }
  &__result, &__hint, &__error { margin: 3px 0 0; color: $muted; line-height: 1.65; overflow-wrap: anywhere; }
  &__meeting-invite { display: inline-block; margin-block-start: 3px; color: $green; }
  &__sources { margin: 4px 0 0; padding-inline-start: 1.1rem; color: $muted; line-height: 1.65; }
  &__error { color: $log-error; }
  &__confirmation { display: flex; flex-wrap: wrap; align-items: center; gap: 5px 10px; margin-top: 3px; color: $muted; white-space: pre-wrap; }
  &__choice { padding: 2px 7px; border-radius: 4px; background: $selection; color: $green; }
  &__diagnostic { font-size: 12px; color: $muted; margin: 3px 0 0; summary { cursor: pointer; } div { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 8px; } }
  &__objects { display: flex; flex-wrap: wrap; gap: 8px 16px; margin: 8px 0 12px; font-size: 13px; a { color: $green; } }
  button { color: $green; background: transparent; border: 0; text-decoration: underline; }
}
</style>
