<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, ref, watch } from 'vue'
import type { KnowledgeChunkItem } from '../../api/knowledge'
import { knowledgeLocation } from '../../utils/knowledgeLocation'
import ControlStructure from './ControlStructure.vue'
import ChunkReading from './ChunkReading.vue'
import ParsedText from './ParsedText.vue'
import ControlDialog from './ControlDialog.vue'

const PdfSourcePreview = defineAsyncComponent(() => import('../knowledge/PdfSourcePreview.vue'))
const props = defineProps<{ file: File; chunks: KnowledgeChunkItem[]; structured: boolean; compact?: boolean }>()
const emit = defineEmits<{ compare: [] }>()
const query = ref('')
const filter = ref('all')
const zoom = ref('')
type Source = { text: string; table?: number; paragraph?: number }
type Position = {
  preview_jpeg?: string; word_source?: Source[]; paragraph_start?: number; paragraph_end?: number; table?: number
  line_start?: number; line_end?: number; overlap_text?: string
  token_count?: number; text_source?: string; row_start?: number; table_source?: string
  visual_review?: { candidates: number; completed: number; skipped?: number; failed?: number; retries?: number; budget_reached?: boolean }
  section?: string; parent_id?: number; before?: string; after?: string; keywords?: string[]
  suggested_question?: string; visual_warning?: string; visual_fallback?: boolean
  generated?: boolean; image?: number; ocr?: boolean; layout_type?: string
}
const rows = computed(() => props.chunks.map((item, i) => ({
  item, i, pos: (item.positions?.[0] ?? {}) as Position, location: knowledgeLocation(item.positions),
})))
const visibleRows = computed(() => rows.value.filter(({ item, pos }) => {
  const match = filter.value === 'all' || (filter.value === 'table'
    ? pos.table || pos.row_start || pos.table_source || pos.layout_type === 'image_table'
    : pos.image || pos.ocr || pos.preview_jpeg || pos.generated)
  return match && [pos.section, item.content, item.reading_content].join(' ').toLowerCase().includes(query.value.trim().toLowerCase())
}))
const chosen = ref(0)
const full = ref(false)
const trialSource = ref<HTMLElement>()
async function locateText(index: number) {
  select(index)
  await nextTick()
  const i = source.value.findIndex(block => matches(block, rows.value[index].pos))
  alignBlock(trialSource.value, trialSource.value?.children[i])
}
async function returnToBlocks(index: number) {
  full.value = false
  await nextTick()
  await reveal(index)
}
const current = computed(() => rows.value[chosen.value])
const tree = ref(false)
const raw = ref(false)
const large = ref(false)
const pdf = ref('')
const word = ref<HTMLElement>()
const cards = ref<HTMLElement>()
const page = ref(1)
const reviews = computed(() => rows.value[0]?.pos.visual_review)
const textSource = computed(() => rows.value[0]?.pos.text_source)
const source = computed<Source[]>(() => {
  const doc = rows.value[0]?.pos.word_source
  if (doc) return doc
  // 保留原始行号，空白行不占用对照区的可点击位置。
  const lines: Source[] = []
  textSource.value?.split(/\r\n?|\n/).forEach((text, i) => {
    if (text.trim()) lines.push({ paragraph: i + 1, text })
  })
  return lines
})
const sourceTables = computed(() => source.value.map(block => {
  if (!block.table) return
  const lines = block.text.split('\n').map(line => line.split('\t'))
  const width = lines.reduce((max, cells) => Math.max(max, cells.length), 1)
  return lines.map(cells => cells.map(text => ({ text, span: cells.length === 1 ? width : 1 })))
}))
const inlineImages = computed(() => {
  const images = new Map<number, string[]>()
  for (const { pos } of rows.value) {
    if (!pos.paragraph_start || !pos.preview_jpeg) continue
    const group = images.get(pos.paragraph_start) ?? []
    group.push('data:image/jpeg;base64,' + pos.preview_jpeg)
    images.set(pos.paragraph_start, group)
  }
  return images
})
const parents = computed(() => new Set(rows.value.map(row => row.pos.parent_id).filter(Boolean)).size)
watch(() => props.file, (file, _, cleanup) => {
  if (!file.name.toLowerCase().endsWith('.pdf')) return
  const url = URL.createObjectURL(file)
  pdf.value = url
  cleanup(() => { URL.revokeObjectURL(url); pdf.value = '' })
}, { immediate: true })
function matches(block: Source, pos: Position) {
  if (block.table) return pos.table === block.table
  const start = pos.paragraph_start ?? pos.line_start
  return !!block.paragraph && !!start && block.paragraph >= start && block.paragraph <= (pos.paragraph_end ?? pos.line_end ?? start)
}
function alignBlock(pane: HTMLElement | undefined, target?: Element | null) {
  if (!pane || !target) return
  // 只移动对应的阅读区，避免浏览器连同外层弹窗一起滚动。
  const padding = parseFloat(getComputedStyle(pane).paddingTop) || 0
  pane.scrollTop += target.getBoundingClientRect().top - pane.getBoundingClientRect().top - padding
}
function select(index: number) {
  const row = rows.value[index]
  if (!row) return
  chosen.value = index
  page.value = row.location.page ?? 1
  const block = source.value.findIndex(item => matches(item, row.pos))
  alignBlock(word.value, word.value?.children[block])
}
async function reveal(index: number) {
  tree.value = false
  if (!visibleRows.value.some(row => row.i === index)) {
    query.value = ''
    filter.value = 'all'
  }
  select(index)
  await nextTick()
  if (chosen.value === index) alignBlock(cards.value, cards.value?.querySelector('[data-index="' + index + '"]'))
}
watch(() => props.compact, async () => {
  await nextTick()
  void reveal(chosen.value)
})
function openRow(index: number) {
  select(index)
  if (props.compact) emit('compare')
}
function reversePdf(event: MouseEvent) {
  const sheet = (event.target as HTMLElement).closest('.pdf-source-preview__page')
  if (!sheet) return
  const number = Number(sheet.closest<HTMLElement>('[data-pdf-page]')?.dataset.pdfPage)
  const rect = sheet.getBoundingClientRect()
  const x = (event.clientX - rect.left) / rect.width
  const y = (event.clientY - rect.top) / rect.height
  let area = Infinity
  let found = -1
  // 只命中实际包含点击点的框，重叠时优先精确小框，空白处不猜测段落。
  for (const row of rows.value) {
    if (row.location.page !== number) continue
    for (const value of row.item.positions ?? []) {
      const pos = value as { coordinate_system?: string; boxes?: number[][]; bbox?: number[]; image_width?: number; image_height?: number; page?: number }
      if (pos?.page !== number) continue
      const pixel = pos.coordinate_system === 'image_pixels' && pos.image_width && pos.image_height && pos.bbox
      const boxes = pixel ? [pixel.map((v, i) => v / (i % 2 ? pos.image_height! : pos.image_width!))]
        : pos.coordinate_system === 'page_ratio' ? pos.boxes ?? [] : []
      for (const [l, t, r, b] of boxes) {
        const size = (r - l) * (b - t)
        if (x >= l && x <= r && y >= t && y <= b && size < area) {
          found = row.i
          area = size
        }
      }
    }
  }
  if (found >= 0) void reveal(found)
}
function reverse(block: Source) {
  const index = rows.value.findIndex(row => matches(block, row.pos))
  if (index < 0) return
  void reveal(index)
}
function reason(index: number) {
  const row = rows.value[index]
  const last = rows.value[index - 1]
  if (row.pos.generated) return '模型解读'
  if (row.pos.table || row.pos.row_start || row.pos.table_source || row.pos.layout_type === 'image_table') return '表格行组'
  if (row.pos.image || row.pos.ocr) return '图片与识别文字'
  if (!last) return '正文起始'
  if (last.pos.section !== row.pos.section) return '章节切换'
  if (last.location.page !== row.location.page) return '页面切换'
  return '同节续块'
}
</script>

