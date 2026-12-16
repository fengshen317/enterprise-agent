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
  const pages = new Map<number, typeof page>()
  class PrivatePdf {
    #pagesNumber = 2
    get numPages(): number { return this.#pagesNumber }
    async getPage(number: number): Promise<typeof page> {
      // 模拟 PDF.js 内部私有字段；响应式代理不能作为这些方法的 this。
      if (this.#pagesNumber < 1) throw new Error('空 PDF')
      return pages.get(number) ?? page
    }
  }
  return { pages, page, getDocument: vi.fn(() => ({ promise: Promise.resolve(new PrivatePdf()), destroy: vi.fn() })) }
})

vi.mock('pdfjs-dist', () => ({ getDocument: pdf.getDocument, GlobalWorkerOptions: {} }))

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class { observe(): void {} disconnect(): void {} })
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({} as CanvasRenderingContext2D)
})
afterEach(() => { pdf.pages.clear(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

it('小 PDF 单次读取，较大文件保留按需分段加载', async () => {
  const view = mount(PdfSourcePreview, { props: { url: '/sample.pdf', page: 1, size: 412000 } })
  try {
    expect(pdf.getDocument).toHaveBeenCalledWith(expect.objectContaining({
      disableRange: true, disableStream: false, withCredentials: true,
    }))
    await view.setProps({ url: '/large.pdf', size: 8000000 })
    expect(pdf.getDocument).toHaveBeenLastCalledWith(expect.objectContaining({
      disableRange: false, disableStream: true, disableAutoFetch: true, withCredentials: true,
    }))
  } finally { view.unmount() }
})

it('只在 Office 对照模式回传当前页文字，翻页更新匹配依据', async () => {
  const view = mount(PdfSourcePreview, { props: { url: '/sample.pdf', page: 1 } })
  await flushPromises()
  expect(view.emitted('pageText')).toBeUndefined()
  await view.setProps({ readPageText: true })
  await flushPromises()
  expect(view.emitted('pageText')?.at(-1)).toEqual([1, 'Page one source text'])
  await view.setProps({ page: 2 })
  await flushPromises()
  expect(view.emitted('pageText')?.at(-1)).toEqual([2, 'Page one source text'])
  view.unmount()
})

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
    await view.setProps({ selectedChunk: { content: "两行", available: true, positions: [{
      kind: "pdf", page: 1, coordinate_system: "page_ratio", boxes: [[0.1, 0.1, 0.4, 0.2], [0, 0.3, 1, 0.4]],
    }] } })
    await flushPromises()
    expect(view.findAll(".pdf-source-preview__highlight")).toHaveLength(2)
    await view.setProps({ selectedChunk: { content: 'Page one source text', available: true, positions: [{ kind: 'pdf', page: 1 }] } })
    await flushPromises()
    expect(view.findAll('.pdf-source-preview__highlight')).toHaveLength(1)
    expect(view.emitted('highlightState')?.at(-1)?.[0]).toBe('text')
  } finally {
    view.unmount()
    reader.remove()
  }
})

it('目录点线和重复片段不能将高亮带回前一项', async () => {
  const dots = '.'.repeat(40)
  const line = (str: string, y: number) => ({ str, transform: [1, 0, 0, 1, 50, y], width: 120, height: 12 })
  pdf.page.getTextContent.mockResolvedValueOnce({ items: [
    line('上一条' + dots, 360), line('本条供应商协同与报告管理操作规范正文内容的详细说明及操作流程图示示例', 100),
  ] })
  const view = mount(PdfSourcePreview, { props: {
    url: '/sample.pdf', page: 1, selectedChunk: {
      content: dots + '本条供应商协同与报告管理操作规范正文内容的详细说明及操作流程图示示例，附录', available: true,
    },
  } })
  await flushPromises()
  expect(view.get('.pdf-source-preview__highlight').attributes('style')).toContain('top: 576px')
  view.unmount()
})

