<script setup lang="ts">
import { ref, watch } from 'vue'
import { listPersonalModels } from '../api/personalModels'
import { getKnowledgeVisualSettings, getNativeEmbeddingSettings } from '../api/knowledgeModel'

const props = defineProps<{ revision: number }>()
const emit = defineEmits<{ select: [target: 'enterprise' | 'embedding' | 'visual'] }>()
const entries = [
  { id: 'enterprise', title: '企业语言模型', scope: '企业问答与智能体', path: 'M4 4h16v12H10l-6 4z M8 9h8 M8 12h5',
    read: async () => ({ model: (await listPersonalModels()).shared_default.model_id }) },
  { id: 'embedding', title: '向量模型', scope: '新建知识库的检索索引', path: 'M2 7l10-5 10 5-10 5z M2 12l10 5 10-5 M2 17l10 5 10-5',
    read: async () => {
      const { active } = await getNativeEmbeddingSettings()
      return { model: active?.url ? active.model : '', note: active?.dimensions ? active.dimensions + ' 维' : '' }
    } },
  { id: 'visual', title: '视觉解析模型', scope: '扫描件与图文混排识别', path: 'M3 9V4h5 M16 4h5v5 M21 15v5h-5 M8 20H3v-5 M5 12Q12 3 19 12Q12 21 5 12z M12 11v2',
    read: async () => {
      const { profile } = await getKnowledgeVisualSettings()
      return { model: profile?.model, disabled: profile && !profile.enabled }
    } },
] as const
type Summary = { model?: string; note?: string; disabled?: boolean | null; failed?: boolean }
const data = ref<Record<string, Summary>>({})
const refresh = ref(0)
watch([() => props.revision, refresh], (_, __, cleanup) => {
  let stale = false
  cleanup(() => { stale = true })
  data.value = {}
  // 各服务独立返回，避免单个接口失败遮住其他已配置的模型。
  for (const entry of entries) {
    void entry.read().then(result => {
      if (!stale) data.value[entry.id] = result
    }).catch(() => {
      if (!stale) data.value[entry.id] = { failed: true }
    })
  }
}, { immediate: true })

function status(row?: Summary) {
  if (!row) return '读取中…'
  if (row.failed) return '读取失败'
  if (!row.model) return '未配置'
  return row.disabled ? '已停用' : '已配置'
}
</script>

<template>
  <section
    class="model-defaults"
    aria-label="系统默认模型"
  >
    <header>
      <h2>系统默认模型</h2>
      <button
        type="button"
        @click="refresh++"
      >
        刷新状态
      </button>
    </header>
    <div class="model-defaults__list">
      <div
        v-for="entry in entries"
        :key="entry.id"
        class="model-defaults__row"
      >
        <div class="model-defaults__name">
          <svg
            width="22"
            height="22"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.6"
            stroke-linejoin="round"
            stroke-linecap="round"
            aria-hidden="true"
          >
            <path :d="entry.path" />
          </svg>
          <div><strong>{{ entry.title }}</strong><small>{{ entry.scope }}</small></div>
        </div>
        <div class="model-defaults__value">
          {{ data[entry.id]?.model || '—' }}
          <small v-if="data[entry.id]?.model && data[entry.id]?.note">{{ data[entry.id].note }}</small>
        </div>
        <span :class="{ 'model-defaults__active': status(data[entry.id]) === '已配置' }">{{ status(data[entry.id]) }}</span>
        <button
          type="button"
          :data-target="entry.id"
          :aria-label="'配置' + entry.title"
          @click="emit('select', entry.id)"
        >
          {{ data[entry.id]?.model ? '管理' : '去配置' }} ›
        </button>
      </div>
    </div>
  </section>
</template>

<style scoped lang="scss">
@use '../styles/variables' as *;

.model-defaults {
  margin-top: 32px;
  font-size: 14px;
  header, &__name { display: flex; align-items: center; gap: 14px; }
  header { justify-content: space-between; margin-bottom: 12px; }
  h2 { margin: 0; font-size: 19px; }
  &__list { background: $surface; border: 1px solid $line; border-radius: $panel-radius; }
  &__row { display: grid; grid-template-columns: minmax(206px, 1fr) minmax(0, 1.3fr) 84px 80px; gap: 14px; align-items: center; padding: 22px 24px; }
  &__row + &__row { border-top: 1px solid $line; }
  &__value { overflow-wrap: anywhere; font-weight: 600; }
  svg { color: $green; flex: none; padding: 10px; border-radius: $panel-radius; background: $sidebar; box-sizing: content-box; }
  small { display: block; margin-top: 4px; color: $muted; font-weight: 400; font-size: 13px; }
  span { color: $muted; font-size: 13px; }
  span::before { content: ''; display: inline-block; width: 7px; height: 7px; margin-right: 7px; border-radius: 50%; background: $line; }
  span.model-defaults__active::before { background: $green; }
  button { font: inherit; justify-self: end; background: transparent; border: none; color: $green; cursor: pointer; padding: 6px 0; }
  button:hover { text-decoration: underline; }
  @media (max-width: 960px) {
    &__row { grid-template-columns: minmax(0, 1fr) auto; padding: 16px; }
    &__value { grid-area: 2 / 1; }
    svg { display: none; }
  }
}
</style>
