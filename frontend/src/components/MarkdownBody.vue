<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { renderMarkdown, renderCitations } from '../utils/markdown'
import { decorateMarkdownBlocks } from '../utils/markdownBlocks'
import { splitAnswerTables } from '../utils/answerTables'
import AnswerTable from './chat/AnswerTable.vue'
import type { highlightCode } from '../utils/codeHighlight'

defineOptions({ inheritAttrs: false })
const props = defineProps<{ content: string; citationIndices?: number[]; enhanceBlocks?: boolean; canCopyCode?: boolean; userMessage?: boolean; pythonSource?: boolean }>()
const emit = defineEmits<{ cite: [index: number, trigger: HTMLElement, cited: number[]] }>()
const sanitized = computed(() => {
  if (!props.pythonSource) return renderMarkdown(props.content, props.userMessage)
  // 报表代码可能包含任意 Markdown 围栏或 HTML，始终按文本装入代码块。
  const code = document.createElement('code')
  code.className = 'language-python'
  code.textContent = props.content
  return '<pre>' + code.outerHTML + '</pre>'
})
const rendered = computed(() => renderCitations(sanitized.value, props.citationIndices ?? []))
const highlight = shallowRef<typeof highlightCode>()
const html = computed(() => props.enhanceBlocks
  ? decorateMarkdownBlocks(rendered.value.html, props.canCopyCode === true, highlight.value)
  : rendered.value.html)
const parts = computed(() => props.enhanceBlocks && html.value.includes('<table') ? splitAnswerTables(html.value) : null)
const copyAnnouncement = ref('')
let lastCopyButton: HTMLButtonElement | undefined

watch(() => props.enhanceBlocks && sanitized.value.includes('<pre><code class="language-'), (hasLanguage) => {
  if (!hasLanguage || highlight.value) return
  // 文字和表格回答无需加载语法包，加载失败时直接显示原代码。
  void import('../utils/codeHighlight').then(module => { highlight.value = module.highlightCode }).catch(() => {})
}, { immediate: true })

async function handleClick(event: MouseEvent): Promise<void> {
  const target = (event.target as Element).closest<HTMLButtonElement>('button')
  if (!target) return
  if (target.dataset.cite) {
    emit('cite', Number(target.dataset.cite), target, rendered.value.cited)
    return
  }
  const pre = target.closest('.markdown-body__code-header')?.nextElementSibling
  if (props.canCopyCode && pre instanceof HTMLPreElement) {
    if (target.classList.contains('markdown-body__wrap')) {
      const wrap = pre.classList.toggle('markdown-body__wrapped')
      target.setAttribute('aria-pressed', String(wrap))
      target.textContent = wrap ? '取消换行' : '换行'
      return
    }
    if (target.classList.contains('markdown-body__download')) {
      // 始终保存为纯文本，不让回答中的语言标记决定可执行文件扩展名。
      const link = document.createElement('a')
      link.href = URL.createObjectURL(new Blob([pre.textContent ?? ''], { type: 'text/plain;charset=utf-8' }))
      link.download = '代码片段.txt'
      link.click()
      setTimeout(() => URL.revokeObjectURL(link.href), 1000)
      return
    }
  }
  const isDraft = target.classList.contains('markdown-body__copy-draft')
  if (!props.canCopyCode || (!isDraft && !target.classList.contains('markdown-body__copy'))) return
  const quote = target.closest('.markdown-body__draft')?.querySelector<HTMLElement>(':scope > blockquote')
  const text = isDraft ? (quote && draftText(quote))
    : target.closest('.markdown-body__code')?.querySelector('pre > code')?.textContent
  if (!text) return
  if (lastCopyButton) lastCopyButton.textContent = lastCopyButton.classList.contains('markdown-body__copy-draft') ? '复制文案' : '复制代码'
  lastCopyButton = target
  copyAnnouncement.value = ''
  let copied = false
  try {
    await navigator.clipboard.writeText(text)
    copied = true
  } catch {
    // 剪贴板权限受限时保留可选中的原文，便于手动复制。
  }
  if (lastCopyButton !== target || !target.isConnected) return
  target.textContent = copied ? '已复制' : '复制失败'
  const kind = isDraft ? '文案' : '代码'
  copyAnnouncement.value = copied ? kind + '已复制' : '复制失败，请手动选中' + kind
}

