<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  getKnowledgeEmbeddingOptions,
  getKnowledgeVectorRebuild,
  startKnowledgeVectorRebuild,
  type KnowledgeBase,
  type KnowledgeEmbeddingOption,
  type KnowledgeVectorRebuild,
} from '../../api/knowledge'

const props = defineProps<{ kb: KnowledgeBase }>()
const emit = defineEmits<{ updated: [] }>()
const profiles = ref<KnowledgeEmbeddingOption[]>([])
const selected = ref('')
const job = ref<KnowledgeVectorRebuild | null>(null)
const busy = ref(false)
const error = ref('')
let timer: ReturnType<typeof setInterval> | undefined

const active = computed(() => ['queued', 'building', 'validating'].includes(job.value?.status ?? ''))
const selectedProfile = computed(() => profiles.value.find(item => `${item.model}\n${item.revision}` === selected.value))
const canStart = computed(() => !busy.value && !active.value && !!selectedProfile.value
  && (selectedProfile.value.model !== props.kb.embedding_model || selectedProfile.value.revision !== (props.kb.embedding_revision ?? '')))
const progress = computed(() => job.value?.total_items
  ? Math.round(job.value.completed_items * 100 / job.value.total_items)
  : job.value?.status === 'completed' ? 100 : 0)

const statusText: Record<KnowledgeVectorRebuild['status'], string> = {
  queued: '等待处理', building: '构建候选向量', validating: '核验并切换', completed: '已完成', failed: '失败',
}
const itemStatusText: Record<string, string> = {
  queued: '等待重建', building: '正在生成候选向量', completed: '候选索引已校验', failed: '重建失败',
}

async function refresh(): Promise<void> {
  try {
    job.value = await getKnowledgeVectorRebuild(props.kb.id)
    if (!active.value && timer) { clearInterval(timer); timer = undefined }
    else if (active.value && !timer) timer = setInterval(() => { void refresh() }, 3000)
  } catch (value) {
    error.value = value instanceof Error ? value.message : '无法读取重建进度'
  }
}

async function load(): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    const [options] = await Promise.all([getKnowledgeEmbeddingOptions(), refresh()])
    profiles.value = options.profiles
    const current = options.profiles.find(item => item.model === props.kb.embedding_model
      && item.revision === (props.kb.embedding_revision ?? ''))
    const fallback = options.profiles.find(item => item.is_default) ?? options.profiles[0]
    const initial = current ?? fallback
    selected.value = initial ? `${initial.model}\n${initial.revision}` : ''
  } catch (value) {
    error.value = value instanceof Error ? value.message : '无法读取向量模型档案'
  } finally {
    busy.value = false
  }
}

async function submit(): Promise<void> {
  if (!selectedProfile.value || !canStart.value) return
  busy.value = true
  error.value = ''
  try {
    job.value = await startKnowledgeVectorRebuild(props.kb.id, selectedProfile.value.model, selectedProfile.value.revision)
    emit('updated')
    if (active.value && !timer) timer = setInterval(() => { void refresh() }, 3000)
  } catch (value) {
    error.value = value instanceof Error ? value.message : '无法启动向量重建'
  } finally {
    busy.value = false
  }
}

onMounted(() => { void load() })
onBeforeUnmount(() => { if (timer) clearInterval(timer) })
</script>

