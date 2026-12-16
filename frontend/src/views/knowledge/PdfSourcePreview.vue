<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { getDocument, GlobalWorkerOptions, type PDFDocumentProxy } from 'pdfjs-dist'
import pdfWorkerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import PdfSheet from './PdfSheet.vue'
import { WordPreviewText } from './wordPreviewText'
import type { KnowledgeChunkItem } from '../../api/knowledge'

const props = defineProps<{ url: string; size?: number; page: number; selectedChunk?: KnowledgeChunkItem; readPageText?: boolean }>()
const emit = defineEmits<{ pageText: [page: number, text: string]; pageCount: [count: number]; visiblePage: [page: number]; locatedPage: [page: number, chunk: KnowledgeChunkItem]; highlightState: [state: 'area' | 'text' | 'partial' | 'caption' | 'none'] }>()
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

// 只有打开 Office 对照时才读文字层。更换文件或关闭对照即丢弃本次缓存。
const officeText = computed(() => props.readPageText && pdf.value ? new WordPreviewText(pdf.value) : undefined)
const locating = ref(false)
let scrollRevision = 0

watch([officeText, () => props.page], async ([index, number], _, cleanup) => {
  if (!index) return
  let current = true
  cleanup(() => { current = false })
  try {
    const text = await index.read(number)
    if (current) emit('pageText', number, text)
  } catch {
    if (current) emit('pageText', number, '')
  }
})

watch([officeText, () => props.selectedChunk], async ([index, chunk], _, cleanup) => {
  locating.value = false
  if (!index || !chunk) return
  const origin = props.page
  const revision = scrollRevision
  let pending = true
  const active = () => pending && origin === props.page && revision === scrollRevision
  cleanup(() => { pending = false })
  locating.value = true
  try {
    const target = await index.locate(chunk, origin, active)
    if (target && active()) emit('locatedPage', target, chunk)
  } catch {
    // 任一页读取失败时无法证明全篇唯一。保留已显示页，仍可手动翻阅。
  } finally {
    if (pending) locating.value = false
  }
})

// 页容器保留高度，只有视口前后几页持有画布，避免长文档占满内存。
const BUFFER = 2
const FOCUS_RATIO = 0.35
let autoScrollTop: number | undefined

function rememberScroll(): void {
  // 记住浏览器实际落点，页尾可能被裁到最大滚动距离。用户一旦移动即恢复跟随。
  autoScrollTop = reader?.scrollTop
}

function trackPage(): void {
  const host = root.value
  if (!host || !reader || !pdf.value) return
  if (reader.scrollTop === autoScrollTop) return
  autoScrollTop = undefined
  scrollRevision++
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
  if (doc !== previous || page !== activePage.value) {
    reader.scrollTop = page === 1 ? 0 : hostOffset(sheet)
    rememberScroll()
  }
  activePage.value = page
  revealPage.value = page
  emit('highlightState', 'none')
}, { flush: 'post' })

function hostOffset(sheet: HTMLElement): number {
  return (root.value?.offsetTop ?? 0) + sheet.offsetTop
}

// 小文件逐段鉴权的往返开销较大。Office 转换件尺寸未知，不能套用原始文件大小。
const SINGLE_REQUEST_LIMIT = 1024 * 1024
const RANGE_BYTES = 256 * 1024
const progress = ref(0)
watch(() => props.url, async (url, _previous, onCleanup) => {
  const small = !!props.size && props.size > 0 && props.size <= SINGLE_REQUEST_LIMIT
  const task = getDocument({
    url, withCredentials: true, disableRange: small, disableStream: !small,
    disableAutoFetch: true, rangeChunkSize: RANGE_BYTES,
  })
  let active = true
  progress.value = 0
  task.onProgress = ({ loaded, total }: { loaded: number; total: number }) => {
    if (active && total > 0) progress.value = Math.min(100, Math.floor(loaded / total * 100))
  }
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
    if (active) {
      loading.value = false
      error.value = value instanceof Error ? value.message : 'PDF 读取失败'
    }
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
    const offset = reader && sheet?.offsetHeight ? (reader.scrollTop - hostOffset(sheet)) / sheet.offsetHeight : 0
    width.value = size
    heights.value = {}
    await nextTick()
    if (reader && sheet?.isConnected && sheet.dataset.pdfPage === String(activePage.value)) {
      reader.scrollTop = hostOffset(sheet) + offset * sheet.offsetHeight
      rememberScroll()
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
    :aria-busy="loading || locating"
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
      {{ progress === 100 ? '正在准备页面…' : progress ? '正在读取 PDF · ' + progress + '%' : '正在打开 PDF…' }}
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
          :selected-chunk="number === revealPage && number === page ? selectedChunk : undefined"
          :reveal="number === revealPage"
          @revealed="rememberScroll"
          @height="heights[number] = $event"
          @highlight-state="number === activePage && emit('highlightState', $event)"
        />
      </div>
    </template>
    <span
      v-if="locating"
      class="pdf-source-preview__search"
      role="status"
    >正在查找关联原文…</span>
  </div>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.pdf-source-preview {
  position: relative;
  padding: 12px;
  background: $paper;
  &__search {
    position: sticky;
    bottom: 8px;
    display: block;
    width: fit-content;
    margin: -30px auto 0;
    padding: 4px 12px;
    background: $paper;
    border-radius: 6px;
    font-size: 12px;
    pointer-events: none;
  }
  &__slot { position: relative; margin-bottom: 16px; }
}
</style>
