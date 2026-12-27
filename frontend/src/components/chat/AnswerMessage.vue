<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { ClarificationAnswer, Message, Run } from '../../api/chat'
import { chatAttachmentUrl, isAttachmentImage, type ChatAttachment } from '../../api/chatAttachments'
import MarkdownBody from '../MarkdownBody.vue'
import ToolCallList from '../ToolCallList.vue'
import ChatFileCard from './ChatFileCard.vue'
import ChatReportCard from './ChatReportCard.vue'
import BrowserTaskCard from './BrowserTaskCard.vue'
import ClarificationCard from './ClarificationCard.vue'
import type { SourceChunk } from './ChunkSourceCard.vue'
import type { PreviousReply } from '../../utils/replyThreads'

const props = defineProps<{
  message: Message
  priorRuns?: PreviousReply[]
  inputAttachments?: ChatAttachment[]
  activityContinues?: boolean
  run?: Run
  statusLabel?: string
  followUpDisabled: boolean
  clarificationDisabled?: boolean
  hasWork?: boolean
  canRegenerate?: boolean
  regenerateDisabled?: boolean
  reuseFilesDisabled: boolean
  draftFileIds: ReadonlySet<string>
}>()
const emit = defineEmits<{
  sources: [chunks: SourceChunk[], index: number | null, trigger: HTMLElement]
  followUp: []
  memory: []
  regenerate: []
  answer: [value: ClarificationAnswer]
  reuseFile: [file: ChatAttachment]
}>()
const chunks = ref<SourceChunk[]>([])
const hasInlineCitation = computed(() => /\[[1-9]\d*\]/.test(props.message.content))
const indices = computed(() => chunks.value.map(chunk => chunk.index))
const copyStatus = ref('')
const terminal = computed(() => props.message.status !== 'streaming')
const memoryLabel = computed(() => {
  const refs = props.message.memory_refs
  if (!refs?.length) return props.message.memory_skipped ? '本次未用记忆' : ''
  const scope = refs.every(ref => ref.scope === 'project') ? '项目'
    : refs.every(ref => ref.scope === 'personal') ? '个人' : ''
  return '已用' + scope + '记忆 · ' + refs.length
})
const answerContent = computed(() => props.message.content.trim() === props.message.clarification?.question
  ? '' : props.message.content)
const timestamp = computed(() => Date.parse(props.message.created_at ?? ''))
const time = computed(() => Number.isFinite(timestamp.value)
  ? new Date(timestamp.value).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }) : '')
const status = computed(() => {
  const label = props.message.clarification?.status === 'pending'
    ? (props.message.clarification.browser_task_id ? '等待浏览器任务' : '等待补充')
    : props.statusLabel || (props.message.status === 'completed' ? '已完成'
    : props.message.status === 'interrupted' ? '未完成' : '正在处理')
  const elapsed = [...(props.priorRuns ?? []), {
    startedAt: props.message.execution?.started_at ?? props.run?.started_at,
    finishedAt: props.message.execution?.finished_at ?? props.run?.finished_at,
  }].map(run => Date.parse(run.finishedAt ?? '') - Date.parse(run.startedAt ?? ''))
  // 连续询问只累计各轮实际执行耗时，用户考虑答案的时间不计入。
  if (!elapsed.every(value => Number.isFinite(value) && value >= 0) || label !== '已完成') return label
  const seconds = Math.round(elapsed.reduce((sum, value) => sum + value, 0) / 1000)
  return seconds < 60 ? '用时 ' + seconds + ' 秒' : '用时 ' + Math.floor(seconds / 60) + ' 分 ' + seconds % 60 + ' 秒'
})

function openSources(cited: number[], index: number | null, trigger: HTMLElement): void {
  const byIndex = new Map(chunks.value.map(chunk => [chunk.index, chunk]))
  const sources = cited.flatMap(number => byIndex.get(number) ?? [])
  if (sources.length) emit('sources', sources, index, trigger)
}

async function copy(): Promise<void> {
  try {
    await navigator.clipboard.writeText(props.message.content)
    copyStatus.value = '已复制'
  } catch {
    copyStatus.value = '无法复制，请手动选中正文'
  }
}

watch(() => props.message.run_id, () => { chunks.value = [] })
</script>

