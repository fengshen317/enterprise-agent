import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../../api/knowledgeModel'
import KnowledgeModelSettingsView from './KnowledgeModelSettingsView.vue'

vi.mock('../../api/knowledgeModel')

describe('知识库模型设置', () => {
  beforeEach(() => {
    vi.mocked(api.getEmbeddingStatus).mockResolvedValue({
      state: 'needs_model', model: null, environment_override: '',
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
    await view.get('input[type=password]').setValue('fixture-key')
    await view.get('form').trigger('submit')
    await flushPromises()
    expect(api.saveEmbedding).toHaveBeenCalledWith({ preset: 'siliconflow_bge_m3', api_key: 'fixture-key' })
    expect(view.text()).toContain('已启用')
    expect((view.get('input[type=password]').element as HTMLInputElement).value).toBe('')
  })

  it('部署固定模型时隐藏更换表单', async () => {
    vi.mocked(api.getEmbeddingStatus).mockResolvedValue({
      state: 'ready', model: null, environment_override: 'fixed-model',
    })
    const view = mount(KnowledgeModelSettingsView, { global: { stubs: ['RouterLink'] } })
    await flushPromises()
    expect(view.text()).toContain('fixed-model')
    expect(view.find('form').exists()).toBe(false)
  })

  it('纯原生部署显示当前向量配置并停止查询旧模型', async () => {
    vi.mocked(api.getTextModelStatus).mockClear()
    vi.mocked(api.getEmbeddingStatus).mockResolvedValue({
      state: 'not_connected',
      model: null,
      environment_override: '',
      legacy_enabled: false,
      native_model: { name: 'bge-small-zh-v1.5', revision: '2', dimensions: 512 },
    })
    const view = mount(KnowledgeModelSettingsView, { global: { stubs: ['RouterLink'] } })
    await flushPromises()
    expect(view.text()).toContain('bge-small-zh-v1.5')
    expect(view.text()).toContain('512')
    expect(view.text()).not.toContain('RAGFlow')
    expect(api.getTextModelStatus).not.toHaveBeenCalled()
    view.unmount()
  })
})
