import { getSessionSlot } from './sessionSlot'

const REQUEST_TIMEOUT_MS = 5000
const HTTP_TIMEOUT_STATUS = 408
const HTTP_GATEWAY_TIMEOUT_STATUS = 504
export const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL ?? '').replace(/\/$/, '')

let currentCsrf = ''
let currentWorkspace = ''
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

export function setSecurityContext(csrf: string, workspace: string): void { currentCsrf = csrf; currentWorkspace = workspace }
export function getWorkspaceId(): string { return currentWorkspace }
export function notifyUnauthorized(): void { window.dispatchEvent(new Event('auth-expired')) }

export class ApiError extends Error {
  constructor(message: string, public readonly status: number, public readonly requestId: string | null = null) {
    super(message)
    this.name = 'ApiError'
  }

  get isTimeout(): boolean {
    return this.status === HTTP_TIMEOUT_STATUS || this.status === HTTP_GATEWAY_TIMEOUT_STATUS
  }
}

export async function requestJson(path: string, init: RequestInit = {}, timeoutMs = REQUEST_TIMEOUT_MS): Promise<unknown> {
  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(), timeoutMs)
  try {
    const response = await fetch(API_BASE_URL + path, {
      ...init,
      credentials: 'include',
      signal: controller.signal,
      headers: { Accept: 'application/json', 'Content-Type': 'application/json', ...securityHeaders(), ...init.headers },
    })
    if (!response.ok) {
      if (response.status === 401 && !path.startsWith('/api/auth/')) notifyUnauthorized()
      // 只展示后端定义的公开错误，不直接回显代理页或服务器异常文本。
      let message = '服务暂时不可用'
      try {
        const body: unknown = await response.json()
        if (typeof body === 'object' && body !== null && 'error' in body) {
          const error = body.error
          if (typeof error === 'object' && error !== null && 'message' in error && typeof error.message === 'string') message = error.message
        }
      } catch { /* 非 JSON 错误使用统一提示。 */ }
      throw new ApiError(message, response.status, response.headers.get('X-Request-ID'))
    }
    if (response.status === 204) return null
    return await response.json() as unknown
  } catch (error) {
    if (error instanceof ApiError) throw error
    if (controller.signal.aborted) throw new ApiError('连接超时，请检查后端服务', HTTP_TIMEOUT_STATUS)
    throw new ApiError('无法连接服务，请稍后重试', 0)
  } finally {
    clearTimeout(timeout)
  }
}

export async function getJson(path: string): Promise<unknown> {
  return requestJson(path)
}

const FORM_TIMEOUT_MS = 60000

interface FormRequestOptions {
  headers?: Record<string, string>
  onProgress?: (fraction: number) => void
}

async function readFormResponse(path: string, response: Response): Promise<unknown> {
  if (!response.ok) {
    if (response.status === 401 && !path.startsWith('/api/auth/')) notifyUnauthorized()
    let message = '服务暂时不可用'
    try {
      const body: unknown = await response.json()
      if (typeof body === 'object' && body !== null && 'error' in body) {
        const error = body.error
        if (typeof error === 'object' && error !== null && 'message' in error && typeof error.message === 'string') message = error.message
      }
    } catch { /* 非 JSON 错误使用统一提示。 */ }
    throw new ApiError(message, response.status, response.headers.get('X-Request-ID'))
  }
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
    request.upload.onprogress = event => {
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
    request.ontimeout = () => reject(new ApiError('上传超时，请检查后端服务', HTTP_TIMEOUT_STATUS))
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
  const timeout = setTimeout(() => controller.abort(), FORM_TIMEOUT_MS)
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
