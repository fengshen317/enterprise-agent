<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '../../stores/auth'
import { listConnectors } from '../../api/connectors'
import { listSkills, type Skill } from '../../api/skills'
import { listTools, setToolEnabled, type Tool } from '../../api/tools'
import ConnectorsView from '../connectors/ConnectorsView.vue'
import AgentListView from '../agents/AgentListView.vue'
import AdminPluginsView from '../connectors/AdminPluginsView.vue'

const props = defineProps<{ editorSection?: 'agents' | 'skills' }>()
const sections = {
  tools: { label: '工具', description: '查看 Agent 可调用的工具、审批要求和空间启用状态。' },
  skills: { label: '技能', description: '维护版本化的 Markdown / SOP，让 Agent 按工作流程执行。' },
  agents: { label: '智能体', description: '' },
  connectors: { label: '插件', description: '查看可用插件，在当前工作空间绑定个人账号。' },
  management: { label: '插件管理', description: '面向成员启用插件，管理应用的授权方式和启停状态。' },
}
type CapabilityTab = keyof typeof sections
const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const tab = computed<CapabilityTab>(() => {
  if (props.editorSection) return props.editorSection
  if (route.path === '/admin/plugins') return 'management'
  const value = route.query.tab
  return value === 'skills' || value === 'agents' || value === 'tools' ? value : 'connectors'
})
const source = computed(() => typeof route.query.source === 'string' ? route.query.source : '')
const tools = ref<Tool[]>([])
const skills = ref<Skill[]>([])
const keyword = ref('')
const matchingSkills = computed(() => skills.value.filter(skill =>
  [skill.name, skill.description, skill.key].some(text => text?.toLowerCase().includes(keyword.value.trim().toLowerCase()))))
const connectorNames = ref<Record<string, string>>({})
const loading = ref(false)
const error = ref('')
const busy = ref('')
const visibleTools = computed(() => source.value ? tools.value.filter(tool => tool.connector_key === source.value) : tools.value)
const isAdmin = computed(() => auth.activeWorkspace?.role === 'admin' && auth.activeWorkspace.status === 'active')
const tabs: CapabilityTab[] = ['connectors', 'skills', 'agents']
const riskLabels: Record<string, string> = { read: '只读', write: '写入', delete: '删除', external: '外发' }

function showError(value: unknown): void { error.value = value instanceof Error ? value.message : '操作失败，请重试' }
let loadVersion = 0
async function load(section: CapabilityTab = tab.value): Promise<void> {
  const version = ++loadVersion
  loading.value = section === 'tools' || section === 'skills'
  error.value = ''
  tools.value = []
  skills.value = []
  if (!loading.value) return
  try {
    if (section === 'tools') {
      const [items, connectors] = await Promise.all([listTools(), listConnectors().catch(() => [])])
      if (version === loadVersion) {
        tools.value = items
        connectorNames.value = Object.fromEntries(connectors.map(item => [item.key, item.name]))
      }
    } else {
      const items = await listSkills()
      if (version === loadVersion) skills.value = items
    }
  } catch (value) { if (version === loadVersion) showError(value) }
  finally { if (version === loadVersion) loading.value = false }
}
function switchTab(value: CapabilityTab): void {
  if (value === tab.value && !source.value && !route.query.connector) return
  if (value === 'management') {
    if (isAdmin.value) void router.push('/admin/plugins')
  } else {
    void router.push({ path: '/capabilities', query: { tab: value } })
  }
}
async function toggle(tool: Tool): Promise<void> {
  if (busy.value || !isAdmin.value) return
  busy.value = tool.key
  try {
    const updated = await setToolEnabled(tool.key, !tool.enabled)
    tools.value = tools.value.map(item => item.key === updated.key ? updated : item)
  } catch (value) { if (tab.value === 'tools') showError(value) }
  finally { busy.value = '' }
}
watch([tab, () => auth.selectedWorkspaceId], ([value]) => { void load(value) }, { immediate: true })
</script>