<template>
  <section
    class="strategy-preview"
    :class="{ 'strategy-preview--large': large, 'strategy-preview--compact': compact }"
    @keydown.esc="large = false; zoom = ''"
  >
    <div class="parse-config__line">
      <strong>{{ parents ? parents + ' 个父块 · ' : '' }}{{ rows.length }} 个分块</strong>
      <div class="document-control__actions">
        <button
          type="button"
          @click="full = true"
        >
          解析全文
        </button>
        <button
          v-if="structured && parents"
          type="button"
          @click="tree = !tree"
        >
          {{ tree ? '分块列表' : '目录' }}
        </button>
        <button
          type="button"
          @click="raw = !raw"
        >
          {{ raw ? '阅读版' : '原始分块' }}
        </button>
        <button
          v-if="compact"
          type="button"
          class="parse-config__trial document-control__primary"
          @click="emit('compare')"
        >
          原文对照
        </button>
        <button
          v-else
          type="button"
          @click="large = !large"
        >
          {{ large ? '返回设置' : '放大对照' }}
        </button>
      </div>
    </div>
    <p
      v-if="rows[0]?.pos.visual_fallback"
      class="parse-config__warn"
    >
      {{ rows[0].pos.visual_warning || '部分图片未完成复核，已保留本地识别结果。' }}
    </p>
    <small v-if="reviews">
      视觉复核 {{ reviews.completed }} / {{ reviews.candidates }} 张{{ reviews.failed ? ' · 失败 ' + reviews.failed + ' 张' : '' }}{{ reviews.retries ? ' · 重试 ' + reviews.retries + ' 次' : '' }}{{ reviews.skipped ? ' · 跳过 ' + reviews.skipped + ' 张' : '' }}{{ reviews.budget_reached ? ' · 已达复核时限' : '' }}
    </small>
    <ControlDialog
      v-if="full"
      class="control-dialog--reader"
      :title="'解析全文 · ' + file.name"
      @close="returnToBlocks(chosen)"
    >
      <template #actions>
        <button
          type="button"
          @click="returnToBlocks(chosen)"
        >
          分块明细
        </button>
      </template>
      <ParsedText
        :name="file.name"
        :chunks="chunks"
        :start="chosen"
        @locate="locateText"
        @jump="returnToBlocks"
      >
        <template #source>
          <div
            v-if="pdf"
            class="document-preview__reader"
          >
            <PdfSourcePreview
              :url="pdf"
              :page="page"
              :selected-chunk="current?.item"
            />
          </div>
          <div
            v-else
            ref="trialSource"
            class="strategy-preview__original"
          >
            <div
              v-for="(block, i) in source"
              :key="i"
              :aria-current="matches(block, current.pos)"
            >
              <table v-if="block.table">
                <tbody>
                  <tr
                    v-for="(line, row) in sourceTables[i]"
                    :key="row"
                  >
                    <td
                      v-for="(cell, col) in line"
                      :key="col"
                      :colspan="cell.span"
                    >
                      {{ cell.text }}
                    </td>
                  </tr>
                </tbody>
              </table>
              <template v-else>
                {{ block.text }}
              </template>
              <img
                v-for="(src, j) in inlineImages.get(block.paragraph ?? 0)"
                :key="j"
                :src="src"
                loading="lazy"
                alt="原文插图预览"
              />
            </div>
          </div>
        </template>
      </ParsedText>
    </ControlDialog>
    <div class="strategy-preview__panes">
      <div v-if="!compact">
        <strong>{{ pdf || textSource ? '文件原文' : 'Word 原文 · 按段落与表格显示' }}</strong>
        <div
          v-if="pdf"
          class="document-preview__reader"
          @click="reversePdf"
        >
          <PdfSourcePreview
            :url="pdf"
            :page="page"
            :selected-chunk="current?.item"
          />
        </div>
        <div
          v-else
          ref="word"
        >
          <button
            v-for="(block, i) in source"
            :key="i"
            type="button"
            :aria-pressed="matches(block, current.pos)"
            @click="reverse(block)"
          >
            {{ block.text || '〔空段或插图〕' }}
          </button>
        </div>
      </div>
      <div>
        <header
          v-if="!tree"
          class="strategy-preview__tools"
        >
          <input
            v-model="query"
            type="search"
            aria-label="搜索分块"
            placeholder="搜索分块"
          />
          <select
            v-model="filter"
            aria-label="筛选分块"
          >
            <option value="all">
              全部内容
            </option>
            <option value="table">
              表格
            </option>
            <option value="image">
              图片与解读
            </option>
          </select>
          <button
            type="button"
            aria-label="上一块"
            :disabled="!visibleRows.some(r => r.i < chosen)"
            @click="reveal(visibleRows.filter(r => r.i < chosen).at(-1)!.i)"
          >
            ↑
          </button>
          <button
            type="button"
            aria-label="下一块"
            :disabled="!visibleRows.some(r => r.i > chosen)"
            @click="reveal(visibleRows.find(r => r.i > chosen)!.i)"
          >
            ↓
          </button>
        </header>
        <ControlStructure
          v-if="tree"
          :chunks="chunks"
          :raw="raw"
          :selected-number="chosen + 1"
          @select="(_, number) => { tree = false; openRow(number - 1) }"
        />
        <div
          v-else
          ref="cards"
        >
          <p v-if="!visibleRows.length">
            没有符合条件的分块。
          </p>
          <button
            v-for="row in visibleRows"
            :key="row.i"
            :data-index="row.i"
            type="button"
            :aria-pressed="row.i === chosen"
            @click="openRow(row.i)"
          >
            <span class="strategy-preview__title">
              <b>{{ String(row.i + 1).padStart(2, '0') }}</b>
              {{ row.pos.section || row.location.label || reason(row.i) }}
              <small>{{ row.pos.token_count ? row.pos.token_count + ' Token' : row.item.content.length + ' 字' }}</small>
            </span>
            <img
              v-if="row.pos.preview_jpeg"
              :src="'data:image/jpeg;base64,' + row.pos.preview_jpeg"
              alt="分块原图"
              loading="lazy"
              @click.stop="zoom = row.pos.preview_jpeg"
            />
            <ChunkReading
              :item="row.item"
              :raw="raw"
            />
            <small>{{ row.pos.section ? row.location.label.replace(row.pos.section + ' · ', '') + ' · ' : '' }}{{ reason(row.i) }}</small>
            <small v-if="row.pos.overlap_text">检索重叠 · {{ row.pos.overlap_text }}</small>
            <small v-if="row.pos.before">前文 {{ row.pos.before }}</small>
            <small v-if="row.pos.after">后文 {{ row.pos.after }}</small>
            <small v-if="row.pos.keywords?.length">关键词 {{ row.pos.keywords.join(' · ') }}</small>
            <small v-if="row.pos.suggested_question">检索问题 {{ row.pos.suggested_question }}</small>
          </button>
        </div>
      </div>
    </div>
    <button
      v-if="zoom"
      class="strategy-preview__zoom"
      aria-label="关闭原图"
      type="button"
      @click="zoom = ''"
    >
      <img
        :src="'data:image/jpeg;base64,' + zoom"
        alt="放大原图"
      />
    </button>
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.strategy-preview {
  &__original {
    padding: 20px; overflow: auto; line-height: 1.9; font-size: 15px; white-space: pre-wrap; overflow-wrap: anywhere;
    > div:not(:empty) { padding: 6px 8px; }
    table { width: 100%; border-collapse: collapse; }
    td { padding: 7px; border: 1px solid $muted; }
    img { display: block; width: 100%; height: clamp(160px, 32vh, 400px); object-fit: contain; }
    [aria-current="true"] { background: $selection; }
  }
  min-width: 0;
  &--large { position: fixed; inset: 12px; padding: 16px; z-index: 100; background: $surface; overflow: auto; }
  &__panes {
    display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-top: 10px; height: 63dvh;
    > div { min-width: 0; min-height: 0; display: flex; flex-direction: column; border: 1px solid $line; border-radius: 9px; }
    strong { padding: 12px; border-bottom: 1px solid $line; }
    > div > div, .control-structure { position: relative; overflow: auto; padding: 10px; flex: 1; max-height: none; }
    button[data-index], > div > div > button { display: grid; grid-template-columns: minmax(0, 1fr); width: 100%; text-align: left; gap: 8px; margin-bottom: 8px; padding: 12px; white-space: pre-wrap; overflow-wrap: anywhere; height: auto; font-size: 14px; line-height: 1.7; }
    img { cursor: zoom-in; max-width: 100%; max-height: 280px; }
    button[aria-pressed=true] { background: $selection; border-color: $green; }
    @media (max-width: 720px) { grid-template-columns: 1fr; grid-template-rows: 1fr 1fr; height: 95dvh; }
  }
  &--compact &__panes { grid-template-columns: minmax(0, 1fr); grid-template-rows: minmax(0, 1fr); height: clamp(290px, 94dvh - 365px, 700px); }
  &__tools { display: flex; gap: 6px; padding: 8px; background: $surface; }
  &__tools input { min-width: 0; flex: 1; }
  &__tools select[aria-label] { width: auto; max-width: 38%; }
  &__title { display: flex; align-items: baseline; gap: 8px; font-weight: 650; }
  &__title b { font-size: 12px; padding: 2px 7px; background: $selection; color: $green; border-radius: 5px; }
  &__title small { margin-left: auto; white-space: nowrap; font-weight: 400; }
  button.strategy-preview__zoom { position: fixed; inset: 0; width: 100%; height: 100%; z-index: 120; background: #10261fdb; cursor: zoom-out; text-align: center; }
  &__zoom img { max-width: 96%; max-height: 96%; }
  &--large &__panes { height: calc(100dvh - 125px); }
}
</style>
