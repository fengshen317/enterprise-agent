import { ApiError, requestJpeg, requestJson } from './client'

const path = '/api/browser'
const cloudRequestTimeoutMs = 45_000
// 首次借用还需等待浏览器中的原生确认，留出服务端归还和落库时间。
const browserSkillTimeoutMs = 75_000

export interface BrowserCapabilities {
  local_enabled: boolean
  cloud_enabled: boolean
}

export interface BrowserPairing {
  code: string
  expires_at: string
}

export interface BrowserDevice {
  id: string
  name: string
  expires_at: string
}

export interface BrowserTablePreview {
  url: string
  title: string
  columns: string[]
  rows: string[][]
}

export interface BrowserPageOverview {
  url: string
  title: string
  text: string
  table_headers: string[][]
  truncated: boolean
}

export interface BrowserFillPreview {
  url: string
  title: string
  fields: { label: string; value: string }[]
}

export interface BrowserResult extends BrowserTablePreview {
  id: string
  mode: BrowserMode
  created_at: string
}

export type BrowserMode = 'local' | 'cloud'

export interface BrowserWorkflowState {
  url: string
  title: string
  tables: Array<{ columns: string[]; rows: string[][]; truncated: boolean }>
  step_issue?: 'control_changed' | 'action_unconfirmed' | null
}

export interface BrowserTask extends BrowserCapabilities {
  browserskill?: boolean
  tab_choices?: Record<string, string>
  tab_status?: 'borrowed' | 'returned' | 'fallback' | 'unconfirmed' | null
  confirm_action?: string
  dispatched?: boolean
  id: string
  url: string
  operation: 'overview' | 'read' | 'fill_preview' | 'workflow'
  mode: BrowserMode | null
  status: 'choose_mode' | 'waiting_device' | 'waiting_cloud' | 'completed' | 'cancelled'
  cloud_session_id: string | null
  result: BrowserTablePreview | BrowserFillPreview | BrowserPageOverview | BrowserWorkflowState | null
  message?: string | null
  blocker?: 'login_required' | 'permission_denied' | 'page_unavailable' | null
}

export interface CloudBrowserOptions {
  url: string
  columns: string[]
  account?: string
  reuse?: boolean
}

export interface CloudBrowserSession {
  id: string
  url: string
  title: string
  status: 'active' | 'read' | 'closed'
}

export type CloudBrowserInput =
  | { kind: 'click'; x: number; y: number }
  | { kind: 'key'; key: string }
  | { kind: 'text'; text: string }

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function strings(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item: unknown) => typeof item === 'string')
}

function invalid(): never {
  throw new ApiError('浏览器接口返回格式不正确', 502)
}

function parseTablePreview(value: unknown): BrowserTablePreview {
  if (!record(value) || typeof value.url !== 'string' || typeof value.title !== 'string'
    || !strings(value.columns) || !Array.isArray(value.rows)) return invalid()
  const columns = value.columns
  const rows = value.rows.map((row: unknown) => {
    if (!strings(row) || row.length !== columns.length) return invalid()
    return row
  })
  return { url: value.url, title: value.title, columns, rows }
}

function parseResult(value: unknown): BrowserResult {
  if (!record(value) || typeof value.id !== 'string' || !value.id || typeof value.created_at !== 'string'
    || (value.mode !== 'local' && value.mode !== 'cloud')) return invalid()
  return { ...parseTablePreview(value), id: value.id, mode: value.mode, created_at: value.created_at }
}

function parseFillPreview(value: unknown): BrowserFillPreview {
  if (!record(value) || typeof value.url !== 'string' || typeof value.title !== 'string'
    || !Array.isArray(value.fields)) return invalid()
  const fields = value.fields.map((field: unknown) => {
    if (!record(field) || typeof field.label !== 'string' || typeof field.value !== 'string') return invalid()
    return { label: field.label, value: field.value }
  })
  return { url: value.url, title: value.title, fields }
}

function parseOverview(value: unknown): BrowserPageOverview {
  if (!record(value) || typeof value.url !== 'string' || typeof value.title !== 'string'
    || typeof value.text !== 'string' || typeof value.truncated !== 'boolean'
    || !Array.isArray(value.table_headers) || !value.table_headers.every(strings)) return invalid()
  return {
    url: value.url, title: value.title, text: value.text,
    table_headers: value.table_headers, truncated: value.truncated,
  }
}

