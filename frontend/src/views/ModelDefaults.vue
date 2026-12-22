<script setup lang="ts">
import { computed, ref, nextTick } from 'vue'
import { providerReports, type ProviderReport, getCapabilities, setCapability, measureVector, saveMedia, type CatalogItem } from '../api/modelDiscovery'
import { activatePersonalModel, followSharedModel, listPersonalModels, personalProviders } from '../api/personalModels'
import { addModelProfile, activateModelProfile, listModelProfiles, listModelProviders, setModelAvailability } from '../api/config'
import { getKnowledgeVisualSettings, getNativeEmbeddingSettings, saveKnowledgeVisualSettings, saveNativeEmbeddingSettings } from '../api/knowledgeModel'
import NavigationIcon from '../components/NavigationIcon.vue'
import ModelDiscovery from './ModelDiscovery.vue'

import type { ModelProfile } from '../api/config'
import ModelProfilesPanel from './ModelProfilesPanel.vue'
import SystemModelSettings from '../components/SystemModelSettings.vue'
import KnowledgeModelSettingsView from './knowledge/KnowledgeModelSettingsView.vue'

const props = defineProps<{ admin: boolean; initial: string }>()
const personal = ref<InstanceType<typeof ModelProfilesPanel>>()
const advanced = ref<'enterprise' | 'embedding' | 'visual'>()
const editor = ref<HTMLDialogElement>()
async function manage(id: Role) {
  opened.value = undefined
  if (id === 'personal') return personal.value?.open()
  if (!props.admin) return
  if (id !== 'enterprise' && id !== 'embedding' && id !== 'visual') return
  advanced.value = id
  await nextTick()
  editor.value?.showModal()
}
const definitions = [
  { id: 'enterprise', title: '语言模型', code: 'LLM', help: '用于企业问答和智能体。图片理解跟随所选档案。' },
  { id: 'embedding', title: '向量模型', code: 'Embedding', help: '仅用于新建知识库，已有索引保持不变。' },
  { id: 'vision', title: '视觉模型', code: 'VLM', help: '理解图片、表格和流程图，兼容原多模态模型。' },
  { id: 'ocr', title: '文档识别', code: 'OCR', help: '智能解析优先使用专用 OCR 复核文字。未指定时自动复用视觉模型。' },
  { id: 'visual', title: '版面解析', code: '/parse', help: '识别扫描页和文档插图中的文字，已入库文件需手动重解析。' },
  { id: 'rerank', title: '重排序', code: 'Rerank', help: '优先使用专用重排模型，也兼容已开放的语言模型。' },
  { id: 'asr', title: '语音识别', code: 'ASR', help: '保存语音识别偏好，尚未接入音频处理。' },
  { id: 'tts', title: '语音合成', code: 'TTS', help: '保存语音合成偏好，尚未接入朗读。' },
  { id: 'video', title: '视频理解', code: 'Video', help: '保存视频模型偏好，尚未接入视频解析。' },
  { id: 'personal', title: '语言模型', code: 'LLM', help: '仅本人可用。' },
] as const
const roles = definitions.filter(item => props.admin || item.id === 'personal')
const mine = ref(!props.admin || props.initial === 'personal')
const defaults = computed(() => roles.filter(item => (item.id === 'personal') === mine.value))
const heading = '设置默认模型'
function switchScope(value: boolean) {
  mine.value = value
  opened.value = undefined
  notice.value = ''
}
type Role = typeof definitions[number]['id']
type Choice = { discovered?: boolean; source?: string; profile?: ModelProfile; model: string; address: string; note: string; version?: string; active: boolean; apply?: () => Promise<unknown> }

