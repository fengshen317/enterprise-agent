export const SNAPSHOT_LIMITS = Object.freeze({
  columns: 20,
  columnCharacters: 80,
  rows: 100,
  cellCharacters: 500,
  totalCharacters: 20_000,
  titleCharacters: 240,
  urlCharacters: 2_048,
})
export const STORAGE_KEY = 'sequenceBrowserPairing'
export const PAIRING_STATUS_KEY = 'sequenceBrowserPairingStatus'
export const AUTO_ACCESS_KEY = 'sequenceBrowserAutoAccessOrigin'
export const AUTO_ACCESS_STATUS_KEY = 'sequenceBrowserAutoAccessStatus'
export const AUTO_ACCESS_ORIGINS = Object.freeze(['http://*/*', 'https://*/*'])
export const PAIR_PATH = '/api/browser/pairing/claim'
export const SNAPSHOT_PATH = '/api/browser/local/snapshot'
export const DEVICE_STATUS_PATH = '/api/browser/device/status'
export const DEVICE_TASKS_PATH = '/api/browser/device/tasks'
export const PREVIEW_LIMITS = Object.freeze({
  fields: 20,
  labelCharacters: 80,
  valueCharacters: 500,
  titleCharacters: SNAPSHOT_LIMITS.titleCharacters,
})
export const OVERVIEW_LIMITS = Object.freeze({
  urlCharacters: SNAPSHOT_LIMITS.urlCharacters,
  titleCharacters: SNAPSHOT_LIMITS.titleCharacters,
  textCharacters: 8_000,
  tables: 10,
  headersPerTable: SNAPSHOT_LIMITS.columns,
  headerCharacters: SNAPSHOT_LIMITS.columnCharacters,
  totalHeaderCharacters: 4_000,
})

const LOCAL_HOSTS = new Set(['localhost', '127.0.0.1', '[::1]'])
const REQUEST_TIMEOUT_MS = 15_000

export class PilotError extends Error {
  constructor(message, status) {
    super(message)
    this.status = status
  }
}

export function parseServer(input) {
  let url
  try {
    url = new URL(input.trim())
  } catch {
    throw new PilotError('请输入完整的 Sequence 服务地址。')
  }
  const secure = url.protocol === 'https:'
  const local = url.protocol === 'http:' && LOCAL_HOSTS.has(url.hostname)
  if ((!secure && !local) || !url.hostname || url.hostname.includes('*') || url.port === '0') {
    throw new PilotError('请使用 HTTPS 服务地址。本地开发可使用回环 HTTP 地址。')
  }
  if (
    url.username || url.password || url.pathname !== '/' || url.search || url.hash
    || url.href !== `${url.origin}/`
  ) {
    throw new PilotError('服务地址只能包含协议、主机和端口。')
  }
  // 权限匹配模式省略端口时会覆盖所有端口，因此默认端口也要写入。
  const port = url.port || (secure ? '443' : '80')
  return { origin: url.origin, pattern: `${url.protocol}//${url.hostname}:${port}/*` }
}

export function parseColumns(input) {
  const columns = input.split(/[,，]/u).map((column) => column.replace(/\s+/gu, ' ').trim())
  validateColumns(columns)
  return columns
}

function validateColumns(columns) {
  if (
    !Array.isArray(columns) || !columns.length || columns.length > SNAPSHOT_LIMITS.columns
    || columns.some((column) => typeof column !== 'string' || !column.trim()
      || [...column].length > SNAPSHOT_LIMITS.columnCharacters)
  ) {
    throw new PilotError('请用逗号分隔列名，每个列名 1 至 80 个字符，最多 20 列。')
  }
  if (new Set(columns).size !== columns.length) {
    throw new PilotError('列名不能重复。')
  }
}

export function isTaskId(id) {
  return typeof id === 'string' && /^[a-zA-Z0-9_-]{1,128}$/u.test(id)
}

export function parseDeviceTasks(payload, expectedUrl) {
  if (!Array.isArray(payload)) throw new PilotError('Sequence 服务返回的问答任务格式无效。')
  const ids = new Set()
  for (const task of payload) {
    if (!isTaskId(task?.id) || ids.has(task.id) || task.url !== expectedUrl) {
      throw new PilotError('Sequence 服务返回的问答任务与当前页面不一致。')
    }
    ids.add(task.id)
    if (task.operation === 'read') {
      validateColumns(task.columns)
      continue
    }
    if (task.operation === 'overview' && Array.isArray(task.columns) && task.columns.length === 0
      && Array.isArray(task.fields) && task.fields.length === 0) {
      continue
    }
    if (task.operation === 'workflow' && isTaskId(task.workflow_id)
      && Number.isInteger(task.workflow_step) && task.workflow_step > 0 && task.workflow_step <= 10
      && (task.action == null || (['click', 'filter'].includes(task.action.kind)
        && typeof task.action.label === 'string' && task.action.label.length > 0 && task.action.label.length <= 100
        && (task.action.kind === 'click' ? task.action.value == null
          : typeof task.action.value === 'string' && task.action.value.length <= 100)))) continue
    if (task.operation !== 'fill_preview' || !Array.isArray(task.fields) || !task.fields.length
      || task.fields.length > PREVIEW_LIMITS.fields
      || task.fields.some((field) => typeof field?.label !== 'string' || !field.label.trim()
        || [...field.label].length > PREVIEW_LIMITS.labelCharacters || typeof field.value !== 'string'
        || [...field.value].length > PREVIEW_LIMITS.valueCharacters)
      || new Set(task.fields.map(({ label }) => label)).size !== task.fields.length) {
      throw new PilotError('Sequence 服务返回的问答任务格式无效。')
    }
  }
  return payload
}

export async function postJson(server, path, body, token, signal) {
  const headers = { 'Content-Type': 'application/json' }
  if (token) headers.Authorization = `Bearer ${token}`

  let response
  try {
    response = await fetch(new URL(path, server.origin), {
      method: 'POST',
      headers,
      body: JSON.stringify(body),
      credentials: 'omit',
      cache: 'no-store',
      redirect: 'error',
      referrerPolicy: 'no-referrer',
      signal: signal
        ? AbortSignal.any([signal, AbortSignal.timeout(REQUEST_TIMEOUT_MS)])
        : AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    })
  } catch {
    throw new PilotError('未收到 Sequence 服务回执，请检查服务地址和网络。')
  }
  if (!response.ok) {
    const message = path === PAIR_PATH
      ? '设备配对失败，请检查配对码或重新生成。'
      : response.status === 401 || response.status === 403
        ? '设备未获授权，请重新配对。'
        : path === SNAPSHOT_PATH
          ? 'Sequence 服务未接受本次快照。'
          : 'Sequence 服务未接受本次浏览器请求。'
    throw new PilotError(`${message}（HTTP ${response.status}）`, response.status)
  }
  if (response.status === 204) return
  try {
    return await response.json()
  } catch {
    throw new PilotError('Sequence 服务回执格式无效。')
  }
}
