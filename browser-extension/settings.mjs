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
export const PAIR_PATH = '/api/browser/pairing/claim'
export const SNAPSHOT_PATH = '/api/browser/local/snapshot'

const LOCAL_HOSTS = new Set(['localhost', '127.0.0.1', '[::1]'])
const REQUEST_TIMEOUT_MS = 15_000

export class PilotError extends Error {}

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
  if (
    columns.length > SNAPSHOT_LIMITS.columns
    || columns.some((column) => !column || [...column].length > SNAPSHOT_LIMITS.columnCharacters)
  ) {
    throw new PilotError('请用逗号分隔列名，每个列名 1 至 80 个字符，最多 20 列。')
  }
  if (new Set(columns).size !== columns.length) {
    throw new PilotError('列名不能重复。')
  }
  return columns
}

export async function postJson(server, path, body, token) {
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
      signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    })
  } catch {
    throw new PilotError('未收到 Sequence 服务回执，请检查服务地址和网络。')
  }
  if (!response.ok) {
    const message = path.endsWith('/claim')
      ? '设备配对失败，请检查配对码或重新生成。'
      : response.status === 401 || response.status === 403
        ? '设备未获授权，请重新配对。'
        : 'Sequence 服务未接受本次快照。'
    throw new PilotError(`${message}（HTTP ${response.status}）`)
  }
  try {
    return await response.json()
  } catch {
    throw new PilotError('Sequence 服务回执格式无效。')
  }
}
