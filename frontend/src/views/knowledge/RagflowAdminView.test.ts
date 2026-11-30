import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import * as api from '../../api/knowledgeModel'
import RagflowAdminView from './RagflowAdminView.vue'

vi.mock('../../api/knowledgeModel')
afterEach(() => vi.unstubAllGlobals())

it('后台说明提供模型管理和独立登录方式，远程访问不伪装成本机入口', async () => {
  vi.stubGlobal('location', { hostname: 'node.example.ts.net' })
  vi.mocked(api.getRagflowAdminAccess).mockResolvedValue({ local_url: 'http://127.0.0.1:9399/admin', local_port: 9399 })
  const view = mount(RagflowAdminView, { global: { stubs: ['RouterLink'] } })
  await flushPromises()
  expect(view.text()).toContain('http://127.0.0.1:9399/admin')
  expect(view.text()).toContain('ssh -N -L 9399:127.0.0.1:9399')
  expect(view.text()).toContain('admin@ragflow.io')
  expect(view.find('a[href^="http://127.0.0.1"]').exists()).toBe(false)
  view.unmount()
})
