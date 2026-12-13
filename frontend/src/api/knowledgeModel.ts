import { credentialQuery } from './modelDiscovery'
import { ApiError, requestJson } from './client'

const settingsPath = '/api/admin/knowledge-model'
const nativeSettingsPath = '/api/admin/knowledge-embedding'
const visualSettingsPath = '/api/admin/knowledge-visual'
const modelSetupTimeout = 90_000

export interface NativeEmbeddingSetup {
  url: string
  model: string
  revision: string
  dimensions: number
  api_key?: string
  clear_key?: boolean
}

export interface NativeEmbeddingProfile extends Omit<NativeEmbeddingSetup, 'api_key' | 'clear_key'> {
  id: string
  has_key: boolean
  source: 'deployment' | 'saved'
  available_to_members: boolean
  reference_count: number
}

export interface NativeEmbeddingSettings {
  active: NativeEmbeddingProfile
  profiles: NativeEmbeddingProfile[]
}

export interface NativeEmbeddingProbe {
  ok: boolean
  actual_dimensions: number | null
  latency_ms: number
  message: string
}

export interface KnowledgeVisualProfile {
  url: string
  model: string
  revision: string
  enabled: boolean
}

export interface KnowledgeVisualSettings {
  profile: KnowledgeVisualProfile | null
  source: 'deployment' | 'saved' | 'unset'
  active_profile_id?: string | null
  profiles?: { id: string; profile: KnowledgeVisualProfile; source: 'deployment' | 'saved'; reference_count?: number }[]
}

export interface KnowledgeVisualProbe {
  ok: boolean
  latency_ms: number
  message: string
}

export async function getKnowledgeVisualSettings(): Promise<KnowledgeVisualSettings> {
  return await requestJson(visualSettingsPath) as KnowledgeVisualSettings
}

export async function testKnowledgeVisualSettings(profile: KnowledgeVisualProfile): Promise<KnowledgeVisualProbe> {
  return await requestJson(visualSettingsPath + '/test', { method: 'POST', body: JSON.stringify(profile) }) as KnowledgeVisualProbe
}

export async function saveKnowledgeVisualSettings(profile: KnowledgeVisualProfile): Promise<KnowledgeVisualSettings> {
  return await requestJson(visualSettingsPath, { method: 'PUT', body: JSON.stringify(profile) }) as KnowledgeVisualSettings
}

function isNativeEmbeddingProfile(value: unknown): value is NativeEmbeddingProfile {
  if (typeof value !== 'object' || value === null) return false
  const profile = value as Partial<NativeEmbeddingProfile>
  return typeof profile.url === 'string' && typeof profile.model === 'string' && typeof profile.revision === 'string'
    && typeof profile.id === 'string'
    && typeof profile.dimensions === 'number' && Number.isInteger(profile.dimensions) && profile.dimensions > 0
    && typeof profile.has_key === 'boolean' && (profile.source === 'deployment' || profile.source === 'saved')
    && typeof profile.available_to_members === 'boolean' && typeof profile.reference_count === 'number'
}

function parseNativeEmbeddingSettings(value: unknown): NativeEmbeddingSettings {
  if (typeof value === 'object' && value !== null && 'active' in value && 'profiles' in value
    && isNativeEmbeddingProfile(value.active) && Array.isArray(value.profiles)
    && value.profiles.every(isNativeEmbeddingProfile)) {
    return { active: value.active, profiles: value.profiles }
  }
  throw new ApiError('原生向量模型配置响应格式不正确', 502)
}

export async function getNativeEmbeddingSettings(): Promise<NativeEmbeddingSettings> {
  return parseNativeEmbeddingSettings(await requestJson(nativeSettingsPath))
}

export async function saveNativeEmbeddingSettings(setup: NativeEmbeddingSetup, source?: string): Promise<NativeEmbeddingSettings> {
  return parseNativeEmbeddingSettings(await requestJson(
    nativeSettingsPath + credentialQuery(source), { method: 'PUT', body: JSON.stringify(setup) }, modelSetupTimeout,
  ))
}

export async function testNativeEmbeddingSettings(setup: NativeEmbeddingSetup): Promise<NativeEmbeddingProbe> {
  const value = await requestJson(
    `${nativeSettingsPath}/test`, { method: 'POST', body: JSON.stringify(setup) }, modelSetupTimeout,
  )
  if (typeof value === 'object' && value !== null && 'ok' in value && typeof value.ok === 'boolean'
    && 'actual_dimensions' in value && (value.actual_dimensions === null || (
      typeof value.actual_dimensions === 'number' && Number.isInteger(value.actual_dimensions)
    ))
    && 'latency_ms' in value && typeof value.latency_ms === 'number' && Number.isFinite(value.latency_ms)
    && 'message' in value && typeof value.message === 'string') {
    return {
      ok: value.ok, actual_dimensions: value.actual_dimensions, latency_ms: value.latency_ms, message: value.message,
    }
  }
  throw new ApiError('原生向量模型测试响应格式不正确', 502)
}

