import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import * as knowledge from '../../api/knowledge'
import DocumentPreview from './DocumentPreview.vue'

vi.mock('../../api/knowledge', async importOriginal => ({
  ...await importOriginal<typeof knowledge>(),
  readDocumentText: vi.fn(),
}))

const document: knowledge.KnowledgeDocument = {
  id: 'version-1', kb_id: 'library-1', name: '检查记录.md', mime: 'text/markdown', size: 30,
  sha256: '', status: 'ready', error_code: null, error_message: null, progress: 1,
  chunk_count: 1, token_count: 20, created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-01T00:00:00Z',
}

it('点击文本分块后只标注其原文行，清除选中后恢复普通预览', async () => {
  vi.mocked(knowledge.readDocumentText).mockResolvedValue({ text: '第一行\n第二行\n第三行', truncated: false })
  const view = mount(DocumentPreview, {
    props: { document, embedded: true },
  })
  try {
    await flushPromises()
    expect(view.findAll('.document-preview__highlight-line')).toHaveLength(0)
    await view.setProps({ selectedChunk: { content: '第二行', available: true, positions: [{ kind: 'text', line_start: 2, line_end: 2 }] } })
    expect(view.get('.document-preview__highlight-line').text()).toBe('第二行')
    expect(view.get('.document-preview__selection-hint').text()).toContain('第 2 行')
    await view.setProps({ selectedChunk: undefined })
    expect(view.findAll('.document-preview__highlight-line')).toHaveLength(0)
  } finally {
    view.unmount()
  }
})
