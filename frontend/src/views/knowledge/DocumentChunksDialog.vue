<script setup lang="ts">
import { watch } from 'vue'
import type { KnowledgeDocument } from '../../api/knowledge'
import ControlChunks from '../documentControl/ControlChunks.vue'
import DocumentPreview from './DocumentPreview.vue'
import { useChunkComparison } from './useChunkComparison'

const props = defineProps<{ document: KnowledgeDocument }>()
const emit = defineEmits<{ close: [] }>()
const {
  sourcePage, pageText, selectedChunk, selectedChunkNumber, mobilePane,
  selectChunk, clearSelectedChunk, resetComparison, syncSource,
} = useChunkComparison('chunks')

watch(() => props.document.id, resetComparison)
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
          :key="'original-' + document.id"
          :document="document"
          :selected-chunk="selectedChunk"
          :selected-number="selectedChunkNumber"
          interactive-pdf
          comparing
          embedded
          @source-page="syncSource"
        />
        <ControlChunks
          :key="document.id"
          :document-id="document.id"
          :version-number="document.version_number ?? 1"
          :selected-number="selectedChunkNumber"
          :source-page="sourcePage"
          :page-text="pageText"
          @select="selectChunk"
          @clear="clearSelectedChunk"
        />
      </div>
    </section>
  </div>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
@use '../../styles/chunk-comparison';
.chunks-dialog {
  position: fixed; inset: 0; z-index: 20; display: flex; align-items: center; justify-content: center;
  padding: 8px; background: rgba($ink, .5);
  &__panel { width: 100%; height: calc(100dvh - 16px); display: flex; flex-direction: column; overflow: hidden; border-radius: $panel-radius; background: $surface; }
  &__header { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 9px 16px; border-bottom: 1px solid $line; }
  &__header h2 { margin: 0; font-size: 17px; overflow-wrap: anywhere; }
  &__header p { margin: 5px 0 0; color: $muted; font-size: 12px; }
  &__header button { width: 40px; height: 40px; border: 0; background: transparent; font-size: 23px; color: $muted; }
  &__body { @include chunk-comparison.panes; padding: 10px 14px 14px; }
  &__switch { @include chunk-comparison.switcher; padding: 10px 14px 0; margin-bottom: 0; }
}
</style>
