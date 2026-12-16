import { shallowReactive } from 'vue'
import { ApiError, requestContext, requestJson } from './client'
import { WRITE_CONFIRMED } from './requestTimings'

type Operation = 'submit' | 'release' | 'parse'
interface Receipt { operation: Operation; document?: unknown }
const checkDelays = [0, 1000, 3000]
const checkTimeout = 6000
const slowCheckMs = 8_000
const operationBytes = 16
const operationLabels = { submit: '提交', release: '发布', parse: '重新解析' }
const inFlight = new Map<string, { body: string; promise: Promise<unknown> }>()
const checking = shallowReactive(new Set<string>())
const memoryKeys = new Map<string, string>()

export class UnconfirmedWrite extends Error {
  constructor(readonly operation: Operation, readonly check: (signal?: AbortSignal) => Promise<Receipt | null>) {
    super(operationLabels[operation] + '结果待确认。网络恢复后将自动核对，也可按原设置重试。')
  }
}

export function confirmingWrite(id: string, operation?: Operation): boolean {
  const prefix = requestContext().version + ':' + id + ':'
  return operation ? checking.has(prefix + operation) : Object.keys(operationLabels).some(kind => checking.has(prefix + kind))
}

function hex(bytes: Uint8Array): string {
  return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
}

async function operationKey(scope: string, body: string) {
  // HTTPS 页面刷新后仍能复用编号。无 Web Crypto 摘要的本地预览只在内存中保留参数。
  const digest = crypto.subtle && await crypto.subtle.digest('SHA-256', new TextEncoder().encode(body))
  const key = 'ea-write:' + scope + ':' + (digest ? hex(new Uint8Array(digest)) : body)
  let value = memoryKeys.get(key) ?? hex(crypto.getRandomValues(new Uint8Array(operationBytes)))
  if (digest) {
    try {
      const saved = sessionStorage.getItem(key)
      if (saved && /^[0-9a-f]{32}$/.test(saved)) value = saved
      else sessionStorage.setItem(key, value)
    } catch {
      // 存储配额耗尽时仍要能提交，当前页面的重试继续使用相同编号。
      memoryKeys.set(key, value)
    }
  } else memoryKeys.set(key, value)
  return {
    value,
    clear() {
      if (memoryKeys.get(key) === value) memoryKeys.delete(key)
      if (digest) {
        try {
          if (sessionStorage.getItem(key) === value) sessionStorage.removeItem(key)
        } catch { /* 存储访问失败不能覆盖已经收到的业务结果。 */ }
      }
    },
  }
}

function uncertain(error: unknown): boolean {
  // 应用返回了明确的业务错误时保留具体原因，避免把上游模型错误当成响应丢失。
  return error instanceof ApiError && !error.apiCode && (error.isTimeout || [0, 502, 503].includes(error.status))
}

function assertCurrent(version: number): void {
  if (version !== requestContext().version) throw new Error('账号或工作空间已切换，请在原工作空间查看结果。')
}

async function sendWithProbe(
  endpoint: string, body: string, key: string, marker: string, check: (signal: AbortSignal) => Promise<Receipt | null>,
): Promise<unknown> {
  const post = new AbortController()
  const probe = new AbortController()
  let timer!: ReturnType<typeof setTimeout>
  const early = new Promise<Receipt>(resolve => {
    timer = setTimeout(() => {
      checking.add(marker)
      // 只有已提交的回执可以提前结束等待，未查到或补查失败时仍由原请求决定结果。
      void check(probe.signal).then(receipt => {
        if (receipt) resolve(receipt)
      }).catch(() => {}).finally(() => {
        if (!probe.signal.aborted) checking.delete(marker)
      })
    }, slowCheckMs)
  })
  try {
    const result = await Promise.race([
      requestJson(endpoint, {
        method: 'POST', body, headers: { 'Idempotency-Key': key }, signal: post.signal,
      }).then(data => ({ data })),
      early.then(receipt => ({ receipt })),
    ])
    if ('receipt' in result) {
      post.abort(WRITE_CONFIRMED)
      return result.receipt.document
    }
    return result.data
  } finally {
    clearTimeout(timer)
    probe.abort()
    checking.delete(marker)
  }
}

async function send(id: string, operation: Operation, body: string, scope: string, version: number): Promise<unknown> {
  const key = await operationKey(scope, body)
  const doc = '/api/knowledge-documents/' + encodeURIComponent(id)
  const endpoint = operation === 'parse' ? doc : '/api/document-control/documents/' + encodeURIComponent(id)
  async function check(signal?: AbortSignal): Promise<Receipt | null> {
    assertCurrent(version)
    const result = await requestJson(doc + '/operations/' + key.value, { cache: 'no-store', signal }, checkTimeout)
    // 切换版本或手动重试已取消补查时，不能由迟到的旧回执清掉这次重试的编号。
    if (signal?.aborted) return null
    assertCurrent(version)
    if (!result || typeof result !== 'object' || !('operation' in result) || result.operation !== operation) return null
    if (operation === 'parse' && (!('document' in result) || !result.document || typeof result.document !== 'object'
      || !('id' in result.document) || result.document.id !== id)) return null
    key.clear()
    return result as Receipt
  }
  assertCurrent(version)
  const marker = version + ':' + id + ':' + operation
  try {
    const result = await sendWithProbe(endpoint + '/' + operation, body, key.value, marker, check)
    key.clear()
    assertCurrent(version)
    return result
  } catch (error) {
    assertCurrent(version)
    if (!uncertain(error)) {
      key.clear()
      throw error
    }
  }

  // 响应丢失时只读回执。旧的 ready 状态无法证明本次写入已受理。
  checking.add(marker)
  try {
    for (const delay of checkDelays) {
      if (delay) await new Promise(resolve => setTimeout(resolve, delay))
      try {
        const receipt = await check()
        if (receipt) return receipt.document
      } catch (error) {
        if (!uncertain(error)) throw error
      }
    }
    throw new UnconfirmedWrite(operation, check)
  } finally {
    checking.delete(marker)
  }
}

export async function writeDocument(id: string, operation: Operation, payload: object): Promise<unknown> {
  const { scope, version } = requestContext()
  const body = JSON.stringify(payload)
  const slot = [scope, id, operation].join(':')
  const name = version + ':' + slot
  const existing = inFlight.get(name)
  if (existing) {
    if (existing.body !== body) throw new Error('正在处理该文件的上一次请求，请稍后再试。')
    return existing.promise
  }
  const promise = send(id, operation, body, slot, version)
  inFlight.set(name, { body, promise })
  try {
    return await promise
  } finally {
    inFlight.delete(name)
  }
}
