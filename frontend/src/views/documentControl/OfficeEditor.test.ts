import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import OfficeEditor from './OfficeEditor.vue'

const editorOrigin = 'https://office.example.test'
const officeScript = editorOrigin + '/web-apps/apps/api/documents/api.js'
const editConfiguration = {
  editor_url: editorOrigin,
  config: { editorConfig: { mode: 'edit' }, document: { permissions: { edit: true } } },
}
const sdkAllow = 'autoplay; fullscreen; clipboard-write *;'
let script: HTMLScriptElement | undefined

function officeSdk(src: string): { attributeOnInsertion: string | null; host: HTMLElement | undefined } {
  const observed: { attributeOnInsertion: string | null; host: HTMLElement | undefined } = {
    attributeOnInsertion: null, host: undefined,
  }
  class MockEditor {
    private readonly frame = document.createElement('iframe')
    private readonly placeholder: HTMLElement

    constructor(target: string) {
      this.placeholder = document.getElementById(target)!
      const host = this.placeholder.parentElement!
      this.frame.src = src
      this.frame.setAttribute('allow', sdkAllow)
      observed.host = host
      host.replaceChild(this.frame, this.placeholder)
    }

    destroyEditor(): void {
      this.frame.parentNode?.replaceChild(this.placeholder, this.frame)
    }
  }

  // 记录浏览器节点替换时读取的属性，检测挂载后才补写的回归。
  const replace = Node.prototype.replaceChild
  vi.spyOn(Node.prototype, 'replaceChild').mockImplementation(function (
    this: Node, node: Node, child: Node,
  ) {
    if (node instanceof HTMLIFrameElement) observed.attributeOnInsertion = node.getAttribute('allow')
    return replace.call(this, node, child)
  })
  vi.stubGlobal('DocsAPI', { DocEditor: MockEditor })
  script = document.createElement('script')
  script.src = officeScript
  script.dataset.loaded = 'true'
  document.head.append(script)
  return observed
}

afterEach(() => {
  script?.remove()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

it('在受信任且可编辑的 iframe 导航前委托两项剪贴板权限，并保留 SDK 的其他权限', async () => {
  const seen = officeSdk(editorOrigin + '/web-apps/apps/documenteditor/main/index.html')
  const view = mount(OfficeEditor, { attachTo: document.body, props: { configuration: editConfiguration } })
  try {
    await flushPromises()
    const expected = `autoplay; fullscreen; clipboard-read ${editorOrigin}; clipboard-write ${editorOrigin}`
    expect(view.get('iframe').attributes('allow')).toBe(expected)
    expect(seen.attributeOnInsertion).toBe(expected)
    expect(Object.hasOwn(seen.host!, 'replaceChild')).toBe(false)
  } finally {
    view.unmount()
  }
})

it.each([
  { src: 'https://different.example.test/editor', comparison: undefined },
  { src: editorOrigin + '/web-apps/apps/documenteditor/main/index.html', comparison: { c: 'compare' } },
])('不为其他来源或只读比较扩大 iframe 的剪贴板权限', async ({ src, comparison }) => {
  const seen = officeSdk(src)
  const view = mount(OfficeEditor, { attachTo: document.body, props: { configuration: editConfiguration, comparison } })
  try {
    await flushPromises()
    expect(view.get('iframe').attributes('allow')).toBe(sdkAllow)
    expect(seen.attributeOnInsertion).toBe(sdkAllow)
    expect(Object.hasOwn(seen.host!, 'replaceChild')).toBe(false)
  } finally {
    view.unmount()
  }
})
