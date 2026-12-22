<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { addModelProfile, setModelAvailability } from '../api/config'
import { saveKnowledgeVisualSettings, saveNativeEmbeddingSettings } from '../api/knowledgeModel'
import { checkProvider, type ProviderReport, keyPreview, measureVector, modelLimits, rotateProviderKey, readModels, saveMedia, type CatalogItem } from '../api/modelDiscovery'

const props = defineProps<{ linked?: string[]; sources?: { id: string; name: string }[] }>()
const changing = ref(false)
const replacement = ref('')
function cancelChange() {
  changing.value = false
  replacement.value = ''
}
async function register() {
  if (!base.value || !key.value.trim() || busy.value) return
  busy.value = 'register'
  error.value = message.value = ''
  try {
    await rotateProviderKey(base.value, key.value.trim(), true)
    key.value = ''
    emit('connected', base.value)
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '服务接入失败'
  } finally { busy.value = '' }
}
async function rotate() {
  if (!replacement.value.trim() || busy.value || !source.value || url.value !== connected.value) return
  busy.value = 'rotate'
  error.value = message.value = ''
  try {
    const count = await rotateProviderKey(base.value, replacement.value.trim())
    publish({ checked_at: new Date().toISOString(), count: 0, code: 'OK', message: '新密钥已通过目录验证' })
    cancelChange()
    catalog.value = []
    checked.value = []
    void refreshMask()
    emit('saved', 'enterprise')
    await nextTick()
    message.value = '已同步更新 ' + count + ' 份企业档案，请重新获取模型目录。'
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '更新未确认，请刷新后核对'
  } finally { busy.value = '' }
}
const source = ref('')
const emit = defineEmits<{ health: [source: string, report: ProviderReport]; assign: [item: CatalogItem, kind: string]; connected: [address: string]; saved: [target: 'enterprise' | 'embedding' | 'visual'] }>()
const connected = ref('')
const url = ref('')
function connect(address: string) {
  if (busy.value) return false
  key.value = ''
  source.value = ''
  cancelChange()
  connected.value = url.value = address
  void nextTick(async () => {
    if (url.value !== address || !address || !props.sources?.length) return
    source.value = props.sources[0].id
    await nextTick()
    await run('load')
  })
  return true
}
const key = ref('')
const catalog = ref<CatalogItem[]>([])
const mask = ref('••••••••')
let maskRequest = 0
async function refreshMask() {
  const request = ++maskRequest
  mask.value = '••••••••'
  if (!source.value) return
  try {
    const value = await keyPreview(base.value, source.value)
    if (request === maskRequest) mask.value = value
  } catch { /* 掩码读取失败仍可使用已保存的连接。 */ }
}
const checked = ref<string[]>([])
const purposes = ref(new Map<string, string>())
const kinds = ['语言', '向量', '重排', '视觉', 'OCR', '视频', '语音识别', '语音合成']
const selected = computed(() => checked.value.length === 1 ? checked.value[0] : '')
const current = computed(() => catalog.value.find(item => item.id === selected.value))
const kind = computed(() => purposes.value.get(selected.value) ?? '')
const batch = computed(() => checked.value.map(id => ({ id, purpose: purposes.value.get(id) })))
const singleOnly = computed(() => batch.value.some(row => ['向量', '版面识别'].includes(row.purpose ?? '')))
const onlyChecked = ref(false)
const filter = ref('')
const search = ref('')
const matches = computed(() => catalog.value.filter(item => (!onlyChecked.value || checked.value.includes(item.id)) && (!filter.value || item.kind === filter.value)
  && item.id.toLowerCase().includes(search.value.trim().toLowerCase())))
const busy = ref('')
const health = ref<ProviderReport>()
function publish(report: ProviderReport) {
  if (!source.value) return
  health.value = report
  emit('health', source.value, report)
}
async function diagnose() {
  const refId = source.value
  if (!refId || busy.value || changing.value) return
  busy.value = 'health'
  error.value = message.value = ''
  try {
    const report = await checkProvider(base.value, refId)
    if (refId === source.value) publish(report)
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '连接检测未完成'
  } finally { busy.value = '' }
}
defineExpose({ connect, busy })
const error = ref('')
const message = ref('')
const dimensions = ref<number>()
const revision = ref('')
const measured = ref(false)
const base = computed(() => url.value.trim().replace(/\/+$/, '').replace(/\/models$/, ''))

