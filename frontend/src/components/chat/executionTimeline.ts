import type { Clarification } from '../../api/chat'
import type { ChatAttachment } from '../../api/chatAttachments'
import type { ToolCall } from '../../api/tools'
import { authoringAction, connectorWriteAction } from './authoringTools'

export interface TimelineRun {
  runId: string
  clarification?: Clarification | null
  attachments?: ChatAttachment[]
}

export type ActivityIcon = 'attachment' | 'search' | 'question' | 'check' | 'notice' | 'work' | 'warning'
export interface Activity {
  id: string
  icon: ActivityIcon
  title: string
  detail?: string
  choices?: string[]
  note?: string
  duration?: string
  sources?: { url: string; title: string }[]
  meetingInvite?: string
  call?: ToolCall
}

const labels: Record<string, string> = {
  get_my_run_stats: '查询运行统计', search_knowledge_base: '检索知识库', auto_knowledge_retrieval: '系统自动检索（旧版）',
  list_knowledge_bases: '查看知识库目录', inspect_analysis_data: '检查报表数据', run_python_analysis: '生成分析报表',
  read_web_page: '读取网页', read_browser_result: '读取浏览器结果',
  github_list_files: '浏览源码目录', github_read_file: '读取源码文件',
  load_skill: '加载技能', search_uploaded_materials: '查找个人材料', read_uploaded_material: '读取个人材料',
  list_scheduled_tasks: '查询定时任务', get_scheduled_task: '读取定时任务', update_plan: '更新工作计划',
  delegate_tasks: '分派子任务', delegate_agent: '执行子任务', ask_user: '询问用户', report_progress: '更新进展',
  model_request: '请求模型',
  web_search: 'Tavily · 联网搜索',
  tavily_search__search: 'Tavily · 联网搜索',
  tmeet__auth_status: '腾讯会议 · 检查账号状态',
  tmeet__search_meetings: '腾讯会议 · 搜索会议',
  tmeet__list_meetings: '腾讯会议 · 列出待开始和进行中的会议',
  tmeet__list_ended_meetings: '腾讯会议 · 列出已结束的会议',
  tmeet__get_meeting: '腾讯会议 · 读取会议详情',
  tmeet__get_meeting_invitees: '腾讯会议 · 读取会议受邀人列表',
  tmeet__search_minutes: '腾讯会议 · 搜索会议纪要',
  tmeet__get_minutes: '腾讯会议 · 读取会议纪要',
  tmeet__get_short_summary: '腾讯会议 · 读取带时间戳的滚动纪要',
  tmeet__search_records: '腾讯会议 · 搜索会议录制',
  tmeet__get_record_content: '腾讯会议 · 读取会议录制内容',
  rss__recent: 'RSS 订阅 · 查询近期文章',
  qq_mail__search_messages: 'QQ 邮箱 · 搜索邮件',
  qq_mail__read_message: 'QQ 邮箱 · 读取邮件',
  ima__search_knowledge_base: 'ima · 搜索知识库',
  ima__search_knowledge: 'ima · 搜索知识库条目',
  ima__get_media_info: 'ima · 读取媒体信息',
  ima__search_note: 'ima · 搜索笔记',
  ima__get_doc_content: 'ima · 读取笔记正文',
  ima__get_addable_knowledge_base_list: 'ima · 查看可写知识库',
  ima__get_knowledge_list: 'ima · 浏览知识库目录',
  tencent_news__search: '腾讯新闻 · 搜索新闻',
  tencent_news__hot: '腾讯新闻 · 查看热点',
  fund_market__etf_quote: '基金行情 · 查询 ETF 行情',
  fund_market__fund_nav: '基金行情 · 查询基金净值',
  fund_market__fund_estimate: '基金行情 · 查询盘中估值',
  yangjibao__list_holdings: '养基宝 · 查询持仓',
  yangjibao__get_portfolio: '养基宝 · 读取持仓明细',
}
export function activityLabel(call: ToolCall): string {
  const [connector, ...operation] = call.tool_name.split('__')
  return authoringAction(call.tool_name) ?? connectorWriteAction(call.tool_name) ?? labels[call.tool_name]
    ?? (operation.length ? `${connector} · ${operation.join('__')}` : '执行工具')
}

