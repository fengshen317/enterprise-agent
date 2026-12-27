<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = defineProps<{ root: HTMLElement | null; disabled: boolean }>()
const emit = defineEmits<{ quote: [text: string] }>()
const selected = ref<{ text: string; top: number; left: number }>()
const popoverWidth = 114
const gap = 8
const buttonHeight = 36
function clear(): void {
  selected.value = undefined
}
function read(): void {
  clear()
  const selection = document.getSelection()
  if (!selection || selection.isCollapsed || !selection.rangeCount || props.disabled) return
  const range = selection.getRangeAt(0)
  const root = props.root
  if (!root?.contains(range.commonAncestorContainer)) return
  const start = range.startContainer
  const body = (start instanceof Element ? start : start.parentElement)?.closest('.answer-message__body, .chat-report')
  if (!body?.contains(range.endContainer) || body.closest('article')?.dataset.streaming === 'true'
    || body.closest('dialog') || (start instanceof Element ? start : start.parentElement)?.closest('button, dialog')) return
  const rect = range.getBoundingClientRect()
  if (!rect.width || !rect.height) return
  // 引用仅保留所选正文，不能把复制按钮或表格排序符号一起写入提问。
  const fragment = range.cloneContents()
  fragment.querySelectorAll('button:not(.citation), .markdown-body__code-header, .answer-table__tools').forEach(node => node.remove())
  fragment.querySelectorAll('br').forEach(br => br.replaceWith('\n'))
  fragment.querySelectorAll('p, li, tr, td, th, pre').forEach(node => node.append('\n'))
  const text = fragment.textContent?.trim()
  if (!text) return
  selected.value = {
    text,
    top: rect.top > buttonHeight + gap ? rect.top - buttonHeight - gap : Math.min(innerHeight - buttonHeight - gap, rect.bottom + gap),
    left: Math.max(gap, Math.min(innerWidth - popoverWidth - gap, rect.left + (rect.width - popoverWidth) / 2)),
  }
}
function ask(): void {
  if (!selected.value || props.disabled) return
  const { text } = selected.value
  document.getSelection()?.removeAllRanges()
  clear()
  emit('quote', text)
}
function onKey(event: KeyboardEvent): void {
  if (event.key === 'Escape') clear()
}
watch(() => [props.root, props.disabled], clear)
onMounted(() => {
  document.addEventListener('selectionchange', read)
  document.addEventListener('keydown', onKey)
  window.addEventListener('scroll', clear, true)
  window.addEventListener('resize', clear)
})
onBeforeUnmount(() => {
  document.removeEventListener('selectionchange', read)
  document.removeEventListener('keydown', onKey)
  window.removeEventListener('scroll', clear, true)
  window.removeEventListener('resize', clear)
})
</script>

<template>
  <Teleport to="body">
    <button
      v-if="selected"
      type="button"
      class="answer-selection"
      :style="{ top: selected.top + 'px', left: selected.left + 'px', width: popoverWidth + 'px', height: buttonHeight + 'px' }"
      @pointerdown.prevent
      @click="ask"
    >
      <svg
        aria-hidden="true"
        viewBox="0 0 24 24"
      ><path d="M4 5h16v12H9l-5 4zM8 9h8M8 13h5" /></svg>
      引用追问
    </button>
  </Teleport>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.answer-selection {
  position: fixed; z-index: 20; display: flex; align-items: center; justify-content: center; gap: 6px;
  background: $surface; color: $ink; border: 1px solid $line; border-radius: 20px; box-shadow: var(--shadow); font-size: 13px;
  &:hover { background: $sidebar; }
  svg { width: 17px; height: 17px; stroke: currentColor; fill: none; stroke-width: 1.7; stroke-linejoin: round; }
}
</style>
