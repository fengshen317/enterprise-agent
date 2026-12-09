import { ApiError, requestJson } from './client'

export const revisionLabels = {
  draft: '草稿',
  review: '待审批',
  returned: '已退回',
  approved: '待发布',
  released: '现行',
  superseded: '历史版',
} as const

export type RevisionStatus = keyof typeof revisionLabels

export function canSubmitControlRevision(
  documentStatus?: string, revisionStatus?: RevisionStatus, canReassign = false,
): boolean {
  return (documentStatus === 'ready' || documentStatus === 'failed')
    && (revisionStatus === 'draft' || revisionStatus === 'returned' || (revisionStatus === 'review' && canReassign))
}

export interface ControlledRevision {
  ineligible_reviewer_ids?: string[]
  can_submit?: boolean
  can_reassign?: boolean
  document_id: string
  status: RevisionStatus
  reviewer_id: string | null
  reviewer_name: string | null
  comment: string | null
  expected_current_id: string | null
  submitted_at?: string | null
  decided_at?: string | null
}

export interface ControlMember {
  user_id: string
  display_name: string
}

export interface ControlIssue {
  id: string
  document_id: string
  released_at?: string
  recipients: (ControlMember & { acknowledged_at: string | null })[]
}

export interface LibraryWorkflow {
  reviewers?: ControlMember[]
  revisions: ControlledRevision[]
  members: ControlMember[]
  issues: ControlIssue[]
}

export interface ControlEvent {
  id: string
  document_id: string
  document_name: string
  version_number: number
  actor_name: string
  event_type: string
  occurred_at: string
  comment: string | null
}

export interface ControlActivity {
  id: string
  category: 'control' | 'permission' | 'index'
  document_id: string | null
  subject: string
  actor_name: string
  event_type: string
  occurred_at: string
  comment: string | null
}

export async function listControlActivity(kbId: string, offset = 0): Promise<ControlActivity[]> {
  const data = await requestJson('/api/document-control/libraries/' + encodeURIComponent(kbId)
    + '/activity?' + new URLSearchParams({ offset: String(offset), limit: '50' }))
  if (!Array.isArray(data) || !data.every(item => record(item) && typeof item.id === 'string'
    && ['control', 'permission', 'index'].includes(String(item.category))
    && nullableText(item.document_id) && typeof item.subject === 'string'
    && typeof item.actor_name === 'string' && typeof item.event_type === 'string'
    && typeof item.occurred_at === 'string' && nullableText(item.comment))) return invalid()
  return data as ControlActivity[]
}

export async function listControlEvents(kbId: string, offset = 0): Promise<ControlEvent[]> {
  const data = await requestJson('/api/document-control/libraries/' + encodeURIComponent(kbId)
    + '/events?' + new URLSearchParams({ offset: String(offset), limit: '50' }))
  if (!Array.isArray(data) || !data.every(item => record(item) && typeof item.id === 'string'
    && typeof item.document_id === 'string' && typeof item.document_name === 'string'
    && typeof item.version_number === 'number' && typeof item.actor_name === 'string'
    && typeof item.event_type === 'string' && typeof item.occurred_at === 'string'
    && nullableText(item.comment))) return invalid()
  return data as ControlEvent[]
}

interface InboxDocument {
  document_id: string
  kb_id: string
  name: string
  version_number: number
}

export interface ReviewTask extends InboxDocument {
  expected_current_id: string | null
}

export interface ReceiptTask extends InboxDocument {
  issue_id: string
  acknowledged_at: string | null
}

export interface ControlInbox {
  reviews: ReviewTask[]
  receipts: ReceiptTask[]
}

export interface ControlledAnswer {
  answer: string
  mode: 'generated' | 'extractive' | 'no_evidence'
  sources: {
    document_id: string
    document_name: string
    version_number: number
    positions: unknown[]
    content: string
  }[]
}

const basePath = '/api/document-control'

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

function nullableText(value: unknown): boolean {
  return value == null || typeof value === 'string'
}

function isMember(value: unknown): value is ControlMember {
  return record(value) && typeof value.user_id === 'string' && typeof value.display_name === 'string'
}

