<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { useAuthStore } from '../stores/auth'
import { listProjects, searchConversations, type ConversationProject, type LibraryConversation } from '../api/conversationLibrary'

const auth = useAuthStore()
const route = useRoute()
const projects = ref<ConversationProject[]>([])
const pinned = ref<LibraryConversation[]>([])
const recent = ref<LibraryConversation[]>([])
const expanded = ref('')
const children = ref<LibraryConversation[]>([])
const error = ref('')
let revision = 0
async function load(): Promise<void> {
  const token = ++revision
  // 登录恢复和退出都会触发路由监听，此时尚无可用于请求头的空间。
  if (!auth.session || !auth.activeWorkspace) return
  try {
    const [projectRows, pinnedRows, recentRows, projectRowsPage] = await Promise.all([
      listProjects(), searchConversations({ pinned: true, limit: 5 }),
      searchConversations({ unfiled: true, limit: 5 }),
      expanded.value ? searchConversations({ project_id: expanded.value, limit: 3 }) : Promise.resolve({ items: [] }),
    ])
    if (token !== revision) return
    projects.value = projectRows; pinned.value = pinnedRows.items
    recent.value = recentRows.items.filter(item => !item.pinned)
    children.value = projectRowsPage.items; error.value = ''
  } catch (reason) { if (token === revision) error.value = reason instanceof Error ? reason.message : '读取失败' }
}
function toggle(id: string): void { expanded.value = expanded.value === id ? '' : id; void load() }
watch([() => auth.session?.user.id, () => auth.activeWorkspace?.id], () => {
  revision++; projects.value = []; pinned.value = []; recent.value = []; children.value = []; expanded.value = ''; error.value = ''
  void load()
}, { immediate: true })
watch(() => route.fullPath, () => { void load() })
onMounted(() => window.addEventListener('conversation-library-changed', load))
onBeforeUnmount(() => { revision++; window.removeEventListener('conversation-library-changed', load) })
</script>

<template>
  <section
    class="conversation-sidebar"
    aria-label="项目与最近对话"
  >
    <header>
      <span>项目</span><RouterLink
        to="/conversations?new_project=1"
        aria-label="新建项目"
      >＋</RouterLink>
    </header>
    <p
      v-if="error"
      role="status"
    >
      会话目录读取失败 <button @click="load">
        重试
      </button>
    </p>
    <div
      v-for="project in projects"
      :key="project.id"
    >
      <div class="conversation-sidebar__project">
        <button
          :aria-expanded="expanded === project.id"
          :aria-label="'展开或收起 ' + project.name"
          @click="toggle(project.id)"
        >
          {{ expanded === project.id ? '⌄' : '›' }}
        </button>
        <RouterLink :to="'/conversation-projects/' + project.id">{{ project.name }}</RouterLink>
      </div>
      <div
        v-if="expanded === project.id"
        class="conversation-sidebar__children"
      >
        <RouterLink
          v-for="item in children"
          :key="item.id"
          :to="'/chat/' + item.id"
          :title="item.title"
        >{{ item.title }}</RouterLink>
        <RouterLink :to="'/conversation-projects/' + project.id">查看项目全部对话</RouterLink>
      </div>
    </div>
    <template v-if="pinned.length">
      <header>置顶对话</header>
      <RouterLink
        v-for="item in pinned"
        :key="item.id"
        :to="'/chat/' + item.id"
        :title="item.title"
      >{{ item.title }}</RouterLink>
    </template>
    <header>最近未归类</header>
    <RouterLink
      v-for="item in recent"
      :key="item.id"
      :to="'/chat/' + item.id"
      :title="item.title"
    >{{ item.title }}</RouterLink>
  </section>
</template>

<style scoped lang="scss">
.conversation-sidebar {
  padding: 12px 0; min-width: 0;
  header { display: flex; justify-content: space-between; align-items: center; padding: 12px 8px 6px; font-size: 12px; opacity: .7; }
  a { display: block; padding: 8px; color: inherit; text-decoration: none; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; border-radius: 7px; }
  a:hover, .router-link-active { background: #ffffff14; }
  &__project { display: flex; align-items: center; min-width: 0; }
  &__project button { padding: 5px; background: transparent; color: inherit; border: 0; }
  &__project a { flex: 1; min-width: 0; }
  &__children { margin-left: 13px; padding-left: 6px; border-left: 1px solid #ffffff25; font-size: 12px; }
}
</style>
