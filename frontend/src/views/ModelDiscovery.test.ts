import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import ModelDiscovery from './ModelDiscovery.vue'
import { measureVector, readModels } from '../api/modelDiscovery'

vi.mock('../api/modelDiscovery', async importOriginal => ({
  ...await importOriginal<typeof import('../api/modelDiscovery')>(),
  mediaModels: vi.fn().mockResolvedValue([]), readModels: vi.fn(), measureVector: vi.fn(),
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
