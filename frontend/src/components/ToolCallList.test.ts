import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import ToolCallList from './ToolCallList.vue'
import { getToolCalls, type ToolCall } from '../api/tools'
import type { Clarification } from '../api/chat'

vi.mock('../api/tools', () => ({ getToolCalls: vi.fn() }))
beforeEach(() => { vi.resetAllMocks() })
afterEach(() => { Reflect.deleteProperty(navigator, 'clipboard') })
const row: ToolCall = { id: 'a1', run_id: 'r1', tool_name: 'get_my_run_stats', days: 7, status: 'completed', result: JSON.stringify({ days: 7, total: 2, counts: { completed: 1, running: 1 } }), error_code: null, created_at: '', finished_at: '' }

it('区分 ima 新建笔记、完整入库与两种部分结果', async () => {
  const imported = { ...row, tool_name: 'ima__import_knowledge', approval_required: true }
  vi.mocked(getToolCalls).mockResolvedValue([
    { ...row, id: 'ima-note', tool_name: 'ima__create_note', result: '{"status":"note_created"}' },
    { ...imported, id: 'ima-import', result: '{"status":"knowledge_imported"}' },
    { ...imported, id: 'ima-partial', result: '{"status":"note_created_only"}' },
    { ...imported, id: 'ima-unknown', result: '{"status":"import_outcome_unknown"}' },
  ])
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'completed', preload: true } })
  await flushPromises()
  const [note, complete, partial, unknown] = wrapper.findAll('.tool-calls__item')
  expect(note.text()).toContain('笔记已创建')
  expect(complete.text()).toContain('已添加到目标知识库')
  expect(partial.text()).toContain('部分完成')
  expect(partial.text()).toContain('笔记已创建，入库未完成')
  expect(unknown.text()).toContain('入库结果待核对')
  expect(unknown.text()).toContain('请先在 ima 核对入库结果')
  wrapper.unmount()
})

it('展开后才查询并展示真实执行结果', async () => {
  vi.mocked(getToolCalls).mockResolvedValue([row])
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'completed' } })
  expect(getToolCalls).not.toHaveBeenCalled()
  wrapper.get('details').element.open = true
  await wrapper.get('details').trigger('toggle')
  await flushPromises()
  expect(getToolCalls).toHaveBeenCalledWith('r1')
  expect(wrapper.text()).toContain('已查询运行统计')
  expect(wrapper.text()).toContain('共 2 次运行')
  expect(wrapper.text()).toContain('包含本次')
  wrapper.unmount()
})
it('失败和没有调用不会展示成查询成功', async () => {
  vi.mocked(getToolCalls).mockResolvedValue([{ ...row, status: 'failed', result: null, error_code: 'TOOL_TIMEOUT' }])
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'streaming' } })
  wrapper.get('details').element.open = true
  await wrapper.get('details').trigger('toggle')
  await flushPromises()
  expect(wrapper.text()).toContain('查询超时')
  expect(wrapper.get('.tool-calls__heading').text()).toContain('1 步未完成')
  expect(wrapper.text()).not.toContain('查询成功')
  vi.mocked(getToolCalls).mockResolvedValue([])
  await wrapper.setProps({ messageStatus: 'interrupted' })
  await flushPromises()
  expect(wrapper.find('.tool-calls').exists()).toBe(false)
  expect(wrapper.get('[role="status"]').text()).toBe('本轮生成已中断')
  wrapper.unmount()
})

