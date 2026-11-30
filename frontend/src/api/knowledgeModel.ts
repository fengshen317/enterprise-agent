import { ApiError, requestJson } from './client'

const settingsPath = '/api/admin/knowledge-model'
const modelSetupTimeout = 90_000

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
