<script setup lang="ts">
import { ref } from 'vue'
import type { CloudBrowserInput } from '../../api/browser'

const props = defineProps<{ frame: string; previewError: string; disabled: boolean }>()
const emit = defineEmits<{ input: [value: CloudBrowserInput] }>()
const frameImage = ref<HTMLImageElement | null>(null)
const remoteText = ref('')
const maxRemoteTextLength = 1024
const remoteKeys = new Set(['Enter', 'Backspace', 'Delete', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'])
const keyButtons = [
  { label: 'Tab', key: 'Tab' },
  { label: '回车', key: 'Enter' },
  { label: '退格', key: 'Backspace' },
  { label: '退出键', key: 'Escape' },
]

function clickFrame(event: MouseEvent): void {
  const bounds = frameImage.value?.getBoundingClientRect()
  if (props.disabled || props.previewError || !bounds?.width || !bounds.height || event.detail === 0) return
  const x = (event.clientX - bounds.left) / bounds.width
  const y = (event.clientY - bounds.top) / bounds.height
  if (x >= 0 && x <= 1 && y >= 0 && y <= 1) emit('input', { kind: 'click', x, y })
}

function keyOnFrame(event: KeyboardEvent): void {
  if (props.disabled || props.previewError || event.isComposing || event.repeat || event.ctrlKey
    || event.metaKey || event.altKey || !remoteKeys.has(event.key)) return
  event.preventDefault()
  emit('input', { kind: 'key', key: event.key })
}

function sendText(): void {
  if (!remoteText.value || props.disabled || props.previewError) return
  const text = remoteText.value
  // 输入发送后立即清空，避免网页登录凭据留在表单或聊天草稿里。
  remoteText.value = ''
  emit('input', { kind: 'text', text })
}
</script>

<template>
  <div class="cloud-browser">
    <p
      v-if="previewError"
      class="cloud-browser__notice"
      role="status"
    >
      {{ previewError }}。正在重试画面连接。
    </p>
    <button
      v-if="frame"
      class="cloud-browser__frame"
      type="button"
      aria-label="云端浏览器的实时画面"
      :aria-disabled="disabled || !!previewError"
      @click="clickFrame"
      @keydown="keyOnFrame"
    >
      <img
        ref="frameImage"
        :src="frame"
        draggable="false"
        alt=""
      />
    </button>
    <div
      v-else
      class="cloud-browser__placeholder"
    >
      正在等待浏览器画面…
    </div>
    <div
      v-if="frame"
      class="cloud-browser__keyboard"
    >
      <form
        class="cloud-browser__type"
        @submit.prevent="sendText"
      >
        <input
          v-model="remoteText"
          type="password"
          aria-label="向网页输入文字"
          placeholder="向当前输入位置填字（内容遮挡）"
          autocomplete="off"
          :maxlength="maxRemoteTextLength"
          :disabled="disabled || !!previewError"
        />
        <button
          type="submit"
          :disabled="disabled || !!previewError || !remoteText"
        >
          输入
        </button>
      </form>
      <div
        class="cloud-browser__keys"
        aria-label="发送网页按键"
      >
        <button
          v-for="item in keyButtons"
          :key="item.key"
          type="button"
          :disabled="disabled || !!previewError"
          @click="emit('input', { kind: 'key', key: item.key })"
        >
          {{ item.label }}
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;

.cloud-browser {
  display: grid;
  width: 100%;
  min-width: 0;
  gap: 8px;

  &__notice {
    margin: 0;
    padding: 8px 12px;
    color: $green;
    background: $selection;
    border-radius: $control-radius;
    overflow-wrap: anywhere;
  }

  &__frame, &__placeholder {
    display: grid;
    place-items: center;
    padding: 0;
    overflow: hidden;
    border: 1px solid $line;
    border-radius: $control-radius;
    background: $paper;
  }

  &__frame img { display: block; width: auto; height: auto; max-width: 100%; max-height: 47dvh; cursor: crosshair; }
  &__placeholder { min-height: 140px; color: $muted; }
  &__keyboard, &__type, &__keys { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
  &__keyboard { justify-content: space-between; }
  &__type { flex: 1; flex-wrap: nowrap; min-width: min(100%, 260px); }
  &__type input { flex: 1; min-width: 0; }

  :is(&__type input, &__type button, &__keys button) {
    min-height: 36px;
    border: 1px solid $line;
    border-radius: $control-radius;
    padding: 7px 11px;
    color: $ink;
    background: $surface;
    font: inherit;
  }

  :is(&__type button, &__keys button) { color: $green; }
  :is(&__type button, &__keys button):hover:enabled { background: $sidebar; }
  :is(button, input):disabled { opacity: .55; }
  :is(button, input):focus-visible { outline: 2px solid $green; outline-offset: 2px; }
}
</style>
