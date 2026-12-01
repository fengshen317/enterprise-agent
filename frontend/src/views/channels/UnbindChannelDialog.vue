<script setup lang="ts">
import { onMounted, ref } from 'vue'
defineProps<{ channel: string; busy: boolean; error: string }>()
const emit = defineEmits<{ confirm: []; close: [] }>()
const dialog = ref<HTMLDialogElement>()
onMounted(() => dialog.value?.showModal())
</script>

<template>
  <dialog
    ref="dialog"
    class="unbind-channel"
    aria-labelledby="unbind-title"
    @cancel="busy && $event.preventDefault()"
    @close="emit('close')"
  >
    <form @submit.prevent="emit('confirm')">
      <h2 id="unbind-title">
        解除{{ channel }}绑定？
      </h2>
      <p>解除后，此账号将停止通过该通道收发消息。</p>
      <p
        v-if="error"
        role="alert"
      >
        {{ error }}
      </p>
      <footer>
        <button
          type="button"
          autofocus
          :disabled="busy"
          @click="dialog?.close()"
        >
          取消
        </button>
        <button
          type="submit"
          :disabled="busy"
        >
          {{ busy ? '正在解除…' : '确认解除' }}
        </button>
      </footer>
    </form>
  </dialog>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.unbind-channel {
  width: min(420px, calc(100% - 32px)); padding: 24px; margin: auto; border: 1px solid $line; border-radius: 15px; background: $surface; color: $ink;
  &::backdrop { background: rgb(32 59 51 / 40%); }
  h2 { margin: 0; font-size: 19px; }
  p { font-size: 14px; color: $muted; line-height: 1.6; margin: 12px 0; }
  [role='alert'] { color: $log-error; }
  footer { display: flex; justify-content: flex-end; gap: 8px; margin-top: 20px; }
  button { border-radius: $control-radius; border: 1px solid $line; padding: 8px 12px; background: $surface; color: $ink; }
  button[type='submit'] { border-color: $log-error; color: $log-error; }
}
</style>
