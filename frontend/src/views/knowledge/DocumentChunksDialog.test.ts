import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import * as knowledge from '../../api/knowledge'
import DocumentChunksDialog from './DocumentChunksDialog.vue'
import DocumentPreview from './DocumentPreview.vue'

vi.mock('../../api/knowledge', async importOriginal => ({
  ...await importOriginal<typeof knowledge>(),
  listDocumentChunks: vi.fn(),
}))

it('普通知识库分块入口也显示原文对照并在点击后切回原文', async () => {
  const document: knowledge.KnowledgeDocument = {
    id: 'doc-1', kb_id: 'kb-1', name: '操作规程.pdf', mime: 'application/pdf', size: 1024,
    sha256: '', status: 'ready', error_code: null, error_message: null, progress: 1,
    chunk_count: 2, token_count: 10, created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-01T00:00:00Z',
  }
  vi.mocked(knowledge.listDocumentChunks).mockResolvedValue({
    total: 2, offset: 0, limit: 20, chunks: [{ content: '第一页操作', available: true, positions: [{
      kind: 'pdf', page: 1, panel: 3, ocr: true, ocr_source: 'vision',
      confidence: 0.87, visual_model: 'PP-OCRv5_mobile+panel-v1',
    }] }, { content: '第二页操作', available: true, positions: [{ kind: 'pdf', page: 2 }] }],
  })
  const view = mount(DocumentChunksDialog, { props: { document }, global: { stubs: { DocumentPreview: true } } })
  try {
    await flushPromises()
    expect(view.find('[aria-label="原文与分块对照"]').exists()).toBe(true)
    expect(view.getComponent(DocumentPreview).props('interactivePdf')).toBe(true)
    expect(view.text()).toContain('第 1 页 · 区域 3 · 视觉 OCR')
    expect(view.text()).toContain('最低识别置信度 87%')
    await view.get('[aria-label="定位第 1 块原文"]').trigger('click')
    expect(view.get('.chunks-dialog__body').attributes('data-mobile-pane')).toBe('original')
    const preview = view.getComponent(DocumentPreview)
    expect(preview.props('selectedChunk')).toMatchObject({ content: '第一页操作' })
    expect(preview.props('comparing')).toBe(true)
    expect(preview.props('selectedNumber')).toBe(1)
    preview.vm.$emit('sourcePage', 2)
    await flushPromises()
    expect(preview.props('selectedChunk')).toBeUndefined()
    expect(view.find('[aria-label="全部分块"]').exists()).toBe(false)
    expect(view.find('[aria-label="定位第 1 块原文"]').exists()).toBe(true)
    expect(view.find('[aria-label="定位第 2 块原文"]').exists()).toBe(true)
  } finally {
    view.unmount()
  }
})
