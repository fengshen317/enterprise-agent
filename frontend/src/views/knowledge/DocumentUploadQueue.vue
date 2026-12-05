<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { uploadKnowledgeDocument, type KnowledgeBase } from '../../api/knowledge'
import { useAuthStore } from '../../stores/auth'
import DocumentReadersDialog from './DocumentReadersDialog.vue'
import { formatSize } from './knowledgeUi'

interface UploadItem {
  id: string
  file: File
  status: 'pending' | 'uploading' | 'done' | 'failed'
  message?: string
  readers?: string[]
  progress?: number
}

const props = defineProps<{ kb: KnowledgeBase; droppedFiles: File[] }>()
const emit = defineEmits<{ changed: [message: string] }>()
const auth = useAuthStore()
const items = ref<UploadItem[]>([])
const uploadMode = ref<'inherited' | 'restricted'>('inherited')
const choosingReaders = ref(false)
const uploading = ref(false)
const pending = computed(() => items.value.filter(item => item.status === 'pending'))
const states = { pending: '待上传', uploading: '正在上传', done: '已上传', failed: '上传失败' }
let alive = true

function appendFiles(files: File[]): void {
  const next = files.map(file => ({ id: crypto.randomUUID(), file, status: 'pending' as const }))
  items.value.push(...next)
}

function chooseFiles(event: Event): void {
  const input = event.target as HTMLInputElement
  appendFiles(Array.from(input.files ?? []))
  input.value = ''
}

function remove(id: string): void {
  items.value = items.value.filter(item => item.id !== id)
}

function start(): void {
  if (props.kb.visibility === 'workspace' && uploadMode.value === 'restricted') choosingReaders.value = true
  else void uploadPending()
}

function uploadPending(readers?: string[]): Promise<void> {
  choosingReaders.value = false
  // 重试沿用该文件提交时的读者名单，避免队列的当前选择意外放宽文件权限。
  pending.value.forEach(item => { item.readers = readers })
  return upload(pending.value)
}

async function upload(batch: UploadItem[]): Promise<void> {
  if (uploading.value || !batch.length || props.kb.status !== 'ready') return
  uploading.value = true
  let failed = 0
  for (const item of batch) {
    if (!alive) return
    item.status = 'uploading'
    item.message = undefined
    item.progress = undefined
    try {
      await uploadKnowledgeDocument(props.kb.id, item.file, item.readers, {
        idempotencyKey: props.kb.engine === 'native' ? item.id : undefined,
        onProgress: value => { item.progress = value },
      })
      item.status = 'done'
    } catch (value) {
      failed++
      item.status = 'failed'
      item.message = value instanceof Error ? value.message : '上传失败，请重试'
    }
  }
  uploading.value = false
  if (!alive) return
  const succeeded = batch.length - failed
  if (succeeded) emit('changed', failed ? `已上传 ${succeeded} 个文件，${failed} 个文件可重试。` : `已上传 ${succeeded} 个文件。`)
}

watch(() => props.droppedFiles, appendFiles, { immediate: true })
onBeforeUnmount(() => { alive = false })
</script>

<template>
  <section
    class="documents-tab__upload upload-queue"
    aria-label="上传文档"
  >
    <div class="upload-queue__header">
      <label class="upload-queue__files">
        选择文件
        <input
          type="file"
          name="knowledgeFiles"
          aria-label="选择要上传的文档"
          multiple
          :disabled="uploading"
          @change="chooseFiles"
        />
      </label>
      <label v-if="kb.visibility === 'workspace'">
        读取权限
        <select
          v-model="uploadMode"
          :disabled="uploading || choosingReaders"
        >
          <option value="inherited">继承知识库</option>
          <option value="restricted">仅指定成员</option>
        </select>
      </label>
      <button
        class="documents-tab__primary upload-queue__primary"
        type="button"
        :disabled="uploading || !pending.length || kb.status !== 'ready'"
        @click="start"
      >
        {{ uploading ? '上传中…' : kb.visibility === 'workspace' && uploadMode === 'restricted' ? '选择读者并上传' : '上传所选文件' }}
      </button>
    </div>
    <ul
      v-if="items.length"
      class="upload-queue__list"
      aria-label="上传队列"
    >
      <li
        v-for="item in items"
        :key="item.id"
      >
        <div>
          <strong>{{ item.file.name }}</strong>
          <small>{{ formatSize(item.file.size) }}</small>
          <p
            v-if="item.message"
            class="upload-queue__error"
            role="alert"
          >
            {{ item.message }}
          </p>
        </div>
        <span
          :data-status="item.status"
          role="status"
        >{{ states[item.status] }}</span>
        <progress
          v-if="item.status === 'uploading'"
          :aria-label="item.file.name + '上传进度'"
          :value="item.progress"
          max="1"
        />
        <div class="upload-queue__actions">
          <button
            v-if="item.status === 'failed'"
            type="button"
            :disabled="uploading || kb.status !== 'ready'"
            :aria-label="'重试上传 ' + item.file.name"
            @click="upload([item])"
          >
            重试
          </button>
          <button
            v-if="item.status !== 'uploading'"
            type="button"
            :disabled="uploading || choosingReaders"
            :aria-label="'移出队列 ' + item.file.name"
            @click="remove(item.id)"
          >
            移出
          </button>
        </div>
      </li>
    </ul>
    <p
      v-else
      class="upload-queue__hint"
    >
      也可以将文件拖到文档区。
    </p>
    <DocumentReadersDialog
      v-if="choosingReaders"
      :kb-id="kb.id"
      :current-user-id="auth.session?.user.id ?? ''"
      @close="choosingReaders = false"
      @selected="uploadPending"
    />
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
@use '../../styles/knowledge';

.upload-queue {
  margin-bottom: 12px;
  padding: 14px;
  border: 1px dashed $green;
  border-radius: $panel-radius;
  background: $hero-glow;
  &__header { display: flex; flex-wrap: wrap; align-items: end; gap: 10px; }
  &__header label { display: grid; gap: 5px; min-width: 0; color: $green; font-size: 12px; }
  &__files input { width: 100%; max-width: 265px; font-size: 12px; color: $ink; }
  &__header select { min-height: 34px; max-width: 100%; padding: 6px 9px; border: 1px solid $line; border-radius: $control-radius; background: $surface; color: $ink; font-size: 13px; }
  button { @include knowledge.row-action; }
  &__header &__primary { background: $green; color: $on-green; }
  &__hint { margin-top: 8px; color: $muted; font-size: 12px; }
  &__list { padding: 0; margin: 12px 0 0; list-style: none; }
  &__list li { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; padding: 9px 0; border-top: 1px solid $line; font-size: 13px; }
  &__list li > div:first-child { flex: 1 1 165px; min-width: 0; overflow-wrap: anywhere; }
  &__list small { margin-left: 8px; color: $muted; }
  &__list [data-status] { @include knowledge.state; }
  &__list [data-status='done'] { color: $log-success; background: $log-success-bg; }
  &__list progress { width: 72px; height: 8px; accent-color: $green; }
  &__error { margin-top: 4px; color: $log-error; font-size: 12px; }
  &__actions { display: flex; gap: 5px; }
}
</style>
