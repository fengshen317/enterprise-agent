<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import {
  activateModelProfile, addModelProfile, listModelProfiles, listModelProviders, testModelProfile,
  editModelProfile, listConfigs, setModelAvailability, testEditedModelProfile,
  type ConfigCheck, type ConfigItem, type ModelProfile, type ModelProfileDraft, type ModelProviderPreset,
} from '../api/config'
import * as personalApi from '../api/personalModels'
import { readModels, modelLimits, type CatalogItem } from '../api/modelDiscovery'

const props = defineProps<{
  disabled: boolean
  revision: number
  currentModel?: string
  currentProvider?: string
  currentVisionModel?: string
  dialogOnly?: boolean
  externalAdd?: boolean
  idPrefix?: string
  personal?: boolean
}>()
const emit = defineEmits<{ saved: []; activated: [ConfigItem[]], activating: [boolean] }>()
const CUSTOM_PROVIDER = 'custom'
const SEARCH_THRESHOLD = 8
const PROFILE_NAME_LENGTH = 100
const labels = { text: '文本模型', vision: '图片模型', search: '联网搜索', rerank: '重排模型' }

const profiles = ref<ModelProfile[]>([])
const presets = ref<ModelProviderPreset[]>([])
const loading = ref(true)
const loadingPresets = ref(false)
const loadError = ref('')
const presetError = ref('')
const notice = ref('')
const activation = ref<string>()
const availability = ref<string>()
const editing = ref(false)
const edited = ref<ModelProfile>()
const dialog = ref<HTMLDialogElement>()
const returnFocus = ref<HTMLElement>()
const canKeepKey = computed(() => !!edited.value && edited.value.provider === draft.value.provider
  && edited.value.base_url.replace(/\/$/, '') === draft.value.base_url.replace(/\/$/, ''))
function elementId(id: string): string { return (props.idPrefix ?? '') + id }
const supplier = ref<HTMLSelectElement>()
const addButton = ref<HTMLButtonElement>()
const form = ref<HTMLFormElement>()
const busy = ref<'fetch' | 'test' | 'save'>()
const error = ref('')
const checks = ref<ConfigCheck[]>([])
const providerId = ref('')
const draft = ref<ModelProfileDraft>(blankDraft())
const models = ref<string[]>([])
const details = ref<CatalogItem[]>([])
const selectedInfo = computed(() => details.value.find(item => item.id === draft.value.model_id))
const modelQuery = ref('')
const manualModel = ref(false)
const catalogLoaded = ref(false)
const shared = ref<personalApi.SharedModel>()
const makeDefault = ref(true)

function applyPersonal(value: personalApi.PersonalModels): void {
  profiles.value = value.profiles
  shared.value = value.shared_default
}

const selected = computed(() => presets.value.find(item => item.id === providerId.value))
const automatic = computed(() => !!providerId.value && !manualModel.value)
const currentProfile = computed(() => profiles.value.find(item => item.active))
const filteredModels = computed(() => {
  const query = modelQuery.value.trim().toLowerCase()
  return models.value.filter(id => id === draft.value.model_id || id.toLowerCase().includes(query))
})
const currentModelId = computed(() => currentProfile.value?.model_id || shared.value?.model_id || props.currentModel || '')
const currentName = computed(() => currentProfile.value?.name || shared.value?.name || currentModelId.value || '尚未配置默认模型')
const currentEndpoint = computed(() => {
  const profile = currentProfile.value
  return profile ? providerLabel(profile) + (props.personal ? ' · 个人 API Key' : '')
    : props.personal ? '跟随企业默认 · 企业 API Key' : props.currentProvider
})

function providerLabel(profile: ModelProfile): string {
  if (profile.provider === 'deepseek') return 'DeepSeek'
  return presets.value.find(item => item.base_url.replace(/\/$/, '') === profile.base_url.replace(/\/$/, ''))?.label
    || (profile.name.endsWith(' · ' + profile.model_id) ? profile.name.slice(0, -profile.model_id.length - 3) : profile.name)
}

function blankDraft(): ModelProfileDraft {
  return { name: '', provider: 'openai_compatible', model_id: '', vision_model_id: '', base_url: '', api_key: '' }
}