<template>
  <section class="capabilities">
    <header class="capabilities__heading">
      <div>
        <h1>{{ tab === 'management' ? '插件管理' : tab === 'tools' ? '工具目录' : '插件' }}</h1>
      </div>
      <input
        v-if="tab === 'skills'"
        v-model="keyword"
        type="search"
        placeholder="搜索技能"
        aria-label="搜索技能"
      />
    </header>
    <nav
      class="capabilities__tabs"
      aria-label="能力分类"
    >
      <button
        v-for="key in tabs"
        :key="key"
        type="button"
        :aria-current="tab === key ? 'page' : undefined"
        @click="switchTab(key)"
      >
        {{ sections[key].label }}
      </button>
    </nav>
    <header
      v-if="tab === 'skills'"
      class="capabilities__heading capabilities__heading--section"
    >
      <div><h2>技能</h2><p>把常用工作方法写成技能，发布后即可从问答中添加。</p></div>
      <RouterLink
        class="capabilities__primary"
        to="/capabilities/skills/new"
      >＋ 新建技能</RouterLink>
    </header>
    <p
      v-if="tab === 'tools'"
      class="capabilities__section-description"
    >
      {{ sections[tab].description }}
    </p>
    <p
      v-if="error"
      class="capabilities__error"
      role="alert"
    >
      {{ error }}
    </p>
    <ConnectorsView
      v-if="tab === 'connectors'"
      embedded
    />
    <AgentListView
      v-else-if="tab === 'agents'"
      :key="auth.selectedWorkspaceId ?? ''"
    />
    <AdminPluginsView
      v-else-if="tab === 'management' && isAdmin"
      embedded
    />
    <p
      v-else-if="loading"
      class="capabilities__hint"
    >
      正在读取能力…
    </p>

    <div
      v-else-if="tab === 'tools'"
      class="capabilities__table-wrap"
    >
      <div
        v-if="source"
        class="capabilities__filter"
      >
        <span>连接器工具 · {{ connectorNames[source] || source }}</span>
        <RouterLink :to="{ path: '/capabilities', query: { tab: 'tools' } }">
          查看全部工具
        </RouterLink>
      </div>
      <article
        v-for="tool in visibleTools"
        :key="tool.key"
        class="capabilities__item capabilities__tool"
      >
        <div>
          <strong>{{ tool.display_name }}</strong>
          <p>
            <RouterLink
              v-if="tool.connector_key"
              :to="{ path: '/capabilities', query: { tab: 'connectors', connector: tool.connector_key } }"
            >
              {{ connectorNames[tool.connector_key] || tool.connector_key }}
            </RouterLink>
            <span v-else>内置工具</span>
            · {{ riskLabels[tool.risk] ?? tool.risk }} · {{ tool.approval === 'always' ? '逐次审批' : '自动执行' }}
          </p>
          <details>
            <summary>工具详情</summary>
            <p>{{ tool.description }}</p>
            <small>{{ tool.key }} · v{{ tool.version }} · 超时 {{ tool.timeout_seconds }} 秒 · 单次配额 {{ tool.quota_per_run }} · {{ tool.used_by_agents }} 个智能体使用</small>
          </details>
        </div>
        <span>{{ tool.enabled ? '已启用' : '已停用' }}</span>
        <button
          v-if="isAdmin"
          type="button"
          :disabled="Boolean(busy)"
          @click="toggle(tool)"
        >
          {{ tool.enabled ? '停用' : '启用' }}
        </button>
      </article>
      <p
        v-if="!visibleTools.length && !error"
        class="capabilities__boundary"
      >
        {{ source ? '此连接器暂无当前账号可见的工具。请检查连接器的启用与授权状态。' : '暂无可见工具。' }}
      </p>
      <p class="capabilities__boundary">
        停用工具不会删除历史审计；新的运行装配会跳过被停用的工具。
      </p>
    </div>

    <div
      v-else-if="tab === 'skills'"
      class="capabilities__table-wrap"
    >
      <article
        v-for="skill in matchingSkills"
        :key="skill.id"
        class="capabilities__item"
      >
        <div>
          <RouterLink :to="'/capabilities/skills/' + skill.id"><strong>{{ skill.name }}</strong></RouterLink>
          <p>{{ skill.description || skill.key }}</p>
          <small>v{{ skill.current_version }} · {{ skill.status === 'published' ? '已发布' : skill.status === 'draft' ? '草稿' : '已归档' }} · {{ skill.visibility === 'workspace' ? '空间共享' : '个人' }} · {{ skill.activation === 'always' ? '常驻' : '按需' }}</small>
        </div>
        <RouterLink
          v-if="skill.status === 'published'"
          :to="{ path: '/chat', query: { skill: skill.id } }"
        >去问问</RouterLink>
        <RouterLink :to="'/capabilities/skills/' + skill.id">{{ skill.can_manage ? '编辑' : '查看' }}</RouterLink>
      </article>
      <p
        v-if="!skills.length"
        class="capabilities__hint"
      >
        还没有技能。先创建一份 Markdown/SOP，再发布并绑定到 Agent。
      </p>
      <p v-else-if="!matchingSkills.length">
        没有匹配的技能
      </p>
    </div>
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.capabilities {
  @include page-frame;
  max-width: 970px;
  &__heading {
    display: flex; justify-content: space-between; align-items: flex-end; flex-wrap: wrap; gap: .75rem;
    h1 { @include page-title; margin: 0; }
    p { margin: .45rem 0 0; color: $muted; }
  }
  &__heading--section { margin: 22px 0 16px; h2 { font-size: 20px; } }
  input[type='search'] { padding: 9px 14px; background: $paper; border: 1px solid $line; border-radius: 24px; }
  &.capabilities { max-width: 920px; }
  &__primary { text-decoration: none; background: $green; color: $on-green; border: 0; border-radius: $control-radius; padding: 10px 15px; font-size: 13px; white-space: nowrap; }
  &__tabs {
    display: flex; flex-wrap: wrap; gap: 4px; margin: 1.1rem 0 .65rem; border-bottom: 1px solid $line;
    button {
      border: 0; border-radius: 22px; background: none; color: $muted; font-size: 13px; padding: 9px clamp(8px, 2vw, 16px);
      border-bottom: 2px solid transparent; border-radius: 6px 6px 0 0;
      &:hover { background: $sidebar; }
      &[aria-current='page'] { color: $green; background: $selection; font-weight: 650; }
    }
  }
  &__section-description { margin: 0 0 16px; color: $muted; font-size: 13px; line-height: 1.7; }
  &__item { display: flex; align-items: center; gap: 16px; padding: 18px; flex-wrap: wrap; border-bottom: 1px solid $line; > div { flex: 1 1 200px; } p, small { color: $muted; margin: 5px 0; } a { color: $green; text-decoration: none; } }
  &__filter { display: flex; flex-wrap: wrap; gap: 8px 16px; padding: 12px 14px; background: $paper; color: $muted; font-size: 12px; overflow-wrap: anywhere; }
  &__filter a, &__tool a { color: $green; text-decoration: underline; }
  &__table-wrap { border: 1px solid $line; border-radius: $panel-radius; background: $surface; overflow: hidden; }
  &__tool { summary { color: $muted; font-size: 12px; cursor: pointer; } > span { font-size: 13px; color: $muted; } button { @include secondary-action; } }
  &__hint { color: $muted; font-size: 12px; line-height: 1.9; margin-top: 16px; }
  &__error { color: #8b493c; background: #faf0e8; border: 1px solid #e8d7c7; padding: 10px 12px; border-radius: 6px; font-size: 12px; margin-top: 16px; }
  &__boundary { border-left: 2px solid #cfdcc4; padding: 0 0 0 12px; color: $muted; font-size: 11px; line-height: 1.9; margin: 16px; }
}
@media (max-width: 700px) { .capabilities__heading { flex-direction: column; align-items: flex-start; } }
</style>
