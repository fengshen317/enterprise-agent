<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  clearCloudBrowserLogin, closeCloudBrowser, createBrowserPairing, getBrowserCapabilities, getCloudBrowserSession,
  listCloudBrowserSessions, listLocalBrowserResults, readCloudBrowser, sendCloudBrowserInput, startCloudBrowser, type BrowserCapabilities, type BrowserPairing,
  type BrowserResult, type CloudBrowserInput, type CloudBrowserSession,
} from '../../api/browser'
import BrowserResultTable from './BrowserResultTable.vue'
import ChatDialog from './ChatDialog.vue'
import { browserError, browserSessionGone, useCloudBrowserPreview } from './useCloudBrowserPreview'

type Mode = 'local' | 'cloud'
type Operation = 'capabilities' | 'pair' | 'local' | 'cloud-list' | 'resume' | 'start' | 'input' | 'read' | 'close' | 'clear-login'

const props = defineProps<{ useResult: (result: BrowserResult) => boolean }>()
const emit = defineEmits<{ close: [] }>()

const maxColumnCount = 20
const maxColumnLength = 80
const maxRemoteTextLength = 1024
const maxAccountLength = 128
const maxTargetLength = 2048
const remoteKeys = new Set(['Enter', 'Backspace', 'Delete', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'])
const keyButtons = [
  { label: 'Tab', key: 'Tab' },
  { label: '回车', key: 'Enter' },
  { label: '退格', key: 'Backspace' },
  { label: '退出键', key: 'Escape' },
]

const capabilities = ref<BrowserCapabilities | null>(null)
const mode = ref<Mode>('local')
const busy = ref<Operation | null>(null)
const error = ref('')
const notice = ref('')
const dismissRequested = ref(false)
const pairing = ref<BrowserPairing | null>(null)
const localResults = ref<BrowserResult[]>([])
const localSelection = ref('')
const localResult = computed(() => localResults.value.find(result => result.id === localSelection.value))
const cloudResult = ref<BrowserResult | null>(null)
const cloudSessions = ref<CloudBrowserSession[]>([])
const cloudSelection = ref('')
const session = ref<CloudBrowserSession | null>(null)
const target = ref('')
const columnInput = ref('')
const account = ref('')
const reuse = ref(false)
const remoteText = ref('')
const frameImage = ref<HTMLImageElement | null>(null)
let alive = true

const previewPaused = computed(() => mode.value !== 'cloud' || !!busy.value || dismissRequested.value)
const { frame, previewError } = useCloudBrowserPreview(session, previewPaused, endSession)

function endSession(message: string): void {
  if (session.value) removeSession(session.value.id)
  session.value = null
  remoteText.value = ''
  error.value = message
}

async function run<T>(operation: Operation, work: () => Promise<T>): Promise<T | undefined> {
  if (busy.value) return undefined
  busy.value = operation
  error.value = ''
  notice.value = ''
  try {
    return await work()
  } catch (reason) {
    if (alive) {
      if ((operation === 'input' || operation === 'read') && browserSessionGone(reason)) endSession(browserError(reason))
      else error.value = browserError(reason)
    }
  } finally {
    busy.value = null
  }
}

async function loadCapabilities(): Promise<void> {
  const result = await run('capabilities', getBrowserCapabilities)
  if (!alive || !result) return
  capabilities.value = result
  if (result.local_enabled) await refreshLocal()
  else if (result.cloud_enabled) {
    mode.value = 'cloud'
    await refreshCloud()
  }
}

async function selectMode(next: Mode): Promise<void> {
  if (mode.value === next || busy.value) return
  mode.value = next
  error.value = ''
  notice.value = ''
  if (next === 'local') await refreshLocal()
  else if (!session.value) await refreshCloud()
}

async function refreshLocal(): Promise<void> {
  const results = await run('local', listLocalBrowserResults)
  if (!alive || !results) return
  localResults.value = results
  if (!results.some(result => result.id === localSelection.value)) localSelection.value = results[0]?.id ?? ''
}

function syncCloudSelection(): void {
  if (!cloudSessions.value.some(item => item.id === cloudSelection.value)) cloudSelection.value = cloudSessions.value[0]?.id ?? ''
}

function removeSession(id: string): void {
  cloudSessions.value = cloudSessions.value.filter(item => item.id !== id)
  syncCloudSelection()
}

async function refreshCloud(): Promise<void> {
  const list = await run('cloud-list', listCloudBrowserSessions)
  if (!alive || !list) return
  cloudSessions.value = list.filter(item => item.status !== 'closed')
  syncCloudSelection()
}

async function resume(): Promise<void> {
  const id = cloudSelection.value
  if (!id) return
  const resumed = await run('resume', async () => {
    try { return await getCloudBrowserSession(id) }
    catch (reason) {
      if (alive && browserSessionGone(reason)) removeSession(id)
      throw reason
    }
  })
  if (!alive || !resumed) return
  if (resumed.status === 'closed') {
    removeSession(id)
    error.value = '云端会话已结束，可以重新打开。'
    return
  }
  cloudResult.value = null
  session.value = resumed
}

async function pair(): Promise<void> {
  const result = await run('pair', createBrowserPairing)
  if (alive && result) pairing.value = result
}

function timeLabel(stamp: string): string {
  const date = new Date(stamp)
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString('zh-CN')
}

async function start(): Promise<void> {
  const url = target.value.trim()
  const columns = columnInput.value.split(/\r?\n/).map(column => column.trim()).filter(Boolean)
  const login = account.value.trim()
  if (!/^https?:\/\//i.test(url) || !columns.length || columns.length > maxColumnCount
    || new Set(columns).size !== columns.length || columns.some(column => column.length > maxColumnLength)) {
    error.value = '请填写完整的 HTTP 或 HTTPS 地址，以及 1 到 20 个不同的列名。每个列名限 80 个字符。'
    return
  }
  if (reuse.value && !login) {
    error.value = '保存或复用登录状态时，需要填写目标网页的登录账号。'
    return
  }
  const opened = await run('start', () => startCloudBrowser({ url, columns, account: login || undefined, reuse: reuse.value }))
  if (!opened) return
  if (!alive) {
    void closeCloudBrowser(opened.id).catch(() => {})
    return
  }
  cloudResult.value = null
  session.value = opened
}

async function clearLogin(): Promise<void> {
  const login = account.value.trim()
  if (!login) return
  const cleared = await run('clear-login', async () => {
    await clearCloudBrowserLogin(login)
    return true
  })
  if (alive && cleared) notice.value = '该账号保存的登录状态已清除。'
}

async function sendInput(input: CloudBrowserInput): Promise<void> {
  const current = session.value
  if (current?.status !== 'active' || dismissRequested.value) return
  const latest = await run('input', () => sendCloudBrowserInput(current.id, input))
  if (alive && latest && session.value?.id === current.id) session.value = latest
}

function clickFrame(event: MouseEvent): void {
  const bounds = frameImage.value?.getBoundingClientRect()
  if (!bounds?.width || !bounds.height || event.detail === 0) return
  const x = (event.clientX - bounds.left) / bounds.width
  const y = (event.clientY - bounds.top) / bounds.height
  if (x >= 0 && x <= 1 && y >= 0 && y <= 1) void sendInput({ kind: 'click', x, y })
}

function keyOnFrame(event: KeyboardEvent): void {
  if (event.isComposing || event.repeat || event.ctrlKey || event.metaKey || event.altKey || !remoteKeys.has(event.key)) return
  event.preventDefault()
  void sendInput({ kind: 'key', key: event.key })
}

function sendText(): void {
  if (!remoteText.value || busy.value || session.value?.status !== 'active' || dismissRequested.value) return
  const text = remoteText.value
  // 输入只在需要发送时短暂保留，避免凭据留在表单或聊天草稿里。
  remoteText.value = ''
  void sendInput({ kind: 'text', text })
}

async function read(): Promise<void> {
  const current = session.value
  if (!current || current.status === 'closed') return
  const result = await run('read', () => readCloudBrowser(current.id))
  if (!alive || !result || session.value?.id !== current.id) return
  session.value = { ...session.value, status: 'read' }
  remoteText.value = ''
  cloudResult.value = result
}

async function closeSession(): Promise<boolean> {
  const current = session.value
  if (!current) return true
  const closed = await run('close', async () => {
    try { await closeCloudBrowser(current.id) }
    catch (reason) { if (!browserSessionGone(reason)) throw reason }
    return true
  })
  if (!closed) return false
  removeSession(current.id)
  if (session.value?.id === current.id) session.value = null
  remoteText.value = ''
  return true
}

async function dismiss(): Promise<void> {
  if (busy.value) {
    dismissRequested.value = true
    return
  }
  dismissRequested.value = false
  if (await closeSession() && alive) emit('close')
}

function chooseResult(result: BrowserResult): void {
  if (busy.value || dismissRequested.value) return
  if (props.useResult(result)) void dismiss()
  else error.value = '草稿剩余空间不足，请缩短后再插入浏览器结果。'
}

watch(busy, value => {
  // 让当次请求先提交它刚创建的会话，再执行队列里的关闭。
  if (!value && dismissRequested.value) queueMicrotask(() => { if (alive) void dismiss() })
})
onMounted(() => { void loadCapabilities() })
onBeforeUnmount(() => {
  alive = false
  remoteText.value = ''
  if (session.value) void closeCloudBrowser(session.value.id).catch(() => {})
})
</script>

<template>
  <ChatDialog
    title="浏览器读取"
    wide
    @close="dismiss"
  >
    <div class="browser-read">
      <div
        v-if="capabilities && (capabilities.local_enabled || capabilities.cloud_enabled)"
        class="browser-read__modes"
        role="group"
        aria-label="读取方式"
      >
        <button
          v-if="capabilities.local_enabled"
          type="button"
          :aria-pressed="mode === 'local'"
          :disabled="!!busy"
          @click="selectMode('local')"
        >
          本机扩展
        </button>
        <button
          v-if="capabilities.cloud_enabled"
          type="button"
          :aria-pressed="mode === 'cloud'"
          :disabled="!!busy"
          @click="selectMode('cloud')"
        >
          云端浏览器
        </button>
      </div>

      <p
        v-if="dismissRequested"
        class="browser-read__notice"
        role="status"
      >
        当前操作结束后将关闭浏览器面板。
      </p>
      <p
        v-if="error"
        class="browser-read__error"
        role="alert"
      >
        {{ error }}
      </p>
      <p
        v-if="notice"
        class="browser-read__notice"
        role="status"
      >
        {{ notice }}
      </p>

      <template v-if="!capabilities">
        <p
          v-if="busy === 'capabilities'"
          class="browser-read__hint"
          role="status"
        >
          正在检查浏览器读取功能…
        </p>
        <button
          v-else
          type="button"
          @click="loadCapabilities"
        >
          重试
        </button>
      </template>
      <template v-else-if="mode === 'local' && capabilities.local_enabled">
        <div class="browser-read__group">
          <p class="browser-read__hint">
            在要读取的页面打开「序列浏览器扩展」，配对后选择要读取的表格列。
          </p>
          <div class="browser-read__actions">
            <button
              type="button"
              :disabled="!!busy"
              @click="pair"
            >
              {{ busy === 'pair' ? '生成中…' : '生成配对码' }}
            </button>
            <span
              v-if="pairing"
              class="browser-read__pairing"
              role="status"
            >
              <code>{{ pairing.code }}</code> 有效至 {{ timeLabel(pairing.expires_at) }}
            </span>
          </div>
        </div>
        <div class="browser-read__group">
          <div class="browser-read__actions browser-read__actions--spread">
            <h3>本机读取记录</h3>
            <button
              type="button"
              :disabled="!!busy"
              @click="refreshLocal"
            >
              {{ busy === 'local' ? '刷新中…' : '刷新结果' }}
            </button>
          </div>
          <template v-if="localResult">
            <select
              v-if="localResults.length > 1"
              v-model="localSelection"
              aria-label="选择本机读取记录"
            >
              <option
                v-for="item in localResults"
                :key="item.id"
                :value="item.id"
              >
                {{ item.title || item.url }} · {{ timeLabel(item.created_at) }}
              </option>
            </select>
            <BrowserResultTable :result="localResult" />
            <button
              class="browser-read__primary"
              type="button"
              :disabled="!!busy"
              @click="chooseResult(localResult)"
            >
              用结果提问
            </button>
          </template>
          <p
            v-else-if="busy !== 'local' && !error"
            class="browser-read__hint"
          >
            暂无本机读取结果。扩展提交读取结果后可在这里刷新。
          </p>
        </div>
      </template>

      <template v-else-if="mode === 'cloud' && capabilities.cloud_enabled">
        <div
          v-if="!session"
          class="browser-read__group"
        >
          <div class="browser-read__actions">
            <template v-if="cloudSessions.length">
              <select
                v-model="cloudSelection"
                aria-label="选择已有云端会话"
                :disabled="!!busy"
              >
                <option
                  v-for="item in cloudSessions"
                  :key="item.id"
                  :value="item.id"
                >
                  {{ item.status === 'read' ? '已读取' : '等待读取' }} · {{ item.title || item.url }}
                </option>
              </select>
              <button
                type="button"
                :disabled="!!busy || !cloudSelection"
                @click="resume"
              >
                {{ busy === 'resume' ? '恢复中…' : '恢复会话' }}
              </button>
            </template>
            <button
              type="button"
              :disabled="!!busy"
              @click="refreshCloud"
            >
              {{ busy === 'cloud-list' ? '查找中…' : '查找已有会话' }}
            </button>
          </div>
        </div>
        <form
          v-if="!session"
          class="browser-read__group"
          @submit.prevent="start"
        >
          <label>目标网址<input
            v-model="target"
            type="url"
            placeholder="https://…/schedules"
            :maxlength="maxTargetLength"
            required
            :disabled="!!busy"
          /></label>
          <label>准确列名<textarea
            v-model="columnInput"
            rows="2"
            placeholder="名称&#10;状态"
            required
            :disabled="!!busy"
          /></label>
          <p class="browser-read__hint">
            每行填写一个页面上的列名。试点定时任务页支持「名称」和「状态」。
          </p>
          <label>{{ reuse ? '网页登录账号' : '网页登录账号（可选）' }}<input
            v-model="account"
            type="text"
            autocomplete="off"
            :maxlength="maxAccountLength"
            :required="reuse"
            :disabled="!!busy"
          /></label>
          <label class="browser-read__checkbox"><input
            v-model="reuse"
            type="checkbox"
            :disabled="!!busy"
          />复用已保存的登录状态，并在成功读取后保存本次登录状态</label>
          <div class="browser-read__actions">
            <button
              class="browser-read__primary"
              type="submit"
              :disabled="!!busy"
            >
              {{ busy === 'start' ? '正在打开…' : '打开云端浏览器' }}
            </button>
            <button
              type="button"
              :disabled="!!busy || !account.trim()"
              @click="clearLogin"
            >
              {{ busy === 'clear-login' ? '清除中…' : '清除账号的登录状态' }}
            </button>
          </div>
        </form>

        <div
          v-else
          class="browser-read__group"
        >
          <p
            v-if="session.url"
            class="browser-read__location"
            :title="session.url"
          >
            {{ session.url }}
          </p>
          <template v-if="session.status === 'active'">
            <p class="browser-read__hint">
              如果需要登录，点击画面中的页面元素，再用键盘控件手动登录。确认到达目标表格后，点击「读取表格」。
            </p>
            <p
              v-if="previewError"
              class="browser-read__notice"
              role="status"
            >
              {{ previewError }}。正在重试画面连接。
            </p>
            <button
              v-if="frame"
              class="browser-read__frame"
              type="button"
              aria-label="云端浏览器的实时画面"
              :aria-disabled="!!busy || !!previewError"
              @click="!previewError && clickFrame($event)"
              @keydown="!previewError && keyOnFrame($event)"
            >
              <img
                ref="frameImage"
                :src="frame"
                draggable="false"
                alt=""
              />
            </button>
            <div
              v-else
              class="browser-read__frame-placeholder"
            >
              正在等待浏览器画面…
            </div>
            <div
              v-if="frame"
              class="browser-read__keyboard"
            >
              <form
                class="browser-read__type"
                @submit.prevent="sendText"
              >
                <input
                  v-model="remoteText"
                  type="password"
                  aria-label="向网页输入文字"
                  placeholder="向当前输入位置填字（内容遮挡）"
                  autocomplete="off"
                  :maxlength="maxRemoteTextLength"
                  :disabled="!!busy || !!previewError"
                />
                <button
                  type="submit"
                  :disabled="!!busy || !!previewError || !remoteText"
                >
                  输入
                </button>
              </form>
              <div
                class="browser-read__actions"
                aria-label="发送网页按键"
              >
                <button
                  v-for="item in keyButtons"
                  :key="item.key"
                  type="button"
                  :disabled="!!busy || !!previewError"
                  @click="sendInput({ kind: 'key', key: item.key })"
                >
                  {{ item.label }}
                </button>
              </div>
            </div>
          </template>
          <div class="browser-read__actions">
            <button
              v-if="session.status !== 'closed' && !cloudResult"
              class="browser-read__primary"
              type="button"
              :disabled="!!busy"
              @click="read"
            >
              {{ busy === 'read' ? '正在读取…' : session.status === 'read' ? '查看读取结果' : '读取表格' }}
            </button>
            <button
              type="button"
              :disabled="!!busy"
              @click="closeSession"
            >
              {{ busy === 'close' ? '正在结束…' : '结束云端会话' }}
            </button>
          </div>
        </div>

        <div
          v-if="cloudResult"
          class="browser-read__group"
        >
          <BrowserResultTable :result="cloudResult" />
          <button
            class="browser-read__primary"
            type="button"
            :disabled="!!busy"
            @click="chooseResult(cloudResult)"
          >
            用结果提问
          </button>
        </div>
      </template>
      <p
        v-else
        class="browser-read__hint"
        role="status"
      >
        当前部署尚未启用浏览器读取。
      </p>
    </div>
  </ChatDialog>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;

.browser-read {
  display: grid;
  gap: 14px;
  min-width: 0;
  font-size: 13px;

  &__modes, &__actions, &__keyboard, &__type {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 7px;
  }

  &__modes { border-bottom: 1px solid $line; }
  &__actions--spread { justify-content: space-between; }
  &__group { display: grid; justify-items: start; gap: 9px; min-width: 0; }
  &__group + &__group { border-top: 1px solid $line; padding-top: 14px; }
  &__group > :is(label, select, section, .browser-read__actions--spread) { width: 100%; }
  &__actions { max-width: 100%; }
  &__actions select { max-width: 100%; }
  &__group h3 { margin: 0; font-size: 14px; }
  &__group label { display: grid; gap: 5px; font-weight: 600; }
  &__group label.browser-read__checkbox { display: flex; align-items: flex-start; gap: 7px; font-weight: 400; }
  &__checkbox input { margin: 2px 0 0; accent-color: $green; }

  :is(input:not([type='checkbox']), select, textarea, button) {
    min-height: 36px;
    border: 1px solid $line;
    border-radius: $control-radius;
    padding: 7px 11px;
    color: $ink;
    background: $surface;
    font: inherit;
  }

  button { color: $green; }
  button:hover:enabled { background: $sidebar; }
  button:disabled { opacity: .55; }
  &__modes button { min-height: 40px; border: 0; border-radius: 0; border-bottom: 2px solid transparent; }
  &__modes button[aria-pressed='true'] { border-bottom-color: $green; color: $green; font-weight: 650; }
  button.browser-read__primary { border-color: $green; color: $on-green; background: $green; font-weight: 600; }
  button.browser-read__primary:hover:enabled { background: $green-hover; }
  :is(button, input, select, textarea):focus-visible { outline: 2px solid $green; outline-offset: 2px; }
  textarea { resize: vertical; }

  &__pairing { display: inline-flex; align-items: center; gap: 8px; color: $muted; }
  &__pairing code { padding: 5px 8px; border-radius: 4px; background: $selection; color: $green; font: 600 14px $log-mono; user-select: all; }
  &__hint, &__location, &__notice, &__error { margin: 0; line-height: 1.6; overflow-wrap: anywhere; }
  &__hint, &__location { color: $muted; }
  &__notice, &__error { border-radius: 6px; padding: 8px 12px; }
  &__notice { color: $green; background: $selection; }
  &__error { color: $log-error; background: $log-error-bg; }
  &__location { max-width: 100%; font: 12px $log-mono; }

  button.browser-read__frame, &__frame-placeholder {
    display: grid;
    width: 100%;
    place-items: center;
    padding: 0;
    overflow: hidden;
    border: 1px solid $line;
    border-radius: $control-radius;
    background: $paper;
  }

  &__frame img { display: block; width: auto; height: auto; max-width: 100%; max-height: 47dvh; cursor: crosshair; }
  &__frame-placeholder { min-height: 140px; color: $muted; }
  &__keyboard { width: 100%; justify-content: space-between; }
  &__type { flex: 1; flex-wrap: nowrap; min-width: min(100%, 260px); }
  &__type input { flex: 1; min-width: 0; }
}
</style>
