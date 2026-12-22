import { ApiError, requestJson } from './client'
import { writeDocument } from './documentWrites'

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
  state_version?: number | null
  scheduled_release_at?: string | null
  scheduled_release_status?: 'queued' | 'processing' | 'released' | 'failed' | 'cancelled' | null
  scheduled_release_error?: string | null
  document_id: string
  status: RevisionStatus
  reviewer_id: string | null
  reviewer_name: string | null
  comment: string | null
  expected_current_id: string | null
  submitted_at?: string | null
  decided_at?: string | null
  approval_round?: number | null
  current_node_index?: number | null
  current_node_name?: string | null
  current_assignees?: ControlMember[]
  approval_nodes?: ApprovalNodeProgress[]
}

export interface ControlMember {
  user_id: string
  display_name: string
}

export interface ApprovalNodeSettings {
  name: string
  decision_mode: 'all' | 'any'
  reviewer_ids: string[]
  due_hours: number | null
}

export interface ApprovalNodeProgress {
  index: number
  name: string
  decision_mode: 'all' | 'any'
  status: 'completed' | 'current' | 'future' | 'returned' | 'needs_reassignment'
  entered_at: string | null
  due_at: string | null
  tasks: {
    task_id: string | null
    user_id: string
    display_name: string
    eligible: boolean
    status: 'pending' | 'approved' | 'returned' | 'closed'
    comment: string | null
    assigned_at: string | null
    due_at: string | null
    decided_at: string | null
  }[]
}

export interface DocumentControlSettings {
  publish_mode: 'direct' | 'approval'
  nodes: ApprovalNodeSettings[]
  release_mode: 'manual' | 'after_approval'
  allow_scheduled_release: boolean
  require_publisher_distinct: boolean
  require_acknowledgment: boolean
  auto_release_actor_id?: string | null
  auto_release_recipient_ids?: string[]
}

export interface ControlIssue {
  id: string
  document_id: string
  released_at?: string
  batch_number: number
  batch_reason: string | null
  recipients: (ControlMember & {
    acknowledged_at: string | null
    waived_at: string | null
    waiver_reason: string | null
    waived_by_name: string | null
  })[]
}

export interface LibraryWorkflow {
  reviewers?: ControlMember[]
  revisions: ControlledRevision[]
  members: ControlMember[]
  issues: ControlIssue[]
  settings?: DocumentControlSettings | null
  settings_version: number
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

export interface TimelineEntry extends ControlEvent {
  approval_round: number | null
  node_name: string | null
}

export async function getDocumentTimeline(kbId: string, documentId: string): Promise<TimelineEntry[]> {
  const data = await requestJson('/api/document-control/libraries/' + encodeURIComponent(kbId)
    + '/timeline/' + encodeURIComponent(documentId))
  if (!Array.isArray(data) || !data.every(row => record(row) && row.document_id === documentId
    && typeof row.id === 'string' && typeof row.actor_name === 'string' && typeof row.event_type === 'string'
    && typeof row.document_name === 'string' && typeof row.version_number === 'number'
    && typeof row.occurred_at === 'string' && nullableText(row.comment) && nullableText(row.node_name)
    && (row.approval_round === null || Number.isInteger(row.approval_round)))) return invalid()
  return data as TimelineEntry[]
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
  reminders: ControlReminder[]
}

export interface ControlReminder extends ReviewTask {
  id: string
  task_id: string
  sender_name: string
  reason: string
  created_at: string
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
    && (value.approval_nodes === undefined || Array.isArray(value.approval_nodes))
}

function isIssue(value: unknown): value is ControlIssue {
  return record(value) && typeof value.id === 'string' && typeof value.document_id === 'string'
    && (value.released_at === undefined || typeof value.released_at === 'string')
    && typeof value.batch_number === 'number' && nullableText(value.batch_reason)
    && Array.isArray(value.recipients) && value.recipients.every((entry: unknown) =>
      record(entry) && nullableText(entry.acknowledged_at) && nullableText(entry.waived_at)
      && nullableText(entry.waiver_reason) && nullableText(entry.waived_by_name) && isMember(entry))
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
    || typeof body.settings_version !== 'number'
    || (body.reviewers != null && (!Array.isArray(body.reviewers) || !body.reviewers.every(isMember)))) return invalid()
  const settings = body.settings == null ? body.settings as null | undefined : parseDocumentControlSettings(body.settings)
  return {
    revisions: body.revisions, members: body.members, issues: body.issues,
    reviewers: body.reviewers as ControlMember[] | undefined, settings,
    settings_version: body.settings_version,
  }
}