const presets = ref<{ label: string; base_url: string }[]>([])
const choices = ref<Partial<Record<Role, Choice[]>>>({})
const errors = ref<Partial<Record<Role, string>>>({})
const providerQuery = ref('')
const mode = ref('')
const provider = ref<string | null>(null)
const discovery = ref<InstanceType<typeof ModelDiscovery>>()
// 已知服务商使用固定线形图标，避免筛选后标记变化。
const symbols: [RegExp, string][] = [
  [/MiMo/i, 'M3 18V6l5 6 4-6v12 M16 6v12 M20 6v12'],
  [/DeepSeek/i, 'M2 11Q5 5 11 11Q16 15 19 8l3-2-1 6Q18 21 9 18Q5 17 2 11z M8 12h.5'],
  [/硅基|silicon/i, 'M2 13h10v5H2zM12 7h10v5H12z'],
  [/腾讯|TokenHub/i, 'M9 18H7a5 5 0 0 1-1-10 7 7 0 0 1 13 2 4 4 0 0 1-1 8h-5l4-6H9l-3 4'],
  [/OpenAI/i, 'M12 2 3 7v10l9 5 9-5V7z M7 9l5-3 5 3v6l-5 3-5-3z'],
  [/OpenRouter/i, 'M3 12h5l7-6h6M17 2l4 4-4 4M8 12l7 6h6M17 14l4 4-4 4'],
  [/Kimi/i, 'M6 3v18 M19 3 9 12l10 9 M5 12h4'],
  [/智谱|zhipu/i, 'M2 12h20M12 2v20M5 5l14 14M5 19 19 5'],
  [/MiniMax/i, 'M3 10Q7 0 12 10T21 10 M3 16Q7 6 12 16T21 16'],
]
function symbol(name: string) {
  return symbols.find(([pattern]) => pattern.test(name))?.[1] ?? 'M3 4h18v6H3zM3 14h18v6H3zM6 7h2M6 17h2'
}
const loading = ref(false)
const saving = ref(false)
const notice = ref('')
const failed = ref(false)
const opened = ref<Role>()
const filter = ref('')
const search = ref<HTMLInputElement>()
const drafts = ref<Partial<Record<Role, Choice>>>({})
const changed = computed(() => defaults.value.filter(role => drafts.value[role.id]))
const norm = (url: string) => url.replace(/\/+$/, '')
const shortVersion = (version = '') => version.replace(/^([a-f0-9]{8})[a-f0-9]{16,}$/i, '$1…')

function host(address: string) {
  try { return new URL(address).host } catch { return address || '系统默认' }
}
function label(address: string) {
  return presets.value.find(item => norm(item.base_url) === norm(address))?.label || host(address)
}
function isCurrent(role: Role, item: Choice) {
  const selected = current(role)
  return selected?.discovered ? selected.model === item.model && selected.address === item.address : selected === item
}
function current(role: Role) {
  return drafts.value[role] ?? choices.value[role]?.find(item => item.active)
}
function serviceUrl(role: string, item: Choice) {
  return norm(role === 'visual' ? item.address.replace(/\/parse$/, '') : item.address)
}
const linked = computed(() => roles.flatMap(role => (choices.value[role.id] ?? [])
  .filter(item => role.id !== 'ocr' || item.active || !choices.value.vision?.some(v =>
    v.address === item.address && v.model === item.model && v.note === item.note))
  .filter(item => serviceUrl(role.id, item) === provider.value && !!provider.value)
  .map(item => ({ role, item }))))
const reports = ref<Record<string, ProviderReport>>({})
function recordHealth(source: string, report: ProviderReport) {
  const previous = reports.value[source]
  if (!previous || Date.parse(previous.checked_at) <= Date.parse(report.checked_at)) reports.value[source] = report
}
function serviceReport(address: string) {
  return reports.value[connection(address) || '']
}
const registered = ref<Record<string,string>>({})
const reusable = computed(() => new Set([...Object.keys(registered.value), ...roles.flatMap(role =>
  (choices.value[role.id] ?? []).filter(item => item.source).map(item => serviceUrl(role.id, item)))]))
