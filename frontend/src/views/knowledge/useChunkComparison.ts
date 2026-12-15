import { ref } from 'vue'
import type { KnowledgeChunkItem } from '../../api/knowledge'

export function useChunkComparison(initialPane: 'original' | 'chunks') {
  const sourcePage = ref<number>()
  const pageText = ref<string>()
  const selectedChunk = ref<KnowledgeChunkItem>()
  const selectedChunkNumber = ref<number | null>(null)
  const mobilePane = ref(initialPane)

  function clearSelectedChunk(): void {
    selectedChunk.value = undefined
    selectedChunkNumber.value = null
  }

  function resetComparison(): void {
    clearSelectedChunk()
    sourcePage.value = undefined
    pageText.value = undefined
    mobilePane.value = initialPane
  }

  function selectChunk(chunk: KnowledgeChunkItem, number: number): void {
    selectedChunk.value = chunk
    selectedChunkNumber.value = number
    mobilePane.value = 'original'
  }

  function syncSource(number: number, content?: string, located?: KnowledgeChunkItem): void {
    // Word 页码来自转换后的预览件。只有当前点击引起的自动翻页才保留无物理页码的块。
    if (sourcePage.value !== number && selectedChunk.value && located !== selectedChunk.value) {
      const location = selectedChunk.value.positions?.[0] as Record<string, unknown> | undefined
      if (location?.page !== number) clearSelectedChunk()
    }
    sourcePage.value = number
    pageText.value = content
  }

  return {
    sourcePage, pageText, selectedChunk, selectedChunkNumber, mobilePane,
    selectChunk, clearSelectedChunk, resetComparison, syncSource,
  }
}
