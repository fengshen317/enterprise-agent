<script setup lang="ts">
import { computed } from 'vue'
import type { KnowledgeChunkItem } from '../../api/knowledge'

const props = defineProps<{ item: KnowledgeChunkItem; raw?: boolean; collapsed?: boolean }>()
const source = computed(() => props.item.positions?.[0] as Record<string, unknown> | undefined)
type Cell = [number, number, number, number, string]

function isCell(value: unknown): value is Cell {
  return Array.isArray(value) && value.length === 5 && typeof value[4] === 'string'
    && value.slice(0, 4).every(n => Number.isInteger(n) && n > 0 && n <= 512)
}

const MAX_IMAGE_COLUMNS = 16
const MAX_IMAGE_ROWS = 48
const LAYER_LABEL = /^[^，。；、：:]{1,14}(?:层|子系统|业务系统)$/

function architectureLine(line: string): string[] {
  // 只按明确的分层标题断开，保留组件里的冒号、英文缩写和重复标签。
  const separator = line.search(/[：:]/)
  const name = line.slice(0, separator).trim()
  if (separator <= 0 || !LAYER_LABEL.test(name)) return [line]
  return [name, line.slice(separator + 1).trim()].filter(Boolean)
}

function screenRows(lines: string[], icons: unknown): string[][] {
  // 只有与服务端标记完全相同的字段才折叠前缀。原始模式保留全部转录。
  const prefixes = new Map<string, string>()
  if (Array.isArray(icons)) {
    for (const pair of icons) {
      if (Array.isArray(pair) && pair.length === 2 && typeof pair[0] === 'string' && typeof pair[1] === 'string'
        && pair[1].length <= 2 && pair[0].startsWith(pair[1])) prefixes.set(pair[0], pair[1])
    }
  }
  const rows = lines.map(line => line.split('\t').map(field =>
    field.slice(prefixes.get(field)?.length ?? 0).trim()).filter(Boolean)).filter(row => row.length)
  return rows.length ? rows : lines.map(line => line.split('\t'))
}

function imageTable(lines: string[]): string[][] | undefined {
  // 仅在解析器确认是表格且每行仍然完整时排版，避免把一段错列的文字显示成确定数据。
  if (lines.length < 3 || lines.length > MAX_IMAGE_ROWS + 1
    || lines.some(line => !line.startsWith('|') || !line.endsWith('|') || line.includes('\\|'))) return
  const rows = lines.map(line => line.slice(1, -1).split('|').map(cell => cell.trim()))
  const columns = rows[0].length
  if (columns < 2 || columns > MAX_IMAGE_COLUMNS || rows.some(row => row.length !== columns)
    || !rows[1].every(cell => /^:?-{3,}:?$/.test(cell))) return
  return [rows[0], ...rows.slice(2)]
}

const partLabel = computed(() => {
  const part = source.value?.figure_part
  const count = source.value?.figure_parts
  return typeof part === 'number' && typeof count === 'number' && part > 0 && part <= count
    ? '分图 ' + part + ' / ' + count : ''
})

const reading = computed(() => {
  const { positions, reading_content: cleaned } = props.item
  const content = props.raw ? props.item.content : cleaned ?? props.item.content
  const pos = positions?.[0] as Record<string, unknown> | undefined
  if (props.raw || !pos || positions?.length !== 1) return { content }
  const lines = content.split('\n')
  if (pos.layout_type === 'image_panel') return { screen: screenRows(lines, cleaned ? undefined : pos.screen_icons) }
  if (partLabel.value) {
    const prefix = '分图 ' + pos.figure_part
    const edges = pos.generated && pos.layout_type === 'flow_edges'
    if (edges && lines[0] === prefix + ' · 连线解读' && lines.length > 1
      && lines.slice(1).every(line => line.includes(' → '))) {
      return { links: lines.slice(1) }
    }
    if (pos.ocr && lines[0] === prefix && lines.length > 1) lines.shift()
  }
  if (pos.generated && lines.at(0) === '模型生成的图表描述') {
    lines.shift()
    const heading = lines[0]
    if (heading === '步骤表（按原表顺序）' || heading === '流程连线（模型解读）') {
      lines.shift()
      const steps: string[] = []
      const pattern = pos.figure_type === 'steps' ? /^\d+\. / : / → /
      while (lines[0] && pattern.test(lines[0])) steps.push(lines.shift()!)
      return { heading, steps, content: lines.join('\n') }
    }
    return { content: lines.join('\n') }
  }
  const word = pos.kind === 'docx' || pos.kind === 'doc'
  const table = word && pos.table && !pos.image && !pos.ocr && !pos.generated
  // 只省略能从位置栏完整还原的解析器前缀，避免误删正文或 OCR 文字。
  const prefix = [pos.section && '章节：' + pos.section, table ? '表 ' + pos.table : pos.image ? '图片文字' : '']
    .filter(Boolean).join('，')
  if (word && prefix && lines[0] === prefix && lines.length > 1) lines.shift()
  if (pos.figure_type === 'architecture' && pos.ocr_source === 'vision' && lines.length) {
    return { labels: lines.filter(line => line.trim()).flatMap(architectureLine) }
  }
  if (pos.layout_type === 'image_table') {
    const matrix = imageTable(lines)
    const start = pos.image_row_start
    const end = pos.image_row_end
    if (matrix && typeof start === 'number' && typeof end === 'number' && start > 0
      && end - start === matrix.length - 2) {
      const first = typeof pos.logical_row_start === 'number' ? pos.logical_row_start : start
      const last = typeof pos.logical_row_end === 'number' ? pos.logical_row_end : end
      return { matrix, range: (pos.table_continued_from ? '续表 · ' : '') +
        (first === last ? '第 ' + first + ' 行' : '第 ' + first + '–' + last + ' 行') }
    }
  }
  if (pos.layout_type === 'toc') return { entries: lines.map(line => line.split('\t')) }
  if (table && Array.isArray(pos.cells) && pos.cells.length && pos.cells.length <= 512 && pos.cells.every(isCell)) {
    return { cells: pos.cells as Cell[] }
  }
  if (table && lines.some(line => line.includes(' | '))) {
    return { rows: lines.map(line => line.split(' | ')) }
  }
  return { content: lines.join('\n') }
})
</script>

