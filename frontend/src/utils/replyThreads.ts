import type { Clarification, Message } from '../api/chat'
import type { ChatAttachment } from '../api/chatAttachments'

export interface PreviousReply {
  runId: string
  clarification: Clarification
  attachments: ChatAttachment[]
  startedAt?: string | null
  finishedAt?: string | null
}

export interface ReplyEntry {
  message: Message
  priorRuns: PreviousReply[]
  inputAttachments: ChatAttachment[]
  activityContinues: boolean
}

export function buildReplyEntries(messages: Message[]): ReplyEntry[] {
  const bySequence = new Map(messages.map(message => [message.sequence, message]))
  const answers = new Map(messages.filter(message => message.role === 'assistant' && message.run_id)
    .map(message => [message.run_id!, message]))
  const entries = new Map<string, ReplyEntry>()
  const hidden = new Set<string>()

  for (const message of messages) {
    const input = bySequence.get(message.execution?.input_sequence ?? -1)
    const validInput = input?.role === 'user' && input.conversation_id === message.conversation_id
      && input.sequence < message.sequence ? input : undefined
    const entry: ReplyEntry = { message, priorRuns: [], inputAttachments: validInput?.attachments ?? [], activityContinues: false }
    entries.set(message.id, entry)
    if (!validInput || !message.execution?.continued_from) continue

    const parent = answers.get(message.execution.continued_from)
    const previous = parent && entries.get(parent.id)
    const card = parent?.clarification
    if (!parent?.run_id || !previous || !card || card.status !== 'answered' || card.id !== parent.run_id
      || parent.conversation_id !== message.conversation_id || parent.sequence >= validInput.sequence) continue

    // 服务端引用的已回答问题才归入同一个过程。换题、分页缺页及旧记录继续原样显示。
    entry.priorRuns = [...previous.priorRuns, {
      runId: parent.run_id, clarification: card, attachments: previous.inputAttachments,
      startedAt: parent.execution?.started_at, finishedAt: parent.execution?.finished_at,
    }]
    previous.activityContinues = true
    if (!card.browser_task_id && (!parent.content.trim() || parent.content.trim() === card.question)
      && !parent.attachments?.length && !parent.reports?.length) {
      hidden.add(parent.id)
    }
    const previouslyAttached = new Set(entry.priorRuns.flatMap(run => run.attachments.map(file => file.id)))
    entry.inputAttachments = entry.inputAttachments.filter(file => !previouslyAttached.has(file.id))
    // 补件和独立留言仍要作为用户消息呈现，只有完全等价于卡片答案的重复文字才收起。
    const answerText = [...card.selected_options, card.answer_text].filter(Boolean).join('\n')
    if (!entry.inputAttachments.length && validInput.content.trim() === answerText.trim()) hidden.add(validInput.id)
  }
  return [...entries.values()].filter(entry => !hidden.has(entry.message.id))
}
