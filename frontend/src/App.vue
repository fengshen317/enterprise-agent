<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { RouterLink, RouterView, useRoute, useRouter } from 'vue-router'
import ConnectorNotice from './components/ConnectorNotice.vue'
import NavigationIcon from './components/NavigationIcon.vue'
import WorkbenchTheme from './components/WorkbenchTheme.vue'
import ConversationSidebar from './components/ConversationSidebar.vue'
import { useAuthStore } from './stores/auth'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()
const menuOpen = ref(false)
const collapsed = ref(false)
watch(() => route.name, name => {
  document.documentElement.toggleAttribute('data-workbench', name !== 'login' && name !== 'change-password')
}, { immediate: true })
onUnmounted(() => document.documentElement.removeAttribute('data-workbench'))
const menuButton = ref<HTMLButtonElement | null>(null)
const workspaceSelect = ref<HTMLSelectElement | null>(null)
const workspaceAdmin = computed(() => auth.activeWorkspace?.role === 'admin' && auth.activeWorkspace.status === 'active')
const canManage = computed(() => workspaceAdmin.value || auth.session?.system_admin === true)
const title = computed(() => String(route.meta.title ?? '问答'))
const fixedViewport = computed(() => route.name === 'controlled-library'
  || (route.name === 'chat' && Boolean(route.params.conversationId)))
const links = [
  { path: '/chat', title: '问答', icon: 'chat' },
  { path: '/conversations', title: '全部对话', icon: 'chat' },
  { path: '/document-control', title: '知识库', icon: 'documentControl' },
  { path: '/materials', title: '我的材料', icon: 'materials' },
  { path: '/schedules', title: '定时任务', icon: 'schedules' },
  { path: '/capabilities', title: '插件', icon: 'capabilities' },
  { path: '/channels', title: '通讯通道', icon: 'channels' },
] as const

const adminArea = computed(() => route.path.startsWith('/admin') || route.path === '/system')
const parent = computed(() => {
  if (adminArea.value && canManage.value && route.path !== '/admin') return { title: '管理后台', path: '/admin' }
  if (route.path.startsWith('/channels/')) return { title: '通讯通道', path: '/channels' }
  if (route.path.startsWith('/agents/')) return { title: '插件', path: '/capabilities?tab=agents' }
  return null
})
const viewKey = computed(() => [
  auth.session?.user.id, auth.selectedWorkspaceId,
  /^\/(channels|agents|capabilities\/skills)\//.test(route.path) ? route.path : '',
].join(':'))

function selected(path: string): boolean {
  return route.path === path || route.path.startsWith(path + '/') ||
    path === '/capabilities' && route.path.startsWith('/agents/')
}

watch(() => route.fullPath, () => { menuOpen.value = false })

const narrowViewport = window.matchMedia('(max-width: 760px)')
function closeDesktopDrawer(): void {
  if (!narrowViewport.matches) menuOpen.value = false
}
onMounted(() => narrowViewport.addEventListener('change', closeDesktopDrawer))
onUnmounted(() => narrowViewport.removeEventListener('change', closeDesktopDrawer))

function searchConversations(event: KeyboardEvent): void {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    void router.push('/conversations?search=1')
  }
}
onMounted(() => window.addEventListener('keydown', searchConversations))
onUnmounted(() => window.removeEventListener('keydown', searchConversations))

async function toggleMenu(): Promise<void> {
  menuOpen.value = !menuOpen.value
  await nextTick()
  if (menuOpen.value) workspaceSelect.value?.focus()
  else menuButton.value?.focus()
}

async function changeWorkspace(event: Event): Promise<void> {
  auth.selectWorkspace((event.target as HTMLSelectElement).value)
  menuOpen.value = false
  await router.replace('/chat')
}
</script>

