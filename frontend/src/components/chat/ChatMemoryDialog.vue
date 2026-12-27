<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import type { Message } from '../../api/chat'
import {
  deleteMemory, getMemories, saveMemory, switchMemory, updateMemory,
  type MemoryChoice, type MemoryEntry, type MemoryLibrary, type MemoryReference,
} from '../../api/chatMemory'
import { ApiError } from '../../api/client'
import ChatDialog from './ChatDialog.vue'

const props = defineProps<{
  conversationId: string
  projectId?: string
  proposal?: string
  manageOnly?: boolean
  command?: boolean
  refs?: MemoryReference[]
  skipped?: Message['memory_skipped']
  choice?: MemoryChoice
}>()
const emit = defineEmits<{
  close: []
  send: []
  saved: [entry: MemoryEntry, enabled: boolean]
  choose: [choice: MemoryChoice | undefined]
}>()
type Screen = 'manage' | 'edit' | 'review' | 'once'
const screen = ref<Screen>(props.refs ? 'review' : props.proposal !== undefined ? 'edit' : 'manage')
const library = ref<MemoryLibrary>()
const pending = ref(false)
const error = ref('')
const outdated = ref(false)
const notice = ref('')
const project = ref(false)
const editing = ref<MemoryEntry>()
const removing = ref('')
const editor = ref<HTMLTextAreaElement>()
const draft = ref(props.proposal ?? '')
const paused = ref(props.choice?.enabled === false)
const excluded = ref(new Set(props.choice?.excluded_ids ?? []))
const scopeId = computed(() => project.value ? library.value?.project_id ?? null : null)
const items = computed(() => library.value?.items.filter(item => item.project_id === scopeId.value) ?? [])
const active = computed(() => items.value.filter(item => item.enabled).length)
const size = computed(() => Array.from(draft.value.trim()).length)
const title = computed(() => {
  if (screen.value === 'review') return '本次回答与记忆'
  if (screen.value === 'once') return '下次提问'
  if (screen.value === 'edit') return editing.value ? '编辑记忆' : '保存为记忆'
  return '长期记忆'
})
const skipTip = computed(() => ({
  paused: '你已为本次提问暂停长期记忆。',
  excluded: '你已排除本次可用的记忆。',
  budget: '上下文空间有限，部分记忆未加入本次提问。',
})[props.skipped ?? 'paused'])
// 历史记录只有引用。当前版本不匹配时不可用新正文替代当时的内容。
const reviewed = computed(() => {
  let count = 0
  const all = library.value?.items ?? []
  const refs = screen.value === 'review' ? props.refs : all.filter(item => item.enabled)
    .map(item => ({ id: item.id, version: item.version, scope: item.project_id ? 'project' : 'personal' }))
  return (refs ?? []).map(ref => {
    const item = all.find(row => row.id === ref.id)
    const reason = !item ? '已删除或已不在当前项目' : item.version !== ref.version ? '已修改' : ''
    return { ...ref, reason, text: reason ? '' : item?.content, index: reason || !item?.enabled ? 0 : ++count }
  })
})
let alive = true
onBeforeUnmount(() => { alive = false })
onMounted(refresh)

