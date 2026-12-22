<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref } from 'vue'
import { ApiError } from '../../api/client'
import { chunkFigureUrl, listDocumentChunks, type KnowledgeChunkItem, type KnowledgeChunkPage } from '../../api/knowledge'
import { knowledgeLocation } from '../../utils/knowledgeLocation'
import ChunkReading from './ChunkReading.vue'

const props = defineProps<{
  documentId: string; versionNumber: number; selectedNumber?: number | null
  anchor?: { index: number; run: string }
}>()
const emit = defineEmits<{ select: [chunk: KnowledgeChunkItem, number: number]; clear: []; anchor: [index: number, run: string] }>()
function choose(item: KnowledgeChunkItem, number: number) {
  pendingAnchor = undefined
  if (page.value?.index_run_id) emit('anchor', number - 1, page.value.index_run_id)
  emit('select', item, number)
}
const BATCH_SIZE = 100
const HTTP_CONFLICT = 409
const page = ref<KnowledgeChunkPage>()
let pendingAnchor = props.anchor
const OCR_PREVIEW_CHARS = 140
const OCR_PREVIEW_LINES = 4
const zoom = ref<HTMLDialogElement>()
const enlarged = ref('')
const unavailable = ref(new Set<string>())

function enlarge(url: string): void {
  enlarged.value = url
  zoom.value?.showModal()
}
const reviewStatus = computed(() => {
  const pos = page.value?.chunks[0]?.positions?.[0] as Record<string, unknown> | undefined
  if (!pos) return ''
  const summary = pos.visual_review as Record<string, unknown> | undefined
  const count = summary?.candidates
  const done = summary?.completed
  const parts: string[] = []
  if (typeof count === 'number' && count > 0 && typeof done === 'number' && done >= 0 && done <= count) {
    parts.push('已复核 ' + done + ' / ' + count + ' 张候选图')
    if (typeof summary?.focused === 'number' && summary.focused > 0 && summary.focused <= done) {
      parts.push(summary.focused + ' 张为局部复核')
    }
    const { reused, retries, failed, skipped } = summary ?? {}
    if (typeof reused === 'number' && reused > 0 && reused <= done) parts.push('复用 ' + reused + ' 张')
    if (typeof retries === 'number' && retries > 0) parts.push('重试 ' + retries + ' 次')
    if (typeof failed === 'number' && failed > 0) parts.push('失败 ' + failed + ' 张')
    if (typeof skipped === 'number' && skipped > 0) parts.push('跳过 ' + skipped + ' 张')
    if (summary?.budget_reached) parts.push('已达复核时限')
  }
  if (typeof pos.visual_warning === 'string') parts.push(pos.visual_warning)
  if (pos.visual_fallback) parts.push(parts.length ? '其余图片沿用本地识别结果' : '部分图片未完成复核，已保留本地识别结果')
  return parts.join(' · ')
})
const list = ref<HTMLOListElement>()
const loading = ref(false)
const error = ref('')
const batchChanged = ref(false)
const requests = new AbortController()
let alive = true

const reviewLabels = new Map([
  ['diagram', '疑似流程图或结构图'],
  ['noise', 'OCR 噪声较多'],
  ['sparse', 'OCR 文字偏少'],
  ['table', '疑似表格'],
  ['deep', '深度解析'],
  ['precise', '精细解析'],
])

