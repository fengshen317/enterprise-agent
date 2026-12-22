<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { readParsedDocument, type KnowledgeChunkItem, type KnowledgeDocument } from '../../api/knowledge'
import DocumentPreview from '../knowledge/DocumentPreview.vue'
import ChunkReading from './ChunkReading.vue'
import { buildReading, bundleReading, position, readingMarkdownSections, type ReadingBlock } from './parsedText'

const props = defineProps<{
  doc?: KnowledgeDocument; chunks?: KnowledgeChunkItem[]; name: string; start?: number; expectedRun?: string
}>()
const emit = defineEmits<{ jump: [index: number, run?: string]; locate: [index: number, run?: string] }>()
const modes = { read: '阅读', code: 'Markdown 源码', compare: '原文对照' }
const filters = { all: '目录', image: '图片', table: '表格' }
const mode = ref<keyof typeof modes>('read')
const filter = ref<keyof typeof filters>('all')
const query = ref('')
const article = ref<HTMLElement>()
const catalog = ref<HTMLElement>()
const collapsed = ref(window.matchMedia?.('(max-width: 900px)').matches ?? false)
const font = ref(16)
const notes = ref(true)
const blocks = shallowRef<ReadingBlock[]>([])
const selected = ref(0)
const current = computed(() => blocks.value[selected.value])
const run = ref<string>()
const legacy = ref(false)
const loading = ref(false)
const failure = ref('')
const message = ref('')
const saving = ref(false)
const zoom = ref<HTMLDialogElement>()
const picture = ref(-1)
const scale = ref(100)
const missing = ref(new Set<string>())
const pictures = computed(() => blocks.value.filter(b => b.figure))
const tables = computed(() => blocks.value.filter(b => b.table))
const markdownSections = computed(() => readingMarkdownSections(blocks.value))
const markdown = computed(() => '# ' + props.name + markdownSections.value.filter(part => part.text)
  .map(part => (part.continuation ? '\n' : '\n\n') + part.text).join('') + '\n')
const list = computed(() => {
  const term = query.value.trim().toLowerCase()
  return blocks.value.flatMap((b, i) => {
    if (filter.value === 'image' && !b.figure || filter.value === 'table' && !b.table) return []
    if (term && !(b.context + '\n' + b.text).toLowerCase().includes(term)) return []
    if (!term && filter.value === 'all' && i && !b.heading && b.context) return []
    const title = b.context.split(' / ').at(-1) || b.text.split('\n')[0]?.slice(0, 48) || b.location
    return [{ i, title: title || '第 ' + (b.index + 1) + ' 块' }]
  })
})
const active = computed(() => [...list.value].reverse().find(entry => entry.i <= selected.value)?.i)
let controller = new AbortController()
let pinned: number | undefined

async function load(expected?: string) {
  controller.abort()
  controller = new AbortController()
  const signal = controller.signal
  loading.value = true
  failure.value = message.value = ''
  blocks.value = []
  missing.value.clear()
  run.value = undefined
  try {
    const result = props.doc ? await readParsedDocument(props.doc.id, signal, expected) : { chunks: props.chunks, run: undefined }
    if (signal.aborted) return
    if (!result.chunks?.length) throw new Error('没有可阅读的解析结果。')
    run.value = result.run
    legacy.value = !position(result.chunks[0]).fulltext_version
    blocks.value = buildReading(result.chunks, props.doc?.id, run.value)
    const start = props.start ?? 0
    selected.value = Math.max(0, blocks.value.findIndex(b => b.index <= start && start <= b.end))
  } catch (error) {
    if (!signal.aborted) failure.value = error instanceof Error ? error.message : '无法读取解析全文'
  } finally {
    if (!signal.aborted) {
      loading.value = false
      await nextTick()
      if (!signal.aborted && current.value) go(selected.value)
    }
  }
}
watch([() => props.doc?.id, () => props.chunks], () => load(props.expectedRun), { immediate: true })
onBeforeUnmount(() => controller.abort())