function message(cause: unknown, fallback: string): string {
  return cause instanceof Error ? cause.message : fallback
}

async function load(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    if (props.personal) applyPersonal(await personalApi.listPersonalModels())
    else profiles.value = await listModelProfiles()
  } catch (cause) {
    loadError.value = message(cause, '无法读取已保存模型')
  } finally {
    loading.value = false
  }
}

async function loadPresets(): Promise<void> {
  if (loadingPresets.value) return
  loadingPresets.value = true
  presetError.value = ''
  try {
    presets.value = await (props.personal ? personalApi.personalProviders() : listModelProviders())
  } catch (cause) {
    presetError.value = message(cause, '无法读取厂商列表')
  } finally {
    loadingPresets.value = false
  }
}

function clearFeedback(): void {
  error.value = ''
  checks.value = []
}

function clearCatalog(): void {
  models.value = []
  details.value = []
  modelQuery.value = ''
  catalogLoaded.value = false
}

function changeProvider(): void {
  // 清空上一家厂商的凭据和模型，避免把旧密钥发送到新地址。
  draft.value = { ...blankDraft(), base_url: selected.value?.base_url ?? '' }
  if (providerId.value === 'deepseek') {
    draft.value.provider = 'deepseek'
    draft.value.base_url = ''
  }
  manualModel.value = false
  clearCatalog()
  clearFeedback()
}

async function open(profile?: ModelProfile, address?: string): Promise<void> {
  if (editing.value || props.disabled || activation.value || busy.value) return
  returnFocus.value = document.activeElement instanceof HTMLElement ? document.activeElement : undefined
  edited.value = profile
  makeDefault.value = profile ? profile.active : !props.dialogOnly
  providerId.value = ''
  changeProvider()
  editing.value = true
  await nextTick()
  if (dialog.value?.showModal) dialog.value.showModal()
  else dialog.value?.setAttribute('open', '')
  if (!presets.value.length) await loadPresets()
  if (!editing.value) return
  if (address && !profile) {
    providerId.value = presets.value.find(item => item.base_url.replace(/\/+$/, '') === address)?.id ?? CUSTOM_PROVIDER
    changeProvider()
    if (providerId.value === CUSTOM_PROVIDER) draft.value.base_url = address
  }
  if (profile) {
    providerId.value = profile.provider === 'deepseek' ? 'deepseek'
      : presets.value.find(preset => preset.base_url.replace(/\/$/, '') === profile.base_url.replace(/\/$/, ''))?.id ?? CUSTOM_PROVIDER
    manualModel.value = true
    draft.value = { name: profile.name, provider: profile.provider, base_url: profile.base_url,
      model_id: profile.model_id, vision_model_id: profile.vision_model_id, api_key: '' }
  }
  await nextTick()
  supplier.value?.focus()
}

async function close(): Promise<void> {
  dialog.value?.close?.()
  editing.value = false
  edited.value = undefined
  providerId.value = ''
  changeProvider()
  await nextTick()
  if (returnFocus.value?.isConnected) returnFocus.value.focus()
  else addButton.value?.focus()
}

function keyChanged(): void {
  clearCatalog()
  if (automatic.value) {
    draft.value.model_id = ''
    draft.value.vision_model_id = ''
  }
  clearFeedback()
}

function toggleManual(): void {
  manualModel.value = !manualModel.value
  draft.value.model_id = ''
  draft.value.vision_model_id = ''
  clearFeedback()
}

async function fetchModels(): Promise<void> {
  if (!automatic.value || busy.value || props.disabled) return
  busy.value = 'fetch'
  clearFeedback()
  try {
    const address = selected.value?.base_url || draft.value.base_url
    details.value = await readModels(address, draft.value.api_key, props.personal)
    const items = details.value.map(item => item.id)
    models.value = items
    catalogLoaded.value = true
    if (!items.includes(draft.value.model_id)) draft.value.model_id = items.length === 1 ? items[0] : ''
    if (!items.includes(draft.value.vision_model_id)) draft.value.vision_model_id = ''
  } catch (cause) {
    error.value = message(cause, '无法获取模型列表')
  } finally {
    busy.value = undefined
  }
}

