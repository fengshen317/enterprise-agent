import { afterEach, expect, it, vi } from 'vitest'
import { createRun, createRunWithFiles, parseSnapshot } from './chat'
import { getMemories, deleteMemory, saveMemory, switchMemory } from './chatMemory'

const entry = { id: 'm1', project_id: 'p1', content: '先说结论', enabled: true, version: 1, updated_at: '2026-12-04' }
const library = {
  enabled: true, project_name: '周报', project_id: 'p1', items: [entry],
  max_active: 4, max_content: 300, max_per_scope: 20,
}
const snapshot = {
  run: { id: 'r', conversation_id: 'c', model: 'm', status: 'completed', error_code: null, error_message: null },
  message: { id: 'a', role: 'assistant', conversation_id: 'c', run_id: 'r', content: '回答', sequence: 2,
    status: 'completed', memory_refs: [{ id: 'm1', version: 1, scope: 'project' }] },
}

afterEach(() => vi.unstubAllGlobals())

it('仅通过对话或项目定位管理范围，删除时传入所见版本', async () => {
  const fetcher = vi.fn()
  for (const payload of [library, library, entry, { enabled: false }]) {
    fetcher.mockResolvedValueOnce(Response.json(payload))
  }
  fetcher.mockResolvedValueOnce(new Response(null, { status: 204 }))
  vi.stubGlobal('fetch', fetcher)
  expect(await getMemories('c', 'ignored')).toEqual(library)
  expect(fetcher.mock.calls[0]![0]).toBe('/api/chat/memories?conversation_id=c')
  await getMemories('', 'p1')
  expect(fetcher.mock.calls[1]![0]).toBe('/api/chat/memories?project_id=p1')
  await saveMemory({ content: entry.content, project_id: entry.project_id })
  expect(JSON.parse(fetcher.mock.calls[2]![1].body)).toEqual({ content: entry.content, project_id: 'p1' })
  await switchMemory(false)
  expect(fetcher.mock.calls[3]![1].method).toBe('PUT')
  await deleteMemory(entry)
  expect(fetcher.mock.calls[4]![0]).toBe('/api/chat/memories/m1?version=1')
})

it('正文和附件发送只携带本轮排除选项，快照拒绝伪造范围和版本', async () => {
  const fetcher = vi.fn().mockImplementation(() => Promise.resolve(Response.json(snapshot)))
  vi.stubGlobal('fetch', fetcher)
  const once = { excluded_ids: ['m1'] }
  const result = await createRun('c', '问题', 'key', [], undefined, undefined, undefined, once)
  expect(JSON.parse(fetcher.mock.calls[0]![1].body).memory).toEqual(once)
  expect(result.message.memory_refs).toEqual(snapshot.message.memory_refs)
  await createRunWithFiles('c', '问题', 'key2', [new File(['ok'], 'a.txt')], [], undefined, undefined, { enabled: false })
  expect(JSON.parse(fetcher.mock.calls[1]![1].body.get('memory'))).toEqual({ enabled: false })
  for (const bad of [null, {}, [{ id: 'x', version: -1, scope: 'project' }], [{ id: 'x', version: 1, scope: 'all' }]]) {
    expect(() => parseSnapshot({ ...snapshot, message: { ...snapshot.message, memory_refs: bad } })).toThrow()
  }
})
