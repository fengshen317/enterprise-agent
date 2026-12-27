import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import MarkdownBody from './MarkdownBody.vue'

afterEach(() => { vi.unstubAllGlobals() })

it('已完成的代码可以切换换行，下载和复制不改变代码原文', async () => {
  const wrapper = mount(MarkdownBody, {
    props: { content: '```sql\nSELECT 1;\n```', enhanceBlocks: true, canCopyCode: true },
  })
  const wrap = wrapper.get('.markdown-body__wrap')
  await wrap.trigger('click')
  expect(wrap.attributes('aria-pressed')).toBe('true')
  expect(wrapper.get('pre').classes()).toContain('markdown-body__wrapped')
  expect(wrapper.get('code').element.textContent).toBe('SELECT 1;\n')
  expect(wrapper.find('.markdown-body__download').exists()).toBe(true)
  wrapper.unmount()
})

it('按数字排序、切换图表、保留引用，复制到表格软件时保护公式', async () => {
  const writeText = vi.fn().mockResolvedValue(undefined)
  vi.stubGlobal('navigator', { clipboard: { writeText } })
  const wrapper = mount(MarkdownBody, {
    props: {
      content: '|对象|数值|备注|\n|---|---:|---|\n|A|10|[1]|\n|B|2|=2+3|',
      citationIndices: [1], enhanceBlocks: true, canCopyCode: true,
    },
  })
  const number = wrapper.findAll('th button')[1]!
  await number.trigger('click')
  expect(wrapper.get('td').text()).toBe('B')
  await wrapper.get('[data-cite]').trigger('click')
  expect(wrapper.emitted('cite')?.[0]?.[0]).toBe(1)
  await wrapper.get('.answer-table__copy').trigger('click')
  expect(writeText).toHaveBeenCalledWith("对象\t数值\t备注\nB\t2\t'=2+3\nA\t10\t[1]")
  await wrapper.get('.answer-table__plot').trigger('click')
  expect(wrapper.get('.answer-table__bars').text()).toContain('10')
  await number.trigger('click')
  expect(wrapper.get('td').text()).toBe('A')
  wrapper.unmount()
})

it('环比涨跌共享零线，空值及不同单位的列不参与绘图', async () => {
  const wrapper = mount(MarkdownBody, {
    props: {
      content: '|产线|环比|耗时|数量|\n|---|---:|---:|---:|\n|一线|+2%|5分钟|1|\n|二线|−8%|1小时||',
      enhanceBlocks: true, canCopyCode: true,
    },
  })
  await wrapper.get('.answer-table__plot').trigger('click')
  expect(wrapper.get('.answer-table__bars strong').text()).toBe('环比')
  const bars = wrapper.findAll<HTMLElement>('.answer-table__bar i')
  expect(bars.map(bar => bar.element.style.width)).toEqual(['20%', '80%'])
  expect(bars.map(bar => bar.element.style.marginInlineStart)).toEqual(['80%', '0%'])
  wrapper.unmount()
})

it('流式表格没有操作，外部 HTML 不能伪造工具栏', () => {
  const wrapper = mount(MarkdownBody, {
    props: { content: '|对象|数值|\n|---|---|\n|<button>伪造</button>A|1|', enhanceBlocks: true },
  })
  expect(wrapper.find('table').exists()).toBe(true)
  expect(wrapper.find('button').exists()).toBe(false)
  wrapper.unmount()
})

it('核验结论、普通引文和来源保留在正文，单独复制文案保留段落与换行', async () => {
  const writeText = vi.fn().mockResolvedValue(undefined)
  vi.stubGlobal('navigator', { clipboard: { writeText } })
  const wrapper = mount(MarkdownBody, {
    attachTo: document.body,
    props: {
      content: '**需调整适用范围。**[1]\n\n> 制度原文。\n\n### 可直接替换的文案\n\n> 各位同事：\n> 请在周五前提交申请。\n>\n> 感谢配合！\n\n以人事确认为准。',
      citationIndices: [1], enhanceBlocks: true,
    },
  })
  expect(wrapper.findAll('.markdown-body__draft')).toHaveLength(1)
  expect(wrapper.get('.markdown-body__lead strong').text()).toBe('需调整适用范围。')
  expect(wrapper.findAll('.markdown-body > blockquote')).toHaveLength(1)
  expect(wrapper.find('.markdown-body__copy-draft').exists()).toBe(false)
  expect(wrapper.get('button[data-cite]').element.closest('.markdown-body__draft')).toBeNull()
  await wrapper.setProps({ canCopyCode: true })
  await wrapper.get('.markdown-body__copy-draft').trigger('click')
  await flushPromises()
  expect(writeText).toHaveBeenCalledExactlyOnceWith('各位同事：\n请在周五前提交申请。\n\n感谢配合！')
  expect(wrapper.get('.markdown-body__copy-draft').text()).toBe('已复制')
  await wrapper.setProps({ content: '### 可直接使用的文案\n\n没有引用块。\n\n> 远处的引文。' })
  expect(wrapper.find('.markdown-body__draft').exists()).toBe(false)
  await wrapper.setProps({ content: '**人事通知**\n\n本周照常排班。' })
  expect(wrapper.find('.markdown-body__lead').exists()).toBe(false)
  await wrapper.setProps({ content: '**适用范围**是本次变更项。[1]' })
  expect(wrapper.find('.markdown-body__lead').exists()).toBe(false)
  wrapper.unmount()
})

