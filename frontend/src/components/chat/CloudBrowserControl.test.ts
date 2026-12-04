import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import type { CloudBrowserInput } from '../../api/browser'
import CloudBrowserControl from './CloudBrowserControl.vue'

it('画面接管后按顺序发送坐标、直接输入、切换字段和粘贴内容', async () => {
  let finishClick: (accepted: boolean) => void = () => { throw new Error('首个点击尚未发送') }
  const sendInput = vi.fn<(input: CloudBrowserInput) => Promise<boolean>>()
    .mockImplementationOnce(() => new Promise(resolve => { finishClick = resolve }))
    .mockResolvedValue(true)
  const wrapper = mount(CloudBrowserControl, {
    attachTo: document.body, props: { frame: 'blob:frame', previewError: '', disabled: false, sendInput },
  })
  const image = wrapper.get('img')
  vi.spyOn(image.element, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 100, 80))
  const capture = wrapper.get('textarea')
  expect(wrapper.findAll('button')).toHaveLength(1)
  expect(wrapper.find('input').exists()).toBe(false)

  image.element.dispatchEvent(new MouseEvent('click', { bubbles: true, detail: 1, clientX: 20, clientY: 40 }))
  expect(document.activeElement).toBe(capture.element)
  await capture.setValue('a')
  await capture.setValue('b')
  await capture.trigger('keydown', { key: 'Tab' })
  await capture.trigger('keydown', { key: 'a', ctrlKey: true })
  capture.element.value = '测试粘贴'
  capture.element.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertFromPaste' }))
  expect(capture.element.value).toBe('')
  const mobileBackspace = new InputEvent('beforeinput', { inputType: 'deleteContentBackward', cancelable: true })
  capture.element.dispatchEvent(mobileBackspace)
  expect(mobileBackspace.defaultPrevented).toBe(true)
  await capture.trigger('keydown', { key: 'Tab', shiftKey: true })
  await capture.trigger('keydown', { key: 'Enter' })
  expect(sendInput).toHaveBeenCalledTimes(1)
  expect(wrapper.emitted('inputActive')).toEqual([[true]])

  finishClick(true)
  await flushPromises()
  expect(sendInput.mock.calls).toEqual([
    [{ kind: 'click', x: 0.2, y: 0.5 }],
    [{ kind: 'text', text: 'ab' }],
    [{ kind: 'key', key: 'Tab' }],
    [{ kind: 'key', key: 'ControlOrMeta+A' }],
    [{ kind: 'text', text: '测试粘贴' }],
    [{ kind: 'key', key: 'Backspace' }],
    [{ kind: 'key', key: 'Shift+Tab' }],
    [{ kind: 'key', key: 'Enter' }],
  ])
  expect(wrapper.emitted('inputActive')).toEqual([[true], [false]])
  await capture.trigger('keydown', { key: 'Escape' })
  expect(document.activeElement).toBe(wrapper.get('button[aria-label="云端浏览器的实时画面"]').element)
  wrapper.unmount()
})

it('云端坐标操作失败时清除尚未发送的输入', async () => {
  let finishClick: (accepted: boolean) => void = () => { throw new Error('首个点击尚未发送') }
  const sendInput = vi.fn<(input: CloudBrowserInput) => Promise<boolean>>()
    .mockImplementationOnce(() => new Promise(resolve => { finishClick = resolve }))
  const wrapper = mount(CloudBrowserControl, {
    props: { frame: 'blob:frame', previewError: '', disabled: false, sendInput },
  })
  const image = wrapper.get('img')
  vi.spyOn(image.element, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 100, 80))
  image.element.dispatchEvent(new MouseEvent('click', { bubbles: true, detail: 1, clientX: 10, clientY: 20 }))
  await wrapper.get('textarea').setValue('待输入文字')
  finishClick(false)
  await flushPromises()
  expect(sendInput).toHaveBeenCalledTimes(1)
  expect(wrapper.get('[role="status"]').text()).toContain('远程输入未确认')
  wrapper.unmount()
})

it('输入法选字时只发送最终提交的文字', async () => {
  const sendInput = vi.fn<(input: CloudBrowserInput) => Promise<boolean>>().mockResolvedValue(true)
  const wrapper = mount(CloudBrowserControl, {
    props: { frame: 'blob:frame', previewError: '', disabled: false, sendInput },
  })
  const capture = wrapper.get('textarea')
  capture.element.value = 'yan'
  capture.element.dispatchEvent(new InputEvent('input', { bubbles: true, isComposing: true }))
  expect(sendInput).not.toHaveBeenCalled()
  capture.element.value = '验证'
  capture.element.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true, data: '验证' }))
  capture.element.dispatchEvent(new InputEvent('input', { bubbles: true, data: '验证' }))
  await vi.waitFor(() => expect(sendInput).toHaveBeenCalledExactlyOnceWith({ kind: 'text', text: '验证' }))
  wrapper.unmount()
})

it('合并连续文字输入并在回执后提示正在刷新画面', async () => {
  const sendInput = vi.fn<(input: CloudBrowserInput) => Promise<boolean>>().mockResolvedValue(true)
  const wrapper = mount(CloudBrowserControl, {
    props: { frame: 'blob:frame', previewError: '', disabled: false, sendInput },
  })
  await wrapper.get('textarea').setValue('ab')
  await wrapper.get('textarea').setValue('cd')
  expect(sendInput).not.toHaveBeenCalled()
  expect(wrapper.get('[role="status"]').text()).toContain('正在发送')
  await vi.waitFor(() => expect(sendInput).toHaveBeenCalledExactlyOnceWith({ kind: 'text', text: 'abcd' }))
  expect(wrapper.get('[role="status"]').text()).toContain('已送达')
  await wrapper.setProps({ frame: 'blob:updated' })
  expect(wrapper.find('[role="status"]').exists()).toBe(false)
  wrapper.unmount()
})
