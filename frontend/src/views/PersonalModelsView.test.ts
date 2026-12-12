import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import * as api from '../api/personalModels'
import { readModels } from '../api/modelDiscovery'
vi.mock('../api/modelDiscovery', () => ({ readModels: vi.fn(), modelLimits: vi.fn() }))
import ModelProfilesPanel from './ModelProfilesPanel.vue'

vi.mock('../api/personalModels', () => ({
  listPersonalModels: vi.fn(), personalProviders: vi.fn(), discoverPersonalModels: vi.fn(),
  addPersonalModel: vi.fn(), editPersonalModel: vi.fn(), testEditedPersonalModel: vi.fn(), activatePersonalModel: vi.fn(), followSharedModel: vi.fn(), testPersonalModel: vi.fn(),
}))

it('成员用个人凭据发现模型，保存为本人默认并恢复公共模型', async () => {
  const shared = { name: 'shared', provider: 'deepseek' as const, model_id: 'shared-model', base_url: '', vision_model_id: '' }
  const profile = { id: 'personal-id', name: '小米 MiMo · personal-model', provider: 'openai_compatible' as const,
    model_id: 'personal-model', base_url: 'https://api.xiaomimimo.com/v1', vision_model_id: '', active: true, has_api_key: true }
  vi.mocked(api.listPersonalModels).mockResolvedValue({ profiles: [], shared_default: shared })
  vi.mocked(api.personalProviders).mockResolvedValue([{ id: 'mimo', label: '小米 MiMo', base_url: profile.base_url,
    docs_url: 'https://mimo.mi.com/', supports_discovery: true }])
  vi.mocked(readModels).mockResolvedValue([{ id: profile.model_id, kind: '语言', inferred: false,
    context: null, max_input: null, max_output: null, dimensions: null }])
  vi.mocked(api.addPersonalModel).mockResolvedValue({ profiles: [profile], shared_default: shared })
  vi.mocked(api.followSharedModel).mockResolvedValue({ profiles: [{ ...profile, active: false }], shared_default: shared })
  const view = mount(ModelProfilesPanel, { props: { personal: true, disabled: false, revision: 0 }, attachTo: document.body })
  const button = (label: string) => {
    const result = view.findAll('button').find(item => item.text() === label)
    if (!result) throw new Error('没有按钮 ' + label)
    return result
  }
  try {
    await flushPromises()
    await button('添加我的模型').trigger('click')
    await flushPromises()
    expect(view.find('option[value="custom"]').exists()).toBe(false)
    await view.get('#model-supplier').setValue('mimo')
    await view.get('#model-api-key').setValue('personal-secret')
    await button('获取模型').trigger('click')
    await flushPromises()
    expect(readModels).toHaveBeenCalledWith(profile.base_url, 'personal-secret', true)
    await view.get('form').trigger('submit')
    await flushPromises()
    expect(api.addPersonalModel).toHaveBeenCalledWith({
      name: profile.name, provider: profile.provider, model_id: profile.model_id,
      base_url: profile.base_url, vision_model_id: '', api_key: 'personal-secret',
    }, true)
    expect(view.get('.model-profiles__default').text()).toContain('personal-model')
    expect(view.find('#model-api-key').exists()).toBe(false)
    vi.mocked(api.testEditedPersonalModel).mockResolvedValue([{ check: 'text', ok: true, message: '连接成功' }])
    vi.mocked(api.editPersonalModel).mockResolvedValue({ profiles: [{ ...profile, name: '工作模型' }], shared_default: shared })
    await button('编辑').trigger('click')
    await flushPromises()
    expect(view.get<HTMLInputElement>('#model-api-key').element.value).toBe('')
    expect(view.get('#model-api-key').attributes('required')).toBeUndefined()
    await view.get('details input').setValue('工作模型')
    await button('测试连接').trigger('click')
    await flushPromises()
    await view.get('form').trigger('submit')
    await flushPromises()
    expect(api.testEditedPersonalModel).toHaveBeenCalledWith(profile.id, expect.objectContaining({ api_key: undefined }))
    expect(api.editPersonalModel).toHaveBeenCalledWith(profile.id, expect.objectContaining({ name: '工作模型', api_key: undefined }), true)
    expect(view.get('.model-profiles__default').text()).toContain('工作模型')
    await button('跟随企业默认').trigger('click')
    await flushPromises()
    expect(api.followSharedModel).toHaveBeenCalledOnce()
    expect(view.get('.model-profiles__default').text()).toContain('shared-model')
  } finally { view.unmount() }
})
