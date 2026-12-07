<script setup lang="ts">
import { ref, watch } from 'vue'
import { uploadDocumentVersion, uploadKnowledgeDocument, type KnowledgeDocument } from '../../api/knowledge'
import DocumentReadersDialog from '../knowledge/DocumentReadersDialog.vue'
import ControlDialog from './ControlDialog.vue'

const props = defineProps<{ kbId: string; parent?: KnowledgeDocument; accessUserId?: string; folderId?: string | null }>()
const emit = defineEmits<{ close: []; uploaded: [document: KnowledgeDocument] }>()
const file = ref<File>()
const summary = ref('')
const busy = ref(false)
const progress = ref(0)
const error = ref('')
const readers = ref<string[]>()
const selectingReaders = ref(false)
let uploadId: string | undefined

watch([file, summary, readers], () => { uploadId = undefined })

function selectReaders(selected: string[]): void {
  readers.value = selected
  selectingReaders.value = false
}

async function upload(): Promise<void> {
  if (!file.value || busy.value) return
  if (props.parent && !summary.value.trim()) {
    error.value = '请填写变更说明。'
    return
  }
  busy.value = true
  progress.value = 0
  error.value = ''
  try {
    uploadId ||= crypto.randomUUID()
    const options = { idempotencyKey: uploadId, onProgress: (fraction: number) => { progress.value = fraction } }
    const uploaded = props.parent
      ? await uploadDocumentVersion(props.parent.id, file.value, summary.value.trim(), options)
      : await uploadKnowledgeDocument(props.kbId, file.value, readers.value, options, props.folderId)
    emit('uploaded', uploaded)
  } catch (value) {
    error.value = value instanceof Error ? value.message : '文件上传失败'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <ControlDialog
    :title="parent ? '上传新版' : '上传入库'"
    :busy="busy"
    @close="emit('close')"
  >
    <form
      class="document-control__form"
      @submit.prevent="upload"
    >
      <p
        v-if="parent"
        class="document-control__muted"
      >
        修订 {{ parent.name }}
      </p>
      <label>{{ parent ? '新版文件' : '入库文件' }}
        <input
          type="file"
          required
          :disabled="busy"
          @change="file = ($event.target as HTMLInputElement).files?.[0]"
        />
      </label>
      <fieldset
        v-if="!parent && accessUserId"
        class="document-control__members"
      >
        <legend>读取范围</legend>
        <p class="document-control__muted">
          {{ readers ? `仅指定的 ${readers.length} 位成员可读` : '继承知识库权限' }}
        </p>
        <div class="document-control__actions">
          <button
            type="button"
            :disabled="busy"
            @click="selectingReaders = true"
          >
            {{ readers ? '调整指定读者' : '指定读者' }}
          </button>
          <button
            v-if="readers"
            type="button"
            :disabled="busy"
            @click="readers = undefined"
          >
            恢复库权限
          </button>
        </div>
      </fieldset>
      <label v-if="parent">变更说明
        <textarea
          v-model="summary"
          rows="3"
          maxlength="1000"
          required
          :disabled="busy"
        />
      </label>
      <p class="document-control__muted">
        原件作为草稿保存，解析完成后可提交审批。
      </p>
      <progress
        v-if="busy"
        max="1"
        :value="progress"
        aria-label="上传进度"
      />
      <p
        v-if="error"
        class="document-control__error"
        role="alert"
      >
        {{ error }}
      </p>
      <div class="document-control__actions">
        <button
          type="submit"
          class="document-control__primary"
          :disabled="busy || !file"
        >
          {{ busy ? '正在上传…' : '上传并保存草稿' }}
        </button>
      </div>
    </form>
  </ControlDialog>
  <DocumentReadersDialog
    v-if="accessUserId && selectingReaders"
    :kb-id="kbId"
    :current-user-id="accessUserId"
    :initial-readers="readers"
    selection-label="确认名单"
    @close="selectingReaders = false"
    @selected="selectReaders"
  />
</template>