const rows = computed(() => {
  const current = page.value
  return current?.chunks.map((chunk, index) => {
    const position = chunk.positions?.[0] as Record<string, unknown> | undefined
    const figure = position?.has_figure === true && current.index_run_id && chunk.ordinal != null
      ? chunkFigureUrl(props.documentId, current.index_run_id, chunk.ordinal) : ''
    const locations = (chunk.positions ?? []).map(position => knowledgeLocation([position]).label).filter(Boolean)
    const visualPositions = (chunk.positions ?? []).filter(position => position && typeof position === 'object'
      && !Array.isArray(position) && ('visual_model' in position || (position as Record<string, unknown>).ocr_source === 'vision')) as Record<string, unknown>[]
    const confidences = visualPositions.map(position => position.confidence)
      .filter((value): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 1)
    // 长 OCR 的原图采用紧凑缩略图，为完整识别文字保留阅读空间。
    const noisy = position?.ocr_warning === 'noise' && position.ocr_source === 'image'
      && (chunk.content.length > OCR_PREVIEW_CHARS || chunk.content.split('\n').length > OCR_PREVIEW_LINES)
    return {
      ...chunk,
      pages: (chunk.positions ?? []).flatMap(position => {
        const number = knowledgeLocation([position]).page
        return number ? [number] : []
      }),
      original: chunk,
      figure,
      number: (chunk.ordinal ?? current.offset + index) + 1,
      characterCount: chunk.char_count ?? Array.from(chunk.content).length,
      location: [...new Set(locations)].join(' · '),
      isPart: Boolean(position?.figure_part) || position?.layout_type === 'highlight' || position?.layout_type === 'image_panel',
      screen: position?.layout_type === 'image_panel',
      highlight: position?.layout_type === 'highlight',
      compactFigure: (noisy && position?.layout_type !== 'image_panel')
        || position?.layout_type === 'image_table' || position?.figure_type === 'architecture',
      flowEdges: position?.layout_type === 'flow_edges',
      type: position?.layout_type === 'image_table' ? '图片表格' : position?.layout_type === 'flow_edges' ? '连线解读'
        : position?.generated ? '图表解读' : position?.ocr_source === 'vision' ? '视觉识别'
          : position?.ocr ? '图片识别' : position?.table ? '表格' : '正文',
      reviewReason: reviewLabels.get(String(visualPositions[0]?.review_reason)),
      generated: visualPositions.some(position => position.generated === true),
      visualModel: visualPositions.find(position => typeof position.visual_model === 'string')?.visual_model,
      minimumConfidence: confidences.length ? Math.round(Math.min(...confidences) * 100) : undefined,
    }
  }) ?? []
})

async function load(target?: typeof props.anchor): Promise<void> {
  if (loading.value) return
  loading.value = true
  emit('clear')
  page.value = undefined
  error.value = ''
  batchChanged.value = false
  pendingAnchor = target
  let offset = 0
  let indexRunId = target?.run
  try {
    // 从第一块开始逐批追加，原文翻页与分块列表的加载、排序无关。
    while (alive) {
      const result = await listDocumentChunks(props.documentId, offset, BATCH_SIZE, indexRunId, requests.signal)
      if (!alive) return
      const current = page.value
      if ((indexRunId && result.index_run_id !== indexRunId)
        || (current && (result.index_run_id !== current.index_run_id || result.total !== current.total))) {
        throw new ApiError('分块索引批次已变化', HTTP_CONFLICT)
      }
      if (result.offset !== offset || offset + result.chunks.length > result.total
        || (!result.chunks.length && offset < result.total)
        || result.chunks.some((item, index) => item.ordinal != null && item.ordinal !== offset + index)
        || (!result.index_run_id && offset + result.chunks.length < result.total && result.chunks.length !== result.limit)) {
        throw new Error('分块读取不完整，请重试。')
      }
      if (current) {
        current.chunks.push(...result.chunks)
      } else {
        page.value = { ...result, chunks: [...result.chunks] }
      }
      if (pendingAnchor && result.index_run_id === pendingAnchor.run) {
        const index = pendingAnchor.index
        const item = result.chunks[index - offset]
        if (item?.ordinal === index) {
          choose(item, index + 1)
          await nextTick()
          const host = list.value
          const row = host?.children[index] as HTMLElement | undefined
          if (host && row) host.scrollTop = row.offsetTop - (host.firstElementChild as HTMLElement).offsetTop
        }
      }
      offset += result.chunks.length
      if (offset >= result.total) return
      indexRunId = result.index_run_id ?? undefined
    }
  } catch (value) {
    if (!alive) return
    if ((offset > 0 || indexRunId) && value instanceof ApiError && value.status === HTTP_CONFLICT) {
      page.value = undefined
      emit('clear')
      batchChanged.value = true
      error.value = '分块索引批次已变化，请重新加载。'
    } else {
      if (value instanceof ApiError && (value.status === 403 || value.status === 404)) {
        page.value = undefined
        emit('clear')
      }
      error.value = value instanceof Error ? value.message : '无法读取分块明细，请重试。'
    }
  } finally {
    if (alive) loading.value = false
  }
}

