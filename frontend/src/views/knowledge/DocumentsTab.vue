<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { ApiError } from '../../api/client'
import {
  deleteKnowledgeDocument,
  listDocumentVersions,
  listKnowledgeDocumentPage,
  type KnowledgeBase,
  type KnowledgeDocument,
} from '../../api/knowledge'
import DocumentChunksDialog from './DocumentChunksDialog.vue'
import DocumentPreview from './DocumentPreview.vue'
import DocumentReadersDialog from './DocumentReadersDialog.vue'
import DocumentUploadQueue from './DocumentUploadQueue.vue'
import ReparseDialog from './ReparseDialog.vue'
import { useAuthStore } from '../../stores/auth'
import { contentReadOnly, errorLabel, formatSize, progressLabel, statusLabel, timeLabel } from './knowledgeUi'

const props = defineProps<{ kb: KnowledgeBase }>()
const emit = defineEmits<{ changed: [] }>()
const auth = useAuthStore()
const canWrite = computed(() => props.kb.can_manage && !contentReadOnly(props.kb.migration_phase))
const currentUserId = computed(() => auth.session?.user.id ?? '')
const documents = ref<KnowledgeDocument[]>([])
const total = ref(0)
const fileTypes = ref<string[]>([])
const states = ref<string[]>([])
const active = ref(false)
const loading = ref(false)
const error = ref('')
const notice = ref('')
const rowBusy = ref('')
const confirmDelete = ref('')
const chunkDoc = ref<KnowledgeDocument | null>(null)
const reparseDoc = ref<KnowledgeDocument | null>(null)
const editingReaders = ref<KnowledgeDocument>()
const selected = ref<KnowledgeDocument>()
const selectedId = computed(() => selected.value && documentSeries(selected.value))
const previewSection = ref<'original' | 'versions'>('original')
const openVersionUpload = ref(false)
const previewRevision = ref(0)
const searchInput = ref<HTMLInputElement>()
const uploadOpen = ref(false)
const uploadStarted = ref(false)
const droppedFiles = ref<File[]>([])
const search = ref('')
const query = ref('')
const fileType = ref('')
const state = ref('')
const page = ref(1)
const PAGE_SIZE = 20
const POLL_MS = 5000
const SEARCH_DELAY_MS = 200
const ACTIVE = new Set(['uploading', 'uploaded', 'configuring', 'parsing'])
let alive = true
let revision = 0
let timer: ReturnType<typeof setTimeout> | undefined
let searchTimer: ReturnType<typeof setTimeout> | undefined
let previewTrigger: HTMLButtonElement | undefined

const pageCount = computed(() => Math.max(1, Math.ceil(total.value / PAGE_SIZE)))
const hasFilters = computed(() => !!(query.value || fileType.value || state.value))

function extension(item: KnowledgeDocument): string {
  const dot = item.name.lastIndexOf('.')
  return dot > 0 && dot < item.name.length - 1 ? item.name.slice(dot + 1).toUpperCase() : '其他'
}

function documentSeries(item: KnowledgeDocument): string {
  return item.version_root_id || item.id
}

function schedulePoll(): void {
  clearTimeout(timer)
  if (alive && active.value) timer = setTimeout(() => { void load(true) }, POLL_MS)
}

async function refreshPreview(rows: KnowledgeDocument[], token: number): Promise<void> {
  const openDocument = selected.value
  if (!openDocument) return
  const row = rows.find(item => documentSeries(item) === documentSeries(openDocument))
  if (row) {
    selected.value = row
    return
  }
  // 排序变化后，预览仍应追随通过授权检查的生效版本。
  try {
    const versions = await listDocumentVersions(openDocument.id)
    if (!alive || token !== revision || selected.value !== openDocument) return
    const current = versions.find(item => item.is_current && !['deleting', 'delete_failed'].includes(item.status))
    if (current) selected.value = current
    else void closePreview()
  } catch (value) {
    if (alive && token === revision && selected.value === openDocument && value instanceof ApiError
      && (value.status === 403 || value.status === 404)) void closePreview()
  }
}

