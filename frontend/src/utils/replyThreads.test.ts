import { expect, it } from 'vitest'
import type { Clarification, Message } from '../api/chat'
import { buildReplyEntries } from './replyThreads'

function input(sequence: number, content: string): Message {
  return { id: 'm' + sequence, conversation_id: 'a', run_id: null, sequence, role: 'user', content, status: 'completed' }
}

function answer(sequence: number, content: string, parent: string | null, clarification?: Clarification): Message {
  return {
    ...input(sequence, content), run_id: 'r' + sequence, role: 'assistant', clarification,
    execution: { input_sequence: sequence - 1, continued_from: parent, started_at: null, finished_at: null, has_activity: !!clarification },
  }
}

function confirmed(sequence: number, question: string, text: string): Clarification {
  return { id: 'r' + sequence, question, mode: 'text', options: [], selected_options: [], answer_text: text, status: 'answered' }
}

const file = { id: 'f1', filename: '通知.txt', media_type: 'text/plain', size_bytes: 50, text_available: true, text_truncated: false }
const otherFile = { ...file, id: 'f2', filename: '附件.txt' }
const first = { ...input(1, '修订通知'), attachments: [file] }
const scope = answer(2, '发给谁？', null, confirmed(2, '发给谁？', '总部'))
const reply = { ...input(3, '总部'), attachments: [file] }

it('连续询问按运行依赖排序，已提交的选择和补充始终跟随各自的原话', () => {
  const date = answer(4, '何时发送？', 'r2', confirmed(4, '何时发送？', '明天'))
  const finish = answer(6, '这是改好的通知。', 'r4')
  const entries = buildReplyEntries([first, scope, reply, date, input(5, '明天'), finish])
  expect(entries.map(entry => entry.message.id)).toEqual(['m1', 'm6'])
  expect(entries[1]!.priorRuns.map(step => [step.runId, step.clarification.question, step.clarification.answer_text]))
    .toEqual([['r2', '发给谁？', '总部'], ['r4', '何时发送？', '明天']])
  expect(entries[1]!.priorRuns.map(step => step.attachments)).toEqual([[file], []])
})

it('接续取消时保留先前的实质正文、新提交的材料以及最后的中断记录', () => {
  const previous = { ...scope, content: '通知的标题已修正。', reports: [{ id: 'report1', title: '修改记录' }] }
  const submission = { ...reply, attachments: [file, otherFile] }
  const stopped = { ...answer(4, '已修正标题。', 'r2'), status: 'interrupted' }
  const entries = buildReplyEntries([first, previous, submission, stopped])
  expect(entries.map(entry => entry.message.id)).toEqual(['m1', 'm2', 'm3', 'm4'])
  expect(entries[1]!.activityContinues).toBe(true)
  expect(entries[3]!.priorRuns[0]?.attachments).toEqual([file])
  expect(entries[3]!.inputAttachments).toEqual([otherFile])
})

it('换题、缺页、已结束的卡片或另一会话的引用不能把新消息并入旧询问', () => {
  const newTopic = answer(4, '一般回答。', null)
  const continued = answer(4, '接续回答。', 'r2')
  for (const messages of [
    [first, scope, reply, newTopic],
    [first, scope, reply, { ...continued, execution: undefined }],
    [first, scope, continued],
    [first, { ...scope, conversation_id: 'other' }, reply, continued],
    [first, { ...scope, clarification: { ...scope.clarification!, status: 'dismissed' as const } }, reply, continued],
  ]) {
    const entries = buildReplyEntries(messages)
    expect(entries.map(entry => entry.message.id)).toEqual(messages.map(message => message.id))
    expect(entries.every(entry => !entry.priorRuns.length && !entry.activityContinues)).toBe(true)
  }
  const customInput = input(3, '保留这条独立说明')
  expect(buildReplyEntries([first, scope, customInput, continued]).map(entry => entry.message.id)).toContain(customInput.id)
})
