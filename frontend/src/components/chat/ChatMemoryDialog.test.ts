import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, expect, it, vi } from 'vitest'
import * as api from '../../api/chatMemory'
import { ApiError } from '../../api/client'
import ChatMemoryDialog from './ChatMemoryDialog.vue'

vi.mock('../../api/chatMemory', () => ({
  getMemories: vi.fn(), saveMemory: vi.fn(), updateMemory: vi.fn(), switchMemory: vi.fn(), deleteMemory: vi.fn(),
}))
const project = { id: 'm1', project_id: 'p', enabled: true, version: 2, content: '先说结论', updated_at: '2026-12-27' }
const personal = { ...project, id: 'm2', project_id: null, content: '用中文' }
const sample = { project_name: '生产周报', project_id: 'p', enabled: true, items: [project, personal],
  max_active: 4, max_content: 300, max_per_scope: 20 }

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(api.getMemories).mockImplementation(async () => structuredClone(sample))
})

it('用户明确确认保存到当前项目，敏感值被拦截，取消不保存', async () => {
  const wrapper = mount(ChatMemoryDialog, { props: { conversationId: 'c', proposal: '默认使用公制' } })
  await flushPromises()
  expect(api.getMemories).toHaveBeenCalledWith('c', undefined)
  expect(api.saveMemory).not.toHaveBeenCalled()
  const form = wrapper.get('form')
  expect(wrapper.get('textarea').element.value).toBe('默认使用公制')
  await wrapper.get('textarea').setValue('API_KEY=abc123')
  await form.trigger('submit')
  expect(api.saveMemory).not.toHaveBeenCalled()
  expect(wrapper.text()).toContain('密钥')
  await wrapper.get('textarea').setValue('把环比列出来')
  vi.mocked(api.saveMemory).mockResolvedValue({ ...project, id: 'm3', content: '把环比列出来' })
  await form.trigger('submit')
  await flushPromises()
  expect(api.saveMemory).toHaveBeenCalledWith({ content: '把环比列出来', project_id: 'p' })
  expect(wrapper.emitted('saved')).toHaveLength(1)
  wrapper.unmount()
})

it('回看时不把已修改或已删除的内容当成原文，可按本次回答选择下轮排除项', async () => {
  const wrapper = mount(ChatMemoryDialog, { props: {
    conversationId: 'c', refs: [
      { id: 'm1', scope: 'project', version: 1 }, { id: 'm2', scope: 'personal', version: 2 },
      { id: 'gone', scope: 'project', version: 1 },
    ],
  } })
  await flushPromises()
  expect(wrapper.text()).toContain('已修改')
  expect(wrapper.text()).toContain('已删除')
  expect(wrapper.text()).not.toContain('先说结论')
  expect(wrapper.text()).toContain('用中文')
  await wrapper.get('[aria-label="下次提问使用记忆 1"]').setValue(false)
  await wrapper.findAll('button').find(b => b.text() === '应用到下次提问')!.trigger('click')
  expect(wrapper.emitted('choose')?.[0]?.[0]).toEqual({ excluded_ids: ['m2'] })
  expect(api.updateMemory).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('全局开关与单条操作分离，删除需要二次确认', async () => {
  vi.mocked(api.switchMemory).mockResolvedValue(false)
  const wrapper = mount(ChatMemoryDialog, { props: { conversationId: 'c' } })
  await flushPromises()
  await wrapper.get('[role="switch"][aria-label="使用长期记忆"]').trigger('click')
  await flushPromises()
  expect(api.switchMemory).toHaveBeenCalledWith(false)
  expect(wrapper.text()).toContain('已关闭')
  await wrapper.get('[aria-label="删除记忆 1"]').trigger('click')
  expect(api.deleteMemory).not.toHaveBeenCalled()
  await wrapper.findAll('button').find(b => b.text() === '确认删除')!.trigger('click')
  await flushPromises()
  expect(api.deleteMemory).toHaveBeenCalledWith(project)
  expect(wrapper.text()).not.toContain('先说结论')
  wrapper.unmount()
})

it('旧标签页编辑冲突不覆盖新版本，保留草稿直到主动刷新', async () => {
  vi.mocked(api.updateMemory).mockRejectedValue(new ApiError('记忆已变更', 409, null, 'MEMORY_CHANGED'))
  const wrapper = mount(ChatMemoryDialog, { props: { conversationId: 'c' } })
  await flushPromises()
  await wrapper.get('[aria-label="编辑记忆 1"]').trigger('click')
  await wrapper.get('textarea').setValue('另一份草稿')
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(api.updateMemory).toHaveBeenCalledWith(project, { content: '另一份草稿' })
  expect(wrapper.get('textarea').element.value).toBe('另一份草稿')
  vi.mocked(api.getMemories).mockResolvedValue({ ...sample, items: [{ ...project, content: '已经生效的版本', version: 3 }] })
  await wrapper.get('[role="alert"] button').trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('已经生效的版本')
  expect(wrapper.find('textarea').exists()).toBe(false)
  wrapper.unmount()
})