it('失败的工具调用可以复制可查询的诊断编号', async () => {
  const id = '41361f62-a7c2-49e3-bf1e-70ffc177cb28'
  const writeText = vi.fn().mockResolvedValue(undefined)
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })
  vi.mocked(getToolCalls).mockResolvedValue([
    row,
    { ...row, id, status: 'failed', result: null, error_code: 'TOOL_TIMEOUT' },
  ])
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'streaming' } })
  await flushPromises()
  expect(wrapper.findAll('.tool-calls__diagnostic')).toHaveLength(1)
  const diagnostic = wrapper.get('.tool-calls__diagnostic')
  expect(diagnostic.get('code[data-diagnostic-id]').text()).toBe(id)
  expect(diagnostic.text()).toContain('TOOL_TIMEOUT')
  await diagnostic.get('button').trigger('click')
  await flushPromises()
  expect(writeText).toHaveBeenCalledWith(id)
  expect(diagnostic.get('[role="status"]').text()).toBe('诊断编号已复制')
  wrapper.unmount()
})
it('查询异常显示可重试提示', async () => {
  vi.mocked(getToolCalls).mockRejectedValue(new Error('无权读取'))
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'streaming' } })
  wrapper.get('details').element.open = true
  await wrapper.get('details').trigger('toggle')
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toContain('无权读取')
  vi.mocked(getToolCalls).mockResolvedValue([row])
  await wrapper.get('button').trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('已查询运行统计')
  wrapper.unmount()
})

it('展示知识库检索来源摘要', async () => {
  vi.mocked(getToolCalls).mockResolvedValue([
    { ...row, id: 'kb', tool_name: 'search_knowledge_base', days: null, result: JSON.stringify({ query: '年假', chunks: [{ document_name: '员工手册.pdf' }, { document_name: '制度.pdf' }] }) },
  ])
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'completed' } })
  wrapper.get('details').element.open = true
  await wrapper.get('details').trigger('toggle')
  await flushPromises()
  expect(wrapper.text()).toContain('知识库检索')
  expect(wrapper.text()).toContain('命中 2 条来源')
  expect(wrapper.text()).toContain('员工手册.pdf')
  expect(wrapper.text()).not.toContain('检索词')
  wrapper.unmount()
})

it('展示旧腾讯会议调用的具体动作、新审计的本页结果和失败原因', async () => {
  const start = '2026-12-01T01:00:00Z'
  const end = '2026-12-01T01:00:02Z'
  vi.mocked(getToolCalls).mockResolvedValue([
    { ...row, id: 'old', tool_name: 'tmeet__list_ended_meetings', result: '{"tool":"list_ended_meetings","args_keys":[]}' },
    { ...row, id: 'search', tool_name: 'tmeet__search_minutes', created_at: start, finished_at: end,
      result: JSON.stringify({ start, end, returned_count: 0, minutes: ['原始纪要不应展示'] }) },
    { ...row, id: 'transcript', tool_name: 'tmeet__get_record_content',
      result: JSON.stringify({ content_type: 'transcript' }) },
    { ...row, id: 'failed', tool_name: 'tmeet__search_minutes', status: 'failed',
      error_code: 'CONNECTOR_COMMAND_FAILED', result: JSON.stringify({ stderr: '凭证不应展示' }) },
    { ...row, id: 'unknown', tool_name: 'example__scan_items', result: null },
  ])
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'completed', preload: true } })
  await flushPromises()
  const [old, search, transcript, failed, unknown] = wrapper.findAll('.tool-calls__item')
  expect(old.text()).toContain('列出已结束的会议')
  expect(old.text()).not.toContain('0 条')
  expect(search.text()).toContain('搜索会议纪要')
  expect(search.text()).toContain('2026-12-01')
  expect(search.text()).toContain('本次未返回纪要')
  expect(search.text()).toContain('2 秒')
  expect(transcript.text()).toContain('会议转写')
  expect(failed.text()).toContain('搜索会议纪要')
  expect(failed.text()).toContain('连接器命令执行失败')
  expect(unknown.text()).toContain('scan_items')
  expect(wrapper.text()).not.toContain('原始纪要不应展示')
  expect(wrapper.text()).not.toContain('凭证不应展示')
  wrapper.unmount()
})

