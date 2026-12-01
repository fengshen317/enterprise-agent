<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { ApiError } from '../api/client'
import { getHealth } from '../api/health'

defineProps<{ overviewLink?: boolean }>()
interface Check { ok: boolean; detail: string; requestId?: string | null }
const results = ref<Check[]>([])
const checking = ref(true)
let running = false
const checked = ref('')
const healthy = computed(() => results.value.length > 0 && results.value.every(row => row.ok))
const title = computed(() => checking.value ? '正在检查服务' : healthy.value ? '服务运行正常' : '服务尚未就绪')

const rows = computed(() => {
  const [live, ready] = results.value
  // 就绪接口同时检查数据库连接与迁移。失败时不能推断两项分别处于哪个状态。
  return [
    { label: 'API 服务', state: live?.ok ? '正常' : '未就绪', detail: live?.detail, requestId: live?.requestId },
    { label: '数据库连接', state: ready?.ok ? '正常' : '待确认', detail: ready?.ok ? '数据库连接成功' : ready?.detail, requestId: ready?.requestId },
    { label: '数据库迁移', state: ready?.ok ? '已同步' : '待确认', detail: ready?.ok ? '基础迁移已完成' : '' },
  ]
})

async function refresh(): Promise<void> {
  if (running) return
  running = true
  checking.value = true
  const checks = await Promise.allSettled([getHealth('live'), getHealth('ready')])
  results.value = checks.map((item, index) => {
    if (item.status === 'fulfilled') return {
      ok: true, detail: index === 0 ? item.value.service + ' · v' + item.value.version : '连接成功，基础迁移已完成',
    }
    const error: unknown = item.reason
    return { ok: false, detail: error instanceof Error ? error.message : '检查失败',
      requestId: error instanceof ApiError ? error.requestId : null }
  })
  checked.value = new Date().toLocaleTimeString('zh-CN')
  checking.value = false
  running = false
}
onMounted(refresh)
</script>

<template>
  <section
    class="service-health"
    aria-label="运行状态"
    aria-live="polite"
  >
    <div>
      <small>运行状态</small>
      <h2><i :class="{ 'service-health__light--up': healthy && !checking }" />{{ title }}</h2>
      <small>{{ checked ? '最近检查 ' + checked : '正在读取健康检查结果…' }}</small>
      <RouterLink
        v-if="overviewLink"
        to="/system"
      >查看系统概览 →</RouterLink>
      <button
        v-else
        type="button"
        :disabled="checking"
        @click="refresh"
      >
        重新检查
      </button>
    </div>
    <ul>
      <li
        v-for="row in rows"
        :key="row.label"
        class="status-card"
      >
        <div><span>{{ row.label }}</span><strong>{{ checking ? '检查中' : row.state }}</strong></div>
        <small v-if="row.detail && (!overviewLink || !healthy)">{{ row.detail }}</small>
        <small v-if="row.requestId">请求标识：{{ row.requestId }}</small>
      </li>
    </ul>
  </section>
</template>

<style scoped lang="scss">
@use '../styles/variables' as *;
.service-health {
  display: grid; grid-template-columns: 1.35fr 1fr; align-items: center; gap: clamp(16px, 3vw, 36px);
  padding: 20px clamp(18px, 2.7vw, 32px); border-radius: 15px; background: linear-gradient(115deg, #183e31, #285c43);
  color: #f8fcf5;
  h2 { display: flex; align-items: center; gap: 12px; font-size: clamp(21px, 2.4vw, 29px); margin: 6px 0; }
  h2 i { width: 9px; height: 9px; border-radius: 50%; background: #eacf9f; }
  h2 i.service-health__light--up { background: #b9e293; box-shadow: 0 0 0 4px #bfec9c21; }
  small { display: block; color: #d1dfd4; font-size: 12px; }
  button, a { display: inline-block; margin-top: 12px; padding: 0 0 3px; border: 0; border-bottom: 1px solid #86ac92; border-radius: 0; color: white; background: transparent; text-decoration: none; font-size: 13px; }
  ul { margin: 0; padding: 0 0 0 22px; border-left: 1px solid #688c73; list-style: none; }
  .status-card { background: transparent; padding: 6px 0; border: 0; border-radius: 0; }
  li div { display: flex; justify-content: space-between; gap: 12px; font-size: 14px; }
  li strong { color: #c9e4bf; font-size: 13px; }
  li small { margin-top: 3px; overflow-wrap: anywhere; }
  @media (max-width: 640px) {
    grid-template-columns: 1fr;
    ul { padding: 7px 0 0; border: 0; border-top: 1px solid #688c73; }
  }
}
</style>