export function auditData(call: ToolCall): Record<string, unknown> {
  if (!call.result) return {}
  try {
    const value: unknown = JSON.parse(call.result)
    return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}
  } catch { return {} }
}

function clarificationRow(card: Clarification): Activity {
  const answered = card.status === 'answered'
  return {
    id: 'question-' + card.id, icon: 'question',
    title: answered ? '已确认 · ' + card.question : card.status === 'dismissed' ? '已结束询问' : '等待用户补充',
    detail: card.status === 'dismissed' ? card.question : undefined,
    choices: answered ? card.selected_options : undefined, note: answered ? card.answer_text ?? undefined : undefined,
  }
}

const queryPreviewLimit = 48
const webSearchTools = ['web_search', 'tavily_search__search']
const webSourceLimit = 5
const credentialParameters = new Set([
  'access_token', 'api_key', 'apikey', 'auth', 'authorization', 'key', 'password', 'session', 'sessionid',
  'sig', 'signature', 'token', 'x-amz-credential', 'x-amz-signature', 'x-amz-security-token',
])

function webSearchRow(data: Record<string, unknown>): Pick<Activity, 'detail' | 'sources'> {
  const query = typeof data.query === 'string' ? data.query.trim() : ''
  const count = data.result_count
  const outcome = typeof count === 'number' && Number.isSafeInteger(count) && count >= 0
    ? count === 0 ? '未返回结果' : `返回 ${count} 条结果` : ''
  // 老的内置搜索只保存 URL。对历史和新数据都在创建可点击链接前复查地址。
  const rows: unknown[] = Array.isArray(data.sources) ? data.sources
    : Array.isArray(data.urls) ? data.urls.map(url => ({ url })) : []
  const sources: NonNullable<Activity['sources']> = []
  const seen = new Set<string>()
  for (const row of rows.slice(0, webSourceLimit)) {
    if (!row || typeof row !== 'object' || !('url' in row) || typeof row.url !== 'string' || row.url.length > 500) continue
    try {
      const url = new URL(row.url)
      if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || seen.has(url.href)
        || [...url.searchParams.keys()].some(key => credentialParameters.has(key.toLowerCase()))) continue
      seen.add(url.href)
      const title = 'title' in row && typeof row.title === 'string' ? row.title.trim() : ''
      sources.push({ url: url.href, title: title || url.host + (url.pathname === '/' ? '' : url.pathname) })
    } catch { continue }
  }
  const detail = [query ? `检索词「${query}」` : '', outcome].filter(Boolean).join(' · ')
  return { detail: detail || (sources.length ? undefined : '历史记录未保存搜索详情'), sources }
}

const meetingUnits: Record<string, string> = {
  tmeet__search_meetings: '会议', tmeet__list_meetings: '会议', tmeet__list_ended_meetings: '会议',
  tmeet__search_minutes: '纪要', tmeet__search_records: '录制记录', tmeet__get_short_summary: '滚动纪要',
}

const recordingTypes = new Map([
  ['minutes', '智能纪要'], ['todos', '会议待办'], ['transcript', '会议转写'],
  ['paragraphs', '转写段落'], ['timeline', '录制时间线'],
])

function meetingRange(data: Record<string, unknown>): string {
  const date = (value: unknown) => typeof value === 'string' && Number.isFinite(Date.parse(value))
    ? value.replace('T', ' ').replace(/:00(?=Z|[+-]\d\d:\d\d$)/u, '') : ''
  const start = date(data.start)
  const end = date(data.end)
  return start && end ? `${start} 至 ${end}` : start ? `从 ${start} 起` : end ? `截至 ${end}` : ''
}

function meetingDetail(call: ToolCall, data: Record<string, unknown>): string | undefined {
  const unit = meetingUnits[call.tool_name]
  const count = data.returned_count
  const result = unit && typeof count === 'number' && Number.isSafeInteger(count) && count >= 0
    ? count === 0 ? `本次未返回${unit}` : `本次返回 ${count} 条${unit}` : ''
  const type = call.tool_name === 'tmeet__get_record_content' && typeof data.content_type === 'string'
    ? recordingTypes.get(data.content_type) : undefined
  return [meetingRange(data), result, type].filter(Boolean).join(' · ') || undefined
}