it('Tavily 时间线显示检索词、结果和来源，旧记录保留实际可用的信息', async () => {
  const personalSearch = { ...row, tool_name: 'tavily_search__search' }
  vi.mocked(getToolCalls).mockResolvedValue([
    { ...personalSearch, id: 'new', result: JSON.stringify({
      query: '腾讯会议 Webhook', result_count: 3,
      sources: [
        { title: '官方说明', url: 'https://example.org/events' },
        { title: '不安全链接', url: 'javascript:alert(1)' },
      ],
    }) },
    { ...personalSearch, id: 'old', result: '{"action":"search"}' },
    { ...row, id: 'builtin', tool_name: 'web_search',
      result: JSON.stringify({ query: '事件订阅', result_count: 1, urls: ['https://example.org/help'] }) },
    { ...personalSearch, id: 'empty', result: '{"query":"空查询","result_count":0,"sources":[]}' },
  ])
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'completed', preload: true } })
  await flushPromises()
  const [recent, old, builtin, empty] = wrapper.findAll('.tool-calls__item')
  expect(recent.text()).toContain('Tavily · 联网搜索')
  expect(recent.text()).toContain('检索词「腾讯会议 Webhook」')
  expect(recent.text()).toContain('返回 3 条结果')
  expect(recent.findAll('a')).toHaveLength(1)
  expect(recent.get('a').text()).toBe('官方说明')
  expect(recent.get('a').attributes('href')).toBe('https://example.org/events')
  expect(old.text()).toContain('历史记录未保存搜索详情')
  expect(old.text()).not.toContain('未返回结果')
  expect(builtin.text()).toContain('检索词「事件订阅」')
  expect(builtin.get('a').attributes('href')).toBe('https://example.org/help')
  expect(empty.text()).toContain('未返回结果')
  wrapper.unmount()
})

it('内置插件显示本次查询结果，扩展插件显示结构摘要，旧记录不冒充零条', async () => {
  const examples = [
    ['rss__recent', { hours: 24, returned_count: 5, status: 'partial', failed_feed_count: 2, truncated: true },
      'RSS 订阅 · 查询近期文章', '最近 24 小时 · 返回 5 篇文章 · 2 个订阅源读取失败 · 仅返回部分匹配文章'],
    ['qq_mail__search_messages', { unread_only: true, returned_count: 2, matched_count: 8, subject: 'private' },
      'QQ 邮箱 · 搜索邮件', '仅搜索未读邮件 · 匹配 8 封邮件 · 返回 2 封邮件'],
    ['qq_mail__read_message', { attachment_count: 0, truncated: true, body: 'private' },
      'QQ 邮箱 · 读取邮件', '附件 0 个 · 仅返回部分正文'],
    ['ima__search_note', { by_title: true, returned_count: 0 }, 'ima · 搜索笔记', '按标题搜索 · 未返回笔记'],
    ['tencent_news__hot', { channel: '要闻', returned_count: 3 }, '腾讯新闻 · 查看热点', '频道「要闻」 · 返回 3 条新闻'],
    ['tencent_news__search', { query: '科技', result_kind: 'text' }, '腾讯新闻 · 搜索新闻', '检索词「科技」 · 收到文本结果'],
    ['fund_market__fund_nav', { status: 'available', as_of: '2026-12-01', nav: 'private' },
      '基金行情 · 查询基金净值', '已返回数据 · 数据时间 2026-12-01'],
    ['fund_market__fund_estimate', { status: 'unavailable' }, '基金行情 · 查询盘中估值', '本次暂无数据'],
    ['yangjibao__list_holdings', { fund_count: 4, holdings: ['private'] }, '养基宝 · 查询持仓', '返回 4 只基金'],
    ['example__list', { result_kind: 'list', returned_count: 0 }, 'example · list', '本次返回空列表'],
    ['ima__search_knowledge', { action: 'search_knowledge' }, 'ima · 搜索知识库条目', '未保存结果摘要'],
  ] as const
  vi.mocked(getToolCalls).mockResolvedValue(examples.map(([tool_name, result], index) => ({
    ...row, id: `connector-${index}`, tool_name, result: JSON.stringify(result),
  })))
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'completed', preload: true } })
  await flushPromises()
  const items = wrapper.findAll('.tool-calls__item')
  expect(items).toHaveLength(examples.length)
  examples.forEach(([, , title, detail], index) => {
    expect(items[index].text()).toContain(title)
    expect(items[index].get('.tool-calls__result').text()).toBe(detail)
  })
  expect(wrapper.text()).not.toContain('private')
  wrapper.unmount()
})

