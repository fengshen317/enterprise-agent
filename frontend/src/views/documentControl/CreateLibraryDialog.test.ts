import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { expect, it, vi } from 'vitest'
import { createKnowledgeBase, getKnowledgeEmbeddingOptions, type KnowledgeBase } from '../../api/knowledge'
import { loadPermissionSubjects } from '../../api/knowledgePermissions'
import { useAuthStore } from '../../stores/auth'
import CreateLibraryDialog from './CreateLibraryDialog.vue'

vi.mock('../../api/knowledge', async original => ({
  ...await original<typeof import('../../api/knowledge')>(), createKnowledgeBase: vi.fn(), getKnowledgeEmbeddingOptions: vi.fn(),
}))
vi.mock('../../api/knowledgePermissions', async original => ({
  ...await original<typeof import('../../api/knowledgePermissions')>(), loadPermissionSubjects: vi.fn(),
}))

it.each([false, true])('按最终选择的归属提交类型和授权（手填 %s）', async manual => {
  vi.mocked(loadPermissionSubjects).mockResolvedValue({ users: [], groups: [
    { id: 'group-a', name: '产线组', kind: 'project', member_ids: [] },
  ] })
  vi.mocked(getKnowledgeEmbeddingOptions).mockResolvedValue({
    profiles: [{ model: 'embed-model', revision: 'v2', dimensions: 1024, is_default: true }],
    default_model: 'embed-model', default_revision: 'v2',
  })
  vi.mocked(createKnowledgeBase).mockResolvedValue({ id: 'new-library' } as KnowledgeBase)
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/', component: CreateLibraryDialog },
    { path: '/libraries/:kbId', name: 'controlled-library', component: { template: '<p />' } },
  ] })
  await router.push('/')
  const pinia = createPinia()
  useAuthStore(pinia).session = {
    user: { id: 'creator', username: 'admin', display_name: '管理员' }, workspaces: [], csrf_token: '', expires_at: '',
  }
  const view = mount(CreateLibraryDialog, { global: { plugins: [pinia, router] } })
  try {
    await flushPromises()
    await view.get('input[required]').setValue('装配记录')
    const team = view.get('select[required]')
    await team.setValue('group-a')
    expect(view.get('[aria-live]').text()).toContain('产线组成员可读')
    if (manual) {
      await team.setValue('manual')
      await view.get('.document-control__form-grid input').setValue('一车间')
      expect(view.get('[aria-live]').text()).toContain('不会自动')
    }
    for (const step of ['成员与权限', '审批与发布']) {
      await view.get('form').trigger('submit')
      expect(view.get('[aria-current="step"]').text()).toContain(step)
    }
    await view.get('form').trigger('submit')
    await flushPromises()
    expect(createKnowledgeBase).toHaveBeenCalledWith(expect.objectContaining({
      name: '装配记录', control_owner: manual ? '一车间' : '产线组',
      control_kind: manual ? 'department' : 'project', control_group_id: manual ? undefined : 'group-a',
      control_publish_mode: 'approval',
      embedding_model: 'embed-model', embedding_revision: 'v2',
      permissions: { visibility: 'restricted', revision: 0,
        grants: [
          { subject_type: 'user', subject_id: 'creator', roles: ['contributor'] },
          ...(manual ? [] : [{ subject_type: 'group', subject_id: 'group-a', roles: ['reader'] }]),
        ] },
    }))
    expect(router.currentRoute.value.fullPath).toBe('/libraries/new-library')
  } finally {
    view.unmount()
  }
})
