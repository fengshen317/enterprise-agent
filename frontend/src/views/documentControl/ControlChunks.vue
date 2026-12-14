<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref } from 'vue'
import { ApiError } from '../../api/client'
import { listDocumentChunks, type KnowledgeChunkItem, type KnowledgeChunkPage } from '../../api/knowledge'
import { knowledgeLocation } from '../../utils/knowledgeLocation'
import ControlStructure from './ControlStructure.vue'

const props = defineProps<{ documentId: string; versionNumber: number; selectedNumber?: number | null }>()
const emit = defineEmits<{ select: [chunk: KnowledgeChunkItem, number: number]; clear: [] }>()
const PAGE_SIZE = 20
const HTTP_CONFLICT = 409
const page = ref<KnowledgeChunkPage>()
const tree = ref<KnowledgeChunkItem[]>()
const visualFallback = computed(() => {
  const pos = page.value?.chunks[0]?.positions?.[0]
  return pos && typeof pos === 'object' && 'visual_fallback' in pos && pos.visual_fallback === true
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
])

const rows = computed(() => {
  const current = page.value
  return current?.chunks.map((chunk, index) => {
    const locations = (chunk.positions ?? []).map(position => knowledgeLocation([position]).label).filter(Boolean)
    const visualPositions = (chunk.positions ?? []).filter(position => position && typeof position === 'object'
      && !Array.isArray(position) && ('visual_model' in position || (position as Record<string, unknown>).ocr_source === 'vision')) as Record<string, unknown>[]
    const confidences = visualPositions.map(position => position.confidence)
      .filter((value): value is number => typeof value === 'number' && Number.isFinite(value))
    return {
      ...chunk,
      number: (chunk.ordinal ?? current.offset + index) + 1,
      characterCount: chunk.char_count ?? Array.from(chunk.content).length,
      location: [...new Set(locations)].join(' · '),
      reviewReason: reviewLabels.get(String(visualPositions[0]?.review_reason)),
      generated: visualPositions.some(position => position.generated === true),
      visualModel: visualPositions.find(position => typeof position.visual_model === 'string')?.visual_model,
      minimumConfidence: confidences.length ? Math.round(Math.min(...confidences) * 100) : undefined,
    }
  }) ?? []
})

const visibleOffset = ref(0)
const PREFETCH_DISTANCE = 160

function onScroll(): void {
  const el = list.value
  const current = page.value
  if (!el || !el.clientHeight || !current || tree.value) return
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
    const result = await listDocumentChunks(props.documentId, offset, PAGE_SIZE, indexRunId, requests.signal)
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
      const batchLimit = 100
      while (alive && items.length < result.total) {
        const batch = await listDocumentChunks(props.documentId, items.length, batchLimit, result.index_run_id, requests.signal)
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

void load()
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
      </div>
      <button
        type="button"
        :disabled="loading"
        @click="load()"
      >
        {{ batchChanged ? '刷新并返回第一页' : '刷新分块' }}
      </button>
    </header>
    <div
      v-if="hasStructure && page?.index_run_id"
      class="document-control__meta"
    >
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
    </div>
    <p v-if="visualFallback">
      部分图片未完成模型复核，已保留本地识别结果，请对照原件检查。
    </p>
    <div
      v-if="page?.strategy && !tree"
      class="control-chunks__strategy"
    >
      <div class="document-control__meta">
        <strong>当前分块策略</strong>
        <code>{{ page.strategy.id }}</code>
        <span>{{ page.strategy.format }}</span>
      </div>
      <p>{{ page.strategy.description }}</p>
      <dl class="document-control__meta">
        <div><dt>单块上限</dt><dd>{{ page.strategy.max_chunk_characters }} 字符</dd></div>
        <div><dt>长段重叠</dt><dd>{{ page.strategy.long_span_overlap_characters }} 字符</dd></div>
        <div><dt>上下文上限</dt><dd>{{ page.strategy.max_context_characters }} 字符</dd></div>
      </dl>
    </div>
    <p
      v-else-if="page && !tree"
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
      :selected-number="selectedNumber"
      @select="(item, number) => emit('select', item, number)"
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
      >
        <div class="document-control__meta">
          <strong>第 {{ row.number }} 块</strong>
          <span>{{ row.location || '无位置标记' }}</span>
          <span>{{ row.characterCount }} 字符</span>
          <span v-if="row.generated">模型生成描述</span>
          <span v-if="row.reviewReason">视觉复核 · {{ row.reviewReason }}</span>
          <span v-if="row.visualModel">{{ row.visualModel }}</span>
          <span v-if="row.minimumConfidence !== undefined">最低识别置信度 {{ row.minimumConfidence }}%</span>
          <span v-if="!row.available">已停用</span>
        </div>
        <button
          type="button"
          class="control-chunks__content"
          :aria-pressed="selectedNumber === row.number"
          :aria-label="`定位第 ${row.number} 块原文`"
          @click="emit('select', row, row.number)"
        >
          {{ row.content }}
        </button>
      </li>
    </ol>
    <p
      v-else-if="page && !loading"
      class="document-control__muted"
    >
      此版本暂无已索引的分块。
    </p>
    <nav
      v-if="!tree && page && page.total > page.limit"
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

  &__header h3, &__strategy dl, &__strategy dd, &__content { margin: 0; }
  &__header h3, strong { color: $ink; }

  &__strategy {
    padding: 10px 12px;
    background: $surface;
    border: 1px solid $line;
    border-radius: 6px;
  }

  &__strategy p { margin-block: 5px; font-size: 13px; }
  &__strategy dl { gap: 4px 14px; }
  &__strategy dl div { display: flex; flex-wrap: wrap; gap: 4px; }

  &__list {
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

  &__item { padding-block: 10px; }
  &__item + &__item { border-top: 1px solid $line; }
  &__content {
    display: block; width: 100%; margin-top: 6px; padding: 8px 10px; border: 1px solid transparent;
    border-radius: 6px; background: transparent; color: $ink; text-align: left; white-space: pre-wrap;
    line-height: 1.65; cursor: pointer;
  }
  &__content:hover, &__content:focus-visible { border-color: $green; outline: none; }
  &__content[aria-pressed='true'] { border-color: $green; background: $selection; }
  &__pagination { justify-content: flex-end; }
}
</style>
