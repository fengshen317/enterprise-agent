import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, expect, it, vi } from 'vitest'
import ApprovalCard from './ApprovalCard.vue'
import * as api from '../../api/approvals'

vi.mock('../../api/approvals', () => ({ decideApproval: vi.fn() }))

const approval: api.Approval = {
  id: 'ap1', run_id: 'r1', tool_call_id: 't1', tool_name: 'create_scheduled_task', tool_version: 1,
  risk_level: 'write', args_preview: { summary: '创建定时任务「每周复盘」', cron: '0 9 * * 1' }, status: 'pending',
  requested_at: '2026-11-12T00:00:00Z', expires_at: new Date(Date.now() + 120000).toISOString(), decided_at: null, decision_comment: null,
}

beforeEach(() => vi.resetAllMocks())

it('在 ima 审批中展示目标知识库、路径和未经折叠的正文', () => {
  const body = '一行正文\n\n  <img src=x onerror=alert(1)>'
  const wrapper = mount(ApprovalCard, { props: { runId: 'r1', approval: {
    ...approval, tool_name: 'ima__import_knowledge', args_preview: {
      knowledge_base: '项目知识库', folder_path: '研发 / 会议纪要', title: '周会整理', content_md: body,
    },
  } } })
  const text = wrapper.text()
  for (const label of ['ima · 导入知识库', '目标知识库', '项目知识库', '目标目录', '研发 / 会议纪要', '笔记正文']) {
    expect(text).toContain(label)
  }
  expect(wrapper.get('.approval__body').element.textContent).toBe(body)
  expect(wrapper.find('img').exists()).toBe(false)
  wrapper.unmount()
})

it('展示影响说明并批准执行', async () => {
  const approved = { ...approval, status: 'approved' as const }
  vi.mocked(api.decideApproval).mockResolvedValue(approved)
  const pending = {
    ...approval,
    args_preview: { ...approval.args_preview, push_to_wechat: false, push_channels: ['dingtalk', 'feishu'] },
  }
  const wrapper = mount(ApprovalCard, { props: { approval: pending, runId: 'r1' } })
  expect(wrapper.text()).toContain('创建定时任务「每周复盘」')
  expect(wrapper.text()).toContain('推送渠道')
  expect(wrapper.text()).toContain('钉钉、飞书')
  expect(wrapper.text()).not.toContain('微信推送')
  expect(wrapper.text()).toContain('批准并执行')
  await wrapper.get('.approval__approve').trigger('click')
  await flushPromises()
  expect(api.decideApproval).toHaveBeenCalledWith('r1', 'ap1', 'approve')
  expect(wrapper.emitted('decided')?.[0]).toEqual([approved])
  wrapper.unmount()
})

it('拒绝只提交决策，不执行工具', async () => {
  const rejected = { ...approval, status: 'rejected' as const }
  vi.mocked(api.decideApproval).mockResolvedValue(rejected)
  const wrapper = mount(ApprovalCard, { props: { approval, runId: 'r1' } })
  await wrapper.get('.approval__reject').trigger('click')
  await flushPromises()
  expect(api.decideApproval).toHaveBeenCalledWith('r1', 'ap1', 'reject')
  wrapper.unmount()
})

it('展示完整技能正文和结构化权限预览，并保留新增字段', () => {
  const wrapper = mount(ApprovalCard, { props: { runId: 'r1', approval: {
    ...approval, tool_name: 'publish_private_skill', args_preview: {
      version: 2, content_md: '# 复核步骤', knowledge_scope: { mode: 'selected', kb_ids: ['kb1'] },
      tool_keys: [], visibility: 'private', extra_field: false,
    },
  } } })
  for (const text of ['发布私有技能版本', '技能正文', '# 复核步骤', 'kb1', '仅自己可见', 'extra_field', '否']) {
    expect(wrapper.text()).toContain(text)
  }
  expect(wrapper.text()).not.toContain('[object Object]')
  wrapper.unmount()
})

it.each([
  ['tmeet__create_meeting', '预约会议'],
  ['tmeet__update_meeting', '改期会议'],
  ['tmeet__cancel_meeting', '取消会议'],
])('为 %s 展示会议范围及审批影响', (toolName, action) => {
  const before = '2026-12-04T09:00:00+08:00'
  const after = '2026-12-05T09:00:00+08:00'
  const previousEnd = '2026-12-04T10:00:00+08:00'
  const nextEnd = '2026-12-05T10:00:00+08:00'
  const update = toolName === 'tmeet__update_meeting'
  const cancellationNotice = '取消后，参会人将无法加入此会议。'
  const target = toolName === 'tmeet__create_meeting' ? {} : { meeting_id: 'meeting-1', meeting_code: '123456789' }
  const effect = toolName === 'tmeet__cancel_meeting' ? { effect: cancellationNotice } : {}
  const wrapper = mount(ApprovalCard, { props: { runId: 'r1', approval: {
    ...approval, tool_name: toolName, args_preview: {
      summary: action, subject: '每周复盘', ...target, ...effect,
      start: update ? { before, after } : before,
      end: update ? { before: previousEnd, after: nextEnd } : previousEnd,
    },
  } } })
  for (const text of [`腾讯会议 · ${action}`, '会议主题', '每周复盘', '开始时间', '结束时间', before, previousEnd]) {
    expect(wrapper.text()).toContain(text)
  }
  if (toolName !== 'tmeet__create_meeting') {
    for (const text of ['会议 ID', 'meeting-1', '会议号', '123456789']) expect(wrapper.text()).toContain(text)
  }
  if (toolName === 'tmeet__cancel_meeting') expect(wrapper.text()).toContain(cancellationNotice)
  if (update) {
    const changes = wrapper.findAll('.approval__change')
    expect(changes.map(change => change.get('span:first-child').text())).toEqual([`修改前${before}`, `修改前${previousEnd}`])
    expect(changes.map(change => change.get('span:last-child').text())).toEqual([`修改后${after}`, `修改后${nextEnd}`])
  }
  wrapper.unmount()
})

it.each([
  ['qq_mail__send_message', '发送邮件'],
  ['qq_mail__reply_message', '回复邮件'],
])('为 %s 展示发件人、收件人、主题和可滚动的原样正文', (toolName, action) => {
  const body = '  正文第一行\n\n<script>第二行</script>\n' + '完整正文\n'.repeat(80)
  const wrapper = mount(ApprovalCard, { props: { runId: 'r1', approval: {
    ...approval, tool_name: toolName, risk_level: 'external', args_preview: {
      summary: action, sender: 'me@qq.com', to: ['a@example.org', 'b@example.org'], subject: '下周计划', body,
    },
  } } })
  for (const text of [`QQ 邮箱 · ${action}`, '外发操作', '发件人', 'me@qq.com',
    '收件人', 'a@example.org、b@example.org', '邮件主题', '下周计划', '邮件正文']) {
    expect(wrapper.text()).toContain(text)
  }
  const preview = wrapper.get('.approval__body')
  expect(preview.attributes('tabindex')).toBe('0')
  expect(preview.element.textContent).toBe(body)
  expect(preview.find('script').exists()).toBe(false)
  wrapper.unmount()
})
