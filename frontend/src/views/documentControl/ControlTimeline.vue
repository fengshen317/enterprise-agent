<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { getDocumentTimeline, type TimelineEntry } from '../../api/documentControl'
import { timeLabel } from '../knowledge/knowledgeUi'

const props = defineProps<{ kbId: string; documentId: string }>()
const labels: Record<string, string> = {
  submitted: '提交送审', approved: '通过', returned: '退回', released: '发布', replaced: '替版发布',
  acknowledged: '已签收', reassigned: '改派', resent: '补发', waived: '免签', reminded: '催办',
}
const filter = ref('all')
const entries = ref<TimelineEntry[]>([])
const state = ref<'loading' | 'ready' | 'error'>('loading')
const retry = ref(0)
watch([() => props.kbId, () => props.documentId, retry], async ([kb, id], _, cleanup) => {
  let active = true
  cleanup(() => { active = false })
  entries.value = []
  filter.value = 'all'
  state.value = 'loading'
  try {
    const rows = await getDocumentTimeline(kb, id)
    if (!active) return
    entries.value = rows
    state.value = 'ready'
  } catch {
    if (active) state.value = 'error'
  }
}, { immediate: true })
const latest = computed(() => entries.value[0]?.approval_round)
const visible = computed(() => entries.value.filter(row => filter.value === 'all'
  || (filter.value === 'current' ? row.approval_round === latest.value : ['approved', 'returned'].includes(row.event_type))))
</script>

<template>
  <section
    class="timeline"
    aria-label="操作日志"
  >
    <header>
      <h3>操作日志 <small>{{ visible.length }}</small></h3>
      <select
        v-model="filter"
        aria-label="筛选操作日志"
      >
        <option value="all">
          全部记录
        </option>
        <option
          v-if="latest"
          value="current"
        >
          本轮记录
        </option>
        <option value="decisions">
          审批意见
        </option>
      </select>
    </header>
    <p
      v-if="state === 'loading'"
      role="status"
    >
      正在读取操作日志…
    </p>
    <p
      v-else-if="state === 'error'"
      role="alert"
    >
      暂时无法读取操作日志
      <button
        type="button"
        @click="retry++"
      >
        重试
      </button>
    </p>
    <p v-else-if="!visible.length">
      暂无符合条件的记录
    </p>
    <div
      v-else
      :key="filter"
      class="timeline__list"
      tabindex="0"
    >
      <template
        v-for="(row, index) in visible"
        :key="row.id"
      >
        <div
          v-if="!index || visible[index - 1]?.approval_round !== row.approval_round"
          class="timeline__round"
        >
          {{ row.approval_round ? '第 ' + row.approval_round + ' 轮' : '历史记录' }}
        </div>
        <article>
          <b aria-hidden="true">{{ row.actor_name.slice(0, 1) }}</b>
          <div>
            <header>
              <strong>{{ row.actor_name }}</strong>
              <span :data-action="row.event_type">{{ row.event_type === 'submitted' && (row.approval_round ?? 0) > 1 ? '重新送审' : labels[row.event_type] ?? row.event_type }}</span>
              <small>{{ row.node_name }}</small>
              <time :datetime="row.occurred_at">{{ timeLabel(row.occurred_at) }}</time>
            </header>
            <p v-if="row.comment">
              {{ row.comment }}
            </p>
          </div>
        </article>
      </template>
    </div>
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.timeline {
  min-width: 0;
  header { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  h3 { margin: 0; font-size: 16px; }
  select, time { margin-left: auto; width: auto; }
  time, small, &__round { color: $muted; font-size: 12px; font-weight: 400; }
  &__list { max-height: clamp(220px, calc(100dvh - 425px), 520px); overflow: auto; scrollbar-width: thin; padding-right: 10px; }
  &__round { display: flex; align-items: center; gap: 12px; margin: 12px 0 16px; }
  &__round::after { content: ''; flex: 1; height: 1px; background: $line; }
  article { display: flex; gap: 12px; position: relative; padding: 4px 0 18px; overflow-wrap: anywhere; }
  article > div { flex: 1; min-width: 0; }
  article:not(:last-child)::before { content: ''; position: absolute; left: 16px; top: 41px; bottom: 0; width: 1px; background: $line; }
  b, span { background: $selection; color: $green; border-radius: 20px; }
  b { width: 32px; height: 32px; display: grid; place-items: center; }
  span { font-size: 12px; padding: 3px 8px; }
  span[data-action='returned'] { background: $log-error-bg; color: $log-error; }
  span[data-action='submitted'] { background: $sidebar; color: $ink; }
  p { white-space: pre-wrap; margin-top: 6px; color: $muted; line-height: 1.65; }
  @media (max-width: 800px) { &__list { max-height: 32dvh; } }
}
</style>
