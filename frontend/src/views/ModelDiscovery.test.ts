import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import ModelDiscovery from './ModelDiscovery.vue'
import { checkProvider, measureVector, readModels, rotateProviderKey, saveMedia } from '../api/modelDiscovery'

vi.mock('../api/modelDiscovery', async importOriginal => ({
  ...await importOriginal<typeof import('../api/modelDiscovery')>(),
  checkProvider: vi.fn(), keyPreview: vi.fn().mockResolvedValue('abcd••••••••1234'),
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
  for (const [name, size] of [['first', '512'], ['second', '768']]) {
    await view.get(`[aria-label="${name}"]`).setValue(true)
    await flushPromises()
    expect(view.get<HTMLInputElement>('input[readonly]').element.value).toBe(size)
    expect(view.text()).toContain('最大输入 4096')
    await view.get(`[aria-label="${name}"]`).setValue(false)
  }
  expect(measureVector).toHaveBeenCalledTimes(2)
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
    await view.get(`[aria-label="${kind}"]`).setValue(true)
    const actions = view.findAll('.discovery__results button')
    await actions.find(button => button.text() === '选作企业默认')!.trigger('click')
    expect(view.emitted('assign')?.at(-1)?.[1]).toBe(kind)
    await actions.find(button => button.text() === '添加模型')!.trigger('click')
    await flushPromises()
    expect(saveMedia).toHaveBeenLastCalledWith(url, '', kind, kind, source)
    await view.get(`[aria-label="${kind}"]`).setValue(false)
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

it('跨筛选只保存勾选的模型，部分失败只保留失败项', async () => {
  const source = 'enterprise:test'
  vi.mocked(saveMedia).mockClear().mockRejectedValueOnce(new Error('失败'))
  vi.mocked(readModels).mockResolvedValue(['视觉', '未知', '视频'].map(kind => ({
    id: kind, kind, inferred: false, dimensions: null, max_input: null, max_output: null, context: null,
  })))
  const view = mount(ModelDiscovery, { props: { sources: [{ id: source, name: '服务' }] } })
  view.vm.connect('https://gateway.test/v1')
  await flushPromises()
  expect(view.text()).toContain('abcd••••••••1234')
  expect(view.text()).toContain('已选 0 个')
  await view.get('[aria-label="视觉"]').setValue(true)
  await view.get('[aria-label="搜索模型"]').setValue('未知')
  await view.get('[aria-label="未知"]').setValue(true)
  await view.get('[aria-label="未知 用途"]').setValue('OCR')
  expect(saveMedia).not.toHaveBeenCalled()
  await view.findAll('button').find(b => b.text().includes('添加所选模型'))!.trigger('click')
  await flushPromises()
  expect(vi.mocked(saveMedia).mock.calls.map(c => c.slice(2))).toEqual([['视觉','视觉',source],['未知','OCR',source]])
  expect(view.text()).toContain('已选 1 个')
  expect(view.get<HTMLInputElement>('[aria-label="视觉"]').element.checked).toBe(true)
  expect(view.text()).toContain('1 个未确认保存')
  view.unmount()
})

it('手动检测沿用已保存的密钥，失败时保留当前模型勾选', async () => {
  const url = 'https://example.test/v1'
  vi.mocked(readModels).mockResolvedValue([{ id: 'text-one', kind: '语言', inferred: false,
    context: null, max_input: null, max_output: null, dimensions: null }])
  vi.mocked(checkProvider).mockResolvedValue({ code: 'MODEL_CATALOG_AUTH_DENIED', checked_at: '2026-12-15T00:00:00Z',
    message: '认证失败（401）', count: 0 })
  const view = mount(ModelDiscovery, { props: { sources: [{ id: 'provider-key:test', name: '测试' }] } })
  view.vm.connect(url)
  await flushPromises()
  await view.get('[aria-label="text-one"]').setValue(true)
  await view.get('[aria-label="检测连接"]').trigger('click')
  await flushPromises()
  expect(checkProvider).toHaveBeenCalledWith(url, 'provider-key:test')
  expect(view.text()).toContain('认证失败（401）')
  expect(view.text()).toContain('已选 1 个')
  view.unmount()
})