export async function setNativeEmbeddingAvailability(profileId: string, available: boolean): Promise<NativeEmbeddingSettings> {
  return parseNativeEmbeddingSettings(await requestJson(
    `${nativeSettingsPath}/${encodeURIComponent(profileId)}/availability`,
    { method: 'PATCH', body: JSON.stringify({ available_to_members: available }) }, modelSetupTimeout,
  ))
}

export type EmbeddingPreset = 'siliconflow_bge_m3' | 'openai_small' | 'compatible'

export interface ActiveEmbedding {
  provider: string
  name: string
  instance: string
}

export interface EmbeddingStatus {
  state: 'not_connected' | 'needs_model' | 'ready'
  model: ActiveEmbedding | null
  environment_override: string
  legacy_enabled?: boolean
  native_model?: { name: string; revision: string; dimensions: number } | null
}

export type TextModelStatus = Pick<EmbeddingStatus, 'state' | 'model'>
export interface RagflowAdminAccess { local_url: string; local_port: number }

export interface EmbeddingSetup {
  preset: EmbeddingPreset
  api_key: string
  base_url?: string
  model_name?: string
  dimension?: number
  batch_size?: number
  max_tokens?: number
}

function parseStatus(value: unknown): EmbeddingStatus {
  if (typeof value !== 'object' || value === null) throw new ApiError('知识库模型响应格式不正确', 502)
  const status = value as Partial<EmbeddingStatus>
  if (status.state !== 'not_connected' && status.state !== 'needs_model' && status.state !== 'ready') {
    throw new ApiError('知识库模型状态不正确', 502)
  }
  if (typeof status.environment_override !== 'string'
    || (status.legacy_enabled !== undefined && typeof status.legacy_enabled !== 'boolean')
    || (status.native_model != null && (
      typeof status.native_model.name !== 'string' || typeof status.native_model.revision !== 'string'
      || !Number.isInteger(status.native_model.dimensions) || status.native_model.dimensions < 1
    ))
    || (status.model !== null && (
      !status.model || typeof status.model.provider !== 'string'
      || typeof status.model.name !== 'string' || typeof status.model.instance !== 'string'
    ))) {
    throw new ApiError('知识库模型信息不正确', 502)
  }
  return status as EmbeddingStatus
}

export async function getEmbeddingStatus(): Promise<EmbeddingStatus> {
  return parseStatus(await requestJson(settingsPath))
}

export async function saveEmbedding(setup: EmbeddingSetup): Promise<EmbeddingStatus> {
  return parseStatus(await requestJson(
    settingsPath,
    { method: 'POST', body: JSON.stringify(setup) },
    modelSetupTimeout,
  ))
}

function parseTextStatus(value: unknown): TextModelStatus {
  if (typeof value !== 'object' || value === null) throw new ApiError('解析辅助模型响应格式不正确', 502)
  const checked = parseStatus({ ...value, environment_override: '' })
  return { state: checked.state, model: checked.model }
}

export async function getTextModelStatus(): Promise<TextModelStatus> {
  return parseTextStatus(await requestJson(settingsPath + '/text'))
}

export async function syncTextModel(): Promise<TextModelStatus> {
  // 候选注册、真实文本调用和默认切换分别等待上游，需覆盖整个配置过程。
  return parseTextStatus(await requestJson(settingsPath + '/text', { method: 'POST' }, 120_000))
}

export async function getRagflowAdminAccess(): Promise<RagflowAdminAccess> {
  const value = await requestJson(settingsPath + '/access')
  if (typeof value !== 'object' || value === null || !('local_url' in value) || !('local_port' in value)
    || typeof value.local_url !== 'string' || !Number.isInteger(value.local_port)
    || Number(value.local_port) < 1 || Number(value.local_port) > 65535) {
    throw new ApiError('RAGFlow 后台入口响应格式不正确', 502)
  }
  const port = Number(value.local_port)
  // 入口是部署电脑的回环地址，不能由响应注入任意外部网址。
  if (value.local_url !== `http://127.0.0.1:${port}/admin`) throw new ApiError('RAGFlow 后台地址不正确', 502)
  return { local_url: value.local_url, local_port: port }
}

export async function openRagflowAdmin(): Promise<string> {
  const value = await requestJson('/api/admin/ragflow/open', { method: 'POST' })
  if (typeof value !== 'object' || value === null || !('url' in value) || typeof value.url !== 'string') {
    throw new ApiError('RAGFlow 后台入口响应格式不正确', 502)
  }
  const target = new URL(value.url)
  // 后台脚本只运行在同主机的独立源，防止配置错误承载到工作台源或外部站点。
  if (target.hostname !== window.location.hostname || target.origin === window.location.origin
    || target.protocol !== window.location.protocol || target.pathname !== '/ea-sso'
    || target.username || target.password || target.search || target.hash) {
    throw new ApiError('RAGFlow 后台地址不正确', 502)
  }
  return target.href
}
