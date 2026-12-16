<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ApiError } from '../../api/client'
import { confirmingWrite } from '../../api/documentWrites'
import { useDocumentRecovery } from './useDocumentRecovery'
import {
  activateDocumentVersion,
  getDocumentVersionDiff,
  listDocumentVersions,
  parseKnowledgeDocument,
  uploadDocumentVersion,
  type DocumentVersionDiff,
  type KnowledgeDocument,
} from '../../api/knowledge'
import { errorLabel, statusLabel, timeLabel } from './knowledgeUi'

const props = defineProps<{ document: KnowledgeDocument; canManage: boolean; openUpload: boolean }>()
const emit = defineEmits<{ view: [version: KnowledgeDocument]; published: [message: string] }>()
const versions = ref<KnowledgeDocument[]>([])
const selected = ref<KnowledgeDocument>()
const diff = ref<DocumentVersionDiff>()
const error = ref('')
const notice = ref('')
const { pending, track, stop } = useDocumentRecovery()
const diffError = ref('')
const loading = ref(false)
const comparing = ref(false)
const saving = ref(false)
const showUpload = ref(props.openUpload)
const input = ref<HTMLInputElement>()
const file = ref<File>()
const summary = ref('')
let uploadId: string | undefined
const current = computed(() => versions.value.find(version => version.is_current))
const activeStatuses = new Set(['uploading', 'uploaded', 'configuring', 'parsing'])
const refreshDelay = 5000
let refreshTimer: ReturnType<typeof setTimeout> | undefined
let alive = true
let loadRevision = 0
let diffRevision = 0

function label(version: KnowledgeDocument): string {
  return version.version_number ? 'V' + version.version_number : version.name
}

function resetComparison(): void {
  diffRevision++
  selected.value = undefined
  diff.value = undefined
  diffError.value = ''
  comparing.value = false
}

async function retryIndex(version: KnowledgeDocument): Promise<void> {
  if (!props.canManage || saving.value || version.original_available === false) return
  const id = props.document.id
  stop()
  saving.value = true
  error.value = ''
  notice.value = ''
  function accepted(): void {
    if (!alive || props.document.id !== id) return
    resetComparison()
    notice.value = `${label(version)} 已提交重新解析。`
    void load()
  }
  try {
    await parseKnowledgeDocument(version.id)
    accepted()
  } catch (value) {
    if (alive && props.document.id === id && !track(value, accepted, message => { error.value = message })) {
      error.value = value instanceof Error ? value.message : '无法重新解析此版本'
    }
  } finally {
    saving.value = false
  }
}

async function load(clearError = true): Promise<void> {
  clearTimeout(refreshTimer)
  const revision = ++loadRevision
  loading.value = true
  if (clearError) error.value = ''
  try {
    const rows = await listDocumentVersions(props.document.version_root_id || props.document.id)
    if (!alive || revision !== loadRevision) return
    const previousId = current.value?.id
    versions.value = rows.sort((first, second) => (second.version_number ?? 0) - (first.version_number ?? 0))
    if (previousId && current.value?.id !== previousId) resetComparison()
  } catch (value) {
    if (alive && revision === loadRevision) error.value = value instanceof Error ? value.message : '无法读取版本记录'
  } finally {
    if (alive && revision === loadRevision) {
      loading.value = false
      if (versions.value.some(item => activeStatuses.has(item.status))) refreshTimer = setTimeout(() => { void load(false) }, refreshDelay)
    }
  }
}

async function upload(): Promise<void> {
  if (!props.canManage || saving.value || !file.value) return
  saving.value = true
  error.value = ''
  notice.value = ''
  try {
    uploadId ||= crypto.randomUUID()
    const created = await uploadDocumentVersion(props.document.id, file.value, summary.value.trim(), { idempotencyKey: uploadId })
    if (!alive) return
    file.value = undefined
    summary.value = ''
    uploadId = undefined
    if (input.value) input.value.value = ''
    showUpload.value = false
    notice.value = `${label(created)} 已上传，解析完成后可核对并发布。`
    await load()
  } catch (value) {
    if (alive) error.value = value instanceof Error ? value.message : '无法上传新版'
  } finally {
    saving.value = false
  }
}

