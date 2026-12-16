<script setup lang="ts">
import { computed, defineAsyncComponent, h, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { documentFileUrl, readDocumentText, type KnowledgeBase, type KnowledgeChunkItem, type KnowledgeDocument } from '../../api/knowledge'
import { knowledgeLocation } from '../../utils/knowledgeLocation'
import { contentReadOnly, formatSize, timeLabel } from './knowledgeUi'
import DocumentVersionHistory from './DocumentVersionHistory.vue'

// PDF 阅读器只在分块对照时加载，普通原文预览无需承担渲染包体积。
const PdfSourcePreview = defineAsyncComponent({
  loader: () => import('./PdfSourcePreview.vue'),
  loadingComponent: () => h('p', { class: 'document-preview__message', role: 'status' }, '正在加载 PDF 阅读器…'),
  errorComponent: () => h('p', { class: 'document-preview__message', role: 'alert' }, '阅读器加载失败，请打开原文或刷新后重试。'),
})

const props = defineProps<{
  document: KnowledgeDocument
  kb?: KnowledgeBase
  initialSection?: 'original' | 'versions'
  openVersionUpload?: boolean
  initialPage?: number
  embedded?: boolean
  selectedChunk?: KnowledgeChunkItem
  selectedNumber?: number | null
  interactivePdf?: boolean
  comparing?: boolean
}>()
const emit = defineEmits<{ close: []; published: [message: string]; sourcePage: [number: number, text?: string, located?: KnowledgeChunkItem] }>()
const section = ref(props.initialSection ?? 'original')
const activeVersion = ref<KnowledgeDocument>()
const shown = computed(() => activeVersion.value ?? props.document)
const unavailable = computed(() => shown.value.original_available === false)
const narrow = window.matchMedia?.('(max-width: 1160px)')
const compact = ref(narrow?.matches ?? false)
const modal = computed(() => !!props.kb && compact.value)
const panel = ref<HTMLElement>()
const closeButton = ref<HTMLButtonElement>()
const text = ref('')
const truncated = ref(false)
const loading = ref(false)
const error = ref('')
const retry = ref(0)
const page = ref(props.initialPage ?? 1)
const pageInput = ref(page.value)
const pdfPageCount = ref<number>()
const pdfHighlightState = ref<'area' | 'text' | 'partial' | 'caption' | 'none'>('none')
const reader = ref<HTMLElement>()
const textLines = computed(() => text.value.split('\n'))
const selectedLocation = computed(() => knowledgeLocation(props.selectedChunk?.positions ?? []))
const selectedTextRange = computed(() => {
  for (const value of props.selectedChunk?.positions ?? []) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) continue
    const position = value as Record<string, unknown>
    if (position.kind !== 'text' || !Number.isSafeInteger(position.line_start)) continue
    const first = Number(position.line_start)
    const last = Number(position.line_end ?? first)
    if (first > 0 && last >= first) return { first, last }
  }
  return undefined
})
const selectionHint = computed(() => {
  if (!props.selectedChunk) return ''
  if (isText.value && selectedTextRange.value) return `已定位到${selectedLocation.value.label || '原文行号'}`
  if (isPdf.value && pdfHighlightState.value === 'area') return '已高亮分块对应的原文区域。'
  if (isPdf.value && pdfHighlightState.value === 'caption') return '已高亮插图关联正文，请对照附近的原图。'
  if (isPdf.value && pdfHighlightState.value === 'text') return '已高亮 PDF 中匹配的分块文字。'
  if (isPdf.value && pdfHighlightState.value === 'partial') return '已高亮 PDF 中匹配的文字片段，请核对原文。'
  if (isPdf.value && selectedLocation.value.page && page.value !== selectedLocation.value.page) {
    return `选中分块位于第 ${selectedLocation.value.page} 页，当前为第 ${page.value} 页。`
  }
  if (selectedLocation.value.page) return `已跳转到${selectedLocation.value.label}；此文档暂无页内高亮坐标。`
  if (selectedLocation.value.label) return `${selectedLocation.value.label}；当前预览无法精确定位。`
  return '此分块暂无原文定位。'
})
const imageTypes = new Set(['image/png', 'image/jpeg', 'image/gif', 'image/webp'])
const textTypes = new Set(['text/plain', 'text/markdown'])
const mime = computed(() => shown.value.mime.split(';')[0].trim().toLowerCase())
const officePreview = computed(() => shown.value.preview_status === 'ready' && mime.value !== 'application/pdf')
const isPdf = computed(() => mime.value === 'application/pdf' || officePreview.value)
// 浏览器内置阅读器不能回传阅读页码。进入对照后保留 PDF.js，避免反复下载和丢失位置。
const readerVersion = ref<string>()
watch([() => shown.value.id, () => props.comparing, () => props.selectedChunk], ([id, comparing, chunk]) => {
  if (readerVersion.value !== id) readerVersion.value = undefined
  if (comparing || chunk) readerVersion.value = id
}, { immediate: true })
const quickPdf = computed(() => props.embedded && props.interactivePdf && isPdf.value
  && navigator.pdfViewerEnabled && !compact.value && readerVersion.value !== shown.value.id)
