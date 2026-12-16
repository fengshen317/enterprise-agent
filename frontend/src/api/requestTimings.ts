import { shallowRef } from 'vue'

const maxSamples = 20
export const WRITE_CONFIRMED = Symbol('已通过回执确认写入')
const operations = { submit: '提交版本', release: '发布版本', parse: '重新解析' } as const
export interface RequestTiming {
  time: number
  action: string
  status: number
  requestId: string | null
  writeRequestId?: string
  totalMs: number
  serverMs: number | null
  timedOut: boolean
  viaReceipt?: boolean
}

// 仅在当前标签页保留计时，不存 URL、请求体、文件名或身份信息。
export const requestTimings = shallowRef<RequestTiming[]>([])

export function timingAction(method: string, path: string): string | undefined {
  if (method === 'GET' && /^\/api\/knowledge-documents\/[^/]+\/operations\/[^/]+$/.test(path)) return '核对操作'
  if (method !== 'POST') return
  if (/^\/api\/knowledge-documents\/[^/]+\/parse$/.test(path)) return operations.parse
  const action = /^\/api\/document-control\/documents\/[^/]+\/(submit|release)$/.exec(path)?.[1]
  if (action === 'submit' || action === 'release') return operations[action]
}

export function recordTiming(
  action: string, start: number, response: Response | undefined, timedOut: boolean, writeRequestId?: string,
  viaReceipt = false,
): void {
  const raw = response?.headers.get('Server-Timing')?.match(/(?:^|,)\s*app;dur=([\d.]+)/)?.[1]
  const sample: RequestTiming = {
    time: Date.now(), action, status: response?.status ?? 0,
    requestId: response?.headers.get('X-Request-ID') ?? null,
    totalMs: Math.round(performance.now() - start),
    serverMs: raw && Number.isFinite(Number(raw)) ? Math.round(Number(raw)) : null,
    timedOut, writeRequestId, viaReceipt,
  }
  requestTimings.value = [sample, ...requestTimings.value.slice(0, maxSamples - 1)]
}
