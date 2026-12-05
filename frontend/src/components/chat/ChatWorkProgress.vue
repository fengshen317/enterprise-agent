<script setup lang="ts">
import { computed } from 'vue'
import { chatWorkStatuses, chatWorkStepStatuses, type ChatWork } from '../../api/chatWork'

const props = defineProps<{
  task: ChatWork
  selected: boolean
  hasActionCard: boolean
  retrying: boolean
  retryDisabled: boolean
}>()
const emit = defineEmits<{ retry: []; locate: [] }>()
const complete = computed(() => props.task.steps.filter(step => step.status === 'completed').length)
const steps = computed(() => props.task.steps.map(step => ({
  ...step, href: sourceHref(step.source_url), elapsed: elapsedBetween(step.started_at, step.finished_at),
})))

function elapsedBetween(started: string | null, finished: string | null): string {
  if (!started || !finished) return ''
  const seconds = Math.round((Date.parse(finished) - Date.parse(started)) / 1_000)
  if (!Number.isFinite(seconds) || seconds < 0) return ''
  if (seconds === 0) return '历时不到 1 秒'
  if (seconds < 60) return '历时 ' + seconds + ' 秒'
  return '历时 ' + Math.floor(seconds / 60) + ' 分 ' + seconds % 60 + ' 秒'
}

function sourceHref(value: string | null): string | undefined {
  if (!value) return
  try {
    const url = new URL(value)
    if (['https:', 'http:'].includes(url.protocol) && !url.username && !url.password) return url.href
  } catch { /* 服务端的非网页来源仍可作为文字展示。 */ }
}
</script>

<template>
  <details
    class="chat-work-progress"
    :class="{ 'chat-work-progress--selected': selected }"
    :open="selected || undefined"
  >
    <summary
      :id="'work-progress-' + task.id"
      class="chat-work-progress__summary"
    >
      <strong>任务进度</strong>
      <span
        v-if="task.steps.length"
        class="chat-work-progress__count"
      >{{ complete }} / {{ task.steps.length }} 步已完成</span>
      <span
        class="chat-work-progress__status"
        :class="'chat-work-progress__status--' + task.status"
      >{{ chatWorkStatuses[task.status] }}</span>
    </summary>
    <div class="chat-work-progress__body">
      <p
        v-if="task.reason"
        class="chat-work-progress__reason"
      >
        {{ task.reason }}
      </p>
      <ol
        v-if="task.steps.length"
        class="chat-work-progress__steps"
        aria-label="任务步骤"
      >
        <li
          v-for="step in steps"
          :key="step.id"
          class="chat-work-progress__step"
          :class="'chat-work-progress__step--' + step.status"
        >
          <div class="chat-work-progress__heading">
            <strong>{{ step.title }}</strong>
            <span>{{ chatWorkStepStatuses[step.status] }}</span>
            <span v-if="step.elapsed">{{ step.elapsed }}</span>
          </div>
          <p v-if="step.detail">
            {{ step.detail }}
          </p>
          <dl v-if="step.facts.length">
            <div
              v-for="(fact, index) in step.facts"
              :key="index"
            >
              <dt>{{ fact.label }}</dt>
              <dd>{{ fact.value }}</dd>
            </div>
          </dl>
          <a
            v-if="step.href"
            :href="step.href"
            target="_blank"
            rel="noopener noreferrer"
            :title="step.href"
            :aria-label="'打开来源：' + step.title + '（新标签页）'"
          >打开来源 ↗</a>
          <p
            v-else-if="step.source_url"
            class="chat-work-progress__source"
          >
            {{ step.source_url }}
          </p>
          <p
            v-if="step.reason && step.reason !== step.detail"
            class="chat-work-progress__step-reason"
          >
            {{ step.reason }}
          </p>
        </li>
      </ol>
      <p
        v-else-if="task.status === 'running'"
        class="chat-work-progress__source"
      >
        正在等待首个步骤。
      </p>
      <div
        v-if="task.status === 'retryable' || hasActionCard"
        class="chat-work-progress__actions"
      >
        <button
          v-if="task.status === 'retryable'"
          type="button"
          :disabled="retryDisabled || retrying"
          @click="emit('retry')"
        >
          {{ retrying ? '正在重试…' : '重试本次任务' }}
        </button>
        <button
          v-else
          type="button"
          @click="emit('locate')"
        >
          {{ task.status === 'waiting_input' ? '前往询问卡片' : '前往浏览器任务卡片' }}
        </button>
      </div>
    </div>
  </details>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.chat-work-progress {
  margin: 8px 0 12px;
  border: 1px solid $line;
  border-radius: $panel-radius;
  background: $surface;
  color: $ink;
  font-size: 13px;
  overflow-wrap: anywhere;
  &--selected { border-color: $green; }
  &__summary {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 4px 10px;
    min-height: 44px;
    padding: 7px 12px;
    cursor: pointer;
    list-style: none;
    &::-webkit-details-marker { display: none; }
    &::before {
      content: '';
      width: 6px;
      height: 6px;
      margin: 0 3px 0 1px;
      border: solid $green;
      border-width: 0 1.5px 1.5px 0;
      transform: rotate(-45deg);
    }
  }
  &[open] &__summary::before { transform: translateY(-1px) rotate(45deg); }
  &__count, &__source { color: $muted; font-size: 12px; }
  &__count { font-variant-numeric: tabular-nums; }
  &__status {
    margin-inline-start: auto;
    padding: 2px 7px;
    border-radius: 4px;
    background: $sidebar;
    color: $muted;
    font-size: 11px;
    &--running, &--completed { background: $log-success-bg; color: $log-success; }
    &--waiting_login, &--waiting_input, &--waiting_browser { background: $log-warning-bg; color: $log-warning; }
    &--retryable, &--blocked { background: $log-error-bg; color: $log-error; }
  }
  &__body { padding: 10px 13px 12px; border-top: 1px solid $line; }
  &__body :is(p, dl) { margin: 5px 0 0; line-height: 1.65; }
  &__reason { color: $log-warning; }
  &__steps { list-style: none; margin: 8px 0 0 4px; padding: 0; }
  &__step {
    position: relative;
    display: grid;
    padding: 0 0 13px 14px;
    border-inline-start: 1px solid $line;
    &::before {
      position: absolute;
      inset: 4px auto auto -4px;
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: $muted;
      content: '';
    }
    &:last-child { padding-bottom: 0; border-color: transparent; }
    &--running::before, &--completed::before { background: $log-success; }
    &--waiting::before { background: $log-warning; }
    &--failed::before { background: $log-error; }
  }
  &__heading { display: flex; align-items: baseline; flex-wrap: wrap; gap: 2px 9px; }
  &__heading span, dt { color: $muted; font-size: 12px; }
  &__step-reason { color: $log-error; }
  dl div { display: flex; align-items: baseline; flex-wrap: wrap; gap: 0 8px; }
  dd { margin: 0; min-width: 0; }
  a { width: fit-content; margin-top: 5px; color: $green; }
  &__actions { margin-top: 12px; }
  &__actions button {
    @include secondary-action;
    text-align: start;
    &:disabled { color: $muted; opacity: .7; }
  }
  :is(summary, button, a):focus-visible { outline: 2px solid $green; outline-offset: 2px; }
}
</style>
