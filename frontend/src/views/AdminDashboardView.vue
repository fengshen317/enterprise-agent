<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { listMembers } from '../api/admin'
import { listConnectors } from '../api/connectors'
import { getEmbeddingStatus } from '../api/knowledgeModel'
import { listSystemLogs, type SystemLogEvent } from '../api/systemLogs'
import SystemHealthPanel from '../components/SystemHealthPanel.vue'
import { useAuthStore } from '../stores/auth'
import { componentLabels, eventTitle, outcomeLabels, timeLabel } from './systemLogLabels'

const auth = useAuthStore()
const workspaceAdmin = computed(() => auth.activeWorkspace?.role === 'admin' && auth.activeWorkspace.status === 'active')
const systemAdmin = computed(() => auth.session?.system_admin === true)
const members = ref(''), plugins = ref(''), model = ref('')
const events = ref<SystemLogEvent[]>([])
const eventsStatus = ref('')
const revision = ref(0)
const RECENT_EVENTS = 3
const cards = computed(() => [
  { key: 'members', title: '成员与权限', note: workspaceAdmin.value ? '已启用成员' : '系统设置',
    value: workspaceAdmin.value ? members.value : '统一默认密码', to: '/admin/members', allowed: workspaceAdmin.value || systemAdmin.value,
    path: 'M4 20v-2a5 5 0 0 1 10 0v2M12 8a3 3 0 1 1-6 0 3 3 0 0 1 6 0m4-3a3 3 0 0 1 0 6m1 3a5 5 0 0 1 4 5' },
  { key: 'plugins', title: '插件管理', note: '已启用连接器', value: plugins.value, to: '/admin/plugins', allowed: workspaceAdmin.value,
    path: 'M8 3v5m8-5v5M6 8h12v3a6 6 0 0 1-12 0zm6 9v4' },
  { key: 'model', title: '模型配置', note: '向量与视觉解析模型', value: model.value, to: '/account/models?section=embedding', allowed: systemAdmin.value,
    path: 'm12 2 9 5-9 5-9-5zM3 12l9 5 9-5M3 17l9 5 9-5' },
].filter(card => card.allowed))

watch([() => auth.selectedWorkspaceId, workspaceAdmin, systemAdmin, revision], (_scope, _previous, onCleanup) => {
  // 身份、空间或重试变化时，上一轮返回的数据不能覆盖当前空间。
  let current = true
  onCleanup(() => { current = false })
  const loadValue = async (request: Promise<string>, write: (value: string) => void): Promise<void> => {
    write('读取中…')
    try {
      const value = await request
      if (current) write(value)
    } catch { if (current) write('暂时无法读取') }
  }
  events.value = []
  if (workspaceAdmin.value) {
    void loadValue(listMembers(0, '', true, 1).then(page => page.total + ' 人'), value => { members.value = value })
    void loadValue(listConnectors().then(rows => rows.filter(row => row.enabled).length + ' 个'), value => { plugins.value = value })
    eventsStatus.value = '正在读取运行事件…'
    void listSystemLogs({ days: 7, limit: RECENT_EVENTS }).then(page => {
      if (!current) return
      events.value = page.items
      eventsStatus.value = page.items.length ? '' : '最近 7 天暂无运行事件。'
    }).catch((error: unknown) => {
      if (current) eventsStatus.value = error instanceof Error ? error.message : '运行事件读取失败'
    })
  }
  if (systemAdmin.value) void loadValue(getEmbeddingStatus().then(status =>
    status.native_model?.name || status.environment_override || status.model?.name
      || (status.state === 'not_connected' ? '待连接 RAGFlow' : '待配置')),
  value => { model.value = value })
}, { immediate: true })
</script>

