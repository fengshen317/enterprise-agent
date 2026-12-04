<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import type { CloudBrowserInput } from '../../api/browser'

const props = defineProps<{
  frame: string; previewError: string; disabled: boolean; sendInput: (value: CloudBrowserInput) => Promise<boolean>
}>()
const frameImage = ref<HTMLImageElement | null>(null)
const frameButton = ref<HTMLButtonElement | null>(null)
const keyboard = ref<HTMLTextAreaElement | null>(null)
const remoteText = ref('')
const inputError = ref('')
const inputStatus = ref('')
const maxRemoteTextLength = 1024
const maxQueuedInputs = 64
const textBatchDelayMs = 60
const remoteKeys = new Set(['Tab', 'Enter', 'Backspace', 'Delete', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'])
const queue: CloudBrowserInput[] = []
let draining = false
let disposed = false
let textTimer: number | undefined
const keyButtons = [
  { label: 'Tab', key: 'Tab' },
  { label: '回车', key: 'Enter' },
  { label: '退格', key: 'Backspace' },
  { label: '退出键', key: 'Escape' },
]

function clickFrame(event: MouseEvent): void {
  const bounds = frameImage.value?.getBoundingClientRect()
  if (props.disabled || props.previewError || !bounds?.width || !bounds.height) return
  if (event.detail === 0) {
    keyboard.value?.focus({ preventScroll: true })
    return
  }
  const x = (event.clientX - bounds.left) / bounds.width
  const y = (event.clientY - bounds.top) / bounds.height
  if (x < 0 || x > 1 || y < 0 || y > 1) return
  keyboard.value?.focus({ preventScroll: true })
  enqueue({ kind: 'click', x, y })
}

function keyOnFrame(event: KeyboardEvent): void {
  if (props.disabled || props.previewError || event.isComposing || event.ctrlKey || event.metaKey || event.altKey) return
  if (event.key === 'Escape') {
    event.preventDefault()
    frameButton.value?.focus({ preventScroll: true })
    return
  }
  if (!remoteKeys.has(event.key) || (event.key === 'Tab' && event.shiftKey)) return
  event.preventDefault()
  enqueue({ kind: 'key', key: event.key })
}

function captureText(): void {
  const field = keyboard.value
  if (!field?.value) return
  const text = field.value
  field.value = ''
  enqueue({ kind: 'text', text })
}

function onKeyboardInput(event: Event): void {
  if (!(event instanceof InputEvent && event.isComposing)) captureText()
}

function onKeyboardCompositionEnd(): void {
  // 部分浏览器在结束组合后才派发最终 input，延后一拍读取可避免重复发送。
  window.setTimeout(captureText, 0)
}

function sendText(): void {
  if (!remoteText.value || props.disabled || props.previewError) return
  const text = remoteText.value
  // 输入发送后立即清空，避免网页登录凭据留在表单或聊天草稿里。
  remoteText.value = ''
  enqueue({ kind: 'text', text }, true)
}

function enqueue(input: CloudBrowserInput, immediate = false): void {
  if (disposed || props.disabled || props.previewError) return
  const last = queue.at(-1)
  if (input.kind === 'text' && last?.kind === 'text' && last.text.length + input.text.length <= maxRemoteTextLength) {
    last.text += input.text
  } else if (queue.length < maxQueuedInputs) {
    queue.push(input)
  } else {
    inputError.value = '远程输入太快，请等画面更新后重试。'
    return
  }
  if (draining) return
  inputStatus.value = '正在发送到云端网页…'
  if (input.kind === 'text' && !immediate) {
    textTimer ??= window.setTimeout(() => void drain(), textBatchDelayMs)
  } else {
    void drain()
  }
}

async function drain(): Promise<void> {
  if (textTimer !== undefined) window.clearTimeout(textTimer)
  textTimer = undefined
  draining = true
  inputError.value = ''
  try {
    for (let input = queue.shift(); input && !disposed; input = queue.shift()) {
      if (props.disabled || !await props.sendInput(input)) {
        if (!disposed) inputError.value = '远程输入未确认，请查看画面后重试。'
        break
      }
    }
  } catch {
    inputError.value = '远程输入未送达，请重新点击画面后重试。'
  } finally {
    queue.length = 0
    draining = false
    inputStatus.value = disposed || inputError.value ? '' : '操作已送达，正在刷新画面…'
  }
}

watch(() => props.frame, () => {
  if (!draining && textTimer === undefined) inputStatus.value = ''
})

onBeforeUnmount(() => {
  disposed = true
  if (textTimer !== undefined) window.clearTimeout(textTimer)
  queue.length = 0
})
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
    <div
      v-if="frame"
      class="cloud-browser__viewport"
    >
      <button
        ref="frameButton"
        class="cloud-browser__frame"
        type="button"
        aria-label="云端浏览器的实时画面"
        :aria-disabled="disabled || !!previewError"
        @click="clickFrame"
      >
        <img
          ref="frameImage"
          :src="frame"
          draggable="false"
          alt=""
        />
      </button>
      <textarea
        ref="keyboard"
        class="cloud-browser__capture"
        aria-label="向云端网页直接输入"
        aria-description="按 Esc 退出远程键盘"
        tabindex="-1"
        autocomplete="off"
        autocapitalize="off"
        :spellcheck="false"
        :maxlength="maxRemoteTextLength"
        @keydown="keyOnFrame"
        @input="onKeyboardInput"
        @compositionend="onKeyboardCompositionEnd"
      />
    </div>
    <div
      v-else
      class="cloud-browser__placeholder"
    >
      正在等待浏览器画面…
    </div>
    <p
      v-if="inputError"
      class="cloud-browser__notice"
      role="status"
    >
      {{ inputError }}
    </p>
    <p
      v-else-if="inputStatus"
      class="cloud-browser__notice"
      role="status"
    >
      {{ inputStatus }}
    </p>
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
          @click="enqueue({ kind: 'key', key: item.key })"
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

  &__viewport { position: relative; display: grid; min-width: 0; }
  &__viewport:focus-within &__frame { outline: 2px solid $green; outline-offset: -2px; }
  &__capture {
    position: absolute;
    top: 50%;
    left: 50%;
    width: 1px;
    height: 1px;
    opacity: 0;
    pointer-events: none;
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
