import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../../api/knowledgeModel'
import KnowledgeModelSettingsView from './KnowledgeModelSettingsView.vue'

vi.mock('../../api/knowledgeModel')

const deployedProfile: api.NativeEmbeddingProfile = {
  id: 'deployment-profile',
  url: 'http://embedding:8000/v1', model: 'bge-small-zh-v1.5', revision: '2', dimensions: 512,
  source: 'deployment', has_key: true, available_to_members: true, reference_count: 1,
}
const savedProfile: api.NativeEmbeddingProfile = {
  id: 'saved-profile',
  url: 'https://embedding.example.com/v1', model: 'bge-m3', revision: '1', dimensions: 1024,
  source: 'saved', has_key: true, available_to_members: true, reference_count: 0,
}

function mockNativeDeployment(): void {
  vi.mocked(api.getEmbeddingStatus).mockResolvedValue({
    state: 'not_connected',
    model: null,
    environment_override: '',
    legacy_enabled: false,
    native_model: { name: deployedProfile.model, revision: deployedProfile.revision, dimensions: deployedProfile.dimensions },
  })
  vi.mocked(api.getNativeEmbeddingSettings).mockResolvedValue({ active: deployedProfile, profiles: [savedProfile] })
}

describe('知识库模型设置', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(api.getEmbeddingStatus).mockResolvedValue({
      state: 'needs_model', model: null, environment_override: '',
    })
    vi.mocked(api.getNativeEmbeddingSettings).mockResolvedValue({
      active: { ...deployedProfile, model: '', url: '', has_key: false }, profiles: [],
    })
    vi.mocked(api.getTextModelStatus).mockResolvedValue({ state: 'needs_model', model: null })
  })

  it('管理员可以验证并接入已有工作台文本模型', async () => {
    vi.mocked(api.syncTextModel).mockResolvedValue({
      state: 'ready', model: { name: 'mimo-v2.6-pro', provider: 'OpenAI-API-Compatible', instance: 'text' },
    })
    const view = mount(KnowledgeModelSettingsView, { global: { stubs: ['RouterLink'] } })
    await flushPromises()
    expect(view.text()).toContain('尚未启用解析辅助文本模型')
    await view.findAll('button').find(button => button.text() === '验证并使用工作台默认模型')!.trigger('click')
    await flushPromises()
    expect(api.syncTextModel).toHaveBeenCalled()
    expect(view.text()).toContain('mimo-v2.6-pro')
    expect(view.text()).toContain('可重新解析失败文档')
    view.unmount()
  })

  it('验证后显示默认模型并清空供应商密钥输入', async () => {
    vi.mocked(api.saveEmbedding).mockResolvedValue({
      state: 'ready',
      model: { name: 'BAAI/bge-m3', provider: 'SILICONFLOW', instance: 'fixture-instance' },
      environment_override: '',
    })
    const view = mount(KnowledgeModelSettingsView, { global: { stubs: ['RouterLink'] } })
    await flushPromises()
    await view.get('.knowledge-model__layout:not(.knowledge-model__native) input[type=password]').setValue('fixture-key')
    await view.get('.knowledge-model__layout:not(.knowledge-model__native) form').trigger('submit')
    await flushPromises()
    expect(api.saveEmbedding).toHaveBeenCalledWith({ preset: 'siliconflow_bge_m3', api_key: 'fixture-key' })
    expect(view.text()).toContain('已启用')
    expect((view.get('.knowledge-model__layout:not(.knowledge-model__native) input[type=password]').element as HTMLInputElement).value).toBe('')
  })

  it('部署固定模型时隐藏更换表单', async () => {
    vi.mocked(api.getEmbeddingStatus).mockResolvedValue({
      state: 'ready', model: null, environment_override: 'fixed-model',
    })
    const view = mount(KnowledgeModelSettingsView, { global: { stubs: ['RouterLink'] } })
    await flushPromises()
    expect(view.text()).toContain('fixed-model')
    expect(view.find('.knowledge-model__layout:not(.knowledge-model__native) form').exists()).toBe(false)
  })

  it('纯原生部署显示当前向量配置并停止查询旧模型', async () => {
    mockNativeDeployment()
    const view = mount(KnowledgeModelSettingsView, { global: { stubs: ['RouterLink'] } })
    await flushPromises()
    expect(view.text()).toContain('bge-small-zh-v1.5')
    expect(view.text()).toContain('512')
    expect(view.text()).toContain('部署配置')
    expect(view.get<HTMLInputElement>('#native-api-key').element.value).toBe('')
    expect(view.text()).not.toContain('RAGFlow')
    expect(api.getTextModelStatus).not.toHaveBeenCalled()
    view.unmount()
  })

  it('测试已加载的档案时沿用凭据，修改后使测试结果失效', async () => {
    mockNativeDeployment()
    vi.mocked(api.testNativeEmbeddingSettings).mockResolvedValue({
      ok: true, actual_dimensions: 1024, latency_ms: 36, message: '连接成功。',
    })
    const view = mount(KnowledgeModelSettingsView, { global: { stubs: ['RouterLink'] } })
    await flushPromises()

    await view.get('#native-profile').setValue('1')
    expect(view.get<HTMLInputElement>('#native-model-id').element.value).toBe(savedProfile.model)
    expect(view.get<HTMLInputElement>('#native-api-key').element.value).toBe('')
    await view.get('form button[type=button]').trigger('click')
    await flushPromises()
    expect(api.testNativeEmbeddingSettings).toHaveBeenCalledWith({
      url: savedProfile.url, model: savedProfile.model, revision: savedProfile.revision, dimensions: 1024,
    })
    expect(api.saveNativeEmbeddingSettings).not.toHaveBeenCalled()
    expect(view.get('form [role=status]').text()).toContain('实测 1024 维')
    expect(view.get('form [role=status]').text()).toContain('耗时 36 ms')

    await view.get('#native-revision').setValue('2')
    expect(view.get('form [role=status]').text()).toContain('当前配置尚未测试')
    expect(view.text()).not.toContain('留空沿用该档案的密钥')
    view.unmount()
  })

  it('旧档案的清除密钥选项随地址变化失效，测试显示实测维度错误', async () => {
    mockNativeDeployment()
    vi.mocked(api.testNativeEmbeddingSettings).mockResolvedValue({
      ok: false, actual_dimensions: 1024, latency_ms: 14, message: '实测维度与配置不一致。',
    })
    const view = mount(KnowledgeModelSettingsView, { global: { stubs: ['RouterLink'] } })
    await flushPromises()
    await view.get('#native-clear-key').setValue(true)
    expect(view.get<HTMLInputElement>('#native-api-key').element.disabled).toBe(true)
    await view.get('form button[type=button]').trigger('click')
    await flushPromises()
    expect(api.testNativeEmbeddingSettings).toHaveBeenLastCalledWith({
      url: deployedProfile.url, model: deployedProfile.model, revision: deployedProfile.revision, dimensions: 512,
      clear_key: true,
    })
    expect(view.get('form [role=alert]').text()).toContain('实测 1024 维')

    await view.get('#native-base-url').setValue('https://new.example.com/v1')
    expect(view.find('#native-clear-key').exists()).toBe(false)
    expect(view.get<HTMLInputElement>('#native-api-key').element.disabled).toBe(false)
    await view.get('form button[type=button]').trigger('click')
    await flushPromises()
    expect(api.testNativeEmbeddingSettings).toHaveBeenLastCalledWith({
      url: 'https://new.example.com/v1', model: deployedProfile.model, revision: deployedProfile.revision, dimensions: 512,
    })
    view.unmount()
  })

  it('保存新默认档案并清空刚输入的替换密钥', async () => {
    mockNativeDeployment()
    vi.mocked(api.saveNativeEmbeddingSettings).mockResolvedValue({ active: savedProfile, profiles: [savedProfile] })
    const view = mount(KnowledgeModelSettingsView, { global: { stubs: ['RouterLink'] } })
    await flushPromises()
    await view.get('#native-profile').setValue('1')
    await view.get('#native-api-key').setValue(' replacement-key ')
    await view.get('form').trigger('submit')
    await flushPromises()

    expect(api.saveNativeEmbeddingSettings).toHaveBeenCalledWith({
      url: savedProfile.url, model: savedProfile.model, revision: savedProfile.revision, dimensions: 1024,
      api_key: 'replacement-key',
    })
    expect(view.get('aside').text()).toContain('已保存')
    expect(view.get('aside').text()).toContain(savedProfile.model)
    expect(view.text()).toContain('模型已验证并保存为新知识库的默认模型')
    expect(view.get<HTMLInputElement>('#native-api-key').element.value).toBe('')
    view.unmount()
  })

  it('服务不可达时显示连接诊断，保存失败后保留默认档案', async () => {
    mockNativeDeployment()
    vi.mocked(api.testNativeEmbeddingSettings).mockResolvedValue({
      ok: false, actual_dimensions: null, latency_ms: 22, message: '无法连接嵌入服务。',
    })
    vi.mocked(api.saveNativeEmbeddingSettings).mockRejectedValue(new Error('无法连接嵌入服务。'))
    const view = mount(KnowledgeModelSettingsView, { global: { stubs: ['RouterLink'] } })
    await flushPromises()
    await view.get('#native-profile').setValue('1')
    await view.get('form button[type=button]').trigger('click')
    await flushPromises()
    expect(view.get('form [role=alert]').text()).toContain('无法连接嵌入服务。 耗时 22 ms')

    await view.get('form').trigger('submit')
    await flushPromises()
    expect(view.get('form [role=alert]').text()).toBe('无法连接嵌入服务。')
    expect(view.get('aside').text()).toContain(deployedProfile.model)
    expect(view.get<HTMLInputElement>('#native-model-id').element.value).toBe(savedProfile.model)
    view.unmount()
  })
})