async function compare(version: KnowledgeDocument): Promise<void> {
  const against = current.value
  if (!against || version.id === against.id) return
  const revision = ++diffRevision
  selected.value = version
  comparing.value = true
  diff.value = undefined
  diffError.value = ''
  try {
    const result = await getDocumentVersionDiff(version.id, against.id)
    if (alive && revision === diffRevision) diff.value = result
  } catch (value) {
    if (alive && revision === diffRevision) diffError.value = value instanceof Error ? value.message : '无法读取正文差异'
  } finally {
    if (alive && revision === diffRevision) comparing.value = false
  }
}

async function publish(): Promise<void> {
  const version = selected.value
  const against = current.value
  if (!props.canManage || saving.value || comparing.value || !against || !version || version.status !== 'ready') return
  const rollback = !!version.published_at
  saving.value = true
  error.value = ''
  notice.value = ''
  try {
    const published = await activateDocumentVersion(version.id, against.id)
    if (!alive) return
    resetComparison()
    notice.value = rollback ? `已回退到 ${label(published)}。` : `${label(published)} 已发布。`
    emit('published', notice.value)
    await load()
  } catch (value) {
    if (!alive) return
    if (value instanceof ApiError && value.status === 409) {
      resetComparison()
      error.value = '当前版本已变更。请核对新的正文差异后再提交。'
      await load(false)
    } else error.value = value instanceof Error ? value.message : '无法切换当前版本'
  } finally {
    saving.value = false
  }
}

function diffKind(line: string): string {
  if (line.startsWith('+++') || line.startsWith('---') || line.startsWith('@@')) return 'heading'
  if (line.startsWith('+')) return 'added'
  if (line.startsWith('-')) return 'removed'
  return 'context'
}

watch(() => props.document.id, () => { stop(); void load() }, { immediate: true })
watch([file, summary], () => { uploadId = undefined })
onBeforeUnmount(() => { alive = false; clearTimeout(refreshTimer) })
</script>

<template>
  <section
    class="version-history"
    aria-label="版本记录"
    :aria-busy="loading"
  >
    <div class="version-history__actions">
      <button
        type="button"
        :disabled="loading || saving"
        @click="load()"
      >
        刷新
      </button>
      <button
        v-if="canManage"
        type="button"
        :aria-expanded="showUpload"
        :disabled="saving"
        @click="showUpload = !showUpload"
      >
        {{ showUpload ? '收起上传' : '上传新版' }}
      </button>
    </div>
    <p
      v-if="error"
      class="version-history__error"
      role="alert"
    >
      {{ error }}
    </p>
    <p
      v-if="pending || notice"
      class="version-history__notice"
      role="status"
    >
      {{ pending || notice }}
    </p>
    <form
      v-if="showUpload && canManage"
      class="version-history__upload"
      @submit.prevent="upload"
    >
      <label>
        新版文件
        <input
          ref="input"
          type="file"
          required
          :disabled="saving"
          @change="file = ($event.target as HTMLInputElement).files?.[0]"
        />
      </label>
      <label>
        变更说明
        <textarea
          v-model="summary"
          rows="2"
          maxlength="1000"
          :disabled="saving"
        />
      </label>
      <p>新版本沿用该文档的读取权限，发布后用于检索。</p>
      <button
        type="submit"
        :disabled="saving || !file"
      >
        {{ saving ? '上传中…' : '提交新版' }}
      </button>
    </form>
    <section
      v-if="selected"
      class="version-history__review"
      :aria-busy="comparing"
      aria-label="核对正文差异"
    >
      <h3>{{ current && label(current) }} → {{ label(selected) }}</h3>
      <p
        v-if="comparing"
        role="status"
      >
        正在读取正文差异…
      </p>
      <p
        v-else-if="diffError"
        class="version-history__error"
        role="alert"
      >
        {{ diffError }}
      </p>
      <template v-else-if="diff">
        <p
          v-if="diff.truncated"
          class="version-history__warning"
        >
          正文提取或差异显示不完整。请打开原件核对。
        </p>
        <pre v-if="diff.lines.length"><span
v-for="(line, index) in diff.lines"
                                            :key="index"
