import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, expect, it, vi } from 'vitest'
import ConversationLibraryView from './ConversationLibraryView.vue'
import { getMemories } from '../api/chatMemory'
import { listProjects, searchConversations, updateConversation, saveProject } from '../api/conversationLibrary'

vi.mock('../stores/auth', () => ({ useAuthStore: () => ({ session: { user: { id: 'u1' } }, selectedWorkspaceId: 'w1' }) }))
vi.mock('../api/conversationLibrary', () => ({
  listProjects: vi.fn(), searchConversations: vi.fn(), updateConversation: vi.fn(), saveProject: vi.fn(),
}))
vi.mock('../api/chatMemory', () => ({ getMemories: vi.fn() }))
beforeEach(() => {
  vi.clearAllMocks()
  setActivePinia(createPinia())
  vi.mocked(listProjects).mockResolvedValue([{ id: 'p1', name: '文档项目', description: '项目说明' }])
  vi.mocked(searchConversations).mockResolvedValue({
    items: [{ id: 'c1', title: '检索验收', status: 'active', project_id: null, pinned: false, updated_at: '2026-12-22T08:00:00Z' }],
    total: 1,
  })
})
async function render(path = '/conversations') {
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/conversations', component: ConversationLibraryView },
    { path: '/conversation-projects/:projectId', component: ConversationLibraryView },
    { path: '/chat/:id?', component: { template: '<div />' } },
  ] })
  await router.push(path)
  await router.isReady()
  const wrapper = mount(ConversationLibraryView, { global: { plugins: [router] } })
  await flushPromises()
  return { wrapper, router }
}
it('项目页的新对话携带项目，归档操作调用实际更新接口', async () => {
  const { wrapper } = await render('/conversation-projects/p1')
  expect(wrapper.findAll('.conversation-library__group')).toHaveLength(1)
  expect(wrapper.find('a[href="/chat?project_id=p1"]').exists()).toBe(true)
  expect(searchConversations).toHaveBeenCalledWith(expect.objectContaining({ project_id: 'p1' }))
  await wrapper.get('button[aria-label="管理 检索验收"]').trigger('click')
  const archive = wrapper.findAll('button').find(button => button.text() === '归档对话')!
  await archive.trigger('click')
  await flushPromises()
  expect(updateConversation).toHaveBeenCalledWith('c1', { status: 'archived' })
  wrapper.unmount()
})
it('项目页可以提前配置项目记忆，切换项目后关闭，不显示仅限提问的临时开关', async () => {
  vi.mocked(getMemories).mockResolvedValue({ project_id: 'p1', project_name: '文档项目', enabled: true,
    max_active: 4, max_per_scope: 20, max_content: 300, items: [] })
  const { wrapper, router } = await render('/conversation-projects/p1')
  await wrapper.get('[aria-label="项目记忆"]').trigger('click')
  await flushPromises()
  expect(getMemories).toHaveBeenCalledWith('', 'p1')
  expect(wrapper.get('dialog').text()).toContain('文档项目')
  expect(wrapper.get('dialog').text()).not.toContain('下次提问')
  await router.push('/conversation-projects/p2')
  await flushPromises()
  expect(wrapper.find('dialog').exists()).toBe(false)
  wrapper.unmount()
})
it('新建项目使用服务端返回标识进入项目页', async () => {
  vi.mocked(saveProject).mockResolvedValue({ id: 'p2', name: '新项目', description: '' })
  const { wrapper, router } = await render('/conversations?new_project=1')
  expect(wrapper.findAll('dialog h2')).toHaveLength(1)
  expect(wrapper.get('dialog h2').text()).toBe('新建项目')
  await wrapper.get('input[maxlength="100"]').setValue('新项目')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(saveProject).toHaveBeenCalledWith({ name: '新项目', description: '' }, undefined)
  expect(router.currentRoute.value.path).toBe('/conversation-projects/p2')
  wrapper.unmount()
})
