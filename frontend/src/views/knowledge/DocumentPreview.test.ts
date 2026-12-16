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

it('直接阅读时使用浏览器，进入对照后保持同一阅读器，切换文件再恢复快速预览', async () => {
  vi.stubGlobal('navigator', { pdfViewerEnabled: true })
  const file = { ...document, name: '原文.pdf', mime: 'application/pdf' }
  const view = mount(DocumentPreview, {
    props: { document: file, embedded: true, interactivePdf: true },
    global: { stubs: { PdfSourcePreview: { name: 'PdfSourcePreview', template: '<div />' } } },
  })
  try {
    expect(view.get('iframe').attributes('src')).toContain('/version-1/file')
    expect(view.find('.document-preview__pages').exists()).toBe(false)
    await view.setProps({ comparing: true })
    await flushPromises()
    const reader = view.getComponent({ name: 'PdfSourcePreview' })
    expect(view.find('iframe').exists()).toBe(false)
    await view.setProps({ comparing: false })
    expect(view.getComponent({ name: 'PdfSourcePreview' }).vm).toBe(reader.vm)
    await view.setProps({ document: { ...file, id: 'version-2' } })
    expect(view.get('iframe').attributes('src')).toContain('/version-2/file')
    await view.get('.document-preview__switch-reader').trigger('click')
    expect(view.find('iframe').exists()).toBe(false)
  } finally {
    view.unmount()
    vi.unstubAllGlobals()
  }
})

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

it('只有当前 Word 分块触发的自动翻页携带匹配依据，手动翻页不会沿用', async () => {
  const chunk = { content: '截图中的表格', available: true, positions: [
    { kind: 'docx', image: 1, image_context: '完成文档审批后自动创建培训任务。' },
  ] }
  const view = mount(DocumentPreview, {
    props: {
      document: { ...document, name: '审批.docx', mime: 'application/msword', preview_status: 'ready' },
      embedded: true, comparing: true, interactivePdf: true, selectedChunk: chunk,
    },
    global: { stubs: { PdfSourcePreview: { name: 'PdfSourcePreview', template: '<div />' } } },
  })
  try {
    await flushPromises()
    const pdf = view.getComponent({ name: 'PdfSourcePreview' })
    pdf.vm.$emit('pageCount', 65)
    await flushPromises()
    const selected = view.props('selectedChunk')
    pdf.vm.$emit('locatedPage', 9, { ...chunk })
    await flushPromises()
    expect(view.emitted('sourcePage')?.at(-1)).toEqual([1, ''])
    pdf.vm.$emit('locatedPage', 9, selected)
    await flushPromises()
    expect(view.emitted('sourcePage')?.at(-1)).toEqual([9, '', selected])
    expect(view.get('input').element.value).toBe('9')
    pdf.vm.$emit('visiblePage', 10)
    await flushPromises()
    expect(view.emitted('sourcePage')?.at(-1)).toEqual([10, ''])
  } finally {
    view.unmount()
  }
})