const meetingWriteOutcomes = new Map([
  ['tmeet__create_meeting', { status: 'created', label: '会议已预约' }],
  ['tmeet__update_meeting', { status: 'updated', label: '会议已改期' }],
  ['tmeet__cancel_meeting', { status: 'cancelled', label: '会议已取消' }],
])
const meetingInviteHosts = new Set(['meeting.tencent.com', 'wemeet.qq.com'])
const meetingInviteLengthLimit = 500

function safeMeetingInvite(value: unknown): string | undefined {
  if (typeof value !== 'string' || value.length > meetingInviteLengthLimit || !/^https:\/\//iu.test(value)
    || /[\s\\]/u.test(value) || [...value].some(char => char.charCodeAt(0) < 32)) return
  try {
    const url = new URL(value)
    // 审计记录里的外部地址也可能来自上游响应，跳转前按腾讯会议域名复核。
    if (url.protocol === 'https:' && meetingInviteHosts.has(url.hostname) && !url.username && !url.password && !url.port) {
      return url.href
    }
  } catch { return }
}

function meetingWriteRow(data: Record<string, unknown>, outcome: { status: string; label: string }): Pick<Activity, 'detail' | 'meetingInvite'> {
  if (data.status !== outcome.status) return { detail: '未保存结果摘要' }
  const code = typeof data.meeting_code === 'string' && /^\d{1,20}$/u.test(data.meeting_code)
    ? `会议号 ${data.meeting_code}` : ''
  return {
    detail: [outcome.label, code, meetingRange(data)].filter(Boolean).join(' · '),
    meetingInvite: outcome.status === 'cancelled' ? undefined : safeMeetingInvite(data.join_url),
  }
}

function countLabel(value: unknown, format: (count: number) => string): string {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? format(value) : ''
}

function resultKindDetail(data: Record<string, unknown>): string {
  switch (data.result_kind) {
    case 'list':
      return countLabel(data.returned_count, count => count ? `返回 ${count} 项` : '本次返回空列表')
    case 'object': return '收到结构化结果'
    case 'text': return '收到文本结果'
    case 'empty': return '未返回内容'
    case 'value': return '收到结果'
    default: return ''
  }
}

function connectorDetail(tool: string, data: Record<string, unknown>): string {
  const parts: string[] = []
  const returned = (unit: string, name: string) =>
    countLabel(data.returned_count, count => count ? `返回 ${count} ${unit}${name}` : `未返回${name}`)
  switch (tool) {
    case 'rss__recent':
      parts.push(countLabel(data.hours, hours => `最近 ${hours} 小时`), returned('篇', '文章'))
      if (data.status === 'partial') {
        parts.push(countLabel(data.failed_feed_count, count => count ? `${count} 个订阅源读取失败` : '')
          || '部分订阅源读取失败')
      }
      if (data.truncated === true) parts.push('仅返回部分匹配文章')
      break
    case 'qq_mail__search_messages':
      if (data.unread_only === true) parts.push('仅搜索未读邮件')
      parts.push(countLabel(data.matched_count, count => `匹配 ${count} 封邮件`), returned('封', '邮件'))
      break
    case 'qq_mail__read_message':
      parts.push(countLabel(data.attachment_count, count => `附件 ${count} 个`))
      if (data.truncated === true) parts.push('仅返回部分正文')
      break
    case 'qq_mail__send_message':
    case 'qq_mail__reply_message':
      if (data.status === 'accepted') {
        parts.push('发信服务器已接受', countLabel(data.recipient_count, count => `${count} 位收件人`))
      }
      break
    case 'ima__search_knowledge_base':
    case 'ima__get_addable_knowledge_base_list':
    case 'ima__search_knowledge':
    case 'ima__search_note': {
      const note = tool === 'ima__search_note'
      if (note && typeof data.by_title === 'boolean') parts.push(data.by_title ? '按标题搜索' : '按正文搜索')
      const knowledgeBases = ['ima__search_knowledge_base', 'ima__get_addable_knowledge_base_list']
      parts.push(returned('条', note ? '笔记' : knowledgeBases.includes(tool) ? '知识库' : '条目'))
      if (data.truncated === true || data.has_more === true) parts.push('还有更多匹配结果')
      break
    }
    case 'ima__get_doc_content':
      if (typeof data.truncated === 'boolean') parts.push(data.truncated ? '仅返回部分正文' : '已返回笔记正文')
      break
    case 'ima__get_knowledge_list':
      parts.push(returned('个', '文件夹'))
      if (data.has_more === true) parts.push('还有更多目录内容')
      break
    case 'ima__create_note':
      if (data.status === 'note_created') parts.push('笔记已创建')
      break
    case 'ima__import_knowledge':
      if (data.status === 'knowledge_imported') parts.push('已添加到目标知识库')
      if (data.status === 'note_created_only') parts.push('笔记已创建，入库未完成')
      if (data.status === 'import_outcome_unknown') parts.push('笔记已创建，请先在 ima 核对入库结果')
      break
    case 'tencent_news__search':
    case 'tencent_news__hot':
      if (tool === 'tencent_news__search' && typeof data.query === 'string' && data.query) parts.push(`检索词「${data.query}」`)
      if (tool === 'tencent_news__hot' && typeof data.channel === 'string' && data.channel) parts.push(`频道「${data.channel}」`)
      parts.push(returned('条', '新闻') || resultKindDetail(data))
      break
    case 'fund_market__etf_quote':
    case 'fund_market__fund_nav':
    case 'fund_market__fund_estimate':
      if (data.status === 'unavailable') parts.push('本次暂无数据')
      if (data.status === 'available') parts.push('已返回数据')
      if (typeof data.as_of === 'string' && Number.isFinite(Date.parse(data.as_of))) {
        parts.push(`数据时间 ${data.as_of.replace('T', ' ')}`)
      }
      break
    case 'yangjibao__list_holdings':
    case 'yangjibao__get_portfolio':
      parts.push(countLabel(data.fund_count, count => count ? `返回 ${count} 只基金` : '未返回基金持仓'))
      break
    default:
      parts.push(resultKindDetail(data))
  }
  return parts.filter(Boolean).join(' · ') || '未保存结果摘要'
}

