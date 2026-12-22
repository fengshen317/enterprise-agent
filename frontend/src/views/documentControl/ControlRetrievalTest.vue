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

const props = defineProps<{ kb: KnowledgeBase; currentDocuments: KnowledgeDocument[]; testOnly?: boolean; models?: boolean }>()
function contextLabel(positions: unknown[]): string {
  const first = positions[0] as Record<string, unknown> | undefined
  if (typeof first?.matched_ordinal !== 'number') return ''
  const label = first.context_kind === 'outline' ? '章节摘录' : first.context_kind === 'parent' ? '父块' : '相邻段落'
  return '命中第 ' + (first.matched_ordinal + 1) + ' 块 · ' + label + '共 ' + first.context_count + ' 块'
}
const emit = defineEmits<{ saved: [kb: KnowledgeBase]; busy: [value: boolean]; open: [id: string, page?: number] }>()
const query = ref('')
const topK = ref(props.kb.retrieval_top_k ?? 5)
const threshold = ref(props.kb.retrieval_threshold ?? 0.2)
const answerModelProfileId = ref(props.kb.answer_model_profile_id ?? '')
const rerankerModelProfileId = ref(props.kb.inherit_reranker ? 'inherit' : props.kb.reranker_model_profile_id ?? '')
const answerModels = ref<KnowledgeAnswerModelOption[]>([])
const conversationModels = computed(() => answerModels.value.filter(model => !/rerank|cross-encoder/i.test(model.model_id)))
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
  ranking: item.positions[0] as Record<string, unknown> | undefined,
})) ?? [])
watch(() => props.kb.id, () => {
  topK.value = props.kb.retrieval_top_k ?? 5
  threshold.value = props.kb.retrieval_threshold ?? 0.2
  answerModelProfileId.value = props.kb.answer_model_profile_id ?? ''
  rerankerModelProfileId.value = props.kb.inherit_reranker ? 'inherit' : props.kb.reranker_model_profile_id ?? ''
})

watch(saving, value => emit('busy', value), { flush: 'sync' })
watch([() => props.models, topK, threshold, answerModelProfileId, rerankerModelProfileId], () => { saved.value = false })
onMounted(async () => {
  if (props.testOnly) return
  try { answerModels.value = await getKnowledgeAnswerModelOptions() }
  catch (value) { error.value = value instanceof Error ? value.message : '无法加载知识库模型档案' }
})

async function saveDefaults(): Promise<void> {
  if (saving.value || props.testOnly) return
  // 接口整组写入，保留另一页的已保存值，避免把隐藏草稿一起提交。
  const { kb, models } = props
  const count = models ? kb.retrieval_top_k ?? 5 : topK.value
  const score = models ? kb.retrieval_threshold ?? 0.2 : threshold.value
  if (!Number.isInteger(count) || count < 1 || count > 50 || !Number.isFinite(score) || score < 0 || score > 1) return
  saving.value = true
  saved.value = false
  error.value = ''
  try {
    const updated = await saveKnowledgeRetrievalSettings(
      kb.id, count, score,
      models ? answerModelProfileId.value || null : kb.answer_model_profile_id ?? null,
      models ? rerankerModelProfileId.value || null : kb.inherit_reranker ? 'inherit' : kb.reranker_model_profile_id ?? null,
    )
    saved.value = props.models === models
    emit('saved', updated)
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
    :aria-label="testOnly ? '检索测试' : models ? '问答与重排' : '检索与问答'"
    :aria-busy="loading"
  >
    <form
      class="document-control__form"
      @submit.prevent="testOnly ? search() : saveDefaults()"
    >
      <header>
        <h2>{{ testOnly ? '检索测试' : models ? '问答与重排' : '检索与问答' }}</h2>
        <p
          v-if="!testOnly && !models"
          class="document-control__muted"
        >
          问答与重排模型在「模型配置」中选择。临时调试请使用文件列表旁的检索测试。
        </p>
        <p
          v-if="testOnly"
          class="document-control__muted"
        >
          仅在你可查阅的现行版本中查找原文片段，跳过回答生成。编号精确命中的得分显示为「—」。
        </p>
        <p
          v-if="!models && kb.embedding_model"
          class="document-control__muted"
        >
          嵌入模型 {{ kb.embedding_model }}<template v-if="kb.embedding_revision">
            · 版本 {{ kb.embedding_revision.slice(0, 10) }}
          </template>
        </p>
      </header>
      <label v-if="testOnly">测试问题或文件编号
        <input
          v-model="query"
          placeholder="例如，来料验收需要哪些记录？"
          maxlength="2000"
          required
          :disabled="saving || loading || kb.status !== 'ready'"
        />
      </label>
      <div
        v-if="!models"
        class="document-control__retrieval-params"
      >
        <label>返回条数（Top K）
          <input
            v-model.number="topK"
            type="number"
            min="1"
            max="50"
            required
            :disabled="saving || loading || kb.status !== 'ready'"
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
            :disabled="saving || loading || kb.status !== 'ready'"
          />
        </label>
        <button
          v-if="testOnly"
          type="submit"
          class="document-control__primary"
          :disabled="saving || loading || kb.status !== 'ready' || !query.trim()"
        >
          {{ loading ? '检索中…' : '开始检索' }}
        </button>
      </div>
      <div
        v-if="models"
        class="document-control__retrieval-params"
      >
        <label>问答模型
          <select
            v-model="answerModelProfileId"
            aria-label="问答模型"
            :disabled="saving || loading"
          >
            <option value="">沿用系统文控默认模型</option>
            <option
              v-if="answerModelProfileId && !conversationModels.some(model => model.id === answerModelProfileId)"
              :value="answerModelProfileId"
            >当前已绑定的模型已停用 · {{ answerModelProfileId }}</option>
            <option
              v-for="model in conversationModels"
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
            aria-label="检索重排模型"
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
      </div>
      <div
        v-if="!testOnly"
        class="document-control__actions"
      >
        <button
          type="submit"
          class="document-control__primary"
          :disabled="saving || loading || kb.status !== 'ready'"
        >
          {{ saving ? '保存中…' : models ? '保存问答与重排' : '保存检索参数' }}
        </button>
      </div>
      <p
        v-if="saved"
        class="document-control__notice"
        role="status"
      >
        已保存，下次请求生效。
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
                <span>向量
                  <span :aria-label="item.similarity === null ? '精确命中，无相似度得分' : undefined">
                    {{ item.similarity === null ? '—' : (item.similarity * 100).toFixed(1) + '%' }}
                  </span>
                </span>
                <span v-if="typeof item.ranking?.keyword_similarity === 'number'">
                  词项 {{ (item.ranking.keyword_similarity * 100).toFixed(1) }}%
                </span>
                <span v-if="typeof item.ranking?.hybrid_score === 'number'">
                  融合 {{ item.ranking.hybrid_score.toFixed(3) }}
                </span>
                <span v-if="typeof item.ranking?.rerank_score === 'number'">
                  重排 {{ (item.ranking.rerank_score * 100).toFixed(1) }}%
                </span>
                <span v-if="item.ranking?.rerank_status === 'fallback'">重排失败，沿用混合排序</span>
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