async function load(refresh = false): Promise<void> {
  clearTimeout(timer)
  const token = ++revision
  loading.value = true
  error.value = ''
  try {
    const result = await listKnowledgeDocumentPage(props.kb.id, {
      q: query.value, fileType: fileType.value, status: state.value,
      offset: (page.value - 1) * PAGE_SIZE, limit: PAGE_SIZE,
      refresh: refresh && props.kb.engine !== 'native',
    })
    if (!alive || token !== revision) return
    total.value = result.total
    fileTypes.value = result.file_types
    states.value = result.statuses
    active.value = result.has_pending
    if (page.value > pageCount.value) {
      page.value = pageCount.value
      return
    }
    documents.value = result.items
    void refreshPreview(result.items, token)
  } catch (value) {
    if (alive && token === revision) error.value = value instanceof Error ? value.message : '无法读取文档列表'
  } finally {
    if (alive && token === revision) {
      loading.value = false
      schedulePoll()
    }
  }
}

function openUpload(): void {
  uploadOpen.value = true
  uploadStarted.value = true
}

function allowFileDrop(event: DragEvent): void {
  if (canWrite.value && event.dataTransfer?.types.includes('Files')) event.preventDefault()
}

function dropFiles(event: DragEvent): void {
  if (!canWrite.value || !event.dataTransfer?.files.length) return
  event.preventDefault()
  droppedFiles.value = Array.from(event.dataTransfer.files)
  openUpload()
}

function afterUpload(message: string): void {
  notice.value = message
  void load(true)
  emit('changed')
}

async function afterReadersChanged(): Promise<void> {
  editingReaders.value = undefined
  notice.value = '读取权限已更新。'
  await load()
  emit('changed')
}

function preview(item: KnowledgeDocument, event: MouseEvent, uploadVersion = false): void {
  previewTrigger = event.currentTarget as HTMLButtonElement
  selected.value = item
  previewSection.value = uploadVersion ? 'versions' : 'original'
  openVersionUpload.value = uploadVersion
  previewRevision.value++
}

async function closePreview(): Promise<void> {
  selected.value = undefined
  await nextTick()
  const target = previewTrigger?.isConnected ? previewTrigger : searchInput.value
  target?.focus({ preventScroll: true })
  previewTrigger = undefined
}

async function remove(item: KnowledgeDocument): Promise<void> {
  if (rowBusy.value) return
  if (confirmDelete.value !== item.id) {
    confirmDelete.value = item.id
    return
  }
  rowBusy.value = item.id
  error.value = ''
  notice.value = ''
  try {
    await deleteKnowledgeDocument(item.id)
    if (!alive) return
    notice.value = '文档已删除。'
    confirmDelete.value = ''
    if (selectedId.value === documentSeries(item)) void closePreview()
    await load()
    emit('changed')
  } catch (value) {
    if (alive) error.value = value instanceof Error ? value.message : '删除失败'
  } finally {
    rowBusy.value = ''
  }
}

function resetDeleteConfirmation(event: Event, itemId: string): void {
  if (!(event.currentTarget as HTMLDetailsElement).open && confirmDelete.value === itemId) confirmDelete.value = ''
}

async function afterReparse(): Promise<void> {
  reparseDoc.value = null
  notice.value = '已重新触发解析。'
  await load()
  emit('changed')
}

watch(search, value => {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => { query.value = value.trim() }, SEARCH_DELAY_MS)
})
watch([query, fileType, state, page], ([q, type, status, current], [oldQ, oldType, oldStatus]) => {
  if (selected.value) void closePreview()
  documents.value = []
  if ((q !== oldQ || type !== oldType || status !== oldStatus) && current !== 1) {
    page.value = 1
    return
  }
  void load()
})
void load(true)
onBeforeUnmount(() => {
  alive = false
  revision++
  clearTimeout(timer)
  clearTimeout(searchTimer)
})
</script>