async function submit(action: 'test' | 'save'): Promise<void> {
  if (busy.value || props.disabled || activation.value || availability.value
    || !form.value?.reportValidity() || !draft.value.model_id) return
  busy.value = action
  clearFeedback()
  try {
    const name = draft.value.name || (selected.value ? selected.value.label + ' · ' + draft.value.model_id : draft.value.model_id)
    const payload = { ...draft.value, name: Array.from(name).slice(0, PROFILE_NAME_LENGTH).join('') }
    const editPayload = { ...payload, api_key: canKeepKey.value && !payload.api_key ? undefined : payload.api_key }
    if (action === 'test') {
      if (edited.value) {
        checks.value = await (props.personal ? personalApi.testEditedPersonalModel(edited.value.id, editPayload)
          : testEditedModelProfile(edited.value.id, editPayload))
      } else {
        checks.value = await (props.personal ? personalApi.testPersonalModel(payload) : testModelProfile(payload))
      }
    } else {
      if (props.personal) {
        applyPersonal(edited.value ? await personalApi.editPersonalModel(edited.value.id, editPayload, makeDefault.value)
          : await personalApi.addPersonalModel(payload, makeDefault.value))
        notice.value = makeDefault.value ? '已保存并设为我的默认模型。' : '已保存到我的模型。'
      } else if (edited.value) {
        const saved = await editModelProfile(edited.value.id, editPayload)
        profiles.value = profiles.value.map(item => item.id === saved.id ? saved : item)
        if (saved.active) emit('activated', await listConfigs())
        notice.value = '已更新「' + saved.name + '」。'
      } else {
        const saved = await addModelProfile(payload)
        profiles.value = [saved, ...profiles.value]
        notice.value = '已保存「' + saved.name + '」。'
      }
      await close()
      emit('saved')
    }
  } catch (cause) {
    error.value = message(cause, action === 'test' ? '连接测试失败' : '模型保存失败')
  } finally {
    busy.value = undefined
  }
}

async function activate(profile: ModelProfile): Promise<void> {
  if (props.disabled || activation.value || availability.value || busy.value) return
  activation.value = profile.id
  notice.value = ''
  loadError.value = ''
  emit('activating', true)
  try {
    if (props.personal) applyPersonal(await personalApi.activatePersonalModel(profile.id))
    else {
      const configs = await activateModelProfile(profile.id)
      profiles.value = profiles.value.map(item => ({ ...item, active: item.id === profile.id }))
      emit('activated', configs)
    }
    notice.value = '「' + profile.name + '」已设为默认模型。'
  } catch (cause) {
    loadError.value = message(cause, '切换默认模型失败')
  } finally {
    activation.value = undefined
    emit('activating', false)
  }
}

async function followShared(): Promise<void> {
  if (activation.value || busy.value) return
  activation.value = 'shared'
  loadError.value = ''
  try {
    applyPersonal(await personalApi.followSharedModel())
    notice.value = '已恢复跟随企业默认模型。'
  } catch (cause) {
    loadError.value = message(cause, '恢复空间默认模型失败')
  } finally { activation.value = undefined }
}

async function changeAvailability(profile: ModelProfile, event: Event): Promise<void> {
  const control = event.currentTarget as HTMLInputElement
  if (props.personal || props.disabled || availability.value || activation.value || busy.value) {
    control.checked = Boolean(profile.available_to_members)
    return
  }
  availability.value = profile.id
  notice.value = ''
  loadError.value = ''
  try {
    const available = await setModelAvailability(profile.id, control.checked)
    profiles.value = profiles.value.map(item => item.id === profile.id ? { ...item, available_to_members: available } : item)
    notice.value = available ? '「' + profile.name + '」已开放给成员。' : '「' + profile.name + '」已关闭成员选择。'
  } catch (cause) {
    control.checked = Boolean(profile.available_to_members)
    loadError.value = message(cause, '更新开放状态失败')
  } finally {
    availability.value = undefined
  }
}

defineExpose({ open })
onMounted(() => { if (!props.dialogOnly) void load() })
watch(() => props.revision, load)
</script>

