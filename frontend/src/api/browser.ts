import { ApiError, requestJpeg, requestJson } from './client'

const path = '/api/browser'
const cloudRequestTimeoutMs = 45_000

export interface BrowserCapabilities {
  local_enabled: boolean
  cloud_enabled: boolean
}

export interface BrowserPairing {
  code: string
  expires_at: string
}

export interface BrowserResult {
  id: string
  url: string
  title: string
  columns: string[]
  rows: string[][]
  mode: 'local' | 'cloud'
  created_at: string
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

function parseResult(value: unknown): BrowserResult {
  if (!record(value) || typeof value.id !== 'string' || !value.id || typeof value.url !== 'string'
    || typeof value.title !== 'string' || typeof value.created_at !== 'string'
    || (value.mode !== 'local' && value.mode !== 'cloud') || !strings(value.columns) || !Array.isArray(value.rows)) return invalid()
  const columns = value.columns
  const rows = value.rows.map((row: unknown) => {
    if (!strings(row) || row.length !== columns.length) return invalid()
    return row
  })
  return { id: value.id, url: value.url, title: value.title, columns, rows, mode: value.mode, created_at: value.created_at }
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

export function getCloudBrowserFrame(id: string, signal: AbortSignal): Promise<Blob> {
  return requestJpeg(cloudPath(id) + '/frame', signal)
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
