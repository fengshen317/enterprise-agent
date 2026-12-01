<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { listConfigs, updateConfigs } from '../api/config'
import { useAuthStore } from '../stores/auth'

const emit = defineEmits<{ close: []; saved: [] }>()
const auth = useAuthStore()
const dialog = ref<HTMLDialogElement>()
const password = ref('')
const confirmation = ref('')
const state = ref('正在读取当前状态…')
const busy = ref(false)
const error = ref('')
const key = 'member_initial_password'
const minLength = 8
const maxLength = 128

onMounted(async () => {
  dialog.value?.showModal()
  if (!auth.session?.system_admin) return
  try {
    const setting = (await listConfigs()).find(item => item.key === key)
    state.value = setting?.value_masked ? '当前状态 · 已配置' : '当前状态 · 使用部署默认值'
  } catch (value) { state.value = value instanceof Error ? value.message : '当前状态读取失败' }
})

async function save(): Promise<void> {
  if (busy.value || !auth.session?.system_admin) return
  const length = Array.from(password.value).length
  if (!password.value.trim() || length < minLength || length > maxLength) {
    error.value = '默认密码需为 8 至 128 个字符，且不能全为空白。'
    return
  }
  if (password.value !== confirmation.value) {
    error.value = '两次输入的密码不一致。'
    return
  }
  error.value = ''
  busy.value = true
  try {
    await updateConfigs([{ key, value: password.value }])
    password.value = confirmation.value = ''
    emit('saved')
    dialog.value?.close()
  } catch (value) { error.value = value instanceof Error ? value.message : '保存失败，请重试。' }
  finally { busy.value = false }
}
</script>

<template>
  <dialog
    ref="dialog"
    class="member-password"
    aria-labelledby="member-password-title"
    @close="emit('close')"
    @cancel="busy && $event.preventDefault()"
  >
    <form @submit.prevent="save">
      <h2 id="member-password-title">
        设置默认密码
      </h2>
      <p>此设置适用于所有工作空间。新建用户和被重置密码的成员，下次登录时须修改初始密码。</p>
      <small>{{ state }}</small>
      <label>默认密码<input
        v-model="password"
        type="password"
        autocomplete="new-password"
        placeholder="8–128 个字符"
        required
        autofocus
        @input="error = ''"
      /></label>
      <label>确认默认密码<input
        v-model="confirmation"
        type="password"
        autocomplete="new-password"
        required
        @input="error = ''"
      /></label>
      <p
        v-if="error"
        class="member-password__error"
        role="alert"
      >
        {{ error }}
      </p>
      <footer>
        <button
          type="button"
          :disabled="busy"
          @click="dialog?.close()"
        >
          取消
        </button>
        <button
          class="member-password__save"
          type="submit"
          :disabled="busy"
        >
          {{ busy ? '正在保存…' : '保存默认密码' }}
        </button>
      </footer>
    </form>
  </dialog>
</template>

<style scoped lang="scss">
@use '../styles/variables' as *;
.member-password {
  width: min(450px, calc(100% - 32px)); margin: auto; padding: clamp(18px, 4vw, 28px); border: 1px solid $line; border-radius: 16px; background: $surface; color: $ink;
  &::backdrop { background: rgb(32 59 51 / 40%); }
  form { display: grid; gap: 13px; }
  h2 { margin: 0; font-size: 20px; }
  p, small { margin: 0; color: $muted; font-size: 13px; line-height: 1.6; }
  label { display: grid; gap: 5px; font-size: 14px; font-weight: 600; }
  input, button { padding: 9px 12px; border: 1px solid $line; border-radius: $control-radius; font: inherit; background: $surface; color: $ink; }
  footer { display: flex; justify-content: flex-end; gap: 8px; margin-top: 5px; }
  &__save { background: $green !important; color: $on-green !important; }
  &__error { color: $log-error !important; }
}
</style>
