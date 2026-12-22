<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, useId } from 'vue'

defineProps<{ title: string; busy?: boolean; compact?: boolean; wide?: boolean }>()
const emit = defineEmits<{ close: [] }>()
const headingId = useId()
const dialog = ref<HTMLDialogElement>()

onMounted(() => dialog.value?.showModal?.())
onBeforeUnmount(() => dialog.value?.close?.())
</script>

<template>
  <dialog
    ref="dialog"
    class="control-dialog"
    :class="{ 'control-dialog--compact': compact, 'control-dialog--wide': wide }"
    :aria-labelledby="headingId"
    @cancel.prevent="!busy && emit('close')"
  >
    <header class="control-dialog__header">
      <h2 :id="headingId">
        {{ title }}
      </h2>
      <slot name="actions" />
      <button
        type="button"
        class="control-dialog__close"
        aria-label="关闭"
        :disabled="busy"
        @click="emit('close')"
      >
        ×
      </button>
    </header>
    <div class="control-dialog__body">
      <slot />
    </div>
  </dialog>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
@use '../../styles/knowledge';

.control-dialog {
  width: min(calc(100% - 28px), 850px);
  max-height: calc(100dvh - 32px);
  border: 1px solid $line;
  border-radius: $panel-radius;
  padding: 0;
  background: $surface;
  color: $ink;
  overscroll-behavior: contain;

  &--compact { width: min(calc(100% - 28px), 460px); }
  &--wide { width: min(calc(100% - 28px), 1260px); }
  &--reader {
    width: calc(100% - 16px);
    max-width: none;
    height: calc(100dvh - 16px);
    max-height: none;
    &[open] { display: flex; flex-direction: column; }
    .control-dialog__header { padding: 6px 16px; }
    h2 { flex: 1; font-size: 16px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .control-dialog__close { flex: none; }
    .control-dialog__body { display: flex; flex-direction: column; flex: 1; min-height: 0; padding: 8px 14px 12px; overflow: auto; }
  }

  &::backdrop { background: rgb(21 37 29 / 55%); }
  &__header { position: sticky; top: 0; z-index: 1; display: flex; align-items: center; justify-content: space-between; gap: 16px; padding: 14px clamp(15px, 3vw, 26px); border-bottom: 1px solid $line; background: $surface; }
  &__header h2 { flex: 1; margin: 0; font-size: 18px; }
  &__close { @include knowledge.row-action; justify-content: center; width: 42px; font-size: 22px; }
  &__body { padding: clamp(15px, 3vw, 26px); }
}
</style>