it('同一制度的多次检索显示各自可见的查询词和命中数，长词单行节选', async () => {
  const source = { index: 1, document_name: '差旅制度', content: '制度依据', similarity: null }
  const search = { ...row, tool_name: 'search_knowledge_base', source_chunks: [source] }
  vi.mocked(getToolCalls).mockResolvedValue([
    { ...search, id: 'travel', result: JSON.stringify({ query: '  火车票\n 报销  ' }) },
    { ...search, id: 'hotel', result: JSON.stringify({ query: '住宿标准' + '长'.repeat(100) }) },
    { ...search, id: 'blank', result: JSON.stringify({ query: '  ' }) },
  ])
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'completed', preload: true } })
  await flushPromises()
  const details = wrapper.findAll('.tool-calls__result').map(item => item.text())
  expect(details[0]).toBe('检索词「火车票 报销」 · 命中 1 条来源')
  expect(details[1]).toMatch(/^检索词「住宿标准长{1,48}…」 · 命中 1 条来源$/u)
  expect(details[2]).toBe('知识库检索 · 命中 1 条来源')
  wrapper.unmount()
})

it('标明旧版系统检索的成功及失败，保留主动检索和历史来源编号', async () => {
  const first = { index: 1, document_name: '文档一', content: '第一段', similarity: null }
  const second = { index: 2, document_name: '文档二', content: '第二段', similarity: 0.9 }
  const legacy = { ...row, tool_name: 'auto_knowledge_retrieval', days: null, source_chunks: null }
  vi.mocked(getToolCalls).mockResolvedValue([
    { ...legacy, id: 'old', result: JSON.stringify({ query: '你可以做些什么', chunks: [first] }) },
    { ...legacy, id: 'failed', status: 'failed', error_code: 'KNOWLEDGE_RETRIEVAL_FAILED',
      result: JSON.stringify({ query: '你可以做些什么', chunks: [] }) },
    { ...row, id: 'tool', tool_name: 'search_knowledge_base', source_chunks: [second, first],
      result: JSON.stringify({ query: '报销额度', chunks: [{ document_name: '文档二' }, { document_name: '文档一' }] }) },
    { ...row, id: 'legacy-tool', tool_name: 'search_knowledge_base', result: '{"chunks":[{"document_name":"无编号"}]}' },
  ])
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'completed', preload: true } })
  await flushPromises()
  const [old, failed, active, oldActive] = wrapper.findAll('.tool-calls__item')
  expect(old.get('strong').text()).toBe('系统自动检索（旧版） · 《文档一》')
  expect(failed.get('strong').text()).toBe('系统自动检索（旧版）')
  expect(failed.text()).toContain('执行失败')
  expect(active.get('strong').text()).toBe('已查阅《文档二》、《文档一》')
  expect(active.text()).toContain('检索词「报销额度」')
  expect(oldActive.get('strong').text()).toBe('已查阅《无编号》')
  expect(wrapper.emitted('auto-chunks')?.at(-1)).toEqual([[first, second]])
  wrapper.unmount()
})

