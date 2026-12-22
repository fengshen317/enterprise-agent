import { ApiError, requestForm, requestJpeg, requestJson, scopedApiUrl } from './client'
import { writeDocument } from './documentWrites'
import type { LibraryCapability, LibraryPolicy } from './knowledgePermissions'

export type KnowledgeVisibility = 'workspace' | 'private'
export type DocumentControlKind = 'department' | 'project'
export const knowledgeBasePageSize = 50
export interface KnowledgeAccessMember {
  id: string
  username: string
  display_name: string
}
export const maxDocumentReaders = 50
export type PdfParseMethod = 'deepdoc' | 'mineru'
export interface ParserSettings {
  chunk_token_size: number
  delimiters: string[]
  overlapped_percent: number
  use_parent_child: boolean
  parent_child_delimiter: string
  pdf_parse_method: PdfParseMethod | null
  auto_keywords_top_n: number | null
  auto_questions_top_n: number | null
}
export interface KnowledgeBase {
  id: string
  name: string
  description: string
  visibility: KnowledgeVisibility
  control_kind?: DocumentControlKind | null
  control_owner?: string
  control_group_id?: string | null
  can_manage?: boolean
  capabilities?: LibraryCapability[]
  engine?: 'native' | 'ragflow'
  migration_phase?: 'staging' | 'trial' | 'released' | 'replay' | 'replay_legacy' | null
  status: string
  error_code: string | null
  parser_settings: ParserSettings
  parser_id: string
  embedding_model: string
  embedding_revision?: string
  vector_rebuild_status?: 'idle' | 'queued' | 'building' | 'validating' | 'completed' | 'failed'
  retrieval_top_k?: number
  retrieval_threshold?: number
  answer_model_profile_id?: string | null
  reranker_model_profile_id?: string | null
  inherit_reranker?: boolean
  native_parse_settings?: NativeParseSettings
  document_count: number
  chunk_count: number
  created_at: string
  updated_at: string
}
export interface ImagePolicy {
  mode: 'basic' | 'smart' | 'precise' | 'deep' | 'custom'
  ocr?: string | null
  vision: string | null
  multimodal: string | null
  charts: boolean
  tables: boolean
  clean: boolean
  review: boolean
}
export async function previewImage(kb: string, image: File, role: string, policy: ImagePolicy) {
  const form = new FormData()
  form.append('image', image)
  form.append('role', role)
  form.append('policy', JSON.stringify(policy))
  return await requestForm('/api/knowledge-bases/' + encodeURIComponent(kb) + '/image-preview', form) as {
    text: string; description: string
  }
}
export interface ChunkOptions {
  boundary: 'section' | 'step' | 'project' | 'paragraph' | 'figure'
  engine?: 'native' | 'deepdoc' | 'external' | null
  image_ocr?: boolean
  overlap_percent?: number
  token_target?: number | null
  deepdoc?: boolean
  page_vision?: boolean
  image_sentences: number
  table_sentences: number
  keywords: boolean
  questions: boolean
}
export interface NativeParseSettings {
  chunk_options?: ChunkOptions | null
  structure_enabled?: boolean
  parent_characters?: number
  image_policy?: ImagePolicy | null
  max_chunk_characters: number
  long_span_overlap_characters: number
  visual_parse_enabled?: boolean
  visual_profile_id?: string | null
}

// 试解析同步等待 OCR 与图表复核完成，普通上传仍使用原来的超时。
const PREVIEW_TIMEOUT_MS = 480_000
export async function previewDocument(kb: string, file: File, policy: NativeParseSettings): Promise<KnowledgeChunkItem[]> {
  const form = new FormData()
  form.append('file', file)
  form.append('include_source', 'true')
  form.append('policy', JSON.stringify(policy))
  const result = await requestForm('/api/knowledge-bases/' + encodeURIComponent(kb) + '/document-preview', form, { timeoutMs: PREVIEW_TIMEOUT_MS })
  if (!Array.isArray(result)) return invalid()
  return result as KnowledgeChunkItem[]
}

