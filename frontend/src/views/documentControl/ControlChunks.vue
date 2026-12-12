<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { ApiError } from '../../api/client'
import { listDocumentChunks, type KnowledgeChunkItem, type KnowledgeChunkPage } from '../../api/knowledge'
import { knowledgeLocation } from '../../utils/knowledgeLocation'

const props = defineProps<{ documentId: string; versionNumber: number; selectedNumber?: number | null }>()
const emit = defineEmits<{ select: [chunk: KnowledgeChunkItem, number: number]; clear: [] }>()
const PAGE_SIZE = 20
const HTTP_CONFLICT = 409
const page = ref<KnowledgeChunkPage>()
const list = ref<HTMLOListElement>()
const loading = ref(false)
const error = ref('')
const batchChanged = ref(false)
let alive = true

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
      generated: visualPositions.some(position => position.generated === true),
      visualModel: visualPositions.find(position => typeof position.visual_model === 'string')?.visual_model,
      minimumConfidence: confidences.length ? Math.round(Math.min(...confidences) * 100) : undefined,
    }
  }) ?? []
})

async function load(offset = 0, indexRunId?: string): Promise<void> {
  if (loading.value) return
  loading.value = true
  error.value = ''
  batchChanged.value = false
  try {
    const result = await listDocumentChunks(props.documentId, offset, PAGE_SIZE, indexRunId)
    if (alive) {
      if (list.value) list.value.scrollTop = 0
      // 分页或刷新后不保留旧批次的选中块，避免原文继续显示过时的位置。
      emit('clear')
      page.value = result
    }
  } catch (value) {
    if (!alive) return
    if (indexRunId && value instanceof ApiError && value.status === HTTP_CONFLICT) {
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
    if (alive) loading.value = false
  }
}

function turnPage(direction: -1 | 1): void {
  const current = page.value
  if (!current) return
  const offset = current.offset + direction * current.limit
  if (offset >= 0 && offset < current.total) {
    // 返回第一页也沿用同一批分块，避免重新解析完成时混读两个索引批次。
    void load(offset, current.index_run_id ?? undefined)
  }
}

void load()
onBeforeUnmount(() => { alive = false })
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
      v-if="page?.strategy"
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
      v-else-if="page"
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
      v-else-if="loading"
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
      >
        <div class="document-control__meta">
          <strong>第 {{ row.number }} 块</strong>
          <span>{{ row.location || '无位置标记' }}</span>
          <span>{{ row.characterCount }} 字符</span>
          <span v-if="row.generated">模型生成描述</span>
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
      v-if="page && page.total > page.limit"
      class="control-chunks__pagination"
      aria-label="分块分页"
    >
      <button
        type="button"
        :disabled="loading || page.offset === 0"
        @click="turnPage(-1)"
      >
        上一页
      </button>
      <span
        class="document-control__muted"
        aria-live="polite"
      >第 {{ Math.floor(page.offset / page.limit) + 1 }} / {{ Math.ceil(page.total / page.limit) }} 页</span>
      <button
        type="button"
        :disabled="loading || page.offset + page.limit >= page.total"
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
