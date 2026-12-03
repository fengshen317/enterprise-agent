<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, useId } from 'vue'
defineProps<{ title: string; wide?: boolean }>()
const emit = defineEmits<{ close: [] }>()
const dialog = ref<HTMLDialogElement | null>(null)
const titleId = useId()
let trigger: HTMLElement | null = null
onMounted(() => {
  trigger = document.activeElement instanceof HTMLElement ? document.activeElement : null
  if (dialog.value?.showModal) dialog.value.showModal()
  else dialog.value?.setAttribute('open', '')
})
onBeforeUnmount(() => {
  if (dialog.value?.open && dialog.value.close) dialog.value.close()
  if (trigger?.isConnected) trigger.focus({ preventScroll: true })
})
</script>

<template>
  <dialog
    ref="dialog"
    class="chat-dialog"
    :class="{ 'chat-dialog--wide': wide }"
    :aria-labelledby="titleId"
    @cancel.prevent="emit('close')"
    @click.self="emit('close')"
  >
    <section class="chat-dialog__body">
      <header>
        <h2 :id="titleId">
          {{ title }}
        </h2><button
          type="button"
          aria-label="关闭弹窗"
          @click="emit('close')"
        >
          ×
        </button>
      </header>
      <slot />
    </section>
  </dialog>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.chat-dialog {
  position: fixed; inset: 0; margin: auto; padding: 0; border: 1px solid $line; border-radius: 14px;
  width: min(448px, calc(100vw - 28px)); max-height: 80dvh; color: $ink; background: $surface;
  box-shadow: 0 20px 64px rgba($ink, .16);
  &--wide { width: min(880px, calc(100vw - 28px)); max-height: 91dvh; }
  &::backdrop { background: rgba(20, 36, 28, .33); }
  &__body { padding: 22px; }
  header { display: flex; align-items: center; justify-content: space-between; margin-bottom: 15px; }
  h2 { font-size: 20px; margin: 0; }
  header button { border: 0; background: transparent; font-size: 22px; color: $muted; width: 34px; height: 34px; }
}
</style>