void load(props.anchor)
onBeforeUnmount(() => {
  alive = false
  requests.abort()
})
</script>

<template>
  <section
    class="control-chunks"
    aria-label="分块明细"
    :aria-busy="loading"
  >
    <header class="control-chunks__header">
      <div class="document-control__meta">
        <h3>分块明细</h3>
        <span>V{{ page?.version_number ?? versionNumber }}</span>
        <span v-if="page">共 {{ page.total }} 块</span>
        <span
          v-if="page && loading && rows.length < page.total"
          role="status"
        >已读取 {{ rows.length }} 块，正在继续加载…</span>
      </div>
    </header>
    <div
      v-if="error"
      class="document-control__meta"
    >
      <button
        type="button"
        :disabled="loading"
        @click="load()"
      >
        {{ batchChanged ? '重新加载分块' : '重试' }}
      </button>
    </div>
    <p
      v-if="reviewStatus"
      class="control-chunks__status"
    >
      {{ reviewStatus }}
    </p>
    <p
      v-if="error"
      class="document-control__error"
      role="alert"
    >
      {{ error }}
    </p>
    <p
      v-else-if="loading && !rows.length"
      class="document-control__muted"
      role="status"
    >
      正在读取分块明细…
    </p>
    <ol
      v-if="rows.length"
      ref="list"
      class="control-chunks__list"
      aria-label="分块列表"
      tabindex="0"
    >
      <li
        v-for="row in rows"
        :key="row.number"
        class="control-chunks__item"
        :class="{ 'control-chunks__item--panel': row.isPart && row.figure && !unavailable.has(row.figure),
                  'control-chunks__item--screen': row.screen,
                  'control-chunks__item--edges': row.flowEdges,
                  'control-chunks__item--compact': row.compactFigure && row.figure && !unavailable.has(row.figure) }"
      >
        <div class="document-control__meta">
          <strong>第 {{ row.number }} 块</strong>
          <span>{{ row.type }}</span>
          <span>{{ row.location || '无位置标记' }}</span>
          <span>{{ row.characterCount }} 字符</span>
          <span v-if="row.generated && !row.flowEdges">模型生成描述</span>
          <span v-if="row.reviewReason">视觉复核 · {{ row.reviewReason }}</span>
          <span v-if="row.visualModel">{{ row.visualModel }}</span>
          <span v-if="row.minimumConfidence !== undefined">最低识别置信度 {{ row.minimumConfidence }}%</span>
          <span v-if="!row.available">已停用</span>
        </div>
        <button
          v-if="row.figure && !unavailable.has(row.figure)"
          type="button"
          class="control-chunks__figure"
          :aria-label="'放大第 ' + row.number + ' 块原图'"
          @click="enlarge(row.figure)"
        >
          <img
            :src="row.figure"
            alt=""
            loading="lazy"
            decoding="async"
            @error="unavailable.add(row.figure)"
          />
          <span>{{ row.highlight ? '放大局部' : row.screen ? '放大截图' : row.isPart ? '放大分图' : row.pages.length ? '放大原文页' : '放大插图' }}</span>
        </button>
        <span
          v-else-if="row.figure"
          class="document-control__muted"
        >图片未加载，请对照左侧原文</span>
        <button
          type="button"
          class="control-chunks__content"
          :aria-pressed="selectedNumber === row.number"
          :aria-label="`定位第 ${row.number} 块原文`"
          @click="choose(row.original, row.number)"
        >
          <ChunkReading :item="row.original" />
        </button>
      </li>
    </ol>
    <p
      v-else-if="page && !loading"
      class="document-control__muted"
    >
      此版本暂无已索引的分块。
    </p>
    <dialog
      ref="zoom"
      class="control-chunks__zoom"
      aria-label="原图预览"
      @close="enlarged = ''"
      @keydown.esc.stop
      @click.self="zoom?.close()"
    >
      <button
        type="button"
        @click="zoom?.close()"
      >
        关闭原图
      </button>
      <img
        v-if="enlarged"
        :src="enlarged"
        alt="原文可见区域"
      />
    </dialog>
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
@use '../../styles/knowledge';

