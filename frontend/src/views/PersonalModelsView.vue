<script setup lang="ts">
import { ref } from 'vue'
import { useAuthStore } from '../stores/auth'
import SystemModelSettings from '../components/SystemModelSettings.vue'
import ModelProfilesPanel from './ModelProfilesPanel.vue'
const auth = useAuthStore()
const revision = ref(0)
const profiles = ref<InstanceType<typeof ModelProfilesPanel>>()
</script>

<template>
  <section class="personal-models">
    <header class="personal-models__heading">
      <div><h1>模型配置</h1><p>管理个人模型，选择问答使用的默认模型。</p></div>
      <button
        type="button"
        @click="profiles?.open()"
      >
        ＋ 添加模型
      </button>
    </header>
    <ModelProfilesPanel
      ref="profiles"
      external-add
      id-prefix="personal-"
      personal
      :disabled="false"
      :revision="revision"
    />
    <SystemModelSettings
      v-if="auth.session?.system_admin"
      @updated="revision++"
    />
  </section>
</template>

<style scoped lang="scss">
@use '../styles/variables' as *;
.personal-models {
  @include page-frame;
  max-width: 970px;
  &__heading { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; margin-bottom: 24px; button { border: none; background: $green; color: $on-green; padding: 10px 16px; border-radius: $control-radius; } }
  h1 { @include page-title; margin: 0 0 8px; color: $ink; }
  p { margin: 0; color: $muted; font-size: 14px; }
  @media(max-width: 520px) { padding: 22px 16px; }
}
</style>
