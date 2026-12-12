<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { addModelProfile } from '../api/config'
import { saveKnowledgeVisualSettings, saveNativeEmbeddingSettings } from '../api/knowledgeModel'
import { measureVector, mediaModels, modelLimits, readModels, saveMedia, type CatalogItem, type MediaModel } from '../api/modelDiscovery'

const emit = defineEmits<{ saved: [target: 'enterprise' | 'embedding' | 'visual'] }>()
const url = ref('')
function connect(address: string) {
  if (busy.value) return false
  key.value = ''
  url.value = address
  return true
}
const key = ref('')
const catalog = ref<CatalogItem[]>([])
const selected = ref('')
const current = computed(() => catalog.value.find(item => item.id === selected.value))
const kind = ref('')
const kinds = computed(() => current.value?.kind === '版面识别'
  ? ['版面识别'] : ['语言', '向量', '视觉', '视频', '多模态', '语音识别', '语音合成'])
const filter = ref('')
const search = ref('')
const matches = computed(() => catalog.value.filter(item => (!filter.value || item.kind === filter.value)
  && item.id.toLowerCase().includes(search.value.trim().toLowerCase())))
const media = ref<MediaModel[]>([])
const mediaError = ref('')
const busy = ref('')
defineExpose({ connect, busy })
const error = ref('')
const message = ref('')
const dimensions = ref<number>()
const revision = ref('')
const measured = ref(false)
const base = computed(() => url.value.trim().replace(/\/+$/, '').replace(/\/models$/, ''))

watch([url, key], () => {
  catalog.value = []
  selected.value = filter.value = search.value = error.value = message.value = ''
})
watch(url, () => { key.value = '' })
watch(selected, () => {
  const item = current.value
  kind.value = item && kinds.value.includes(item.kind) ? item.kind : ''
  revision.value = new Date().toISOString().replace(/\D/g, '')
  dimensions.value = item?.dimensions ?? undefined
  measured.value = false
  message.value = error.value = ''
})
watch([filter, search], () => {
  if (!matches.value.some(item => item.id === selected.value)) selected.value = ''
})
watch([kind, selected], () => {
  error.value = message.value = ''
  if (kind.value === '向量' && !dimensions.value && selected.value) void run('measure')
})

async function loadMedia() {
  try {
    media.value = await mediaModels()
    mediaError.value = ''
  } catch { mediaError.value = '媒体档案加载失败' }
}
onMounted(loadMedia)

async function run(action: 'load' | 'measure' | 'save') {
  if (busy.value) return
  busy.value = action
  error.value = message.value = ''
  const model = selected.value
  const connection = { url: base.value, api_key: key.value.trim() }
  try {
    if (action === 'load') {
      selected.value = search.value = filter.value = ''
      catalog.value = []
      catalog.value = await readModels(connection.url, connection.api_key)
      if (!catalog.value.length) error.value = '目录为空，请检查密钥权限或使用手动配置。'
      return
    }
    if (action === 'measure') {
      const probe = await measureVector(connection.url, connection.api_key, model)
      if (!probe.ok || !probe.actual_dimensions) throw new Error(probe.message)
      dimensions.value = probe.actual_dimensions
      measured.value = true
      return
    }
    if (kind.value === '版面识别') {
      if (connection.api_key) throw new Error('内置版面服务使用无鉴权内网地址，请清空密钥后重新获取。')
      await saveKnowledgeVisualSettings({ url: connection.url + '/parse', model, revision: revision.value, enabled: true })
      emit('saved', 'visual')
      message.value = '已设为默认版面解析服务，已有文档需重新解析。'
    } else if (kind.value === '向量') {
      if (!dimensions.value) return
      await saveNativeEmbeddingSettings({ url: connection.url, model, dimensions: dimensions.value,
        revision: revision.value, api_key: connection.api_key || undefined })
      emit('saved', 'embedding')
      message.value = '已验证并设为新知识库默认向量模型。'
    } else if (kind.value === '语言' || kind.value === '多模态') {
      await addModelProfile({ name: model.slice(0, 100), provider: 'openai_compatible', model_id: model,
        base_url: connection.url, api_key: connection.api_key, vision_model_id: kind.value === '多模态' ? model : '' })
      emit('saved', 'enterprise')
      message.value = '已加入企业档案，请在语言模型档案中测试并开放给成员后用于知识库。'
    } else {
      const saved = await saveMedia(connection.url, connection.api_key, model, kind.value)
      media.value = [saved, ...media.value.filter(row => row.model !== model || row.kind !== saved.kind || row.url !== saved.url)]
      emit('saved', 'enterprise')
      message.value = '已保存，可返回默认模型按用途选择。'
    }
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '请求失败，请重试'
  } finally { busy.value = '' }
}
</script>