<template>
  <section
    class="model-profiles"
    :aria-labelledby="dialogOnly ? undefined : elementId('model-profiles-title')"
  >
    <div
      v-if="!dialogOnly"
      class="model-profiles__default"
    >
      <span
        v-if="personal"
        class="model-profiles__tile"
        aria-hidden="true"
      >≋</span>
      <div>
        <p class="model-profiles__default-label">
          {{ personal ? '当前问答模型' : '当前企业默认模型' }}
        </p>
        <h2 :id="elementId('model-profiles-title')">
          {{ currentName }}
        </h2>
        <p v-if="currentEndpoint || currentProfile?.vision_model_id || currentVisionModel">
          <template v-if="currentModelId && currentModelId !== currentName">
            {{ currentModelId }} ·
          </template>{{ currentEndpoint }}
          <template v-if="currentProfile?.vision_model_id || currentVisionModel">
            · 图片 {{ currentProfile?.vision_model_id || currentVisionModel }}
          </template>
        </p>
      </div>
      <button
        v-if="!editing && !externalAdd"
        ref="addButton"
        type="button"
        :disabled="disabled || !!activation || !!availability"
        :aria-controls="elementId('add-model-form')"
        @click="open()"
      >
        {{ personal ? '添加我的模型' : '添加模型' }}
      </button>
    </div>

    <dialog
      v-if="editing"
      ref="dialog"
      class="model-profiles__dialog"
      :aria-labelledby="elementId('add-model-title')"
      @cancel.prevent="!busy && close()"
    >
      <form
        :id="elementId('add-model-form')"
        ref="form"
        class="model-profiles__form"
        :aria-labelledby="elementId('add-model-title')"
        @submit.prevent="submit('save')"
      >
        <h3 :id="elementId('add-model-title')">
          {{ edited ? (personal ? '编辑个人模型' : '编辑企业模型') : personal ? '添加我的模型' : '添加模型' }}
        </h3>
        <p v-if="personal">
          保存在个人账号下，使用个人 API Key 的额度。
        </p>
        <fieldset :disabled="disabled || !!busy || !!activation">
          <label :for="elementId('model-supplier')">厂商</label>
          <select
            :id="elementId('model-supplier')"
            ref="supplier"
            v-model="providerId"
            required
            @change="changeProvider"
          >
            <option value="">
              {{ loadingPresets ? '正在读取厂商…' : '选择 API Key 对应的厂商' }}
            </option>
            <option
              v-for="item in presets"
              :key="item.id"
              :value="item.id"
            >
              {{ item.label }}
            </option>
            <option
              v-if="!personal"
              :value="CUSTOM_PROVIDER"
            >
              自定义 OpenAI 兼容接口
            </option>
          </select>
          <p
            v-if="presetError"
            role="alert"
            class="model-profiles__error"
          >
            {{ presetError }}
            <button
              type="button"
              class="model-profiles__text-button"
              @click="loadPresets"
            >
              重试
            </button>
          </p>
          <div
            v-if="providerId"
            class="model-profiles__credentials"
          >
            <p
              v-if="selected"
              class="model-profiles__endpoint"
            >
              {{ selected.base_url }}
              <a
                :href="selected.docs_url"
                target="_blank"
                rel="noopener noreferrer"
              >官方文档 ↗</a>
            </p>
            <label v-if="providerId === CUSTOM_PROVIDER">Base URL
              <input
                v-model.trim="draft.base_url"
                type="url"
                maxlength="500"
                required
                placeholder="https://api.example.com/v1"
                @input="draft.api_key = ''; keyChanged()"
              />
            </label>
            <label :for="elementId('model-api-key')">API Key</label>
            <div class="model-profiles__key">
              <input
                :id="elementId('model-api-key')"
                v-model.trim="draft.api_key"
                type="password"
                autocomplete="new-password"
                maxlength="10000"
                :required="!canKeepKey && providerId !== CUSTOM_PROVIDER"
                :placeholder="canKeepKey ? '留空保留原凭据' : providerId === CUSTOM_PROVIDER ? '无鉴权时可留空' : '输入厂商提供的 API Key'"
                @input="keyChanged"
              />
              <button
                v-if="automatic"
                type="button"
                :disabled="providerId === CUSTOM_PROVIDER ? !draft.base_url : !draft.api_key"
                @click="fetchModels"
              >
                {{ busy === 'fetch' ? '获取中…' : '获取模型' }}
              </button>
            </div>
            <button
              v-if="providerId"
              type="button"
              class="model-profiles__text-button"
              @click="toggleManual"
            >
              {{ manualModel ? '从厂商获取模型' : '手动填写模型 ID' }}
            </button>
            <template v-if="automatic && catalogLoaded">
              <p role="status">
                {{ models.length ? '厂商返回 ' + models.length + ' 个模型' : '厂商未返回模型，可以手动填写模型 ID。' }}
              </p>
              <template v-if="models.length">
                <label v-if="models.length > SEARCH_THRESHOLD">搜索模型
                  <input
                    v-model.trim="modelQuery"
                    type="search"
                    placeholder="按模型 ID 搜索"
                  />
                </label>
                <label :for="elementId('discovered-model')">模型</label>
                <select
                  :id="elementId('discovered-model')"
                  v-model="draft.model_id"
                  required
                  @change="clearFeedback"
                >
                  <option value="">
                    {{ filteredModels.length ? '从厂商列表选择模型' : '没有匹配的模型' }}
                  </option>
                  <option
                    v-for="id in filteredModels"
                    :key="id"
                    :value="id"
                  >
                    {{ id }} · {{ details.find(item => item.id === id)?.kind }}{{ details.find(item => item.id === id)?.inferred ? '（推测）' : '' }}
                  </option>
                </select>
              </template>
            </template>
            <p v-if="automatic && selectedInfo">
              {{ modelLimits(selectedInfo) }}
            </p>
            <label v-if="!automatic">模型 ID
              <input
                v-model.trim="draft.model_id"
                maxlength="200"
                required
                @input="clearFeedback"
              />
            </label>
            <details
              v-if="draft.model_id"
              :open="!!edited"
            >
              <summary>名称与图片模型</summary>
              <label>显示名称
                <input
                  v-model.trim="draft.name"
                  maxlength="100"
                  placeholder="默认使用厂商和模型名称"
                />
              </label>
              <label v-if="draft.provider === 'openai_compatible'">图片模型（可选）
                <select
                  v-if="automatic"
                  v-model="draft.vision_model_id"
                  @change="clearFeedback"
                >
                  <option value="">不配置图片模型</option>
                  <option
                    v-for="id in models"
                    :key="id"
                    :value="id"
                  >
                    {{ id }}
                  </option>
                </select>
                <input
                  v-else
                  v-model.trim="draft.vision_model_id"
                  maxlength="200"
                  @input="clearFeedback"
                />
              </label>
            </details>
          </div>
        </fieldset>
        <label
          v-if="personal && !dialogOnly"
          class="model-profiles__make-default"
        >
          <input
            v-model="makeDefault"
            type="checkbox"
            :disabled="!!busy || edited?.active"
          />
          设为我的默认模型
        </label>
        <p
          v-if="error"
          class="model-profiles__error"
          role="alert"
        >
          {{ error }}
        </p>
        <ul
          v-if="checks.length"
          class="model-profiles__checks"
          role="status"
        >
          <li
            v-for="result in checks"
            :key="result.check"
            :class="{ 'model-profiles__error': !result.ok }"
          >
            {{ labels[result.check] }} · {{ result.message }}
          </li>
        </ul>
        <footer class="model-profiles__actions">
          <button
            type="button"
            class="model-profiles__secondary"
            :disabled="!!busy"
            @click="close"
          >
            取消
          </button>
          <button
            type="button"
            class="model-profiles__secondary"
            :disabled="disabled || !!busy || !!activation || !draft.model_id"
            @click="submit('test')"
          >
            {{ busy === 'test' ? '正在测试…' : '测试连接' }}
          </button>
          <button
            type="submit"
            :disabled="disabled || !!busy || !!activation || !draft.model_id"
          >
            {{ busy === 'save' ? '正在保存…' : '保存模型' }}
          </button>
        </footer>
      </form>
    </dialog>

    <div
      v-if="!dialogOnly"
      class="model-profiles__saved"
    >
      <h3>{{ personal ? '我的模型' : '企业模型池' }}</h3>
      <p v-if="!personal && profiles.length">
        开放后成员可在问答中选择该模型。
      </p>
      <p
        v-if="loadError"
        class="model-profiles__error"
        role="alert"
      >
        {{ loadError }}
        <button
          type="button"
          class="model-profiles__text-button"
          @click="load"
        >
          重试
        </button>
      </p>
      <p
        v-if="loading"
        role="status"
      >
        正在读取模型…
      </p>
      <p v-else-if="!loading && !profiles.length && !loadError">
        {{ personal ? '添加模型后可在这里切换默认模型。' : '添加模型后可在这里设置企业默认和成员开放状态。' }}
      </p>
      <ul
        v-else-if="profiles.length"
        :id="elementId(personal ? 'personal-models-list' : 'enterprise-models-list')"
        class="model-profiles__list"
      >
        <li
          v-for="profile in profiles"
          :key="profile.id"
          class="model-profiles__row"
        >
          <span
            v-if="personal"
            class="model-profiles__tile"
            aria-hidden="true"
          >≋</span>
          <div>
            <strong>{{ profile.name || profile.model_id }}</strong>
            <p>
              {{ profile.model_id }} · {{ providerLabel(profile) }}{{ personal ? ' · 个人 API Key' : ` · 已绑定 ${profile.reference_count ?? 0} 个知识库` }}
            </p>
          </div>
          <label
            v-if="!personal"
            class="model-profiles__availability"
          >
            <input
              type="checkbox"
              :aria-label="'开放给成员：' + profile.name"
              :checked="profile.available_to_members"
              :disabled="disabled || !!activation || !!availability || !!busy"
              @change="changeAvailability(profile, $event)"
            />
            {{ availability === profile.id ? '正在保存…' : profile.available_to_members ? '已开放' : '未开放' }}
          </label>
          <button
            type="button"
            class="model-profiles__secondary"
            :disabled="disabled || !!activation || !!availability || !!busy"
            @click="open(profile)"
          >
            编辑
          </button>
          <button
            type="button"
            class="model-profiles__secondary"
            :disabled="disabled || !!activation || !!availability || !!busy || profile.active || /rerank|cross-encoder/i.test(profile.model_id)"
            @click="activate(profile)"
          >
            {{ /rerank|cross-encoder/i.test(profile.model_id) ? '专用重排' : activation === profile.id ? '正在切换…' : profile.active ? (personal ? '我的默认' : '企业默认') : personal ? '设为我的默认' : '设为默认' }}
          </button>
        </li>
      </ul>
      <div
        v-if="personal"
        :id="elementId('shared-models-list')"
        class="model-profiles__shared"
        :aria-labelledby="elementId('shared-models-title')"
      >
        <h3 :id="elementId('shared-models-title')">
          企业默认模型
        </h3>
        <div
          v-if="shared"
          class="model-profiles__row"
        >
          <span
            class="model-profiles__tile"
            aria-hidden="true"
          >企</span>
          <div><strong>{{ shared.name || shared.model_id || '尚未配置公共模型' }}</strong><p>{{ shared.model_id }} · 企业 API Key</p></div>
          <button
            type="button"
            class="model-profiles__secondary"
            :disabled="!!activation || !!busy || !currentProfile"
            @click="followShared"
          >
            {{ activation === 'shared' ? '正在切换…' : currentProfile ? '跟随企业默认' : '正在跟随企业默认' }}
          </button>
        </div>
      </div>
      <p
        v-if="notice"
        class="model-profiles__notice"
        role="status"
      >
        {{ notice }}
      </p>
    </div>
  </section>