function isRevision(value: unknown): value is ControlledRevision {
  return record(value) && typeof value.document_id === 'string' && typeof value.status === 'string'
    && Object.hasOwn(revisionLabels, value.status) && nullableText(value.reviewer_id)
    && nullableText(value.reviewer_name) && nullableText(value.comment) && nullableText(value.expected_current_id)
    && (value.can_submit === undefined || typeof value.can_submit === 'boolean')
    && (value.can_reassign === undefined || typeof value.can_reassign === 'boolean')
    && (value.submitted_at === undefined || nullableText(value.submitted_at))
    && (value.decided_at === undefined || nullableText(value.decided_at))
    && (value.ineligible_reviewer_ids === undefined || (Array.isArray(value.ineligible_reviewer_ids)
      && value.ineligible_reviewer_ids.every(id => typeof id === 'string')))
}

function isIssue(value: unknown): value is ControlIssue {
  return record(value) && typeof value.id === 'string' && typeof value.document_id === 'string'
    && (value.released_at === undefined || typeof value.released_at === 'string')
    && Array.isArray(value.recipients) && value.recipients.every((entry: unknown) =>
      record(entry) && nullableText(entry.acknowledged_at) && isMember(entry))
}

function isInboxDocument(value: Record<string, unknown>): boolean {
  return typeof value.document_id === 'string' && typeof value.kb_id === 'string'
    && typeof value.name === 'string' && typeof value.version_number === 'number'
}

function invalid(): never {
  throw new ApiError('文控接口返回格式不正确', 502)
}

export async function getLibraryWorkflow(id: string): Promise<LibraryWorkflow> {
  const body = await requestJson(`${basePath}/libraries/${encodeURIComponent(id)}/workflow`)
  if (!record(body) || !Array.isArray(body.revisions) || !body.revisions.every(isRevision)
    || !Array.isArray(body.members) || !body.members.every(isMember)
    || !Array.isArray(body.issues) || !body.issues.every(isIssue)
    || (body.reviewers != null && (!Array.isArray(body.reviewers) || !body.reviewers.every(isMember)))) return invalid()
  return { revisions: body.revisions, members: body.members, issues: body.issues, reviewers: body.reviewers as ControlMember[] | undefined }
}

export async function getControlInbox(): Promise<ControlInbox> {
  const body = await requestJson(`${basePath}/inbox`)
  if (!record(body) || !Array.isArray(body.reviews) || !Array.isArray(body.receipts)
    || !body.reviews.every((entry: unknown) => record(entry) && isInboxDocument(entry) && nullableText(entry.expected_current_id))
    || !body.receipts.every((entry: unknown) => record(entry) && isInboxDocument(entry)
      && typeof entry.issue_id === 'string' && nullableText(entry.acknowledged_at))) return invalid()
  return { reviews: body.reviews, receipts: body.receipts }
}

export async function askControlledLibrary(id: string, question: string): Promise<ControlledAnswer> {
  const body = await requestJson(`${basePath}/libraries/${encodeURIComponent(id)}/ask`, {
    method: 'POST', body: JSON.stringify({ question }),
  }, 90_000)
  if (!record(body) || typeof body.answer !== 'string' || !Array.isArray(body.sources)
    || (body.mode !== 'generated' && body.mode !== 'extractive' && body.mode !== 'no_evidence')
    || !body.sources.every((entry: unknown) => record(entry) && typeof entry.document_id === 'string'
      && typeof entry.document_name === 'string' && typeof entry.version_number === 'number'
      && Array.isArray(entry.positions) && typeof entry.content === 'string')) return invalid()
  return { answer: body.answer, mode: body.mode, sources: body.sources }
}

async function write(path: string, body: object): Promise<void> {
  await requestJson(basePath + path, { method: 'POST', body: JSON.stringify(body) })
}

export function submitControlledVersion(id: string, reviewerId: string): Promise<void> {
  return write(`/documents/${encodeURIComponent(id)}/submit`, { reviewer_id: reviewerId })
}

export function decideControlledVersion(id: string, decision: 'approve' | 'return', comment: string): Promise<void> {
  return write(`/documents/${encodeURIComponent(id)}/decide`, { decision, comment })
}

export function releaseControlledVersion(id: string, recipientIds: string[]): Promise<void> {
  return write(`/documents/${encodeURIComponent(id)}/release`, { recipient_ids: recipientIds })
}

export function acknowledgeControlIssue(id: string): Promise<void> {
  return write(`/issues/${encodeURIComponent(id)}/acknowledge`, {})
}
