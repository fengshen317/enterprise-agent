<script setup lang="ts">
import { onMounted, ref, useId } from 'vue'
import { useRouter } from 'vue-router'
import CapabilityCenterView from './CapabilityCenterView.vue'

const props = defineProps<{ section: 'agents' | 'skills'; title: string }>()
const router = useRouter()
const dialog = ref<HTMLDialogElement>()
const titleId = useId()

function close(): void {
  void router.push({ path: '/capabilities', query: { tab: props.section } })
}

onMounted(() => {
  if (dialog.value?.showModal) dialog.value.showModal()
  else dialog.value?.setAttribute('open', '')
})
</script>

<template>
  <div
    inert
    aria-hidden="true"
  >
    <CapabilityCenterView :editor-section="section" />
  </div>
  <dialog
    ref="dialog"
    class="capability-editor"
    :aria-labelledby="titleId"
    @cancel.prevent="close"
  >
    <div class="capability-editor__bar">
      <h1 :id="titleId">
        {{ title }}
      </h1>
      <button
        type="button"
        class="capability-editor__close"
        aria-label="关闭编辑器"
        @click="close"
      >
        ×
      </button>
    </div>
    <slot />
  </dialog>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.capability-editor {
  padding: 0; margin: auto; border: 1px solid $line; border-radius: 17px;
  width: min(720px, calc(100% - 28px)); max-height: 88dvh;
  background: $surface; color: $ink; box-shadow: 0 20px 65px #173e3426;
  &::backdrop { background: #172e2566; }
  &__bar {
    position: sticky; z-index: 1; top: 0; display: flex; align-items: center; justify-content: space-between;
    gap: 12px; padding: 17px 22px; background: $surface; border-bottom: 1px solid $line;
    h1 { font-size: 20px; margin: 0; }
  }
  &__close { width: 34px; height: 34px; border: none; border-radius: 50%; background: $paper; color: $muted; font-size: 22px; }
}
</style>
