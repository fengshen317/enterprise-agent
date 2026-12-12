import { createPinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { expect, it } from 'vitest'
import { useAuthStore } from '../stores/auth'
import type { Session } from '../api/auth'
import PersonalModelsView from './PersonalModelsView.vue'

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

it('系统管理员在同一页面切换向量和视觉模型配置', async () => {
  const { view, router } = await mountModelCenter(true, 'embedding')
  expect(view.find('section[aria-label="向量模型"]').isVisible()).toBe(true)
  expect(view.find('section[aria-label="视觉解析模型"]').exists()).toBe(false)
  await view.findAll('.model-center__nav button').find(button => button.text().includes('视觉解析模型'))!.trigger('click')
  await flushPromises()
  expect(router.currentRoute.value.query.section).toBe('visual')
  expect(view.find('section[aria-label="视觉解析模型"]').exists()).toBe(true)
  expect(view.find('.model-center__section-heading h2').text()).toBe('视觉解析模型')
  view.unmount()
})

it('普通成员只显示本人模型，不挂载管理员配置', async () => {
  const { view } = await mountModelCenter(false, 'visual')
  expect(view.findAll('.model-center__nav button').filter(button => button.isVisible())).toHaveLength(1)
  expect(view.find('section[aria-label="我的模型"]').isVisible()).toBe(true)
  expect(view.find('section[aria-label="视觉解析模型"]').exists()).toBe(false)
  view.unmount()
})
