import { ApiError, requestJson } from './client'

export interface MemoryReference {
  id: string
  scope: 'personal' | 'project'
  version: number
}
export interface MemoryChoice {
  enabled?: boolean
  excluded_ids?: string[]
}
export interface MemoryEntry {
  id: string
  project_id: string | null
  content: string
  enabled: boolean
  version: number
  updated_at: string
}
export interface MemoryLibrary {
  enabled: boolean
  project_id: string | null
  project_name: string | null
  items: MemoryEntry[]
  max_active: number
  max_per_scope: number
  max_content: number
}

const path = '/api/chat/memories'
function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}
function positive(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0
}
function invalid(): never {
  throw new ApiError('记忆数据格式无效，请刷新后重试', 502)
}
function entry(value: unknown): MemoryEntry {
  if (!record(value) || typeof value.id !== 'string' || typeof value.content !== 'string'
    || typeof value.enabled !== 'boolean' || !positive(value.version) || typeof value.updated_at !== 'string'
    || !(value.project_id === null || typeof value.project_id === 'string')) return invalid()
  return {
    id: value.id, content: value.content, enabled: value.enabled, version: value.version,
    project_id: value.project_id, updated_at: value.updated_at,
  }
}
export function readMemoryRefs(value: unknown): MemoryReference[] {
  if (!Array.isArray(value)) return invalid()
  return value.map(ref => {
    if (!record(ref) || typeof ref.id !== 'string' || !positive(ref.version)
      || !(ref.scope === 'project' || ref.scope === 'personal')) return invalid()
    return { id: ref.id, scope: ref.scope, version: ref.version }
  })
}

export async function getMemories(conversationId: string, projectId?: string): Promise<MemoryLibrary> {
  const query = new URLSearchParams()
  if (conversationId) query.set('conversation_id', conversationId)
  else if (projectId) query.set('project_id', projectId)
  const data = await requestJson(path + (query.size ? '?' + query : ''))
  if (!record(data) || typeof data.enabled !== 'boolean' || !Array.isArray(data.items)
    || !(data.project_id === null || typeof data.project_id === 'string')
    || !(data.project_name === null || typeof data.project_name === 'string')
    || !positive(data.max_active) || !positive(data.max_per_scope) || !positive(data.max_content)) return invalid()
  const items = data.items.map(entry)
  if (items.some(item => item.project_id !== null && item.project_id !== data.project_id)) return invalid()
  return {
    enabled: data.enabled, project_id: data.project_id, project_name: data.project_name, items,
    max_active: data.max_active, max_content: data.max_content, max_per_scope: data.max_per_scope,
  }
}
export async function saveMemory(input: Pick<MemoryEntry, 'content' | 'project_id'>): Promise<MemoryEntry> {
  return entry(await requestJson(path, { method: 'POST', body: JSON.stringify(input) }))
}
export async function updateMemory(item: MemoryEntry, change: { content?: string; enabled?: boolean }): Promise<MemoryEntry> {
  return entry(await requestJson(path + '/' + encodeURIComponent(item.id), {
    method: 'PATCH', body: JSON.stringify({ ...change, version: item.version }),
  }))
}
export async function deleteMemory(item: MemoryEntry): Promise<void> {
  await requestJson(path + '/' + encodeURIComponent(item.id) + '?version=' + item.version, { method: 'DELETE' })
}
export async function switchMemory(enabled: boolean): Promise<boolean> {
  const data = await requestJson(path + '/settings', { method: 'PUT', body: JSON.stringify({ enabled }) })
  if (!record(data) || typeof data.enabled !== 'boolean') return invalid()
  return data.enabled
}
