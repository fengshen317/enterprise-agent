<script setup lang="ts">
import { ref } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { useAuthStore } from '../stores/auth'

const auth = useAuthStore()
const router = useRouter()
const busy = ref(false)
const error = ref('')
async function signOut(): Promise<void> {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await auth.signOut()
    await router.replace({ name: 'login' })
  } catch (value) {
    error.value = value instanceof Error ? value.message : '退出失败，请重试'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section class="account-page">
    <h1>我的账号</h1>
    <p>管理登录和账号安全。</p>
    <div class="account-page__row">
      <div><h2>账号安全</h2><p>{{ auth.session?.user.display_name }} · {{ auth.session?.user.username }}</p></div>
      <RouterLink to="/account/password">修改密码</RouterLink>
    </div>
    <div class="account-page__row">
      <div><h2>登录会话</h2><p>退出当前标签页的账号</p></div>
      <button
        type="button"
        :disabled="busy"
        @click="signOut"
      >
        {{ busy ? '正在退出…' : '退出登录' }}
      </button>
    </div>
    <p
      v-if="error"
      role="alert"
    >
      {{ error }}
    </p>
  </section>
</template>

<style scoped lang="scss">
@use '../styles/variables' as *;
.account-page {
  @include page-frame;
  h1 { @include page-title; }
  p { color: $muted; margin-top: 5px; }
  > p:first-of-type { margin-bottom: 2rem; }
  h2 { font-size: 16px; }
  &__row { display: flex; align-items: center; justify-content: space-between; gap: 16px; border-block-end: 1px solid $line; padding-block: 18px; }
  a, button { @include secondary-action; }
}
</style>
