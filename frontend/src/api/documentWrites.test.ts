import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { setSecurityContext } from './client'
import { releaseControlledVersion, submitControlledVersion } from './documentControl'
import { parseKnowledgeDocument } from './knowledge'
import { confirmingWrite, UnconfirmedWrite } from './documentWrites'
import { requestTimings } from './requestTimings'

const doc = {
  id: 'doc', kb_id: 'kb', name: '测试.pdf', mime: 'application/pdf', size: 1, sha256: 'x',
  status: 'uploaded', progress: 0, chunk_count: 11, token_count: 0, created_at: '', updated_at: '',
  error_code: null, error_message: null,
}
const disconnected = new TypeError('network disconnected')

beforeEach(() => {
  vi.useFakeTimers()
  setSecurityContext('csrf', 'workspace')
})

afterEach(() => {
  setSecurityContext('', '')
  vi.restoreAllMocks()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  sessionStorage.clear()
})

it('慢响应超过八秒就查一次回执，确认已提交后不再等到三十秒', async () => {
  let sent!: () => void
  const sending = new Promise<void>(resolve => { sent = resolve })
  const fetcher = vi.fn().mockImplementationOnce((_url: string, init: RequestInit) => new Promise<Response>((_, reject) => {
    init.signal!.addEventListener('abort', () => reject(init.signal!.reason), { once: true })
    sent()
  })).mockResolvedValueOnce(Response.json({ operation: 'parse', document: doc }))
  vi.stubGlobal('fetch', fetcher)
  const pending = parseKnowledgeDocument('doc')
  await sending
  await vi.advanceTimersByTimeAsync(7_999)
  expect(fetcher).toHaveBeenCalledTimes(1)
  await vi.advanceTimersByTimeAsync(1)
  expect(fetcher).toHaveBeenCalledTimes(2)
  expect(await pending).toEqual(doc)
  expect(fetcher.mock.calls[0][1].signal.aborted).toBe(true)
  expect(requestTimings.value.find(item => item.action === '重新解析')).toMatchObject({ viaReceipt: true, timedOut: false })
  await vi.advanceTimersByTimeAsync(30_000)
  expect(fetcher).toHaveBeenCalledTimes(2)
})

it('提前核对没有回执时继续等原请求，三十秒超时后再次核对', async () => {
  const writeRequestId = 'a'.repeat(32)
  let sent!: () => void
  const sending = new Promise<void>(resolve => { sent = resolve })
  const fetcher = vi.fn().mockImplementationOnce((_url: string, init: RequestInit) => new Promise<Response>((_, reject) => {
    init.signal!.addEventListener('abort', () => reject(init.signal!.reason), { once: true })
    sent()
  })).mockResolvedValueOnce(Response.json({ operation: null }))
    .mockResolvedValueOnce(Response.json({ operation: 'parse', document: doc, write_request_id: writeRequestId }))
  vi.stubGlobal('fetch', fetcher)
  const pending = parseKnowledgeDocument('doc')
  await sending
  await vi.advanceTimersByTimeAsync(8_000)
  expect(fetcher).toHaveBeenCalledTimes(2)
  expect(fetcher.mock.calls[0][1].signal.aborted).toBe(false)
  await vi.advanceTimersByTimeAsync(21_999)
  await vi.advanceTimersByTimeAsync(1)
  expect(await pending).toEqual(doc)
  expect(fetcher).toHaveBeenCalledTimes(3)
  expect(requestTimings.value).toMatchObject([
    { action: '核对操作', timedOut: false, status: 200, writeRequestId },
    { action: '重新解析', timedOut: true, serverMs: null, status: 0 },
    { action: '核对操作', timedOut: false, status: 200 },
  ])
})

it('原请求先成功时停止提前核对，不把取消核对计为网络失败', async () => {
  let reply!: (response: Response) => void
  const response = new Promise<Response>(resolve => { reply = resolve })
  const fetcher = vi.fn().mockReturnValueOnce(response)
    .mockImplementationOnce((_url: string, init: RequestInit) => new Promise<Response>((_, reject) => {
      init.signal!.addEventListener('abort', () => reject(init.signal!.reason), { once: true })
    }))
  vi.stubGlobal('fetch', fetcher)
  const pending = submitControlledVersion('doc', '')
  await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1))
  await vi.advanceTimersByTimeAsync(8_000)
  expect(confirmingWrite('doc')).toBe(true)
  reply(new Response(null, { status: 204 }))
  await pending
  expect(fetcher.mock.calls[1][1].signal.aborted).toBe(true)
  expect(confirmingWrite('doc')).toBe(false)
  expect(requestTimings.value).toMatchObject([{ action: '提交版本', status: 204, timedOut: false }])
})

it('应用已明确返回业务错误时直接显示原因，不把 502 一律判为断网', async () => {
  vi.useRealTimers()
  const fetcher = vi.fn().mockResolvedValueOnce(Response.json({
    error: { code: 'RAGFLOW_FAILED', message: '文档配置无效' },
  }, { status: 502 }))
  vi.stubGlobal('fetch', fetcher)
  await expect(parseKnowledgeDocument('doc')).rejects.toThrow('文档配置无效')
  expect(fetcher).toHaveBeenCalledTimes(1)
})

