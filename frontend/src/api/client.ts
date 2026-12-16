import { getSessionSlot } from './sessionSlot'
import { recordTiming, requestTimings, timingAction, WRITE_CONFIRMED } from './requestTimings'

const READ_TIMEOUT_MS = 12_000
const WRITE_TIMEOUT_MS = 30_000
const HTTP_TIMEOUT_STATUS = 408
const HTTP_GATEWAY_TIMEOUT_STATUS = 504
export const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL ?? '').replace(/\/$/, '')

let currentCsrf = ''
let currentWorkspace = ''
let currentActor = ''
let contextVersion = 0
function securityHeaders(): Record<string, string> {
  return {
    'X-Session-Slot': getSessionSlot(),
    ...(currentCsrf ? { 'X-CSRF-Token': currentCsrf } : {}),
    ...(currentWorkspace ? { 'X-Workspace-ID': currentWorkspace } : {}),
  }
}

export function scopedApiUrl(path: string, query = new URLSearchParams()): string {
  // EventSource 和文件链接无法设置请求头，由后端按查询参数选择同一个 Cookie。
  query.set('workspace_id', getWorkspaceId())
  query.set('session_slot', getSessionSlot())
  return `${API_BASE_URL}${path}?${query}`
}

export function setSecurityContext(csrf: string, workspace: string, actor = ''): void {
  if (csrf !== currentCsrf || workspace !== currentWorkspace || actor !== currentActor) {
    contextVersion++
    requestTimings.value = []
  }
  currentCsrf = csrf
  currentWorkspace = workspace
  currentActor = actor
}

export function requestContext() {
  return { version: contextVersion, scope: [getSessionSlot(), currentWorkspace, currentActor].join(':') }
}
export function getWorkspaceId(): string { return currentWorkspace }
export function notifyUnauthorized(): void { window.dispatchEvent(new Event('auth-expired')) }

export class ApiError extends Error {
  constructor(
    message: string, public readonly status: number, public readonly requestId: string | null = null,
    public readonly apiCode?: string,
  ) {
    super(message)
    this.name = 'ApiError'
  }

  get isTimeout(): boolean {
    return this.status === HTTP_TIMEOUT_STATUS || this.status === HTTP_GATEWAY_TIMEOUT_STATUS
  }
}

async function responseError(response: Response, path: string): Promise<ApiError> {
  if (response.status === 401 && !path.startsWith('/api/auth/')) notifyUnauthorized()
  // 只展示后端定义的公开错误，避免直接回显代理页或服务器异常文本。
  let message = '服务暂时不可用'
  let apiCode: string | undefined
  try {
    const body: unknown = await response.json()
    if (typeof body === 'object' && body !== null && 'error' in body) {
      const error = body.error
      if (typeof error === 'object' && error !== null && 'message' in error && typeof error.message === 'string') {
        message = error.message
        if ('code' in error && typeof error.code === 'string') apiCode = error.code
      }
    }
  } catch { /* 非 JSON 错误使用统一提示。 */ }
  return new ApiError(message, response.status, response.headers.get('X-Request-ID'), apiCode)
}

export async function requestJson(path: string, init: RequestInit = {}, timeoutMs?: number): Promise<unknown> {
  return requestAttempt(path, init, timeoutMs, timeoutMs === undefined)
}

async function requestAttempt(path: string, init: RequestInit, timeoutMs: number | undefined, allowRetry: boolean): Promise<unknown> {
  const controller = new AbortController()
  const context = securityHeaders()
  let receivedHeaders = false
  const method = (init.method ?? 'GET').toUpperCase()
  // 只读页面仍需下载完整正文，弱网下可能在收到响应头后多等几秒。
  const defaultTimeout = method === 'GET' || method === 'HEAD' ? READ_TIMEOUT_MS : WRITE_TIMEOUT_MS
  const timeout = setTimeout(() => controller.abort(), timeoutMs ?? defaultTimeout)
  const version = contextVersion
  const action = timingAction(method, path)
  const start = performance.now()
  let requestId: string | null = null
  let writeRequestId: string | undefined
  let response: Response | undefined
  try {
    response = await fetch(API_BASE_URL + path, {
      ...init,
      credentials: 'include',
      signal: init.signal ? AbortSignal.any([init.signal, controller.signal]) : controller.signal,
      headers: { Accept: 'application/json', 'Content-Type': 'application/json', ...context, ...init.headers },
    })
    receivedHeaders = true
    requestId = response.headers.get('X-Request-ID')
    if (!response.ok) throw await responseError(response, path)
    if (response.status === 204) return null
    const data: unknown = await response.json()
    // 原响应可能连响应头都未送达，只从本人回执取原写请求的诊断编号。
    if (action && method === 'GET' && data && typeof data === 'object' && 'write_request_id' in data
      && typeof data.write_request_id === 'string' && /^[0-9a-f]{32}$/.test(data.write_request_id)) {
      writeRequestId = data.write_request_id
    }
    return data
  } catch (error) {
    if (init.signal?.aborted) throw error
    // 短时断链仅补发一次默认只读请求，避免跨会话读取或重复提交审批。
    if (allowRetry && (method === 'GET' || method === 'HEAD') && !receivedHeaders
      && (controller.signal.aborted || error instanceof TypeError)
      && version === contextVersion && JSON.stringify(context) === JSON.stringify(securityHeaders())) {
      return requestAttempt(path, init, timeoutMs, false)
    }
    if (controller.signal.aborted) throw new ApiError('网络响应超时，请稍后重试', HTTP_TIMEOUT_STATUS, requestId)
    if (error instanceof ApiError) throw error
    throw new ApiError('无法连接服务，请稍后重试', 0, requestId)
  } finally {
    clearTimeout(timeout)
    const viaReceipt = init.signal?.reason === WRITE_CONFIRMED
    if (action && version === contextVersion && (!init.signal?.aborted || viaReceipt)) {
      recordTiming(action, start, response, controller.signal.aborted, writeRequestId, viaReceipt)
    }
  }
}

