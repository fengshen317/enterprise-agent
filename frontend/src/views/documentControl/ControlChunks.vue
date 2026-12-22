<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { ApiError } from '../../api/client'
import { chunkFigureUrl, listDocumentChunks, type KnowledgeChunkItem, type KnowledgeChunkPage } from '../../api/knowledge'
import { knowledgeLocation } from '../../utils/knowledgeLocation'
import ChunkReading from './ChunkReading.vue'
import ControlStructure from './ControlStructure.vue'

const props = defineProps<{
  documentId: string; versionNumber: number; selectedNumber?: number | null; sourcePage?: number; pageText?: string
  anchor?: { index: number; run: string }
}>()
const emit = defineEmits<{ select: [chunk: KnowledgeChunkItem, number: number]; clear: []; anchor: [index: number, run: string] }>()
function choose(item: KnowledgeChunkItem, number: number) {
  if (page.value?.index_run_id) emit('anchor', number - 1, page.value.index_run_id)
  emit('select', item, number)
}
const PAGE_SIZE = 20
const HTTP_CONFLICT = 409
const page = ref<KnowledgeChunkPage>()
const raw = ref(false)
const expandedOcr = ref(new Set<number>())
const OCR_PREVIEW_CHARS = 140
const OCR_PREVIEW_LINES = 4

function toggleOcr(number: number): void {
  if (!expandedOcr.value.delete(number)) expandedOcr.value.add(number)
}
const zoom = ref<HTMLDialogElement>()
const enlarged = ref('')
const unavailable = ref(new Set<string>())

