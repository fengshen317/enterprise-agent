import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, expect, it, vi } from 'vitest'
import AdminView from './AdminView.vue'
import * as api from '../api/admin'
import { useAuthStore } from '../stores/auth'
import { listConfigs, updateConfigs } from '../api/config'
import { ApiError } from '../api/client'

vi.mock('../api/config', () => ({ listConfigs: vi.fn(), updateConfigs: vi.fn() }))
vi.mock('../api/admin', () => ({ listMembers: vi.fn(), listAudits: vi.fn(), createMember: vi.fn(), updateMember: vi.fn(), resetMemberPassword: vi.fn() }))
const owner: api.Member = { user_id: 'u1', username: 'admin', display_name: '管理员', user_status: 'active', role: 'admin', status: 'active', joined_at: '', updated_at: '' }
const alice: api.Member = { ...owner, user_id: 'u2', username: 'alice', display_name: '成员甲', role: 'member' }
beforeEach(() => {
  vi.resetAllMocks()
  localStorage.clear()
  vi.mocked(api.listMembers).mockResolvedValue({ items: [owner, alice], total: 2, offset: 0, limit: 20 })
  vi.mocked(api.listAudits).mockResolvedValue([])
  vi.mocked(api.createMember).mockResolvedValue(alice)
  vi.mocked(api.updateMember).mockResolvedValue({ ...alice, role: 'admin' })
  vi.mocked(api.resetMemberPassword).mockResolvedValue()
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: { configurable: true, value(this: HTMLDialogElement) { this.open = true } },
    close: { configurable: true, value(this: HTMLDialogElement) { this.open = false } },
  })
})
async function setup(role: api.Role = 'admin', systemAdmin = false) {
  const pinia = createPinia()
  const auth = useAuthStore(pinia)
  auth.session = { system_admin: systemAdmin, user: { id: 'u1', username: 'admin', display_name: '管理员' }, csrf_token: 'csrf', expires_at: '', workspaces: [{ id: 'w1', slug: 'default', name: '测试空间', status: 'active', role }] }
  auth.selectedWorkspaceId = 'w1'
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/admin/members', component: AdminView },
      { path: '/admin/system-logs', component: { template: '<div>系统日志</div>' } },
      { path: '/chat', component: { template: '<div>问答</div>' } },
    ],
  })
  await router.push('/admin/members')
  const wrapper = mount(AdminView, { global: { plugins: [pinia, router] } })
  await flushPromises()
  return { wrapper, auth, router }
}
it('普通成员不能读取管理列表或创建用户', async () => {
  const { wrapper } = await setup('member')
  expect(api.listMembers).not.toHaveBeenCalled()
  expect(wrapper.text()).toContain('仅当前工作空间的管理员')
  expect(wrapper.find('.admin__create').exists()).toBe(false)
  wrapper.unmount()
})
it('管理员创建用户，使用部署的统一初始密码', async () => {
  const { wrapper } = await setup()
  expect(wrapper.text()).toContain('成员甲')
  expect(wrapper.get('.admin__logs-link').attributes('href')).toBe('/admin/system-logs')
  await wrapper.get('.admin__heading button').trigger('click')
  await wrapper.get('[name="username"]').setValue('alice')
  await wrapper.get('[name="displayName"]').setValue('成员甲')
  expect(wrapper.find('[name="newPassword"]').exists()).toBe(false)
  await wrapper.get('.admin__create').trigger('submit')
  await flushPromises()
  expect(api.createMember).toHaveBeenCalledWith({ username: 'alice', display_name: '成员甲', role: 'member' })
  expect(wrapper.text()).toContain('用户已创建')
  expect(wrapper.get<HTMLDialogElement>('dialog[aria-labelledby=member-editor-title]').element.open).toBe(false)
  wrapper.unmount()
})
it('管理员确认后才重置其他成员的密码，并刷新审计', async () => {
  const { wrapper } = await setup()
  expect(wrapper.find('button[aria-label="重置 admin 的密码"]').exists()).toBe(false)
  const reset = wrapper.get('button[aria-label="重置 alice 的密码"]')
  await reset.trigger('click')
  const dialog = wrapper.get<HTMLDialogElement>('dialog[aria-labelledby=reset-password-title]')
  expect(dialog.element.open).toBe(true)
  await dialog.get('button[type="button"]').trigger('click')
  expect(api.resetMemberPassword).not.toHaveBeenCalled()
  await reset.trigger('click')
  await dialog.get('form').trigger('submit')
  await flushPromises()
  expect(api.resetMemberPassword).toHaveBeenCalledExactlyOnceWith('u2')
  expect(dialog.element.open).toBe(false)
  expect(wrapper.get('[role="status"]').text()).toContain('已重置 alice 的密码')
  expect(api.listAudits).toHaveBeenCalledTimes(2)
  wrapper.unmount()
})
it('设置角色和停用状态后提交并刷新审计', async () => {
  const { wrapper } = await setup()
  await wrapper.get('[aria-label="管理 alice"]').trigger('click')
  await wrapper.get('select[aria-label="alice的角色"]').setValue('admin')
  await wrapper.get('select[aria-label="alice的空间访问"]').setValue('revoked')
  await wrapper.get('.admin__editor').trigger('submit')
  await flushPromises()
  expect(api.updateMember).toHaveBeenCalledWith('u2', { role: 'admin', status: 'revoked' })
  expect(wrapper.text()).toContain('成员权限已更新')
  expect(api.listAudits).toHaveBeenCalledTimes(2)
  wrapper.unmount()
})
it('最后管理员保护和重复账号错误可见，不显示成功', async () => {
  vi.mocked(api.updateMember).mockRejectedValue(new ApiError('请至少保留一名有效管理员', 409))
  const { wrapper } = await setup()
  await wrapper.get('[aria-label="管理 admin"]').trigger('click')
  await wrapper.get('select[aria-label="admin的角色"]').setValue('member')
  await wrapper.get('.admin__editor').trigger('submit')
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toContain('至少保留一名')
  expect(wrapper.text()).not.toContain('成员权限已更新')
  wrapper.unmount()
})
it('管理员自降级后重新获取身份并退出管理页面', async () => {
  const { wrapper, auth, router } = await setup()
  vi.spyOn(auth, 'restore').mockImplementation(async () => { if (auth.session) auth.session.workspaces[0]!.role = 'member'; return true })
  await wrapper.get('[aria-label="管理 admin"]').trigger('click')
  await wrapper.get('select[aria-label="admin的角色"]').setValue('member')
  await wrapper.get('.admin__editor').trigger('submit')
  await flushPromises()
  expect(auth.restore).toHaveBeenCalled()
  expect(router.currentRoute.value.path).toBe('/chat')
  wrapper.unmount()
})
it('按账号搜索从第一页重新加载', async () => {
  const { wrapper } = await setup()
  await wrapper.get('#member-search').setValue('alice')
  await wrapper.get('.admin__toolbar').trigger('submit')
  await flushPromises()
  expect(api.listMembers).toHaveBeenLastCalledWith(0, 'alice')
  wrapper.unmount()
})

