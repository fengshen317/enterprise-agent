<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { getDocument, GlobalWorkerOptions, type PDFDocumentProxy } from 'pdfjs-dist'
import pdfWorkerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import PdfSheet from './PdfSheet.vue'
import type { KnowledgeChunkItem } from '../../api/knowledge'

const props = defineProps<{ url: string; page: number; selectedChunk?: KnowledgeChunkItem }>()
const emit = defineEmits<{ pageCount: [count: number]; visiblePage: [page: number]; highlightState: [state: 'area' | 'text' | 'partial' | 'none'] }>()
const root = ref<HTMLElement>()
// PDF.js 实例包含私有字段，深层响应式代理会破坏其方法和 getter 的 this。
const pdf = shallowRef<PDFDocumentProxy>()
const width = ref(720)
const loading = ref(true)
const error = ref('')
let observer: ResizeObserver | undefined
let reader: HTMLElement | null = null
const activePage = ref(props.page)
const heights = ref<Record<number, number>>({})
const revealPage = ref(props.page)
GlobalWorkerOptions.workerSrc = pdfWorkerUrl

// 页容器保留高度，只有视口前后几页持有画布，避免长文档占满内存。
const BUFFER = 2
const FOCUS_RATIO = 0.35
function trackPage(): void {
  const host = root.value
  if (!host || !reader || !pdf.value) return
  const focus = reader.scrollTop + reader.clientHeight * FOCUS_RATIO
  let low = 1
  let high = pdf.value.numPages
  while (low < high) {
    const mid = Math.ceil((low + high) / 2)
    const sheet = host.children[mid - 1] as HTMLElement | undefined
    if (sheet && host.offsetTop + sheet.offsetTop <= focus) low = mid
    else high = mid - 1
  }
  if (reader.scrollTop <= 0) low = 1
  else if (reader.clientHeight && reader.scrollTop + reader.clientHeight >= reader.scrollHeight - 1) {
    low = pdf.value.numPages
  }
  if (low !== activePage.value) {
    activePage.value = low
    revealPage.value = 0
    emit('visiblePage', low)
  }
}

watch([pdf, () => props.page, () => props.selectedChunk], ([doc, page, chunk], [previous, , lastChunk]) => {
  if (!doc || !reader || !root.value) return
  // 滚动回传的页码不能触发反向跳转，否则会吸附在页首。
  if (doc === previous && page === activePage.value && chunk === lastChunk) return
  if (doc === previous && page === activePage.value && !chunk) return
  const sheet = root.value.children[page - 1] as HTMLElement | undefined
  if (!sheet) return
  // 无页码的 Office 分块只尝试文字匹配，不把当前阅读位置强制拉回页首。
  if (doc !== previous || page !== activePage.value) reader.scrollTop = page === 1 ? 0 : sheet.offsetTop
  activePage.value = page
  revealPage.value = page
  emit('highlightState', 'none')
}, { flush: 'post' })

watch(() => props.url, async (url, _previous, onCleanup) => {
  const task = getDocument({ url, withCredentials: true, disableStream: true, disableAutoFetch: true })
  let active = true
  onCleanup(() => { active = false; void task.destroy() })
  pdf.value = undefined
  loading.value = true
  heights.value = {}
  error.value = ''
  try {
    const document = await task.promise
    if (active) {
      loading.value = false
      pdf.value = document
      emit('pageCount', document.numPages)
    }
  } catch (value) {
    if (active) error.value = value instanceof Error ? value.message : 'PDF 读取失败'
  }
}, { immediate: true })


onMounted(() => {
  reader = root.value?.closest<HTMLElement>('.document-preview__reader') ?? root.value?.parentElement ?? null
  reader?.addEventListener('scroll', trackPage, { passive: true })
  observer = new ResizeObserver(async entries => {
    const size = entries[0]?.contentRect.width
    if (!size || size === width.value) return
    // 展开或收起分块时，按同页内的阅读比例还原位置。
    const sheet = root.value?.children[activePage.value - 1] as HTMLElement | undefined
    const offset = reader && sheet?.offsetHeight ? (reader.scrollTop - sheet.offsetTop) / sheet.offsetHeight : 0
    width.value = size
    heights.value = {}
    await nextTick()
    if (reader && sheet?.isConnected && sheet.dataset.pdfPage === String(activePage.value)) {
      reader.scrollTop = sheet.offsetTop + offset * sheet.offsetHeight
    }
  })
  if (root.value) observer.observe(root.value)
})
onBeforeUnmount(() => {
  reader?.removeEventListener('scroll', trackPage)
  observer?.disconnect()
})
</script>

<template>
  <div
    ref="root"
    class="pdf-source-preview"
    :aria-busy="loading"
  >
    <p
      v-if="error"
      role="alert"
    >
      {{ error }}
    </p>
    <p
      v-else-if="loading"
      role="status"
    >
      正在读取 PDF…
    </p>
    <template v-else-if="pdf">
      <div
        v-for="number in pdf.numPages"
        :key="number"
        class="pdf-source-preview__slot"
        :data-pdf-page="number"
        :aria-label="`第 ${number} 页`"
        :style="{ height: `${heights[number] ?? heights[1] ?? width * 1.414}px` }"
      >
        <PdfSheet
          v-if="Math.abs(number - activePage) <= BUFFER"
          :pdf="pdf"
          :width="width"
          :page="number"
          :selected-chunk="number === revealPage ? selectedChunk : undefined"
          :reveal="number === revealPage"
          @height="heights[number] = $event"
          @highlight-state="number === activePage && emit('highlightState', $event)"
        />
      </div>
    </template>
  </div>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.pdf-source-preview {
  position: relative;
  padding: 12px;
  background: $paper;
  &__slot { position: relative; margin-bottom: 16px; }
}
</style>