function parseDocumentControlSettings(value: unknown): DocumentControlSettings {
  if (!record(value)) return invalid()
  const recipientIds = value.auto_release_recipient_ids
  const recipientsValid = recipientIds == null
    || (Array.isArray(recipientIds) && recipientIds.every(id => typeof id === 'string'))
  if ((value.publish_mode !== 'direct' && value.publish_mode !== 'approval')
    || !Array.isArray(value.nodes) || !['manual', 'after_approval'].includes(String(value.release_mode))
    || typeof value.allow_scheduled_release !== 'boolean'
    || typeof value.require_publisher_distinct !== 'boolean' || typeof value.require_acknowledgment !== 'boolean'
    || (value.auto_release_actor_id != null && typeof value.auto_release_actor_id !== 'string')
    || !recipientsValid) {
    return invalid()
  }
  const nodes = value.nodes.map((item: unknown) => {
    if (!record(item) || typeof item.name !== 'string' || (item.decision_mode !== 'all' && item.decision_mode !== 'any')
      || !Array.isArray(item.reviewer_ids) || !item.reviewer_ids.every(id => typeof id === 'string')
      || (item.due_hours !== null && typeof item.due_hours !== 'number')) return invalid()
    return item as unknown as ApprovalNodeSettings
  })
  return { ...value, nodes } as DocumentControlSettings
}

export async function getControlInbox(): Promise<ControlInbox> {
  const body = await requestJson(`${basePath}/inbox`)
  if (!record(body) || !Array.isArray(body.reviews) || !Array.isArray(body.receipts) || !Array.isArray(body.reminders)
    || !body.reviews.every((entry: unknown) => record(entry) && isInboxDocument(entry) && nullableText(entry.expected_current_id))
    || !body.receipts.every((entry: unknown) => record(entry) && isInboxDocument(entry)
      && typeof entry.issue_id === 'string' && nullableText(entry.acknowledged_at))
    || !body.reminders.every((entry: unknown) => record(entry) && isInboxDocument(entry)
      && typeof entry.id === 'string' && typeof entry.task_id === 'string' && typeof entry.sender_name === 'string'
      && typeof entry.reason === 'string' && typeof entry.created_at === 'string')) return invalid()
  return { reviews: body.reviews, receipts: body.receipts, reminders: body.reminders }
}

export function markControlReminderRead(id: string): Promise<void> {
  return write(`/reminders/${encodeURIComponent(id)}/read`, {})
}

export function sendControlReminder(documentId: string, taskId: string, reason: string): Promise<void> {
  return write(`/documents/${encodeURIComponent(documentId)}/reminders`, { task_id: taskId, reason })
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

export async function submitControlledVersion(id: string, reviewerId: string): Promise<void> {
  await writeDocument(id, 'submit', { reviewer_id: reviewerId || null })
}

export async function saveLibraryControlSettings(
  id: string, settings: DocumentControlSettings, expectedConfigVersion: number,
): Promise<DocumentControlSettings> {
  const value = await requestJson(`${basePath}/libraries/${encodeURIComponent(id)}/settings`, {
    method: 'PUT', body: JSON.stringify({ ...settings, expected_config_version: expectedConfigVersion }),
  })
  return parseDocumentControlSettings(value)
}

export function decideControlledVersion(
  id: string, decision: 'approve' | 'return', comment: string, expectedStateVersion?: number | null,
): Promise<void> {
  return write(`/documents/${encodeURIComponent(id)}/decide`, {
    decision, comment, expected_state_version: expectedStateVersion ?? null,
  })
}

export function reassignControlTask(
  documentId: string,
  taskId: string,
  assigneeId: string,
  reason: string,
  expectedStateVersion: number,
): Promise<void> {
  return write(`/documents/${encodeURIComponent(documentId)}/tasks/${encodeURIComponent(taskId)}/reassign`, {
    assignee_id: assigneeId, reason, expected_state_version: expectedStateVersion,
  })
}

export async function releaseControlledVersion(id: string, recipientIds: string[], scheduledAt?: string | null): Promise<void> {
  await writeDocument(id, 'release', {
    recipient_ids: [...recipientIds].sort(), scheduled_at: scheduledAt ?? null,
  })
}

export function acknowledgeControlIssue(id: string): Promise<void> {
  return write(`/issues/${encodeURIComponent(id)}/acknowledge`, {})
}

export function resendControlledVersion(id: string, recipientIds: string[], reason: string): Promise<void> {
  return write(`/documents/${encodeURIComponent(id)}/resend`, { recipient_ids: recipientIds, reason })
}

export function waiveControlReceipt(issueId: string, userId: string, reason: string): Promise<void> {
  return write(`/issues/${encodeURIComponent(issueId)}/waive`, { user_id: userId, reason })
}
