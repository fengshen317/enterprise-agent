<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import NavigationIcon from '../components/NavigationIcon.vue'
import ChatDialog from '../components/chat/ChatDialog.vue'
import ChatMemoryDialog from '../components/chat/ChatMemoryDialog.vue'
import { useAuthStore } from '../stores/auth'
import { listProjects, saveProject, searchConversations, updateConversation, type ConversationProject, type LibraryConversation } from '../api/conversationLibrary'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()
const projects = ref<ConversationProject[]>([])
const items = ref<LibraryConversation[]>([])
const query = ref('')
const searchInput = ref<HTMLInputElement | null>(null)
const status = computed(() => pinned.value ? 'active' : filter.value)
const projectFilter = ref('')
const memoryOpen = ref(false)
const filter = ref('active')
const pinned = computed(() => filter.value === 'pinned')
function dayLabel(timestamp: string): string {
  const date = new Date(timestamp)
  const today = new Date()
  if (date.toDateString() === today.toDateString()) return '今天'
  today.setDate(today.getDate() - 1)
  if (date.toDateString() === today.toDateString()) return '昨天'
  return date.toLocaleDateString('zh-CN', { year: 'numeric', month: 'long', day: 'numeric' })
}

const groups = computed(() => {
  const days = new Map<string, LibraryConversation[]>()
  for (const item of items.value) {
    const label = dayLabel(item.updated_at)
    if (!days.has(label)) days.set(label, [])
    days.get(label)?.push(item)
  }
  return Array.from(days, ([label, rows]) => ({ label, rows }))
})
const dialogError = ref('')
const page = ref(1)
const total = ref(0)
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const selected = ref<LibraryConversation | null>(null)
const title = ref('')
const target = ref('')
const projectForm = ref(false)
const editingProject = ref<string>()
const projectName = ref('')
const description = ref('')
const projectId = computed(() => typeof route.params.projectId === 'string' ? route.params.projectId : '')
const currentProject = computed(() => projects.value.find(item => item.id === projectId.value))
const pageSize = 20
let revision = 0
let timer: ReturnType<typeof setTimeout> | undefined

async function load(): Promise<void> {
  const token = ++revision
  loading.value = true
  error.value = ''
  try {
    const [projectRows, results] = await Promise.all([
      listProjects(),
      searchConversations({
        query: query.value, status: status.value, pinned: pinned.value,
        project_id: projectId.value || (projectFilter.value === 'unfiled' ? '' : projectFilter.value),
        unfiled: !projectId.value && projectFilter.value === 'unfiled',
        offset: (page.value - 1) * pageSize, limit: pageSize,
      }),
    ])
    if (token !== revision) return
    projects.value = projectRows; items.value = results.items; total.value = results.total
  } catch (reason) {
    if (token === revision) { items.value = []; total.value = 0; error.value = reason instanceof Error ? reason.message : '读取失败' }
  } finally { if (token === revision) loading.value = false }
}
function filterChanged(): void {
  page.value = 1
  clearTimeout(timer)
  revision++
  timer = setTimeout(() => { void load() }, 250)
}
watch([query, status, projectFilter, pinned], filterChanged)
watch([() => auth.session?.user.id, () => auth.selectedWorkspaceId, projectId], () => {
  memoryOpen.value = false
  revision++; items.value = []; projects.value = []; selected.value = null; projectForm.value = false
  query.value = ''; filter.value = 'active'; projectFilter.value = ''; page.value = 1
  clearTimeout(timer); void load()
}, { immediate: true })
watch(() => route.query.new_project, value => {
  if (value === '1') {
    openProject()
    const query = { ...route.query }
    delete query.new_project
    void router.replace({ query })
  }
}, { immediate: true })
watch(() => route.query.search, async value => {
  if (value === '1') { await nextTick(); searchInput.value?.focus() }
}, { immediate: true })
onBeforeUnmount(() => { revision++; clearTimeout(timer) })