it('浏览器存储空间用尽时仍可发送请求并在内存复用编号', async () => {
  const fetcher = vi.fn().mockRejectedValueOnce(disconnected)
    .mockImplementation(async () => Response.json({ operation: null }))
  vi.stubGlobal('fetch', fetcher)
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation((key: string) => {
    if (key.startsWith('ea-write:')) throw new DOMException('已满', 'QuotaExceededError')
  })
  const failed = expect(submitControlledVersion('other-doc', '')).rejects.toBeInstanceOf(UnconfirmedWrite)
  await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2))
  await vi.advanceTimersByTimeAsync(5_000)
  await failed
  fetcher.mockResolvedValueOnce(new Response(null, { status: 204 }))
  await submitControlledVersion('other-doc', '')
  const keys = fetcher.mock.calls.filter(([, init]) => init.method === 'POST').map(([, init]) => init.headers['Idempotency-Key'])
  expect(keys).toEqual([expect.any(String), keys[0]])
})

it('请求丢失响应后只查回执，等待提交可见才接管解析进度', async () => {
  const fetcher = vi.fn().mockRejectedValueOnce(disconnected)
    .mockResolvedValueOnce(Response.json({ operation: null, document: null }))
    .mockResolvedValueOnce(Response.json({ operation: 'parse', document: doc }))
  vi.stubGlobal('fetch', fetcher)
  const pending = parseKnowledgeDocument('doc')
  // Web Crypto 摘要由真实异步任务完成，先等首次查询发出再推进虚拟时钟。
  await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2))
  expect(confirmingWrite('doc')).toBe(true)
  await vi.advanceTimersByTimeAsync(5_000)
  expect(await pending).toEqual(doc)
  const key = fetcher.mock.calls[0][1].headers['Idempotency-Key']
  expect(key).toBeTruthy()
  expect(fetcher.mock.calls.slice(1).map(([url]) => url)).toEqual(Array(2).fill('/api/knowledge-documents/doc/operations/' + key))
  expect(fetcher.mock.calls.filter(([, init]) => init.method === 'POST')).toHaveLength(1)
  expect(confirmingWrite('doc')).toBe(false)
})

it('发布网关超时只查本人回执，重复点击共用一次请求', async () => {
  const fetcher = vi.fn().mockResolvedValueOnce(new Response(null, { status: 504 }))
    .mockResolvedValueOnce(Response.json({ operation: 'release' }))
  vi.stubGlobal('fetch', fetcher)
  await Promise.all([releaseControlledVersion('doc', ['a', 'b']), releaseControlledVersion('doc', ['b', 'a'])])
  expect(fetcher).toHaveBeenCalledTimes(2)
  expect(fetcher.mock.calls[0][1].method).toBe('POST')
  expect(fetcher.mock.calls[1][1].cache).toBe('no-store')
})

it('手动重试复用未确认的编号，确认后的下次操作生成新编号', async () => {
  const fetcher = vi.fn().mockRejectedValueOnce(disconnected)
    .mockImplementation(async () => Response.json({ operation: null }))
  vi.stubGlobal('fetch', fetcher)
  const pending = expect(submitControlledVersion('doc', '')).rejects.toBeInstanceOf(UnconfirmedWrite)
  await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2))
  await vi.advanceTimersByTimeAsync(5_000)
  await pending
  expect(fetcher).toHaveBeenCalledTimes(4)
  fetcher.mockImplementation(async () => new Response(null, { status: 204 }))
  await submitControlledVersion('doc', '')
  await submitControlledVersion('doc', '')
  const keys = fetcher.mock.calls.filter(([, init]) => init.method === 'POST').map(([, init]) => init.headers['Idempotency-Key'])
  expect(keys[0]).toBe(keys[1])
  expect(keys[2]).not.toBe(keys[1])
})

it('提交后切换工作空间不会跨空间查询或继续发布', async () => {
  const fetcher = vi.fn().mockRejectedValueOnce(disconnected)
  vi.stubGlobal('fetch', fetcher)
  const result = submitControlledVersion('doc', '')
  setSecurityContext('csrf', 'other')
  await expect(result).rejects.toThrow('工作空间')
  expect(fetcher.mock.calls.length).toBeLessThanOrEqual(1)
})

it('权限错误不查回执，耗时采样不记录用户、路径参数、收件人或正文', async () => {
  const fetcher = vi.fn().mockResolvedValueOnce(new Response(null, {
    status: 403, headers: { 'Server-Timing': 'app;dur=54.32', 'X-Request-ID': 'req1' },
  }))
  vi.stubGlobal('fetch', fetcher)
  await expect(releaseControlledVersion('private-doc', ['person'])).rejects.toMatchObject({ status: 403 })
  expect(fetcher).toHaveBeenCalledTimes(1)
  expect(requestTimings.value[0]).toMatchObject({ status: 403, serverMs: 54, requestId: 'req1' })
  expect(JSON.stringify(requestTimings.value)).not.toMatch(/private-doc|person|csrf/)
  setSecurityContext('csrf', 'next')
  expect(requestTimings.value).toHaveLength(0)
})