it('空间管理员不能读取或修改全局默认密码', async () => {
  const { wrapper } = await setup()
  expect(wrapper.find('.admin__settings-link').exists()).toBe(false)
  expect(listConfigs).not.toHaveBeenCalled()
  expect(updateConfigs).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('系统管理员可在未获空间管理权时修改全局默认密码', async () => {
  vi.mocked(listConfigs).mockResolvedValue([])
  vi.mocked(updateConfigs).mockResolvedValue([])
  const { wrapper, router } = await setup('member', true)
  expect(api.listMembers).not.toHaveBeenCalled()
  await router.push('/admin/members#member-initial-password')
  await flushPromises()
  const dialog = wrapper.get('.member-password')
  expect(dialog.text()).toContain('适用于所有工作空间')
  const [password, confirm] = dialog.findAll('input')
  await password!.setValue(' password-2026 ')
  await confirm!.setValue('password-2026')
  await dialog.get('form').trigger('submit')
  expect(dialog.text()).toContain('两次输入的密码不一致')
  expect(updateConfigs).not.toHaveBeenCalled()
  await confirm!.setValue(' password-2026 ')
  await dialog.get('form').trigger('submit')
  await flushPromises()
  expect(updateConfigs).toHaveBeenCalledExactlyOnceWith([{ key: 'member_initial_password', value: ' password-2026 ' }])
  expect(wrapper.find('.member-password').exists()).toBe(false)
  expect(wrapper.get('[role="status"]').text()).toContain('默认密码已保存')
  wrapper.unmount()
})
