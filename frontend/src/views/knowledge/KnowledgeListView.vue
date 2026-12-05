<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import {
  createKnowledgeBase,
  deleteKnowledgeBase,
  listAllKnowledgeBases,
  type KnowledgeBase,
  type KnowledgeBaseInput,
  type KnowledgeVisibility,
} from '../../api/knowledge'
import { useAuthStore } from '../../stores/auth'
import ParserFields from './ParserFields.vue'
import {
  defaultParserForm,
  errorLabel,
  settingsFromForm,
  statusLabel,
  timeLabel,
  type ParserForm,
} from './knowledgeUi'

const auth = useAuthStore()
const router = useRouter()
const canManageWorkspace = computed(() => auth.activeWorkspace?.role === 'admin')
const bases = ref<KnowledgeBase[]>([])
const sections = computed(() => [
  { name: '空间共享', rows: bases.value.filter(item => item.visibility === 'workspace') },
  { name: '我的私有', rows: bases.value.filter(item => item.visibility === 'private') },
])
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const notice = ref('')
const showForm = ref(false)
const confirmDelete = ref('')
const rowBusy = ref('')
const name = ref('')
const description = ref('')
const visibility = ref<KnowledgeVisibility>('workspace')
const parserForm = ref<ParserForm>(defaultParserForm())
let alive = true
let revision = 0

function resetForm(): void {
  name.value = ''
  description.value = ''
  visibility.value = canManageWorkspace.value ? 'workspace' : 'private'
  parserForm.value = defaultParserForm()
}

function startCreate(): void {
  showForm.value = !showForm.value
  if (showForm.value) resetForm()
}

function handleError(value: unknown): void {
  error.value = value instanceof Error ? value.message : '操作失败，请重试'
}

async function load(): Promise<void> {
  const token = ++revision
  loading.value = true; error.value = ''
  try {
    const rows = await listAllKnowledgeBases()
    if (alive && token === revision) bases.value = rows.filter(item => !item.control_kind)
  } catch (value) { if (alive && token === revision) handleError(value) }
  finally { if (alive && token === revision) loading.value = false }
}

async function submit(): Promise<void> {
  if (saving.value || !name.value.trim()) {
    if (!name.value.trim()) error.value = '请填写知识库名称'
    return
  }
  saving.value = true; error.value = ''; notice.value = ''
  const input: KnowledgeBaseInput = {
    name: name.value.trim(),
    description: description.value.trim(),
    visibility: visibility.value,
    parser_settings: settingsFromForm(parserForm.value),
    parser_id: parserForm.value.parserId,
    embedding_model: '',
    language: '',
  }
  try {
    const created = await createKnowledgeBase(input)
    if (!alive) return
    await router.push('/knowledge/' + created.id)
  } catch (value) { if (alive) handleError(value) }
  finally { saving.value = false }
}

async function remove(item: KnowledgeBase): Promise<void> {
  if (rowBusy.value) return
  if (confirmDelete.value !== item.id) { confirmDelete.value = item.id; return }
  rowBusy.value = item.id; error.value = ''; notice.value = ''
  try {
    await deleteKnowledgeBase(item.id)
    if (!alive) return
    notice.value = '知识库已删除。'
    confirmDelete.value = ''
    await load()
  } catch (value) { if (alive) handleError(value) }
  finally { rowBusy.value = '' }
}

function resetDeleteConfirmation(event: Event, itemId: string): void {
  if (!(event.currentTarget as HTMLDetailsElement).open && confirmDelete.value === itemId) confirmDelete.value = ''
}

void load()
onBeforeUnmount(() => { alive = false; revision++ })
</script>