<template>
  <div class="discovery">
    <form @submit.prevent="run('load')">
      <fieldset
        :disabled="!!busy"
        class="discovery__connection"
      >
        <div class="discovery__intro">
          <h2>接入模型服务</h2>
          <p>填写兼容接口的基础地址和密钥，自动读取模型列表、类型及服务声明的参数。</p>
        </div>
        <label>服务地址<input
          v-model.trim="url"
          type="url"
          placeholder="https://models.example.com/v1"
          required
        /></label>
        <label>API Key<input
          v-model="key"
          type="password"
          autocomplete="new-password"
          placeholder="无鉴权服务可留空"
        /></label>
        <button type="submit">
          {{ busy === 'load' ? '读取中…' : '获取模型' }}
        </button>
      </fieldset>
    </form>
    <fieldset
      v-if="catalog.length"
      :disabled="!!busy"
      class="discovery__results"
    >
      <legend>发现 {{ catalog.length }} 个模型</legend>
      <div class="discovery__filters">
        <input
          v-model="search"
          aria-label="搜索模型"
          placeholder="搜索模型名称"
        />
        <select
          v-model="filter"
          aria-label="筛选类型"
        >
          <option value="">
            全部类型
          </option>
          <option
            v-for="type in new Set(catalog.map(item => item.kind))"
            :key="type"
          >
            {{ type }}
          </option>
        </select>
      </div>
      <p>选择向量模型时，若目录缺少维度，将发送一次短文本测试。</p>
      <select
        v-model="selected"
        aria-label="选择模型"
        :size="Math.min(7, matches.length + 2)"
      >
        <option
          v-for="item in matches"
          :key="item.id"
          :value="item.id"
        >
          {{ item.kind }}{{ item.inferred ? '（推测）' : '' }} · {{ item.id }}
        </option>
      </select>
      <p v-if="!matches.length">
        没有匹配的模型
      </p>
      <template v-if="current">
        <strong>{{ current.id }}</strong>
        <p>{{ modelLimits(current) }} · 未知表示服务未声明</p>
        <label>模型用途<select v-model="kind"><option value="">选择用途</option><option
          v-for="type in kinds"
          :key="type"
        >{{ type }}</option></select></label>
        <template v-if="kind === '向量'">
          <label>向量维度 · {{ measured ? '实测' : current.dimensions ? '目录声明' : '待测' }}
            <input
              :value="dimensions"
              readonly
            />
          </label>
          <button
            type="button"
            @click="run('measure')"
          >
            {{ busy === 'measure' ? '测量中…' : '实测维度' }}
          </button>
          <label>档案修订号<input v-model.trim="revision" /></label>
          <p>仅影响新建知识库，已有知识库继续使用原档案。</p>
        </template>
        <p v-else-if="kind === '视觉' || kind === '视频'">
          企业视觉档案可供知识库选择。请确认允许该服务接收文档图片。同名同地址同用途会更新凭据。
        </p>
        <p v-else-if="kind === '多模态'">
          作为兼容对话接口的企业模型添加，同时用于图片问答。
        </p>
        <button
          type="button"
          :disabled="!kind || (kind === '向量' && (!dimensions || !revision))"
          @click="run('save')"
        >
          {{ busy === 'save' ? '保存中…' : kind === '向量' ? '验证并设为新库默认' : kind === '版面识别' ? '验证并设为默认版面服务' : '添加模型' }}
        </button>
      </template>
    </fieldset>
    <p
      v-if="error"
      role="alert"
    >
      {{ error }}
    </p>
    <p
      v-if="message"
      role="status"
    >
      {{ message }}
    </p>
    <section v-if="media.length || mediaError">
      <h3>媒体模型档案</h3>
      <p v-if="mediaError">
        {{ mediaError }}
      </p>
      <p
        v-for="row in media"
        :key="JSON.stringify(row)"
      >
        {{ row.kind }} · {{ row.model }} · {{ row.url }} · {{ row.has_key ? '已配置密钥' : '无密钥' }}
      </p>
    </section>
  </div>
</template>

<style scoped lang="scss">
@use '../styles/variables' as *;
.discovery {
  display: grid; gap: 18px; overflow-wrap: anywhere;
  fieldset, section { min-width: 0; display: grid; gap: 16px; padding: 22px; margin: 0; background: $surface; border: 1px solid $line; border-radius: $panel-radius; }
  label { display: grid; gap: 7px; font-size: 14px; color: $ink; }
  input, select, button { min-width: 0; padding: 11px; border-radius: $control-radius; border: 1px solid $line; font: inherit; color: $ink; background: $paper; }
  select[size] { width: 100%; background: $surface; padding: 4px; }
  option { padding: 8px; }
  button { background: $green; color: $on-green; justify-self: start; cursor: pointer; padding-inline: 20px; }
  button:disabled { opacity: .55; }
  p, h3 { margin: 0; }
  p { color: $muted; font-size: 14px; }
  [role='alert'] { color: $log-error; }
  &__connection {
    grid-template-columns: minmax(0, 1.3fr) minmax(0, 1fr) auto;
    align-items: end;
    background: linear-gradient(110deg, $surface 55%, $hero-glow) !important;
    label { min-width: 0; font-weight: 600; }
    input { background: $surface; font-weight: 400; }
    input, button { height: 44px; box-sizing: border-box; }
    button:hover { background: $green-hover; }
    @media (max-width: 960px) { grid-template-columns: minmax(0, 1fr); }
  }
  &__intro { grid-column: 1 / -1; }
  h2 { font-size: 19px; margin: 0 0 6px; }
  &__filters { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 12px; }
}
</style>