function go(i: number) {
  const host = article.value
  const el = host?.children[i]
  if (!host || !el || !blocks.value[i]) return
  selected.value = i
  host.scrollTop += el.getBoundingClientRect().top - host.getBoundingClientRect().top - 12
  pinned = host.scrollTop
  emit('locate', blocks.value[i].index, run.value)
}
function scroll() {
  const host = article.value
  if (!host || pinned === host.scrollTop) return
  pinned = undefined
  // 只根据右栏真实滚动更新定位，原件的异步翻页不会反向改变当前段落。
  const top = host.getBoundingClientRect().top + Math.min(86, host.clientHeight / 4)
  let lo = 0
  let hi = host.children.length
  while (lo < hi) {
    const mid = Math.floor((lo + hi) / 2)
    if (host.children[mid].getBoundingClientRect().top <= top) lo = mid + 1
    else hi = mid
  }
  const next = Math.max(0, lo - 1)
  if (selected.value !== next) {
    selected.value = next
    emit('locate', blocks.value[next].index, run.value)
  }
}
watch(active, () => {
  const host = catalog.value
  const el = host?.querySelector<HTMLElement>('[aria-current="true"]')
  if (!host || !el) return
  const y = el.getBoundingClientRect().top - host.getBoundingClientRect().top
  if (y < 0 || y + el.offsetHeight > host.clientHeight) host.scrollTop += y - host.clientHeight / 2
}, { flush: 'post' })
watch([mode, font, collapsed, notes], () => go(selected.value), { flush: 'post' })
function navigate(i: number) {
  if (window.matchMedia?.('(max-width: 900px)').matches) collapsed.value = true
  go(i)
}
function compare(i: number) {
  mode.value = 'compare'
  go(i)
}
function enlarge(i: number) {
  picture.value = i
  scale.value = 100
  if (!zoom.value?.open) zoom.value?.showModal()
}
async function copy(text: string) {
  try {
    await navigator.clipboard.writeText(text)
    message.value = '已复制 Markdown'
  } catch { message.value = '复制未获允许，可切换到源码手动复制。' }
}
async function download(zip: boolean) {
  const signal = controller.signal
  saving.value = true
  message.value = ''
  try {
    const data = zip ? await bundleReading(markdown.value, pictures.value.map(b => b.figure!), signal, props.doc?.id, run.value)
      : new Blob([markdown.value], { type: 'text/markdown;charset=utf-8' })
    if (signal.aborted) return
    const link = document.createElement('a')
    link.href = URL.createObjectURL(data)
    link.download = props.name + (zip ? '.zip' : '.md')
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(link.href), 30000)
  } catch {
    if (!signal.aborted) message.value = '图片读取失败，未导出不完整的压缩包。请刷新后重试。'
  } finally { saving.value = false }
}
</script>

