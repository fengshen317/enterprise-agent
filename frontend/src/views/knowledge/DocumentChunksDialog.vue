<script setup lang="ts">
import { ref } from 'vue'
import type { KnowledgeChunkItem, KnowledgeDocument } from '../../api/knowledge'
import ControlChunks from '../documentControl/ControlChunks.vue'
import DocumentPreview from './DocumentPreview.vue'

defineProps<{ document: KnowledgeDocument }>()
const emit = defineEmits<{ close: [] }>()
const selectedChunk = ref<KnowledgeChunkItem>()
const selectedNumber = ref<number | null>(null)
const mobilePane = ref<'original' | 'chunks'>('chunks')

function selectChunk(chunk: KnowledgeChunkItem, number: number): void {
  selectedChunk.value = chunk
  selectedNumber.value = number
  mobilePane.value = 'original'
}

function clearSelectedChunk(): void {
  selectedChunk.value = undefined
  selectedNumber.value = null
}
</script>

<template>
  <div
    class="chunks-dialog"
    role="dialog"
    aria-modal="true"
    aria-label="原文与分块对照"
    @click.self="emit('close')"
    @keydown.esc="emit('close')"
  >
    <section class="chunks-dialog__panel">
      <header class="chunks-dialog__header">
        <div>
          <h2>{{ document.name }}</h2>
          <p>原文与分块对照 · V{{ document.version_number ?? 1 }}</p>
        </div>
        <button
          type="button"
          aria-label="关闭分块对照"
          @click="emit('close')"
        >
          ×
        </button>
      </header>
      <div
        class="chunks-dialog__switch"
        aria-label="原文与分块视图"
      >
        <button
          type="button"
          :aria-pressed="mobilePane === 'original'"
          @click="mobilePane = 'original'"
        >
          原文
        </button>
        <button
          type="button"
          :aria-pressed="mobilePane === 'chunks'"
          @click="mobilePane = 'chunks'"
        >
          分块
        </button>
      </div>
      <div
        class="chunks-dialog__body"
        :data-mobile-pane="mobilePane"
      >
        <DocumentPreview
          :document="document"
          :selected-chunk="selectedChunk"
          interactive-pdf
          embedded
        />
        <ControlChunks
          :key="document.id"
          :document-id="document.id"
          :version-number="document.version_number ?? 1"
          :selected-number="selectedNumber"
          @select="selectChunk"
          @clear="clearSelectedChunk"
        />
      </div>
    </section>
  </div>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.chunks-dialog {
  position: fixed; inset: 0; z-index: 20; display: flex; align-items: center; justify-content: center;
  padding: 16px; background: rgba($ink, .5);
  &__panel { width: min(1260px, 100%); max-height: 94dvh; display: flex; flex-direction: column; overflow: hidden; border-radius: $panel-radius; background: $surface; }
  &__header { display: flex; justify-content: space-between; gap: 12px; padding: 16px 20px; border-bottom: 1px solid $line; }
  &__header h2 { margin: 0; font-size: 17px; overflow-wrap: anywhere; }
  &__header p { margin: 5px 0 0; color: $muted; font-size: 12px; }
  &__header button { width: 40px; height: 40px; border: 0; background: transparent; font-size: 23px; color: $muted; }
  &__body { display: grid; grid-template-columns: minmax(0, 1.7fr) minmax(310px, 1fr); gap: 16px; min-height: 0; padding: 16px 20px; overflow: auto; }
  &__body :deep(.document-preview__reader) { height: min(68dvh, 820px); }
  &__body :deep(.control-chunks) { min-width: 0; padding: 0; border: 0; }
  &__body :deep(.control-chunks__list) { max-height: min(54dvh, 690px); }
  &__switch { display: none; }
}
@media (max-width: 900px) {
  .chunks-dialog__switch {
    display: flex; gap: 6px; padding: 10px 16px 0;
    button { min-height: 42px; padding: 7px 14px; border: 1px solid $line; border-radius: 6px; background: $surface; color: $ink; }
    button[aria-pressed='true'] { background: $selection; border-color: $green; color: $green; }
  }
  .chunks-dialog__body { display: block; padding: 10px 16px 16px; }
  .chunks-dialog__body[data-mobile-pane='original'] :deep(.control-chunks),
  .chunks-dialog__body[data-mobile-pane='chunks'] :deep(.document-preview) { display: none; }
}
</style>