const isImage = computed(() => imageTypes.has(mime.value))
const isText = computed(() => textTypes.has(mime.value))
const url = computed(() => documentFileUrl(shown.value.id))
const pdfUrl = computed(() => documentFileUrl(shown.value.id, false, officePreview.value) + '#page=' + page.value)

function changeViewport(event: MediaQueryListEvent): void {
  compact.value = event.matches
}

async function focusPanel(): Promise<void> {
  if (props.embedded) return
  await nextTick()
  if (panel.value instanceof HTMLDialogElement && panel.value.showModal && !panel.value.open) panel.value.showModal()
  closeButton.value?.focus({ preventScroll: true })
}

function goToPage(): void {
  if (Number.isSafeInteger(pageInput.value) && pageInput.value >= 1
    && (!pdfPageCount.value || pageInput.value <= pdfPageCount.value)) page.value = pageInput.value
}

function onVisiblePage(number: number): void {
  page.value = pageInput.value = number
  pdfHighlightState.value = 'none'
}

let locatedWord: { page: number; chunk: KnowledgeChunkItem } | undefined
function onLocatedPage(number: number, chunk: KnowledgeChunkItem): void {
  if (!props.comparing || !officePreview.value || chunk !== props.selectedChunk || number === page.value) return
  locatedWord = { page: number, chunk }
  onVisiblePage(number)
}

function movePage(direction: -1 | 1): void {
  const target = page.value + direction
  if (target < 1 || (pdfPageCount.value && target > pdfPageCount.value)) return
  page.value = target
  pageInput.value = target
}

function closeOnEscape(event: KeyboardEvent): void {
  // 嵌入在文控对话框中时由外层处理 Escape，以保持关闭与焦点行为一致。
  if (props.embedded) return
  event.stopPropagation()
  event.preventDefault()
  emit('close')
}

function viewVersion(version: KnowledgeDocument): void {
  activeVersion.value = version.id === props.document.id ? undefined : version
  section.value = 'original'
}