function openItem(item: LibraryConversation): void {
  dialogError.value = ''
  selected.value = item; title.value = item.title; target.value = item.project_id || ''
}
async function changeItem(changes: Parameters<typeof updateConversation>[1]): Promise<void> {
  if (!selected.value || saving.value) return
  saving.value = true; error.value = ''
  try {
    await updateConversation(selected.value.id, changes)
    selected.value = null
    await load()
  } catch (reason) { dialogError.value = reason instanceof Error ? reason.message : '保存失败' }
  finally { saving.value = false }
}
function openProject(edit = false): void {
  dialogError.value = ''
  editingProject.value = edit ? currentProject.value?.id : undefined
  projectName.value = edit ? currentProject.value?.name || '' : ''
  description.value = edit ? currentProject.value?.description || '' : ''
  projectForm.value = true
}
async function submitProject(): Promise<void> {
  if (!projectName.value.trim() || saving.value) return
  saving.value = true
  try {
    const project = await saveProject({ name: projectName.value.trim(), description: description.value.trim() }, editingProject.value)
    projectForm.value = false
    window.dispatchEvent(new Event('conversation-library-changed'))
    await router.push('/conversation-projects/' + project.id)
    await load()
  } catch (reason) { dialogError.value = reason instanceof Error ? reason.message : '保存失败' }
  finally { saving.value = false }
}
async function turnPage(step: number): Promise<void> { page.value += step; await load() }
</script>

<template>
  <section class="conversation-library">
    <header class="conversation-library__header">
      <div>
        <h1>{{ currentProject?.name || (projectId ? '项目对话' : '全部对话') }}</h1>
        <p v-if="currentProject?.description">
          {{ currentProject.description }}
        </p>
      </div>
      <div class="conversation-library__actions">
        <button
          v-if="currentProject"
          type="button"
          aria-label="项目记忆"
          aria-haspopup="dialog"
          @click="memoryOpen = true"
        >
          项目记忆
        </button>
        <button
          v-if="currentProject"
          @click="openProject(true)"
        >
          项目设置
        </button>
        <button @click="openProject()">
          新建项目
        </button>
        <RouterLink :to="{ path: '/chat', query: projectId ? { project_id: projectId } : {} }">＋ 新建对话</RouterLink>
      </div>
    </header>
    <div class="conversation-library__filters">
      <input
        ref="searchInput"
        v-model="query"
        type="search"
        aria-label="搜索对话"
        placeholder="搜索标题、正文或项目名称"
      />
      <select
        v-if="!projectId"
        v-model="projectFilter"
        aria-label="筛选项目"
      >
        <option value="">
          全部项目
        </option><option value="unfiled">
          未归类
        </option>
        <option
          v-for="project in projects"
          :key="project.id"
          :value="project.id"
        >
          {{ project.name }}
        </option>
      </select>
      <select
        v-model="filter"
        aria-label="筛选状态"
      >
        <option value="active">
          活跃对话
        </option><option value="pinned">
          置顶对话
        </option><option value="archived">
          已归档
        </option><option value="all">
          全部状态
        </option>
      </select>
    </div>
    <p
      v-if="error"
      role="alert"
    >
      {{ error }} <button @click="load">
        重试
      </button>
    </p>
    <p
      v-if="loading"
      role="status"
    >
      正在读取对话…
    </p>
    <p v-else-if="!error && !items.length">
      没有符合条件的对话。
    </p>
    <template v-else>
      <section
        v-for="group in groups"
        :key="group.label"
        class="conversation-library__group"
      >
        <h2>{{ group.label }}</h2>
        <article
          v-for="item in group.rows"
          :key="item.id"
          class="conversation-library__row"
        >
          <NavigationIcon icon="chat" />
          <RouterLink :to="'/chat/' + item.id">
            <strong>{{ item.pinned ? '置顶 · ' : '' }}{{ item.title }}</strong>
            <small>{{ new Date(item.updated_at).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }) }}{{ item.status === 'archived' ? ' · 已归档' : '' }}</small>
          </RouterLink>
          <span class="conversation-library__project">{{ projects.find(project => project.id === item.project_id)?.name || '未归类' }}</span>
          <button
            :aria-label="'管理 ' + item.title"
            @click="openItem(item)"
          >
            ⋯
          </button>
        </article>
      </section>
    </template>
    <footer
      v-if="!loading && !error && total > pageSize"
      class="conversation-library__footer"
    >
      <span>共 {{ total }} 个对话</span>
      <div>
        <button
          :disabled="loading || page <= 1"
          @click="turnPage(-1)"
        >
          上一页
        </button>
        <span>{{ page }} / {{ Math.max(1, Math.ceil(total / pageSize)) }}</span>
        <button
          :disabled="loading || page * pageSize >= total"
          @click="turnPage(1)"
        >
          下一页
        </button>
      </div>
    </footer>
    <ChatMemoryDialog
      v-if="memoryOpen && currentProject"
      conversation-id=""
      :project-id="currentProject.id"
      manage-only
      @close="memoryOpen = false"
    />
    <ChatDialog
      v-if="selected || projectForm"
      :title="selected ? '管理对话' : editingProject ? '项目设置' : '新建项目'"
      @close="!saving && (selected = null, projectForm = false)"
    >
      <section
        class="conversation-library__dialog"
      >
        <template v-if="selected">
          <label>对话名称<input
            v-model="title"
            maxlength="200"
          /></label>
          <label>所属项目<select v-model="target"><option value="">未归类</option><option
            v-for="project in projects"
            :key="project.id"
            :value="project.id"
          >{{ project.name }}</option></select></label>
          <button
            :disabled="saving || !title.trim()"
            @click="changeItem({ title: title.trim(), project_id: target || null })"
          >
            保存名称和归类
          </button>
          <button
            :disabled="saving"
            @click="changeItem({ pinned: !selected.pinned })"
          >
            {{ selected.pinned ? '取消置顶' : '置顶对话' }}
          </button>
          <button
            :disabled="saving"
            @click="changeItem({ status: selected.status === 'archived' ? 'active' : 'archived' })"
          >
            {{ selected.status === 'archived' ? '恢复对话' : '归档对话' }}
          </button>
        </template>
        <form
          v-else
          @submit.prevent="submitProject"
        >
          <label>项目名称<input
            v-model="projectName"
            maxlength="100"
            required
          /></label>
          <label>项目说明<textarea
            v-model="description"
            maxlength="1000"
          /></label>
          <button
            :disabled="saving || !projectName.trim()"
            type="submit"
          >
            保存项目
          </button>
        </form>
        <p
          v-if="dialogError"
          role="alert"
        >
          {{ dialogError }}
        </p>
      </section>
    </ChatDialog>
  </section>
