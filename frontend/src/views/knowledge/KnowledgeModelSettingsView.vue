<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import KnowledgeVisualProfilePanel from './KnowledgeVisualProfilePanel.vue'
import {
  getEmbeddingStatus,
  getNativeEmbeddingSettings,
  getTextModelStatus,
  saveEmbedding,
  saveNativeEmbeddingSettings,
  setNativeEmbeddingAvailability,
  syncTextModel,
  testNativeEmbeddingSettings,
  type EmbeddingPreset,
  type EmbeddingSetup,
  type EmbeddingStatus,
  type NativeEmbeddingProbe,
  type NativeEmbeddingProfile,
  type NativeEmbeddingSettings,
  type NativeEmbeddingSetup,
  type TextModelStatus,
} from '../../api/knowledgeModel'

const props = withDefaults(defineProps<{ embedded?: boolean, mode?: 'all' | 'embedding' | 'visual' }>(), {
  embedded: false,
  mode: 'all',
})

const labels = {
  not_connected: '等待连接',
  needs_model: '待配置',
  ready: '已启用',
}
const status = ref<EmbeddingStatus | null>(null)
const loading = ref(true)
const saving = ref(false)
const loadError = ref('')
const saveError = ref('')
const notice = ref('')
const textStatus = ref<TextModelStatus | null>(null)
const textLoading = ref(false)
const textSaving = ref(false)
const textError = ref('')
const textNotice = ref('')
const preset = ref<EmbeddingPreset>('siliconflow_bge_m3')
const apiKey = ref('')
const baseUrl = ref('')
const modelName = ref('')
const dimension = ref<number>()
const batchSize = ref<number>()
const maxTokens = ref(8192)
const custom = computed(() => preset.value === 'compatible')
const legacyEnabled = computed(() => status.value?.legacy_enabled !== false)
const canConfigure = computed(() => legacyEnabled.value && !!status.value && status.value.state !== 'not_connected'
  && !status.value.environment_override)

const nativeSettings = ref<NativeEmbeddingSettings | null>(null)
const nativeLoading = ref(true)
const nativeLoadError = ref('')
const nativeAction = ref<'test' | 'save' | null>(null)
const nativeActionError = ref('')
const nativeNotice = ref('')
const nativeProbe = ref<NativeEmbeddingProbe | null>(null)
const nativeFormElement = ref<HTMLFormElement | null>(null)
const nativeDraft = ref({ url: '', model: '', revision: '', dimensions: 1, apiKey: '', clearKey: false })
const nativeAvailabilityBusy = ref('')
const nativeActive = computed(() => nativeSettings.value?.active)
const nativeVisible = computed(() => !!(status.value?.native_model || nativeActive.value?.url || nativeActive.value?.model))

type NativeEmbeddingTarget = Pick<NativeEmbeddingSetup, 'url' | 'model' | 'revision'>

function sameNativeTarget(first: NativeEmbeddingTarget, second: NativeEmbeddingTarget): boolean {
  return first.url.trim().replace(/\/+$/, '') === second.url.trim().replace(/\/+$/, '')
    && first.model.trim() === second.model.trim() && first.revision.trim() === second.revision.trim()
}

const nativeProfiles = computed(() => {
  const settings = nativeSettings.value
  if (!settings) return []
  const { active, profiles } = settings
  return active.url && active.model && !profiles.some(profile => sameNativeTarget(profile, active))
    ? [active, ...profiles]
    : profiles
})
const nativeSelectedProfile = computed(() => nativeProfiles.value.findIndex(profile =>
  sameNativeTarget(profile, nativeDraft.value) && profile.dimensions === nativeDraft.value.dimensions))
const nativeStoredKey = computed(() => nativeProfiles.value.some(profile =>
  profile.has_key && sameNativeTarget(profile, nativeDraft.value)))

watch(nativeStoredKey, (stored) => {
  if (!stored) nativeDraft.value.clearKey = false
}, { flush: 'sync' })
watch(nativeDraft, () => {
  nativeActionError.value = ''
  nativeNotice.value = ''
  nativeProbe.value = null
}, { deep: true, flush: 'sync' })