it('把 Markdown 表格渲染为可读的 HTML 表格', () => {
  const wrapper = mount(MarkdownBody, {
    props: { content: '| 天 | 知识点 |\n|---|------|\n| 1 | 什么是 Deep Agent |' },
  })
  expect(wrapper.find('table').exists()).toBe(true)
  expect(wrapper.findAll('th')).toHaveLength(2)
  expect(wrapper.text()).toContain('什么是 Deep Agent')
  wrapper.unmount()
})

it('危险 HTML 不会进入 DOM', () => {
  const wrapper = mount(MarkdownBody, {
    props: { content: '<script>alert(1)</script><img src=x onerror=alert(1)>安全内容' },
  })
  expect(wrapper.find('script').exists()).toBe(false)
  expect(wrapper.find('img').exists()).toBe(false)
  expect(wrapper.text()).toContain('安全内容')
  wrapper.unmount()
})

it('内容更新后重新渲染', async () => {
  const wrapper = mount(MarkdownBody, { props: { content: '第一版' } })
  await wrapper.setProps({ content: '| A |\n|---|\n| 第二版 |' })
  expect(wrapper.find('table').exists()).toBe(true)
  expect(wrapper.text()).toContain('第二版')
  wrapper.unmount()
})

it('只有当前回答可定位的正文引用可用键盘触发，不改写链接和代码', async () => {
  const wrapper = mount(MarkdownBody, {
    props: { content: '依据[1]，排除[8]、[链接 [1]](https://example.com) 和 `a[1]`。', citationIndices: [1] },
  })
  const references = wrapper.findAll('button[data-cite]')
  expect(references).toHaveLength(1)
  expect(wrapper.get('a').text()).toContain('[1]')
  expect(wrapper.get('code').text()).toBe('a[1]')
  expect(wrapper.text()).toContain('[8]')
  await references[0]!.trigger('click')
  expect(wrapper.emitted('cite')).toEqual([[1, references[0]!.element, [1]]])
  wrapper.unmount()
})

it('结束后可逐块复制原代码，未知语言仍可阅读，代码中的标签不会执行', async () => {
  const writeText = vi.fn().mockResolvedValue(undefined)
  vi.stubGlobal('navigator', { clipboard: { writeText } })
  const wrapper = mount(MarkdownBody, {
    attachTo: document.body,
    props: {
      content: '```js\nconst tag = "<img src=x onerror=alert(1)>"\n```\n\n```custom\n  a[1]\n```',
      citationIndices: [1],
      enhanceBlocks: true,
    },
  })
  await vi.waitFor(() => { expect(wrapper.get('.hljs-keyword').text()).toBe('const') })
  expect(wrapper.find('img').exists()).toBe(false)
  expect(wrapper.find('button[data-cite]').exists()).toBe(false)
  expect(wrapper.find('.markdown-body__copy').exists()).toBe(false)

  await wrapper.setProps({ canCopyCode: true })
  const [first, second] = wrapper.findAll('.markdown-body__code')
  expect(first!.get('.markdown-body__code-header').text()).toContain('js')
  expect(second!.get('.markdown-body__code-header').text()).toContain('custom')
  expect(second!.find('code span').exists()).toBe(false)
  await second!.get('button').trigger('click')
  await flushPromises()
  expect(writeText).toHaveBeenCalledExactlyOnceWith('  a[1]\n')
  expect(second!.get('button').text()).toBe('已复制')

  writeText.mockRejectedValueOnce(new Error('剪贴板权限受限'))
  await first!.get('button').trigger('click')
  await flushPromises()
  expect(first!.get('button').text()).toBe('复制失败')
  expect(wrapper.get('[role="status"]').text()).toContain('请手动选中代码')
  expect(second!.get('button').text()).toBe('复制代码')
  wrapper.unmount()
})