<template>
  <section class="knowledge-list">
    <header class="knowledge-list__heading">
      <div>
        <h1>知识库</h1>
      </div><button
        class="knowledge-list__primary"
        type="button"
        :disabled="saving"
        @click="startCreate"
      >
        <span
          v-if="!showForm"
          aria-hidden="true"
        >＋</span>{{ showForm ? '收起表单' : '新建知识库' }}
      </button>
    </header>
    <p
      v-if="error"
      class="knowledge-list__error"
      role="alert"
    >
      {{ error }}
    </p>
    <p
      v-if="notice"
      class="knowledge-list__notice"
      role="status"
    >
      {{ notice }}
    </p>
    <form
      v-if="showForm"
      class="knowledge-list__form"
      @submit.prevent="submit"
    >
      <h2>新建知识库</h2>
      <div class="knowledge-list__fields">
        <label>名称<input
          v-model="name"
          name="knowledgeName"
          maxlength="100"
          required
          :disabled="saving"
          placeholder="例如：公司制度库"
        /></label>
        <label>可见性<select
          v-model="visibility"
          name="knowledgeVisibility"
          :disabled="saving"
        >
          <option
            value="workspace"
            :disabled="!canManageWorkspace"
          >
            空间知识库（管理员创建）
          </option><option value="private">
            私有知识库（仅自己）
          </option>
        </select></label>
      </div>
      <label class="knowledge-list__description-input">描述<textarea
        v-model="description"
        name="knowledgeDescription"
        rows="2"
        maxlength="2000"
        :disabled="saving"
        placeholder="这个知识库用于什么场景"
      /></label>
      <details class="knowledge-list__parser">
        <summary>解析设置</summary>
        <ParserFields
          v-model="parserForm"
          :show-template="true"
        />
      </details>
      <div class="knowledge-list__actions">
        <button
          class="knowledge-list__primary"
          type="submit"
          :disabled="saving || !name.trim()"
        >
          {{ saving ? '创建中…' : '创建并进入详情' }}
        </button><button
          type="button"
          :disabled="saving"
          @click="showForm = false"
        >
          取消
        </button>
      </div>
    </form>
    <section
      class="knowledge-list__card"
      aria-label="知识库列表"
    >
      <div class="knowledge-list__toolbar">
        <div class="knowledge-list__catalog-title">
          <h2>知识库目录</h2>
          <span>{{ bases.length }} 个</span>
        </div>
        <button
          type="button"
          :disabled="loading"
          @click="load"
        >
          刷新
        </button>
      </div>
      <div :aria-busy="loading">
        <section
          v-for="section in sections"
          :key="section.name"
          class="knowledge-list__group"
        >
          <h3>{{ section.name }}</h3>
          <p
            v-if="!section.rows.length && !loading && !error"
            class="knowledge-list__empty"
          >
            暂无知识库
          </p>
          <ul
            v-else
            class="knowledge-list__rows"
          >
            <li
              v-for="item in section.rows"
              :key="item.id"
              class="knowledge-list__row"
            >
              <div class="knowledge-list__identity">
                <RouterLink
                  class="knowledge-list__name"
                  :to="'/knowledge/' + item.id"
                >{{ item.name }}</RouterLink>
                <p>{{ item.document_count }} 份文档</p>
                <p v-if="item.description">
                  {{ item.description }}
                </p>
                <p
                  v-if="item.error_code"
                  role="alert"
                >
                  {{ errorLabel(item.error_code) }}
                </p>
              </div>
              <span
                class="knowledge-list__state"
                :data-status="item.status"
                :title="'更新于 ' + timeLabel(item.updated_at)"
              >{{ statusLabel(item.status) }}</span>
              <details
                v-if="item.can_manage"
                class="knowledge-list__more"
                @toggle="resetDeleteConfirmation($event, item.id)"
              >
                <summary :aria-label="'更多操作：' + item.name">
                  更多
                </summary>
                <button
                  type="button"
                  :disabled="!!rowBusy"
                  @click="remove(item)"
                >
                  {{ confirmDelete === item.id ? '确认删除' : '删除' }}
                </button>
              </details>
            </li>
          </ul>
        </section>
        <p
          v-if="loading && !bases.length"
          class="knowledge-list__empty"
        >
          正在读取知识库…
        </p>
      </div>
    </section>
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
@use '../../styles/knowledge';
.knowledge-list {
  @include page-frame;
  &__heading { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 16px; h1 { @include page-title; margin-bottom: 6px; } }
  &__primary {
    display: inline-flex; align-items: center; gap: 6px;
    background: $green; color: $on-green; border: 0; border-radius: 7px; padding: 11px 17px;
    &:hover:not(:disabled) { background: $ink; }
  }
  &__form, &__card { margin: 22px 0; background: $surface; border: 1px solid $line; border-radius: $panel-radius; overflow: hidden; }
  &__form { padding: 24px; h2 { margin-bottom: 20px; font-size: 17px; font-weight: 500; } }
  &__fields { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; label { color: $green; font-size: 12px; } input, select { display: block; margin-top: 8px; width: 100%; } }
  input, select, textarea { border: 1px solid $line; border-radius: 5px; padding: 9px 11px; background: $paper; color: $ink; font: inherit; font-size: 12px; &:focus { outline: 2px solid $green; outline-offset: 2px; } }
  textarea { display: block; width: 100%; margin-top: 8px; resize: vertical; }
  &__description-input { display: block; margin: 20px 0; color: $green; font-size: 12px; }
  &__actions { display: flex; gap: 10px; margin-top: 20px; button:not(.knowledge-list__primary) { border: 1px solid $line; background: $paper; border-radius: 5px; padding: 10px 16px; color: $green; } }
  &__toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 20px; button { @include knowledge.row-action; } }
  &__catalog-title {
    display: flex; align-items: center; gap: 10px;
    h2 { font-size: 16px; font-weight: 600; }
    span { border-radius: 5px; background: $knowledge-tint; color: $log-success; padding: 3px 7px; font-size: 12px; }
  }
  &__group { padding: 0 20px 16px; h3 { color: $green; font-size: 13px; font-weight: 650; padding: 9px 12px; background: $sidebar; border-radius: $control-radius; } }
  &__rows { list-style: none; margin: 0; padding: 0 12px; }
  &__row { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; border-top: 1px solid $line; padding: 16px 0; }
  &__row:first-child { border-top: 0; }
  &__identity { flex: 1 1 180px; overflow-wrap: anywhere; }
  &__identity p { font-size: 13px; margin: 4px 0 0; color: $muted; }
  &__name { color: $ink; text-decoration: none; font-weight: 650; &:hover { text-decoration: underline; } }
  &__state { @include knowledge.state; }
  &__parser summary { cursor: pointer; color: $green; font-size: 14px; }
  &__more {
    @include knowledge.disclosure;
    button { @include knowledge.row-action; margin-top: 6px; color: $log-error; }
  }
  &__error, &__notice { padding: 12px 16px; border-radius: 5px; font-size: 12px; line-height: 1.8; margin-bottom: 18px; }
  &__error { background: $log-error-bg; color: $log-error; }
  &__notice { background: $selection; color: $green; }
  &__empty { padding: 14px 12px; color: $muted; font-size: 12px; }
}
@media (max-width: 600px) { .knowledge-list__fields { grid-template-columns: 1fr; } }
</style>