function editNativeProfile(profile: NativeEmbeddingProfile): void {
  const { url, model, revision, dimensions } = profile
  nativeDraft.value = { url, model, revision, dimensions, apiKey: '', clearKey: false }
}

function selectNativeProfile(event: Event): void {
  if (!(event.target instanceof HTMLSelectElement) || event.target.value === '') return
  const profile = nativeProfiles.value[Number(event.target.value)]
  if (profile) editNativeProfile(profile)
}

async function refreshNative(): Promise<void> {
  nativeLoading.value = true
  nativeLoadError.value = ''
  try {
    nativeSettings.value = await getNativeEmbeddingSettings()
    editNativeProfile(nativeSettings.value.active)
  } catch (error) {
    nativeLoadError.value = error instanceof Error ? error.message : '加载原生向量模型失败'
  } finally {
    nativeLoading.value = false
  }
}

async function toggleNativeAvailability(profile: NativeEmbeddingProfile): Promise<void> {
  if (nativeAvailabilityBusy.value) return
  nativeAvailabilityBusy.value = profile.id
  nativeActionError.value = ''
  try {
    nativeSettings.value = await setNativeEmbeddingAvailability(profile.id, !profile.available_to_members)
  } catch (error) {
    nativeActionError.value = error instanceof Error ? error.message : '更新档案可用状态失败'
  } finally {
    nativeAvailabilityBusy.value = ''
  }
}

function isNativeBaseUrl(value: string): boolean {
  if (!/^https?:\/\//i.test(value) || /[\s?#\\]/.test(value)) return false
  try {
    const url = new URL(value)
    return !url.username && !url.password && !url.pathname.toLowerCase().endsWith('/embeddings')
  } catch {
    return false
  }
}

async function runNativeAction(action: 'test' | 'save'): Promise<void> {
  if (nativeAction.value || !nativeFormElement.value?.reportValidity()) return
  nativeActionError.value = ''
  nativeNotice.value = ''
  nativeProbe.value = null
  const { model, revision, dimensions, apiKey, clearKey } = nativeDraft.value
  const url = nativeDraft.value.url.trim().replace(/\/+$/, '')
  if (!isNativeBaseUrl(url)) {
    nativeActionError.value = '请输入 HTTP(S) API 基础地址，省略账号信息、查询参数、片段和 /embeddings 路径。'
    return
  }
  if ([model, revision].some(value => !value.trim() || value.includes('|'))) {
    nativeActionError.value = '请填写模型 ID 和修订号，避免使用竖线（|）。'
    return
  }
  const payload: NativeEmbeddingSetup = { url, model: model.trim(), revision: revision.trim(), dimensions }
  if (clearKey) payload.clear_key = true
  else if (apiKey.trim()) payload.api_key = apiKey.trim()

  nativeAction.value = action
  try {
    if (action === 'test') {
      nativeProbe.value = await testNativeEmbeddingSettings(payload)
    } else {
      nativeSettings.value = await saveNativeEmbeddingSettings(payload)
      editNativeProfile(nativeSettings.value.active)
      nativeNotice.value = '模型已验证并保存为新知识库的默认模型。'
    }
  } catch (error) {
    nativeActionError.value = error instanceof Error ? error.message : '原生向量模型配置请求失败'
  } finally {
    nativeAction.value = null
  }
}

async function refresh(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    status.value = await getEmbeddingStatus()
    if (legacyEnabled.value) void refreshText()
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : '加载知识库模型失败'
  } finally {
    loading.value = false
  }
}

async function submit(): Promise<void> {
  if (!canConfigure.value || saving.value) return
  saveError.value = ''
  notice.value = ''
  saving.value = true
  const payload: EmbeddingSetup = { preset: preset.value, api_key: apiKey.value.trim() }
  if (custom.value) {
    payload.base_url = baseUrl.value.trim()
    payload.model_name = modelName.value.trim()
    payload.dimension = dimension.value
    payload.batch_size = batchSize.value
    payload.max_tokens = maxTokens.value
  }
  try {
    status.value = await saveEmbedding(payload)
    apiKey.value = ''
    notice.value = '模型验证通过，已设为新知识库的默认模型。'
  } catch (error) {
    saveError.value = error instanceof Error ? error.message : '保存模型失败'
  } finally {
    saving.value = false
  }
}