it('页尾高亮不会把自动滚动当成用户翻页，继续手动滚动才切页', async () => {
  const reader = document.createElement('div')
  reader.className = 'document-preview__reader'
  document.body.append(reader)
  Object.defineProperties(reader, { clientHeight: { value: 600 }, scrollHeight: { value: 1650 } })
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    return { top: this.classList.contains('pdf-source-preview__highlight') ? 760 : 0 } as DOMRect
  })
  const view = mount(PdfSourcePreview, { attachTo: reader, props: { url: '/sample.pdf', page: 1 } })
  try {
    await flushPromises()
    Object.defineProperty(view.get('[data-pdf-page="2"]').element, 'offsetTop', { value: 816 })
    await view.setProps({ selectedChunk: { content: 'Page one source text', available: true } })
    await flushPromises()
    expect(reader.scrollTop).toBe(640)
    reader.dispatchEvent(new Event('scroll'))
    expect(view.emitted('visiblePage')).toBeUndefined()
    reader.scrollTop = 865
    reader.dispatchEvent(new Event('scroll'))
    expect(view.emitted('visiblePage')?.at(-1)).toEqual([2])
  } finally {
    view.unmount()
    reader.remove()
  }
})

it('连续切换分块只换高亮，晚返回的文字不能覆盖新区域或重画画布', async () => {
  type Content = Awaited<ReturnType<typeof pdf.page.getTextContent>>
  let finish!: (text: Content) => void
  pdf.page.getTextContent.mockImplementationOnce(() => new Promise<Content>(resolve => { finish = resolve }))
  const view = mount(PdfSourcePreview, { props: { url: '/sample.pdf', page: 1 } })
  try {
    await flushPromises()
    const initialRenders = pdf.page.render.mock.calls.length
    const canvas = view.get('[data-pdf-page="1"] canvas').element
    const first = { content: '初始文字可能延后', available: true }
    await view.setProps({ selectedChunk: first })
    await flushPromises()
    const region = (top: number) => ({
      content: '审批节点', available: true, positions: [{
        kind: 'pdf', page: 1, coordinate_system: 'page_ratio', boxes: [[0.1, top, 0.6, top + 0.1]],
      }],
    })
    for (const top of [0.5, 0.3, 0.5]) {
      await view.setProps({ selectedChunk: region(top) })
      await flushPromises()
      expect(view.get('.pdf-source-preview__highlight').attributes('style')).toContain('top: ' + top * 800 + 'px')
    }
    finish({ items: [{ str: first.content, transform: [1, 0, 0, 1, 50, 350], width: 120, height: 12 }] })
    await flushPromises()
    expect(view.get('.pdf-source-preview__highlight').attributes('style')).toContain('top: 400px')
    expect(view.get('[data-pdf-page="1"] canvas').element).toBe(canvas)
    expect(pdf.page.render.mock.calls).toHaveLength(initialRenders)
    const requests = pdf.page.getTextContent.mock.calls.length
    await view.setProps({ selectedChunk: first })
    await flushPromises()
    expect(pdf.page.getTextContent.mock.calls).toHaveLength(requests)
    expect(view.emitted('highlightState')?.at(-1)).toEqual(['text'])
    await view.setProps({ selectedChunk: undefined })
    expect(view.find('.pdf-source-preview__highlight').exists()).toBe(false)
  } finally {
    view.unmount()
  }
})

it('文字层不可读时保留页面，下一次点击坐标块仍能定位', async () => {
  pdf.page.getTextContent.mockRejectedValueOnce(new Error('文字层不可读'))
  const view = mount(PdfSourcePreview, { props: { url: '/sample.pdf', page: 1,
    selectedChunk: { content: '扫描件', available: true },
  } })
  try {
    await flushPromises()
    expect(view.find('[role=alert]').exists()).toBe(false)
    expect(view.find('[data-pdf-page="1"] canvas').exists()).toBe(true)
    await view.setProps({ selectedChunk: { content: '扫描图', available: true, positions: [
      { kind: 'pdf', page: 1, layout_type: 'image_panel', coordinate_system: 'page_ratio', boxes: [[0.2, 0.3, 0.5, 0.4]] },
    ] } })
    await flushPromises()
    expect(view.emitted('highlightState')?.at(-1)).toEqual(['area'])
    expect(view.find('.pdf-source-preview__highlight--figure').exists()).toBe(true)
  } finally {
    view.unmount()
  }
})