export async function getJson(path: string): Promise<unknown> {
  return requestJson(path)
}

export async function requestJpeg(path: string, signal: AbortSignal): Promise<{ blob: Blob; headers: Headers }> {
  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(), READ_TIMEOUT_MS)
  try {
    const response = await fetch(API_BASE_URL + path, {
      credentials: 'include',
      cache: 'no-store',
      signal: AbortSignal.any([signal, controller.signal]),
      headers: { Accept: 'image/jpeg', ...securityHeaders() },
    })
    if (!response.ok) throw await responseError(response, path)
    if (response.headers.get('Content-Type')?.split(';')[0]?.trim().toLowerCase() !== 'image/jpeg') {
      throw new ApiError('浏览器画面格式不正确', 502)
    }
    return { blob: await response.blob(), headers: response.headers }
  } catch (error) {
    if (signal.aborted || error instanceof ApiError) throw error
    if (controller.signal.aborted) throw new ApiError('读取浏览器画面超时', HTTP_TIMEOUT_STATUS)
    throw new ApiError('无法连接服务，请稍后重试', 0)
  } finally {
    clearTimeout(timeout)
  }
}

const FORM_TIMEOUT_MS = 60_000
const MAX_UPLOAD_MS = 10 * FORM_TIMEOUT_MS

interface FormRequestOptions {
  timeoutMs?: number
  headers?: Record<string, string>
  onProgress?: (fraction: number) => void
}

async function readFormResponse(path: string, response: Response): Promise<unknown> {
  if (!response.ok) throw await responseError(response, path)
  if (response.status === 204) return null
  return await response.json() as unknown
}

function requestFormWithProgress(path: string, form: FormData, options: FormRequestOptions): Promise<Response> {
  // Fetch 没有文件上传进度事件，只有显示逐文件进度的调用需要此传输方式。
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest()
    request.open('POST', API_BASE_URL + path)
    request.withCredentials = true
    request.timeout = FORM_TIMEOUT_MS
    Object.entries({ Accept: 'application/json', ...securityHeaders(), ...options.headers })
      .forEach(([name, value]) => request.setRequestHeader(name, value))
    const started = performance.now()
    let lastLoaded = 0
    request.upload.onprogress = event => {
      // XHR 从发送时计时，慢链路仍在传输时应留出完整的等待窗口。
      if (event.loaded > lastLoaded) {
        lastLoaded = event.loaded
        request.timeout = Math.min(MAX_UPLOAD_MS, Math.ceil(performance.now() - started) + FORM_TIMEOUT_MS)
      }
      if (event.lengthComputable && event.total > 0) options.onProgress?.(event.loaded / event.total)
    }
    request.onload = () => {
      if (request.status < 200 || request.status > 599) {
        reject(new ApiError('无法连接服务，请稍后重试', 0))
        return
      }
      const id = request.getResponseHeader('X-Request-ID')
      resolve(new Response([204, 205, 304].includes(request.status) ? null : request.responseText, {
        status: request.status,
        headers: id ? { 'X-Request-ID': id } : {},
      }))
    }
    request.ontimeout = () => reject(new ApiError('上传超时，请刷新确认文件是否已入库后再重试', HTTP_TIMEOUT_STATUS))
    request.onerror = () => reject(new ApiError('无法连接服务，请稍后重试', 0))
    request.send(form)
  })
}

export async function requestForm(path: string, form: FormData, options?: FormRequestOptions): Promise<unknown> {
  // 上传不能复用 JSON 请求：浏览器需要自行设置 multipart boundary。
  if (options?.onProgress) {
    try {
      return await readFormResponse(path, await requestFormWithProgress(path, form, options))
    } catch (error) {
      if (error instanceof ApiError) throw error
      throw new ApiError('无法连接服务，请稍后重试', 0)
    }
  }
  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(), options?.timeoutMs ?? FORM_TIMEOUT_MS)
  try {
    const response = await fetch(API_BASE_URL + path, {
      method: 'POST',
      credentials: 'include',
      body: form,
      signal: controller.signal,
      headers: {
        Accept: 'application/json',
        ...securityHeaders(),
        ...options?.headers,
      },
    })
    return await readFormResponse(path, response)
  } catch (error) {
    if (error instanceof ApiError) throw error
    if (controller.signal.aborted) throw new ApiError('上传超时，请检查后端服务', HTTP_TIMEOUT_STATUS)
    throw new ApiError('无法连接服务，请稍后重试', 0)
  } finally {
    clearTimeout(timeout)
  }
}