export interface KnowledgeVisualProfileChoice {
  id: string
  model: string
  revision: string
  source: 'deployment' | 'saved'
  enabled: boolean
}

export interface KnowledgeVisualProfileChoices {
  capabilities?: import('./modelDiscovery').Capabilities
  active_profile_id: string | null
  profiles: KnowledgeVisualProfileChoice[]
}

export async function getKnowledgeVisualProfileChoices(): Promise<KnowledgeVisualProfileChoices> {
  const value = await requestJson('/api/knowledge/visual-options')
  if (!record(value) || !nullableString(value.active_profile_id) || !Array.isArray(value.profiles)
    || !value.profiles.every(item => record(item) && typeof item.id === 'string'
      && typeof item.model === 'string' && typeof item.revision === 'string'
      && (item.source === 'deployment' || item.source === 'saved') && typeof item.enabled === 'boolean')) return invalid()
  return value as unknown as KnowledgeVisualProfileChoices
}
export interface KnowledgeBaseInput {
  name: string
  description: string
  visibility: KnowledgeVisibility
  control_kind?: DocumentControlKind
  control_publish_mode?: 'direct' | 'approval'
  control_owner?: string
  control_group_id?: string | null
  permissions?: LibraryPolicy
  parser_settings: ParserSettings
  parser_id: string
  embedding_model: string
  embedding_revision?: string
  language: string
}

export interface KnowledgeEmbeddingOption {
  model: string
  revision: string
  dimensions: number
  is_default: boolean
}

export interface KnowledgeAnswerModelOption {
  id: string
  name: string
  model_id: string
}

export async function getKnowledgeAnswerModelOptions(): Promise<KnowledgeAnswerModelOption[]> {
  const value = await requestJson('/api/knowledge/answer-model-options')
  if (!Array.isArray(value) || !value.every(item => record(item)
    && typeof item.id === 'string' && typeof item.name === 'string' && typeof item.model_id === 'string')) return invalid()
  return value as KnowledgeAnswerModelOption[]
}

export interface KnowledgeEmbeddingOptions {
  profiles: KnowledgeEmbeddingOption[]
  default_model: string
  default_revision: string
}

export interface KnowledgeVectorRebuild {
  id: string
  source_model: string
  source_revision: string
  target_model: string
  target_revision: string
  status: 'queued' | 'building' | 'validating' | 'completed' | 'failed'
  total_items: number
  completed_items: number
  failed_items: number
  error_code: string | null
  items: { document_id: string; document_name: string; status: string; error_code: string | null }[]
  created_at: string
  started_at: string | null
  finished_at: string | null
}

function parseVectorRebuild(value: unknown): KnowledgeVectorRebuild {
  if (!record(value) || typeof value.id !== 'string' || typeof value.source_model !== 'string'
    || typeof value.source_revision !== 'string' || typeof value.target_model !== 'string'
    || typeof value.target_revision !== 'string' || !['queued', 'building', 'validating', 'completed', 'failed'].includes(String(value.status))
    || !integerAtLeast(value.total_items, 0) || !integerAtLeast(value.completed_items, 0)
    || !integerAtLeast(value.failed_items, 0) || !nullableString(value.error_code)
    || !Array.isArray(value.items) || !value.items.every(item => record(item)
      && typeof item.document_id === 'string' && typeof item.document_name === 'string'
      && typeof item.status === 'string' && nullableString(item.error_code))
    || typeof value.created_at !== 'string' || !nullableString(value.started_at) || !nullableString(value.finished_at)) {
    return invalid()
  }
  return value as unknown as KnowledgeVectorRebuild
}

export async function startKnowledgeVectorRebuild(
  kbId: string, model: string, revision: string,
): Promise<KnowledgeVectorRebuild> {
  return parseVectorRebuild(await requestJson('/api/knowledge-bases/' + encodeURIComponent(kbId) + '/vector-rebuild', {
    method: 'POST', body: JSON.stringify({ model, revision }),
  }))
}

