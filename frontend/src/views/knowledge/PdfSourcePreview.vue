<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { getDocument, GlobalWorkerOptions, type PDFDocumentProxy, type RenderTask } from 'pdfjs-dist'
import pdfWorkerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import type { KnowledgeChunkItem } from '../../api/knowledge'

const props = defineProps<{ url: string; page: number; selectedChunk?: KnowledgeChunkItem }>()
const emit = defineEmits<{ pageCount: [count: number]; highlightState: [state: 'area' | 'text' | 'partial' | 'none'] }>()
const root = ref<HTMLElement>()
const canvasHost = ref<HTMLElement>()
// PDF.js 实例包含私有字段，深层响应式代理会破坏其方法和 getter 的 this。
const pdf = shallowRef<PDFDocumentProxy>()
const width = ref(720)
const loading = ref(true)
const error = ref('')
const highlights = ref<{ left: number; top: number; width: number; height: number }[]>([])
const canvasSize = ref({ width: 0, height: 0 })
let observer: ResizeObserver | undefined
let renderTask: RenderTask | undefined

GlobalWorkerOptions.workerSrc = pdfWorkerUrl

function normalized(value: string): string {
  return value.normalize('NFKC').replace(/\s+/g, '')
}

function matchedItems(content: string, items: { str: string }[]): { first: number; last: number; exact: boolean } | undefined {
  const text = normalized(content)
  if (text.length < 4) return undefined
  let joined = ''
  const owner: number[] = []
  items.forEach((item, index) => {
    const part = normalized(item.str)
    joined += part
    for (let offset = 0; offset < part.length; offset++) owner.push(index)
  })
  let start = joined.indexOf(text)
  let length = text.length
  let exact = true
  if (start < 0) {
    // 不同 PDF 解析器可能改变空格或断行；仅在足够长的片段命中时标记近似范围。
    exact = false
    length = Math.min(32, text.length)
    if (length < 12) return undefined
    for (let offset = 0; offset + length <= text.length; offset += 8) {
      start = joined.indexOf(text.slice(offset, offset + length))
      if (start >= 0) break
    }
  }
  if (start < 0) return undefined
  return { first: owner[start]!, last: owner[start + length - 1]!, exact }
}

function sourceRects(
  chunk: KnowledgeChunkItem | undefined, page: number, scale: number, viewportWidth: number, viewportHeight: number,
): typeof highlights.value {
  const result: typeof highlights.value = []
  for (const value of chunk?.positions ?? []) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) continue
    const position = value as Record<string, unknown>
    if (position.page !== page) continue
    if (position.coordinate_system === 'image_pixels' && Array.isArray(position.bbox)) {
      const box = position.bbox
      const imageWidth = position.image_width
      const imageHeight = position.image_height
      if (box.length !== 4 || !box.every(number => typeof number === 'number' && Number.isFinite(number))
        || typeof imageWidth !== 'number' || typeof imageHeight !== 'number' || imageWidth <= 0 || imageHeight <= 0) continue
      const [x1, y1, x2, y2] = box as number[]
      if (x1 < 0 || y1 < 0 || x2 <= x1 || y2 <= y1 || x2 > imageWidth || y2 > imageHeight) continue
      result.push({
        left: x1 / imageWidth * viewportWidth, top: y1 / imageHeight * viewportHeight,
        width: (x2 - x1) / imageWidth * viewportWidth, height: (y2 - y1) / imageHeight * viewportHeight,
      })
      continue
    }
    if (position.coordinate_system !== 'ragflow' || !Array.isArray(position.rect)) continue
    const rect = position.rect
    if (rect.length !== 4 || !rect.every(number => typeof number === 'number' && Number.isFinite(number))) continue
    const [x1, x2, y1, y2] = rect as number[]
    if (x2 <= x1 || y2 <= y1) continue
    result.push({ left: x1 * scale, top: y1 * scale, width: (x2 - x1) * scale, height: (y2 - y1) * scale })
  }
  return result
}

async function revealFirstHighlight(): Promise<void> {
  await nextTick()
  const source = root.value
  const first = highlights.value[0]
  const marker = source?.querySelector<HTMLElement>('.pdf-source-preview__highlight')
  if (!source || !first || !marker) return
  // 选中位于长图下方的分块时，原图应立即滚到对应区域供人工核对。
  let viewport: HTMLElement | null = source
  while (viewport && viewport.scrollHeight <= viewport.clientHeight + 1) viewport = viewport.parentElement
  viewport ??= source
  const margin = Math.max(24, Math.min(120, viewport.clientHeight * 0.2))
  const offset = viewport === source && viewport.scrollHeight <= viewport.clientHeight + 1
    ? first.top : marker.getBoundingClientRect().top - viewport.getBoundingClientRect().top + viewport.scrollTop
  viewport.scrollTop = Math.max(0, offset - margin)
}