it('问答生成时自动展示计划和真实子 Agent 状态，刷新后仍可读取', async () => {
  vi.mocked(getToolCalls).mockResolvedValue([
    { ...row, id: 'plan', tool_name: 'update_plan', result: JSON.stringify({ steps: [{ title: '分析并复核', status: 'in_progress' }] }) },
    { ...row, id: 'child', tool_name: 'delegate_agent', status: 'running', result: JSON.stringify({ title: '检查实现风险', role: 'reviewer' }) },
  ])
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'streaming' } })
  await flushPromises()
  const plan = wrapper.get('[aria-label="工作计划"]')
  expect(plan.text()).toContain('分析并复核')
  expect(plan.get('[data-status="in_progress"]').text()).toBe('进行中')
  expect(wrapper.get('[aria-label="子 Agent 协作"]').text()).toContain('检查实现风险 · 复核员')
  expect(wrapper.text()).toContain('执行中')
  vi.mocked(getToolCalls).mockResolvedValue([
    { ...row, id: 'child', tool_name: 'delegate_agent', result: JSON.stringify({ title: '检查实现风险', role: 'reviewer', output: '需要关注取消传播' }) },
  ])
  await wrapper.setProps({ messageStatus: 'completed' })
  await flushPromises()
  expect(wrapper.get('details').element.open).toBe(false)
  expect(wrapper.text()).toContain('需要关注取消传播')
  expect(wrapper.text()).toContain('已完成')
  wrapper.unmount()
})
it('展示网络重试等待和失败子任务，不能将失败显示为已完成', async () => {
  vi.mocked(getToolCalls).mockResolvedValue([
    { ...row, id: 'retry', tool_name: 'model_request', status: 'running', result: JSON.stringify({ attempt: 1, max_attempts: 3, next_retry_at: new Date(Date.now() + 60000).toISOString() }) },
    { ...row, id: 'child', tool_name: 'delegate_agent', status: 'failed', error_code: 'AGENT_FAILED', result: JSON.stringify({ title: '分析', role: 'analyst' }) },
  ])
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'streaming' } })
  await flushPromises()
  expect(wrapper.text()).toContain('秒后重试')
  expect(wrapper.text()).toContain('已请求 1/3 次')
  expect(wrapper.get('[aria-label="子 Agent 协作"]').text()).toContain('失败')
  expect(wrapper.get('[aria-label="子 Agent 协作"]').text()).not.toContain('已完成')
  wrapper.unmount()
})

it('只为成功审计中的真实对象标识生成站内入口', async () => {
  const id = '0999323a-6844-43db-b699-41f18c7d6441'
  const result = JSON.stringify({ id, name: '复盘', version: 2, url: 'https://example.com' })
  vi.mocked(getToolCalls).mockResolvedValue([
    { ...row, id: 'draft', tool_name: 'create_private_skill', result },
    { ...row, id: 'publish', tool_name: 'publish_private_skill', result },
    { ...row, id: 'agent', tool_name: 'create_private_agent', result },
    { ...row, id: 'task', tool_name: 'create_scheduled_task', result: JSON.stringify({ schedule_id: id }) },
    { ...row, id: 'deleted-task', tool_name: 'create_scheduled_task',
      result: JSON.stringify({ schedule_id: id, schedule_deleted: true }) },
    { ...row, id: 'file', tool_name: 'create_deliverable', result },
    { ...row, id: 'bad', tool_name: 'create_private_agent', result: JSON.stringify({ id: '../admin' }) },
    { ...row, id: 'failed', tool_name: 'create_private_agent', status: 'failed', result },
    { ...row, id: 'other', tool_name: 'load_skill', result },
  ])
  const wrapper = mount(ToolCallList, {
    props: { runId: 'r1', messageStatus: 'streaming' }, global: { stubs: { RouterLink: RouterLinkStub } },
  })
  await flushPromises()
  await wrapper.setProps({ messageStatus: 'completed' })
  await flushPromises()
  const links = wrapper.findAllComponents(RouterLinkStub)
  expect(links.map(link => link.props('to'))).toEqual([
    '/capabilities/skills/' + id, '/capabilities/skills/' + id, '/agents/' + id, '/schedules?schedule=' + id,
  ])
  expect(links[1]?.text()).toContain('复盘」 · v2')
  expect(wrapper.get('details').element.open).toBe(false)
  wrapper.unmount()
})

it('重复查询显示停止该路径而不是服务故障', async () => {
  vi.mocked(getToolCalls).mockResolvedValue([{ ...row, status: 'failed', result: null, error_code: 'TOOL_NO_PROGRESS' }])
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'streaming' } })
  await flushPromises()
  expect(wrapper.text()).toContain('重复查询没有新信息，已停止该查询路径')
  expect(wrapper.text()).not.toContain('查询服务暂时不可用')
  wrapper.unmount()
})