export async function getKnowledgeVectorRebuild(kbId: string): Promise<KnowledgeVectorRebuild | null> {
  const value = await requestJson('/api/knowledge-bases/' + encodeURIComponent(kbId) + '/vector-rebuild')
  return value === null ? null : parseVectorRebuild(value)
}

export async function getKnowledgeEmbeddingOptions(): Promise<KnowledgeEmbeddingOptions> {
  const value = await requestJson('/api/knowledge/embedding-options')
  if (typeof value !== 'object' || value === null || !('profiles' in value) || !Array.isArray(value.profiles)
    || !value.profiles.every(item => typeof item === 'object' && item !== null
      && 'model' in item && typeof item.model === 'string' && 'revision' in item && typeof item.revision === 'string'
      && 'dimensions' in item && typeof item.dimensions === 'number' && 'is_default' in item
      && typeof item.is_default === 'boolean') || !('default_model' in value) || typeof value.default_model !== 'string'
    || !('default_revision' in value) || typeof value.default_revision !== 'string') {
    throw new ApiError('向量模型选项响应格式不正确', 502)
  }
  return value as KnowledgeEmbeddingOptions
}
export interface KnowledgeDocument {
  id: string
  kb_id: string
  folder_id?: string | null
  restricted?: boolean
  version_number?: number | null
  version_root_id?: string | null
  original_available?: boolean
  preview_status?: 'pending' | 'ready' | 'failed' | null
  searchable?: boolean
  is_current?: boolean
  published_at?: string | null
  change_summary?: string | null
  uploaded_by_name?: string | null
  name: string
  mime: string
  size: number
  sha256: string
  status: string
  error_code: string | null
  progress: number
  error_message: string | null
  chunk_count: number
  token_count: number
  created_at: string
  updated_at: string
}
export interface KnowledgeFolder {
  id: string
  kb_id: string
  parent_id: string | null
  name: string
  created_at: string
  updated_at: string
}
export interface KnowledgeChunkItem {
  content: string
  reading_content?: string | null
  available: boolean
  ordinal?: number | null
  char_count?: number | null
  positions?: unknown[]
}
export interface KnowledgeChunkStrategy {
  id: string
  format: string
  description: string
  max_chunk_characters: number
  long_span_overlap_characters: number
  max_context_characters: number
}
export interface KnowledgeChunkPage {
  total: number
  offset: number
  limit: number
  chunks: KnowledgeChunkItem[]
  version_number?: number | null
  index_run_id?: string | null
  strategy?: KnowledgeChunkStrategy | null
}

export interface DocumentVersionDiff {
  lines: string[]
  truncated: boolean
  source?: 'original_text' | 'original_structure' | 'spreadsheet_structure' | 'extracted_text' | 'visual_only' | 'identical'
  coverage?: string
}
export interface RetrievalTestInput {
  query: string
  top_k: number
  threshold: number
}
export interface RetrievalTestChunk {
  content: string
  document_id: string
  document_name: string
  version_number?: number | null
  similarity: number | null
  positions: unknown[]
}
export interface RetrievalTestResult {
  effective_top_k: number
  chunks: RetrievalTestChunk[]
}

function record(value: unknown): value is Record<string, unknown> { return typeof value === 'object' && value !== null }
function invalid(): never { throw new ApiError('知识库接口返回格式不正确', 502) }
function nullableString(value: unknown): value is string | null { return value === null || typeof value === 'string' }
function nullableNumber(value: unknown): value is number | null { return value === null || typeof value === 'number' }
function nullableMethod(value: unknown): value is PdfParseMethod | null { return value === null || value === 'deepdoc' || value === 'mineru' }

function parseParser(value: unknown): ParserSettings {
  if (!record(value) || typeof value.chunk_token_size !== 'number' || !Array.isArray(value.delimiters) || !value.delimiters.every(item => typeof item === 'string') || typeof value.overlapped_percent !== 'number' || typeof value.use_parent_child !== 'boolean' || typeof value.parent_child_delimiter !== 'string' || !nullableMethod(value.pdf_parse_method) || !nullableNumber(value.auto_keywords_top_n) || !nullableNumber(value.auto_questions_top_n)) return invalid()
  return value as unknown as ParserSettings
}