watch(() => props.url, async (url, _previous, onCleanup) => {
  const task = getDocument({ url, withCredentials: true })
  let active = true
  onCleanup(() => { active = false; void task.destroy() })
  pdf.value = undefined
  loading.value = true
  error.value = ''
  try {
    const document = await task.promise
    if (active) {
      pdf.value = document
      emit('pageCount', document.numPages)
    }
  } catch (value) {
    if (active) error.value = value instanceof Error ? value.message : 'PDF 读取失败'
  }
}, { immediate: true })

watch([pdf, () => props.page, width, () => props.selectedChunk], async ([document, pageNumber, availableWidth, chunk], _previous, onCleanup) => {
  renderTask?.cancel()
  highlights.value = []
  emit('highlightState', 'none')
  if (!document || !Number.isSafeInteger(pageNumber) || pageNumber < 1 || pageNumber > document.numPages) return
  let active = true
  onCleanup(() => { active = false; renderTask?.cancel() })
  loading.value = true
  error.value = ''
  try {
    const page = await document.getPage(pageNumber)
    if (!active) return
    const unit = page.getViewport({ scale: 1 })
    const scale = Math.max(0.35, Math.min(2, (availableWidth - 16) / unit.width))
    const viewport = page.getViewport({ scale })
    const canvas = window.document.createElement('canvas')
    const context = canvas.getContext('2d')
    if (!context) throw new Error('浏览器无法绘制 PDF')
    const pixelRatio = Math.min(window.devicePixelRatio || 1, 2)
    canvas.width = Math.ceil(viewport.width * pixelRatio)
    canvas.height = Math.ceil(viewport.height * pixelRatio)
    canvas.style.width = `${viewport.width}px`
    canvas.style.height = `${viewport.height}px`
    canvasSize.value = { width: viewport.width, height: viewport.height }
    await nextTick()
    canvasHost.value?.replaceChildren(canvas)
    renderTask = page.render({ canvas, canvasContext: context, viewport, transform: [pixelRatio, 0, 0, pixelRatio, 0, 0] })
    await renderTask.promise
    if (!active || !chunk) return
    const areas = sourceRects(chunk, pageNumber, scale, viewport.width, viewport.height)
    if (areas.length) {
      highlights.value = areas
      await revealFirstHighlight()
      emit('highlightState', 'area')
      return
    }
    const text = await page.getTextContent()
    if (!active) return
    const items = text.items.filter(item => 'str' in item)
    const match = matchedItems(chunk.content, items)
    if (!match) return
    highlights.value = items.slice(match.first, match.last + 1).map(item => {
      const [left, baseline] = viewport.convertToViewportPoint(item.transform[4]!, item.transform[5]!)
      const height = Math.max(item.height * scale, 8)
      return { left, top: baseline - height, width: item.width * scale, height }
    }).filter(rect => rect.width > 0)
    if (highlights.value.length) {
      await revealFirstHighlight()
      emit('highlightState', match.exact ? 'text' : 'partial')
    }
  } catch (value) {
    if (active && !(value instanceof Error && value.name === 'RenderingCancelledException')) {
      error.value = value instanceof Error ? value.message : 'PDF 预览失败'
    }
  } finally {
    if (active) loading.value = false
  }
}, { immediate: true })

onMounted(() => {
  observer = new ResizeObserver(entries => { width.value = entries[0]?.contentRect.width ?? width.value })
  if (root.value) observer.observe(root.value)
})
onBeforeUnmount(() => { observer?.disconnect(); renderTask?.cancel() })
</script>

<template>
  <div
    ref="root"
    class="pdf-source-preview"
    :aria-busy="loading"
  >
    <p
      v-if="error"
      class="pdf-source-preview__message"
      role="alert"
    >
      {{ error }}
    </p>
    <p
      v-else-if="loading"
      class="pdf-source-preview__message"
      role="status"
    >
      正在绘制 PDF 第 {{ page }} 页…
    </p>
    <div
      class="pdf-source-preview__page"
      :style="{ width: `${canvasSize.width}px`, height: `${canvasSize.height}px` }"
    >
      <div
        ref="canvasHost"
        class="pdf-source-preview__canvas"
      />
      <span
        v-for="(area, index) in highlights"
        :key="index"
        class="pdf-source-preview__highlight"
        :style="{ left: `${area.left}px`, top: `${area.top}px`, width: `${area.width}px`, height: `${area.height}px` }"
      />
    </div>
  </div>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.pdf-source-preview {
  min-width: 0; min-height: 320px; padding: 12px; overflow: auto; background: $paper;
  &__page { position: relative; margin: 0 auto; box-shadow: 0 4px 16px rgb(0 0 0 / 12%); }
  &__canvas { position: absolute; inset: 0; }
  &__highlight { position: absolute; z-index: 1; background: rgb(247 197 67 / 42%); box-shadow: 0 0 0 1px rgb(175 119 8 / 55%); pointer-events: none; }
  &__message { padding: 12px; color: $muted; font-size: 13px; }
}
</style>
