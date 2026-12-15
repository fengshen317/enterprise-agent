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
export interface Capabilities {
  providers?: Record<string, string>
  options: { id: string; name: string; roles: string[]; address?: string; credential_ref?: string | null }[]
  defaults: Record<string,string>
}
const capabilityPath = '/api/admin/model-capabilities'
export async function getCapabilities(): Promise<Capabilities> {
  return await requestJson(capabilityPath) as Capabilities
}
export async function setCapability(role: string, profile: string | null): Promise<Capabilities> {
  return await requestJson(capabilityPath, { method: 'PUT', body: JSON.stringify({ role, profile }) }) as Capabilities
}

export function credentialQuery(ref?: string) {
  return ref ? '?credential_ref=' + encodeURIComponent(ref) : ''
}

export async function keyPreview(url: string, source: string): Promise<string> {
  const result = await requestJson('/api/admin/provider-key/preview' + credentialQuery(source), {
    method: 'POST', body: JSON.stringify({ url }),
  }) as { masked: string }
  return result.masked
}

export async function readModels(url: string, apiKey: string, personal = false, source?: string): Promise<CatalogItem[]> {
  return await requestJson(personal ? '/api/me/models/catalog' : '/api/admin/model-catalog' + credentialQuery(source), {
    method: 'POST', body: JSON.stringify({ url, api_key: apiKey }),
  }, 16000) as CatalogItem[]
}

export async function measureVector(url: string, apiKey: string, model: string, source?: string): Promise<NativeEmbeddingProbe> {
  return await requestJson('/api/admin/knowledge-embedding/measure' + credentialQuery(source), {
    method: 'POST', body: JSON.stringify({ url, api_key: apiKey, model }),
  }, 90000) as NativeEmbeddingProbe
}

export async function mediaModels(): Promise<MediaModel[]> {
  return await requestJson('/api/admin/media-models') as MediaModel[]
}

export async function saveMedia(url: string, apiKey: string, model: string, kind: string, source?: string): Promise<MediaModel> {
  return await requestJson('/api/admin/media-models' + credentialQuery(source), {
    method: 'PUT', body: JSON.stringify({ url, api_key: apiKey, model, kind }),
  }) as MediaModel
}

export function modelLimits(item: CatalogItem): string {
  return [`上下文 ${item.context ?? '未知'}`, `最大输入 ${item.max_input ?? '未知'}`,
    `最大输出 ${item.max_output ?? '未知'}`].join(' · ') + '（Token）'
}

export async function rotateProviderKey(url: string, apiKey: string, create = false): Promise<number> {
  const result = await requestJson('/api/admin/provider-key' + (create ? '?create=true' : ''), {
    method: 'PUT', body: JSON.stringify({ url, api_key: apiKey }),
  }, 30000) as { updated: number }
  return result.updated
}

export interface ProviderReport {
  checked_at: string
  code: string
  message: string
  count: number
}
const healthPath = '/api/admin/provider-key/health'

export async function providerReports(): Promise<Record<string, ProviderReport>> {
  return await requestJson(healthPath) as Record<string, ProviderReport>
}

export async function checkProvider(url: string, source: string): Promise<ProviderReport> {
  return await requestJson(healthPath + credentialQuery(source), {
    method: 'POST', body: JSON.stringify({ url }),
  }, 10000) as ProviderReport
}