<template>
  <section
    class="documents-tab"
    aria-label="文档"
    @dragover="allowFileDrop"
    @drop="dropFiles"
  >
    <div class="documents-tab__toolbar">
      <input
        ref="searchInput"
        v-model="search"
        maxlength="255"
        class="documents-tab__search"
        aria-label="搜索当前库"
        type="search"
        placeholder="按文件名搜索"
      />
      <select
        v-model="fileType"
        aria-label="文档类型"
      >
        <option value="">
          全部类型
        </option>
        <option
          v-for="value in fileTypes"
          :key="value"
          :value="value"
        >
          {{ value }}
        </option>
      </select>
      <select
        v-model="state"
        aria-label="文档状态"
      >
        <option value="">
          全部状态
        </option>
        <option
          v-for="value in states"
          :key="value"
          :value="value"
        >
          {{ statusLabel(value) }}
        </option>
      </select>
      <button
        class="documents-tab__refresh"
        type="button"
        :disabled="loading"
        @click="load(true)"
      >
        刷新
      </button>
      <button
        v-if="canWrite"
        class="documents-tab__upload-toggle"
        type="button"
        :disabled="kb.status !== 'ready'"
        :aria-expanded="uploadOpen"
        @click="uploadOpen ? uploadOpen = false : openUpload()"
      >
        {{ uploadOpen ? '收起上传' : '＋ 上传文档' }}
      </button>
    </div>
    <p
      v-if="error"
      class="documents-tab__error"
      role="alert"
    >
      {{ error }}
    </p>
    <p
      v-if="notice"
      class="documents-tab__notice"
      role="status"
    >
      {{ notice }}
    </p>
    <DocumentUploadQueue
      v-if="canWrite && uploadStarted"
      v-show="uploadOpen"
      :kb="kb"
      :dropped-files="droppedFiles"
      @changed="afterUpload"
    />
    <div
      class="documents-tab__body"
      :class="{ 'documents-tab__body--preview': selected }"
    >
      <div
        class="documents-tab__table-wrap"
        :aria-busy="loading"
      >
        <table
          class="documents-tab__table"
          aria-label="可读文档"
          role="table"
        >
          <thead role="rowgroup">
            <tr role="row">
              <th scope="col">
                文档名
              </th>
              <th scope="col">
                当前版
              </th>
              <th scope="col">
                更新时间
              </th>
              <th scope="col">
                状态
              </th>
              <th
                v-if="kb.can_manage"
                scope="col"
              >
                操作
              </th>
            </tr>
          </thead>
          <tbody role="rowgroup">
            <tr
              v-for="item in documents"
              :key="documentSeries(item)"
              :class="{ 'documents-tab__selected': selectedId === documentSeries(item) }"
              role="row"
            >
              <td
                class="documents-tab__row-title"
                role="cell"
              >
                <div class="documents-tab__file">
                  <span
                    class="documents-tab__file-mark"
                    aria-hidden="true"
                  >{{ extension(item) }}</span>
                  <div>
                    <button
                      type="button"
                      class="documents-tab__name"
                      :aria-expanded="selectedId === documentSeries(item)"
                      @click="preview(item, $event)"
                    >
                      {{ item.name }}
                    </button>
                    <small>{{ formatSize(item.size) }}{{ item.restricted ? ' · 仅指定成员' : '' }}</small>
                  </div>
                </div>
              </td>
              <td
                class="documents-tab__version"
                role="cell"
              >
                <span
                  class="documents-tab__mobile-label"
                  aria-hidden="true"
                >当前版</span>
                {{ item.version_number ? 'V' + item.version_number : '—' }}
              </td>
              <td
                class="documents-tab__date"
                role="cell"
              >
                <span
                  class="documents-tab__mobile-label"
                  aria-hidden="true"
                >更新时间</span>
                <time :datetime="item.updated_at">{{ timeLabel(item.updated_at) }}</time>
              </td>
              <td
                class="documents-tab__row-status"
                role="cell"
              >
                <span
                  class="documents-tab__state"
                  :data-status="item.status"
                >{{ statusLabel(item.status) }}</span>
                <progress
                  v-if="ACTIVE.has(item.status)"
                  :aria-label="item.name + '解析进度'"
                  :value="parseInt(progressLabel(item.progress), 10)"
                  max="100"
                />
                <small
                  v-if="item.error_message || item.error_code"
                  class="documents-tab__issue"
                >
                  {{ item.error_message || errorLabel(item.error_code) }}
                </small>
                <small v-else-if="item.status === 'ready' && item.searchable === false">尚未建立索引</small>
              </td>
              <td
                v-if="kb.can_manage"
                class="documents-tab__row-actions"
                role="cell"
              >
                <details
                  class="documents-tab__more"
                  @toggle="resetDeleteConfirmation($event, item.id)"
                >
                  <summary :aria-label="'更多操作：' + item.name">
                    更多
                  </summary>
                  <div class="documents-tab__more-actions">
                    <button
                      v-if="kb.engine === 'native' && canWrite"
                      type="button"
                      @click="preview(item, $event, true)"
                    >
                      上传新版
                    </button>
                    <button
                      v-if="item.restricted"
                      type="button"
                      @click="editingReaders = item"
                    >
                      读取权限
                    </button>
                    <button
                      type="button"
                      @click="chunkDoc = item"
                    >
                      查看分块
                    </button>
                    <button
                      v-if="canWrite"
                      type="button"
                      :disabled="!!rowBusy"
                      @click="reparseDoc = item"
                    >
                      重新解析
                    </button>
                    <button
                      v-if="canWrite"
                      class="documents-tab__delete"
                      type="button"
                      :disabled="!!rowBusy"
                      @click="remove(item)"
                    >
                      {{ confirmDelete === item.id ? '确认删除' : '删除' }}
                    </button>
                  </div>
                </details>
              </td>
            </tr>
          </tbody>
        </table>
        <p
          v-if="!documents.length"
          class="documents-tab__empty"
          role="status"
        >
          {{ loading ? '正在读取文档…' : error ? '文档列表暂未加载成功。' : hasFilters ? '没有符合条件的文档。' : '还没有文档。' }}
        </p>
        <footer
          v-if="documents.length"
          class="documents-tab__pagination"
        >
          <span role="status">{{ total }} 份文档</span>
          <nav
            v-if="pageCount > 1"
            aria-label="文档分页"
          >
            <button
              type="button"
              :disabled="page === 1"
              @click="page--"
            >
              上一页
            </button>
            <span>{{ page }} / {{ pageCount }}</span>
            <button
              type="button"
              :disabled="page === pageCount"
              @click="page++"
            >
              下一页
            </button>
          </nav>
        </footer>
      </div>
      <DocumentPreview
        v-if="selected"
        :key="previewRevision"
        :document="selected"
        :kb="kb"
        :initial-section="previewSection"
        :open-version-upload="openVersionUpload"
        @close="closePreview"
        @published="afterUpload"
      />
    </div>
    <DocumentReadersDialog
      v-if="editingReaders"
      :kb-id="kb.id"
      :document="editingReaders"
      :current-user-id="currentUserId"
      @close="editingReaders = undefined"
      @saved="afterReadersChanged"
    />
    <DocumentChunksDialog
      v-if="chunkDoc"
      :document="chunkDoc"
      @close="chunkDoc = null"
    />
    <ReparseDialog
      v-if="reparseDoc"
      :kb="kb"
      :document="reparseDoc"
      @close="reparseDoc = null"
      @done="afterReparse"
    />
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
@use '../../styles/knowledge';