<template>
  <header class="answer-message__heading">
    <span
      class="answer-message__avatar"
      aria-hidden="true"
    ><i /><i /><i /></span>
    <strong>{{ message.agent_name || '序列助手' }}</strong>
    <button
      v-if="memoryLabel"
      type="button"
      class="answer-message__memory"
      title="查看本次提供给模型的记忆，调整下次提问"
      aria-haspopup="dialog"
      @click="emit('memory')"
    >
      {{ memoryLabel }} <span aria-hidden="true">›</span>
    </button>
    <span
      v-if="message.regenerated_from"
      class="answer-message__model"
    >仅重答，未重新执行工具</span>
  </header>
  <div
    v-if="message.run_id && (!activityContinues || hasInlineCitation)"
    :hidden="activityContinues"
  >
    <ToolCallList
      :key="message.run_id"
      :run-id="message.run_id"
      :message-status="message.status"
      :has-activity="message.execution?.has_activity"
      :prior-runs="priorRuns"
      :input-attachments="inputAttachments"
      :clarification="message.clarification"
      :summary="status"
      :has-work="hasWork"
      :preload="Boolean(run) || hasInlineCitation"
      @auto-chunks="chunks = $event"
    >
      <slot name="work-progress" />
    </ToolCallList>
  </div>
  <slot
    v-if="!message.run_id || activityContinues"
    name="work-progress"
  />
  <p
    v-if="message.status === 'interrupted'"
    class="answer-message__notice"
  >
    {{ message.content ? (status === '未完成' ? '' : status + ' · ') + '部分回答 · 未完成' : status }}
  </p>
  <MarkdownBody
    v-if="answerContent || !terminal || (!message.clarification && !message.attachments?.length && !message.reports?.length)"
    class="chat__body answer-message__body"
    :content="answerContent || (terminal ? '本次未生成正文' : '正在处理…')"
    :citation-indices="indices"
    :can-copy-code="terminal"
    enhance-blocks
    @cite="(index, trigger, cited) => openSources(cited, index, trigger)"
  >
    <template #after="{ cited }">
      <ul
        v-if="cited.length"
        class="answer-message__sources"
        :aria-label="'查看 ' + cited.length + ' 条引用'"
      >
        <li
          v-for="chunk in chunks.filter(source => cited.includes(source.index))"
          :key="chunk.index"
        >
          <button
            type="button"
            @click="openSources(cited, chunk.index, $event.currentTarget as HTMLElement)"
          >
            [{{ chunk.index }}] {{ chunk.document_name }}
          </button>
        </li>
      </ul>
    </template>
  </MarkdownBody>
  <BrowserTaskCard
    v-if="message.clarification?.browser_task_id"
    :id="'work-action-' + message.id"
    :key="message.clarification.browser_task_id"
    tabindex="-1"
    :task-id="message.clarification.browser_task_id"
    :question-id="message.clarification.id"
    :pending="message.clarification.status === 'pending'"
    :disabled="clarificationDisabled"
    @answer="emit('answer', $event)"
  />
  <ClarificationCard
    v-else-if="message.clarification && !activityContinues"
    :id="'work-action-' + message.id"
    :key="message.clarification.id"
    tabindex="-1"
    :question="message.clarification"
    :disabled="clarificationDisabled"
    @answer="emit('answer', $event)"
  />
  <ChatReportCard
    v-for="report in message.reports"
    :key="report.id"
    :conversation-id="message.conversation_id"
    :report-ref="report"
  />
  <section
    v-if="message.attachments?.length"
    class="answer-message__files"
    :aria-labelledby="'generated-files-' + message.id"
  >
    <h3 :id="'generated-files-' + message.id">
      生成的文件
    </h3>
    <ChatFileCard
      v-for="item in message.attachments"
      :key="item.id"
      :filename="item.filename"
      :size="item.size_bytes"
      :preview="isAttachmentImage(item.media_type) ? chatAttachmentUrl(message.conversation_id, item.id) : undefined"
      :download="chatAttachmentUrl(message.conversation_id, item.id, true)"
      :note="item.text_truncated ? '已读取部分文字' : !item.text_available && !isAttachmentImage(item.media_type) ? '未提取到文字' : undefined"
      show-download-action
    >
      <RouterLink :to="'/materials/' + item.id">查看材料</RouterLink>
      <button
        type="button"
        :disabled="reuseFilesDisabled || draftFileIds.has(item.id)"
        :aria-label="'再次附加 ' + item.filename"
        @click="emit('reuseFile', item)"
      >
        再次附加
      </button>
    </ChatFileCard>
  </section>
  <footer
    v-if="terminal"
    class="answer-message__footer"
  >
    <button
      v-if="answerContent"
      type="button"
      aria-label="复制回答"
      title="复制回答"
      @click="copy"
    >
      <svg
        viewBox="0 0 24 24"
        aria-hidden="true"
      ><rect
        x="8"
        y="8"
        width="13"
        height="13"
        rx="3"
      /><path d="M4 16a2 2 0 0 1-1-2V6a3 3 0 0 1 3-3h8a2 2 0 0 1 2 1" /></svg>
    </button>
    <button
      v-if="canRegenerate && terminal && !activityContinues"
      type="button"
      aria-label="重新生成"
      title="根据原问题和回答重新生成，不重新调用工具"
      :disabled="regenerateDisabled"
      @click="emit('regenerate')"
    >
      <svg
        viewBox="0 0 24 24"
        aria-hidden="true"
      ><path d="M20 10a8 8 0 0 0-14-3l-2 3m0-6v6h6M4 14a8 8 0 0 0 14 3l2-3m0 6v-6h-6" /></svg>
    </button>
    <button
      v-if="answerContent || message.reports?.length"
      type="button"
      :disabled="followUpDisabled"
      @click="emit('followUp')"
    >
      <svg
        viewBox="0 0 24 24"
        aria-hidden="true"
      ><path d="m10 6-6 6 6 6M4 12h10q6 0 6 7" /></svg>
      <span>基于此回答追问</span>
    </button>
    <slot name="actions" />
    <details v-if="message.run_id">
      <summary>更多</summary>
      <div class="answer-message__run-id">
        <div v-if="message.model || run?.model">
          模型 {{ message.model || run?.model }}
        </div>
        运行编号 <code>{{ message.run_id }}</code>
      </div>
    </details>
    <span class="answer-message__meta">
      <time
        v-if="time"
        :datetime="message.created_at"
      >{{ time }}</time>
    </span>
    <span
      v-if="copyStatus"
      class="answer-message__feedback"
      role="status"
    >{{ copyStatus }}</span>
  </footer>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.answer-message {
  &__heading { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 8px; color: $ink; font-size: 14px; }
  &__heading strong { overflow-wrap: anywhere; font-weight: 600; }
  &__memory {
    display: inline-flex; align-items: center; gap: 5px; padding: 3px 7px; min-height: 26px; border: 0;
    border-radius: 8px; color: $muted; background: transparent; font-size: 12px; cursor: pointer;
    &:hover, &:focus-visible { color: $ink; background: $sidebar; }
    span { font-size: 16px; line-height: 1; }
  }
  &__model { color: $muted; font-size: 12px; overflow-wrap: anywhere; }
  &__avatar { display: grid; align-content: center; gap: 2px; width: 24px; height: 24px; }
  &__avatar i { width: 12px; height: 4px; background: $green; }
  &__avatar i:first-child { margin-left: 9px; }
  &__avatar i:nth-child(2) { margin-left: 5px; }
  &__body.markdown-body {
    font-size: clamp(15px, 1.2vw, 16px); line-height: 1.8;
    :deep(h1), :deep(h2) { font-size: clamp(19px, 2.1vw, 23px); font-weight: 600; margin-block: 24px 10px; }
    :deep(h3) { font-weight: 600; font-size: 17px; }
    :deep(> :first-child), :deep(.markdown-body__fragment:first-child > :first-child) { margin-block-start: 0; }
    :deep(p) { margin-bottom: 14px; }
    :deep(p:last-child) { margin-bottom: 0; }
    :deep(li) { margin: 6px 0; }
    :deep(:not(pre) > code) { font-size: .88em; padding: 2px 5px; border-radius: 5px; }
  }
  &__notice { margin: 0 0 8px; color: $log-warning; font-size: 12px; }
  &__sources { display: flex; flex-wrap: wrap; gap: 4px 14px; padding: 0; margin: 8px 0 0; list-style: none; }
  &__sources button { border: 0; padding: 4px 0; background: transparent; color: $green; font-size: 13px; text-align: start; overflow-wrap: anywhere; }
  &__sources button:hover { text-decoration: underline; }
  &__files { display: grid; gap: 6px; min-width: 0; margin-top: 14px; }
  &__files h3 { margin: 0; color: $ink; font-size: 13px; font-weight: 600; }
  &__footer { display: flex; align-items: center; flex-wrap: wrap; gap: 4px; margin: 10px 0 0 -6px; color: $muted; font-size: 13px; }
  &__footer :is(button, summary) { display: inline-flex; align-items: center; gap: 4px; min-height: 32px; border: 0; border-radius: 8px; padding: 4px 7px; background: none; color: inherit; font: inherit; }
  &__footer :is(button:not(:disabled), summary):hover { background: $sidebar; color: $ink; }
  &__footer svg { width: 17px; height: 17px; stroke: currentColor; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; fill: none; }
  &__footer details[open] { flex: 1 1 100%; }
  &__footer details[open] summary { color: $ink; }
  &__run-id { padding: 5px 8px; font-size: 12px; }
  &__footer button:disabled { color: $muted; opacity: 0.65; }
  &__footer summary { cursor: pointer; }
  &__meta { margin-inline-start: auto; display: flex; flex-wrap: wrap; gap: 4px 10px; overflow-wrap: anywhere; }
  &__run-id, &__feedback { overflow-wrap: anywhere; }
  &__feedback { flex-basis: 100%; }
}
</style>
