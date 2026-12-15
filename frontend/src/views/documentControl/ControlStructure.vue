<script setup lang="ts">
import { computed } from 'vue'
import type { KnowledgeChunkItem } from '../../api/knowledge'
import { knowledgeLocation } from '../../utils/knowledgeLocation'
import ChunkReading from './ChunkReading.vue'

const props = defineProps<{ raw?: boolean; chunks: KnowledgeChunkItem[]; selectedNumber?: number | null }>()
const emit = defineEmits<{ select: [item: KnowledgeChunkItem, number: number] }>()
const parents = computed(() => {
  const groups = new Map<number, {
    title: string
    source: string
    children: { item: KnowledgeChunkItem; number: number; kind: string }[]
  }>()
  props.chunks.forEach((item, index) => {
    const pos = item.positions?.[0] as Record<string, unknown> | undefined
    if (typeof pos?.parent_id !== 'number') return
    const source = pos.page ? knowledgeLocation(item.positions).label : ''
    const title = typeof pos.section === 'string' ? pos.section : source || '正文'
    const parent = groups.get(pos.parent_id) ?? { title, source: source === title ? '' : source, children: [] }
    const kind = pos.layout_type === 'flow_edges' ? '连线解读' : pos.layout_type === 'image_table' ? '图片表格'
      : pos.generated ? '模型描述' : pos.image ? '图片' : pos.table ? '表格' : pos.ocr ? 'OCR' : '正文'
    parent.children.push({ item, number: (item.ordinal ?? index) + 1, kind })
    groups.set(pos.parent_id, parent)
  })
  return [...groups.values()]
})
</script>

<template>
  <section
    class="control-structure"
    aria-label="文档结构"
  >
    <p>{{ parents.length }} 个父块 · {{ chunks.length }} 个子块</p>
    <details
      v-for="(parent, index) in parents"
      :key="index"
      open
    >
      <summary>
        <strong>{{ parent.title }}</strong>
        <small>{{ parent.source }} · {{ parent.children.length }} 块</small>
      </summary>
      <button
        v-for="child in parent.children"
        :key="child.number"
        type="button"
        :aria-pressed="child.number === selectedNumber"
        @click="emit('select', child.item, child.number)"
      >
        <small>#{{ child.number }} {{ child.kind }}</small>
        <ChunkReading
          :item="child.item"
          :raw="raw"
        />
      </button>
    </details>
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;

.control-structure {
  overflow: auto;
  max-height: 55dvh;
  color: $ink;
  font-size: 14px;
  p, small { color: $muted; }
  p { margin: 0 0 10px; }
  details { margin-bottom: 10px; }
  summary {
    cursor: pointer;
    padding: 10px;
    background: $sidebar;
    border-radius: $control-radius;
    color: $green;
    small { display: block; margin: 4px 0 0 16px; }
  }
  button {
    display: grid;
    grid-template-columns: 5.3em minmax(0, 1fr);
    > :not(small) { grid-column: 2; min-width: 0; }
    margin-left: 14px;
    width: calc(100% - 14px);
    padding: 9px;
    border: 0;
    border-left: 2px solid $line;
    border-radius: 0;
    background: transparent;
    cursor: pointer;
    text-align: left;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    line-height: 1.55;
    font: inherit;
    color: inherit;
    &:hover { background: $paper; }
    &[aria-pressed='true'] { background: $selection; border-color: $green; }
  }
}
</style>
