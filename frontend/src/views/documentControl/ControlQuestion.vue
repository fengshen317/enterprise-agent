<script setup lang="ts">
import { computed, onBeforeUnmount, ref, useId } from 'vue'
import { RouterLink } from 'vue-router'
import { askControlledLibrary, type ControlledAnswer } from '../../api/documentControl'
import MarkdownBody from '../../components/MarkdownBody.vue'
import { documentSourceRoute, knowledgeLocation } from '../../utils/knowledgeLocation'
import ControlDialog from './ControlDialog.vue'

const props = defineProps<{ kbId: string; libraryName: string }>()
const emit = defineEmits<{ close: [] }>()
const question = ref('')
const response = ref<ControlledAnswer>()
const sources = computed(() => response.value?.sources.map(item => ({ ...item, location: knowledgeLocation(item.positions) })) ?? [])
const indices = computed(() => sources.value.map((_source, index) => index + 1))
const sourceListId = useId()
const loading = ref(false)
const error = ref('')
let alive = true

async function ask(): Promise<void> {
  if (loading.value || !question.value.trim()) return
  loading.value = true
  error.value = ''
  response.value = undefined
  try {
    const answer = await askControlledLibrary(props.kbId, question.value.trim())
    if (alive) response.value = answer
  } catch (value) {
    if (alive) error.value = value instanceof Error ? value.message : '暂时无法完成问答'
  } finally {
    loading.value = false
  }
}

function focusSource(index: number): void {
  document.getElementById(`${sourceListId}-${index}`)?.focus()
}

onBeforeUnmount(() => { alive = false })
</script>

<template>
  <ControlDialog
    title="在此库提问"
    @close="emit('close')"
  >
    <form
      class="document-control__form"
      @submit.prevent="ask"
    >
      <p class="document-control__muted">
        查询范围为 {{ libraryName }} 中你可查阅的现行文件。
      </p>
      <label>你的问题
        <textarea
          v-model="question"
          rows="3"
          maxlength="2000"
          placeholder="例如，来料验收需要哪些记录？"
          required
          :disabled="loading"
        />
      </label>
      <div class="document-control__actions">
        <button
          type="submit"
          class="document-control__primary"
          :disabled="loading || !question.trim()"
        >
          {{ loading ? '正在检索并回答…' : '提问' }}
        </button>
      </div>
    </form>
    <p
      v-if="error"
      class="document-control__error"
      role="alert"
    >
      {{ error }}
    </p>
    <section
      v-if="response"
      class="document-control__answer"
      aria-live="polite"
    >
      <h3>{{ response.mode === 'extractive' ? '检索到的原文' : '回答' }}</h3>
      <MarkdownBody
        v-if="response.mode !== 'extractive'"
        :content="response.answer"
        :citation-indices="indices"
        @cite="focusSource"
      />
      <template v-if="sources.length">
        <h3 v-if="response.mode !== 'extractive'">
          引用来源
        </h3>
        <ol class="document-control__source-list">
          <li
            v-for="(source, index) in sources"
            :key="`${source.document_id}:${index}`"
          >
            <RouterLink
              :id="`${sourceListId}-${index + 1}`"
              :to="documentSourceRoute(source.document_id, source.location.page)"
            >
              {{ source.document_name }} · V{{ source.version_number }}<template v-if="source.location.label">
                · {{ source.location.label }}
              </template>
            </RouterLink>
            <p>{{ source.content }}</p>
          </li>
        </ol>
      </template>
    </section>
  </ControlDialog>
</template>
