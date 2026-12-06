import { createPinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import * as editing from '../../api/knowledgeEditing'
import { useAuthStore } from '../../stores/auth'
import ControlDraftEditor from './ControlDraftEditor.vue'

vi.mock('../../api/knowledgeEditing', async importOriginal => ({
  ...await importOriginal<typeof editing>(),
  getKnowledgeDraft: vi.fn(),
  openOfficeSession: vi.fn(),
  freezeKnowledgeDraft: vi.fn(),
}))

it('工作稿先等待编辑器同步，结束会话后再根据服务器状态进入候选版本', async () => {
  const draft: editing.KnowledgeDraft = {
    id: 'draft-1', kb_id: 'quality', name: '检验规范.docx', source_document_id: 'v1', base_document_id: 'v1',
    status: 'editing', epoch: 4, document_id: null, collaborator_ids: [], owner_user_id: 'owner',
    updated_at: '2026-12-06T00:00:00Z', error: null, saved_at: '2026-12-06T00:00:00Z',
  }
  const pinia = createPinia()
  const auth = useAuthStore(pinia)
  auth.session = { user: { id: 'owner', display_name: '资料员', username: 'owner' }, workspaces: [], csrf_token: '', expires_at: '' }
  vi.mocked(editing.getKnowledgeDraft).mockResolvedValueOnce(draft).mockResolvedValue({
    ...draft, status: 'frozen', document_id: 'v2',
  })
  vi.mocked(editing.openOfficeSession).mockResolvedValue({
    editor_url: 'https://office.local', config: {}, epoch: 4,
  })
  let confirmFinalizing!: (value: editing.KnowledgeDraft) => void
  vi.mocked(editing.freezeKnowledgeDraft).mockReturnValue(new Promise(resolve => { confirmFinalizing = resolve }))
  vi.useFakeTimers()
  const view = mount(ControlDraftEditor, {
    props: { initialDraft: draft },
    global: { plugins: [pinia], stubs: { OfficeEditor: true } },
  })
  try {
    await flushPromises()
    const finish = () => view.get('button[aria-label="完成编辑"]')
    const widget = view.getComponent({ name: 'OfficeEditor' })
    expect(finish().attributes('disabled')).toBeDefined()
    widget.vm.$emit('ready')
    widget.vm.$emit('dirty', true)
    await flushPromises()
    expect(finish().attributes('disabled')).toBeDefined()
    widget.vm.$emit('dirty', false)
    await flushPromises()
    expect(finish().attributes('disabled')).toBeUndefined()
    await view.get('input[placeholder]').setValue('调整抽检数量')
    await finish().trigger('click')
    widget.vm.$emit('dirty', true)
    confirmFinalizing({ ...draft, status: 'finalizing' })
    await flushPromises()
    expect(editing.freezeKnowledgeDraft).toHaveBeenCalledExactlyOnceWith('draft-1', 4, '调整抽检数量')
    expect(view.findComponent({ name: 'OfficeEditor' }).exists()).toBe(true)
    expect(view.text()).toContain('还有更改正在同步')
    widget.vm.$emit('dirty', false)
    await flushPromises()
    expect(view.findComponent({ name: 'OfficeEditor' }).exists()).toBe(false)
    expect(view.text()).toContain('等待当前编辑者结束会话')
    expect(view.emitted('frozen')).toBeUndefined()
    await vi.advanceTimersByTimeAsync(2500)
    expect(view.emitted('frozen')).toEqual([['v2']])
  } finally {
    view.unmount()
    vi.useRealTimers()
  }
})

it('协作者收到结束编辑请求后，仍保留尚未同步的更改', async () => {
  vi.clearAllMocks()
  const draft: editing.KnowledgeDraft = {
    id: 'draft-2', kb_id: 'quality', name: '检验规范.docx', source_document_id: 'v1', base_document_id: 'v1',
    status: 'editing', epoch: 4, document_id: null, collaborator_ids: ['editor'], owner_user_id: 'owner',
    updated_at: '2026-12-06T00:00:00Z', error: null,
  }
  const pinia = createPinia()
  const auth = useAuthStore(pinia)
  auth.session = { user: { id: 'editor', display_name: '协作者', username: 'editor' }, workspaces: [], csrf_token: '', expires_at: '' }
  vi.mocked(editing.getKnowledgeDraft).mockResolvedValueOnce(draft).mockResolvedValue({ ...draft, status: 'finalizing' })
  vi.mocked(editing.openOfficeSession).mockResolvedValue({ editor_url: 'https://office.local', config: {}, epoch: 4 })
  vi.useFakeTimers()
  const view = mount(ControlDraftEditor, {
    props: { initialDraft: draft },
    global: { plugins: [pinia], stubs: { OfficeEditor: true } },
  })
  try {
    await flushPromises()
    const widget = view.getComponent({ name: 'OfficeEditor' })
    widget.vm.$emit('ready')
    widget.vm.$emit('dirty', true)
    await vi.advanceTimersByTimeAsync(2500)
    await view.findAll('button').find(button => button.text() === '同步后关闭编辑器')!.trigger('click')
    expect(view.text()).toContain('正在等待同步')
    expect(view.findComponent({ name: 'OfficeEditor' }).exists()).toBe(true)
    expect(editing.freezeKnowledgeDraft).not.toHaveBeenCalled()
    widget.vm.$emit('dirty', false)
    await flushPromises()
    expect(view.findComponent({ name: 'OfficeEditor' }).exists()).toBe(false)
  } finally {
    view.unmount()
    vi.useRealTimers()
  }
})
