import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { expect, it, vi } from 'vitest'
import { useAuthStore } from '../stores/auth'
import { listProjects, searchConversations } from '../api/conversationLibrary'
import ConversationSidebar from './ConversationSidebar.vue'

vi.mock('../api/conversationLibrary', () => ({
  listProjects: vi.fn().mockResolvedValue([]),
  searchConversations: vi.fn().mockResolvedValue({ items: [] }),
}))

it('工作空间就绪后才查询侧栏，退出后路由与刷新事件不会再发请求', async () => {
  const pinia = createPinia()
  const auth = useAuthStore(pinia)
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/:pathMatch(.*)*', component: { template: '<div />' } }],
  })
  const view = mount(ConversationSidebar, { global: { plugins: [pinia, router] } })
  await router.push('/schedules')
  window.dispatchEvent(new Event('conversation-library-changed'))
  await flushPromises()
  expect(listProjects).not.toHaveBeenCalled()
  expect(searchConversations).not.toHaveBeenCalled()
  auth.session = {
    user: { id: 'u', username: 'demo', display_name: '演示' },
    workspaces: [{ id: 'w', slug: 'demo', name: '测试', role: 'member', status: 'active' }],
    csrf_token: '', expires_at: '',
  }
  await flushPromises()
  expect(listProjects).not.toHaveBeenCalled()
  auth.selectWorkspace('w')
  await flushPromises()
  expect(listProjects).toHaveBeenCalledTimes(1)
  expect(searchConversations).toHaveBeenCalledTimes(2)
  auth.clear()
  await router.push('/login')
  window.dispatchEvent(new Event('conversation-library-changed'))
  await flushPromises()
  expect(listProjects).toHaveBeenCalledTimes(1)
  expect(searchConversations).toHaveBeenCalledTimes(2)
  view.unmount()
})