watch([url, key, source], () => {
  catalog.value = []
  checked.value = []
  onlyChecked.value = false
  filter.value = search.value = error.value = message.value = ''
})
watch(url, () => { cancelChange(); key.value = source.value = '' })
watch(source, () => { health.value = undefined; key.value = ''; void refreshMask() })
watch(selected, () => {
  const item = current.value
  revision.value = new Date().toISOString().replace(/\D/g, '')
  dimensions.value = item?.dimensions ?? undefined
  measured.value = false
  message.value = error.value = ''
})
watch([kind, selected], () => {
  error.value = message.value = ''
  if (kind.value === '向量' && !dimensions.value && selected.value && !busy.value) void run('measure')
})


async function saveBatch() {
  if (busy.value || checked.value.length < 2 || singleOnly.value || batch.value.some(row => !row.purpose)) return
  busy.value = 'batch'
  message.value = error.value = ''
  const failed: string[] = []
  const rows = batch.value
  for (const row of rows) {
    try {
      await addProfile(row.id, row.purpose!)
    } catch { failed.push(row.id) }
  }
  checked.value = failed
  filter.value = search.value = ''
  onlyChecked.value = !!failed.length
  await nextTick()
  busy.value = ''
  if (failed.length < rows.length) emit('saved', 'enterprise')
  message.value = '已添加 ' + (rows.length - failed.length) + ' 个模型。'
  if (failed.length) error.value = failed.length + ' 个未确认保存，请核对已接入列表后重试。'
}
async function addProfile(model: string, purpose: string) {
  if (purpose === '语言' || purpose === '重排') {
    const profile = await addModelProfile({ name: model.slice(0, 100), provider: 'openai_compatible', model_id: model,
      base_url: base.value, api_key: key.value.trim(), vision_model_id: '' }, source.value)
    if (purpose === '重排') await setModelAvailability(profile.id, true)
  } else {
    await saveMedia(base.value, key.value.trim(), model, purpose, source.value)
  }
}

async function run(action: 'load' | 'measure' | 'save') {
  if (busy.value) return
  busy.value = action
  error.value = message.value = ''
  const model = selected.value
  const connection = { url: base.value, api_key: key.value.trim() }
  try {
    if (action === 'load') {
      checked.value = []
      onlyChecked.value = false
      search.value = filter.value = ''
      catalog.value = []
      catalog.value = source.value
        ? await readModels(connection.url, '', false, source.value)
        : await readModels(connection.url, connection.api_key)
      catalog.value = catalog.value.map(item => item.kind === '多模态' ? { ...item, kind: '视觉' } : item)
      publish({ checked_at: new Date().toISOString(), count: catalog.value.length,
        code: catalog.value.length ? 'OK' : 'EMPTY', message: catalog.value.length ? '目录可读' : '目录为空，请核对模型权限' })
      purposes.value = new Map(catalog.value.map(item => [
        item.id, item.kind === '版面识别' || kinds.includes(item.kind) ? item.kind : '',
      ]))
      if (!catalog.value.length) error.value = '目录为空，请检查密钥权限或使用手动配置。'
      return
    }
    if (action === 'measure') {
      const probe = await measureVector(connection.url, connection.api_key, model, source.value)
      if (!probe.ok || !probe.actual_dimensions) throw new Error(probe.message)
      dimensions.value = probe.actual_dimensions
      measured.value = true
      return
    }
    if (kind.value === '版面识别') {
      if (connection.api_key || source.value) throw new Error('内置版面服务使用无鉴权内网地址，请清空密钥后重新获取。')
      await saveKnowledgeVisualSettings({ url: connection.url + '/parse', model, revision: revision.value, enabled: true })
      emit('saved', 'visual')
      message.value = '已设为默认版面解析服务，已有文档需重新解析。'
    } else if (kind.value === '向量') {
      if (!dimensions.value) return
      await saveNativeEmbeddingSettings({ url: connection.url, model, dimensions: dimensions.value,
        revision: revision.value, api_key: connection.api_key || undefined }, source.value)
      emit('saved', 'embedding')
      message.value = '已验证并设为新知识库默认向量模型。'
    } else {
      await addProfile(model, kind.value)
      emit('saved', 'enterprise')
      message.value = kind.value === '语言' ? '已加入企业档案，请测试并开放给成员。' : '已保存，可返回默认模型按用途选择。'
    }
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '请求失败，请重试'
    if (action === 'load' && source.value) {
      publish({ checked_at: new Date().toISOString(), count: 0, code: 'FAILED', message: error.value })
      error.value = ''
    }
  } finally { busy.value = '' }
}
</script>

