import { mount, flushPromises } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import { requestJson } from '../../api/client'
import { readParsedDocument, type KnowledgeChunkItem } from '../../api/knowledge'
import ParsedText from './ParsedText.vue'
import { buildReading, readingMarkdownSections } from './parsedText'

vi.mock('../../api/client', async original => ({
  ...await original<typeof import('../../api/client')>(), requestJson: vi.fn(),
}))

const chunk = (ordinal: number, content: string, pos: object = {}): KnowledgeChunkItem => ({
  ordinal, content, available: true, positions: [{ kind: 'docx', ...pos }],
})

it('按引擎边界恢复长段，保留相同段落，检索线索不进入 Markdown', () => {
  const meta = { section: '检验', fulltext_prefix: '章节：检验\n' }
  const blocks = buildReading([
    chunk(0, '章节：检验\n零件编号', { ...meta, fulltext_version: 1 }),
    chunk(1, '章节：检验\n编号 A1', { ...meta, fulltext_continue: true, fulltext_body: ' A1' }),
    chunk(2, '章节：检验\n零件编号 A1', { ...meta, overlap_text: '仅检索', search_hints: ['线索'] }),
  ])
  expect(blocks.map(b => b.markdown)).toEqual(['## 检验\n\n零件编号 A1', '零件编号 A1'])
  expect(blocks[0].end).toBe(1)
})

it('旧版本不猜重叠，同一图片的解读与转录只显示一张图', () => {
  const p = { section: '流程', figure_id: 'a', paragraph_start: 2, image: 1 }
  const blocks = buildReading([
    chunk(0, '模型生成的图表描述\nA → B', { ...p, generated: true, preview_jpeg: 'AAAA' }),
    chunk(1, '章节：流程，图片文字\nA B', { ...p, ocr: true }),
    chunk(2, 'A B', { ...p, paragraph_start: 5 }),
  ])
  expect(blocks[0].markdown).toContain('> **模型解读**')
  expect(blocks[1].text).toBe('A B')
  expect(blocks[1].figure).toBeUndefined()
  expect(blocks[2].figure).toEqual(blocks[0].figure)
})

it('合并续表的全文源码并保留逐页定位', () => {
  const header = '| 编号 | 项目 | 结果 |\n|---|---|---|\n'
  const meta = { kind: 'pdf', table_source: 'deepdoc', layout_type: 'image_table', logical_table_id: 'a' }
  const blocks = buildReading([
    chunk(0, header + '| A | 检验 |  |', { ...meta, page: 1, logical_row_start: 1, logical_row_end: 1 }),
    chunk(1, header + '|  |  | 合格 |\n| B | 验收 | 完成 |',
      { ...meta, page: 2, logical_row_start: 1, logical_row_end: 2, table_row_continuation: true, table_continued_from: 1 }),
    chunk(2, header + '| C | 归档 | 完成 |', { ...meta, page: 3, logical_table_id: 'b' }),
  ])
  const parts = readingMarkdownSections(blocks)
  expect(parts[0].text).toContain('| A | 检验 | 合格 |')
  expect(parts[1]).toEqual({ text: '| B | 验收 | 完成 |', continuation: true })
  expect(parts[2].text).toContain(header.trim())
  expect(blocks[1].location).toContain('第 2 页')
  expect(blocks[1].location).toContain('续表')
})

it('切换源码、表格与对照保持定位，正文作为文本渲染', async () => {
  const chunks = [
    chunk(0, '<img src="https://invalid.example">', { fulltext_version: 1 }),
    chunk(1, '编号 | 名称\n01 | 设备', { table: 1, row_start: 1, row_end: 2 }),
  ]
  const view = mount(ParsedText, { props: { chunks, name: '设备.docx' } })
  await flushPromises()
  const click = (name: string) => view.findAll('button').find(b => b.text() === name)!.trigger('click')
  expect(view.find('.parsed-text__article img').exists()).toBe(false)
  await click('表格 1')
  await view.get('.parsed-text__catalog button').trigger('click')
  await click('Markdown 源码')
  expect(view.text()).toContain('| --- | --- |')
  await click('原文对照')
  expect(view.emitted('locate')?.at(-1)?.[0]).toBe(1)
  await click('查看分块 2')
  expect(view.emitted('jump')?.[0][0]).toBe(1)
  view.unmount()
})

it('全文分页传递首批 run id，拒绝缺页、错位或跨批混读', async () => {
  const first = { total: 2, offset: 0, limit: 100, index_run_id: 'abc', chunks: [chunk(0, '甲')] }
  const next = { ...first, offset: 1, chunks: [chunk(1, '乙')] }
  const request = vi.mocked(requestJson)
  const signal = new AbortController().signal
  request.mockResolvedValueOnce(first).mockResolvedValueOnce(next)
  expect((await readParsedDocument('doc', signal)).chunks).toHaveLength(2)
  expect(request.mock.calls.at(-1)?.[0]).toContain('index_run_id=abc')
  for (const page of [{ ...next, chunks: [] }, { ...next, index_run_id: 'def' }, { ...next, offset: 0 }, first]) {
    request.mockResolvedValueOnce(first).mockResolvedValueOnce(page)
    await expect(readParsedDocument('doc', signal)).rejects.toThrow('解析批次')
  }
})
