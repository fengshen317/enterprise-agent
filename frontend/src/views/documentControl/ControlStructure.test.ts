import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import { listDocumentChunks } from '../../api/knowledge'
import ControlChunks from './ControlChunks.vue'
import ControlStructure from './ControlStructure.vue'

vi.mock('../../api/knowledge', () => ({ listDocumentChunks: vi.fn() }))

it('按索引批次跨分页读取同一个父块', async () => {
  const chunks = ['前文', '后文'].map((content, ordinal) => ({
    content, ordinal, available: true, positions: [{ parent_id: 1, page: 1 }],
  }))
  const page = { index_run_id: 'batch', total: 2, offset: 0, limit: 1, chunks: chunks.slice(0, 1) }
  vi.mocked(listDocumentChunks).mockResolvedValueOnce(page).mockResolvedValueOnce(page)
    .mockResolvedValueOnce({ ...page, offset: 1, chunks: chunks.slice(1) })
  const view = mount(ControlChunks, { props: { documentId: 'doc', versionNumber: 1 } })
  await flushPromises()
  await view.findAll('button').find(button => button.text() === '文档结构')!.trigger('click')
  await flushPromises()
  expect(listDocumentChunks).toHaveBeenLastCalledWith('doc', 1, 100, 'batch', expect.any(AbortSignal))
  expect(view.get('details').text()).toContain('后文')
  expect(view.findAll('details')).toHaveLength(1)
})

it('按父块归组，点击子块沿用原文位置和全局序号', async () => {
  const chunks = ['流程', '图示', '参数'].map((content, ordinal) => ({
    content, ordinal, available: true,
    positions: [{ parent_id: ordinal < 2 ? 1 : 2, section: '设备 / 操作', page: 1 }],
  }))
  const view = mount(ControlStructure, { props: { chunks } })
  expect(view.findAll('details')).toHaveLength(2)
  await view.findAll('button')[1].trigger('click')
  expect(view.emitted('select')?.[0]).toEqual([chunks[1], 2])
})
