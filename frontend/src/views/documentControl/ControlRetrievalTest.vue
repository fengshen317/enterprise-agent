<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import {
  getKnowledgeAnswerModelOptions,
  retrievalTest,
  saveKnowledgeRetrievalSettings,
  type KnowledgeAnswerModelOption,
  type KnowledgeBase,
  type KnowledgeDocument,
  type RetrievalTestResult,
} from '../../api/knowledge'
import { knowledgeLocation } from '../../utils/knowledgeLocation'

const props = defineProps<{ kb: KnowledgeBase; currentDocuments: KnowledgeDocument[] }>()
function contextLabel(positions: unknown[]): string {
  const first = positions[0] as Record<string, unknown> | undefined
  if (typeof first?.matched_ordinal !== 'number') return ''
  const label = first.context_kind === 'outline' ? '章节摘录' : first.context_kind === 'parent' ? '父块' : '相邻段落'
  return '命中第 ' + (first.matched_ordinal + 1) + ' 块 · ' + label + '共 ' + first.context_count + ' 块'
}
const emit = defineEmits<{ open: [id: string, page?: number] }>()
const query = ref('')
const topK = ref(props.kb.retrieval_top_k ?? 5)
const threshold = ref(props.kb.retrieval_threshold ?? 0.2)
const answerModelProfileId = ref(props.kb.answer_model_profile_id ?? '')
const rerankerModelProfileId = ref(props.kb.inherit_reranker ? 'inherit' : props.kb.reranker_model_profile_id ?? '')
const answerModels = ref<KnowledgeAnswerModelOption[]>([])
const saving = ref(false)
const saved = ref(false)
const result = ref<RetrievalTestResult>()
const loading = ref(false)
const error = ref('')
const versions = computed(() => new Map(props.currentDocuments.map(item => [item.id, item.version_number ?? 1])))
const matches = computed(() => result.value?.chunks.map(item => ({
  ...item,
  version: item.version_number ?? versions.value.get(item.document_id),
  location: knowledgeLocation(item.positions),
  context: contextLabel(item.positions),
})) ?? [])
watch(() => props.kb.id, () => {
  topK.value = props.kb.retrieval_top_k ?? 5
  threshold.value = props.kb.retrieval_threshold ?? 0.2
  answerModelProfileId.value = props.kb.answer_model_profile_id ?? ''
  rerankerModelProfileId.value = props.kb.inherit_reranker ? 'inherit' : props.kb.reranker_model_profile_id ?? ''
})

onMounted(async () => {
  try { answerModels.value = await getKnowledgeAnswerModelOptions() }
  catch (value) { error.value = value instanceof Error ? value.message : '无法加载知识库模型档案' }
})

async function saveDefaults(): Promise<void> {
  if (saving.value || topK.value < 1 || topK.value > 50 || threshold.value < 0 || threshold.value > 1) return
  saving.value = true
  saved.value = false
  error.value = ''
  try {
    await saveKnowledgeRetrievalSettings(
      props.kb.id, topK.value, threshold.value, answerModelProfileId.value || null, rerankerModelProfileId.value || null,
    )
    saved.value = true
  } catch (value) {
    error.value = value instanceof Error ? value.message : '无法保存检索设置'
  } finally {
    saving.value = false
  }
}