function move(to: Screen): void {
  screen.value = to
  removing.value = notice.value = error.value = ''
  outdated.value = false
  if (to === 'edit') void nextTick(() => editor.value?.focus())
}
async function perform(action: () => Promise<void>): Promise<void> {
  if (pending.value) return
  pending.value = true
  error.value = notice.value = ''
  outdated.value = false
  try {
    await action()
  } catch (cause) {
    error.value = cause instanceof ApiError ? cause.message : '操作未完成，请稍后重试'
    outdated.value = cause instanceof ApiError && ['MEMORY_CHANGED', 'MEMORY_NOT_FOUND'].includes(cause.apiCode ?? '')
  } finally {
    pending.value = false
  }
}
function refresh(): void {
  void perform(async () => {
    const data = await getMemories(props.conversationId, props.projectId)
    if (!alive) return
    library.value = data
    project.value = !!data.project_id
    if (editing.value || removing.value) move('manage')
    if (screen.value === 'edit') await nextTick(() => editor.value?.focus())
  })
}
function startEdit(entry?: MemoryEntry): void {
  editing.value = entry
  draft.value = entry?.content ?? ''
  move('edit')
}
function cancelEdit(): void {
  if (props.proposal !== undefined) emit('close')
  else move('manage')
}
function replace(entry: MemoryEntry): void {
  const data = library.value
  if (data) data.items = [entry, ...data.items.filter(item => item.id !== entry.id)]
}
function toggle(): void {
  const data = library.value
  if (data) void perform(async () => { data.enabled = await switchMemory(!data.enabled) })
}
function changeStatus(item: MemoryEntry): void {
  void perform(async () => {
    replace(await updateMemory(item, { enabled: !item.enabled }))
    notice.value = item.enabled ? '已停用这条记忆' : '已启用这条记忆'
  })
}
function forget(item: MemoryEntry): void {
  void perform(async () => {
    await deleteMemory(item)
    if (library.value) library.value.items = library.value.items.filter(entry => entry.id !== item.id)
    removing.value = ''
    notice.value = '已删除这条记忆'
  })
}
// 这里先给误粘凭据的用户就地提示，服务端仍独立校验所有入口。
const secret = /(?:密码|口令|验证码|密钥|访问令牌|password|passwd|api[-_ ]?key|access[-_ ]?token|secret|authorization)\s*(?:是|为|[:：=])\s*\S|(?:\bBearer\s+|\bsk-)[a-z0-9._-]{8,}|-----BEGIN [\w ]*PRIVATE KEY-----/i
function save(): void {
  const data = library.value
  const content = draft.value.trim()
  if (!data || !content || size.value > data.max_content) return
  if (secret.test(content) || content.includes('\0')) {
    error.value = '请移除密码、密钥或验证码后再保存。'
    return
  }
  void perform(async () => {
    const item = editing.value
      ? await updateMemory(editing.value, { content })
      : await saveMemory({ project_id: scopeId.value, content })
    if (!alive) return
    if (props.proposal !== undefined) return emit('saved', item, data.enabled)
    replace(item)
    move('manage')
    notice.value = '已保存' + (item.project_id ? '项目记忆' : '个人记忆')
  })
}
function choose(): void {
  const ids = [...excluded.value]
  emit('choose', paused.value ? { enabled: false } : ids.length ? { excluded_ids: ids } : undefined)
}
function check(id: string, checked: boolean): void {
  if (checked) excluded.value.delete(id)
  else excluded.value.add(id)
}
</script>