<template>
  <div class="discovery">
    <form @submit.prevent="changing ? rotate() : run('load')">
      <fieldset
        :disabled="!!busy"
        class="discovery__connection"
      >
        <div class="discovery__intro">
          <h2>{{ sources?.length && url === connected ? '企业服务连接' : '接入模型服务' }}</h2>
          <p>接入一次即可按用途选择模型。更换密钥会同步到同址企业档案。</p>
        </div>
        <label>服务地址<input
          v-model.trim="url"
          :readonly="!!source"
          type="url"
          placeholder="https://models.example.com/v1"
          required
        /></label>
        <template v-if="source && url === connected">
          <div class="discovery__key">
            <strong>API Key · {{ mask }}</strong>
            <button
              v-if="!changing"
              type="button"
              @click="changing = true"
            >
              更换密钥
            </button>
          </div>
          <small>复用 · {{ sources?.find(item => item.id === source)?.name }} · 同址企业模型共用</small>
          <div
            class="discovery__health"
            :class="{ 'discovery__health--warning': health && health.code !== 'OK' }"
          >
            <div
              role="status"
              aria-live="polite"
            >
              <strong>{{ health?.message || (busy === 'load' ? '正在读取目录…' : '尚未检测') }}</strong>
              <span v-if="health?.count"> · {{ health.count }} 个模型</span>
              <small v-if="health">上次检测 {{ new Date(health.checked_at).toLocaleString('zh-CN', { hour12: false }) }}</small>
              <small>每日自动检查目录，不调用推理。具体模型权限以实际调用为准。</small>
            </div>
            <button
              v-if="!changing"
              type="button"
              aria-label="检测连接"
              :disabled="!!busy"
              @click="diagnose"
            >
              {{ busy === 'health' ? '检测中…' : '检测连接' }}
            </button>
          </div>
          <template v-if="changing">
            <label>新 API Key<input
              v-model="replacement"
              type="password"
              autocomplete="new-password"
              required
            /></label>
            <p>验证目录后立即替换此地址下所有已配置密钥的企业档案，包括已有向量修订。请确认新密钥可调用这些模型。个人密钥不受影响。</p>
            <div class="discovery__key">
              <button
                type="button"
                @click="cancelChange"
              >
                取消
              </button>
              <button
                type="submit"
                :disabled="!replacement.trim()"
              >
                {{ busy ? '验证中…' : '验证并同步更换' }}
              </button>
            </div>
          </template>
        </template>
        <label v-if="!source">API Key<input
          v-model="key"
          type="password"
          autocomplete="new-password"
          placeholder="无鉴权服务可留空"
        /></label>
        <button
          v-if="!source && key.trim()"
          type="button"
          @click="register"
        >
          {{ busy === 'register' ? '验证中…' : '验证并接入服务商' }}
        </button>
        <button
          v-if="!changing"
          type="submit"
        >
          {{ busy === 'load' ? '读取中…' : '获取模型' }}
        </button>
      </fieldset>
    </form>
    <fieldset
      v-if="catalog.length && !changing"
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
      <div class="discovery__key">
        <strong>已选 {{ checked.length }} 个</strong>
        <label class="discovery__check"><input
          v-model="onlyChecked"
          type="checkbox"
        />只看已选</label>
        <button
          type="button"
          :disabled="!checked.length"
          @click="checked = []; onlyChecked = false"
        >
          清空选择
        </button>
      </div>
      <p>仅添加勾选的模型，可修改用途。已有档案不会被删除。向量模型缺少维度时会发送短文本测试。</p>
      <div
        class="discovery__list"
        role="group"
        aria-label="选择模型"
      >
        <div
          v-for="item in matches"
          :key="item.id"
          class="discovery__row"
        >
          <label class="discovery__check">
            <input
              v-model="checked"
              :disabled="item.kind === '图像生成'"
              type="checkbox"
              :value="item.id"
              :aria-label="item.id"
            />
            <span>{{ item.id }} <small v-if="linked?.includes(item.id) && url === connected">已接入</small></span>
          </label>
          <small v-if="item.kind === '图像生成'">图像生成 · 不支持文档解析</small>
          <small v-else-if="!checked.includes(item.id)">{{ item.kind }}{{ item.inferred ? '（推测）' : '' }}</small>
          <select
            v-else
            :aria-label="item.id + ' 用途'"
            :value="purposes.get(item.id)"
            @change="purposes.set(item.id, ($event.target as HTMLSelectElement).value)"
          >
            <option value="">
              选择用途
            </option>
            <option
              v-for="type in item.kind === '版面识别' ? ['版面识别'] : kinds"
              :key="type"
              :value="type"
            >
              {{ type }}{{ item.inferred && type === item.kind ? '（推测）' : '' }}
            </option>
          </select>
        </div>
        <p v-if="!matches.length">
          没有匹配的模型
        </p>
      </div>
      <template v-if="checked.length > 1">
        <p v-if="singleOnly">
          向量和版面识别会更改默认配置，请单独勾选并确认。
        </p>
        <p v-else-if="batch.some(row => !row.purpose)">
          请为已选模型指定用途。
        </p>
        <button
          type="button"
          :disabled="singleOnly || batch.some(row => !row.purpose)"
          @click="saveBatch"
        >
          {{ busy === 'batch' ? '添加中…' : '添加所选模型（' + checked.length + '）' }}
        </button>
      </template>
      <template v-if="current">
        <strong>{{ current.id }}</strong>
        <p>{{ modelLimits(current) }} · 未知表示服务未声明</p>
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
        <p v-else-if="kind === 'OCR'">
          适用于支持图文对话的文字识别模型。独立 /parse 服务请选择版面识别。
        </p>
        <p v-else-if="kind === '视频'">
          视频用途仅保存偏好。
        </p>
        <p v-else-if="kind === '视觉'">
          添加后可用于视觉理解和 OCR 文字复核。请确认允许该服务接收文档图片。用于普通问答时，请另选语言用途添加。
        </p>
        <button
          v-if="source && kind && kind !== '版面识别'"
          type="button"
          @click="emit('assign', current, kind)"
        >
          选作企业默认
        </button>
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
  </div>