function parseWorkflow(value: unknown): BrowserWorkflowState {
  if (!record(value) || typeof value.url !== 'string' || typeof value.title !== 'string'
    || !(value.step_issue == null || value.step_issue === 'control_changed' || value.step_issue === 'action_unconfirmed')
    || !Array.isArray(value.tables)) return invalid()
  return {
    url: value.url, title: value.title, step_issue: value.step_issue,
    tables: value.tables.map((table: unknown) => {
      if (!record(table) || !strings(table.columns) || !Array.isArray(table.rows)
        || !table.rows.every(strings) || typeof table.truncated !== 'boolean') return invalid()
      return { columns: table.columns, rows: table.rows, truncated: table.truncated }
    }),
  }
}

function parseTask(value: unknown, id: string): BrowserTask {
  if (!record(value) || value.id !== id || typeof value.url !== 'string'
    || (value.operation !== 'read' && value.operation !== 'fill_preview'
      && value.operation !== 'overview' && value.operation !== 'workflow')
    || (value.mode !== null && value.mode !== 'local' && value.mode !== 'cloud')
    || (value.status !== 'choose_mode' && value.status !== 'waiting_device' && value.status !== 'waiting_cloud'
      && value.status !== 'completed' && value.status !== 'cancelled')
    || (value.cloud_session_id !== null && typeof value.cloud_session_id !== 'string')
    || !(value.message == null || typeof value.message === 'string')
    || !(value.blocker == null || value.blocker === 'login_required'
      || value.blocker === 'permission_denied' || value.blocker === 'page_unavailable')
    || typeof value.local_enabled !== 'boolean' || typeof value.cloud_enabled !== 'boolean') return invalid()
  const parse = { overview: parseOverview, read: parseTablePreview, fill_preview: parseFillPreview, workflow: parseWorkflow }
  const result = value.result == null ? null : parse[value.operation](value.result)
  const choices = value.tab_choices ?? {}
  const status = value.tab_status
  if (!record(choices) || !strings(Object.values(choices))
    || !(status == null || status === 'borrowed' || status === 'returned'
      || status === 'fallback' || status === 'unconfirmed')) return invalid()
  return {
    id, url: value.url, operation: value.operation, mode: value.mode, status: value.status,
    ...(value.browserskill === true ? {
      browserskill: true, confirm_action: String(value.confirm_action ?? ''), dispatched: value.dispatched === true,
      tab_choices: choices as Record<string, string>, tab_status: status,
    } : {}),
    cloud_session_id: value.cloud_session_id, result, local_enabled: value.local_enabled, cloud_enabled: value.cloud_enabled,
    message: value.message, blocker: value.blocker,
  }
}

function parseSession(value: unknown, expectedId?: string): CloudBrowserSession {
  if (!record(value) || typeof value.id !== 'string' || !value.id || (expectedId && value.id !== expectedId)
    || typeof value.url !== 'string' || typeof value.title !== 'string'
    || (value.status !== 'active' && value.status !== 'read' && value.status !== 'closed')) return invalid()
  return { id: value.id, url: value.url, title: value.title, status: value.status }
}

function cloudPath(id: string): string {
  return path + '/cloud/' + encodeURIComponent(id)
}

function taskPath(id: string): string {
  return path + '/tasks/' + encodeURIComponent(id)
}

export async function getBrowserCapabilities(): Promise<BrowserCapabilities> {
  const value = await requestJson(path)
  if (!record(value) || typeof value.local_enabled !== 'boolean' || typeof value.cloud_enabled !== 'boolean') return invalid()
  return { local_enabled: value.local_enabled, cloud_enabled: value.cloud_enabled }
}

export async function createBrowserPairing(): Promise<BrowserPairing> {
  const value = await requestJson(path + '/pairing', { method: 'POST', body: '{}' })
  if (!record(value) || typeof value.code !== 'string' || typeof value.expires_at !== 'string') return invalid()
  return { code: value.code, expires_at: value.expires_at }
}

export async function browserSkillEnabled(): Promise<boolean> {
  const data = await requestJson(path + '/bsk')
  return record(data) && data.enabled === true
}

export async function pairBrowserSkill(): Promise<BrowserPairing> {
  const data = await requestJson(path + '/bsk/pairing', { method: 'POST', body: '{}' })
  if (!record(data) || typeof data.code !== 'string' || typeof data.expires_at !== 'string') return invalid()
  return { code: data.code, expires_at: data.expires_at }
}