const sources = computed(() => {
  const options = new Map<string, string>()
  if (provider.value && registered.value[provider.value]) {
    options.set(registered.value[provider.value], label(provider.value))
  }
  for (const {role, item} of linked.value) {
    if (item.source && !options.has(item.source)) {
      options.set(item.source, [role.title, item.model, shortVersion(item.version)].filter(Boolean).join(' · '))
    }
  }
  return Array.from(options, ([id, name]) => ({ id, name }))
})
const providers = computed(() => {
  const pool = new Map<string, string[]>()
  for (const item of presets.value) if (item.base_url) pool.set(norm(item.base_url), [])
  for (const address of Object.keys(registered.value)) pool.set(address, ['已接入'])
  for (const [role, items] of Object.entries(choices.value)) {
    for (const item of items) {
      const address = serviceUrl(role, item)
      if (address) pool.set(address, [...(pool.get(address) ?? []), item.model])
    }
  }
  const q = providerQuery.value.trim().toLowerCase()
  return Array.from(pool, ([address, models]) => ({ address, models, name: label(address) }))
    .filter(p => (!mode.value || (mode.value === 'saved') === !!p.models.length)
      && [p.name, p.address, ...p.models].some(s => s.toLowerCase().includes(q)))
})
function connection(address: string) {
  return registered.value[address] || roles.flatMap(r => choices.value[r.id] ?? []).find(i => i.source && norm(i.address) === address)?.source
}
async function applyNew(role: Role, address: string, item: CatalogItem) {
  const source = connection(address)
  if (!source) throw new Error('服务商凭据已失效')
  const model = item.id
  if (role === 'enterprise') {
    const profile = await addModelProfile({ name:model.slice(0,100), provider:'openai_compatible',
      model_id:model, base_url:address, api_key:'', vision_model_id:'' }, source)
    return activateModelProfile(profile.id)
  }
  if (role === 'rerank') {
    const profile = await addModelProfile({ name:model.slice(0,100), provider:'openai_compatible',
      model_id:model, base_url:address, api_key:'', vision_model_id:'' }, source)
    await setModelAvailability(profile.id, true)
    return setCapability('rerank', profile.id.replaceAll('-', ''))
  }
  if (role === 'embedding') {
    const probe = await measureVector(address, '', model, source)
    if (!probe.ok || !probe.actual_dimensions) throw new Error(probe.message)
    return saveNativeEmbeddingSettings({url:address, model, dimensions:probe.actual_dimensions,
      revision:new Date().toISOString().replace(/\D/g, '')}, source)
  }
  const kind = role === 'ocr' ? 'OCR' : role === 'vision' ? '视觉' : item.kind
  await saveMedia(address, '', model, kind, source)
  const catalog = await getCapabilities()
  const option = catalog.options.find(o => o.address === address && o.name === model && o.roles.includes(role)
    && o.credential_ref?.startsWith('media:'))
  if (!option) throw new Error('未找到可用企业档案')
  return setCapability(role, option.id)
}
function stageProviderModel(item: CatalogItem, kind: string) {
  const address = provider.value
  if (!address) return
  const role = ({语言:'enterprise', 向量:'embedding', 视觉:'vision', 多模态:'vision',
    OCR:'ocr', 重排:'rerank', 视频:'video', 语音识别:'asr', 语音合成:'tts'} as Record<string,Role>)[kind]
  if (!role) return
  const existing = choices.value[role]?.find(i => norm(i.address) === address && i.model === item.id)
  switchScope(false)
  select(role, existing ?? {address, model:item.id, note:kind, active:false, discovered:true,
    apply: () => applyNew(role, address, {...item,kind})})
  provider.value = null
}
async function addedConnection(address: string) {
  provider.value = address
  await refresh()
  discovery.value?.connect(address)
}
function refreshSources() {
  void refresh()
}
const groups = computed(() => {
  const grouped = new Map<string, Choice[]>()
  if (opened.value) for (const item of choices.value[opened.value] ?? []) {
    const name = item.address ? label(item.address) : '系统默认'
    if ([name, item.model, item.note, item.version].join(' ').toLowerCase().includes(filter.value.trim().toLowerCase())) {
      grouped.set(name, [...(grouped.get(name) ?? []), item])
    }
  }
  return Array.from(grouped)
})

