<script setup lang="ts">
import { nextTick, ref } from 'vue'
import type { Message } from '../../api/chat'
import MarkdownBody from '../MarkdownBody.vue'

const props = defineProps<{ message: Message; disabled: boolean; submitting: boolean; canRemember?: boolean }>()
const emit = defineEmits<{ submit: [content: string]; locate: [source: string]; remember: [] }>()
const editing = ref(false)
const text = ref('')
const copyLabel = ref('复制')
const editor = ref<HTMLTextAreaElement>()
const editButton = ref<HTMLButtonElement>()

async function edit(): Promise<void> {
  text.value = props.message.content
  editing.value = true
  await nextTick()
  editor.value?.focus()
}
async function cancel(): Promise<void> {
  if (props.submitting) return
  editing.value = false
  await nextTick()
  editButton.value?.focus({ preventScroll: true })
}
async function copy(): Promise<void> {
  try {
    await navigator.clipboard.writeText(props.message.content)
    copyLabel.value = '已复制'
  } catch { copyLabel.value = '请手动复制' }
}
</script>

<template>
  <div
    class="question-message"
    :class="{ 'question-message--editing': editing }"
  >
    <template v-if="!editing">
      <button
        v-if="message.regenerated_from"
        type="button"
        class="question-message__source"
        @click="emit('locate', message.regenerated_from)"
      >
        重新生成 · 查看原回答 ↑
      </button>
      <div class="question-message__bubble">
        <MarkdownBody
          class="chat__body"
          user-message
          :content="message.content"
        />
        <small v-if="message.selected_resources?.length">本轮选择 · {{ message.selected_resources.join('、') }}</small>
      </div>
      <div class="question-message__actions">
        <button
          type="button"
          aria-label="复制问题"
          :title="copyLabel"
          @click="copy"
          @blur="copyLabel = '复制'"
        >
          <svg
            viewBox="0 0 24 24"
            aria-hidden="true"
          ><rect
            x="8"
            y="8"
            width="13"
            height="13"
            rx="3"
          /><path d="M4 16a2 2 0 0 1-1-2V6a3 3 0 0 1 3-3h8a2 2 0 0 1 2 1" /></svg>
          <span
            v-if="copyLabel !== '复制'"
            role="status"
          >{{ copyLabel }}</span>
        </button>
        <button
          ref="editButton"
          type="button"
          :disabled="disabled"
          aria-label="编辑问题"
          title="编辑问题"
          @click="edit"
        >
          <svg
            viewBox="0 0 24 24"
            aria-hidden="true"
          ><path d="m4 16 12-12q1.8-1.8 3.6 0l.4.4q1.8 1.8 0 3.6L8 20l-5 1zM14 6l4 4" /></svg>
        </button>
        <button
          v-if="canRemember && message.content.trim()"
          type="button"
          aria-haspopup="dialog"
          aria-label="保存为记忆"
          title="保存为记忆"
          @click="emit('remember')"
        >
          <svg
            viewBox="0 0 24 24"
            aria-hidden="true"
          ><path d="M6 21V5a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v16l-6-4zM9 9h6m-3-3v6" /></svg>
        </button>
      </div>
    </template>
    <div
      v-else
      class="question-message__editor"
    >
      <textarea
        ref="editor"
        v-model="text"
        rows="3"
        maxlength="20000"
        aria-label="修改问题"
        :disabled="submitting"
        @keydown.esc.stop="cancel"
      />
      <div class="question-message__confirm">
        <small>保留原记录{{ message.attachments?.length ? '，沿用原附件' : '' }}，按当前设置重新提问</small>
        <button
          type="button"
          :disabled="submitting"
          @click="cancel"
        >
          取消
        </button>
        <button
          type="button"
          class="question-message__submit"
          :disabled="disabled || !text.trim() || text === message.content"
          @click="emit('submit', text)"
        >
          发送修改
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.question-message {
  display: flex; flex-direction: column; align-items: end; gap: 4px;
  &__bubble { padding: 10px 17px; border-radius: 20px; background: $selection; min-width: 0; max-width: min(85%, 44rem); }
  &__bubble :deep(.markdown-body) { font-size: 15px; line-height: 1.7; }
  small { font-size: 12px; color: $muted; }
  button { display: inline-flex; align-items: center; gap: 5px; justify-content: center; padding: 6px 8px; border: 0; border-radius: 8px; font-size: 13px; color: $muted; background: none; }
  button:hover:not(:disabled) { background: $sidebar; color: $ink; }
  svg { width: 17px; height: 17px; fill: none; stroke: currentColor; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; }
  &__actions { display: flex; gap: 2px; }
  @media (hover: hover) {
    &:not(:hover, :focus-within) &__actions { opacity: 0; }
  }
  &__editor { width: 100%; border-radius: 18px; background: $sidebar; padding: 14px; }
  textarea { color: $ink; width: 100%; border: 0; background: none; outline: none; font: inherit; resize: vertical; min-height: 4em; max-height: 36dvh; }
  &__confirm { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-top: 6px; }
  &__confirm small { margin-right: auto; }
  &__confirm button { padding: 6px 13px; border-radius: 20px; background: $paper; color: $ink; }
  &__confirm .question-message__submit { background: $ink; color: $paper; }
  &__confirm button:hover:not(:disabled) { background: $surface; color: $ink; }
}
</style>