<template>
  <div
    class="parsed-text"
    aria-label="解析全文阅读器"
  >
    <p
      v-if="loading"
      role="status"
    >
      正在读取解析全文…
    </p>
    <p
      v-else-if="failure"
      role="alert"
    >
      {{ failure }} <button
        type="button"
        @click="load()"
      >
        重新加载
      </button>
    </p>
    <template v-else-if="current">
      <div class="parsed-text__toolbar">
        <button
          type="button"
          aria-label="切换目录"
          :aria-expanded="!collapsed"
          @click="collapsed = !collapsed"
        >
          ☰ 目录
        </button>
        <div class="parsed-text__group">
          <button
            v-for="(title, key) in modes"
            :key="key"
            type="button"
            :aria-pressed="mode === key"
            @click="mode = key"
          >
            {{ title }}
          </button>
        </div>
        <div class="parsed-text__tools">
          <button
            v-if="mode === 'code'"
            type="button"
            @click="copy(markdown)"
          >
            复制全文
          </button>
          <template v-else>
            <button
              v-if="blocks.some(b => b.generated)"
              type="button"
              :aria-pressed="notes"
              @click="notes = !notes"
            >
              图片解读
            </button>
            <button
              type="button"
              aria-label="减小字号"
              :disabled="font <= 14"
              @click="font--"
            >
              A−
            </button>
            {{ font }}
            <button
              type="button"
              aria-label="增大字号"
              :disabled="font >= 22"
              @click="font++"
            >
              A+
            </button>
          </template>
          <button
            type="button"
            :disabled="saving"
            title="仅下载文本，插图使用相对路径"
            @click="download(false)"
          >
            导出 MD
          </button>
          <button
            v-if="pictures.length"
            class="parsed-text__save"
            type="button"
            :disabled="saving"
            @click="download(true)"
          >
            {{ saving ? '打包中…' : '含图导出 ZIP' }}
          </button>
        </div>
      </div>
      <div
        v-if="legacy || message"
        class="parsed-text__notice"
        role="status"
      >
        {{ message || '旧索引按已有分块展示，长段可能含重叠文字。重新解析后可更新。' }}
        <button
          v-if="message"
          type="button"
          aria-label="关闭提示"
          @click="message = ''"
        >
          ×
        </button>
      </div>
      <div class="parsed-text__layout">
        <aside v-if="!collapsed">
          <div class="parsed-text__group">
            <button
              v-for="(title, key) in filters"
              :key="key"
              type="button"
              :aria-pressed="filter === key"
              @click="filter = key"
            >
              {{ title }} {{ key === 'image' ? pictures.length : key === 'table' ? tables.length : '' }}
            </button>
          </div>
          <input
            v-model="query"
            type="search"
            aria-label="查找文档内容"
            placeholder="查找文档内容"
            @keydown.enter.prevent="list.length && navigate(list[0].i)"
          />
          <div
            ref="catalog"
            class="parsed-text__catalog"
          >
            <small v-if="!list.length">没有匹配的内容</small>
            <button
              v-for="(entry, number) in list"
              :key="entry.i"
              type="button"
              :aria-current="active === entry.i"
              @click="navigate(entry.i)"
            >
              <small>{{ String(number + 1).padStart(2, '0') }}</small>
              <span>{{ entry.title }}</span>
            </button>
          </div>
          <footer>
            <button
              type="button"
              :disabled="!selected"
              aria-label="上一段"
              @click="go(selected - 1)"
            >
              ↑
            </button>
            {{ selected + 1 }} / {{ blocks.length }}
            <button
              type="button"
              :disabled="selected + 1 === blocks.length"
              aria-label="下一段"
              @click="go(selected + 1)"
            >
              ↓
            </button>
          </footer>
        </aside>
        <div
          class="parsed-text__panes"
          :class="{ 'parsed-text__panes--split': mode === 'compare' }"
        >
          <div
            v-if="mode === 'compare'"
            class="parsed-text__original"
          >
            <DocumentPreview
              v-if="doc"
              :document="doc"
              :selected-chunk="current.item"
              :selected-number="current.index + 1"
              comparing
              interactive-pdf
              embedded
            />
            <slot
              v-else
              name="source"
            />
          </div>
          <div
            ref="article"
            class="parsed-text__article"
            :style="{ fontSize: font + 'px' }"
            @scroll.passive="scroll"
          >
            <section
              v-for="(b, i) in blocks"
              :key="b.index"
              :data-ordinal="b.index"
              :class="{ 'parsed-text__selected': mode === 'compare' && selected === i }"
              @click="mode === 'compare' && go(i)"
            >
              <pre v-if="mode === 'code'">{{ (i === 0 ? '# ' + name + '\n\n' : '') + markdownSections[i].text }}</pre>
              <template v-else>
                <div class="parsed-text__meta">
                  <span>{{ b.location.replace(b.context + ' · ', '') || b.context }}</span>
                  <button
                    v-if="mode !== 'compare'"
                    type="button"
                    @click.stop="compare(i)"
                  >
                    对照原文
                  </button>
                  <button
                    type="button"
                    @click.stop="emit('jump', b.index, run)"
                  >
                    查看分块 {{ b.index + 1 }}{{ b.end > b.index ? '–' + (b.end + 1) : '' }}
                  </button>
                </div>
                <h3 v-if="b.heading">
                  {{ b.heading }}
                </h3>
                <figure v-if="b.figure">
                  <button
                    v-if="!missing.has(b.figure.src)"
                    type="button"
                    title="放大图片"
                    @click.stop="enlarge(pictures.indexOf(b))"
                  >
                    <img
                      :src="b.figure.src"
                      loading="lazy"
                      :alt="b.context || '文档插图'"
                      @error="missing.add(b.figure.src)"
                    />
                  </button>
                  <figcaption>{{ missing.has(b.figure.src) ? '图片读取失败，请核对原文' : '图 ' + (pictures.indexOf(b) + 1) + ' · 点击放大' }}</figcaption>
                </figure>
                <details
                  v-if="b.generated || (b.ocr && !b.table && (b.figure || position(b.item).figure_id))"
                  :open="b.generated && notes"
                  @click.stop
                >
                  <summary>{{ b.generated ? '模型解读 · 请对照原图' : '图片识别文字' }}</summary>
                  <p>{{ b.text }}</p>
                </details>
                <template v-else-if="b.table">
                  <button
                    type="button"
                    @click.stop="copy(b.markdown)"
                  >
                    复制表格
                  </button>
                  <ChunkReading :item="{ ...b.item, content: b.text, reading_content: null }" />
                </template>
                <p v-else-if="b.text">
                  {{ b.text }}
                </p>
              </template>
            </section>
          </div>
        </div>
      </div>
    </template>
    <dialog
      ref="zoom"
      class="parsed-text__zoom"
      aria-label="放大图片"
    >
      <div>
        <img
          :src="pictures[picture]?.figure?.src"
          :style="{ width: scale + '%' }"
          alt="文档插图"
        />
      </div>
      <footer>
        <button
          type="button"
          :disabled="picture <= 0"
          @click="enlarge(picture - 1)"
        >
          上一张
        </button>
        {{ picture + 1 }} / {{ pictures.length }}
        <button
          type="button"
          :disabled="picture + 1 === pictures.length"
          @click="enlarge(picture + 1)"
        >
          下一张
        </button>
        <button
          type="button"
          :disabled="scale <= 50"
          @click="scale -= 25"
        >
          −
        </button>
        <button
          type="button"
          @click="scale = 100"
        >
          {{ scale }}%
        </button>
        <button
          type="button"
          :disabled="scale >= 400"
          @click="scale += 25"
        >
          ＋
        </button>
        <button
          type="button"
          @click="zoom?.close()"
        >
          关闭
        </button>
      </footer>
    </dialog>
  </div>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;