<template>
  <span
    v-if="!raw && source?.image_context"
    class="chunk-reading__context"
  >{{ source.kind === 'pdf' ? '同页正文' : '关联正文' }} · {{ source.image_context }}</span>
  <span
    v-else-if="!raw && source?.image_excerpt"
    class="chunk-reading__context"
  >图中文字 · {{ source.image_excerpt }}</span>
  <span
    v-if="!raw && source?.layout_type === 'highlight'"
    class="chunk-reading__figure-label"
  >红框 {{ source.highlight_index }} / {{ source.highlight_count }} · 局部识别</span>
  <span
    v-else-if="!raw && source?.layout_type === 'image_panel'"
    class="chunk-reading__figure-label"
  >截图 {{ source.panel }} / {{ source.screen_count }} · {{ source.ocr_source === 'vision' ? '视觉识别' : '本地识别' }}{{ source.local_heading ? ' · 标题来自本地 OCR' : '' }}</span>
  <span
    v-else-if="!raw && partLabel"
    class="chunk-reading__figure-label"
  >{{ partLabel }} · {{ source?.generated ? '连线解读' : '图中文字' }}</span>
  <span
    v-else-if="!raw && source?.generated"
    class="chunk-reading__context"
  >模型解读 · 请对照原图</span>
  <span
    v-if="reading.heading"
    class="chunk-reading__flow"
  >
    <strong>{{ reading.heading }}</strong>
    <span
      v-for="(step, i) in reading.steps"
      :key="i"
      class="chunk-reading__step"
    >{{ step }}</span>
  </span>
  <span
    v-if="!raw && source?.ocr_warning === 'noise'"
    class="chunk-reading__warning"
  >疑似 OCR 杂字，请对照原图</span>
  <span
    v-if="reading.screen"
    class="chunk-reading__screen"
  >
    <span
      v-for="(row, index) in reading.screen"
      :key="index"
      class="chunk-reading__screen-line"
    >
      <span
        v-for="(field, column) in row"
        :key="column"
      >{{ field }}</span>
    </span>
  </span>
  <span
    v-else-if="reading.links"
    class="chunk-reading__links"
  >
    <span
      v-for="(edge, index) in reading.links"
      :key="index"
      class="chunk-reading__edge"
    >{{ edge }}</span>
  </span>
  <span
    v-else-if="reading.labels"
    class="chunk-reading__labels"
  >
    <span
      v-for="(label, index) in reading.labels"
      :key="index"
      class="chunk-reading__label"
      :class="{ 'chunk-reading__label--section': LAYER_LABEL.test(label) }"
    >{{ label }}</span>
  </span>
  <span
    v-else-if="reading.matrix"
    class="chunk-reading__table"
  >
    <span class="chunk-reading__figure-label">图片表格 · {{ reading.range }}</span>
    <span class="chunk-reading__scroll">
      <span
        role="table"
        class="chunk-reading__matrix"
      >
        <span
          v-for="(row, rowIndex) in reading.matrix"
          :key="rowIndex"
          role="row"
        >
          <span
            v-for="(cell, column) in row"
            :key="column"
            :role="rowIndex ? 'cell' : 'columnheader'"
          >{{ cell }}</span>
        </span>
      </span>
    </span>
  </span>
  <span
    v-else-if="reading.entries"
    class="chunk-reading"
  >
    <span
      v-for="([title, page], index) in reading.entries"
      :key="index"
      class="chunk-reading__entry"
    >
      <span>{{ title }}</span>
      <span
        v-if="page"
        class="chunk-reading__page"
      >{{ page }}</span>
    </span>
  </span>
  <span
    v-else-if="reading.cells"
    class="chunk-reading chunk-reading--grid"
  >
    <span
      v-for="([row, column, height, width, text], index) in reading.cells"
      :key="index"
      class="chunk-reading__cell"
      :style="{ gridRow: row + ' / span ' + height, gridColumn: column + ' / span ' + width }"
    >{{ text }}</span>
  </span>
  <span
    v-else-if="reading.rows"
    class="chunk-reading"
  >
    <span
      v-for="(cells, index) in reading.rows"
      :key="index"
      class="chunk-reading__row"
    >
      <span
        v-for="(cell, column) in cells"
        :key="column"
        class="chunk-reading__cell"
      >{{ cell }}</span>
    </span>
  </span>
  <span
    v-else
    class="chunk-reading"
    :class="{ 'chunk-reading--collapsed': collapsed && !raw }"
  >{{ reading.content }}</span>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;

