<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, ref, watch } from 'vue'
import type { KnowledgeChunkItem } from '../../api/knowledge'
import { knowledgeLocation } from '../../utils/knowledgeLocation'
import ControlStructure from './ControlStructure.vue'
import ChunkReading from './ChunkReading.vue'

const PdfSourcePreview = defineAsyncComponent(() => import('../knowledge/PdfSourcePreview.vue'))
const props = defineProps<{ file: File; chunks: KnowledgeChunkItem[]; structured: boolean }>()
type Source = { text: string; table?: number; paragraph?: number }
type Position = {
  preview_jpeg?: string; word_source?: Source[]; paragraph_start?: number; paragraph_end?: number; table?: number
  section?: string; parent_id?: number; before?: string; after?: string; keywords?: string[]
  suggested_question?: string; visual_warning?: string; visual_fallback?: boolean
  generated?: boolean; image?: number; ocr?: boolean; layout_type?: string
}
const rows = computed(() => props.chunks.map((item, i) => ({
  item, i, pos: (item.positions?.[0] ?? {}) as Position, location: knowledgeLocation(item.positions),
})))
const chosen = ref(0)
const current = computed(() => rows.value[chosen.value])
const tree = ref(false)
const raw = ref(false)
const large = ref(false)
const pdf = ref('')
const word = ref<HTMLElement>()
const cards = ref<HTMLElement>()
const page = ref(1)
const source = computed(() => rows.value[0]?.pos.word_source ?? [])
const parents = computed(() => new Set(rows.value.map(row => row.pos.parent_id).filter(Boolean)).size)
watch(() => props.file, (file, _, cleanup) => {
  if (!file.name.toLowerCase().endsWith('.pdf')) return
  const url = URL.createObjectURL(file)
  pdf.value = url
  cleanup(() => { URL.revokeObjectURL(url); pdf.value = '' })
}, { immediate: true })
function matches(block: Source, pos: Position) {
  if (block.table) return pos.table === block.table
  return !!block.paragraph && !!pos.paragraph_start && block.paragraph >= pos.paragraph_start
    && block.paragraph <= (pos.paragraph_end ?? pos.paragraph_start)
}
function select(index: number) {
  const row = rows.value[index]
  if (!row) return
  chosen.value = index
  page.value = row.location.page ?? 1
  const block = source.value.findIndex(item => matches(item, row.pos))
  word.value?.children[block]?.scrollIntoView?.({ block: 'nearest' })
}
async function reveal(index: number) {
  tree.value = false
  select(index)
  await nextTick()
  if (chosen.value === index) cards.value?.querySelectorAll('button')[index]?.scrollIntoView?.({ block: 'nearest' })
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
  if (row.pos.table || row.pos.layout_type === 'image_table') return '表格行组'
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
    :class="{ 'strategy-preview--large': large }"
    @keydown.esc="large = false"
  >
    <div class="parse-config__line">
      <strong>{{ parents ? parents + ' 个父块 · ' : '' }}{{ rows.length }} 个分块</strong>
      <div class="document-control__actions">
        <button
          v-if="structured && parents"
          type="button"
          @click="tree = !tree"
        >
          {{ tree ? '分块列表' : '文档结构' }}
        </button>
        <button
          type="button"
          @click="raw = !raw"
        >
          {{ raw ? '阅读版' : '原始分块' }}
        </button>
        <button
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
    <div class="strategy-preview__panes">
      <div>
        <strong>{{ pdf ? '文件原文' : 'Word 原文 · 按段落与表格显示' }}</strong>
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
        <strong>分块预览 · 第 {{ chosen + 1 }} 块</strong>
        <ControlStructure
          v-if="tree"
          :chunks="chunks"
          :raw="raw"
          :selected-number="chosen + 1"
          @select="(_, number) => select(number - 1)"
        />
        <div
          v-else
          ref="cards"
        >
          <button
            v-for="row in rows"
            :key="row.i"
            type="button"
            :aria-pressed="row.i === chosen"
            @click="select(row.i)"
          >
            <small>#{{ row.i + 1 }} {{ row.location.label }} · {{ reason(row.i) }} · {{ row.item.content.length }} 字</small>
            <img
              v-if="row.pos.preview_jpeg"
              :src="'data:image/jpeg;base64,' + row.pos.preview_jpeg"
              alt="分块原图"
              loading="lazy"
            />
            <ChunkReading
              :item="row.item"
              :raw="raw"
            />
            <small v-if="row.pos.before">前文 {{ row.pos.before }}</small>
            <small v-if="row.pos.after">后文 {{ row.pos.after }}</small>
            <small v-if="row.pos.keywords?.length">关键词 {{ row.pos.keywords.join(' · ') }}</small>
            <small v-if="row.pos.suggested_question">检索问题 {{ row.pos.suggested_question }}</small>
          </button>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.strategy-preview {
  min-width: 0;
  &--large { position: fixed; inset: 12px; padding: 16px; z-index: 100; background: $surface; overflow: auto; }
  &__panes {
    display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-top: 10px; height: 63dvh;
    > div { min-width: 0; min-height: 0; display: flex; flex-direction: column; border: 1px solid $line; border-radius: 9px; }
    strong { padding: 12px; border-bottom: 1px solid $line; }
    > div > div, .control-structure { position: relative; overflow: auto; padding: 10px; flex: 1; max-height: none; }
    button { display: grid; width: 100%; text-align: left; gap: 8px; margin-bottom: 8px; padding: 12px; white-space: pre-wrap; overflow-wrap: anywhere; height: auto; }
    img { max-width: 100%; max-height: 280px; }
    button[aria-pressed=true] { background: $selection; border-color: $green; }
    @media (max-width: 720px) { grid-template-columns: 1fr; grid-template-rows: 1fr 1fr; height: 95dvh; }
  }
  &--large &__panes { height: calc(100dvh - 125px); }
}
</style>