async function search(): Promise<void> {
  const question = query.value.trim()
  if (loading.value || props.kb.status !== 'ready' || !question) return
  loading.value = true
  error.value = ''
  result.value = undefined
  try {
    result.value = await retrievalTest(props.kb.id, { query: question, top_k: topK.value, threshold: threshold.value })
  } catch (value) {
    error.value = value instanceof Error ? value.message : '检索测试失败，请重试。'
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <section
    class="document-control__panel document-control__retrieval"
    aria-label="检索测试"
    :aria-busy="loading"
  >
    <form
      class="document-control__form"
      @submit.prevent="search"
    >
      <header>
        <h2>检索测试</h2>
        <p class="document-control__muted">
          仅在你可查阅的现行版本中查找原文片段，跳过回答生成。编号精确命中的得分显示为「—」。
        </p>
        <p
          v-if="kb.embedding_model"
          class="document-control__muted"
        >
          嵌入模型 {{ kb.embedding_model }}<template v-if="kb.embedding_revision">
            · 版本 {{ kb.embedding_revision }}
          </template>
        </p>
      </header>
      <label>测试问题或文件编号
        <input
          v-model="query"
          placeholder="例如，来料验收需要哪些记录？"
          maxlength="2000"
          required
          :disabled="loading || kb.status !== 'ready'"
        />
      </label>
      <div class="document-control__retrieval-params">
        <label>返回条数（Top K）
          <input
            v-model.number="topK"
            type="number"
            min="1"
            max="50"
            required
            :disabled="loading || kb.status !== 'ready'"
          />
        </label>
        <label>相似度阈值
          <input
            v-model.number="threshold"
            type="number"
            min="0"
            max="1"
            step="any"
            required
            :disabled="loading || kb.status !== 'ready'"
          />
        </label>
        <button
          type="submit"
          class="document-control__primary"
          :disabled="loading || kb.status !== 'ready' || !query.trim()"
        >
          {{ loading ? '检索中…' : '开始检索' }}
        </button>
      </div>
      <div class="document-control__retrieval-params">
        <label>问答模型
          <select
            v-model="answerModelProfileId"
            :disabled="saving || loading"
          >
            <option value="">沿用系统文控默认模型</option>
            <option
              v-if="answerModelProfileId && !answerModels.some(model => model.id === answerModelProfileId)"
              :value="answerModelProfileId"
            >当前已绑定的模型已停用 · {{ answerModelProfileId }}</option>
            <option
              v-for="model in answerModels"
              :key="model.id"
              :value="model.id"
            >
              {{ model.name }} · {{ model.model_id }}
            </option>
          </select>
        </label>
        <label>检索重排模型
          <select
            v-model="rerankerModelProfileId"
            :disabled="saving || loading"
          >
            <option value="">关闭二次排序</option>
            <option value="inherit">跟随企业默认 · 未配置时不重排</option>
            <option
              v-if="rerankerModelProfileId && rerankerModelProfileId !== 'inherit' && !answerModels.some(model => model.id === rerankerModelProfileId)"
              :value="rerankerModelProfileId"
            >当前已绑定的模型已停用 · {{ rerankerModelProfileId }}</option>
            <option
              v-for="model in answerModels"
              :key="model.id"
              :value="model.id"
            >
              {{ model.name }} · {{ model.model_id }}
            </option>
          </select>
        </label>
        <button
          type="button"
          :disabled="saving || loading"
          @click="saveDefaults"
        >
          {{ saving ? '保存中…' : '保存为本库模型方案' }}
        </button>
      </div>
      <p
        v-if="saved"
        class="document-control__notice"
        role="status"
      >
        本库检索、问答和重排配置已保存；问答和重排从下一次请求生效。
      </p>
    </form>
    <p
      v-if="error"
      class="document-control__error"
      role="alert"
    >
      {{ error }}
    </p>
    <section
      v-if="result"
      class="document-control__retrieval-results"
      aria-label="命中结果"
      aria-live="polite"
    >
      <header class="document-control__meta">
        <h3>命中结果</h3>
        <span>{{ matches.length }} 条 · 返回上限 {{ result.effective_top_k }} 条</span>
      </header>
      <ol
        v-if="matches.length"
        class="document-control__source-list"
      >
        <li
          v-for="(item, index) in matches"
          :key="`${item.document_id}:${index}`"
        >
          <div class="document-control__retrieval-source">
            <div>
              <strong>{{ item.document_name }}</strong>
              <div class="document-control__meta">
                <span v-if="item.version">V{{ item.version }}</span>
                <span>{{ item.location.label || '无位置标记' }}</span>
                <span v-if="item.context">{{ item.context }}</span>
                <span>得分
                  <span :aria-label="item.similarity === null ? '精确命中，无相似度得分' : undefined">
                    {{ item.similarity === null ? '—' : (item.similarity * 100).toFixed(1) + '%' }}
                  </span>
                </span>
              </div>
            </div>
            <button
              type="button"
              @click="emit('open', item.document_id, item.location.page)"
            >
              查看原文
            </button>
          </div>
          <p>{{ item.content }}</p>
        </li>
      </ol>
      <p
        v-else
        class="document-control__muted"
      >
        暂无命中。可换用文件编号或其他关键词，也可调低相似度阈值再试。
      </p>
    </section>
  </section>
</template>
