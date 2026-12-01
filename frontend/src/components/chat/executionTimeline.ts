import type { Clarification } from '../../api/chat'
import type { ChatAttachment } from '../../api/chatAttachments'
import type { ToolCall } from '../../api/tools'
import { authoringAction } from './authoringTools'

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
  call?: ToolCall
}

const labels: Record<string, string> = {
  get_my_run_stats: '查询运行统计', search_knowledge_base: '检索知识库', auto_knowledge_retrieval: '自动检索知识库',
  list_knowledge_bases: '查看知识库目录', inspect_analysis_data: '检查报表数据', run_python_analysis: '生成分析报表',
  read_web_page: '读取网页', web_search: '搜索网页', github_list_files: '浏览源码目录', github_read_file: '读取源码文件',
  load_skill: '加载技能', search_uploaded_materials: '查找个人材料', read_uploaded_material: '读取个人材料',
  list_scheduled_tasks: '查询定时任务', get_scheduled_task: '读取定时任务', update_plan: '更新工作计划',
  delegate_tasks: '分派子任务', delegate_agent: '执行子任务', ask_user: '询问用户', report_progress: '更新进展',
  model_request: '请求模型',
}
export function activityLabel(call: ToolCall): string {
  return authoringAction(call.tool_name) ?? labels[call.tool_name] ?? (call.tool_name.includes('__') ? '调用连接器' : '执行工具')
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

function searchRow(call: ToolCall, data: Record<string, unknown>): Pick<Activity, 'title' | 'detail'> {
  // 新记录只展示这次读取仍可访问的文件。历史版本缺少摘录字段时才兼容审计中的文件名。
  const chunks = call.source_chunks ?? (Array.isArray(data.chunks) ? data.chunks : [])
  const names = [...new Set<string>(chunks.flatMap(chunk => typeof chunk?.document_name === 'string' ? [chunk.document_name] : []))]
  const query = call.source_chunks?.length && typeof data.query === 'string'
    ? Array.from(data.query.trim().replace(/\s+/gu, ' ')) : []
  const preview = query.slice(0, queryPreviewLimit).join('') + (query.length > queryPreviewLimit ? '…' : '')
  const search = preview ? '检索词「' + preview + '」' : '知识库检索'
  return {
    title: names.length ? '已查阅' + names.slice(0, 2).map(name => '《' + name + '》').join('、') : '已检索知识库',
    detail: chunks.length ? search + ' · 命中 ' + chunks.length + ' 条来源' : '没有可展示的引用来源',
  }
}

function completedRow(call: ToolCall, data: Record<string, unknown>): Partial<Activity> {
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
          : ['search_knowledge_base', 'auto_knowledge_retrieval', 'web_search'].includes(call.tool_name) ? 'search'
            : call.status === 'completed' ? 'check' : 'work'
      rows.push({ id: call.id, icon, title: activityLabel(call), call, ...(call.status === 'completed' ? completedRow(call, data) : {}) })
    }
    if (run.clarification) rows.push(clarificationRow(run.clarification))
  }
  return rows
}
