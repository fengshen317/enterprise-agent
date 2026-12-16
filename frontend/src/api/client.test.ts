import { afterEach, expect, it, vi } from 'vitest'
import { requestForm, requestJson, setSecurityContext } from './client'

it('文控上传只在字节增加时续期，总时限十分钟且超时不重发', async () => {
  vi.useFakeTimers()
  const xhr = {
    open: vi.fn(), setRequestHeader: vi.fn(), send: vi.fn(), timeout: 0,
    upload: { onprogress: vi.fn<(event: { loaded: number }) => void>() }, ontimeout: () => {},
  }
  vi.stubGlobal('XMLHttpRequest', class { constructor() { return xhr } })
  const result = expect(requestForm('/documents', new FormData(), { onProgress: vi.fn() }))
    .rejects.toMatchObject({ isTimeout: true })
  expect(xhr.timeout).toBe(60_000)
  vi.advanceTimersByTime(45_000)
  xhr.upload.onprogress({ loaded: 1 })
  expect(xhr.timeout).toBe(105_000)
  vi.advanceTimersByTime(10_000)
  xhr.upload.onprogress({ loaded: 1 })
  expect(xhr.timeout).toBe(105_000)
  for (let loaded = 2; loaded <= 12; loaded++) {
    vi.advanceTimersByTime(45_000)
    xhr.upload.onprogress({ loaded })
  }
  expect(xhr.timeout).toBe(600_000)
  xhr.ontimeout()
  await result
  expect(xhr.send).toHaveBeenCalledTimes(1)
})

function stalled() {
  return (_url: string, init: RequestInit) => new Promise<Response>((_, reject) => {
    init.signal?.addEventListener('abort', () => reject(init.signal?.reason), { once: true })
  })
}

it('默认 GET 建连超时后用新信号重试一次', async () => {
  vi.useFakeTimers()
  const fetcher = vi.fn(stalled()).mockImplementationOnce(stalled()).mockResolvedValueOnce(Response.json({ ok: true }))
  vi.stubGlobal('fetch', fetcher)
  const result = expect(requestJson('/api/tools')).resolves.toEqual({ ok: true })
  await Promise.all([result, vi.advanceTimersByTimeAsync(12_000)])
  expect(fetcher).toHaveBeenCalledTimes(2)
})

it('连续超时有上限，切换工作空间后不重发', async () => {
  vi.useFakeTimers()
  const fetcher = vi.fn(stalled())
  vi.stubGlobal('fetch', fetcher)
  const result = expect(requestJson('/api/tools')).rejects.toMatchObject({ isTimeout: true })
  await Promise.all([result, vi.advanceTimersByTimeAsync(24_000)])
  expect(fetcher).toHaveBeenCalledTimes(2)
  const stale = expect(requestJson('/api/tools')).rejects.toMatchObject({ isTimeout: true })
  setSecurityContext('', 'other')
  await Promise.all([stale, vi.advanceTimersByTimeAsync(12_000)])
  setSecurityContext('', '')
  expect(fetcher).toHaveBeenCalledTimes(3)
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

function mockSlowBody(delayMs: number) {
  vi.useFakeTimers()
  const fetcher = vi.fn(async (_url: string, init: RequestInit) => {
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        const timer = setTimeout(() => {
          controller.enqueue(new TextEncoder().encode('{"items":[]}'))
          controller.close()
        }, delayMs)
        init.signal?.addEventListener('abort', () => {
          clearTimeout(timer)
          controller.error(init.signal?.reason)
        }, { once: true })
      },
    })
    return new Response(body, { headers: { 'X-Request-ID': 'slow-body-request' } })
  })
  vi.stubGlobal('fetch', fetcher)
  return fetcher
}

it('允许只读目录在收到响应头后继续接收超过五秒的正文', async () => {
  mockSlowBody(7_000)
  const result = expect(requestJson('/api/tools')).resolves.toEqual({ items: [] })
  await Promise.all([result, vi.advanceTimersByTimeAsync(7_000)])
})

it('正文超过读取期限时保留响应头中的诊断编号', async () => {
  const fetcher = mockSlowBody(13_000)
  const result = expect(requestJson('/api/tools')).rejects.toMatchObject({
    isTimeout: true,
    requestId: 'slow-body-request',
  })
  await Promise.all([result, vi.advanceTimersByTimeAsync(12_000)])
  expect(fetcher).toHaveBeenCalledTimes(1)
})

it.each([
  { method: 'POST', explicitTimeout: undefined, deadline: 30_000 },
  { method: 'GET', explicitTimeout: 2_000, deadline: 2_000 },
])('保留 $method 的默认期限或调用方设置的期限', async ({ method, explicitTimeout, deadline }) => {
  const fetcher = mockSlowBody(deadline + 1_000)
  const result = expect(requestJson('/api/example', { method }, explicitTimeout)).rejects.toMatchObject({
    isTimeout: true,
  })
  await Promise.all([result, vi.advanceTimersByTimeAsync(deadline)])
  expect(fetcher).toHaveBeenCalledTimes(1)
})

it('普通写请求等候超过五秒仍能完成，不自动重复写入', async () => {
  const fetcher = mockSlowBody(9_000)
  const result = expect(requestJson('/api/example', { method: 'PUT' })).resolves.toEqual({ items: [] })
  await Promise.all([result, vi.advanceTimersByTimeAsync(9_000)])
  expect(fetcher).toHaveBeenCalledTimes(1)
})