function parseBase(value: unknown): KnowledgeBase {
  if (!record(value) || typeof value.id !== 'string' || typeof value.name !== 'string' || typeof value.description !== 'string' || !['workspace', 'private'].includes(String(value.visibility)) || typeof value.status !== 'string' || !nullableString(value.error_code) || typeof value.parser_id !== 'string' || typeof value.embedding_model !== 'string' || typeof value.document_count !== 'number' || typeof value.chunk_count !== 'number' || typeof value.created_at !== 'string' || typeof value.updated_at !== 'string') return invalid()
  return { ...(value as unknown as KnowledgeBase), parser_settings: parseParser(value.parser_settings) }
}

export function parseDocument(value: unknown): KnowledgeDocument {
  if (!record(value) || typeof value.id !== 'string' || typeof value.kb_id !== 'string' || typeof value.name !== 'string' || typeof value.mime !== 'string' || typeof value.size !== 'number' || typeof value.sha256 !== 'string' || typeof value.status !== 'string' || !nullableString(value.error_code) || typeof value.progress !== 'number' || !nullableString(value.error_message) || typeof value.chunk_count !== 'number' || typeof value.token_count !== 'number' || typeof value.created_at !== 'string' || typeof value.updated_at !== 'string') return invalid()
  return value as unknown as KnowledgeDocument
}

function integerAtLeast(value: unknown, minimum: number): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= minimum
}

function isChunkStrategy(value: unknown): value is KnowledgeChunkStrategy {
  return record(value) && typeof value.id === 'string' && typeof value.format === 'string'
    && typeof value.description === 'string' && integerAtLeast(value.max_chunk_characters, 1)
    && integerAtLeast(value.long_span_overlap_characters, 0) && integerAtLeast(value.max_context_characters, 0)
}

function parseChunkPage(value: unknown): KnowledgeChunkPage {
  if (!record(value) || !integerAtLeast(value.total, 0) || !integerAtLeast(value.offset, 0) || !integerAtLeast(value.limit, 1)
    || (value.version_number != null && !integerAtLeast(value.version_number, 1))
    || (value.index_run_id != null && typeof value.index_run_id !== 'string')
    || (value.strategy != null && !isChunkStrategy(value.strategy))
    || !Array.isArray(value.chunks) || !value.chunks.every(item => record(item)
      && typeof item.content === 'string' && typeof item.available === 'boolean'
      && (item.ordinal == null || integerAtLeast(item.ordinal, 0))
      && (item.char_count == null || integerAtLeast(item.char_count, 0))
      && (item.positions === undefined || Array.isArray(item.positions)))) return invalid()
  return value as unknown as KnowledgeChunkPage
}

function parseRetrieval(value: unknown): RetrievalTestResult {
  if (!record(value) || typeof value.effective_top_k !== 'number' || !Number.isInteger(value.effective_top_k)
    || value.effective_top_k < 1 || value.effective_top_k > 50 || !Array.isArray(value.chunks)
    || !value.chunks.every(item => record(item) && typeof item.content === 'string'
      && typeof item.document_id === 'string' && typeof item.document_name === 'string'
      && (item.version_number == null || (typeof item.version_number === 'number'
        && Number.isSafeInteger(item.version_number) && item.version_number > 0))
      && nullableNumber(item.similarity) && Array.isArray(item.positions))) return invalid()
  return value as unknown as RetrievalTestResult
}

export async function listKnowledgeBases(offset = 0): Promise<KnowledgeBase[]> {
  const body = await requestJson('/api/knowledge-bases?offset=' + offset + '&limit=' + knowledgeBasePageSize)
  if (!Array.isArray(body)) return invalid()
  return body.map(parseBase)
}

