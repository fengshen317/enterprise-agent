import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import ControlChunks from './ControlChunks.vue'
import { listDocumentChunks } from '../../api/knowledge'

vi.mock('../../api/knowledge', () => ({
  listDocumentChunks: vi.fn(async (_id: string, offset: number) => ({
    offset, total: 21, limit: 20, index_run_id: 'batch',
    chunks: Array.from({ length: offset ? 1 : 20 }, (_, i) => ({ content: String(offset + i), available: true })),
  })),
}))

it('滚到底部连续追加同批次分块，回滚不丢失首屏和选中态', async () => {
  const view = mount(ControlChunks, { props: { documentId: 'file', versionNumber: 1, selectedNumber: 2 } })
  await flushPromises()
  const list = view.get('ol')
  Object.defineProperties(list.element, { scrollHeight: { value: 1000 }, clientHeight: { value: 300 } })
  list.element.scrollTop = 700
  await list.trigger('scroll')
  await flushPromises()
  expect(listDocumentChunks).toHaveBeenLastCalledWith('file', 20, 20, 'batch', expect.any(AbortSignal))
  expect(view.findAll('li')).toHaveLength(21)
  expect(list.element.scrollTop).toBe(700)
  list.element.scrollTop = 0
  await list.trigger('scroll')
  expect(view.get('li [aria-pressed=true]').text()).toBe('1')
  expect(view.emitted('clear')).toHaveLength(1)
  const signal = vi.mocked(listDocumentChunks).mock.calls[0][4]
  view.unmount()
  expect(signal?.aborted).toBe(true)
})
