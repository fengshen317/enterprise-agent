<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, useSlots, watch } from 'vue'
import { asMetric, compareCells, spreadsheetText, type AnswerGrid } from '../../utils/answerTables'

const props = defineProps<{ grid: AnswerGrid; interactive: boolean }>()
const slots = useSlots()
const sort = ref<{ column: number; direction: 1 | -1 }>()
const chart = ref(false)
const metric = ref<number>()
const expanded = ref(false)
const dialog = ref<HTMLDialogElement>()
const restore = ref<HTMLButtonElement>()
const feedback = ref('')
let timeout: ReturnType<typeof setTimeout> | undefined
const maxBars = 30
const rows = computed(() => {
  if (!sort.value) return props.grid.rows
  const { column, direction } = sort.value
  return [...props.grid.rows].sort((left, right) => {
    const a = left[column]?.text ?? ''
    const b = right[column]?.text ?? ''
    if (!a || !b) return Number(!a) - Number(!b)
    return direction * compareCells(a, b)
  })
})
const metrics = computed(() => {
  // 只有单位一致、名称唯一的短表才提供快捷图，绝不把空值或混合单位当作零。
  const { rows, columns } = props.grid
  if (slots.charts || !props.interactive || rows.length < 2 || rows.length > maxBars
    || rows.some(row => !row[0]?.text) || new Set(rows.map(row => row[0]!.text)).size !== rows.length) return []
  return columns.flatMap((column, index) => {
    if (!index || !column.text || /编号|序号|日期|年份|编码|代码|^id$/i.test(column.text)) return []
    const values = rows.map(row => asMetric(row[index]?.text ?? ''))
    if (values.some(value => !value || value.unit !== values[0]?.unit)) return []
    const numbers = values.map(value => value!.number)
    const min = Math.min(0, ...numbers)
    const max = Math.max(0, ...numbers)
    const span = max - min || 1
    if (!Number.isFinite(span)) return []
    return [{ index, title: column.text, min, span, zero: -min / span * 100 + '%' }]
  })
})
const chosen = computed(() => metrics.value.find(item => item.index === metric.value) ?? metrics.value[0])
const bars = computed(() => {
  const column = chosen.value
  if (!column) return []
  return rows.value.map(row => {
    const text = row[column.index]!.text
    const n = asMetric(text)!.number
    // 正负数使用同一刻度和零线，保留表格中的小数位、单位与符号。
    const width = Math.abs(n) / column.span * 100 + '%'
    const marginInlineStart = (Math.min(n, 0) - column.min) / column.span * 100 + '%'
    return { name: row[0]!.text, text, width, marginInlineStart }
  })
})
watch(() => props.grid, () => {
  sort.value = undefined
  chart.value = false
  metric.value = undefined
  feedback.value = ''
})
function order(column: number): void {
  if (sort.value?.column !== column) sort.value = { column, direction: 1 }
  else if (sort.value.direction === 1) sort.value.direction = -1
  else sort.value = undefined
}
async function copy(): Promise<void> {
  const grid = props.grid
  try {
    await navigator.clipboard.writeText(spreadsheetText({ columns: grid.columns, rows: rows.value }))
    if (grid === props.grid) feedback.value = '已复制'
  } catch {
    feedback.value = '请手动复制'
  }
  clearTimeout(timeout)
  timeout = setTimeout(() => { feedback.value = '' }, 2200)
}
async function enlarge(): Promise<void> {
  expanded.value = true
  await nextTick()
  dialog.value?.showModal()
}
async function shrink(): Promise<void> {
  expanded.value = false
  await nextTick()
  restore.value?.focus({ preventScroll: true })
}
onBeforeUnmount(() => clearTimeout(timeout))
</script>