<template>
  <RouterView v-if="route.name === 'login' || (route.name === 'change-password' && auth.session?.must_change_password)" />
  <div
    v-else
    class="workspace"
    :class="{
      'workspace--menu-open': menuOpen,
      'workspace--fixed': fixedViewport,
      'workspace--collapsed': collapsed,
    }"
    @keydown.esc="menuOpen && toggleMenu()"
  >
    <a
      class="workspace__skip"
      href="#workspace-content"
    >跳到主要内容</a>
    <aside
      id="workspace-navigation"
      class="workspace__sidebar"
    >
      <RouterLink
        class="workspace__brand"
        to="/chat"
        @click="menuOpen = false"
      >
        <span
          aria-hidden="true"
          class="workspace__mark"
        >≋</span>序列
      </RouterLink>
      <label class="workspace__space">
        <span>工作空间</span>
        <select
          ref="workspaceSelect"
          :value="auth.selectedWorkspaceId"
          aria-label="切换工作空间"
          @change="changeWorkspace"
        >
          <option
            v-for="item in auth.session?.workspaces"
            :key="item.id"
            :value="item.id"
          >
            {{ item.name }}{{ item.status === 'archived' ? '（归档）' : '' }}
          </option>
        </select>
        <span v-if="!auth.session?.workspaces.length">暂无可用空间</span>
      </label>
      <nav
        class="workspace__links"
        aria-label="工作空间导航"
        @click="menuOpen = false"
      >
        <RouterLink
          v-for="link in links"
          :key="link.path"
          :to="link.path"
          class="workspace__nav"
          :class="{ 'workspace__nav--current': selected(link.path) }"
        >
          <NavigationIcon :icon="link.icon" />{{ link.title }}
        </RouterLink>
        <RouterLink
          v-if="canManage"
          to="/admin"
          class="workspace__nav workspace__nav--management"
          :class="{ 'workspace__nav--current': adminArea }"
        >
          <NavigationIcon icon="admin" />管理后台
        </RouterLink>
        <RouterLink
          v-else
          to="/system"
          class="workspace__nav workspace__nav--management"
        >
          <NavigationIcon icon="admin" />系统概览
        </RouterLink>
      </nav>
      <ConversationSidebar />
      <div class="workspace__personal">
        <RouterLink
          to="/account/models"
          class="workspace__nav"
          @click="menuOpen = false"
        >
          <NavigationIcon icon="models" />模型配置
        </RouterLink>
        <RouterLink
          to="/account/connections"
          class="workspace__account"
          @click="menuOpen = false"
        >
          <span
            class="workspace__avatar"
            aria-hidden="true"
          >{{ auth.session?.user.display_name?.slice(0, 1) }}</span>
          <span><strong>{{ auth.session?.user.display_name }}</strong><small>{{ auth.session?.system_admin ? '系统管理员' : workspaceAdmin ? '空间管理员' : '空间成员' }}</small></span>
          <span aria-hidden="true">›</span>
        </RouterLink>
      </div>
    </aside>
    <button
      v-if="menuOpen"
      class="workspace__shade"
      aria-label="关闭菜单"
      @click="toggleMenu"
    />
    <main
      id="workspace-content"
      class="workspace__main"
      :inert="menuOpen"
      tabindex="-1"
    >
      <header class="workspace__header">
        <button
          type="button"
          class="workspace__collapse"
          :aria-label="collapsed ? '展开侧栏' : '收起侧栏'"
          :aria-expanded="!collapsed"
          aria-controls="workspace-navigation"
          @click="collapsed = !collapsed"
        >
          <svg
            width="18"
            height="18"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.6"
            aria-hidden="true"
          >
            <rect
              x="3"
              y="4"
              width="18"
              height="16"
              rx="3"
            />
            <path d="M9 4v16" />
          </svg>
        </button>
        <button
          ref="menuButton"
          type="button"
          class="workspace__menu-toggle"
          :aria-expanded="menuOpen"
          aria-controls="workspace-navigation"
          aria-label="切换导航菜单"
          @click="toggleMenu"
        >
          <NavigationIcon icon="menu" />
        </button>
        <span class="workspace__breadcrumb">
          <RouterLink
            v-if="parent"
            :to="parent.path"
          >{{ parent.title }}</RouterLink>
          <template v-else>{{ route.path.startsWith('/account/') ? '个人设置' : auth.activeWorkspace?.name }}</template>
          <span aria-hidden="true"> / </span>
        </span>
        <strong>{{ title }}</strong>
        <div class="workspace__actions">
          <WorkbenchTheme />
          <template v-if="route.name === 'chat'">
            <div id="chat-agent-target" />
            <RouterLink :to="{ path: route.path, query: { ...route.query, history: '1' } }">历史对话</RouterLink>
            <RouterLink
              v-if="route.params.conversationId"
              to="/chat"
            >＋ 新对话</RouterLink>
          </template>
          <RouterLink
            class="workspace__mobile-account"
            to="/account/connections"
          >{{ auth.session?.user.display_name }}</RouterLink>
        </div>
      </header>
      <ConnectorNotice
        v-if="!['/conversations', '/schedules'].includes(route.path) && !route.path.startsWith('/conversation-projects/')"
        class="workspace__notice"
      />
      <RouterView :key="viewKey" />
    </main>
  </div>
</template>
