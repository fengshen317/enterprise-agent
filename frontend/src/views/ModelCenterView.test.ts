import { createPinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { expect, it, vi } from 'vitest'
import { useAuthStore } from '../stores/auth'
import type { Session } from '../api/auth'
import PersonalModelsView from './PersonalModelsView.vue'
import { activateModelProfile } from '../api/config'

vi.mock('../api/config', () => ({
  listModelProviders: async () => [{ label: '示例服务', base_url: 'https://models.test' }],
  listModelProfiles: async () => [
    { id: 'new', base_url: 'https://models.test', model_id: 'new-chat', name: '模型一' },
  ],
  activateModelProfile: vi.fn().mockResolvedValue([]),
}))

vi.mock('../api/personalModels', () => ({
  personalProviders: async () => [],
  followSharedModel: vi.fn(),
  listPersonalModels: async () => ({ profiles: [{ id: 'mine', name: '个人', model_id: 'mine-chat', base_url: 'https://models.test' }], shared_default: { model_id: 'chat-example' } }),
}))
vi.mock('../api/knowledgeModel', () => ({
  getNativeEmbeddingSettings: async () => ({ active: { model: 'bge', dimensions: 512, url: 'https://gateway.test/v1', source: 'saved', id: 'saved', has_key: true } }),
  getKnowledgeVisualSettings: async () => ({ profile: null }),
}))
vi.mock('../api/modelDiscovery', () => ({ readModels: vi.fn().mockResolvedValue([{ id: 'text-ocr', kind: 'OCR' }]),
  getCapabilities: async () => ({ defaults: { vision: "v" }, options: [{ id: "v", name: "test-vl", roles: ["vision","multimodal"] }] }) }))

it('概览展示默认模型、维度和缺失配置，可直达视觉设置并保留接入草稿', async () => {
  const { view, router } = await mountModelCenter(true, 'discover')
  await flushPromises()
  const summary = view.get('.model-defaults')
  expect(view.find('.model-center__nav').exists()).toBe(false)
  expect(summary.text()).not.toContain('浅色模式')
  expect(summary.text()).not.toContain('个人问答')
  expect(summary.find('[data-picker="personal"]').exists()).toBe(false)
  expect(summary.text()).not.toContain('我的模型')
  expect(summary.text()).toContain('chat-example')
  expect(summary.text()).toContain('512 维')
  expect(summary.get('[data-picker=vision]').text()).toContain('test-vl')
  expect(summary.get('[data-picker=multimodal]').text()).toContain('未配置')
  expect(summary.text()).toContain('未配置')
  await view.get('[data-provider]').trigger('click')
  expect(view.get('[data-linked]').text()).toContain('new-chat')
  expect(view.get('[data-linked]').text()).toContain('mine-chat')
  expect(view.get('[data-linked]').findAll('button').map(b => b.text())).toEqual(['选作默认', '编辑'])
  expect(view.get<HTMLInputElement>('input[type=url]').element.value).toBe('https://models.test')
  await view.get('input[type=url]').setValue('https://example.test')
  await view.get('[data-linked] button').trigger('click')
  expect(view.get('[data-picker="enterprise"]').text()).toContain('new-chat')
  expect(activateModelProfile).not.toHaveBeenCalled()
  await summary.get('[data-picker="visual"]').trigger('click')
  await flushPromises()
  expect(router.currentRoute.value.query.section).toBe('discover')
  expect(view.find('.model-center__nav').exists()).toBe(false)
  expect(view.get<HTMLInputElement>('input[type=url]').element.value).toBe('https://example.test')
  view.unmount()
})

it('按用途搜索模型，确认保存后才激活', async () => {
  const { view } = await mountModelCenter(true, 'discover')
  await flushPromises()
  await view.get('[data-picker="enterprise"]').trigger('click')
  await view.get('[aria-label="搜索候选模型"]').setValue('new-chat')
  await view.get('[data-choice]').trigger('click')
  expect(activateModelProfile).not.toHaveBeenCalled()
  await view.get('[data-apply]').trigger('click')
  await flushPromises()
  expect(activateModelProfile).toHaveBeenCalledWith('new')
  view.unmount()
})

async function mountModelCenter(systemAdmin: boolean, section: string) {
  const pinia = createPinia()
  const auth = useAuthStore(pinia)
  auth.session = { system_admin: systemAdmin } as Session
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/account/models', component: PersonalModelsView }],
  })
  await router.push(`/account/models?section=${section}`)
  await router.isReady()
  const view = mount(PersonalModelsView, {
    global: {
      plugins: [pinia, router],
      stubs: {
        ModelProfilesPanel: { template: '<div>个人模型表单</div>' },
        SystemModelSettings: { template: '<div>企业模型表单</div>' },
        KnowledgeModelSettingsView: { template: '<div>知识库模型表单</div>' },
      },
    },
  })
  return { view, router }
}

it.each(['embedding','visual','enterprise','personal'])('旧入口 %s 留在同一个选择工作区', async section => {
  const { view } = await mountModelCenter(true, section)
  await flushPromises()
  expect(view.find('.model-center__nav').exists()).toBe(false)
  expect(view.get('[data-picker="' + section + '"]').attributes('aria-expanded')).toBe('true')
  expect(view.findAll('[data-picker]')).toHaveLength(section === 'personal' ? 1 : 10)
  view.unmount()
})

it('普通成员仅挂载个人用途和个人接入', async () => {
  const { view } = await mountModelCenter(false, 'visual')
  await flushPromises()
  expect(view.findAll('[data-picker]')).toHaveLength(1)
  expect(view.text()).toContain('语言模型')
  expect(view.text()).toContain('mine-chat')
  expect(view.find('[data-picker=enterprise]').exists()).toBe(false)
  expect(view.find('.discovery').exists()).toBe(false)
  view.unmount()
})

it('文档识别可直接从已接入的向量服务发现模型', async () => {
  const { view } = await mountModelCenter(true, 'discover')
  await flushPromises()
  await view.get('[data-picker=ocr]').trigger('click')
  await flushPromises()
  expect(view.get('.popover').text()).toContain('text-ocr')
  await view.get('[data-choice]').trigger('click')
  expect(view.get('[data-picker=ocr]').text()).toContain('text-ocr')
  await view.get('[aria-label="撤销文档识别"]').trigger('click')
  expect(view.get('[data-picker=ocr]').text()).toContain('未配置')
  await view.findAll('[data-provider]').find(b => b.text().includes('gateway.test'))!.trigger('click')
  await flushPromises()
  expect(view.get('.discovery__connection').text()).toContain('复用 · 向量模型 · bge')
  expect(view.get('[aria-label="选择模型"]').text()).toContain('text-ocr')
  view.unmount()
})