it('展示腾讯会议写入结果，只为有效腾讯 HTTPS 邀请生成入口', async () => {
  const start = '2026-12-04T09:00:00+08:00'
  const end = '2026-12-04T10:00:00+08:00'
  const official = ['https://meeting.tencent.com/dm/meeting1', 'https://wemeet.qq.com/j/meeting2']
  const rejected = [
    'http://meeting.tencent.com/dm/meeting1',
    'https://meeting.tencent.com.example.org/dm/meeting1',
    'https://meeting.tencent.com:444/dm/meeting1',
    'https://invite:password@meeting.tencent.com/dm/meeting1',
    'https://meeting.tencent.com@elsewhere.example.org/dm/meeting1',
    'https://meeting.\ttencent.com/dm/meeting1',
    'https:meeting.tencent.com/dm/meeting1',
    'javascript:alert(1)',
  ]
  const meetingCall = (id: string, tool: string, status: string, joinUrl: string): ToolCall => ({
    ...row, id, tool_name: `tmeet__${tool}_meeting`, approval_required: true,
    result: JSON.stringify({
      status, join_url: joinUrl, meeting_code: '123456789', ...(status === 'cancelled' ? {} : { start, end }),
    }),
  })
  vi.mocked(getToolCalls).mockResolvedValue([
    meetingCall('book', 'create', 'created', official[0]),
    meetingCall('reschedule', 'update', 'updated', official[1]),
    meetingCall('cancel', 'cancel', 'cancelled', official[0]),
    ...rejected.map((url, index) => meetingCall(`blocked-${index}`, 'create', 'created', url)),
  ])
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'completed', preload: true } })
  await flushPromises()
  const [booked, rescheduled, cancelled, ...blocked] = wrapper.findAll('.tool-calls__item')
  expect(booked.text()).toContain('腾讯会议 · 预约会议')
  expect(booked.text()).toContain('会议已预约')
  expect(booked.text()).toContain('会议号 123456789')
  expect(booked.text()).toContain('2026-12-04 09:00+08:00 至 2026-12-04 10:00+08:00')
  expect(booked.get('a').text()).toBe('打开腾讯会议邀请')
  expect(booked.get('a').attributes('rel')).toBe('noopener noreferrer')
  expect(rescheduled.text()).toContain('会议已改期')
  expect(cancelled.text()).toContain('会议已取消')
  expect([booked.get('a').attributes('href'), rescheduled.get('a').attributes('href')]).toEqual(official)
  expect([cancelled, ...blocked].every(item => !item.find('a').exists())).toBe(true)
  expect(wrapper.text()).not.toContain('elsewhere.example.org')
  wrapper.unmount()
})

it('QQ 邮箱只展示 SMTP 接受状态和收件人数，结果不确定时提示核对外部状态', async () => {
  const sent = {
    ...row, tool_name: 'qq_mail__send_message', approval_required: true, result: JSON.stringify({
      status: 'accepted', recipient_count: 2, body: '邮件正文不应进入执行时间线',
    }),
  }
  vi.mocked(getToolCalls).mockResolvedValue([
    sent,
    { ...sent, id: 'reply', tool_name: 'qq_mail__reply_message' },
    { ...sent, id: 'unknown', status: 'failed', error_code: 'CONNECTOR_OUTCOME_UNKNOWN' },
    { ...sent, id: 'interrupted', status: 'cancelled', error_code: 'CONNECTOR_OUTCOME_UNKNOWN' },
    { ...sent, id: 'changed', status: 'failed', error_code: 'CONNECTOR_APPROVAL_TARGET_CHANGED' },
  ])
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'completed', preload: true } })
  await flushPromises()
  const [send, reply, unknown, interrupted, changed] = wrapper.findAll('.tool-calls__item')
  expect(send.text()).toContain('QQ 邮箱 · 发送邮件')
  expect(reply.text()).toContain('QQ 邮箱 · 回复邮件')
  for (const entry of [send, reply]) {
    expect(entry.text()).toContain('发信服务器已接受 · 2 位收件人')
  }
  for (const entry of [unknown, interrupted]) {
    expect(entry.text()).toContain('执行结果待核对')
    expect(entry.text()).toContain('请先核对外部状态，避免重复执行')
    expect(entry.text()).not.toContain('发信服务器已接受')
  }
  expect(changed.text()).toContain('审批期间账号或操作目标已变化')
  expect(wrapper.text()).not.toContain('已送达')
  expect(wrapper.text()).not.toContain('邮件正文不应进入执行时间线')
  wrapper.unmount()
})