function draftText(quote: HTMLElement): string {
  const body = quote.cloneNode(true) as HTMLElement
  // 从已清洗的正文提取文字，保留通知里的换行和编号，排除高亮代码的操作按钮。
  body.querySelectorAll('.markdown-body__code-header').forEach(header => header.remove())
  body.querySelectorAll('br').forEach(lineBreak => lineBreak.replaceWith('\n'))
  for (const list of body.querySelectorAll('ol, ul')) {
    const start = Number(list.getAttribute('start') || 1)
    Array.from(list.children).forEach((item, index) => item.prepend(list.tagName === 'OL' ? (start + index) + '. ' : '• '))
  }
  return Array.from(body.children, block => block.textContent?.trim()).join('\n\n') || body.textContent?.trim() || ''
}
</script>

<template>
  <!-- eslint-disable vue/no-v-html -- 内容已由 DOMPurify 白名单清洗 -->
  <div
    v-if="parts"
    class="markdown-body"
    v-bind="$attrs"
    @click="handleClick"
  >
    <template
      v-for="(part, index) in parts"
      :key="index"
    >
      <AnswerTable
        v-if="'grid' in part"
        :grid="part.grid"
        :interactive="canCopyCode === true"
      />
      <div
        v-else
        class="markdown-body__fragment"
        v-html="part.html"
      />
    </template>
  </div>
  <div
    v-else
    class="markdown-body"
    v-bind="$attrs"
    @click="handleClick"
    v-html="html"
  />
  <span
    v-if="canCopyCode"
    class="markdown-body__announcement"
    role="status"
  >{{ copyAnnouncement }}</span>
  <slot
    name="after"
    :cited="rendered.cited"
  />
</template>