async function refreshText(): Promise<void> {
  textLoading.value = true
  textError.value = ''
  try { textStatus.value = await getTextModelStatus() }
  catch (error) { textError.value = error instanceof Error ? error.message : '读取解析辅助模型失败' }
  finally { textLoading.value = false }
}

async function configureText(): Promise<void> {
  textSaving.value = true
  textError.value = ''; textNotice.value = ''
  try {
    textStatus.value = await syncTextModel()
    textNotice.value = 'RAGFlow 已验证并启用解析辅助模型，可重新解析失败文档。'
  } catch (error) { textError.value = error instanceof Error ? error.message : '配置解析辅助模型失败' }
  finally { textSaving.value = false }
}

onMounted(() => {
  if (props.mode !== 'visual') {
    void refresh()
    void refreshNative()
  }
})
</script>

<template>
  <section
    class="knowledge-model"
    :class="{ 'knowledge-model--embedded': embedded }"
    :aria-labelledby="embedded ? undefined : 'knowledge-model-title'"
  >
    <header
      v-if="!embedded"
      class="knowledge-model__header"
    >
      <div>
        <h1 id="knowledge-model-title">
          知识库模型
        </h1>
      </div>
      <RouterLink
        to="/document-control"
        class="knowledge-model__link"
      >进入知识库 <span aria-hidden="true">↗</span></RouterLink>
    </header>

    <section
      v-if="mode !== 'visual'"
      class="knowledge-model__layout knowledge-model__native"
      aria-labelledby="native-model-title"
    >
      <aside class="knowledge-model__current">
        <div class="knowledge-model__current-header">
          <h2 id="native-model-title">
            原生知识库向量模型
          </h2>
          <span
            v-if="nativeActive?.model && nativeActive.url"
            class="knowledge-model__badge"
            data-state="ready"
          >{{ nativeActive.source === 'saved' ? '已保存' : '部署配置' }}</span>
        </div>
        <p
          v-if="nativeLoading"
          role="status"
        >
          正在读取原生向量模型…
        </p>
        <div v-else-if="nativeLoadError">
          <p role="alert">
            {{ nativeLoadError }}
          </p>
          <button
            type="button"
            class="knowledge-model__refresh"
            @click="refreshNative"
          >
            重新加载
          </button>
        </div>
        <dl v-else-if="nativeActive?.model && nativeActive.url">
          <div><dt>当前默认模型</dt><dd>{{ nativeActive.model }}</dd></div>
          <div><dt>模型修订</dt><dd>{{ nativeActive.revision }}</dd></div>
          <div><dt>向量维度</dt><dd>{{ nativeActive.dimensions }}</dd></div>
          <div><dt>服务地址</dt><dd>{{ nativeActive.url }}</dd></div>
          <div><dt>API 密钥</dt><dd>{{ nativeActive.has_key ? '已配置' : '未配置' }}</dd></div>
        </dl>
        <p v-else>
          尚未配置原生向量模型。
        </p>
      </aside>

      <form
        v-if="nativeActive && !nativeLoading && !nativeLoadError"
        ref="nativeFormElement"
        class="knowledge-model__form"
        aria-labelledby="native-edit-title"
        @submit.prevent="runNativeAction('save')"
      >
        <h2 id="native-edit-title">
          设置新库默认模型
        </h2>
        <p class="knowledge-model__hint">
          已有知识库继续使用创建时绑定的模型档案。建议先测试连接，保存时会再次校验。
        </p>

        <fieldset :disabled="nativeAction !== null">
          <label v-if="nativeProfiles.length">
            载入已有档案
            <select
              id="native-profile"
              :value="nativeSelectedProfile < 0 ? '' : String(nativeSelectedProfile)"
              @change="selectNativeProfile"
            >
              <option
                value=""
                disabled
              >当前为自定义配置</option>
              <option
                v-for="(profile, index) in nativeProfiles"
                :key="JSON.stringify([profile.model, profile.revision, profile.url])"
                :value="index"
              >{{ profile.model }} · 修订 {{ profile.revision }} · {{ profile.dimensions }} 维</option>
            </select>
          </label>
          <div>
            <label for="native-base-url">服务地址</label>
            <input
              id="native-base-url"
              v-model="nativeDraft.url"
              type="url"
              placeholder="https://api.example.com/v1"
              maxlength="500"
              aria-describedby="native-base-url-help"
              required
            />
            <p
              id="native-base-url-help"
              class="knowledge-model__hint"
            >
              OpenAI 兼容 API 基础地址，例如以 /v1 结尾的地址。
            </p>
          </div>
          <label>
            模型 ID
            <input
              id="native-model-id"
              v-model.trim="nativeDraft.model"
              maxlength="200"
              required
            />
          </label>
          <div class="knowledge-model__native-parameters">
            <label>
              模型修订
              <input
                id="native-revision"
                v-model.trim="nativeDraft.revision"
                maxlength="100"
                aria-describedby="native-revision-help"
                required
              />
            </label>
            <label>
              向量维度
              <input
                id="native-dimensions"
                v-model.number="nativeDraft.dimensions"
                type="number"
                min="1"
                max="65536"
                step="1"
                required
              />
            </label>
          </div>
          <p
            id="native-revision-help"
            class="knowledge-model__field-help"
          >
            更换模型版本、服务地址或向量维度时，请填写新的修订号。
          </p>
          <label>
            API 密钥
            <input
              id="native-api-key"
              v-model="nativeDraft.apiKey"
              type="password"
              autocomplete="new-password"
              maxlength="10000"
              :disabled="nativeDraft.clearKey"
              aria-describedby="native-key-help"
            />
          </label>
          <p
            id="native-key-help"
            class="knowledge-model__field-help"
          >
            <template v-if="nativeDraft.clearKey">
              测试将使用免鉴权连接，保存验证通过后清除密钥。
            </template>
            <template v-else-if="nativeStoredKey">
              留空沿用该档案的密钥，填写新密钥可替换。
            </template>
            <template v-else>
              服务需要鉴权时填写密钥，免鉴权服务可留空。
            </template>
          </p>
          <label
            v-if="nativeStoredKey"
            class="knowledge-model__key-option"
          >
            <input
              id="native-clear-key"
              v-model="nativeDraft.clearKey"
              type="checkbox"
              @change="nativeDraft.apiKey = ''"
            />
            清除该档案的密钥，使用免鉴权连接
          </label>
        </fieldset>

        <p
          v-if="nativeActionError"
          class="knowledge-model__error"
          role="alert"
        >
          {{ nativeActionError }}
        </p>
        <p
          v-else-if="nativeNotice"
          class="knowledge-model__success"
          role="status"
        >
          {{ nativeNotice }}
        </p>
        <p
          v-else-if="nativeProbe"
          :class="nativeProbe.ok ? 'knowledge-model__success' : 'knowledge-model__error'"
          :role="nativeProbe.ok ? 'status' : 'alert'"
        >
          {{ nativeProbe.message }}
          <span v-if="nativeProbe.actual_dimensions !== null">实测 {{ nativeProbe.actual_dimensions }} 维，</span>
          <span>耗时 {{ nativeProbe.latency_ms }} ms。</span>
        </p>
        <p
          v-else
          class="knowledge-model__test-status"
          role="status"
        >
          {{ nativeAction ? '正在验证当前配置…' : '当前配置尚未测试。' }}
        </p>
        <div class="knowledge-model__actions">
          <button
            type="button"
            class="knowledge-model__submit knowledge-model__submit--secondary"
            :disabled="nativeAction !== null"
            @click="runNativeAction('test')"
          >
            {{ nativeAction === 'test' ? '正在测试连接…' : '测试连接' }}
          </button>
          <button
            type="submit"
            class="knowledge-model__submit"
            :disabled="nativeAction !== null"
          >
            {{ nativeAction === 'save' ? '正在验证并保存…' : '验证并设为默认' }}
          </button>
        </div>
      </form>
    </section>
    <section
      v-if="mode !== 'visual' && nativeSettings && nativeProfiles.length"
      class="knowledge-model__archive"
      aria-labelledby="native-archive-title"
    >
      <h2 id="native-archive-title">
        向量档案可用范围
      </h2>
      <p class="knowledge-model__hint">
        停用后，新建知识库和向量重建不能再选该档案；已绑定的知识库会继续使用原档案。
      </p>
      <ul>
        <li
          v-for="profile in nativeProfiles"
          :key="profile.id"
        >
          <span>{{ profile.model }} · {{ profile.revision }} · {{ profile.dimensions }} 维</span>
          <span>已绑定 {{ profile.reference_count }} 个库</span>
          <button
            type="button"
            :disabled="nativeAvailabilityBusy !== '' || profile.id === nativeSettings.active.id"
            @click="toggleNativeAvailability(profile)"
          >
            {{ nativeAvailabilityBusy === profile.id ? '正在保存…' : profile.available_to_members ? '停用' : '开放给新库' }}
          </button>
        </li>
      </ul>
      <p
        v-if="nativeActionError"
        class="knowledge-model__error"
        role="alert"
      >
        {{ nativeActionError }}
      </p>
    </section>
    <KnowledgeVisualProfilePanel v-if="mode !== 'embedding'" />
    <div
      v-if="mode !== 'visual' && legacyEnabled"
      class="knowledge-model__layout"
    >
      <aside
        class="knowledge-model__current"
        aria-labelledby="embedding-current-title"
      >
        <div class="knowledge-model__current-header">
          <h2 id="embedding-current-title">
            {{ nativeVisible ? '旧知识库向量模型' : '当前默认模型' }}
          </h2>
          <span
            v-if="status"
            class="knowledge-model__badge"
            :data-state="status.state"
          >{{ labels[status.state] }}</span>
        </div>
        <p
          v-if="loading"
          role="status"
        >
          正在读取模型状态…
        </p>
        <div v-else-if="loadError">
          <p role="alert">
            {{ loadError }}
          </p>
          <button
            type="button"
            class="knowledge-model__refresh"
            @click="refresh"
          >
            重新加载
          </button>
        </div>
        <template v-else>
          <dl v-if="status?.model">
            <div><dt>模型</dt><dd>{{ status.model.name }}</dd></div>
            <div><dt>供应商</dt><dd>{{ status.model.provider }}</dd></div>
          </dl>
          <p v-else-if="status?.state === 'not_connected'">
            等待 RAGFlow 服务账号初始化完成。
          </p>
          <p v-else>
            启用模型后，成员就可以创建可检索的知识库。
          </p>
          <p
            v-if="status?.environment_override"
            class="knowledge-model__override"
          >
            部署已指定 {{ status.environment_override }}。移除环境变量 EA_RAGFLOW_EMBEDDING_MODEL 后可在此管理。
          </p>
          <button
            v-if="status?.state === 'not_connected'"
            type="button"
            class="knowledge-model__refresh"
            @click="refresh"
          >
            刷新状态
          </button>
        </template>
      </aside>

      <form
        v-if="canConfigure"
        class="knowledge-model__form"
        @submit.prevent="submit"
      >
        <h2>{{ status?.state === 'ready' ? '更换默认模型' : '设置默认模型' }}</h2>
        <p class="knowledge-model__hint">
          现有知识库沿用创建时的模型。新模型通过连接测试后生效。
        </p>

        <fieldset :disabled="saving">
          <label>
            模型
            <select v-model="preset">
              <option value="siliconflow_bge_m3">硅基流动 · BAAI/bge-m3</option>
              <option value="openai_small">OpenAI · text-embedding-3-small</option>
              <option value="compatible">自定义 OpenAI 兼容接口</option>
            </select>
          </label>
          <label>
            供应商 API Key<span v-if="custom">（无鉴权时可留空）</span>
            <input
              v-model="apiKey"
              type="password"
              autocomplete="new-password"
              :required="!custom"
              maxlength="4096"
            />
          </label>
          <template v-if="custom">
            <label>
              服务地址
              <input
                v-model="baseUrl"
                type="url"
                placeholder="https://api.example.com/v1"
                maxlength="512"
                required
              />
            </label>
            <label>模型 ID<input
              v-model="modelName"
              maxlength="200"
              required
            /></label>
            <div class="knowledge-model__parameters">
              <label>向量维度<input
                v-model.number="dimension"
                type="number"
                min="1"
                max="16384"
                required
              /></label>
              <label>批量上限<input
                v-model.number="batchSize"
                type="number"
                min="1"
                max="2048"
                required
              /></label>
              <label>最大 Token 数<input
                v-model.number="maxTokens"
                type="number"
                min="1"
                max="1000000"
                required
              /></label>
            </div>
          </template>
        </fieldset>

        <p
          v-if="saveError"
          class="knowledge-model__error"
          role="alert"
        >
          {{ saveError }}
        </p>
        <p
          v-if="notice"
          class="knowledge-model__success"
          role="status"
        >
          {{ notice }}
        </p>
        <button
          type="submit"
          class="knowledge-model__submit"
          :disabled="saving"
        >
          {{ saving ? '正在测试模型…' : '验证并启用' }}
        </button>
      </form>
    </div>
    <section
      v-if="mode !== 'visual' && status && legacyEnabled"
      class="knowledge-model__text"
      aria-labelledby="text-model-title"
    >
      <h2 id="text-model-title">
        解析辅助文本模型
      </h2>
      <p>自动提取关键词、生成问题需要文本模型。验证后使用工作台当前默认模型及已保存的凭据。</p>
      <p
        v-if="textLoading"
        role="status"
      >
        正在读取解析辅助模型…
      </p>
      <p v-else-if="textStatus?.model">
        已启用：{{ textStatus.model.name }}（{{ textStatus.model.provider }}）
      </p>
      <p v-else>
        尚未启用解析辅助文本模型。
      </p>
      <p
        v-if="textError"
        class="knowledge-model__error"
        role="alert"
      >
        {{ textError }}
      </p>
      <p
        v-if="textNotice"
        class="knowledge-model__success"
        role="status"
      >
        {{ textNotice }}
      </p>
      <button
        class="knowledge-model__submit"
        type="button"
        :disabled="textSaving || textLoading || textStatus?.state === 'not_connected'"
        @click="configureText"
      >
        {{ textSaving ? '正在验证文本模型…' : '验证并使用工作台默认模型' }}
      </button>
      <RouterLink
        to="/admin/ragflow"
        class="knowledge-model__link"
      >RAGFlow 管理后台与访问说明 ↗</RouterLink>
    </section>
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;