it('区分会议范围、会议时间和 QQ 邮箱明确拒绝的原因', async () => {
  const failures = [
    ['tmeet__update_meeting', 'CONNECTOR_MEETING_UNSUPPORTED', '当前仅支持改期或取消普通单次会议'],
    ['tmeet__cancel_meeting', 'CONNECTOR_MEETING_NOT_UPCOMING', '会议须尚未开始，请核对会议状态和时间'],
    ['qq_mail__send_message', 'CONNECTOR_RECIPIENT_REJECTED', 'QQ 邮箱拒绝了至少一个收件地址，本次邮件未提交'],
    ['qq_mail__reply_message', 'CONNECTOR_MESSAGE_REJECTED', 'QQ 邮箱发信服务器拒绝了本次邮件'],
  ] as const
  vi.mocked(getToolCalls).mockResolvedValue(failures.map(([toolName, errorCode]) => ({
    ...row, id: errorCode, status: 'failed', tool_name: toolName, error_code: errorCode, result: null,
  })))
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'completed', preload: true } })
  await flushPromises()
  expect(wrapper.findAll('.tool-calls__item .tool-calls__hint').map(hint => hint.text()))
    .toEqual(failures.map(([, , reason]) => reason))
  wrapper.unmount()
})

it('没有业务活动的普通历史回答不展示过程，也不读取审计', async () => {
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'completed', hasActivity: false, preload: true } })
  await flushPromises()
  expect(wrapper.find('details').exists()).toBe(false)
  expect(getToolCalls).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('模型请求取消后可查看中断记录，只有普通请求时隐藏空时间线', async () => {
  const model = { ...row, tool_name: 'model_request', result: null }
  vi.mocked(getToolCalls).mockResolvedValue([{ ...model, status: 'cancelled', error_code: 'MODEL_CANCELLED' }])
  const cancelled = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'interrupted', hasActivity: true, preload: true } })
  await flushPromises()
  expect(cancelled.get('[aria-label="执行时间线"]').text()).toContain('已停止')
  cancelled.unmount()
  vi.mocked(getToolCalls).mockResolvedValue([model])
  const ordinary = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'completed', hasActivity: true, preload: true } })
  await flushPromises()
  expect(ordinary.find('.tool-calls').exists()).toBe(false)
  ordinary.unmount()
})

const question: Clarification = {
  id: 'parent', question: '通知适用于哪些人？', mode: 'multiple', options: ['正式员工', '实习生'],
  status: 'answered', selected_options: ['正式员工', '实习生'], answer_text: '含异地团队',
}

it('接续过程按实际轮次呈现收件、查证、确认和进展，正文只使用当前轮的来源', async () => {
  const file = { id: 'file', filename: '通知.docx', media_type: 'application/octet-stream', size_bytes: 1, text_available: true, text_truncated: false }
  const oldSource = { index: 1, document_name: '申请指引', content: '材料要求', similarity: null }
  const newSource = { index: 1, document_name: '差旅制度', content: '标准按人员情况确定', similarity: null }
  const search = { ...row, tool_name: 'search_knowledge_base', result: null }
  vi.mocked(getToolCalls).mockImplementation(async id => id === 'parent' ? [
    { ...search, id: 'past-kb', run_id: id, source_chunks: [oldSource] },
    { ...row, id: 'ask', run_id: id, tool_name: 'ask_user' },
  ] : [
    { ...search, id: 'new-kb', source_chunks: [newSource] },
    { ...row, id: 'summary', tool_name: 'report_progress', result: JSON.stringify({ message: '已找到差旅适用范围。', source_call_id: 'new-kb' }) },
    { ...row, id: 'model', tool_name: 'model_request' },
  ])
  const wrapper = mount(ToolCallList, { props: {
    runId: 'r1', messageStatus: 'completed', summary: '用时 12 秒', hasActivity: true, preload: true,
    priorRuns: [{ runId: 'parent', clarification: question, attachments: [file] }], inputAttachments: [file],
  } })
  await flushPromises()
  expect(getToolCalls).toHaveBeenCalledTimes(1)
  expect(wrapper.get('details > summary').text()).toContain('用时 12 秒')
  const details = wrapper.get('details')
  details.element.open = true
  await details.trigger('toggle')
  await flushPromises()
  expect(wrapper.findAll('.tool-calls__line strong').map(title => title.text())).toEqual([
    '已收到《通知.docx》', '已查阅《申请指引》', '已确认 · 通知适用于哪些人？', '已查阅《差旅制度》', '已找到差旅适用范围。',
  ])
  expect(wrapper.findAll('.tool-calls__choice').map(chip => chip.text())).toEqual(['✓ 正式员工', '✓ 实习生'])
  expect(wrapper.get('.tool-calls__confirmation').text()).toContain('含异地团队')
  expect(wrapper.emitted('auto-chunks')?.at(-1)).toEqual([[newSource]])
  wrapper.unmount()
})

