import { parseSnapshot, type Snapshot } from './chat'
import { ApiError, requestJson } from './client'

export const chatWorkStatuses = {
  running: '进行中',
  waiting_login: '等待登录',
  waiting_input: '等待补充',
  waiting_browser: '等待浏览器',
  retryable: '可重试',
  blocked: '遇到卡点',
  completed: '已完成',
  cancelled: '已取消',
} as const

export const chatWorkStepStatuses = {
  completed: '已完成',
  running: '进行中',
  waiting: '等待处理',
  failed: '未完成',
  cancelled: '已取消',
} as const

export type ChatWorkStatus = keyof typeof chatWorkStatuses
export type ChatWorkStepStatus = keyof typeof chatWorkStepStatuses

export interface ChatWorkStep {
  id: string
  title: string
  status: ChatWorkStepStatus
  detail: string | null
  source_url: string | null
  facts: Array<{ label: string; value: string }>
  reason: string | null
  started_at: string | null
  finished_at: string | null
}

export interface ChatWork {
  id: string
  conversation_id: string
  run_id: string
  title: string
  status: ChatWorkStatus
  reason: string | null
  updated_at: string
  steps: ChatWorkStep[]
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

function nullableString(value: unknown): boolean {
  return value === null || typeof value === 'string'
}

function invalid(): never {
  throw new ApiError('任务进度数据格式不正确，请重新读取', 502)
}

function validStep(value: unknown): value is ChatWorkStep {
  return record(value) && typeof value.id === 'string' && typeof value.title === 'string'
    && typeof value.status === 'string' && Object.hasOwn(chatWorkStepStatuses, value.status)
    && ['detail', 'source_url', 'reason', 'started_at', 'finished_at'].every(key => nullableString(value[key]))
    && Array.isArray(value.facts) && value.facts.every(fact =>
      record(fact) && typeof fact.label === 'string' && typeof fact.value === 'string')
}

function validTask(value: unknown): value is ChatWork {
  return record(value) && ['id', 'conversation_id', 'run_id', 'title', 'updated_at'].every(key => typeof value[key] === 'string')
    && typeof value.status === 'string' && Object.hasOwn(chatWorkStatuses, value.status)
    && nullableString(value.reason) && Array.isArray(value.steps) && value.steps.every(validStep)
}

function parseTasks(value: unknown): ChatWork[] {
  if (!Array.isArray(value) || !value.every(validTask)) return invalid()
  return value
}

export function isWaitingForChatWorkCard(status: ChatWorkStatus): boolean {
  return status === 'waiting_login' || status === 'waiting_input' || status === 'waiting_browser'
}

export async function listConversationWork(conversationId: string): Promise<ChatWork[]> {
  return parseTasks(await requestJson('/api/conversations/' + encodeURIComponent(conversationId) + '/work'))
}

export async function listPendingWork(): Promise<ChatWork[]> {
  return parseTasks(await requestJson('/api/chat-work/pending'))
}

export async function retryChatWork(taskId: string, runId: string): Promise<Snapshot> {
  return parseSnapshot(await requestJson('/api/chat-work/' + encodeURIComponent(taskId) + '/retry', {
    method: 'POST',
    body: JSON.stringify({ run_id: runId }),
  }))
}