<template>
  <ChatDialog
    class="chat-memory"
    :title="title"
    @close="(!pending || !library) && emit('close')"
  >
    <div
      v-if="!library"
      role="status"
    >
      <p v-if="pending">
        正在读取记忆…
      </p>
      <button
        v-else
        type="button"
        @click="refresh"
      >
        重新读取
      </button>
    </div>
    <fieldset
      v-else
      class="chat-memory__body"
      :disabled="pending"
    >
      <template v-if="screen === 'manage'">
        <div class="chat-memory__bar">
          <div>
            <strong>使用长期记忆</strong>
            <p>{{ library.enabled ? '本空间的网页问答会将适用的记忆发给所选模型。' : '已关闭。保留已存内容，后续提问不再使用。' }}</p>
          </div>
          <button
            type="button"
            class="chat-memory__switch"
            role="switch"
            :aria-checked="library.enabled"
            aria-label="使用长期记忆"
            @click="toggle"
          >
            <span />
          </button>
        </div>
      </template>
      <template v-if="screen === 'manage' || screen === 'edit'">
        <div class="chat-memory__bar chat-memory__bar--scope">
          <div
            v-if="library.project_id && (screen === 'manage' || !editing)"
            class="chat-memory__scope"
            role="group"
            aria-label="记忆范围"
          >
            <button
              type="button"
              :aria-pressed="project"
              @click="project = true; move(screen)"
            >
              项目记忆
            </button>
            <button
              type="button"
              :aria-pressed="!project"
              @click="project = false; move(screen)"
            >
              个人记忆
            </button>
          </div>
          <strong v-else>{{ project ? '项目记忆' : '个人记忆' }}</strong>
          <button
            v-if="screen === 'manage'"
            type="button"
            class="chat-memory__primary"
            @click="startEdit()"
          >
            ＋ 添加记忆
          </button>
        </div>
        <p v-if="project">
          仅你在「{{ library.project_name }}」的对话中可用。
        </p>
        <p v-else>
          仅你可用，适用于此工作空间内的所有项目和未分类对话。
        </p>
      </template>
      <template v-if="screen === 'manage'">
        <p
          v-if="!items.length"
          class="chat-memory__empty"
        >
          还没有{{ project ? '项目' : '个人' }}记忆。可以保存常用的回答格式或工作背景。
        </p>
        <ul v-else>
          <li
            v-for="(item, i) in items"
            :key="item.id"
            class="chat-memory__item"
          >
            <div class="chat-memory__text">
              {{ item.content }}
            </div>
            <div
              v-if="removing === item.id"
              class="chat-memory__actions"
            >
              <p>永久删除这条记忆？已有对话会保留。</p>
              <button
                type="button"
                @click="removing = ''"
              >
                取消
              </button>
              <button
                type="button"
                class="chat-memory__primary"
                @click="forget(item)"
              >
                确认删除
              </button>
            </div>
            <div
              v-else
              class="chat-memory__actions"
            >
              <button
                type="button"
                class="chat-memory__status"
                :aria-pressed="item.enabled"
                :aria-label="(item.enabled ? '停用记忆 ' : '启用记忆 ') + (i + 1)"
                @click="changeStatus(item)"
              >
                {{ item.enabled ? '已启用' : '已停用' }}
              </button>
              <button
                type="button"
                :aria-label="'编辑记忆 ' + (i + 1)"
                @click="startEdit(item)"
              >
                编辑
              </button>
              <button
                type="button"
                :aria-label="'删除记忆 ' + (i + 1)"
                @click="removing = item.id"
              >
                删除
              </button>
            </div>
          </li>
        </ul>
        <div class="chat-memory__footer">
          <small>已启用 {{ active }}/{{ library.max_active }} · 已保存 {{ items.length }}/{{ library.max_per_scope }}</small>
          <button
            v-if="!manageOnly"
            type="button"
            :disabled="!library.enabled"
            class="chat-memory__outline"
            @click="move('once')"
          >
            仅调整下次提问
          </button>
        </div>
      </template>
      <form
        v-else-if="screen === 'edit'"
        @submit.prevent="save"
      >
        <textarea
          ref="editor"
          v-model="draft"
          rows="5"
          aria-label="记忆内容"
          placeholder="例如，周报先写结论和环比，再用表格对比各条产线。"
        />
        <div class="chat-memory__bar">
          <p>启用后会提供给问答模型，请勿填写敏感信息。</p>
          <small :class="{ 'chat-memory__error': size > library.max_content }">{{ size }}/{{ library.max_content }}</small>
        </div>
        <p v-if="!library.enabled">
          长期记忆已关闭，保存后不会自动启用。
        </p>
        <div class="chat-memory__footer">
          <button
            v-if="command"
            type="button"
            class="chat-memory__send"
            :disabled="draft !== proposal || secret.test(draft)"
            title="放弃保存，按输入框的原文发起普通问答"
            @click="emit('send')"
          >
            仅发送原问题
          </button>
          <button
            type="button"
            @click="cancelEdit"
          >
            取消
          </button>
          <button
            type="submit"
            class="chat-memory__primary"
            :disabled="!size || size > library.max_content"
          >
            {{ editing ? '保存修改' : '确认保存' }}
          </button>
        </div>
      </form>
      <template v-else>
        <template v-if="screen === 'review'">
          <p v-if="skipped">
            {{ skipTip }}
          </p>
          <p v-if="refs?.length">
            本次提供给模型的记忆共 {{ refs.length }} 条。勾选仅影响下次提问。
          </p>
        </template>
        <p v-else>
          选择下次可用的记忆。发送成功后自动恢复默认设置。
        </p>
        <ul>
          <li
            v-for="item in reviewed"
            :key="item.id"
            class="chat-memory__item"
          >
            <label>
              <input
                v-if="item.index && library.enabled"
                type="checkbox"
                :checked="!paused && !excluded.has(item.id)"
                :disabled="paused"
                :aria-label="'下次提问使用记忆 ' + item.index"
                @change="check(item.id, ($event.target as HTMLInputElement).checked)"
              />
              <span>
                <small>{{ item.scope === 'project' ? '项目记忆' : '个人记忆' }}{{ item.reason ? ' · ' + item.reason : '' }}</small>
                <span class="chat-memory__text">{{ item.text }}</span>
              </span>
            </label>
          </li>
        </ul>
        <label
          v-if="library.enabled"
          class="chat-memory__pause"
        ><input
          v-model="paused"
          type="checkbox"
        />下次提问不使用长期记忆</label>
        <p v-else>
          长期记忆已关闭。
        </p>
        <p>已有对话内容仍会保留在上下文中。</p>
        <div class="chat-memory__footer">
          <button
            type="button"
            @click="move('manage')"
          >
            管理记忆
          </button>
          <button
            v-if="library.enabled"
            type="button"
            class="chat-memory__primary"
            @click="choose"
          >
            应用到下次提问
          </button>
        </div>
      </template>
    </fieldset>
    <p
      v-if="error"
      class="chat-memory__error"
      role="alert"
    >
      {{ error }}
      <button
        v-if="outdated"
        type="button"
        @click="refresh"
      >
        刷新列表
      </button>
    </p>
    <p
      v-if="notice"
      role="status"
    >
      {{ notice }}
    </p>
  </ChatDialog>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;