watch(modal, focusPanel)
watch([page, pdfPageCount, () => props.comparing], ([number, count, comparing]) => {
  const match = locatedWord
  locatedWord = undefined
  if (!comparing || !count) return
  if (match?.page === number && match.chunk === props.selectedChunk) emit('sourcePage', number, '', match.chunk)
  else emit('sourcePage', number, officePreview.value ? '' : undefined)
})
function reportText(number: number, content: string): void {
  if (props.comparing && page.value === number) emit('sourcePage', number, content)
}
watch(() => props.document.id, () => {
  activeVersion.value = undefined
})
watch(() => shown.value.id, () => {
  page.value = props.initialPage ?? 1
  pageInput.value = page.value
  pdfPageCount.value = undefined
  pdfHighlightState.value = 'none'
  void focusPanel()
})
watch(() => props.selectedChunk, chunk => {
  pdfHighlightState.value = 'none'
  if (!chunk) return
  const target = knowledgeLocation(chunk.positions ?? []).page
  if (target && isPdf.value) {
    page.value = target
    pageInput.value = target
  }
})
watch([selectedTextRange, text], async ([range, content]) => {
  if (!range || !content || !isText.value) return
  await nextTick()
  reader.value?.querySelector<HTMLElement>(`[data-source-line="${range.first}"]`)?.scrollIntoView?.({ block: 'center' })
})
watch([() => shown.value.id, () => isText.value && !unavailable.value && section.value === 'original', retry],
  async ([id, previewText], _previous, onCleanup) => {
  text.value = ''
  error.value = ''
  truncated.value = false
  loading.value = previewText
  if (!previewText) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  try {
    const result = await readDocumentText(id, controller.signal)
    if (!controller.signal.aborted) {
      text.value = result.text
      truncated.value = result.truncated
    }
  } catch (value) {
    if (!controller.signal.aborted) error.value = value instanceof Error ? value.message : '无法读取原文'
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
  }, { immediate: true })

onMounted(() => {
  narrow?.addEventListener('change', changeViewport)
  void focusPanel()
})
onBeforeUnmount(() => narrow?.removeEventListener('change', changeViewport))
</script>

<template>
  <component
    :is="modal ? 'dialog' : 'aside'"
    ref="panel"
    class="document-preview"
    aria-label="原文预览"
    @cancel.prevent="emit('close')"
    @keydown.esc="closeOnEscape"
  >
    <header
      v-if="!embedded"
      class="document-preview__header"
    >
      <div>
        <h2>{{ section === 'original' ? shown.name : document.name }}</h2>
        <p>
          <template v-if="shown.version_number">
            V{{ shown.version_number }} ·
          </template>
          {{ formatSize(shown.size) }} · {{ timeLabel(shown.updated_at) }}
        </p>
      </div>
      <button
        ref="closeButton"
        class="document-preview__close"
        type="button"
        aria-label="关闭预览"
        @click="emit('close')"
      >
        ×
      </button>
    </header>
    <div
      v-if="!embedded || (!quickPdf && isPdf && !unavailable && (!compact || interactivePdf))"
      class="document-preview__toolbar"
    >
      <strong v-if="comparing">文件原文</strong>
      <nav
        v-if="kb?.engine === 'native'"
        class="document-preview__sections"
        aria-label="文档详情"
      >
        <button
          type="button"
          :aria-pressed="section === 'original'"
          @click="section = 'original'"
        >
          原文
        </button>
        <button
          type="button"
          :aria-pressed="section === 'versions'"
          @click="section = 'versions'"
        >
          版本记录
        </button>
      </nav>
      <span v-else-if="!embedded">原文</span>
      <form
        v-if="section === 'original' && isPdf && !unavailable && (!compact || interactivePdf)"
        class="document-preview__pages"
        @submit.prevent="goToPage"
      >
        <button
          v-if="interactivePdf"
          type="button"
          :disabled="page <= 1"
          @click="movePage(-1)"
        >
          上一页
        </button>
        <label>页码 <input
          v-model.number="pageInput"
          type="number"
          min="1"
          :max="pdfPageCount"
          step="1"
          required
        /></label>
        <button type="submit">
          跳转
        </button>
        <span v-if="interactivePdf && pdfPageCount">/ {{ pdfPageCount }}</span>
        <button
          v-if="interactivePdf"
          type="button"
          :disabled="!pdfPageCount || page >= pdfPageCount"
          @click="movePage(1)"
        >
          下一页
        </button>
      </form>
    </div>
    <DocumentVersionHistory
      v-if="section === 'versions' && kb?.engine === 'native'"
      :document="document"
      :can-manage="!!kb.can_manage && !contentReadOnly(kb.migration_phase)"
      :open-upload="!!openVersionUpload"
      @view="viewVersion"
      @published="emit('published', $event)"
    />
    <div
      v-else
      ref="reader"
      class="document-preview__reader"
      :aria-busy="loading"
    >
      <p
        v-if="selectionHint"
        class="document-preview__selection-hint"
        role="status"
      >
        <strong v-if="selectedNumber">第 {{ selectedNumber }} 块 · </strong>{{ selectionHint }}
      </p>
      <p
        v-if="unavailable"
        class="document-preview__message"
      >
        此版本的原件不可用。
      </p>
      <p
        v-else-if="loading"
        class="document-preview__message"
        role="status"
      >
        正在读取原文…
      </p>
      <p
        v-else-if="error"
        class="document-preview__message"
        role="alert"
      >
        {{ error }}
        <button
          v-if="isText"
          type="button"
          @click="retry++"
        >
          重试
        </button>
      </p>
      <PdfSourcePreview
        v-else-if="isPdf && interactivePdf && !quickPdf"
        :size="officePreview ? undefined : shown.size"
        :url="documentFileUrl(shown.id, false, officePreview)"
        :page="page"
        :read-page-text="comparing && officePreview"
        :selected-chunk="selectedChunk"
        @page-text="reportText"
        @page-count="pdfPageCount = $event"
        @visible-page="onVisiblePage"
        @located-page="onLocatedPage"
        @highlight-state="pdfHighlightState = $event"
      />
      <iframe
        v-else-if="isPdf && !compact"
        :key="pdfUrl"
        :src="pdfUrl"
        :title="'PDF 预览 · ' + shown.name"
      />
      <div
        v-else-if="isPdf"
        class="document-preview__message"
      >
        <a
          class="document-preview__open-pdf"
          :href="pdfUrl"
          target="_blank"
          rel="noopener"
        >在浏览器中阅读 PDF ↗</a>
      </div>
      <img
        v-else-if="isImage"
        :key="url"
        :src="url"
        :alt="shown.name"
        @error="error = '原文加载失败，请重新打开或下载'"
      />
      <template v-else-if="isText">
        <p
          v-if="truncated"
          class="document-preview__message"
        >
          预览显示开头 256 KB。可下载完整原文。
        </p>
        <pre v-if="text"><span
          v-for="(line, index) in textLines"
          :key="index"
          :data-source-line="index + 1"
          :class="{ 'document-preview__highlight-line': selectedTextRange && index + 1 >= selectedTextRange.first && index + 1 <= selectedTextRange.last }"
        >{{ line }}</span></pre>
        <p
          v-else
          class="document-preview__message"
        >
          原文没有可显示的文本。
        </p>
      </template>
      <p
        v-else
        class="document-preview__message"
      >
        {{ shown.preview_status === 'pending'
          ? '正在生成预览，可先下载原件。' : '此格式可下载原件阅读。' }}
      </p>
    </div>
    <footer
      v-if="section === 'original' && !unavailable"
      class="document-preview__footer"
    >
      <button
        v-if="quickPdf"
        type="button"
        class="document-preview__switch-reader"
        @click="readerVersion = shown.id"
      >
        切换到分块阅读器
      </button>
      <a
        v-if="(isPdf && !compact) || isImage || isText"
        :href="isPdf ? pdfUrl : url"
        target="_blank"
        rel="noopener"
      >{{ officePreview ? '打开 PDF 预览 ↗' : '打开原文 ↗' }}</a>
      <a
        :href="documentFileUrl(shown.id, true)"
        :download="shown.name"
      >下载原件</a>
    </footer>
  </component>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
@use '../../styles/knowledge';

.document-preview {
  min-width: 0;
  display: flex;
  flex-direction: column;
  border: 1px solid $line;
  border-radius: $panel-radius;
  background: $surface;
  color: $ink;

  &__header { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; padding: 15px; }
  h2 { margin: 0; font-size: 16px; line-height: 1.5; overflow-wrap: anywhere; }
  &__header p { margin-top: 5px; color: $muted; font-size: 12px; }
  button, &__footer a, &__open-pdf { @include knowledge.row-action; text-decoration: none; }
  &__open-pdf { min-height: 44px; color: $green; }
  &__close { flex: none; justify-content: center; font-size: 21px; line-height: 1; width: 35px; }
  &__toolbar { display: flex; justify-content: space-between; flex-wrap: wrap; align-items: center; gap: 7px; padding: 7px 14px; border-block: 1px solid $line; color: $green; font-size: 13px; font-weight: 600; }
  &__sections { display: flex; flex-wrap: wrap; gap: 5px; }
  &__sections button[aria-pressed='true'] { background: $selection; border-color: $selection; }
  &__pages { display: flex; align-items: center; gap: 6px; font-size: 12px; font-weight: 400; }
  &__pages input { width: 63px; min-height: 34px; padding-inline: 5px; border: 1px solid $line; border-radius: $control-radius; color: $ink; }
  &__reader { position: relative; overscroll-behavior: contain; height: clamp(320px, 58dvh, 720px); flex: 0 0 auto; overflow: auto; background: $paper; }
  &__reader iframe { display: block; width: 100%; height: 100%; border: 0; }
  &__reader img { display: block; max-width: 100%; height: auto; margin: 0 auto; }
  &__reader pre { padding: 16px; margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; font: 13px/1.75 $log-mono; }
  &__reader pre span { display: block; min-height: 1.75em; }
  &__highlight-line { background: $selection; box-shadow: -4px 0 $green; }
  &__selection-hint { position: sticky; top: 0; z-index: 1; margin: 0; padding: 7px 12px; background: $selection; color: $green; font-size: 12px; }
  &__message { padding: 16px; font-size: 13px; line-height: 1.65; color: $muted; }
  &__footer { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 7px; padding: 11px 14px; border-top: 1px solid $line; }
}
dialog.document-preview {
  position: fixed;
  inset: 0;
  width: 100%;
  height: 100dvh;
  max-width: none;
  max-height: none;
  padding: 0;
  margin: 0;
  border: 0;
  border-radius: 0;
  overscroll-behavior: contain;

  &:not([open]) { display: none; }
  .document-preview__reader { height: auto; min-height: 0; flex: 1; }
}
</style>
