<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { archiveAgent, listAgents, type Agent } from '../../api/agents'

const router = useRouter()
const agents = ref<Agent[]>([])
const loading = ref(false)
const error = ref('')
const busy = ref('')

function showError(value: unknown): void {
  error.value = value instanceof Error ? value.message : '操作失败，请重试'
}
async function load(): Promise<void> {
  loading.value = true; error.value = ''
  try { agents.value = await listAgents() } catch (value) { showError(value) }
  finally { loading.value = false }
}
async function archive(item: Agent): Promise<void> {
  if (busy.value || !confirm(`归档 Agent「${item.name}」？已有对话会回到内置助手。`)) return
  busy.value = item.id
  try { await archiveAgent(item.id); await load() } catch (value) { showError(value) }
  finally { busy.value = '' }
}
onMounted(load)
</script>

<template>
  <section class="agents">
    <header class="agents__heading">
      <div>
        <h2>智能体</h2>
        <p>组合指令、技能和工具，开始专属对话。</p>
      </div>
      <button
        type="button"
        class="agents__primary"
        @click="router.push('/agents/new')"
      >
        ＋ 新建智能体
      </button>
    </header>
    <p
      v-if="error"
      class="agents__error"
      role="alert"
    >
      {{ error }}
    </p>
    <p
      v-if="loading"
      class="agents__hint"
    >
      正在读取 Agent…
    </p>
    <div
      v-else-if="!agents.length"
      class="agents__empty"
    >
      <span>◎</span>
      <h2>还没有可用的 Agent。</h2>
      <p>先创建一个私有 Agent，绑定只读工具或技能，然后在对话中选择它。</p>
    </div>
    <div
      v-else
      class="agents__table-wrap"
    >
      <article
        v-for="item in agents"
        :key="item.id"
        class="agents__item"
      >
        <span
          class="agents__icon"
          aria-hidden="true"
        >{{ item.icon || '◎' }}</span>
        <div class="agents__copy">
          <RouterLink :to="'/agents/' + item.id"><strong>{{ item.name }}</strong></RouterLink>
          <p v-if="item.description">
            {{ item.description }}
          </p>
          <small>{{ item.visibility === 'workspace' ? '空间共享' : '个人' }} · {{ item.tools.length }} 个工具 · {{ item.skills.length }} 个技能 · v{{ item.version }}</small>
        </div>
        <RouterLink
          v-if="item.status === 'active'"
          :to="{ path: '/chat', query: { agent: item.id } }"
        >开始对话</RouterLink>
        <RouterLink :to="'/agents/' + item.id">{{ item.can_manage ? '编辑' : '查看' }}</RouterLink>
        <button
          v-if="item.can_manage"
          type="button"
          :disabled="busy === item.id"
          @click="archive(item)"
        >
          归档
        </button>
      </article>
    </div>
    <p class="agents__boundary">
      空间 Agent 由管理员创建和管理；私有 Agent 仅创建者可见。归档不会删除历史运行快照。
    </p>
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.agents {
  max-width: 1280px; margin: 0 auto; padding: 16px 0 40px;
  &__heading { display: flex; justify-content: space-between; align-items: flex-end; gap: 24px; padding-bottom: 24px; border-bottom: 1px solid $line; h2 { font-size: 20px; margin-bottom: 7px; } p { color: $muted; font-size: 12px; line-height: 1.9; max-width: 680px; } }
  &__primary { background: $green; color: $on-green; border: 0; border-radius: $control-radius; padding: 10px 15px; font-size: 13px; font-weight: 650; white-space: nowrap; &:enabled:hover { background: $green-hover; } }
  &__hint { color: $muted; font-size: 12px; margin-top: 22px; }
  &__empty { border: 1px dashed $line; border-radius: $panel-radius; background: $surface; padding: 40px 24px; text-align: center; margin-top: 24px; span { font-size: 36px; color: $green; } h2 { font-size: 20px; font-weight: 400; margin: 14px 0 8px; } p { color: $muted; font-size: 12px; } }
  &__table-wrap { overflow-x: auto; margin-top: 24px; border: 1px solid $line; border-radius: $panel-radius; background: $surface; }
  &__item { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; padding: 18px; + article { border-top: 1px solid $line; } a, button { background: none; color: $green; border: 0; text-decoration: none; font-size: 14px; } }
  &__icon { display: grid; place-items: center; width: 44px; height: 44px; border-radius: 12px; color: $green; background: $selection; }
  &__copy { flex: 1 1 180px; p, small { color: $muted; margin: 4px 0; } }
  &__error { color: $log-error; background: $log-error-bg; border: 1px solid $line; padding: 10px 12px; border-radius: 6px; font-size: 12px; margin-top: 20px; }
  &__boundary { border-left: 2px solid $line; padding-left: 12px; color: $muted; font-size: 11px; line-height: 1.9; margin-top: 20px; }
}
@media (max-width: 700px) { .agents__heading { align-items: flex-start; flex-direction: column; } }
</style>
