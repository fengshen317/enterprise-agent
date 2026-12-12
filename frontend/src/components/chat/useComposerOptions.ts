import { computed, onScopeDispose, ref, watch, type ComputedRef, type Ref } from 'vue'
import { compressContext, getComposerOptions, getContextUsage, type ComposerOption, type ComposerOptions, type ComposerSelection, type ContextUsage } from '../../api/chatComposer'
import { activatePersonalModel, followSharedModel, listPersonalModels, type PersonalModels } from '../../api/personalModels'

export function useComposerOptions(id: ComputedRef<string>, scope: ComputedRef<string>, agent: Ref<string | null>, input: Ref<string>) {
  const models = ref<PersonalModels | null>(null)
  const options = ref<ComposerOptions | null>(null)
  const usage = ref<ContextUsage | null>(null)
  const selection = ref<ComposerSelection>({})
  const modelError = ref('')
  const optionError = ref('')
  const usageError = ref('')
  const compressing = ref(false)
  const notice = ref('')
  const drafts = new Map<string, ComposerSelection>()
  let alive = true
  let optionsRevision = 0
  let usageRevision = 0
  let modelsRevision = 0
  let compressionRevision = 0
  const message = (e: unknown) => e instanceof Error ? e.message : '读取失败，请重试'
  const profileKey = computed(() => 'ea-chat-selection:' + scope.value)
  function save(next: ComposerSelection, key = profileKey.value): void {
    if (key === profileKey.value) selection.value = next
    drafts.set(key, next)
    try { sessionStorage.setItem(key, JSON.stringify(next)) } catch { /* 隐私模式下保留内存草稿。 */ }
  }
  function restore(key: string): void {
    let saved = drafts.get(key)
    if (!saved) {
      try {
        const stored = sessionStorage.getItem(key)
        const raw = JSON.parse(stored ?? '{}') as ComposerSelection
        saved = {
          ...(typeof raw.model === 'string' ? { model: raw.model } : {}),
          ...(Array.isArray(raw.skills) ? { skills: raw.skills.filter(item => typeof item === 'string') } : {}),
          ...(Array.isArray(raw.connectors) ? { connectors: raw.connectors.filter(item => typeof item === 'string') } : {}),
        }
        if (stored !== null) drafts.set(key, saved)
      } catch { saved = {} }
    }
    selection.value = saved
  }
  const savingDefault = ref(false)
  async function changeDefault(event: Event): Promise<void> {
    const field = event.target as HTMLSelectElement
    const key = field.value
    // 由服务端确认后再显示新默认，保留当前会话显式指定的模型。
    field.value = defaultModel.value
    if (savingDefault.value || key === defaultModel.value) return
    if (key !== 'shared' && !models.value?.profiles.some(p => p.id === key)) return
    savingDefault.value = true
    modelError.value = ''
    ++modelsRevision
    try {
      const updated = await (key === 'shared' ? followSharedModel() : activatePersonalModel(key))
      if (alive) models.value = updated
    } catch (e) {
      if (alive) modelError.value = message(e)
    } finally { savingDefault.value = false }
  }
  async function refreshModels(): Promise<void> {
    if (savingDefault.value) return
    const token = ++modelsRevision
    modelError.value = ''
    try {
      const result = await listPersonalModels()
      if (alive && token === modelsRevision) models.value = result
    } catch (e) { if (alive && token === modelsRevision) modelError.value = message(e) }
  }
  async function refreshOptions(): Promise<void> {
    const token = ++optionsRevision
    options.value = null
    optionError.value = ''
    try {
      const result = await getComposerOptions(agent.value)
      if (!alive || token !== optionsRevision) return
      options.value = result
      for (const kind of ['skills', 'connectors'] as const) {
        const keys = selection.value[kind]
        if (!keys?.length) continue
        const kept = keys.filter(key => result[kind].some(item => item.key === key))
        if (kept.length !== keys.length) save({ ...selection.value, [kind]: kept })
      }
    } catch (e) { if (alive && token === optionsRevision) optionError.value = message(e) }
  }
  async function refreshUsage(): Promise<void> {
    const token = ++usageRevision
    const key = profileKey.value
    const initial = selection.value
    usageError.value = ''
    if (!id.value) { usage.value = null; return }
    try {
      const result = await getContextUsage(id.value)
      if (!alive || token !== usageRevision || key !== profileKey.value) return
      usage.value = result
      if (result.model && selection.value === initial && !drafts.has(key) && !initial.model) {
        save({ ...initial, model: result.model })
      }
    } catch (e) { if (alive && token === usageRevision) usageError.value = message(e) }
  }
  async function compress(): Promise<void> {
    if (compressing.value || !usage.value?.can_compress || !id.value) return
    const token = ++compressionRevision
    ++usageRevision
    compressing.value = true
    usageError.value = ''
    const before = usage.value.characters
    try {
      const result = await compressContext(id.value, selection.value.model)
      if (alive && token === compressionRevision) {
        usage.value = result
        notice.value = `历史已压缩，${before.toLocaleString()} → ${result.characters.toLocaleString()} 字符。原消息保留。`
      }
    } catch (e) { if (alive && token === compressionRevision) usageError.value = message(e) }
    finally { if (alive && token === compressionRevision) compressing.value = false }
  }
  function toggle(kind: 'skills' | 'connectors', key: string): void {
    const keys = selection.value[kind] ?? []
    save({ ...selection.value, [kind]: keys.includes(key) ? keys.filter(item => item !== key) : [...keys, key] })
  }
  const chosen = computed(() => (['skills', 'connectors'] as const).flatMap(kind =>
    (options.value?.[kind] ?? []).filter(item => selection.value[kind]?.includes(item.key)).map(item => ({ ...item, kind }))))
  const enterpriseModelKey = (id: string): string => 'enterprise:' + id
  const modelOptions = computed<ComposerOption[]>(() => models.value ? [
    ...models.value.profiles.map(profile => ({ key: profile.id, name: profile.model_id })),
    { key: 'shared', name: models.value.shared_default.model_id },
    ...(models.value.enterprise_models ?? []).map(profile => ({ key: enterpriseModelKey(profile.id), name: profile.model_id })),
  ] : [])
  const defaultModel = computed(() => models.value?.profiles.find(item => item.active)?.id ?? 'shared')
  const modelKey = computed(() => selection.value.model ?? defaultModel.value)
  const modelName = computed(() => modelOptions.value.find(item => item.key === modelKey.value)?.name
    ?? (selection.value.model ? '所选模型不可用' : modelError.value ? '模型读取失败' : '读取模型…'))
  const capacity = computed(() => usage.value?.capacity ?? options.value?.capacity ?? 0)
  const inputCharacters = computed(() => Array.from(input.value).length)
  const used = computed(() => (usage.value?.characters ?? 0) + inputCharacters.value)
  const percent = computed(() => capacity.value && (!id.value || usage.value) ? Math.round(100 * used.value / capacity.value) : null)
  function payload(): ComposerSelection {
    return {
      ...(selection.value.model ? { model: selection.value.model } : {}),
      ...(selection.value.skills?.length ? { skills: [...selection.value.skills] } : {}),
      ...(selection.value.connectors?.length ? { connectors: [...selection.value.connectors] } : {}),
    }
  }
  watch(profileKey, key => {
    restore(key)
    usage.value = null; notice.value = ''; compressing.value = false; ++compressionRevision
    void refreshUsage()
  }, { immediate: true, flush: 'sync' })
  watch([agent, profileKey], refreshOptions, { immediate: true })
  void refreshModels()
  onScopeDispose(() => { alive = false })
  return { models, options, usage, selection, modelName, modelKey, modelOptions, defaultModel, optionError, modelError,
    usageError, compressing, notice, chosen, capacity, inputCharacters, used, percent, refreshUsage, refreshOptions,
    refreshModels, changeDefault, savingDefault, compress, save, toggle, payload, enterpriseModelKey }
}
