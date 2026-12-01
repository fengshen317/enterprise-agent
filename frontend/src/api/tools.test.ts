import { afterEach, expect, it, vi } from 'vitest'
import { getToolCalls } from './tools'

afterEach(() => vi.unstubAllGlobals())

it('兼容旧工具审计和没有来源的调用，校验新返回的引用片段', async () => {
  const row = {
    id: 'a', run_id: 'r', tool_name: 'search_knowledge_base', status: 'completed', result: '{}', error_code: null,
    tool_version: 1, risk_level: 'read', approval_required: false, arguments_digest: null, days: null,
    created_at: '', finished_at: null,
  }
  const chunk = { index: 2, document_id: 'd', document_name: '资料', content: '引用原文', similarity: null }
  const rows = [row, { ...row, source_chunks: null }, { ...row, source_chunks: [chunk] }]
  vi.stubGlobal('fetch', vi.fn()
    .mockResolvedValueOnce(new Response(JSON.stringify(rows)))
    .mockResolvedValueOnce(new Response(JSON.stringify([{ ...row, source_chunks: [{ ...chunk, index: 0 }] }]))))
  expect(await getToolCalls('r')).toEqual(rows)
  await expect(getToolCalls('r')).rejects.toThrow('工具记录格式不正确')
})