export async function revokeBrowserSkill(id: string): Promise<void> {
  await requestJson(path + '/bsk/devices/' + encodeURIComponent(id), { method: 'DELETE' })
}

export async function executeBrowserSkill(id: string, confirmed = false, choice?: string): Promise<BrowserTask> {
  const query = new URLSearchParams()
  if (confirmed) query.set('confirmed', 'true')
  if (choice) query.set('tab_choice', choice)
  const url = path + '/bsk/tasks/' + encodeURIComponent(id) + (query.size ? '?' + query.toString() : '')
  return parseTask(await requestJson(url, { method: 'POST', body: '{}' }, browserSkillTimeoutMs), id)
}

export async function listBrowserDevices(): Promise<BrowserDevice[]> {
  const value = await requestJson(path + '/devices')
  if (!Array.isArray(value)) return invalid()
  return value.map((device: unknown) => {
    if (!record(device) || typeof device.id !== 'string' || typeof device.name !== 'string'
      || typeof device.expires_at !== 'string') return invalid()
    return { id: device.id, name: device.name, expires_at: device.expires_at }
  })
}

export async function getBrowserTask(id: string): Promise<BrowserTask> {
  return parseTask(await requestJson(taskPath(id)), id)
}

export async function setBrowserTaskMode(id: string, mode: BrowserMode): Promise<BrowserTask> {
  const value = await requestJson(taskPath(id) + '/mode', { method: 'POST', body: JSON.stringify({ mode }) })
  return parseTask(value, id)
}

export async function retryLocalBrowserTask(id: string): Promise<BrowserTask> {
  const value = await requestJson(taskPath(id) + '/retry-local', { method: 'POST', body: '{}' })
  return parseTask(value, id)
}

export async function executeBrowserTask(id: string, automatic = false): Promise<BrowserTask> {
  const path = taskPath(id) + (automatic ? '/execute?automatic=true' : '/execute')
  const value = await requestJson(path, { method: 'POST', body: '{}' }, cloudRequestTimeoutMs)
  return parseTask(value, id)
}

export async function listLocalBrowserResults(): Promise<BrowserResult[]> {
  const value = await requestJson(path + '/local')
  if (!Array.isArray(value)) return invalid()
  return value.map(parseResult)
}

export async function startCloudBrowser(input: CloudBrowserOptions): Promise<CloudBrowserSession> {
  return parseSession(await requestJson(path + '/cloud', { method: 'POST', body: JSON.stringify(input) }, cloudRequestTimeoutMs))
}

export async function listCloudBrowserSessions(): Promise<CloudBrowserSession[]> {
  const value = await requestJson(path + '/cloud')
  if (!Array.isArray(value)) return invalid()
  return value.map(item => parseSession(item))
}

export async function getCloudBrowserSession(id: string): Promise<CloudBrowserSession> {
  return parseSession(await requestJson(cloudPath(id)), id)
}

export interface CloudBrowserFrame {
  blob: Blob
  loginState: 'waiting' | 'changed' | null
}

export async function getCloudBrowserFrame(id: string, signal: AbortSignal): Promise<CloudBrowserFrame> {
  const { blob, headers } = await requestJpeg(cloudPath(id) + '/frame', signal)
  const state = headers.get('X-Sequence-Browser-Login')
  return { blob, loginState: state === 'waiting' || state === 'changed' ? state : null }
}

export async function sendCloudBrowserInput(id: string, input: CloudBrowserInput): Promise<CloudBrowserSession> {
  return parseSession(await requestJson(cloudPath(id) + '/input', { method: 'POST', body: JSON.stringify(input) }, cloudRequestTimeoutMs), id)
}

export async function readCloudBrowser(id: string): Promise<BrowserResult> {
  return parseResult(await requestJson(cloudPath(id) + '/read', { method: 'POST', body: '{}' }, cloudRequestTimeoutMs))
}

export async function closeCloudBrowser(id: string): Promise<void> {
  await requestJson(cloudPath(id), { method: 'DELETE' }, cloudRequestTimeoutMs)
}

export async function clearCloudBrowserLogin(account: string): Promise<void> {
  const query = new URLSearchParams({ account })
  await requestJson(path + '/cloud/logins?' + query, { method: 'DELETE' })
}