.control-chunks {
  display: grid;
  gap: 10px;
  padding-block: 12px 2px;
  border-top: 1px solid $line;
  overflow-wrap: anywhere;

  &__header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 8px;
  }

  .document-control__meta {
    display: flex; flex-wrap: wrap; align-items: center; gap: 7px; color: $muted; font-size: 12px;
  }
  .document-control__meta button, &__pagination button, &__zoom button {
    @include knowledge.row-action;
    cursor: pointer;
    &:disabled { cursor: not-allowed; opacity: .58; }
  }
  .document-control__muted { margin: 0; color: $muted; font-size: 13px; }
  &__header h3 { font-size: 16px; }
  &__header h3, &__content { margin: 0; }
  &__header h3, strong { color: $ink; }

  &__status { margin: 0; padding: 4px 12px; font-size: 12px; color: $muted; line-height: 1.6; }
  &__list {
    container-type: inline-size;
    max-height: 45dvh;
    margin: 0;
    padding: 0 12px;
    overflow-y: auto;
    overscroll-behavior: contain;
    list-style: none;
    border: 1px solid $line;
    border-radius: 6px;
    background: $surface;
  }

  &__figure {
    display: block; position: relative; width: calc(100% - 20px); margin: 10px;
    border: 1px solid $line; border-radius: 8px; padding: 0; background: $surface;
    cursor: zoom-in; overflow: hidden;
    img { display: block; width: 100%; height: clamp(160px, 26vh, 260px); object-fit: contain; }
    span { position: absolute; bottom: 6px; right: 6px; padding: 3px 8px; background: $selection; color: $green; border-radius: 5px; font-size: 12px; }
  }
  &__zoom {
    border: 1px solid $line; border-radius: 12px; background: $surface; padding: 12px;
    &::backdrop { background: rgb(10 24 18 / 65%); }
    button { display: block; margin: 0 0 8px auto; }
    img { display: block; max-width: 90vw; max-height: 80vh; object-fit: contain; }
  }
  &__item { padding-block: 14px; }
  &__item:has([aria-pressed='true']) { box-shadow: inset 3px 0 $green; background: $selection; }
  &__item > .document-control__meta { padding-inline: 10px; font-size: 12px; }
  &__header { min-height: 48px; border-bottom: 1px solid $line; padding-bottom: 5px; }
  &__item + &__item { border-top: 1px solid $line; }
  &__item + &__item--edges { border-top-style: dashed; }
  &__item--compact {
    display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center;
    > .control-chunks__content { min-width: 0; grid-column: 1 / -1; }
    > .control-chunks__figure {
      display: flex; align-items: center; width: auto; margin: 0 10px 4px;
      img { width: 62px; height: 38px; }
      span { position: static; margin: 4px; }
    }
  }
  @container (min-width: 420px) {
    &__item--panel {
      display: grid;
      grid-template-columns: minmax(145px, 38%) minmax(0, 1fr);
      align-items: center;
      > .document-control__meta { grid-column: 1 / -1; }
      .control-chunks__figure img { height: 150px; }
      .control-chunks__figure span { display: block; position: static; background: $paper; }
      .control-chunks__content { min-width: 0; }
    }
    &__item--screen {
      align-items: start;
      .control-chunks__figure img { height: auto; max-height: min(48dvh, 400px); }
    }
  }
  &__content {
    display: block; width: 100%; margin-top: 4px; padding: 4px 10px; border: 1px solid transparent;
    border-radius: 6px; background: transparent; color: $ink; text-align: left; white-space: pre-wrap;
    font-size: 14px; line-height: 1.65; cursor: pointer;
  }
  &__content:hover, &__content:focus-visible { border-color: $green; outline: none; }
  &__content[aria-pressed='true'] { background: $selection; }
}
</style>