<template>
  <section
    class="vector-rebuild"
    aria-labelledby="vector-rebuild-title"
  >
    <div class="vector-rebuild__heading">
      <div>
        <p class="vector-rebuild__eyebrow">
          向量模型
        </p>
        <h2 id="vector-rebuild-title">
          切换知识库的嵌入模型
        </h2>
        <p>切换会使用现有分块重新生成向量。校验完成前，问答继续使用当前模型和索引。</p>
      </div>
      <span class="vector-rebuild__current">当前：{{ kb.embedding_model || '未配置' }}<small>{{ kb.embedding_revision || '无修订号' }}</small></span>
    </div>

    <div class="vector-rebuild__form">
      <label for="vector-profile">目标模型档案</label>
      <select
        id="vector-profile"
        v-model="selected"
        :disabled="busy || active"
      >
        <option
          v-for="item in profiles"
          :key="item.model + item.revision"
          :value="`${item.model}\n${item.revision}`"
        >
          {{ item.model }} · {{ item.revision || '无修订号' }} · {{ item.dimensions }} 维{{ item.is_default ? ' · 系统默认' : '' }}
        </option>
      </select>
      <button
        type="button"
        :disabled="!canStart"
        @click="submit"
      >
        {{ busy ? '处理中…' : '开始重建并校验' }}
      </button>
    </div>

    <p
      v-if="error"
      class="vector-rebuild__error"
      role="alert"
    >
      {{ error }}
    </p>
    <div
      v-if="job"
      class="vector-rebuild__job"
      aria-live="polite"
    >
      <div class="vector-rebuild__job-head">
        <strong>{{ statusText[job.status] }}</strong>
        <span>{{ job.source_model }} → {{ job.target_model }}</span>
      </div>
      <progress
        :value="progress"
        max="100"
        :aria-label="`向量重建进度 ${progress}%`"
      >
        {{ progress }}%
      </progress>
      <p>文件 {{ job.completed_items }}/{{ job.total_items }} 已完成<span v-if="job.failed_items">，{{ job.failed_items }} 个失败</span></p>
      <details
        v-if="job.items.length"
        class="vector-rebuild__items"
      >
        <summary>查看文件进度（{{ job.items.length }}）</summary>
        <ul>
          <li
            v-for="item in job.items"
            :key="item.document_id"
          >
            <span>{{ item.document_name }}</span>
            <strong :class="{ 'vector-rebuild__item-failed': item.status === 'failed' }">{{ itemStatusText[item.status] || item.status }}</strong>
            <small v-if="item.error_code">{{ item.error_code }}</small>
          </li>
        </ul>
      </details>
      <p
        v-if="job.status === 'failed'"
        class="vector-rebuild__error"
      >
        未切换模型，原索引继续可用。错误码：{{ job.error_code || '未知' }}
      </p>
      <p v-if="job.status === 'completed'">
        新模型与候选索引已一起生效。
      </p>
    </div>
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.vector-rebuild {
  display: grid; gap: 18px; padding: 22px; border: 1px solid $line; border-radius: 18px; background: #fff;
  &__heading { display: flex; justify-content: space-between; gap: 20px; align-items: start; }
  &__heading h2 { margin: 0; color: $ink; font-size: 19px; }
  &__heading p:not(.vector-rebuild__eyebrow) { margin: 7px 0 0; color: $muted; font-size: 13px; line-height: 1.6; }
  &__eyebrow { margin: 0 0 6px; color: $green; font-size: 12px; font-weight: 700; }
  &__current { display: grid; min-width: 170px; gap: 4px; padding: 10px 12px; border-radius: 12px; background: $selection; color: $green; font-size: 12px; }
  &__current small { color: $muted; }
  &__form { display: flex; flex-wrap: wrap; align-items: end; gap: 10px; }
  &__form label { display: grid; flex: 1 1 260px; gap: 6px; color: $ink; font-size: 12px; font-weight: 650; }
  &__form select { width: 100%; min-height: 42px; padding: 0 12px; border: 1px solid $line; border-radius: 10px; background: #fff; color: $ink; }
  &__form button { min-height: 42px; padding: 0 16px; border: 0; border-radius: 10px; background: $green; color: #fff; font-weight: 650; cursor: pointer; }
  &__form button:disabled { opacity: .48; cursor: not-allowed; }
  &__job { display: grid; gap: 9px; padding: 14px; border-radius: 12px; background: #f7f8f5; color: $muted; font-size: 13px; }
  &__job-head { display: flex; justify-content: space-between; gap: 12px; color: $ink; }
  &__job p { margin: 0; }
  &__job progress { width: 100%; height: 8px; accent-color: $green; }
  &__items summary { cursor: pointer; color: $green; font-weight: 650; }
  &__items ul { display: grid; gap: 7px; max-height: 220px; overflow: auto; margin: 10px 0 0; padding: 0; list-style: none; }
  &__items li { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 2px 12px; padding: 8px 10px; border-radius: 8px; background: #fff; }
  &__items li span { overflow-wrap: anywhere; color: $ink; }
  &__items li strong, &__items li small { color: $muted; font-size: 11px; }
  &__items li small { grid-column: 1 / -1; }
  &__items li .vector-rebuild__item-failed { color: #a43b2b; }
  &__error { margin: 0; color: #a43b2b; font-size: 13px; }
  @media (max-width: 640px) { &__heading { flex-direction: column; } &__current { width: 100%; } }
}
</style>