it('Word 插图只高亮当前页唯一的关联正文，不给模型解读或重复图题猜位置', async () => {
  const caption = '图示为文档审批的完整流程'
  pdf.page.getTextContent.mockResolvedValueOnce({ items: [
    { str: caption, transform: [1, 0, 0, 1, 45, 286], width: 110, height: 12 },
    { str: '重复的图表说明文字', transform: [1, 0, 0, 1, 30, 141], width: 110, height: 12 },
    { str: '重复的图表说明文字', transform: [1, 0, 0, 1, 30, 70], width: 110, height: 12 },
  ] })
  const block = (anchor: string) => ({
    content: '模型生成的图表描述\n' + caption, available: true, positions: [
      { kind: 'docx', image: 1, generated: true, image_context: anchor, paragraph_start: 149 },
    ],
  })
  const view = mount(PdfSourcePreview, { props: { url: '/preview.pdf', page: 1, selectedChunk: block(caption) } })
  try {
    await flushPromises()
    expect(view.emitted('highlightState')?.at(-1)).toEqual(['caption'])
    expect(view.get('.pdf-source-preview__highlight').attributes('style')).toContain('top: 204px')
    for (const invalid of ['重复的图表说明文字', '本页没有关联正文', '如图所示', '']) {
      await view.setProps({ selectedChunk: block(invalid) })
      await flushPromises()
      expect(view.emitted('highlightState')?.at(-1)).toEqual(['none'])
      expect(view.find('.pdf-source-preview__highlight').exists()).toBe(false)
    }
  } finally {
    view.unmount()
  }
})

const archCaption = '系统采用多层架构设计，具体见下图。'
const approvalCaption = '完成文档审批后自动创建培训任务。'
function imageChunk(caption: string) {
  return { available: true, content: '模型生成的图表描述', positions: [
    { kind: 'docx', image: 1, generated: true, image_context: caption },
  ] }
}

function pageText(str: string) {
  return { items: [{ str, transform: [1, 0, 0, 1, 30, 141], width: 110, height: 12 }] }
}

it('从全部分块点击 Word 插图，仅跳转到唯一匹配的关联正文页并复用已读文字', async () => {
  const third = vi.fn(async () => pageText(archCaption))
  const ninth = vi.fn(async () => pageText(approvalCaption))
  pdf.pages.set(1, { ...pdf.page, getTextContent: third })
  pdf.pages.set(2, { ...pdf.page, getTextContent: ninth })
  const view = mount(PdfSourcePreview, { props: { url: '/preview.pdf', page: 2, readPageText: true } })
  try {
    await flushPromises()
    expect(third).not.toHaveBeenCalled()
    const arch = imageChunk(archCaption)
    await view.setProps({ selectedChunk: arch })
    await flushPromises()
    expect(view.emitted('locatedPage')).toEqual([[1, arch]])
    await view.setProps({ page: 1 })
    await flushPromises()
    expect(view.emitted('highlightState')?.at(-1)).toEqual(['caption'])
    const calls = ninth.mock.calls.length
    const approval = imageChunk(approvalCaption)
    await view.setProps({ selectedChunk: approval })
    await flushPromises()
    expect(view.emitted('locatedPage')?.at(-1)).toEqual([2, approval])
    expect(ninth).toHaveBeenCalledTimes(calls)
  } finally {
    view.unmount()
  }
})

it('图题重复、文字过短或只有生成说明时，Word 不猜测页码', async () => {
  pdf.pages.set(2, { ...pdf.page, getTextContent: vi.fn(async () => pageText(archCaption.repeat(2))) })
  const view = mount(PdfSourcePreview, { props: { url: '/preview.pdf', page: 1, readPageText: true } })
  try {
    for (const caption of [archCaption, '见附图', '']) {
      await view.setProps({ selectedChunk: imageChunk(caption) })
      await flushPromises()
      expect(view.emitted('locatedPage')).toBeUndefined()
    }
  } finally {
    view.unmount()
  }
})

it('重新选择或手动翻页后，延迟返回的 Word 匹配不能把阅读位置带回旧分块', async () => {
  let finish!: (value: ReturnType<typeof pageText>) => void
  pdf.pages.set(2, { ...pdf.page, getTextContent: vi.fn(() => new Promise<ReturnType<typeof pageText>>(resolve => {
    finish = resolve
  })) })
  const view = mount(PdfSourcePreview, { props: { url: '/preview.pdf', page: 1, readPageText: true } })
  try {
    await flushPromises()
    await view.setProps({ selectedChunk: imageChunk(archCaption) })
    await flushPromises()
    await view.setProps({ selectedChunk: imageChunk(approvalCaption) })
    await flushPromises()
    finish(pageText(archCaption))
    await flushPromises()
    expect(view.emitted('locatedPage')).toBeUndefined()
  } finally {
    view.unmount()
  }
})