async function read(role: Role, shared: ReturnType<typeof listPersonalModels>, catalog: ReturnType<typeof getCapabilities>): Promise<Choice[]> {
  if (role === 'personal') {
    const { profiles, shared_default: fallback } = await shared
    return [{ model:'跟随企业默认', address:'', active: !profiles.some(p => p.active), note:fallback.model_id, apply:followSharedModel },
      ...profiles.map(profile => ({
      apply: () => activatePersonalModel(profile.id),
      profile, model: profile.model_id, address: profile.base_url, note: profile.name, active: profile.active,
    }))]
  }
  if (role === 'enterprise') {
    const [profiles, { shared_default: fallback }] = await Promise.all([listModelProfiles(), shared])
    const rows: Choice[] = profiles.filter(p => !/rerank|cross-encoder/i.test(p.model_id)).map(p => ({
      model: p.model_id, address: p.base_url, active: p.active,
      source: p.has_api_key && p.provider === 'openai_compatible' ? 'enterprise:' + p.id : undefined,
      note: [p.name === p.model_id ? '' : p.name, p.vision_model_id && '视觉 ' + p.vision_model_id].filter(Boolean).join(' · '),
      apply: () => activateModelProfile(p.id),
    }))
    if (!rows.some(item => item.active) && fallback.model_id) rows.unshift({
      model: fallback.model_id, address: fallback.base_url || '', active: true,
      note: fallback.vision_model_id ? '视觉 ' + fallback.vision_model_id : '',
    })
    return rows
  }
  if (role === 'embedding') {
    const { active, profiles = [] } = await getNativeEmbeddingSettings()
    return [active, ...profiles.filter(p => p.id !== active.id)].filter(p => p.url && p.model)
      .map(({ url, model, dimensions, revision, id, has_key, source }) => ({
        source: has_key && source === 'saved' ? 'embedding:' + id : undefined,
        model, address: url, active: id === active.id, note: dimensions + ' 维',
        apply: () => saveNativeEmbeddingSettings({ url, model, dimensions, revision }),
        version: revision,
      }))
  }
  if (role !== 'visual') {
    const {options, defaults: active} = await catalog
    const activeId = role === 'vision' ? active.multimodal || active.vision : active[role]
    const matches: Choice[] = options.filter(o => o.roles.includes(role)).map(o => ({
      source: o.credential_ref ?? undefined, model: o.name, address:o.address || '', note: o.id.slice(0,8), active:activeId === o.id,
      apply: () => setCapability(role,o.id),
    }))
    if (activeId) matches.push({ model:role === 'ocr' ? '自动复用视觉模型' : '取消默认', address:'',note:'',active:false,apply:()=>setCapability(role,null) })
    return matches
  }
  const { profile, active_profile_id: activeId, profiles = [] } = await getKnowledgeVisualSettings()
  const items = profiles.filter(p => p.id !== activeId).map(p => p.profile)
  if (profile) items.unshift(profile)
  return items.map(p => ({
    model: p.model, address: p.url, active: p === profile && p.enabled,
    note: p.enabled ? '' : '选用后启用', version: p.revision,
    apply: () => saveKnowledgeVisualSettings({ model: p.model, url: p.url, revision: p.revision, enabled: true }),
  }))
}

let generation = 0
async function refresh() {
  const run = ++generation
  if (props.admin) void providerReports().then(items => {
    if (generation === run) Object.entries(items).forEach(([source, report]) => recordHealth(source, report))
  }).catch(() => { /* 巡检暂不可用时仍允许维护连接。 */ })
  opened.value = undefined
  loading.value = true
  errors.value = {}
  const shared = listPersonalModels()
  const catalog: ReturnType<typeof getCapabilities> = props.admin ? getCapabilities() : Promise.resolve({options:[],defaults:{}})
  const results = await Promise.allSettled(roles.map(r => read(r.id, shared, catalog)))
  if (run !== generation) return
  const providerData = await catalog.catch(() => null)
  if (run !== generation) return
  if (providerData) registered.value = providerData.providers ?? {}
  results.forEach((res, i) => {
    const id = roles[i].id
    choices.value[id] = res.status === 'fulfilled' ? res.value : []
    // 返回概览时重新绑定档案，避免提交已失效的候选项。
    const draft = drafts.value[id]
    if (draft && !draft.discovered && res.status === 'fulfilled') {
      const match = res.value.find(item => item.model === draft.model && item.address === draft.address
        && item.version === draft.version && item.note === draft.note)
      if (match && !match.active) drafts.value[id] = match
      else delete drafts.value[id]
    }
    if (res.status === 'rejected') errors.value[id] = '读取失败'
  })
  loading.value = false
}
const presetError = ref(false)
async function loadProviders() {
  try { presets.value = await (props.admin ? listModelProviders() : personalProviders()); presetError.value = false }
  catch { presetError.value = true }
}
void loadProviders()
// 兼容知识库的旧链接，始终在原处展开对应的模型选择器。
void refresh().then(() => {
  const target = defaults.value.find(role => role.id === props.initial)
  if (target && provider.value === null && !errors.value[target.id]) void toggle(target.id)
})

