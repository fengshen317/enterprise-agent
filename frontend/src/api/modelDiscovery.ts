import { requestJson } from './client'
import type { NativeEmbeddingProbe } from './knowledgeModel'

export interface CatalogItem {
  id: string
  kind: string
  inferred: boolean
  context: number | null
  max_input: number | null
  max_output: number | null
  dimensions: number | null
}
export interface MediaModel { url: string, model: string, kind: string, has_key: boolean }

export async function readModels(url: string, apiKey: string, personal = false): Promise<CatalogItem[]> {
  return await requestJson(personal ? '/api/me/models/catalog' : '/api/admin/model-catalog', {
    method: 'POST', body: JSON.stringify({ url, api_key: apiKey }),
  }, 16000) as CatalogItem[]
}

export async function measureVector(url: string, apiKey: string, model: string): Promise<NativeEmbeddingProbe> {
  return await requestJson('/api/admin/knowledge-embedding/measure', {
    method: 'POST', body: JSON.stringify({ url, api_key: apiKey, model }),
  }, 90000) as NativeEmbeddingProbe
}

export async function mediaModels(): Promise<MediaModel[]> {
  return await requestJson('/api/admin/media-models') as MediaModel[]
}

export async function saveMedia(url: string, apiKey: string, model: string, kind: string): Promise<MediaModel> {
  return await requestJson('/api/admin/media-models', {
    method: 'PUT', body: JSON.stringify({ url, api_key: apiKey, model, kind }),
  }) as MediaModel
}

export function modelLimits(item: CatalogItem): string {
  return [`上下文 ${item.context ?? '未知'}`, `最大输入 ${item.max_input ?? '未知'}`,
    `最大输出 ${item.max_output ?? '未知'}`].join(' · ') + '（Token）'
}