</template>

<style scoped lang="scss">
@use '../styles/variables' as *;

.model-profiles {
  h2, h3, p, ul { margin: 0; }
  h2 { font-size: 22px; line-height: 1.3; overflow-wrap: anywhere; }
  h3 { font-size: 16px; font-weight: 650; }
  p { color: $muted; font-size: 13px; line-height: 1.55; overflow-wrap: anywhere; }
  a { color: $green; }
  button {
    min-height: 40px; padding: 8px 14px; border: 1px solid $green;
    border-radius: $control-radius; background: $green; color: $on-green; font-size: 13px;
    &:enabled:hover { background: $green-hover; }
    &:disabled { opacity: .55; }
  }
  button.model-profiles__secondary, button.model-profiles__text-button {
    background: transparent; color: $green; border-color: $line;
    &:enabled:hover { background: $selection; }
  }
  button.model-profiles__text-button { min-height: 34px; border-color: transparent; padding-inline: 4px; justify-self: start; }
  &__tile { flex: none; display: grid; place-items: center; width: 44px; height: 44px; border-radius: 12px; color: $green; background: $selection; font-size: 23px; }
  &__default {
    display: flex; justify-content: space-between; align-items: center; gap: 16px;
    padding: 22px; border: 1px solid $line; border-radius: $panel-radius; background: $hero;
    > div { flex: 1; min-width: 0; }
    button { flex: none; }
    h2 + p { margin-top: 5px; }
    p.model-profiles__default-label { color: $green; margin-bottom: 5px; font-weight: 650; }
  }
  &__shared { margin-top: 24px; h3 { margin-bottom: 10px; } }
  &__saved { margin-top: 25px; border-top: 1px solid $line; padding: 18px 2px 5px; }
  &__saved h3 + p { margin-top: 9px; }
  ul.model-profiles__list { padding: 0; margin-top: 8px; list-style: none; }
  &__row {
    display: flex; justify-content: space-between; align-items: center; gap: 14px;
    padding: 16px; border: 1px solid $line; border-radius: $control-radius; background: $surface; overflow-wrap: anywhere;
    + .model-profiles__row { margin-top: 10px; }
    > div { flex: 1; min-width: 0; }
    strong { font-size: 14px; }
    button { flex: none; }
  }
  &__dialog { width: min(520px, calc(100% - 32px)); max-height: 88dvh; margin: auto; border: 0; border-radius: 16px; padding: 0; background: $surface; color: $ink; box-shadow: 0 16px 60px #173e3430; &::backdrop { background: #122e2460; } }
  &__form {
    margin: 0; padding: 20px; display: grid; gap: 12px;
    border: 1px solid $line; border-radius: $panel-radius; background: $surface;
    fieldset, .model-profiles__credentials { display: grid; gap: 9px; padding: 0; margin: 0; border: 0; min-width: 0; }
    label, summary { font-size: 13px; color: $ink; }
    label > input, label > select { display: block; margin-top: 6px; }
    input, select {
      width: 100%; max-width: 100%; min-width: 0; min-height: 40px; padding: 8px 10px;
      border: 1px solid $line; border-radius: $control-radius; background: $paper; color: $ink; font: inherit;
    }
    input::placeholder { color: $muted; }
    input[type='password']::-ms-reveal { display: none; }
    details { padding: 8px 0 0; }
    details label { display: block; margin-top: 10px; }
    summary { color: $green; cursor: pointer; }
  }
  &__endpoint { display: flex; flex-wrap: wrap; gap: 4px 12px; }
  &__key { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 8px; }
  &__actions { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 8px; }
  &__checks { padding: 0; list-style: none; color: $green; font-size: 13px; }
  p.model-profiles__notice { margin-top: 10px; color: $log-success; }
  &__error { color: $log-error !important; }
  &__make-default { display: flex; align-items: center; gap: 8px; font-size: 13px; }
  &__availability { display: inline-flex; align-items: center; gap: 6px; flex: none; color: $muted; }
  &__availability input { min-height: 0; margin: 0; }
  .model-profiles__make-default input { width: 16px; min-height: 16px; margin: 0; accent-color: $green; }
  @media (max-width: 520px) {
    &__default { align-items: flex-start; flex-direction: column; padding: 16px; }
    &__form { padding: 14px; }
    &__form input, &__form select { font-size: 16px; }
    &__row { align-items: flex-start; flex-direction: column; }
  }
}
</style>