:data-kind="diffKind(line)"
        >{{ line }}{{ '\n' }}</span></pre>
        <p v-else-if="!diff.truncated">
          已提取的正文没有差异。
        </p>
      </template>
      <div class="version-history__actions">
        <button
          v-if="selected.original_available !== false"
          type="button"
          :disabled="saving"
          @click="emit('view', selected)"
        >
          查看原件
        </button>
        <button
          v-if="canManage && selected.status === 'ready' && current"
          type="button"
          class="version-history__activate"
          :disabled="saving || comparing"
          @click="publish"
        >
          {{ saving ? '正在处理…' : selected.published_at ? '确认回退' : '确认发布' }}
        </button>
        <button
          type="button"
          :disabled="saving"
          @click="resetComparison"
        >
          关闭对比
        </button>
      </div>
    </section>
    <ol
      v-if="versions.length"
      class="version-history__list"
    >
      <li
        v-for="version in versions"
        :key="version.id"
      >
        <header>
          <strong>{{ label(version) }}</strong>
          <span
            v-if="version.is_current"
            class="version-history__current"
          >当前版</span>
          <span v-else>{{ version.published_at ? '历史版' : statusLabel(version.status) }}</span>
        </header>
        <p>
          {{ timeLabel(version.created_at) }}<template v-if="version.uploaded_by_name">
            · {{ version.uploaded_by_name }}
          </template>
        </p>
        <p v-if="version.change_summary">
          {{ version.change_summary }}
        </p>
        <p
          v-if="version.error_message || version.error_code"
          class="version-history__error"
        >
          {{ version.error_message || errorLabel(version.error_code) }}
        </p>
        <div class="version-history__actions">
          <button
            v-if="version.original_available !== false"
            type="button"
            :disabled="saving"
            @click="emit('view', version)"
          >
            看原文
          </button>
          <button
            v-if="current && !version.is_current"
            type="button"
            :disabled="saving"
            @click="compare(version)"
          >
            核对差异
          </button>
          <button
            v-if="canManage && version.status === 'failed' && version.original_available !== false"
            type="button"
            :disabled="saving"
            @click="retryIndex(version)"
          >
            {{ confirmingWrite(version.id) ? '正在核对…' : '重新解析' }}
          </button>
        </div>
      </li>
    </ol>
    <p
      v-else-if="!error"
      role="status"
    >
      {{ loading ? '正在读取版本记录…' : '没有可读取的版本记录。' }}
    </p>
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
@use '../../styles/knowledge';

.version-history {
  min-height: 0;
  max-height: 65dvh;
  flex: 1;
  overflow: auto;
  padding: 12px 14px;
  color: $ink;
  font-size: 13px;

  button { @include knowledge.row-action; }
  p { margin: 5px 0; line-height: 1.6; overflow-wrap: anywhere; }
  &__actions { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
  &__upload, &__review { margin: 12px 0; padding: 12px; border: 1px solid $line; border-radius: $control-radius; background: $paper; }
  &__upload label { display: grid; gap: 6px; margin-bottom: 8px; }
  &__upload input { min-width: 0; max-width: 100%; }
  &__upload textarea { width: 100%; resize: vertical; padding: 6px; border: 1px solid $line; border-radius: $control-radius; font: inherit; }
  &__upload p, &__review p { color: $muted; }
  &__review h3 { margin: 0; font-size: 14px; }
  &__review pre { max-height: 240px; overflow: auto; font: 12px/1.65 $log-mono; white-space: pre-wrap; overflow-wrap: anywhere; }
  &__review pre span { display: block; }
  &__review [data-kind='added'] { color: $log-success; background: $log-success-bg; }
  &__review [data-kind='removed'] { color: $log-error; background: $log-error-bg; }
  &__review [data-kind='heading'] { color: $muted; }
  &__review &__activate { background: $green; color: $on-green; }
  &__list { list-style: none; margin: 11px 0 0; padding: 0; }
  &__list li { padding: 11px 0; border-top: 1px solid $line; }
  &__list header { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
  &__list header span { font-size: 12px; color: $muted; }
  &__list header &__current { color: $green; background: $selection; border-radius: 4px; padding: 2px 5px; }
  &__list p { color: $muted; }
  &__error { color: $log-error !important; }
  &__notice { color: $log-success; }
  &__warning { color: $log-warning !important; }
}
:global(dialog) .version-history { max-height: none; }
</style>
