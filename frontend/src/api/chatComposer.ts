import { ApiError, requestJson } from './client'

export interface ComposerOption { key: string; name: string }
export interface ComposerOptions {
  skills: ComposerOption[]
  connectors: ComposerOption[]
  capacity: number
  knowledge_available?: boolean
}
export interface ComposerSelection { model?: string; skills?: string[]; connectors?: string[]; knowledge_base_id?: string }
export interface ContextUsage {
  characters: number
  capacity: number
  can_compress: boolean
  summary_version: number
  model: string | null
  agent_profile_id: string | null
}
const COMPRESSION_TIMEOUT_MS = 610_000

function isRecord(value: unknown): value is Record<string, unknown> { return !!value && typeof value === 'object' }
function isOptionList(value: unknown): value is ComposerOption[] {
  return Array.isArray(value) && value.every(item => isRecord(item) && typeof item.key === 'string' && typeof item.name === 'string')
}
export async function getComposerOptions(agentId: string | null): Promise<ComposerOptions> {
  const body = await requestJson('/api/chat/composer-options' + (agentId ? '?agent_profile_id=' + encodeURIComponent(agentId) : ''))
  if (!isRecord(body) || !isOptionList(body.skills) || !isOptionList(body.connectors)
    || typeof body.capacity !== 'number' || body.capacity <= 0) throw new ApiError('问答能力响应格式无效', 502)
  return {
    skills: body.skills, connectors: body.connectors, capacity: body.capacity,
    ...(typeof body.knowledge_available === 'boolean' ? { knowledge_available: body.knowledge_available } : {}),
  }
}
function context(value: unknown): ContextUsage {
  if (!isRecord(value) || typeof value.characters !== 'number' || typeof value.capacity !== 'number' || value.capacity <= 0
    || typeof value.can_compress !== 'boolean' || typeof value.summary_version !== 'number'
    || !(value.model === null || typeof value.model === 'string') || !(value.agent_profile_id === null || typeof value.agent_profile_id === 'string')) {
    throw new ApiError('上下文统计响应格式无效', 502)
  }
  return value as unknown as ContextUsage
}
export async function getContextUsage(id: string): Promise<ContextUsage> {
  return context(await requestJson('/api/conversations/' + encodeURIComponent(id) + '/context'))
}
export async function compressContext(id: string, model?: string): Promise<ContextUsage> {
  return context(await requestJson('/api/conversations/' + encodeURIComponent(id) + '/context/compress',
    { method: 'POST', body: JSON.stringify({ model }) }, COMPRESSION_TIMEOUT_MS))
}