.chunk-reading {
  display: block;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  line-height: 1.8;
  &--collapsed {
    display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 4;
    overflow: hidden; color: $muted;
  }
  &__context, &__warning { display: block; margin-bottom: 6px; color: $green; font-weight: 600; }
  &__warning { color: $muted; font-size: 13px; }

  &__figure-label {
    display: block; color: $green; font-size: 13px; font-weight: 600; margin-bottom: 6px;
  }
  &__screen { display: grid; line-height: 1.55; min-width: 0; }
  &__screen-line {
    display: flex; flex-wrap: wrap; column-gap: 1em; padding: 2px 0;
    > span { min-width: 0; overflow-wrap: anywhere; }
    > span:first-child:not(:last-child) { min-width: 5em; color: $muted; }
  }
  &__links { display: flex; flex-wrap: wrap; gap: 6px 14px; }
  &__labels { display: flex; flex-wrap: wrap; gap: 3px 0; line-height: 1.55; }
  &__label { overflow-wrap: anywhere; }
  &__label:not(&__label--section) + &__label:not(&__label--section)::before { content: '、'; color: $muted; }
  &__label--section { flex-basis: 100%; color: $green; font-weight: 600; margin-top: 5px; }
  &__edge {
    color: $ink; padding: 3px 8px; border-radius: 4px; background: $sidebar;
    white-space: normal; overflow-wrap: anywhere;
  }
  &__table, &__scroll { min-width: 0; max-width: 100%; display: block; }
  &__scroll {
    overflow: auto; overscroll-behavior-x: contain; max-height: min(50dvh, 430px);
    border-radius: $control-radius; border: 1px solid $line;
  }
  &__matrix {
    display: table; width: 100%; background: $surface; font-size: 13px;
    line-height: 1.55; white-space: pre-wrap; text-align: left; font-variant-numeric: tabular-nums;
    [role='row'] { display: table-row; }
    [role='row'] > span {
      display: table-cell; padding: 8px 10px; border-block-end: 1px solid $line;
      min-width: 5.4em; max-width: 16em; vertical-align: middle;
      overflow-wrap: break-word; word-break: normal;
    }
    [role='row']:last-child > span { border-bottom: 0; }
    [role='row'] > span + span { border-left: 1px solid $line; }
    [role='row'] > span:first-child {
      position: sticky; left: 0; min-width: 6.2em; font-weight: 600; background: $paper;
      box-shadow: 1px 0 $line;
    }
    [role='row']:first-child > span {
      white-space: nowrap; color: $green; font-weight: 600; position: sticky; top: 0; z-index: 1;
      background: $sidebar; box-shadow: 0 1px $line;
      &:first-child { z-index: 2; }
    }
    [role='row']:hover > [role='cell'] { background: $hero-glow; }
  }
  &__flow { display: flex; flex-wrap: wrap; gap: 6px; margin: 6px 0 12px; }
  &__flow strong { width: 100%; }
  &__step { padding: 4px 9px; border: 1px solid $line; border-radius: 6px; background: $surface; color: $green; }
  &__entry { display: flex; align-items: baseline; gap: 8px; padding: 3px 0; }
  &__page { display: flex; align-items: baseline; flex: 1; gap: 8px; color: $green; font-variant-numeric: tabular-nums; }
  &__page::before { content: ''; flex: 1; border-bottom: 1px dotted $line; }
  &--grid { display: grid; grid-auto-columns: minmax(6em, 1fr); overflow-x: auto; border: 1px solid $line; }
  &--grid &__cell { border: 1px solid $line; align-content: center; }
  &__row { display: flex; border-bottom: 1px solid $line; }
  &__cell { flex: 1 1 0; min-width: 0; padding: 5px 8px; }
  &__cell:first-child:not(:only-child) { flex: 0 0 28%; background: $selection; font-weight: 600; }
}
</style>