<style scoped lang="scss">
@use '../styles/variables' as *;
.markdown-body {
  overflow-wrap: anywhere; overflow-x: auto; font-size: 14px; line-height: 1.95;
  :deep(p) { margin: 0 0 12px; }
  :deep(p:last-child) { margin-bottom: 0; }
  :deep(h1), :deep(h2), :deep(h3), :deep(h4) { margin: 18px 0 10px; font-weight: 500; line-height: 1.5; }
  :deep(h1) { font-size: 22px; }
  :deep(h2) { font-size: 19px; }
  :deep(h3) { font-size: 16px; }
  :deep(h4) { font-size: 14px; }
  :deep(ul), :deep(ol) { margin: 8px 0 12px; padding-left: 22px; }
  :deep(li) { margin: 4px 0; }
  :deep(li > p) { margin: 0; }
  :deep(table) { width: 100%; border-collapse: collapse; margin: 12px 0; font-size: 13px; }
  :deep(th), :deep(td) { border: 1px solid $line; padding: 7px 10px; text-align: left; vertical-align: top; }
  :deep(th) { background: $paper; color: $muted; font-weight: 500; }
  :deep(tr:nth-child(even)) { background: $paper; }
  :deep(code) { background: $sidebar; border-radius: 3px; padding: 1px 5px; font-family: 'Cascadia Code', Consolas, monospace; font-size: 12px; }
  :deep(pre) { background: $code-background; color: $code-ink; border-radius: 7px; margin: 12px 0; padding: 15px 17px; overflow-x: auto; line-height: 1.65; }
  :deep(pre code) { background: none; color: inherit; padding: 0; font-size: 13px; }
  :deep(pre.markdown-body__wrapped) { white-space: pre-wrap; overflow-wrap: anywhere; }
  :deep(blockquote) { border-left: 3px solid $line; color: $muted; margin: 12px 0; padding: 2px 0 2px 13px; }
  :deep(a) { color: $green; text-decoration: underline; }
  :deep(hr) { border: 0; border-top: 1px solid $line; margin: 18px 0; }
  :deep(strong) { font-weight: 600; }
  :deep(.markdown-body__lead) { margin-bottom: 8px; font-size: clamp(18px, 1.6vw, 22px); line-height: 1.55; text-wrap: balance; }
  :deep(.markdown-body__draft) {
    margin: 16px 0 10px; padding: 12px 16px; border-inline-start: 3px solid $green;
    border-radius: $control-radius; background: $sidebar;
    blockquote { margin: 0; padding: 0; border: 0; color: $ink; }
  }
  :deep(.markdown-body__draft-header) {
    display: flex; align-items: baseline; justify-content: space-between; gap: 10px; margin-bottom: 6px;
    h3 { margin: 0; color: $green; font-weight: 600; }
  }
  :deep(.markdown-body__copy-draft) {
    flex: none; padding: 4px 6px; border: 0; border-radius: $control-radius; background: transparent; color: $green; font: inherit; font-size: 12px;
    &:hover, &:focus-visible { background: $selection; }
  }
  :deep(.citation) { margin-inline: 2px; border: 0; border-radius: 4px; padding: 0 4px; color: $green; background: $sidebar; font-size: 0.8em; }
  :deep(.citation:hover) { background: $selection; }

  :deep(.markdown-body__table) {
    max-width: 100%;
    margin: 12px 0;
    overflow-x: auto;
    border: 1px solid $line;
    border-radius: $control-radius;

    table { width: max-content; min-width: 100%; margin: 0; }
    :is(th, td) { max-width: 22rem; overflow-wrap: anywhere; }
    th { color: $ink; background: $sidebar; }
    [align='right'] { text-align: right; }
    [align='center'] { text-align: center; }
    :is(th, td):first-child { border-inline-start: 0; }
    :is(th, td):last-child { border-inline-end: 0; }
    thead th { border-top: 0; }
    tbody tr:last-child td { border-bottom: 0; }
  }

  :deep(.markdown-body__code) {
    max-width: 100%;
    margin: 18px 0;
    border: 1px solid $line;
    border-radius: 15px;
    background: $code-background;
    overflow: hidden;

    pre { margin: 0; border-radius: 0; scrollbar-width: thin; }
    .hljs-comment { color: $code-comment; }
    :is(.hljs-keyword, .hljs-selector-tag, .hljs-meta) { color: $code-keyword; }
    :is(.hljs-string, .hljs-regexp, .hljs-attr) { color: $code-string; }
    :is(.hljs-number, .hljs-literal, .hljs-built_in, .hljs-title) { color: $code-value; }
  }

  :deep(.markdown-body__code-header) {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 2px;
    padding: 7px 10px 7px 16px;
    color: $code-muted;
    border-bottom: 1px solid $code-line;
    font-size: 13px;
    user-select: none;
    span { margin-right: auto; font-weight: 600; }
  }

  :deep(.markdown-body__code-header button) {
    flex: none;
    min-height: 28px;
    padding: 2px 7px;
    border: 1px solid transparent;
    border-radius: $control-radius;
    background: transparent;
    color: inherit;
    font: inherit;
    cursor: pointer;

    &:hover, &[aria-pressed='true'] { background: $code-line; color: $code-ink; }
  }

  :deep(:is(.markdown-body__table, .markdown-body__copy):focus-visible) {
    outline: 2px solid $green;
    outline-offset: -2px;
  }

  &__announcement {
    position: absolute;
    // 提示供屏幕阅读器使用。固定起点避免长正文末尾的静态位置撑高外层页面。
    inset-block-start: 0;
    inset-inline-start: 0;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
    white-space: nowrap;
  }
}
</style>
