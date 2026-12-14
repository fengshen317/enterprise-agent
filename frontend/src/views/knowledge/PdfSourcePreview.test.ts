import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import PdfSourcePreview from './PdfSourcePreview.vue'

const pdf = vi.hoisted(() => {
  const page = {
    getViewport: ({ scale }: { scale: number }) => ({
      width: 300 * scale, height: 400 * scale,
      convertToViewportPoint: (x: number, y: number) => [x * scale, (400 - y) * scale],
    }),
    render: vi.fn(() => ({ promise: Promise.resolve(), cancel: vi.fn() })),
    getTextContent: vi.fn(async () => ({
      items: [{ str: 'Page one source text', transform: [1, 0, 0, 1, 50, 350], width: 120, height: 12 }],
    })),
  }
  class PrivatePdf {
    #pagesNumber = 2
    get numPages(): number { return this.#pagesNumber }
    async getPage(): Promise<typeof page> {
      // 模拟 PDF.js 内部私有字段；响应式代理不能作为这些方法的 this。
      if (this.#pagesNumber < 1) throw new Error('空 PDF')
      return page
    }
  }
  return { page, getDocument: vi.fn(() => ({ promise: Promise.resolve(new PrivatePdf()), destroy: vi.fn() })) }
})

vi.mock('pdfjs-dist', () => ({ getDocument: pdf.getDocument, GlobalWorkerOptions: {} }))

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class { observe(): void {} disconnect(): void {} })
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({} as CanvasRenderingContext2D)
})
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals() })

it('连续阅读时页码双向更新，跳页复用已打开的 PDF', async () => {
  const reader = document.createElement('div')
  reader.className = 'document-preview__reader'
  document.body.append(reader)
  const view = mount(PdfSourcePreview, { attachTo: reader, props: { url: '/sample.pdf', page: 1 } })
  try {
    await flushPromises()
    const pages = view.findAll('[data-pdf-page]')
    expect(pages).toHaveLength(2)
    Object.defineProperty(pages[1]!.element, 'offsetTop', { value: 800 })
    reader.scrollTop = 850
    reader.dispatchEvent(new Event('scroll'))
    expect(view.emitted('visiblePage')?.at(-1)).toEqual([2])
    await view.setProps({ page: 2 })
    expect(reader.scrollTop).toBe(850)
    reader.scrollTop = 0
    reader.dispatchEvent(new Event('scroll'))
    expect(view.emitted('visiblePage')?.at(-1)).toEqual([1])
    await view.setProps({ page: 1 })
    await view.setProps({ page: 2 })
    expect(reader.scrollTop).toBe(800)
    expect(pdf.getDocument).toHaveBeenCalledTimes(1)
  } finally {
    view.unmount()
    reader.remove()
  }
})

it('优先用分块来源区域高亮 PDF，缺少坐标时匹配原文文字', async () => {
  const reader = document.createElement('div')
  document.body.append(reader)
  Object.defineProperties(reader, { clientHeight: { value: 120 }, scrollHeight: { value: 1200 } })
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    return { top: this.classList.contains('pdf-source-preview__highlight') ? 400 : 0 } as DOMRect
  })
  const view = mount(PdfSourcePreview, {
    attachTo: reader,
    props: {
      url: '/api/knowledge-documents/version-1/file', page: 1,
      selectedChunk: { content: 'Page one source text', available: true,
        positions: [{ kind: 'pdf', page: 1, rect: [10, 80, 20, 35], coordinate_system: 'ragflow' }] },
    },
  })
  try {
    await flushPromises()
    expect(view.emitted('pageCount')?.at(-1)?.[0]).toBe(2)
    expect(view.find('[role="alert"]').exists()).toBe(false)
    expect(view.findAll('.pdf-source-preview__highlight')).toHaveLength(1)
    expect(view.emitted('highlightState')?.at(-1)?.[0]).toBe('area')
    await view.setProps({ selectedChunk: { content: '扫描正文', available: true, positions: [{
      kind: 'pdf', page: 1, coordinate_system: 'image_pixels', bbox: [30, 40, 150, 120],
      image_width: 300, image_height: 400,
    }] } })
    await flushPromises()
    const pixelArea = view.find('.pdf-source-preview__highlight')
    expect(pixelArea.attributes('style')).toContain('left: 60px')
    expect(pixelArea.attributes('style')).toContain('top: 80px')
    expect(reader.scrollTop).toBeGreaterThan(0)
    expect(view.emitted('highlightState')?.at(-1)?.[0]).toBe('area')
    await view.setProps({ selectedChunk: { content: 'Page one source text', available: true, positions: [{ kind: 'pdf', page: 1 }] } })
    await flushPromises()
    expect(view.findAll('.pdf-source-preview__highlight')).toHaveLength(1)
    expect(view.emitted('highlightState')?.at(-1)?.[0]).toBe('text')
  } finally {
    view.unmount()
    reader.remove()
  }
})