</template>

<style scoped lang="scss">
@use '../styles/variables' as *;
.discovery {
  display: grid; gap: 18px; overflow-wrap: anywhere;
  fieldset, section { min-width: 0; display: grid; gap: 16px; padding: 22px; margin: 0; background: $surface; border: 1px solid $line; border-radius: $panel-radius; }
  label { display: grid; gap: 7px; font-size: 14px; color: $ink; }
  input, select, button { min-width: 0; padding: 11px; border-radius: $control-radius; border: 1px solid $line; font: inherit; color: $ink; background: $paper; }
  &__health {
    display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
    padding: 14px 16px; background: $selection; color: $green; border-radius: $control-radius;
    small { display: block; margin-top: 4px; }
    &--warning { background: $log-error-bg; color: $log-error; }
  }
  &__list { max-height: 380px; overflow: auto; overscroll-behavior: contain; }
  &__row { display: flex; align-items: center; gap: 10px; padding: 8px 10px; border-bottom: 1px solid $line; }
  &__row:has(:checked[type=checkbox]) { background: $hero-glow; }
  &__row select { padding: 6px; font-size: 14px; }
  &__row small { color: $green; }
  label.discovery__check { display: flex; align-items: center; gap: 10px; cursor: pointer; }
  &__row label { flex: 1; min-width: 0; }
  input[type=checkbox] { accent-color: $green; width: 16px; height: 16px; flex-shrink: 0; }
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
  &__key { display:flex; align-items:center; justify-content:space-between; gap:12px; }
  &__intro { grid-column: 1 / -1; }
  h2 { font-size: 19px; margin: 0 0 6px; }
  &__filters { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 12px; }
}
</style>
