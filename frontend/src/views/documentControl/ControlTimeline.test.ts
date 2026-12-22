import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import { getDocumentTimeline } from '../../api/documentControl'
import ControlTimeline from './ControlTimeline.vue'

vi.mock('../../api/documentControl', () => ({ getDocumentTimeline: vi.fn() }))

it('按轮次和审批意见筛选，换版时不残留历史', async () => {
  const entry = {
    id: 'a', document_id: 'v2', document_name: '规范', version_number: 2, actor_name: '李工',
    occurred_at: '2026-12-22T08:00:00Z', event_type: 'submitted', approval_round: 2, comment: null, node_name: null,
  }
  vi.mocked(getDocumentTimeline).mockResolvedValueOnce([entry, {
    ...entry, id: 'b', approval_round: 1, actor_name: '王工', event_type: 'returned', node_name: '复核', comment: '补充要求',
  }]).mockResolvedValueOnce([])
  const wrapper = mount(ControlTimeline, { props: { kbId: 'kb', documentId: 'v2' } })
  await flushPromises()
  expect(wrapper.text()).toContain('补充要求')
  await wrapper.get('select').setValue('current')
  expect(wrapper.text()).not.toContain('王工')
  await wrapper.get('select').setValue('decisions')
  expect(wrapper.text()).toContain('复核')
  expect(wrapper.text()).not.toContain('李工')
  await wrapper.setProps({ documentId: 'v3' })
  await flushPromises()
  expect(wrapper.text()).not.toContain('补充要求')
  expect(getDocumentTimeline).toHaveBeenLastCalledWith('kb', 'v3')
})