async function toggle(role: Role) {
  opened.value = opened.value === role ? undefined : role
  filter.value = ''
  await nextTick()
  search.value?.focus()
  search.value?.closest('.popover')?.scrollIntoView?.({ block: 'nearest' })
}
function select(role: Role, item: Choice) {
  if (item.active) delete drafts.value[role]
  else drafts.value[role] = item
  notice.value = ''
  opened.value = undefined
}
function connect(address: string) {
  if (address === provider.value) return
  if (!props.admin || discovery.value?.connect(address)) {
    provider.value = address
    opened.value = undefined
  }
}
async function save() {
  if (saving.value || loading.value) return
  saving.value = true
  opened.value = undefined
  failed.value = false
  const done: string[] = []
  // 各用途的保存接口独立提交，失败时保留尚未保存的选择。
  for (const role of changed.value) {
    const item = drafts.value[role.id]
    if (!item?.apply || errors.value[role.id]) {
      failed.value = true
      notice.value = role.title + '暂时无法确认，请重新检查后再保存'
      break
    }
    try {
      await item.apply()
      done.push(role.title)
      delete drafts.value[role.id]

    } catch (err) {
      failed.value = true
      notice.value = (done.length ? done.join('、') + '已保存。' : '') + role.title + '保存失败，' + (err instanceof Error ? err.message : '请重试')
      break
    }
  }
  if (!failed.value) notice.value = done.join('、') + '已保存'
  await refresh()
  saving.value = false
}
</script>
<template>
  <div
    class="model-defaults"

    @keydown.esc="opened = undefined"
    @click="opened = undefined"
  >
    <aside>
      <button
        class="home"
        data-defaults
        :aria-pressed="provider === null"
        @click="provider = null"
      >
        <NavigationIcon icon="models" /> {{ heading }} <span>›</span>
      </button>

      <div class="line">
        <strong>模型服务商</strong>
        <select
          v-model="mode"
          aria-label="筛选服务商"
        >
          <option value="">
            全部服务
          </option><option value="saved">
            已配置
          </option><option value="other">
            未配置
          </option>
        </select>
      </div>
      <input
        v-model="providerQuery"
        type="search"
        placeholder="搜索服务商或模型"
        aria-label="搜索服务商或模型"
      />
      <div class="suppliers">
        <button
          v-for="p in providers"
          :key="p.address"
          data-provider
          :title="p.address"
          :disabled="saving || !!discovery?.busy"
          :aria-pressed="p.address === provider"
          @click="connect(p.address)"
        >
          <svg
            class="symbol"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.7"
            stroke-linejoin="round"
            stroke-linecap="round"
            aria-hidden="true"
          ><path :d="symbol(p.name)" /></svg>
          <span>{{ p.name }}</span>
          <small
            v-if="serviceReport(p.address) && serviceReport(p.address)?.code !== 'OK'"
            class="supplier-warning"
            :title="serviceReport(p.address)?.message"
          >需检查</small>
          <i
            v-else-if="p.models.length"
            aria-label="已配置"
            :title="serviceReport(p.address)?.message || '已有档案，未检测连通性'"
          />
        </button>
        <button
          v-if="presetError"
          @click="loadProviders"
        >
          预设读取失败，重新加载
        </button>
        <p v-else-if="!providers.length && !loading">
          没有匹配的服务商
        </p>
      </div>
      <button
        v-if="admin"
        class="custom"
        :disabled="saving || !!discovery?.busy"
        @click="connect('')"
      >
        ＋ 自定义服务
      </button>
      <button
        v-else
        class="custom"
        @click="manage('personal')"
      >
        ＋ 添加个人模型
      </button>
      <small>绿色圆点表示已有模型档案</small>
    </aside>
    <section>
      <header class="line">
        <h1>{{ provider === null ? heading : provider ? label(provider) : '自定义服务' }}</h1>
        <button
          v-if="provider !== null"
          @click="provider = null"
        >
          返回{{ heading }}
        </button>
      </header>
      <div
        v-if="provider !== null && linked.length"
        data-linked
        class="linked"
      >
        <h3>已接入模型</h3>
        <p v-if="linked.some(row => row.item.active && !row.item.profile)">
          企业默认用途 · {{ linked.filter(row => row.item.active && !row.item.profile).map(row => row.role.title).join('、') }}
        </p>
        <div
          v-for="({ role, item }, index) in linked"
          :key="index"
          class="line"
        >
          <div><b>{{ item.model }}</b><small :title="item.version">{{ role.title }} · {{ item.profile ? '仅自己可见' : '企业' }} · {{ item.note || role.code }} {{ shortVersion(item.version) }}</small></div>
          <button
            v-if="item.profile"
            @click="personal?.open(item.profile)"
          >
            编辑
          </button>
          <button
            v-else
            :disabled="item.active || saving || loading"
            @click="switchScope(false); select(role.id,item); provider = null"
          >
            {{ item.active ? '当前默认' : '选作默认' }}
          </button>
        </div>
      </div>
      <button
        v-if="provider && (!admin || presets.some(p => norm(p.base_url) === provider))"
        class="custom"
        @click="personal?.open(undefined, provider)"
      >
        ＋ 接入个人模型
      </button>
      <ModelDiscovery
        v-if="admin"
        v-show="provider !== null"
        ref="discovery"
        :sources="sources"
        :linked="linked.filter(row => row.role.id !== 'personal').map(row => row.item.model)"
        @health="recordHealth"
        @connected="addedConnection"
        @assign="stageProviderModel"
        @saved="refreshSources"
      />
      <div
        v-show="provider === null"
        class="defaults-body"
      >
        <div
          v-if="admin"
          class="scopes"
        >
          <button
            :aria-pressed="!mine"
            :disabled="saving"
            @click="switchScope(false)"
          >
            企业默认
          </button>
          <button
            :aria-pressed="mine"
            :disabled="saving"
            @click="switchScope(true)"
          >
            我的默认
          </button>
        </div>
        <p class="introduction">
          {{ mine ? '个人语言模型用于普通对话，图片理解跟随档案。受控文档沿用库内设置。' : '同一服务商连接共用企业密钥。选择后保存生效，语音和视频仅保存偏好。' }}
        </p>
        <div
          v-for="role in defaults"
          :key="role.id"
          class="row"
        >
          <div class="line">
            <strong>{{ role.title }}</strong><small>{{ role.code }}</small>
            <span
              class="help"
              tabindex="0"
              :title="role.help"
              :aria-label="role.help"
            >?</span>
          </div>
          <div
            class="picker"
            @click.stop
          >
            <button
              class="field"
              :data-picker="role.id"
              :aria-label="'选择' + role.title"
              :disabled="loading || saving || !!errors[role.id]"
              :aria-expanded="opened === role.id"
              @click="toggle(role.id)"
            >
              <template v-if="current(role.id)">
                <svg
                  class="symbol"
                  viewBox="0 0 24 24"
                  stroke="currentColor"
                  stroke-width="1.7"
                  fill="none"
                  aria-hidden="true"
                ><path :d="symbol(label(current(role.id)?.address || '') || role.title)" /></svg>
                <strong>{{ current(role.id)?.model }}</strong>
                <small>{{ current(role.id)?.address ? label(current(role.id)?.address || '') : '' }} {{ current(role.id)?.note }}</small>
                <small
                  v-if="drafts[role.id]?.version"
                  :title="drafts[role.id]?.version"
                >{{ shortVersion(drafts[role.id]?.version) }}</small>
              </template>
              <span v-else>{{ loading ? '读取中…' : errors[role.id] || (role.id === 'ocr' && current('vision')?.model && current('vision')?.model !== '取消默认'
                ? '自动复用 · ' + current('vision')?.model : '未配置 · 选择模型') }}</span>
              <span class="arrow">{{ drafts[role.id] ? '待保存 ' : '' }}<svg
                width="16"
                height="16"
                viewBox="0 0 16 16"
                fill="none"
                stroke="currentColor"
                stroke-width="1.5"
                aria-hidden="true"
              ><path d="m3 6 5 5 5-5" /></svg></span>
            </button>
            <button
              v-if="drafts[role.id]"
              class="undo"
              :aria-label="'撤销' + role.title"
              @click="delete drafts[role.id]"
            >
              ×
            </button>
            <div
              v-if="opened === role.id"
              class="popover"
            >
              <input
                :ref="el => search = el as HTMLInputElement"
                v-model="filter"
                placeholder="搜索模型或服务商"
                aria-label="搜索候选模型"
              />
              <p>{{ role.help }}</p>
              <details
                v-for="[name, items] in groups"
                :key="name"
                open
              >
                <summary>{{ name }}</summary>
                <div
                  v-for="(item, idx) in items"
                  :key="idx"
                  class="choice"
                >
                  <button
                    data-choice
                    :aria-pressed="isCurrent(role.id, item)"
                    @click="select(role.id,item)"
                  >
                    <svg
                      class="symbol"
                      viewBox="0 0 24 24"
                      stroke="currentColor"
                      stroke-width="1.7"
                      fill="none"
                      aria-hidden="true"
                    ><path :d="symbol(name)" /></svg>
                    <b>{{ item.model }}</b><small :title="item.version">{{ item.note }} {{ shortVersion(item.version) }}</small>
                    <span v-if="isCurrent(role.id, item)">✓</span>
                  </button>
                </div>
              </details>
              <p v-if="!groups.length">
                {{ filter ? '没有匹配的模型' : '尚未添加该用途的模型，可从左侧接入服务。' }}
              </p>
              <template v-if="!groups.length && !filter && admin && role.id !== 'personal' && role.id !== 'visual'">
                <button
                  v-for="address in reusable"
                  :key="address"
                  class="advanced"
                  @click="connect(address)"
                >
                  从 {{ label(address) }} 获取模型
                </button>
              </template>
              <button
                v-if="['enterprise','embedding','visual'].includes(role.id)"
                class="advanced"
                :data-target="role.id"
                @click="manage(role.id)"
              >
                管理{{ role.title }}档案
              </button>
              <button
                v-if="role.id === 'personal'"
                class="advanced"
                @click="manage('personal')"
              >
                ＋ 添加个人语言模型
              </button>
            </div>
          </div>
        </div>
        <div
          v-if="mine"
          class="linked"
        >
          <p v-if="loading">
            读取中…
          </p>
          <p
            v-else-if="errors.personal"
            role="alert"
          >
            模型读取失败，请刷新重试。
          </p>
          <p v-else-if="!choices.personal?.some(i => i.profile)">
            尚未添加语言模型，请从左侧选择服务商。
          </p>
          <div
            v-for="item in choices.personal?.filter(i => i.profile)"
            :key="item.profile?.id"
            class="line"
          >
            <div><b>{{ item.model }}</b><small>{{ label(item.address) }} · {{ item.note }} · 仅自己可见</small></div>
            <button @click="personal?.open(item.profile)">
              编辑
            </button>
          </div>
        </div>
        <p
          v-if="notice"
          :role="failed ? 'alert' : 'status'"
        >
          {{ notice }}
        </p>
        <footer
          class="line"
        >
          <small>{{ changed.length ? changed.length + ' 项更改未保存' : '选择模型后保存生效' }}</small>
          <button
            :disabled="saving || !changed.length"
            @click="defaults.forEach(r => delete drafts[r.id]); notice = ''"
          >
            撤销更改
          </button>
          <button
            data-apply
            class="save"
            :disabled="saving || loading || !changed.length"
            @click="save"
          >
            {{ saving ? '正在验证并保存…' : '保存设置' }}
          </button>
        </footer>
      </div>
    </section>
    <ModelProfilesPanel
      ref="personal"
      personal
      dialog-only
      external-add
      id-prefix="personal-"
      :disabled="saving"
      :revision="0"
      @saved="failed = false; notice = '个人模型已保存'; provider = null; refresh()"
    />
    <dialog
      v-if="admin && advanced"
      ref="editor"
      class="editor"
      aria-label="模型档案"
      @close="advanced = undefined; refresh()"
    >
      <button
        class="close"
        @click="editor?.close()"
      >
        完成并返回
      </button>
      <SystemModelSettings v-if="advanced === 'enterprise'" />
      <KnowledgeModelSettingsView
        v-else
        embedded
        :mode="advanced"
      />
    </dialog>
  </div>
