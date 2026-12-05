import { afterEach, expect, it, vi } from 'vitest'
import { requestJson } from './client'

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
  { method: 'POST', explicitTimeout: undefined, deadline: 5_000 },
  { method: 'GET', explicitTimeout: 2_000, deadline: 2_000 },
])('保留 $method 的原默认期限或调用方设置的期限', async ({ method, explicitTimeout, deadline }) => {
  const fetcher = mockSlowBody(deadline + 1_000)
  const result = expect(requestJson('/api/example', { method }, explicitTimeout)).rejects.toMatchObject({
    isTimeout: true,
  })
  await Promise.all([result, vi.advanceTimersByTimeAsync(deadline)])
  expect(fetcher).toHaveBeenCalledTimes(1)
})
