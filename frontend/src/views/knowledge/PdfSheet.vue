<script setup lang="ts">
import { nextTick, ref, shallowRef, watch } from 'vue'
import type { PDFDocumentProxy, RenderTask } from 'pdfjs-dist'
import type { KnowledgeChunkItem } from '../../api/knowledge'
import { normalized, wordAnchor } from './wordPreviewText'

const props = defineProps<{ pdf: PDFDocumentProxy; width: number; reveal: boolean; page: number; selectedChunk?: KnowledgeChunkItem }>()
const emit = defineEmits<{ revealed: []; height: [height: number]; highlightState: [state: 'area' | 'text' | 'partial' | 'caption' | 'none'] }>()
const root = ref<HTMLElement>()
const canvasHost = ref<HTMLElement>()
const loading = ref(true)
const error = ref('')
const highlights = ref<{ left: number; top: number; width: number; height: number; figure?: boolean }[]>([])
const canvasSize = ref({ width: 0, height: 0 })
type PdfPage = Awaited<ReturnType<PDFDocumentProxy['getPage']>>
// 高亮只依赖已显示页面的几何位置。浅引用避免代理 PDF.js 中带私有字段的对象。
const rendered = shallowRef<{
  page: PdfPage
  pageNumber: number
  viewport: ReturnType<PdfPage['getViewport']>
  scale: number
  text?: ReturnType<PdfPage['getTextContent']>
}>()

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
  if (start >= 0 && joined.indexOf(text, start + 1) >= 0) return undefined
  if (start < 0) {
    // 不同 PDF 解析器可能改变空格或断行；仅在足够长的片段命中时标记近似范围。
    exact = false
    length = Math.min(32, text.length)
    if (length < 12) return undefined
    for (let offset = 0; offset + length <= text.length; offset += 8) {
      const anchor = text.slice(offset, offset + length)
      // 目录点线和重复页眉不能作为唯一位置依据。
      if (/^[.·…]{3}/u.test(anchor) || !/[\p{L}\p{N}]{4}/u.test(anchor)) continue
      const candidate = joined.indexOf(anchor)
      if (candidate >= 0 && joined.indexOf(anchor, candidate + 1) < 0) {
        start = candidate
        break
      }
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
    if (position.coordinate_system === 'page_ratio' && Array.isArray(position.boxes)) {
      const boxes = position.boxes
      if (boxes.length > 128 || !boxes.every(box => Array.isArray(box) && box.length === 4
        && box.every(n => Number.isFinite(n) && n >= 0 && n <= 1)
        && box[2] > box[0] && box[3] > box[1])) continue
      for (const [left, top, right, bottom] of boxes) {
        result.push({
          // 整张图片铺黄色会遮掉小字和原有的颜色提示，图区单独描边。
          figure: Boolean(position.figure_part || position.layout_type === 'image_panel'
            || position.layout_type === 'highlight' || position.figure_id && boxes.length === 1 && position.visual_model),
          left: left * viewportWidth, top: top * viewportHeight,
          width: (right - left) * viewportWidth, height: (bottom - top) * viewportHeight,
        })
      }
      continue
    }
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

async function revealFirstHighlight(chunk: KnowledgeChunkItem): Promise<void> {
  await nextTick()
  if (!props.reveal || props.selectedChunk !== chunk) return
  const source = root.value
  const first = highlights.value[0]
  const marker = source?.querySelector<HTMLElement>('.pdf-source-preview__highlight')
  if (!source || !first || !marker) return
  // 选中位于长图下方的分块时，原图应立即滚到对应区域供人工核对。
  let viewport: HTMLElement | null = source.closest('.document-preview__reader') ?? source
  while (viewport && !viewport.matches('.document-preview__reader') && viewport.scrollHeight <= viewport.clientHeight + 1) viewport = viewport.parentElement
  viewport ??= source
  const margin = Math.max(24, Math.min(120, viewport.clientHeight * 0.2))
  const offset = viewport === source && viewport.scrollHeight <= viewport.clientHeight + 1
    ? first.top : marker.getBoundingClientRect().top - viewport.getBoundingClientRect().top + viewport.scrollTop
  viewport.scrollTop = Math.max(0, offset - margin)
  emit('revealed')
}

watch([() => props.pdf, () => props.page, () => props.width], async ([document, pageNumber, availableWidth], _, onCleanup) => {
  rendered.value = undefined
  let renderTask: RenderTask | undefined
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
    emit('height', viewport.height)
    canvasSize.value = { width: viewport.width, height: viewport.height }
    await nextTick()
    if (!active) return
    canvasHost.value?.replaceChildren(canvas)
    renderTask = page.render({ canvas, canvasContext: context, viewport, transform: [pixelRatio, 0, 0, pixelRatio, 0, 0] })
    await renderTask.promise
    if (active) rendered.value = { page, pageNumber, scale, viewport }
  } catch (value) {
    if (active && !(value instanceof Error && value.name === 'RenderingCancelledException')) {
      error.value = value instanceof Error ? value.message : 'PDF 预览失败'
    }
  } finally {
    if (active) loading.value = false
  }
}, { immediate: true })

watch([rendered, () => props.selectedChunk], async ([sheet, chunk], _, onCleanup) => {
  highlights.value = []
  if (chunk) emit('highlightState', 'none')
  if (!sheet || !chunk) return
  const { page, pageNumber, scale, viewport } = sheet
  let active = true
  onCleanup(() => { active = false })
  try {
    const areas = sourceRects(chunk, pageNumber, scale, viewport.width, viewport.height)
    if (areas.length) {
      highlights.value = areas
      await revealFirstHighlight(chunk)
      if (active) emit('highlightState', 'area')
      return
    }
    // 同一张原文页上的连续点击共用文字读取，晚返回的请求不能抢走最后选中的位置。
    sheet.text ??= page.getTextContent()
    const text = await sheet.text
    if (!active) return
    const items = text.items.filter(item => 'str' in item)
    const position = chunk.positions?.[0] as Record<string, unknown> | undefined
    const anchor = wordAnchor(chunk)
    const wordImage = anchor?.caption
    if (!wordImage && position?.generated) return
    const match = matchedItems(anchor?.text ?? chunk.content, items)
    if (!match || (wordImage && !match.exact)) return
    highlights.value = items.slice(match.first, match.last + 1).map(item => {
      const [left, baseline] = viewport.convertToViewportPoint(item.transform[4]!, item.transform[5]!)
      const height = Math.max(item.height * scale, 8)
      return { left, top: baseline - height, width: item.width * scale, height }
    }).filter(rect => rect.width > 0)
    if (highlights.value.length) {
      await revealFirstHighlight(chunk)
      if (active) emit('highlightState', wordImage ? 'caption' : match.exact ? 'text' : 'partial')
    }
  } catch {
    // 文字层是可选的定位依据，读取失败不应挡住已经绘制成功的页面。
    sheet.text = undefined
    if (active) emit('highlightState', 'none')
  }
})

</script>

<template>
  <div
    ref="root"
    class="pdf-source-preview__sheet"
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
        :class="{ 'pdf-source-preview__highlight--figure': area.figure }"
        :style="{ left: `${area.left}px`, top: `${area.top}px`, width: `${area.width}px`, height: `${area.height}px` }"
      />
    </div>
  </div>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.pdf-source-preview {
  position: relative; min-width: 0;
  &__page { position: relative; margin: 0 auto; box-shadow: 0 4px 16px rgb(0 0 0 / 12%); }
  &__canvas { position: absolute; inset: 0; }
  &__highlight { position: absolute; z-index: 1; background: rgb(247 197 67 / 42%); box-shadow: 0 0 0 1px rgb(175 119 8 / 55%); pointer-events: none; }
  &__highlight--figure {
    background: rgba($green, 0.035);
    box-shadow: inset 0 0 0 2px $green, 0 0 0 1px $surface;
    border-radius: 3px;
  }
  &__message { position: absolute; inset: 0; margin: 0; padding: 12px; color: $muted; font-size: 13px; }
}
</style>