export async function listAllKnowledgeBases(): Promise<KnowledgeBase[]> {
  const rows: KnowledgeBase[] = []
  for (let offset = 0; ; offset += knowledgeBasePageSize) {
    const page = await listKnowledgeBases(offset)
    rows.push(...page)
    if (page.length < knowledgeBasePageSize) return rows
  }
}

export async function getKnowledgeBase(id: string): Promise<KnowledgeBase> {
  return parseBase(await requestJson('/api/knowledge-bases/' + encodeURIComponent(id)))
}

export async function createKnowledgeBase(input: KnowledgeBaseInput): Promise<KnowledgeBase> {
  return parseBase(await requestJson('/api/knowledge-bases', { method: 'POST', body: JSON.stringify(input) }))
}

export async function updateKnowledgeBase(id: string, input: KnowledgeBaseInput): Promise<KnowledgeBase> {
  return parseBase(await requestJson('/api/knowledge-bases/' + encodeURIComponent(id), { method: 'POST', body: JSON.stringify(input) }))
}

export async function deleteKnowledgeBase(id: string): Promise<void> {
  await requestJson('/api/knowledge-bases/' + encodeURIComponent(id) + '/delete', { method: 'POST' })
}

export async function listKnowledgeDocuments(kbId: string): Promise<KnowledgeDocument[]> {
  // 状态同步可能顺序查询共享和受限两个数据集，每次上游等待最多 15 秒。
  let body: unknown
  try {
    body = await requestJson('/api/knowledge-bases/' + encodeURIComponent(kbId) + '/documents', {}, 40_000)
  } catch (error) {
    if (error instanceof ApiError && error.status === 408) {
      throw new ApiError('文档状态刷新超时，请稍后重试；已有文档不会因此被删除', 408, error.requestId)
    }
    throw error
  }
  if (!Array.isArray(body)) return invalid()
  return body.map(parseDocument)
}

export interface KnowledgeDocumentPage {
  items: KnowledgeDocument[]
  total: number
  file_types: string[]
  statuses: string[]
  has_pending: boolean
}

export async function listKnowledgeDocumentPage(kbId: string, filters: {
  q: string; fileType: string; status: string; offset: number; limit: number; refresh: boolean
}): Promise<KnowledgeDocumentPage> {
  const search = new URLSearchParams({
    q: filters.q, file_type: filters.fileType, status: filters.status,
    offset: String(filters.offset), limit: String(filters.limit), refresh: String(filters.refresh),
  })
  const body = await requestJson('/api/knowledge-bases/' + encodeURIComponent(kbId) + '/documents/page?' + search, {}, 40_000)
  if (!record(body) || !Array.isArray(body.items) || typeof body.total !== 'number'
    || !Array.isArray(body.file_types) || !body.file_types.every(value => typeof value === 'string')
    || !Array.isArray(body.statuses) || !body.statuses.every(value => typeof value === 'string')
    || typeof body.has_pending !== 'boolean') return invalid()
  return {
    items: body.items.map(parseDocument), total: body.total,
    file_types: body.file_types, statuses: body.statuses, has_pending: body.has_pending,
  }
}

export async function getKnowledgeDocument(id: string): Promise<KnowledgeDocument> {
  return parseDocument(await requestJson('/api/knowledge-documents/' + encodeURIComponent(id)))
}

export async function getDocumentPreviewPageCount(id: string, signal: AbortSignal): Promise<number | null> {
  const value = await requestJson(`/api/knowledge-documents/${encodeURIComponent(id)}/preview-page-count`, {
    signal, cache: 'no-store',
  })
  if (value === null || (typeof value === 'number' && Number.isInteger(value) && value > 0)) return value
  return invalid()
}

