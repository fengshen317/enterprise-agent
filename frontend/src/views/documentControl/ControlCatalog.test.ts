import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, expect, it, vi } from 'vitest'
import { listAllKnowledgeBases, type KnowledgeBase } from '../../api/knowledge'
import ControlCatalog from './ControlCatalog.vue'

vi.mock('../../api/knowledge', async importOriginal => ({
  ...await importOriginal<typeof import('../../api/knowledge')>(),
  listAllKnowledgeBases: vi.fn(),
}))

const library = {
  id: 'quality', name: '质量制度', control_kind: 'department', control_owner: '质量部', document_count: 1,
} as KnowledgeBase

beforeEach(() => vi.mocked(listAllKnowledgeBases).mockResolvedValue([library]))

async function openCatalog(path: string): Promise<{ routeName: string | symbol | null | undefined; text: string }> {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/document-control', name: 'document-control', component: ControlCatalog },
      { path: '/document-control/libraries/:kbId', name: 'controlled-library', component: { template: '<p>库工作台</p>' } },
    ],
  })
  await router.push(path)
  await router.isReady()
  const view = mount(ControlCatalog, { global: { plugins: [createPinia(), router] } })
  try {
    await flushPromises()
    return { routeName: router.currentRoute.value.name, text: view.text() }
  } finally {
    view.unmount()
  }
}

it('知识库入口先展示可访问的受控库总览', async () => {
  const result = await openCatalog('/document-control')
  expect(result.routeName).toBe('document-control')
  expect(result.text).toContain('质量制度')
})

it('显式库管理入口仍显示库列表', async () => {
  const result = await openCatalog('/document-control?view=all')
  expect(result.routeName).toBe('document-control')
  expect(result.text).toContain('质量制度')
})
