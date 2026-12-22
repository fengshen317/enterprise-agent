<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import ChatDialog from '../components/chat/ChatDialog.vue'
import { useAuthStore } from '../stores/auth'
import { listProjects, saveProject, searchConversations, updateConversation, type ConversationProject, type LibraryConversation } from '../api/conversationLibrary'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()
const projects = ref<ConversationProject[]>([])
const items = ref<LibraryConversation[]>([])
const query = ref('')
const searchInput = ref<HTMLInputElement | null>(null)
const status = ref('active')
const projectFilter = ref('')
const pinned = ref(false)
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
  revision++; items.value = []; projects.value = []; selected.value = null; projectForm.value = false
  query.value = ''; status.value = 'active'; projectFilter.value = ''; pinned.value = false; page.value = 1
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
  selected.value = item; title.value = item.title; target.value = item.project_id || ''
}
async function changeItem(changes: Parameters<typeof updateConversation>[1]): Promise<void> {
  if (!selected.value || saving.value) return
  saving.value = true; error.value = ''
  try {
    await updateConversation(selected.value.id, changes)
    selected.value = null
    await load()
  } catch (reason) { error.value = reason instanceof Error ? reason.message : '保存失败' }
  finally { saving.value = false }
}
function openProject(edit = false): void {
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
  } catch (reason) { error.value = reason instanceof Error ? reason.message : '保存失败' }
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
        v-model="status"
        aria-label="筛选状态"
      >
        <option value="active">
          活跃对话
        </option><option value="archived">
          已归档
        </option><option value="all">
          全部状态
        </option>
      </select>
      <label><input
        v-model="pinned"
        type="checkbox"
      />只看置顶</label>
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
    <p v-else-if="!items.length">
      没有符合条件的对话。
    </p>
    <article
      v-for="item in items"
      v-else
      :key="item.id"
      class="conversation-library__row"
    >
      <RouterLink :to="'/chat/' + item.id">
        <strong>{{ item.pinned ? '置顶 · ' : '' }}{{ item.title }}</strong>
        <small>{{ projects.find(project => project.id === item.project_id)?.name || '未归类' }} · {{ new Date(item.updated_at).toLocaleString() }}{{ item.status === 'archived' ? ' · 已归档' : '' }}</small>
      </RouterLink>
      <button
        :aria-label="'管理 ' + item.title"
        @click="openItem(item)"
      >
        ⋯
      </button>
    </article>
    <footer class="conversation-library__footer">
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
    <ChatDialog
      v-if="selected || projectForm"
      :title="selected ? '管理对话' : '项目设置'"
      @close="!saving && (selected = null, projectForm = false)"
    >
      <section
        class="conversation-library__dialog"
      >
        <template v-if="selected">
          <h2>管理对话</h2>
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
          <h2>{{ editingProject ? '项目设置' : '新建项目' }}</h2>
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
          v-if="error"
          role="alert"
        >
          {{ error }}
        </p>
        <button
          :disabled="saving"
          @click="selected = null; projectForm = false"
        >
          关闭
        </button>
      </section>
    </ChatDialog>
  </section>
</template>

<style scoped lang="scss">
@use '../styles/variables' as *;
.conversation-library {
  max-width: 1000px; margin: auto; padding: 32px 24px;
  &__header, &__filters, &__actions, &__footer, &__footer > div { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
  &__header, &__footer { justify-content: space-between; }
  &__header { margin-bottom: 24px; }
  h1 { margin: 0 0 8px; }
  &__filters { margin-bottom: 20px; }
  &__filters > input { flex: 1; min-width: 180px; }
  &__row { display: flex; align-items: center; gap: 12px; padding: 18px 4px; border-bottom: 1px solid $line; }
  &__row > a { flex: 1; min-width: 0; color: inherit; text-decoration: none; }
  &__row strong, &__row small { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  &__row small { margin-top: 7px; opacity: .65; }
  &__footer { padding-top: 24px; }
  &__dialog { background: $surface; color: $ink; }
  &__dialog label { display: grid; gap: 6px; margin-bottom: 15px; }
  &__dialog button { margin: 5px; }
}
</style>