export async function listKnowledgeAccessMembers(kbId: string, query: string, offset: number, limit: number): Promise<KnowledgeAccessMember[]> {
  const search = new URLSearchParams({ q: query, offset: String(offset), limit: String(limit) })
  const body = await requestJson('/api/knowledge-bases/' + encodeURIComponent(kbId) + '/access-members?' + search.toString())
  if (!Array.isArray(body) || !body.every(item => record(item)
    && typeof item.id === 'string' && typeof item.username === 'string' && typeof item.display_name === 'string')) return invalid()
  return body as KnowledgeAccessMember[]
}

function parseReaders(body: unknown): string[] {
  if (!record(body) || !Array.isArray(body.user_ids) || !body.user_ids.every(id => typeof id === 'string')) return invalid()
  return body.user_ids as string[]
}

export async function getKnowledgeDocumentReaders(id: string): Promise<string[]> {
  return parseReaders(await requestJson('/api/knowledge-documents/' + encodeURIComponent(id) + '/readers'))
}

export async function setKnowledgeDocumentReaders(id: string, userIds: string[]): Promise<string[]> {
  return parseReaders(await requestJson('/api/knowledge-documents/' + encodeURIComponent(id) + '/readers', {
    method: 'POST',
    body: JSON.stringify({ user_ids: userIds }),
  }))
}

interface DocumentUploadOptions {
  idempotencyKey?: string
  onProgress?: (fraction: number) => void
}

function documentUploadOptions(options?: DocumentUploadOptions): Parameters<typeof requestForm>[2] {
  if (!options) return
  return {
    headers: options.idempotencyKey ? { 'Idempotency-Key': options.idempotencyKey } : undefined,
    onProgress: options.onProgress,
  }
}

export async function uploadKnowledgeDocument(
  kbId: string, file: File, readers?: string[], options?: DocumentUploadOptions, folderId?: string | null,
): Promise<KnowledgeDocument> {
  const form = new FormData()
  form.append('file', file)
  if (readers) form.append('readers', JSON.stringify({ user_ids: readers }))
  if (folderId) form.append('folder_id', folderId)
  return parseDocument(await requestForm('/api/knowledge-bases/' + encodeURIComponent(kbId) + '/documents', form, documentUploadOptions(options)))
}

function parseFolder(value: unknown): KnowledgeFolder {
  if (!record(value) || typeof value.id !== 'string' || typeof value.kb_id !== 'string'
    || !nullableString(value.parent_id) || typeof value.name !== 'string'
    || typeof value.created_at !== 'string' || typeof value.updated_at !== 'string') return invalid()
  return value as unknown as KnowledgeFolder
}

export async function listKnowledgeFolders(kbId: string): Promise<KnowledgeFolder[]> {
  const data = await requestJson('/api/knowledge-bases/' + encodeURIComponent(kbId) + '/folders')
  if (!Array.isArray(data)) return invalid()
  return data.map(parseFolder)
}

export async function createKnowledgeFolder(kbId: string, name: string, parentId: string | null): Promise<KnowledgeFolder> {
  return parseFolder(await requestJson('/api/knowledge-bases/' + encodeURIComponent(kbId) + '/folders', {
    method: 'POST', body: JSON.stringify({ name, parent_id: parentId }),
  }))
}

export async function renameKnowledgeFolder(kbId: string, folderId: string, name: string): Promise<KnowledgeFolder> {
  return parseFolder(await requestJson('/api/knowledge-bases/' + encodeURIComponent(kbId) + '/folders/' + encodeURIComponent(folderId), {
    method: 'PATCH', body: JSON.stringify({ name }),
  }))
}

export async function deleteKnowledgeFolder(kbId: string, folderId: string): Promise<void> {
  await requestJson('/api/knowledge-bases/' + encodeURIComponent(kbId) + '/folders/' + encodeURIComponent(folderId), {
    method: 'DELETE',
  })
}

export async function moveKnowledgeDocument(id: string, folderId: string | null): Promise<KnowledgeDocument> {
  return parseDocument(await requestJson('/api/knowledge-documents/' + encodeURIComponent(id) + '/folder', {
    method: 'PATCH', body: JSON.stringify({ folder_id: folderId }),
  }))
}