.documents-tab {
  &__toolbar {
    display: flex; flex-wrap: wrap; align-items: center; gap: 7px; margin-bottom: 12px;
    button { @include knowledge.row-action; }
    input, select { min-height: 34px; max-width: 100%; padding: 6px 9px; border: 1px solid $line; border-radius: $control-radius; background: $surface; color: $ink; font-size: 13px; }
  }
  &__search { flex: 1 1 190px; min-width: 0; }
  &__toolbar &__upload-toggle { background: $green; color: $on-green; padding-inline: 12px; &:hover { background: $green-hover; } }
  &__table-wrap { @include knowledge.desktop-surface; min-width: 0; }
  &__table {
    @include knowledge.table(10px 9px);
    th:first-child { width: 40%; border-top-left-radius: $panel-radius; }
    th:last-child { border-top-right-radius: $panel-radius; }
    th:nth-child(2) { width: 11%; }
    th:nth-child(3) { width: 18%; }
    th:nth-child(5) { width: 72px; }
    th, td { vertical-align: middle; }
    tbody tr:hover, tbody tr:focus-within { background: $paper; }
  }
  &__table &__selected, &__table &__selected:hover, &__table &__selected:focus-within { background: $selection; }
  &__file { display: flex; align-items: center; gap: 8px; }
  &__file-mark {
    flex: none; display: grid; place-items: center; width: 35px; height: 41px; padding: 2px;
    overflow: hidden; border: 1px solid $line; border-radius: 3px 8px 3px 3px;
    background: $hero-glow; color: $green; font: 600 9px/1 $log-mono;
  }
  &__name {
    display: block; padding: 0; border: 0; background: none; color: $ink; text-align: start;
    font: inherit; font-weight: 650; overflow-wrap: anywhere;
    &:hover { color: $green; text-decoration: underline; text-underline-offset: 3px; }
  }
  &__version, &__date { color: $muted; font-variant-numeric: tabular-nums; }
  &__state { @include knowledge.state; }
  &__issue { color: $log-error !important; }
  progress { display: block; width: 100%; max-width: 90px; height: 7px; margin-top: 6px; accent-color: $green; }
  &__more { @include knowledge.disclosure; position: relative; white-space: nowrap; }
  &__more-actions {
    position: absolute; z-index: 2; top: calc(100% + 3px); right: 0; min-width: 103px; padding: 5px;
    display: grid; gap: 4px; border: 1px solid $line; border-radius: $control-radius; background: $surface;
    box-shadow: 0 5px 15px rgba($ink, .12);
    button { @include knowledge.row-action; }
  }
  &__more-actions &__delete { color: $log-error; }
  &__error, &__notice { padding: 10px 13px; border-radius: $control-radius; font-size: 13px; line-height: 1.6; margin-bottom: 12px; }
  &__error { background: $log-error-bg; color: $log-error; }
  &__notice { background: $selection; color: $green; }
  &__empty { padding: 28px 14px; color: $muted; font-size: 13px; }
  &__pagination {
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px;
    padding: 10px 12px; border-top: 1px solid $line; color: $muted; font-size: 12px;
    nav { display: flex; align-items: center; gap: 8px; }
    button { @include knowledge.row-action; }
  }
  &__mobile-label { display: none; }
}
@media (min-width: 1161px) {
  .documents-tab__body--preview { display: grid; grid-template-columns: minmax(0, 1.3fr) minmax(0, 1fr); align-items: start; gap: 12px; }
  .documents-tab__body--preview .documents-tab__file-mark { display: none; }
  .documents-tab__body--preview .documents-tab__table th:first-child { width: 35%; }
}
@media (max-width: $knowledge-stack-width) {
  .documents-tab {
    &__toolbar input, &__toolbar select { min-height: 44px; }
    &__table { @include knowledge.stacked-table; }
    &__row-title { grid-column: 1 / -1; }
    &__row-actions { justify-self: end; }
    &__mobile-label { display: inline; margin-right: 5px; color: $ink; font-size: 12px; }
    &__name { min-height: 32px; }
  }
}
</style>
