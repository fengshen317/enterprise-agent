import { mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, expect, it, vi } from 'vitest'
import App from '../../App.vue'
import DocumentControlView from './DocumentControlView.vue'

afterEach(() => vi.unstubAllGlobals())

it('进入库内工作台固定视口，返回总览或独立待办时恢复普通页面滚动', async () => {
  vi.stubGlobal('matchMedia', () => ({ addEventListener: vi.fn(), removeEventListener: vi.fn() }))
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/document-control', name: 'document-control', component: DocumentControlView },
      { path: '/document-control/inbox', name: 'document-control-inbox', component: DocumentControlView },
      { path: '/document-control/libraries/:kbId', name: 'controlled-library', component: DocumentControlView },
      { path: '/chat/:conversationId?', name: 'chat', component: { template: '<div />' } },
      { path: '/:pathMatch(.*)*', component: { template: '<div />' } },
    ],
  })
  await router.push('/document-control')
  const view = mount(App, {
    global: {
      plugins: [createPinia(), router],
      stubs: { ConnectorNotice: true, ControlledLibrary: true, ControlCatalog: true, ControlInboxView: true },
    },
  })
  const fixed = () => view.get('.workspace').classes().includes('workspace--fixed')
  try {
    expect(fixed()).toBe(false)
    await router.push('/document-control/libraries/quality')
    expect(fixed()).toBe(true)
    const pane = view.get('.document-control__library-content').element
    expect(pane.querySelector('controlled-library-stub')).toBeTruthy()
    await router.push('/document-control/libraries/production')
    expect(view.get('.document-control__library-content').element).not.toBe(pane)
    await router.push('/document-control/inbox')
    expect(fixed()).toBe(false)
    await router.push('/document-control')
    expect(fixed()).toBe(false)
    await router.push('/chat/thread')
    expect(fixed()).toBe(true)
    await router.push('/chat')
    expect(fixed()).toBe(false)
  } finally {
    view.unmount()
  }
})