.knowledge-model {
  max-width: 1060px;
  margin: 0 auto;
  padding: clamp(1.5rem, 4vw, 3.25rem);
  color: $ink;

  &--embedded { max-width: none; margin: 0; padding: 0; }

  h1, h2, p, dl, dd { margin: 0; }
  h1 { @include page-title; }
  h2 { font-size: 1.05rem; }
  p { line-height: 1.6; }
  &__header {
    display: flex;
    flex-wrap: wrap;
    align-items: flex-end;
    justify-content: space-between;
    gap: 1rem;
    margin-bottom: 1.7rem;
    p { margin-top: .65rem; color: $log-muted; }
  }
  &__link { color: $green; font-weight: 600; text-underline-offset: 4px; }
  &__layout {
    display: grid;
    grid-template-columns: minmax(14rem, .85fr) minmax(0, 1.45fr);
    gap: 1rem;
    align-items: start;
  }
  &__native {
    margin-bottom: 1rem;
  }
  &__archive {
    padding: 1.25rem;
    margin-bottom: 1rem;
    border: 1px solid $line;
    border-radius: $panel-radius;
    background: $surface;
    display: grid;
    gap: .8rem;
    ul { list-style: none; padding: 0; margin: 0; }
    li {
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto auto;
      align-items: center;
      gap: .8rem;
      padding: .75rem 0;
      border-top: 1px solid $line;
    }
    li span:nth-child(2) { color: $log-muted; font-size: .85rem; }
    button { border: 1px solid $line; border-radius: .4rem; padding: .45rem .7rem; color: $green; background: $surface; }
    button:disabled { opacity: .55; cursor: not-allowed; }
  }
  &__text {
    padding: 1.4rem;
    margin-top: 1rem;
    border: 1px solid $line;
    border-radius: $panel-radius;
    background: $surface;
    display: grid;
    gap: .8rem;
    justify-items: start;
  }
  &__current, &__form {
    padding: clamp(1rem, 2.5vw, 1.65rem);
    border: 1px solid $line;
    border-radius: $panel-radius;
  }
  &__current {
    background: linear-gradient(110deg, $hero-glow, $hero);
    p { color: $log-muted; }
    dl div + div { margin-top: .9rem; }
    dt { color: $log-muted; font-size: .82rem; }
    dd { margin-top: .2rem; font-weight: 600; overflow-wrap: anywhere; }
  }
  &__current-header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: .55rem;
    margin-bottom: 1rem;
  }
  &__badge {
    background: $log-warning-bg;
    color: $log-warning;
    border-radius: 1rem;
    padding: .25rem .6rem;
    font-size: .75rem;
    &[data-state='ready'] { background: $log-success-bg; color: $log-success; }
  }
  &__override { margin-top: .8rem !important; overflow-wrap: anywhere; }
  &__refresh { margin-top: .65rem; background: transparent; color: $green; border: 0; padding: 0; text-decoration: underline; }
  &__form {
    background: $surface;
    fieldset { display: grid; gap: .9rem; min-width: 0; padding: 0; margin: 1.25rem 0; border: 0; }
    label { display: grid; gap: .4rem; font-size: .88rem; font-weight: 600; min-width: 0; }
    label span { color: $log-muted; font-size: .8rem; font-weight: 400; }
    input, select {
      width: 100%;
      min-width: 0;
      padding: .65rem .7rem;
      border: 1px solid $line;
      border-radius: .4rem;
      background: $surface;
      color: $ink;
      font: inherit;
      font-weight: 400;
      &:focus-visible { outline: 2px solid $green; outline-offset: 2px; }
    }
  }
  &__hint { margin-top: .45rem !important; color: $log-muted; font-size: .88rem; }
  &__parameters { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: .55rem; }
  &__native-parameters { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .75rem; }
  &__field-help { margin-top: -.45rem !important; color: $log-muted; font-size: .8rem; }
  &__form label.knowledge-model__key-option {
    display: flex;
    align-items: center;
    gap: .5rem;
    font-weight: 400;

    input { width: auto; accent-color: $green; }
  }
  &__actions { display: flex; flex-wrap: wrap; gap: .65rem; }
  &__test-status { margin-bottom: .8rem !important; color: $log-muted; font-size: .88rem; }
  &__error, &__success { margin-bottom: .8rem !important; font-size: .88rem; }
  &__error { color: $log-error; }
  &__success { color: $log-success; }
  &__submit {
    padding: .65rem .95rem;
    border: 0;
    border-radius: .4rem;
    background: $green;
    color: $on-green;
    font-weight: 600;
    &:disabled { opacity: .62; }
    &--secondary {
      border: 1px solid $line;
      background: $surface;
      color: $green;
    }
  }
  @media (max-width: 760px) {
    &__layout { grid-template-columns: minmax(0, 1fr); }
  }
  @media (max-width: 420px) {
    &__parameters, &__native-parameters { grid-template-columns: minmax(0, 1fr); }
  }
}
</style>