function enlarge(url: string): void {
  enlarged.value = url
  zoom.value?.showModal()
}
const follow = ref(true)
const toolsOpen = ref(false)
const tree = ref<KnowledgeChunkItem[]>()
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
const hasStructure = computed(() => {
  const pos = page.value?.chunks[0]?.positions?.[0]
  return pos && typeof pos === 'object' && 'parent_id' in pos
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

const allRows = computed(() => {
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
    // 长 OCR 仍保留原始内容，默认收起只为让邻近的图文对照不被杂字挤走。
    const noisy = position?.ocr_warning === 'noise' && position.ocr_source === 'image'
      && (chunk.content.length > OCR_PREVIEW_CHARS || chunk.content.split('\n').length > OCR_PREVIEW_LINES)
    return {
      ...chunk, noisy,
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

const visibleOffset = ref(0)
const PREFETCH_DISTANCE = 160
const BATCH_SIZE = 100
const MIN_ANCHOR = 8
const MAX_ANCHOR = 24
function normalize(value: string): string {
  return value.normalize('NFKC').replace(/[\s|]+/g, '')
}
function matchesText(chunk: KnowledgeChunkItem, text: string): boolean {
  const pos = chunk.positions?.[0] as Record<string, unknown> | undefined
  const caption = typeof pos?.image_context === 'string' ? pos.image_context : ''
  const body = chunk.content.replace(/^章节：[^\n]*\n/, '')
  return [caption, ...body.split('\n')].some(line => {
    const value = normalize(line)
    const size = Math.min(MAX_ANCHOR, value.length)
    if (size < MIN_ANCHOR) return false
    return text.includes(value.slice(0, size)) || text.includes(value.slice(-size))
  })
}
const byPage = computed(() => !!props.sourcePage && allRows.value.some(row => row.pages.length))
const canFollow = computed(() => byPage.value || (props.sourcePage && props.pageText !== undefined))
const comparing = computed(() => canFollow.value && follow.value && !tree.value)
const rows = computed(() => {
  if (!comparing.value) return allRows.value
  const text = normalize(props.pageText ?? '')
  return allRows.value.filter(row => row.pages.length
    ? row.pages.includes(props.sourcePage!) : !!text && matchesText(row, text))
})

// 浏览全部分块时，左侧页码变化不应打断右侧的连续阅读。
watch(() => comparing.value ? props.sourcePage : undefined, () => {
  if (list.value) list.value.scrollTop = 0
  visibleOffset.value = page.value?.offset ?? 0
})

// 只有切换阅读方式时才主动对齐右栏，原文页码回传不应抢走用户的滚动位置。
watch([follow, raw], () => {
  const host = list.value
  const row = host?.querySelector<HTMLElement>('.control-chunks__content[aria-pressed="true"]')?.parentElement
  if (!host || !row || !host.clientHeight) return
  host.scrollTop = row.offsetTop - (host.firstElementChild as HTMLElement).offsetTop
}, { flush: 'post' })

// PDF 按物理页顺序写入，读到后一页即停止。Word 没有原生页号，逐批查找文字锚点。
watch([comparing, () => props.sourcePage, loading, () => page.value?.chunks.length], () => {
  const current = page.value
  if (!alive || !comparing.value || loading.value || error.value || !current?.index_run_id) return
  const next = current.offset + current.chunks.length
  if (next >= current.total || !current.chunks.length) return
  if (byPage.value && allRows.value.some(row => row.pages.some(number => number > props.sourcePage!))) return
  void load(next, current.index_run_id, false, true)
}, { flush: 'post' })

function onScroll(): void {
  const el = list.value
  const current = page.value
  if (!el || !el.clientHeight || !current || tree.value || comparing.value) return
  const bottom = el.scrollHeight - el.scrollTop - el.clientHeight
  const start = (el.firstElementChild as HTMLElement | null)?.offsetTop ?? 0
  let offset = current.offset
  for (let i = current.limit; i < current.chunks.length; i += current.limit) {
    const row = el.children[i] as HTMLElement | undefined
    if (!row) break
    if (bottom > 1 && row.offsetTop - start > el.scrollTop + el.clientHeight / 3) break
    offset = current.offset + i
  }
  visibleOffset.value = offset
  const next = current.offset + current.chunks.length
  if (!loading.value && !error.value && bottom <= PREFETCH_DISTANCE && next < current.total) {
    void load(next, current.index_run_id ?? undefined, false, true)
  }
}

async function load(offset = 0, indexRunId?: string, structure = false, append = false): Promise<void> {
  if (loading.value) return
  loading.value = true
  tree.value = undefined
  error.value = ''
  batchChanged.value = false
  try {
    const limit = append && comparing.value ? BATCH_SIZE : PAGE_SIZE
    const result = await listDocumentChunks(props.documentId, offset, limit, indexRunId, requests.signal)
    if (append && page.value) {
      const current = page.value
      if (result.index_run_id !== current.index_run_id || current.total !== result.total) {
        throw new ApiError('分块索引批次已变化', HTTP_CONFLICT)
      }
      if (result.offset !== offset || !result.chunks.length) throw new Error('分块读取不完整，请重试。')
      if (alive) current.chunks.push(...result.chunks)
      return
    }
    if (structure && result.index_run_id) {
      // 同一章节可能跨分页，按批次读取，避免拼入另一版内容。
      const items = [...result.chunks]
      while (alive && items.length < result.total) {
        const batch = await listDocumentChunks(props.documentId, items.length, BATCH_SIZE, result.index_run_id, requests.signal)
        if (!batch.chunks.length || batch.index_run_id !== result.index_run_id || batch.offset !== items.length) {
          throw new Error('结构读取不完整，请刷新分块。')
        }
        items.push(...batch.chunks)
      }
      if (alive) tree.value = items
    }
    if (alive) {
      if (list.value) list.value.scrollTop = 0
      // 分页或刷新后不保留旧批次的选中块，避免原文继续显示过时的位置。
      emit('clear')
      visibleOffset.value = result.offset
      expandedOcr.value.clear()
      page.value = result
    }
  } catch (value) {
    if (!alive) return
    if ((append || indexRunId) && value instanceof ApiError && value.status === HTTP_CONFLICT) {
      page.value = undefined
      emit('clear')
      batchChanged.value = true
      error.value = '分块索引批次已变化，请刷新后从第一页查看。'
    } else {
      if (value instanceof ApiError && (value.status === 403 || value.status === 404)) {
        page.value = undefined
        emit('clear')
      }
      error.value = value instanceof Error ? value.message : '无法读取分块明细，请重试。'
    }
  } finally {
    if (alive) {
      loading.value = false
      await nextTick()
      if (alive && !error.value) onScroll()
    }
  }
}

async function turnPage(direction: -1 | 1): Promise<void> {
  const current = page.value
  if (!current) return
  const offset = visibleOffset.value + direction * current.limit
  // 按钮翻到尚未加载的相邻页也采用追加，保留向上回滚的路径。
  if (offset === current.offset + current.chunks.length && direction === 1 && offset < current.total) {
    await load(offset, current.index_run_id ?? undefined, false, true)
    if (!alive || error.value || page.value !== current) return
  }
  const el = list.value
  const target = el?.children[offset - current.offset] as HTMLElement | undefined
  if (el && target) {
    el.scrollTop = target.offsetTop - (el.firstElementChild as HTMLElement).offsetTop
    visibleOffset.value = offset
    return
  }
  if (offset >= 0 && offset < current.total) {
    // 返回第一页也沿用同一批分块，避免重新解析完成时混读两个索引批次。
    void load(offset, current.index_run_id ?? undefined)
  }
}

async function openAtAnchor() {
  const target = props.anchor
  if (!target) return load()
  follow.value = false
  const offset = Math.floor(target.index / PAGE_SIZE) * PAGE_SIZE
  await load(offset, target.run)
  const item = page.value?.chunks[target.index - offset]
  if (!alive || !item || item.ordinal !== target.index || page.value?.index_run_id !== target.run) return
  choose(item, target.index + 1)
  const el = list.value
  const row = el?.children[target.index - offset] as HTMLElement | undefined
  if (el && row) el.scrollTop = row.offsetTop - (el.firstElementChild as HTMLElement).offsetTop
}
void openAtAnchor()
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
        <h3>{{ tree ? '文档结构' : '分块明细' }}</h3>
        <span v-if="comparing">第 {{ sourcePage }} 页 · {{ byPage ? '' : '文字匹配 ' }}{{ rows.length }} 块</span>
        <span v-else>V{{ page?.version_number ?? versionNumber }}</span>
        <span v-if="page && !comparing">共 {{ page.total }} 块</span>
      </div>
      <div class="document-control__meta">
        <button
          v-if="canFollow && !tree"
          type="button"
          :aria-label="follow ? '全部分块' : '跟随原文'"
          @click="follow = !follow"
        >
          {{ follow ? '全部分块' : '跟随原文' }}
        </button>
        <button
          v-if="page"
          type="button"
          :aria-label="raw ? '返回阅读版' : '原始分块'"
          @click="raw = !raw"
        >
          {{ raw ? '返回阅读版' : '原始分块' }}
        </button>
        <button
          v-if="!tree"
          type="button"
          :aria-expanded="toolsOpen"
          @click="toolsOpen = !toolsOpen"
        >
          {{ toolsOpen ? '收起选项' : '更多' }}
        </button>
      </div>
    </header>
    <div
      v-show="toolsOpen || tree || error"
      class="document-control__meta"
    >
      <button
        type="button"
        :disabled="loading"
        @click="load()"
      >
        {{ batchChanged ? '刷新并返回第一页' : '刷新分块' }}
      </button>
      <template v-if="hasStructure && page?.index_run_id">
        <button
          type="button"
          :aria-pressed="!tree"
          :disabled="loading"
          @click="tree = undefined"
        >
          分块列表
        </button>
        <button
          type="button"
          :aria-pressed="!!tree"
          :disabled="loading || !!tree"
          @click="load(0, page.index_run_id, true)"
        >
          文档结构
        </button>
      </template>
    </div>
    <p
      v-if="reviewStatus"
      class="control-chunks__status"
    >
      {{ reviewStatus }}
    </p>
    <details
      v-if="page?.strategy && !tree"
      v-show="toolsOpen"
      class="control-chunks__strategy"
    >
      <summary>当前分块策略 · {{ page.strategy.format }}</summary>
      <div class="document-control__meta">
        <code>{{ page.strategy.id }}</code>
        <span>{{ page.strategy.format }}</span>
      </div>
      <p>{{ page.strategy.description }}</p>
      <dl class="document-control__meta">
        <div><dt>单块上限</dt><dd>{{ page.strategy.max_chunk_characters }} 字符</dd></div>
        <div><dt>长段重叠</dt><dd>{{ page.strategy.long_span_overlap_characters }} 字符</dd></div>
        <div><dt>上下文上限</dt><dd>{{ page.strategy.max_context_characters }} 字符</dd></div>
      </dl>
    </details>
    <p
      v-else-if="page && !tree && toolsOpen"
      class="document-control__muted"
    >
      暂无可显示的分块策略。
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
    <ControlStructure
      v-if="tree"
      :chunks="tree"
      :raw="raw"
      :selected-number="selectedNumber"
      @select="choose"
    />
    <ol
      v-else-if="rows.length"
      ref="list"
      class="control-chunks__list"
      aria-label="分块列表"
      tabindex="0"
      @scroll.passive="onScroll"
    >
      <li
        v-for="row in rows"
        :key="row.number"
        class="control-chunks__item"
        :class="{ 'control-chunks__item--panel': row.isPart && row.figure && !raw && !unavailable.has(row.figure),
                  'control-chunks__item--screen': row.screen && !raw,
                  'control-chunks__item--edges': row.flowEdges && !raw,
                  'control-chunks__item--compact': row.compactFigure && !raw && row.figure && !unavailable.has(row.figure) }"
      >
        <div class="document-control__meta">
          <strong>第 {{ row.number }} 块</strong>
          <span v-if="!comparing || toolsOpen">{{ row.location || '无位置标记' }}</span>
          <span v-else>{{ row.type }}</span>
          <span v-if="!comparing || toolsOpen">{{ row.characterCount }} 字符</span>
          <template v-if="toolsOpen">
            <span v-if="row.generated && !row.flowEdges">模型生成描述</span>
            <span v-if="row.reviewReason">视觉复核 · {{ row.reviewReason }}</span>
            <span v-if="row.visualModel">{{ row.visualModel }}</span>
          </template>
          <span v-if="row.minimumConfidence !== undefined">最低识别置信度 {{ row.minimumConfidence }}%</span>
          <span v-if="!row.available">已停用</span>
        </div>
        <button
          v-if="row.figure && !raw && !unavailable.has(row.figure)"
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
          v-else-if="row.figure && !raw"
          class="document-control__muted"
        >图片未加载，请对照左侧原文</span>
        <button
          type="button"
          class="control-chunks__content"
          :aria-pressed="selectedNumber === row.number"
          :aria-label="`定位第 ${row.number} 块原文`"
          @click="choose(row.original, row.number)"
        >
          <ChunkReading
            :item="row.original"
            :raw="raw"
            :collapsed="row.noisy && !raw && !expandedOcr.has(row.number)"
          />
        </button>
        <button
          v-if="row.noisy && !raw"
          type="button"
          class="control-chunks__expand"
          :aria-expanded="expandedOcr.has(row.number)"
          @click="toggleOcr(row.number)"
        >
          {{ expandedOcr.has(row.number) ? '收起识别文字' : '展开全部识别文字' }}
        </button>
      </li>
    </ol>
    <p
      v-else-if="page && !loading"
      class="document-control__muted"
    >
      {{ comparing && page.total ? (byPage ? '本页没有对应分块' : '本页未匹配到文字，可查看全部分块') : '此版本暂无已索引的分块。' }}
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
    <nav
      v-if="!comparing && !tree && page && page.total > page.limit"
      class="control-chunks__pagination"
      aria-label="分块分页"
    >
      <button
        type="button"
        :disabled="loading || visibleOffset === 0"
        @click="turnPage(-1)"
      >
        上一页
      </button>
      <span
        class="document-control__muted"
        aria-live="polite"
      >{{ loading ? '加载中… ' : '' }}第 {{ Math.floor(visibleOffset / page.limit) + 1 }} / {{ Math.ceil(page.total / page.limit) }} 页</span>
      <button
        type="button"
        :disabled="loading || visibleOffset + page.limit >= page.total"
        @click="turnPage(1)"
      >
        下一页
      </button>
    </nav>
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

  &__header, &__pagination {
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
  &__header h3, &__strategy dl, &__strategy dd, &__content { margin: 0; }
  &__header h3, strong { color: $ink; }

  &__strategy {
    padding: 5px 10px;
    summary { cursor: pointer; color: $green; font-size: 13px; }
    background: $surface;
    border: 1px solid $line;
    border-radius: 6px;
  }

  &__strategy p { margin-block: 5px; font-size: 13px; }
  &__strategy dl { gap: 4px 14px; }
  &__strategy dl div { display: flex; flex-wrap: wrap; gap: 4px; }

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
  &__expand {
    grid-column: 1 / -1; justify-self: start; margin: 2px 10px; padding: 4px 0;
    color: $green; font-size: 13px; border: none; background: transparent; cursor: pointer;
    &:hover { text-decoration: underline; }
  }
  &__pagination { justify-content: flex-end; padding: 6px 10px; border-top: 1px solid $line; }
}
</style>