.parsed-text {
  flex: 1; min-height: 0; min-width: 0; display: flex; flex-direction: column;
  border: 1px solid $line; border-radius: $panel-radius; overflow: hidden;
  color: $ink; background: $surface; font-size: 14px;
  > p, &__notice { padding: 10px 16px; }
  &__notice { color: $log-warning; background: $log-warning-bg; }
  button {
    display: inline-flex; align-items: center; justify-content: center; font: inherit; cursor: pointer;
    padding: 7px 10px; min-height: 32px; color: $green; background: transparent; border: 0; border-radius: $control-radius;
    &:hover { background: $hero; }
    &:disabled { opacity: .45; cursor: default; }
    &[aria-pressed='true'] { background: $surface; box-shadow: 0 1px 4px rgb(21 50 40 / 10%); font-weight: 600; }
    &.parsed-text__save { background: $green; color: $on-green; }
  }
  &__toolbar, &__group, &__tools, &__meta, footer { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  &__toolbar { padding: 9px 14px; border-bottom: 1px solid $line; font-size: 13px; }
  &__group { background: $sidebar; padding: 3px; border-radius: 8px; gap: 2px; }
  &__tools { margin-left: auto; }
  &__layout { display: flex; flex: 1; min-height: 0; position: relative; }
  aside {
    width: 243px; background: $library-background; display: flex; flex-direction: column; flex: none;
    padding: 14px 12px; gap: 12px; border-right: 1px solid $line;
    .parsed-text__group button { flex: 1; padding-inline: 3px; font-size: 13px; }
    input { width: 100%; min-height: 36px; padding: 7px 10px; border: 1px solid $line; border-radius: $control-radius; }
  }
  &__catalog {
    flex: 1; overflow: auto;
    button { width: 100%; gap: 10px; align-items: baseline; justify-content: flex-start; text-align: left; color: $ink; line-height: 1.7; }
    span { white-space: normal; overflow-wrap: anywhere; }
    small { color: $muted; }
    [aria-current='true'] { color: $green; background: $selection; font-weight: 600; }
  }
  footer { justify-content: space-between; border-top: 1px solid $line; padding-top: 8px; color: $muted; }
  &__panes { display: grid; flex: 1; min-width: 0; grid-template-rows: minmax(0, 1fr); grid-template-columns: minmax(0, 1fr); }
  &__panes--split { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  &__original {
    display: flex; flex-direction: column; overflow: auto; min-width: 0; min-height: 0; border-right: 1px solid $line;
    :deep(.document-preview) { flex: 1; min-height: 0; overflow: auto; }
    // PDF 阅读器在这个区域中独立滚动，原文定位不能滚到外层容器。
    :deep(.document-preview__reader) { flex: 1; height: auto; min-height: 0; overflow: auto; }
  }
  &__article {
    overflow: auto; padding: 16px; background: $library-background; overscroll-behavior: contain;
    container-type: size;
    section {
      max-width: 950px; margin: 0 auto; background: $surface; padding: 14px clamp(18px, 4cqw, 52px);
      overflow-wrap: anywhere; line-height: 1.85; border-inline: 1px solid $line;
      &:first-child { border-top: 1px solid $line; border-radius: $panel-radius $panel-radius 0 0; }
      &:last-child { min-height: calc(100cqh - 12px); }
    }
    h3 { font-size: 1.45em; margin: 8px 0 12px; line-height: 1.45; }
    p, pre { white-space: pre-wrap; margin: 0; color: $ink; overflow-wrap: anywhere; }
    pre { font: .9em/1.75 $log-mono; }
    figure { border: 1px solid $line; margin: 8px 0; border-radius: 9px; overflow: hidden; }
    figure button { width: 100%; padding: 8px; cursor: zoom-in; }
    img { width: 100%; height: clamp(190px, 36cqw, 355px); object-fit: contain; }
    figcaption { color: $muted; font-size: 13px; background: $library-background; padding: 6px 15px; }
    details { background: $hero; border-radius: 7px; padding: 7px 14px; font-size: .9em; }
    summary { color: $green; cursor: pointer; font-weight: 600; }
  }
  &__selected { box-shadow: inset 3px 0 $green; }
  &__meta { color: $muted; font-size: 12px; gap: 3px; span { margin-right: auto; } button { padding: 3px 6px; min-height: 22px; } }
  &__zoom {
    width: 92vw; height: 90dvh; border: none; border-radius: $panel-radius;
    &[open] { display: flex; flex-direction: column; }
    > div { flex: 1; overflow: auto; text-align: center; }
    img { max-width: none; }
    footer { justify-content: center; }
    &::backdrop { background: rgb(12 29 23 / 70%); }
  }
  @media (max-width: $knowledge-stack-width) {
    aside { position: absolute; inset: 0 auto 0 0; z-index: 1; box-shadow: 5px 0 20px rgb(22 51 40 / 10%); }
    &__panes--split { grid-template-columns: minmax(0, 1fr); grid-template-rows: 40% 60%; }
    &__toolbar { padding: 5px; gap: 2px; button { padding: 4px 6px; } }
    &__tools { margin-left: 0; }
    &__article { padding: 5px; }
  }
}
</style>