</template>
<style scoped lang="scss">
@use '../styles/variables' as *;
.model-defaults {
  display:grid; grid-template-columns:clamp(248px,20vw,316px) minmax(0,1fr);
  min-height:calc(100dvh - $header-height); background:$paper; color:$ink; font-size:14px;
  button,select,input { color:inherit; min-width:0; font:inherit; background:transparent; border:1px solid transparent; border-radius:$control-radius; padding:9px 12px; }
  button,summary,select { cursor:pointer; }
  button,.line { display:flex; align-items:center; gap:10px; }
  .line { justify-content:space-between; }
  button { text-align:left; overflow-wrap:anywhere; }
  button:hover:not(:disabled) { background:$sidebar; color:$green; }
  button[aria-pressed=true] { background:$selection; color:$green; font-weight:650; }
  button:disabled { opacity:.55; cursor:default; }
  :focus-visible { outline:2px solid $green; outline-offset:1px; }
  p,small { color:$muted; line-height:1.6; margin:0; font-size:13px; }
  aside { position:sticky; top:0; height:calc(100dvh - $header-height); min-height:420px; display:flex; flex-direction:column; gap:6px; padding:22px 16px; background:$sidebar; border-right:1px solid $line; }
  aside button { width:100%; min-height:42px; padding:10px; }
  aside button:hover:not(:disabled) { background:$surface; }
  aside .line { margin:18px 3px 6px; border-top:1px solid $line; padding-top:20px; }
  select { font-size:13px; padding:5px 6px; color:$muted; }
  input,.custom,select { background:$surface; border-color:$line; }
  input { width:100%; }
  .custom { justify-content:center; color:$green; font-weight:600; }
  .suppliers { flex:1; overflow:auto; scrollbar-width:thin; padding:4px 0; }
  .suppliers button { margin:3px 0; }
  .supplier-warning { margin-left: auto; flex: none; color: $log-error; }
  .suppliers span { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .suppliers i { margin-left:auto; width:7px; height:7px; background:$log-success; border-radius:50%; flex:none; }
  .symbol { flex:none; width:23px; height:23px; color:$green; }
  .home span,.arrow { margin-left:auto; color:$green; }
  > :deep(.model-profiles) { display:contents; }
  > section { display:flex; flex-direction:column; min-width:0; padding:clamp(28px,4vw,56px) clamp(24px,4vw,60px) 0; width:100%; max-width:1150px; margin-inline:auto; }
  h1 { @include page-title; font-size:28px; margin:0; overflow-wrap:anywhere; }
  header { margin-bottom:10px; }
  header button,.line button[data-target],.linked button { color:$green; white-space:nowrap; }
  .scopes { display:flex; gap:4px; margin:6px 0 16px; }
  .scopes button { padding:7px 18px; }
  .defaults-body { flex:1; display:flex; flex-direction:column; }
  .introduction { font-size:14px; margin-bottom:22px; }
  .row { display:grid; grid-template-columns:minmax(170px,22%) minmax(0,1fr); column-gap:14px; margin-bottom:15px; }
  .row .line { justify-content:flex-start; gap:7px; }
  .row strong { font-size:15px; font-weight:600; }
  .help { border:1px solid currentColor; color:$muted; font-size:11px; border-radius:50%; line-height:14px; width:16px; text-align:center; cursor:help; }
  .editor { width:min(940px,94vw); max-height:90dvh; padding:20px; background:$paper; color:$ink; border:1px solid $line; border-radius:$panel-radius; }
  .editor::backdrop { background:rgba($ink,.35); }
  .close { margin-left:auto; color:$green; background:$surface; border-color:$line; }
  .picker:has(.undo) .field { padding-right:44px; }
  .undo { position:absolute; right:4px; top:50%; transform:translateY(-50%); font-size:18px; color:$muted; }
  .choice { display:flex; align-items:center; }
  .choice [data-choice] { flex:1; }
  .advanced { color:$green; margin-top:8px; }
  .picker { position:relative; min-width:0; }
  .field { background:$surface; border-color:$line; min-height:49px; width:100%; padding:12px 16px; flex-wrap:wrap; }
  .field[aria-expanded=true] { border-color:$green; box-shadow:0 0 0 3px $hero; }
  .field strong { font-size:15px; }
  .field svg { vertical-align:middle; color:$green; flex:none; }
  .field span { color:$muted; }
  .popover { position:absolute; inset:100% 0 auto; z-index:5; margin-top:6px; max-height:min(320px,46vh); overflow:auto; padding:0 10px 10px; background:$surface; border:1px solid $line; border-radius:$panel-radius; box-shadow:0 14px 36px rgba($ink,.12); }
  .popover input { position:sticky; top:0; border:0; border-radius:0; border-bottom:1px solid $line; padding:14px 8px; outline:none; }
  .popover p,summary { padding:12px 8px; }
  summary { font-weight:650; }
  details button[data-choice] { padding-left:22px; flex-wrap:wrap; }
  details span { margin-left:auto; }
  footer { margin-top:auto; padding:17px 0; border-top:1px solid $line; }
  footer small { margin-right:auto; }
  footer button { border-color:$line; background:$surface; justify-content:center; }
  footer .save { color:$on-green; background:$green; padding-inline:22px; }
  footer .save:hover:not(:disabled) { background:$green-hover; color:$on-green; }
  [role=alert] { color:$log-error; }
  [role=status] { color:$log-success; }
  .linked { margin:24px 0; }
  .linked .line { padding:12px 0; border-top:1px solid $line; overflow-wrap:anywhere; }
  .linked small { display:block; }
  :deep(.discovery) { margin-top:22px; }
  :deep(.discovery .discovery__connection) { background:$surface !important; grid-template-columns:minmax(0,1fr); }
  @media(max-width:1100px) {
    .row { grid-template-columns: minmax(0,1fr); gap:8px; }

    footer { flex-wrap:wrap; }
  }
  @media(max-width:800px) {
    grid-template-columns:minmax(0,1fr);
    aside { position:static; min-height:0; height:auto; border:0; padding:12px 16px; display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); }
    .home,aside .line,.suppliers,aside input,.custom { grid-column:1/-1; }
    aside .line { padding-top:8px; margin:4px 0; }
    .suppliers { display:flex; max-height:65px; }
    .suppliers button { width:auto; flex:none; }
    > section { padding:22px 16px; }
    .popover { position:static; }
    h1 { font-size:24px; }
  }
}
</style>
