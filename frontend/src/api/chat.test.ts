import { afterEach, describe, expect, it, vi } from 'vitest'
import { createRun, createRunWithFiles, listConversations, parseSnapshot, watchRun, type Snapshot } from './chat'

const snapshot: Snapshot = { run: { id: 'run-1', conversation_id: 'conv-1', status: 'running', model: 'test', error_code: null, error_message: null }, message: { id: 'msg-1', conversation_id: 'conv-1', run_id: 'run-1', sequence: 2, role: 'assistant', content: '部分回答', status: 'streaming' } }

afterEach(() => vi.unstubAllGlobals())
describe('问答接口', () => {
  it('按请求显式传递对话状态，保留未指定状态的旧调用', async () => {
    const fetcher = vi.fn().mockImplementation(async () => new Response('[]'))
    vi.stubGlobal('fetch', fetcher)
    await listConversations(50, 'active')
    await listConversations()
    const page = new URL(fetcher.mock.calls[0]![0], 'http://localhost')
    expect(page.pathname).toBe('/api/conversations')
    expect(page.searchParams.get('status')).toBe('active')
    expect(page.searchParams.get('offset')).toBe('50')
    expect(new URL(fetcher.mock.calls[1]![0], 'http://localhost').searchParams.has('status')).toBe(false)
  })
  it('校验历史和快照共用的执行元数据，兼容缺少该字段的旧回复', () => {
    const execution = { continued_from: 'prev', input_sequence: 3, started_at: null, finished_at: null, has_activity: true }
    expect(parseSnapshot({ ...snapshot, message: { ...snapshot.message, execution } }).message.execution).toEqual(execution)
    expect(() => parseSnapshot({ ...snapshot, message: { ...snapshot.message, execution: { ...execution, has_activity: 'yes' } } })).toThrow()
    expect(parseSnapshot(snapshot).message.execution).toBeUndefined()
  })
  it('提交时携带幂等键，校验运行和消息归属', async () => {
    const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify(snapshot), { status: 202 }))
    vi.stubGlobal('fetch', fetcher)
    expect(await createRun('conv-1', '问题', 'same-key')).toEqual(snapshot)
    expect(JSON.parse(fetcher.mock.calls[0]?.[1]?.body as string)).toEqual({ content: '问题', idempotency_key: 'same-key' })
    expect(() => parseSnapshot({ ...snapshot, message: { ...snapshot.message, conversation_id: 'other' } })).toThrow('数据格式')
    expect(() => parseSnapshot({ run: { ...snapshot.run, status: 'unknown' }, message: snapshot.message })).toThrow('数据格式')
  })
  it('解析询问快照并按原问题标识提交回复', async () => {
    const question = { id: 'q1', mode: 'single', question: '哪个部门？', options: ['财务'], status: 'pending', selected_options: [], answer_text: null }
    expect(parseSnapshot({ ...snapshot, clarification: question }).message.clarification).toEqual(question)
    const browserQuestion = { ...question, browser_task_id: 'task-1' }
    expect(parseSnapshot({ ...snapshot, clarification: browserQuestion }).message.clarification).toEqual(browserQuestion)
    expect(() => parseSnapshot({ ...snapshot, clarification: { ...question, browser_task_id: 1 } })).toThrow('数据格式')
    expect(() => parseSnapshot({ ...snapshot, message: { ...snapshot.message, clarification: { ...question, options: [0] } } })).toThrow('数据格式')
    const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify(snapshot), { status: 202 }))
    vi.stubGlobal('fetch', fetcher)
    const answer = { question_id: 'q1', selected_options: ['财务'], text: '本部' }
    const selection = { skills: ['报销核验'] }
    await createRun('conv-1', '财务，本部', 'same-key', [], selection, answer)
    expect(JSON.parse(fetcher.mock.calls[0]?.[1]?.body as string)).toEqual({
      content: '财务，本部', idempotency_key: 'same-key', selection, clarification_answer: answer,
    })
  })
  it('带附件答复询问时同时提交选中的能力和原问题答案', async () => {
    const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify(snapshot), { status: 202 }))
    vi.stubGlobal('fetch', fetcher)
    const selection = { connectors: ['invoice'] }
    const answer = { question_id: 'q1', selected_options: ['财务'], text: '见清单' }
    const file = new File(['1,2'], '清单.csv', { type: 'text/csv' })
    await createRunWithFiles('conv-1', '财务，见清单', 'key', [file], ['doc-1'], selection, answer)
    const form = fetcher.mock.calls[0]?.[1]?.body as FormData
    expect(JSON.parse(String(form.get('selection')))).toEqual(selection)
    expect(JSON.parse(String(form.get('clarification_answer')))).toEqual(answer)
    expect(JSON.parse(String(form.get('attachment_ids')))).toEqual(['doc-1'])
    expect((form.get('files') as File).name).toBe('清单.csv')
  })
  it('快照覆盖与终态关闭连接，断线错误可展示', () => {
    class Source {
      static current: Source
      listeners = new Map<string, EventListener>()
      onerror: (() => void) | null = null
      close = vi.fn()
      constructor() { Source.current = this }
      addEventListener(name: string, listener: EventListener): void { this.listeners.set(name, listener) }
    }
    vi.stubGlobal('EventSource', Source)
    const receive = vi.fn()
    const connection = vi.fn()
    const dispose = watchRun('run-1', receive, connection)
    const source = Source.current
    source.onerror?.()
    expect(connection).toHaveBeenCalledWith(expect.stringContaining('重连'))
    source.listeners.get('snapshot')?.(new MessageEvent('snapshot', { data: JSON.stringify(snapshot) }))
    expect(receive).toHaveBeenCalledWith(snapshot)
    const completed = { ...snapshot, run: { ...snapshot.run, status: 'completed' }, message: { ...snapshot.message, content: '完整回答', status: 'completed' } }
    source.listeners.get('completed')?.(new MessageEvent('completed', { data: JSON.stringify(completed) }))
    expect(source.close).toHaveBeenCalled()
    const expired = vi.fn()
    window.addEventListener('auth-expired', expired)
    source.listeners.get('access_revoked')?.(new Event('access_revoked'))
    expect(expired).toHaveBeenCalledTimes(1)
    window.removeEventListener('auth-expired', expired)
    dispose()
    source.listeners.get('snapshot')?.(new MessageEvent('snapshot', { data: JSON.stringify(snapshot) }))
    expect(receive).toHaveBeenCalledTimes(2)
  })
})