.chat-memory.chat-dialog {
  width: min(534px, calc(100vw - 24px)); max-height: 90dvh; border-radius: 20px;
  box-shadow: 0 15px 70px rgb(0 0 0 / 16%); font-size: 14px; line-height: 1.6; overscroll-behavior: contain;

  &::backdrop { background: rgb(0 0 0 / 40%); }
  :deep(.chat-dialog__body) { padding: clamp(16px, 4vw, 26px); }
  :deep(header) { margin-bottom: 18px; }
  :deep(header button) { border-radius: 50%; &:hover { background: $sidebar; } }
  p, small { color: $muted; font-size: 13px; margin: 0; overflow-wrap: anywhere; }
  small { font-size: 12px; display: block; }
  .chat-memory__footer small { margin-right: auto; }
  p.chat-memory__error, .chat-memory__error { color: $log-error; }
  p[role] { margin-top: 10px; }
  ul { list-style: none; padding: 0; margin: 16px 0; }
  button {
    color: $ink; border: 0; background: transparent; border-radius: 18px; padding: 7px 12px;
    min-height: 34px; font: inherit; line-height: 1.4; font-size: 13px; cursor: pointer;
    &:enabled:hover { background: $sidebar; }
    &:disabled { opacity: .5; cursor: default; }
    &:focus-visible { outline: 2px solid $ink; outline-offset: 2px; }
    &.chat-memory__primary { color: $surface; background: $ink; &:enabled:hover { opacity: .84; } }
    &.chat-memory__outline { border: 1px solid $line; }
    &.chat-memory__switch {
      display: flex; align-items: center; flex-shrink: 0; width: 40px; min-height: 24px; background: $muted; padding: 3px;
      &[aria-checked=true] { background: $ink; justify-content: end; }
      span { height: 18px; width: 18px; border-radius: 50%; background: $surface; }
    }
  }
  label { display: flex; gap: 10px; align-items: flex-start; cursor: pointer; }
  input { accent-color: $ink; width: 16px; height: 16px; flex: none; margin: 3px 0 0; }
  textarea {
    padding: 14px; background: $paper; color: $ink; border: 1px solid $line; border-radius: 14px;
    margin: 16px 0 4px; resize: vertical; min-height: 110px; width: 100%; box-sizing: border-box; font: inherit;
    &:focus { outline: 1px solid $ink; }
  }
}
.chat-memory {
  &__body { margin: 0; border: 0; min-width: 0; padding: 0; }
  &__bar, &__actions, &__footer { display: flex; align-items: center; gap: 8px; justify-content: space-between; }
  &__bar--scope { flex-wrap: wrap; margin-bottom: 9px; }
  &__bar + &__bar--scope { margin-top: 19px; padding-top: 18px; border-top: 1px solid $line; }
  &__scope {
    display: flex; align-items: center; padding: 3px; background: $sidebar; border-radius: 25px;
    button[aria-pressed=true] { background: $surface; box-shadow: 0 1px 4px rgb(0 0 0 / 9%); }
  }
  &__text { display: block; white-space: pre-wrap; overflow-wrap: anywhere; }
  &__item { border-top: 1px solid $line; padding: 14px 0 9px; }
  &__actions {
    flex-wrap: wrap; margin: 7px -8px 0; gap: 0; justify-content: end;
    p { flex: auto; padding-left: 8px; }
    button { color: $muted; padding: 5px 9px; min-height: 30px; }
  }
  &__status {
    margin-right: auto;
    &::before { display: inline-block; content: ''; margin-right: 6px; width: 6px; height: 6px; border: 1px solid $muted; border-radius: 50%; }
    &[aria-pressed=true]::before { background: $ink; border-color: $ink; }
  }
  &__empty { padding: 26px 0 12px; }
  &__pause { margin-bottom: 6px; }
  &__footer {
    margin-top: 16px; border-top: 1px solid $line; padding-top: 16px; flex-wrap: wrap; justify-content: end;
  }
  &__send { margin-right: auto; }
}
@media (max-width: 370px) {
  .chat-memory.chat-dialog .chat-memory__bar--scope button { padding-inline: 8px; }
  .chat-memory__footer { gap: 10px; }
}
</style>