function connectorDuration(call: ToolCall): string | undefined {
  if ((!call.tool_name.includes('__') && !webSearchTools.includes(call.tool_name)) || !call.finished_at) return
  const elapsed = Date.parse(call.finished_at) - Date.parse(call.created_at)
  if (!Number.isFinite(elapsed) || elapsed < 0) return
  return elapsed < 1000 ? '不足 1 秒' : `${Math.round(elapsed / 100) / 10} 秒`
}

function searchRow(call: ToolCall, data: Record<string, unknown>): Pick<Activity, 'title' | 'detail'> {
  // 新记录只展示这次读取仍可访问的文件。历史版本缺少摘录字段时才兼容审计中的文件名。
  const chunks = call.source_chunks ?? (Array.isArray(data.chunks) ? data.chunks : [])
  const names = [...new Set<string>(chunks.flatMap(chunk => typeof chunk?.document_name === 'string' ? [chunk.document_name] : []))]
  const query = call.source_chunks?.length && typeof data.query === 'string'
    ? Array.from(data.query.trim().replace(/\s+/gu, ' ')) : []
  const preview = query.slice(0, queryPreviewLimit).join('') + (query.length > queryPreviewLimit ? '…' : '')
  const search = preview ? '检索词「' + preview + '」' : '知识库检索'
  const documents = names.slice(0, 2).map(name => '《' + name + '》').join('、')
  const title = call.tool_name === 'auto_knowledge_retrieval'
    ? [activityLabel(call), documents].filter(Boolean).join(' · ')
    : documents ? '已查阅' + documents : '已检索知识库'
  return {
    title,
    detail: chunks.length ? search + ' · 命中 ' + chunks.length + ' 条来源' : '没有可展示的引用来源',
  }
}