export async function moveKnowledgeDocuments(
  kbId: string, documentIds: string[], folderId: string | null,
): Promise<number> {
  const result = await requestJson('/api/knowledge-bases/' + encodeURIComponent(kbId) + '/documents/batch-folder', {
    method: 'PATCH', body: JSON.stringify({ document_ids: documentIds, folder_id: folderId }),
  })
  if (!record(result) || !integerAtLeast(result.moved, 0)) return invalid()
  return result.moved
}

export async function saveNativeParseSettings(kbId: string, settings: NativeParseSettings): Promise<KnowledgeBase> {
  return parseBase(await requestJson('/api/knowledge-bases/' + encodeURIComponent(kbId) + '/native-parse-settings', {
    method: 'PATCH', body: JSON.stringify(settings),
  }))
}

export async function saveKnowledgeRetrievalSettings(
  kbId: string, topK: number, threshold: number, answerModelProfileId?: string | null,
  rerankerModelProfileId?: string | null,
): Promise<KnowledgeBase> {
  return parseBase(await requestJson('/api/knowledge-bases/' + encodeURIComponent(kbId) + '/retrieval-settings', {
    method: 'PATCH', body: JSON.stringify({
      top_k: topK, threshold, answer_model_profile_id: answerModelProfileId ?? null,
      reranker_model_profile_id: rerankerModelProfileId === 'inherit' ? null : rerankerModelProfileId ?? null,
      inherit_reranker: rerankerModelProfileId === 'inherit',
    }),
  }))
}

export async function listDocumentVersions(id: string): Promise<KnowledgeDocument[]> {
  const result = await requestJson('/api/knowledge-documents/' + encodeURIComponent(id) + '/versions')
  if (!Array.isArray(result)) return invalid()
  return result.map(parseDocument)
}

export async function uploadDocumentVersion(
  id: string, file: File, changeSummary: string, options?: DocumentUploadOptions,
): Promise<KnowledgeDocument> {
  const form = new FormData()
  form.set('file', file)
  form.set('change_summary', changeSummary)
  return parseDocument(await requestForm('/api/knowledge-documents/' + encodeURIComponent(id) + '/versions', form, documentUploadOptions(options)))
}

export async function getDocumentVersionDiff(id: string, against: string): Promise<DocumentVersionDiff> {
  return parseDocumentVersionDiff(await requestJson('/api/knowledge-documents/' + encodeURIComponent(id) + '/version-diff?' + new URLSearchParams({ against })))
}

export function parseDocumentVersionDiff(result: unknown): DocumentVersionDiff {
  if (!record(result) || !Array.isArray(result.lines) || !result.lines.every(line => typeof line === 'string') || typeof result.truncated !== 'boolean') return invalid()
  return result as unknown as DocumentVersionDiff
}

export async function activateDocumentVersion(id: string, expectedCurrentId: string): Promise<KnowledgeDocument> {
  return parseDocument(await requestJson('/api/knowledge-documents/' + encodeURIComponent(id) + '/activate-version', {
    method: 'POST',
    body: JSON.stringify({ expected_current_id: expectedCurrentId }),
  }))
}

export async function parseKnowledgeDocument(id: string, parserSettings?: ParserSettings, basicOnce = false): Promise<KnowledgeDocument> {
  const body = basicOnce ? { basic_once: true } : parserSettings ? { parser_settings: parserSettings } : {}
  return parseDocument(await writeDocument(id, 'parse', body))
}

export async function deleteKnowledgeDocument(id: string): Promise<void> {
  await requestJson('/api/knowledge-documents/' + encodeURIComponent(id) + '/delete', { method: 'POST' })
}

export function documentFileUrl(id: string, download = false, preview = false): string {
  const query = new URLSearchParams(download ? { download: '1' } : {})
  if (preview) query.set('preview', '1')
  return scopedApiUrl(`/api/knowledge-documents/${encodeURIComponent(id)}/file`, query)
}

const previewByteLimit = 256 * 1024

