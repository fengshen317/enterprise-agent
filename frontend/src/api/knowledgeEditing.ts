import { ApiError, requestForm, requestJson } from './client'
import { parseDocumentVersionDiff, type DocumentVersionDiff } from './knowledge'
import type { PermissionUser } from './knowledgePermissions'

export interface KnowledgeDraft {
  id: string
  kb_id: string
  folder_id?: string | null
  name: string
  source_document_id: string | null
  base_document_id: string | null
  status: 'editing' | 'finalizing' | 'frozen' | 'failed'
  epoch: number
  document_id: string | null
  collaborator_ids: string[]
  owner_user_id: string
  updated_at: string
  error: string | null
  saved_at?: string | null
  eligible_collaborators?: PermissionUser[]
  change_summary?: string
}

export interface DraftInput {
  name?: string
  source_document_id?: string
  folder_id?: string | null
  change_summary?: string
}

export interface OfficeConfiguration {
  editor_url: string
  config: Record<string, unknown>
}

export interface OfficeSession extends OfficeConfiguration { epoch: number }
export interface OfficeComparison extends OfficeConfiguration {
  comparison: Record<string, unknown>
  saved_at?: string
}

function object(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

function invalid(): never {
  throw new ApiError('在线编辑接口返回格式不正确', 502)
}

function isDraft(value: unknown): value is KnowledgeDraft {
  return object(value) && typeof value.id === 'string' && typeof value.kb_id === 'string'
    && typeof value.name === 'string' && typeof value.epoch === 'number' && typeof value.owner_user_id === 'string'
    && ['editing', 'finalizing', 'frozen', 'failed'].includes(String(value.status))
    && Array.isArray(value.collaborator_ids) && value.collaborator_ids.every(id => typeof id === 'string')
}

function parseDraft(value: unknown): KnowledgeDraft {
  return isDraft(value) ? value : invalid()
}

function libraryDraftPath(kbId: string): string {
  return `/api/knowledge-bases/${encodeURIComponent(kbId)}/drafts`
}

function draftPath(id: string): string {
  return `/api/knowledge-drafts/${encodeURIComponent(id)}`
}

function json(method: string, input: object): RequestInit {
  return { method, body: JSON.stringify(input) }
}

export async function listKnowledgeDrafts(kbId: string): Promise<{ items: KnowledgeDraft[]; editor_available: boolean }> {
  const value = await requestJson(libraryDraftPath(kbId))
  if (!object(value) || !Array.isArray(value.items) || !value.items.every(isDraft)
    || typeof value.editor_available !== 'boolean') return invalid()
  return { items: value.items, editor_available: value.editor_available }
}

export async function createKnowledgeDraft(kbId: string, input: DraftInput): Promise<KnowledgeDraft> {
  return parseDraft(await requestJson(libraryDraftPath(kbId), json('POST', input), 30_000))
}

export async function uploadKnowledgeDraft(kbId: string, file: File, folderId?: string | null): Promise<KnowledgeDraft> {
  const form = new FormData()
  form.set('file', file)
  if (folderId) form.set('folder_id', folderId)
  return parseDraft(await requestForm(`${libraryDraftPath(kbId)}/upload`, form))
}

export async function getKnowledgeDraft(id: string): Promise<KnowledgeDraft> {
  return parseDraft(await requestJson(draftPath(id)))
}

export async function updateDraftCollaborators(id: string, userIds: string[]): Promise<KnowledgeDraft> {
  return parseDraft(await requestJson(`${draftPath(id)}/collaborators`, json('PUT', { user_ids: userIds })))
}

export async function openOfficeSession(id: string): Promise<OfficeSession> {
  const value = await requestJson(`${draftPath(id)}/editor-sessions`, json('POST', {}))
  if (!object(value) || typeof value.editor_url !== 'string' || !object(value.config) || typeof value.epoch !== 'number') return invalid()
  return { editor_url: value.editor_url, config: value.config, epoch: value.epoch }
}

export async function freezeKnowledgeDraft(id: string, epoch: number, changeSummary: string): Promise<KnowledgeDraft> {
  return parseDraft(await requestJson(`${draftPath(id)}/freeze`, json('POST', { epoch, change_summary: changeSummary }), 30_000))
}

export async function recoverKnowledgeDraft(id: string, epoch: number): Promise<KnowledgeDraft> {
  return parseDraft(await requestJson(`${draftPath(id)}/recover`, json('POST', { epoch }), 30_000))
}

export async function rebaseKnowledgeDraft(id: string, epoch: number, baseId: string): Promise<KnowledgeDraft> {
  return parseDraft(await requestJson(`${draftPath(id)}/rebase`, json('POST', { epoch, base_document_id: baseId }), 30_000))
}

async function comparison(path: string): Promise<OfficeComparison> {
  const value = await requestJson(path, json('POST', {}))
  if (!object(value) || typeof value.editor_url !== 'string' || !object(value.config) || !object(value.comparison)) return invalid()
  return {
    editor_url: value.editor_url, config: value.config, comparison: value.comparison,
    saved_at: typeof value.saved_at === 'string' ? value.saved_at : undefined,
  }
}

export function getOfficeComparison(id: string, against: string): Promise<OfficeComparison> {
  return comparison(`/api/knowledge-documents/${encodeURIComponent(id)}/office-comparison?${new URLSearchParams({ against })}`)
}

export function getDraftComparison(id: string, against: string): Promise<OfficeComparison> {
  return comparison(`${draftPath(id)}/office-comparison?${new URLSearchParams({ against })}`)
}

export async function getDraftVersionDiff(id: string, against: string): Promise<DocumentVersionDiff> {
  return parseDocumentVersionDiff(await requestJson(`${draftPath(id)}/version-diff?${new URLSearchParams({ against })}`))
}
