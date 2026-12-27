<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, useId, watch } from 'vue'
import { getChatReport, type ChatReport, type ChatReportRef } from '../../api/chatReports'
import ReportChart from './ReportChart.vue'
import MarkdownBody from '../MarkdownBody.vue'
import AnswerTable from './AnswerTable.vue'
import { reportGrid } from '../../utils/answerTables'

const props = defineProps<{ conversationId: string; reportRef: ChatReportRef }>()
const headingId = useId()
const report = shallowRef<ChatReport>()
const grid = computed(() => report.value && reportGrid(report.value))
const error = ref('')
let loadToken = 0

async function load(): Promise<void> {
  const token = ++loadToken
  error.value = ''
  report.value = undefined
  try {
    const result = await getChatReport(props.conversationId, props.reportRef.id)
    if (token === loadToken) report.value = result
  } catch (reason) {
    if (token === loadToken) error.value = reason instanceof Error && reason.message ? reason.message : '请稍后重试'
  }
}

watch([() => props.conversationId, () => props.reportRef.id], load, { immediate: true })
onBeforeUnmount(() => { loadToken++ })
</script>

<template>
  <section
    class="chat-report"
    :aria-labelledby="headingId"
  >
    <h3 :id="headingId">
      {{ report?.title || reportRef.title }}
    </h3>
    <div
      v-if="report"
      class="chat-report__content"
    >
      <AnswerTable
        v-if="grid && grid.columns.length && grid.rows.length"
        :grid="grid"
        interactive
      >
        <template
          v-if="report.charts.length"
          #charts
        >
          <ReportChart
            v-for="(chart, index) in report.charts"
            :key="index"
            :report="report"
            :chart="chart"
          />
        </template>
      </AnswerTable>
      <p
        v-else
        class="chat-report__state"
      >
        没有符合条件的数据。
      </p>
      <details class="chat-report__details">
        <summary>计算说明</summary>
        <p v-if="report.explanation">
          {{ report.explanation }}
        </p>
        <h4 v-if="report.source_files.length">
          数据来源
        </h4>
        <ul v-if="report.source_files.length">
          <li
            v-for="(filename, index) in report.source_files"
            :key="index"
          >
            {{ filename }}
          </li>
        </ul>
      </details>
      <details class="chat-report__details">
        <summary>查看执行的 Python 代码</summary>
        <MarkdownBody
          class="chat-report__source"
          :content="report.code"
          python-source
          enhance-blocks
          can-copy-code
        />
      </details>
    </div>
    <div
      v-else-if="error"
      class="chat-report__state chat-report__state--error"
    >
      <span role="status">报表加载失败。{{ error }}</span>
      <button
        type="button"
        @click="load"
      >
        重试报表
      </button>
    </div>
    <p
      v-else
      class="chat-report__state"
      role="status"
    >
      加载报表…
    </p>
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;

.chat-report {
  min-width: 0;
  margin-top: 16px;
  padding: 14px;
  border: 1px solid $line;
  border-radius: $panel-radius;
  background: $paper;
  color: $ink;
  overflow-wrap: anywhere;

  h3 { margin: 0; font-size: 16px; font-weight: 650; }
  h4 { margin: 0; font-size: 13px; font-weight: 600; }
  &__content { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px; margin-top: 12px; }
  &__details {
    border-top: 1px solid $line;
    padding-top: 9px;
    font-size: 13px;

    summary { color: $green; cursor: pointer; }
    p { margin: 8px 0; white-space: pre-wrap; }
    ul { margin: 4px 0 0; padding-inline-start: 20px; }
    .chat-report__source { margin-top: 8px; }
    .chat-report__source :deep(pre) { max-height: 22rem; }
  }
  &__state { margin: 8px 0 0; color: $muted; font-size: 13px; }
  &__state--error { display: flex; align-items: baseline; flex-wrap: wrap; gap: 8px; color: $log-error; }
  &__state button { padding: 0; border: 0; color: $green; background: none; text-decoration: underline; }
  :is(summary, button, pre):focus-visible { outline: 2px solid $green; outline-offset: 2px; }
}
</style>