export async function readDocumentText(id: string, signal: AbortSignal): Promise<{ text: string; truncated: boolean }> {
  const response = await fetch(documentFileUrl(id), { credentials: 'include', signal, cache: 'no-store' })
  if (response.status === 403 || response.status === 404) throw new ApiError('原文已失效或你没有读取权限', response.status)
  if (!response.ok || !response.body) throw new ApiError('暂时无法预览原文，请重试', response.status)
  if (response.headers.get('Content-Type')?.split(';')[0].trim().toLowerCase() !== 'text/plain') {
    throw new ApiError('此原文无法作为文本预览，可以下载阅读', response.status)
  }
  // 只读取预览所需内容，关闭预览或达到上限时取消读取，保留完整原件的下载入口。
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let remaining = previewByteLimit
  let text = ''
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) return { text: text + decoder.decode(), truncated: false }
      text += decoder.decode(value.subarray(0, remaining), { stream: true })
      remaining -= value.byteLength
      if (remaining < 0) return { text, truncated: true }
    }
  } finally {
    await reader.cancel().catch(() => {})
  }
}

export function chunkFigureUrl(id: string, runId: string, ordinal: number): string {
  return scopedApiUrl(
    '/api/knowledge-documents/' + encodeURIComponent(id) + '/chunks/' + ordinal + '/figure',
    new URLSearchParams({ index_run_id: runId }),
  )
}

export async function readChunkFigure(id: string, runId: string, ordinal: number, signal: AbortSignal) {
  const path = '/api/knowledge-documents/' + encodeURIComponent(id) + '/chunks/' + ordinal + '/figure'
  return (await requestJpeg(path + '?' + new URLSearchParams({ index_run_id: runId }), signal)).blob
}

export async function listDocumentChunks(id: string, offset = 0, limit = 20, indexRunId?: string, signal?: AbortSignal): Promise<KnowledgeChunkPage> {
  const query = new URLSearchParams({ offset: String(offset), limit: String(limit) })
  if (indexRunId) query.set('index_run_id', indexRunId)
  const body = await requestJson('/api/knowledge-documents/' + encodeURIComponent(id) + '/chunks?' + query, { signal })
  return parseChunkPage(body)
}

export async function readParsedDocument(id: string, signal: AbortSignal, expectedRun?: string) {
  // 必须读到同一活动批次的最后一块，禁止把残缺分页当作全文导出。
  const size = 100
  const chunks: KnowledgeChunkItem[] = []
  let run = expectedRun
  let count: number | undefined
  do {
    const page = await listDocumentChunks(id, chunks.length, size, run, signal)
    if (!page.total && !run) throw new Error('还没有成功的解析结果，请先完成解析。')
    if (!page.index_run_id) throw new Error('仅原生索引支持解析全文。')
    run ??= page.index_run_id
    count ??= page.total
    if (page.index_run_id !== run || page.total !== count || page.offset !== chunks.length
      || !page.chunks.length || page.chunks.some((item, i) => item.ordinal !== chunks.length + i)
      || chunks.length + page.chunks.length > count) {
      throw new Error('解析批次已变化或内容不完整，请重新加载。')
    }
    chunks.push(...page.chunks)
  } while (chunks.length < count)
  return { chunks, run }
}

export async function retrievalTest(kbId: string, input: RetrievalTestInput, shadow = false): Promise<RetrievalTestResult> {
  const path = '/api/knowledge-bases/' + encodeURIComponent(kbId) + '/retrieval-test'
  return parseRetrieval(await requestJson(path + (shadow ? '?shadow=true' : ''), {
    method: 'POST', body: JSON.stringify(input),
  }, 20000))
}

export async function reparseAllDocuments(kbId: string): Promise<KnowledgeDocument[]> {
  const body = await requestJson('/api/knowledge-bases/' + encodeURIComponent(kbId) + '/reparse-documents', { method: 'POST', body: JSON.stringify({}) }, 30000)
  if (!Array.isArray(body)) return invalid()
  return body.map(parseDocument)
}
