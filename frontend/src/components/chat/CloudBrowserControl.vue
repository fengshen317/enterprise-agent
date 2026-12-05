<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import type { CloudBrowserInput } from '../../api/browser'

const props = defineProps<{
  frame: string; previewError: string; disabled: boolean; sendInput: (value: CloudBrowserInput) => Promise<boolean>
}>()
const emit = defineEmits<{ inputActive: [active: boolean] }>()
const frameImage = ref<HTMLImageElement | null>(null)
const frameButton = ref<HTMLButtonElement | null>(null)
const keyboard = ref<HTMLTextAreaElement | null>(null)
const inputError = ref('')
const inputStatus = ref('')
const maxRemoteTextLength = 1024
const maxQueuedInputs = 64
const textBatchDelayMs = 20
const remoteKeys = new Set([
  'Tab', 'Enter', 'Backspace', 'Delete', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End',
])
const virtualKeys: Readonly<Record<string, string | undefined>> = {
  deleteContentBackward: 'Backspace',
  deleteContentForward: 'Delete',
  insertLineBreak: 'Enter',
}
const queue: CloudBrowserInput[] = []
let draining = false
let disposed = false
let textTimer: number | undefined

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
  if (props.disabled || props.previewError || event.isComposing || event.altKey) return
  if (event.ctrlKey || event.metaKey) {
    if (event.key.toLowerCase() === 'a' && !event.shiftKey) {
      event.preventDefault()
      enqueue({ kind: 'key', key: 'ControlOrMeta+A' })
    }
    return
  }
  if (event.key === 'Escape') {
    event.preventDefault()
    frameButton.value?.focus({ preventScroll: true })
    return
  }
  if (!remoteKeys.has(event.key)) return
  event.preventDefault()
  const key = event.key === 'Tab' && event.shiftKey ? 'Shift+Tab' : event.key
  enqueue({ kind: 'key', key })
}

function beforeKeyboardInput(event: InputEvent): void {
  // 手机键盘可能只产生 beforeinput。实体键盘已在 keydown 阻止默认行为，不会重复转发。
  if (!event.cancelable || event.isComposing || keyboard.value?.value) return
  const key = virtualKeys[event.inputType]
  if (key) {
    event.preventDefault()
    enqueue({ kind: 'key', key })
  }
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

function enqueue(input: CloudBrowserInput): void {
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
  if (textTimer === undefined) emit('inputActive', true)
  inputStatus.value = '正在发送到云端网页…'
  if (input.kind === 'text') {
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
    if (!disposed) emit('inputActive', false)
    inputStatus.value = disposed || inputError.value ? '' : '操作已送达，正在刷新画面…'
  }
}

watch(() => props.frame, () => {
  if (!draining && textTimer === undefined) inputStatus.value = ''
})

onBeforeUnmount(() => {
  disposed = true
  if (draining || textTimer !== undefined) emit('inputActive', false)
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
        @beforeinput="beforeKeyboardInput"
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
    font-size: 16px;
  }

  &__frame img { display: block; width: auto; height: auto; max-width: 100%; max-height: 47dvh; cursor: crosshair; }
  &__placeholder { min-height: 140px; color: $muted; }
  button:focus-visible { outline: 2px solid $green; outline-offset: 2px; }
}
</style>