<template>
  <section class="admin-home">
    <header><small>{{ auth.activeWorkspace?.name }}</small><h1>管理后台</h1></header>
    <SystemHealthPanel overview-link />
    <section
      class="admin-home__block"
      aria-labelledby="admin-tools"
    >
      <div class="admin-home__heading">
        <h2 id="admin-tools">
          管理入口
        </h2><button
          type="button"
          @click="revision++"
        >
          刷新
        </button>
      </div>
      <div class="admin-home__grid">
        <RouterLink
          v-for="card in cards"
          :key="card.key"
          class="admin-home__card"
          :to="card.to"
        >
          <span
            class="admin-home__icon"
            :class="'admin-home__icon--' + card.key"
          >
            <svg
              width="20"
              height="20"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="1.6"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            ><path :d="card.path" /></svg>
          </span>
          <strong>{{ card.title }}</strong><span
            class="admin-home__tail"
            aria-hidden="true"
          >↗</span>
          <small>{{ card.note }}</small><b>{{ card.value }}</b>
        </RouterLink>
      </div>
    </section>
    <section
      v-if="workspaceAdmin"
      class="admin-home__block"
      aria-labelledby="admin-events"
    >
      <div class="admin-home__heading">
        <h2 id="admin-events">
          最近运行事件
        </h2><RouterLink to="/admin/system-logs">全部日志 →</RouterLink>
      </div>
      <div class="admin-home__events">
        <p
          v-if="eventsStatus"
          role="status"
        >
          {{ eventsStatus }}
        </p>
        <RouterLink
          v-for="event in events"
          :key="event.id"
          class="admin-home__event"
          :to="{ path: '/admin/system-logs', query: { event: event.id } }"
        >
          <time :datetime="event.occurred_at">{{ timeLabel(event.occurred_at) }}</time><span>{{ eventTitle(event) }}</span>
          <small>{{ componentLabels[event.component] }}</small><b :data-state="event.outcome">{{ outcomeLabels[event.outcome] }}</b><span aria-hidden="true">›</span>
        </RouterLink>
      </div>
    </section>
  </section>
</template>

<style scoped lang="scss">
@use '../styles/variables' as *;
.admin-home {
  max-width: 1080px; margin: 0 auto; padding: clamp(24px, 4vw, 52px) clamp(18px, 4.3vw, 58px) 44px;
  header small, &__card small, &__event small, time, &__events p { color: $muted; font-size: 12px; }
  h1 { @include page-title; margin: 6px 0 21px; }
  &__block { margin-top: 24px; }
  &__heading { display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 11px; }
  h2 { font-size: 18px; margin: 0; }
  &__heading a, &__heading button { background: transparent; border: 0; padding: 4px; font-size: 13px; color: $green; text-decoration: none; }
  &__grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 170px), 1fr)); gap: 12px; }
  &__card { position: relative; display: grid; gap: 6px; min-width: 0; padding: 15px; border: 1px solid $line; border-radius: 12px; background: $surface; }
  &__card, &__event { color: $ink; text-decoration: none; &:hover { background: $hero-glow; border-color: $green; } }
  &__icon { display: grid; place-items: center; width: 31px; height: 31px; border-radius: 9px; color: $green; background: $hero; }
  &__icon--plugins { color: #7c633a; background: #f3eddf; }
  &__icon--model { color: #546b79; background: #e7edf1; }
  &__tail { position: absolute; top: 12px; right: 12px; color: $muted; }
  &__card b { font-size: 14px; overflow-wrap: anywhere; }
  &__events { border-top: 1px solid $line; }
  &__events p { padding: 12px 4px; }
  &__event { display: grid; grid-template-columns: 58px minmax(0, 1fr) 76px 48px 10px; gap: 10px; align-items: center; border-bottom: 1px solid $line; padding: 11px 4px; font-size: 14px; }
  &__event b { justify-self: start; padding: 2px 7px; border-radius: 4px; font-size: 11px; color: $log-success; background: $log-success-bg; }
  &__event b[data-state='error'] { color: $log-error; background: $log-error-bg; }
  &__event b[data-state='warning'] { color: $log-warning; background: $log-warning-bg; }
  @media (max-width: 640px) {
    &__grid { grid-template-columns: 1fr; gap: 7px; }
    &__card { grid-template-columns: 32px minmax(0, 1fr) auto 12px; align-items: center; padding: 10px; }
    &__card small, &__event small { display: none; }
    &__tail { position: static; grid-column: 4; grid-row: 1; }
    &__card b { grid-column: 3; grid-row: 1; max-width: 120px; font-size: 12px; }
    &__event { grid-template-columns: 55px minmax(0, 1fr) 36px 10px; gap: 6px; }
  }
}
</style>