it('只展示本次仍可访问的来源，已撤回的进展正文不占用时间线', async () => {
  vi.mocked(getToolCalls).mockResolvedValue([
    { ...row, id: 'kb', tool_name: 'search_knowledge_base', source_chunks: [], result: JSON.stringify({ query: '敏感检索词', chunks: [{ document_name: '受限文档' }] }) },
    { ...row, id: 'redacted', tool_name: 'report_progress', result: null },
  ])
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'completed', preload: true } })
  await flushPromises()
  expect(wrapper.findAll('.tool-calls__item')).toHaveLength(1)
  expect(wrapper.text()).toContain('没有可展示的引用来源')
  expect(wrapper.text()).not.toContain('受限文档')
  expect(wrapper.text()).not.toContain('敏感检索词')
  expect(wrapper.emitted('auto-chunks')?.at(-1)).toEqual([[]])
  wrapper.unmount()
})

it('未作答时只记录等待状态，问题及选项交给外面的询问卡', async () => {
  vi.mocked(getToolCalls).mockResolvedValue([{ ...row, id: 'asking', tool_name: 'ask_user' }])
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'completed', preload: true,
    clarification: { ...question, status: 'pending', selected_options: [], answer_text: null } } })
  await flushPromises()
  expect(wrapper.findAll('.tool-calls__item')).toHaveLength(1)
  expect(wrapper.text()).toContain('等待用户补充')
  expect(wrapper.text()).not.toContain(question.question)
  expect(wrapper.find('input').exists()).toBe(false)
  wrapper.unmount()
})

it('有一轮未能读取时保留已读取的历史，重试后恢复对应子任务和对象', async () => {
  const id = '0999323a-6844-43db-b699-41f18c7d6441'
  let inaccessible = true
  vi.mocked(getToolCalls).mockImplementation(async runId => {
    if (runId === 'parent1') {
      if (inaccessible) throw new Error('暂时无法读取')
      return [{ ...row, run_id: runId, tool_name: 'delegate_agent', result: JSON.stringify({ title: '复核', output: '已完成数据复核' }) }]
    }
    if (runId === 'parent2') return [{ ...row, id: 'created', run_id: runId, tool_name: 'create_private_agent', result: JSON.stringify({ id }) }]
    return []
  })
  const wrapper = mount(ToolCallList, { props: { runId: 'r1', messageStatus: 'completed', hasActivity: false,
    priorRuns: [{ runId: 'parent1' }, { runId: 'parent2' }] }, global: { stubs: { RouterLink: RouterLinkStub } } })
  const details = wrapper.get('details')
  details.element.open = true
  await details.trigger('toggle')
  await flushPromises()
  expect(getToolCalls).not.toHaveBeenCalledWith('r1')
  expect(wrapper.getComponent(RouterLinkStub).props('to')).toBe('/agents/' + id)
  expect(wrapper.get('[role="alert"]').text()).toContain('前序执行记录')
  inaccessible = false
  await wrapper.get('[role="alert"] button').trigger('click')
  await flushPromises()
  expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  expect(wrapper.get('[aria-label="子 Agent 协作"]').text()).toContain('已完成数据复核')
  wrapper.unmount()
})
