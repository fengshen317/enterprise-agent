import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import ModelDiscovery from './ModelDiscovery.vue'
import { measureVector, readModels, rotateProviderKey, saveMedia } from '../api/modelDiscovery'

vi.mock('../api/modelDiscovery', async importOriginal => ({
  ...await importOriginal<typeof import('../api/modelDiscovery')>(),
  rotateProviderKey: vi.fn(), saveMedia: vi.fn(), mediaModels: vi.fn().mockResolvedValue([]), readModels: vi.fn(), measureVector: vi.fn(),
}))

it('按选择实测未知维度，换地址后清空密钥和旧目录', async () => {
  vi.mocked(readModels).mockResolvedValue(['first', 'second'].map(id => ({
    id, kind: '向量', inferred: false, dimensions: null, max_input: 4096, max_output: null, context: null,
  })))
  vi.mocked(measureVector).mockImplementation(async (_url, _key, model) => ({
    actual_dimensions: model === 'first' ? 512 : 768, ok: true, latency_ms: 1, message: '',
  }))
  const view = mount(ModelDiscovery)
  const address = view.get('input[type=url]')
  await address.setValue('https://example.test/v1/')
  await view.get('input[type=password]').setValue('temporary')
  await view.get('form').trigger('submit')
  await flushPromises()
  expect(readModels).toHaveBeenCalledWith('https://example.test/v1', 'temporary')
  expect(measureVector).not.toHaveBeenCalled()
  const models = view.get('[aria-label="选择模型"]')
  for (const [name, size] of [['first', '512'], ['second', '768']]) {
    await models.setValue(name)
    await flushPromises()
    expect(view.get<HTMLInputElement>('input[readonly]').element.value).toBe(size)
  }
  expect(measureVector).toHaveBeenCalledTimes(2)
  expect(view.text()).toContain('最大输入 4096')
  await address.setValue('https://new.test/v1')
  expect(view.get<HTMLInputElement>('input[type=password]').element.value).toBe('')
  expect(view.find('[aria-label="选择模型"]').exists()).toBe(false)
  view.unmount()
})

it('向量档案复用同址密钥，连续添加视觉和 OCR，换地址后清除引用', async () => {
  const url = 'https://gateway.test/v1'
  const source = 'embedding:example'
  vi.mocked(readModels).mockResolvedValue(['视觉', 'OCR'].map(kind => ({
    id: kind, kind, inferred: true, dimensions: null, max_input: null, max_output: null, context: null,
  })))
  const view = mount(ModelDiscovery, { props: { sources: [{ id: source, name: '向量档案' }] } })
  view.vm.connect(url)
  await flushPromises()
  expect(readModels).toHaveBeenLastCalledWith(url, '', false, source)
  expect(view.find('input[type=password]').exists()).toBe(false)
  for (const kind of ['视觉', 'OCR']) {
    await view.get('[aria-label="选择模型"]').setValue(kind)
    const actions = view.findAll('.discovery__results button')
    await actions.find(button => button.text() === '选作企业默认')!.trigger('click')
    expect(view.emitted('assign')?.at(-1)?.[1]).toBe(kind)
    await actions.find(button => button.text() === '添加模型')!.trigger('click')
    await flushPromises()
    expect(saveMedia).toHaveBeenLastCalledWith(url, '', kind, kind, source)
  }
  await view.get('input[type=url]').setValue('https://new.test/v1')
  await view.get('form').trigger('submit')
  await flushPromises()
  expect(readModels).toHaveBeenLastCalledWith('https://new.test/v1', '')
  view.unmount()
})

it('更换企业密钥需要明确确认，完成后清除输入与旧目录', async () => {
  const url = 'https://gateway.test/v1'
  vi.mocked(rotateProviderKey).mockResolvedValue(3)
  vi.mocked(readModels).mockResolvedValue([])
  const view = mount(ModelDiscovery, { props: { sources: [{ id:'provider-key:test', name:'示例服务' }] } })
  view.vm.connect(url)
  await flushPromises()
  await view.get('.discovery__key button').trigger('click')
  await view.get('input[type=password]').setValue('updated-test-secret')
  expect(rotateProviderKey).not.toHaveBeenCalled()
  await view.get('form').trigger('submit')
  await flushPromises()
  expect(rotateProviderKey).toHaveBeenCalledWith(url, 'updated-test-secret')
  expect(view.find('input[type=password]').exists()).toBe(false)
  expect(view.text()).toContain('已同步更新 3 份企业档案')
  expect(view.html()).not.toContain('updated-test-secret')
  view.unmount()
})