</template>

<style scoped lang="scss">
@use '../styles/variables' as *;
.conversation-library {
  @include directory-page;
  button, &__actions a, select, input:not([type=checkbox]), textarea {
    @include secondary-action;
    font: inherit;
    min-width: 0;
    max-width: 100%;
    border-radius: 24px;
    min-height: 38px;
    padding-inline: 15px;
    color: $ink;
    background: transparent;
  }
  button:hover:enabled, &__row:hover { background: var(--hover); }
  button:disabled { opacity: .45; }
  &__actions a, &__dialog button[type=submit] {
    background: $ink; color: $paper; border-color: transparent;
    &:hover:enabled, &:any-link:hover { background: $green-hover; }
  }
  &__group h2 { margin: 28px 0 6px; font-size: 13px; color: $muted; font-weight: 500; }
  &__project { max-width: 30%; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; color: $muted; font-size: 13px; }
  &__dialog form { text-align: right; }
  &__dialog label { text-align: left; }
  &__dialog [role=alert] { color: $log-error; }
  &__filters select { max-width: 155px; }
  &__filters input[type=search] {
    flex: 1 0 210px; min-height: 40px; padding-left: 44px;
    background: $sidebar url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' stroke='%23888' stroke-width='2' fill='none'%3E%3Ccircle cx='10' cy='10' r='7'/%3E%3Cpath d='M15 15L21 21'/%3E%3C/svg%3E") no-repeat 16px center / 18px;
  }
  @media (max-width: 760px) {
    &__filters input[type=search] { flex-basis: 100%; }
    &__filters select { max-width: calc(50% - 6px); }
  }
  &__row button { border: 0; font-size: 20px; }
  &__row > svg { color: $muted; flex-shrink: 0; }
  &__dialog textarea { border-radius: 12px; min-height: 90px; }
  > p { padding-block: 48px; text-align: center; color: $muted; }
  :focus-visible { outline: 2px solid $muted; outline-offset: 2px; }
  &__header, &__filters, &__actions, &__footer, &__footer > div { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
  &__header, &__footer { justify-content: space-between; }
  &__header { margin-bottom: 24px; }

  &__filters { margin-bottom: 20px; }

  &__row { display: flex; align-items: center; gap: 12px; padding: 14px 8px; border-bottom: 1px solid $line; }
  &__row > a { flex: 1; min-width: 0; color: inherit; text-decoration: none; }
  &__row strong, &__row small { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  &__row small { margin-top: 5px; color: $muted; font-size: 13px; }
  &__footer { padding-top: 24px; }
  &__dialog { background: $surface; color: $ink; }
  &__dialog label { display: grid; gap: 6px; margin-bottom: 15px; }
  &__dialog button { margin: 5px; }
}
</style>