function completedRow(call: ToolCall, data: Record<string, unknown>): Partial<Activity> {
  const meetingWrite = meetingWriteOutcomes.get(call.tool_name)
  if (meetingWrite) return meetingWriteRow(data, meetingWrite)
  if (call.tool_name.startsWith('tmeet__')) return { detail: meetingDetail(call, data) ?? '未保存结果摘要' }
  if (webSearchTools.includes(call.tool_name)) return webSearchRow(data)
  if (call.tool_name.includes('__')) return { detail: connectorDetail(call.tool_name, data) }
  switch (call.tool_name) {
    case 'report_progress':
      return typeof data.message === 'string' ? { title: data.message } : {}
    case 'search_knowledge_base':
    case 'auto_knowledge_retrieval':
      return searchRow(call, data)
    case 'create_deliverable':
      return { title: typeof data.name === 'string' ? '已生成《' + data.name + '》' : '已生成可下载文件' }
    case 'create_scheduled_task':
    case 'update_scheduled_task':
      return { detail: data.schedule_deleted === true ? '任务后来已删除' : [data.name, data.cron ?? data.cron_expression].filter(v => typeof v === 'string').join(' · ') }
    case 'load_skill':
      return { title: '已加载技能', detail: [data.key, typeof data.version === 'number' ? 'v' + data.version : ''].filter(v => typeof v === 'string' && v).join(' · ') }
    case 'get_my_run_stats':
      if (typeof data.days === 'number' && typeof data.total === 'number') {
        const counts = data.counts as Record<string, unknown> | undefined
        const states: Record<string, string> = { pending: '等待生成', running: '正在生成', completed: '已完成', failed: '失败', cancelled: '已停止' }
        const parts = Object.entries(states).filter(([key]) => counts && typeof counts[key] === 'number' && Number(counts[key]) > 0)
          .map(([key, label]) => label + ' ' + String(counts?.[key]))
        return { title: '已查询运行统计', detail: '最近 ' + data.days + ' 天，共 ' + data.total + ' 次运行（包含本次）。' + parts.join(' · ') }
      }
      return {}
    case 'list_knowledge_bases': {
      const names = Array.isArray(data.names) ? data.names.filter(v => typeof v === 'string') : []
      const count = typeof data.count === 'number' ? data.count : names.length
      return { title: '已查看知识库目录', detail: [count + ' 个知识库', names.slice(0, 3).join('、')].filter(Boolean).join(' · ') }
    }
    case 'update_plan': return { title: '已更新工作计划' }
    case 'delegate_agent': return { title: '已完成子任务', detail: typeof data.title === 'string' ? data.title : undefined }
    case 'read_web_page': return { title: '已读取网页', detail: typeof data.url === 'string' ? data.url : undefined }
    case 'read_browser_result': {
      const environment = data.mode === 'local' ? '本地浏览器' : '云端浏览器'
      const rows = typeof data.row_count === 'number' ? data.row_count : 0
      return { title: '已读取浏览器结果', detail: `${environment} · ${rows} 条数据` }
    }
    case 'github_read_file': return { title: '已读取源码文件', detail: typeof data.path === 'string' ? data.path : undefined }
    default: return {}
  }
}

export function timelineRows(runs: TimelineRun[], calls: Record<string, ToolCall[]>): Activity[] {
  const rows: Activity[] = []
  const received = new Set<string>()
  for (const run of runs) {
    for (const file of run.attachments ?? []) {
      if (received.has(file.id)) continue
      received.add(file.id)
      rows.push({ id: 'received-' + file.id, icon: 'attachment', title: '已收到《' + file.filename + '》' })
    }
    // 服务端按创建时间和 ID 排序。接续父轮在子轮之前，用户的答复位于对应父轮末尾。
    for (const call of calls[run.runId] ?? []) {
      const data = auditData(call)
      // 来源撤权后服务端会清除进展正文，应同步移除该条摘要。
      if (call.tool_name === 'report_progress' && call.status === 'completed' && (typeof data.message !== 'string' || !data.message.trim())) continue
      if (call.tool_name === 'model_request' && !['failed', 'cancelled'].includes(call.status) && !data.next_retry_at) continue
      if (call.tool_name === 'ask_user' && call.status === 'completed' && run.clarification) continue
      if (call.tool_name === 'delegate_tasks' && call.status === 'completed') continue
      const icon: ActivityIcon = ['failed', 'denied', 'expired', 'cancelled'].includes(call.status) ? 'warning'
        : call.tool_name === 'report_progress' ? 'notice' : call.tool_name === 'ask_user' ? 'question'
          : ['search_knowledge_base', 'auto_knowledge_retrieval', ...webSearchTools].includes(call.tool_name) ? 'search'
            : call.status === 'completed' ? 'check' : 'work'
      rows.push({
        id: call.id, icon, title: activityLabel(call), call, duration: connectorDuration(call),
        ...(call.status === 'completed' ? completedRow(call, data) : {}),
      })
    }
    if (run.clarification) rows.push(clarificationRow(run.clarification))
  }
  return rows
}