<template>
  <dialog
    ref="dialog"
    class="answer-table__dialog"
    aria-label="放大表格"
    @close="shrink"
    @click.self="dialog?.close()"
  />
  <Teleport
    :to="dialog ?? 'body'"
    :disabled="!expanded"
  >
    <section
      class="answer-table"
      :class="{ 'answer-table--expanded': expanded }"
    >
      <div
        v-if="interactive"
        class="answer-table__tools"
      >
        <template v-if="slots.charts || metrics.length">
          <button
            type="button"
            :aria-pressed="!chart"
            @click="chart = false"
          >
            表格
          </button>
          <button
            type="button"
            class="answer-table__plot"
            :aria-pressed="chart"
            @click="chart = true"
          >
            图表
          </button>
        </template>
        <span v-else>表格</span>
        <span class="answer-table__count">{{ rows.length }} 行</span>
        <button
          type="button"
          class="answer-table__copy"
          title="复制为制表符分隔的文本，可粘贴到 Excel"
          aria-live="polite"
          @click="copy"
        >
          {{ feedback || '复制表格' }}
        </button>
        <button
          v-if="expanded"
          type="button"
          aria-label="关闭放大视图"
          @click="dialog?.close()"
        >
          收起
        </button>
        <button
          v-else
          ref="restore"
          type="button"
          aria-label="放大表格"
          @click="enlarge"
        >
          放大
        </button>
      </div>
      <div
        v-show="!chart"
        class="answer-table__scroll"
        tabindex="0"
        role="region"
        aria-label="表格"
      >
        <table class="answer-table__grid">
          <thead>
            <tr>
              <th
                v-for="(column, index) in grid.columns"
                :key="index"
                scope="col"
                :align="column.align"
                :aria-sort="sort?.column === index ? (sort.direction === 1 ? 'ascending' : 'descending') : undefined"
              >
                <button
                  v-if="interactive && rows.length > 1"
                  type="button"
                  :title="'按' + column.text + '排序，再次点击降序，第三次恢复原顺序'"
                  @click="order(index)"
                >
                  {{ column.text }}
                  <span aria-hidden="true">{{ sort?.column === index ? (sort.direction === 1 ? '↑' : '↓') : '↕' }}</span>
                </button>
                <template v-else>
                  {{ column.text }}
                </template>
              </th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="(row, index) in rows"
              :key="index"
            >
              <td
                v-for="(cell, i) in row"
                :key="i"
                :data-label="grid.columns[i]?.text"
                :align="cell.align"
              >
                <!-- eslint-disable vue/no-v-html -- 仅保留白名单清洗过的 Markdown 单元格内联内容，报表值只走纯文本 -->
                <span
                  v-if="cell.html"
                  v-html="cell.html"
                />
                <!-- eslint-enable vue/no-v-html -->
                <template v-else>
                  {{ cell.text }}
                </template>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div
        v-if="chart"
        class="answer-table__chart"
      >
        <slot name="charts">
          <div
            v-if="chosen"
            class="answer-table__bars"
          >
            <select
              v-if="metrics.length > 1"
              :value="chosen.index"
              aria-label="图表指标"
              @change="metric = Number(($event.target as HTMLSelectElement).value)"
            >
              <option
                v-for="item in metrics"
                :key="item.index"
                :value="item.index"
              >
                {{ item.title }}
              </option>
            </select>
            <strong v-else>{{ chosen.title }}</strong>
            <div
              v-for="bar in bars"
              :key="bar.name"
              class="answer-table__bar"
            >
              <span>{{ bar.name }}</span>
              <div :style="{ '--zero': chosen.zero }">
                <i :style="{ width: bar.width, marginInlineStart: bar.marginInlineStart }" />
              </div>
              <span>{{ bar.text }}</span>
            </div>
          </div>
        </slot>
      </div>
    </section>
  </Teleport>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.answer-table {
  container-type: inline-size;
  min-width: 0; margin: 18px 0; border: 1px solid $line; border-radius: 15px; background: $paper;
  overflow: hidden; font-size: 14px; color: $ink; line-height: 1.65;
  &__tools { display: flex; align-items: center; gap: 4px; padding: 7px 10px; color: $muted; font-size: 13px; border-bottom: 1px solid $line; }
  &__tools > span { padding-inline: 5px; }
  button, select { border: 0; border-radius: 8px; background: transparent; color: inherit; font: inherit; padding: 4px 9px; }
  select { background: $sidebar; max-width: 100%; }
  button:hover, button[aria-pressed='true'] { background: $sidebar; color: $ink; }
  &__copy { margin-inline-start: auto; }
  &__scroll { max-height: min(55dvh, 32rem); overflow: auto; scrollbar-width: thin; }
  &__scroll:focus-visible { outline-offset: -2px; }
  &__scroll &__grid {
    width: max-content; min-width: 100%; border-spacing: 0; border-collapse: separate; margin: 0; font-size: inherit;
    th, td { min-width: 5rem; max-width: 22rem; overflow-wrap: anywhere; border: 0; padding: 11px 14px; text-align: left; vertical-align: top; font-variant-numeric: tabular-nums; }
    th { position: sticky; top: 0; z-index: 1; background: $paper; color: $muted; font-weight: 500; font-size: 13px; }
    th:first-child, td:first-child { position: sticky; left: 0; background: $paper; max-width: min(12rem, 38cqw); }
    th:first-child { z-index: 2; }
    th button { margin: -4px -6px; padding-inline: 6px; text-align: inherit; }
    th button span { font-size: 11px; }
    @media (hover: hover) {
      th:not([aria-sort]) button:not(:hover, :focus-visible) span { opacity: 0; }
    }
    [align='right'] { text-align: right; }
    [align='center'] { text-align: center; }
    td { border-top: 1px solid $line; }
    tr:hover td { background: $surface; }
  }
  &__chart { display: grid; gap: 10px; padding: 16px; overflow: auto; max-height: 58dvh; }
  &__bar { display: grid; grid-template-columns: minmax(48px,24%) 1fr minmax(52px,auto); gap: 12px; align-items: center; margin-block: 12px; overflow-wrap: anywhere; }
  &__bar i { display: block; height: 14px; background: $ink; border-radius: 3px; }
  &__bar > div { position: relative; }
  &__bar > div::before { content: ''; position: absolute; left: var(--zero); top: -5px; bottom: -5px; width: 1px; background: $muted; }
  &__bar span:last-child { text-align: end; font-variant-numeric: tabular-nums; }
  &__dialog { width: min(1440px,96vw); max-width: none; max-height: 94dvh; padding: 0; border: 0; border-radius: 15px; background: $paper; }
  &__dialog::backdrop { background: rgb(0 0 0 / 62%); }
  &--expanded { margin: 0; }
  &--expanded &__scroll, &--expanded &__chart { max-height: 80dvh; }
  @container (max-width: 550px) {
    &__tools { gap: 2px; padding: 7px; }
    &__tools button { padding-inline: 7px; }
    &__count { display: none; }
    &:not(.answer-table--expanded) &__scroll &__grid {
      display: block; width: 100%;
      thead { position: absolute; clip-path: inset(50%); width: 1px; height: 1px; overflow: hidden; }
      thead:focus-within { position: static; display: block; width: 100%; height: auto; clip-path: none; }
      tbody { display: block; }
      tr { display: grid; grid-template-columns: repeat(auto-fit,minmax(min(100%, 110px),1fr)); gap: 9px 12px; padding: 12px 14px; }
      tr + tr { border-top: 1px solid $line; }
      td { min-width: 0; max-width: none; border: 0; padding: 0; text-align: left; }
      td:first-child { position: static; max-width: none; background: inherit; }
      td::before { display: block; content: attr(data-label); font-size: 12px; color: $muted; }
      td:first-child { font-weight: 600; }
    }
  }
}
</style>
