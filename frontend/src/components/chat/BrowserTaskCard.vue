<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import {
  executeBrowserSkill, executeBrowserTask, getBrowserTask, getCloudBrowserSession, retryLocalBrowserTask,
  sendCloudBrowserInput, setBrowserTaskMode,
  type BrowserMode, type BrowserTask, type CloudBrowserInput, type CloudBrowserSession,
} from '../../api/browser'
import { requestBrowserBridge } from '../../api/browserBridge'
import type { ClarificationAnswer } from '../../api/chat'
import { getWorkspaceId } from '../../api/client'
import BrowserResultTable from './BrowserResultTable.vue'
import CloudBrowserControl from './CloudBrowserControl.vue'
import { browserError, browserSessionGone, useCloudBrowserPreview } from './useCloudBrowserPreview'

const props = defineProps<{
  taskId: string
  questionId: string
  pending: boolean
  disabled?: boolean
}>()
const emit = defineEmits<{ answer: [value: ClarificationAnswer] }>()
const statusLabels: Record<BrowserTask['status'], string> = {
  choose_mode: '请选择执行方式',
  waiting_device: '等待本机扩展',
  waiting_cloud: '等待云端浏览器',
  completed: '已完成',
  cancelled: '已取消',
}
const pollIntervalMs = 3_000
const loginFallbackMs = 12_000
const modeNames: Record<BrowserMode, string> = { local: '本机扩展', cloud: '云端浏览器' }
type Operation = 'refresh' | 'poll' | 'local' | 'retry-local' | 'cloud' | 'execute' | 'input'
type LocalBridgeState = 'manual' | 'upgrade' | 'checking' | 'running' | 'waiting' | 'done'

const task = ref<BrowserTask | null>(null)
const session = ref<CloudBrowserSession | null>(null)
const sessionRevision = ref(0)
const busy = ref<Operation | null>(null)
const error = ref('')
const sessionError = ref('')
const localBridgeState = ref<LocalBridgeState>('manual')
const showManualLogin = ref(false)
const inputPending = ref(false)
const scope = getWorkspaceId()
let alive = true
let automaticallyContinued = false
let automaticDeviceRunStarted = false
let activeLoginCheck: Promise<boolean> | null = null
let localBridgeController: AbortController | null = null
const current = () => alive && scope === getWorkspaceId()
const canOperate = computed(() => props.pending && !props.disabled)
const pendingDeviceTaskId = computed(() => canOperate.value && !task.value?.browserskill && task.value?.status === 'waiting_device'
  && task.value.id === props.taskId ? task.value.id : null)
const sessionId = computed(() => canOperate.value && task.value?.status === 'waiting_cloud'
  ? task.value.cloud_session_id : null)
const cloudLoginTaskId = computed(() => sessionId.value && task.value?.blocker === 'login_required'
  ? task.value.id : null)
const skillLoginChecking = computed(() => busy.value === 'retry-local'
  && task.value?.browserskill && task.value.blocker === 'login_required')
const skillLoginRetried = ref(false)
const tabChoices = computed(() => Object.entries(task.value?.tab_choices ?? {}))
const tabHints = {
  borrowed: '本步使用已打开的标签页。',
  returned: '已归还借用的标签页。',
  fallback: '原窗口不可用，标签页已归还到其他窗口。',
  unconfirmed: '未能确认标签页是否归还，请在浏览器中核对。',
}
const visibleStatus = computed(() => {
  if (skillLoginChecking.value) return '正在检测登录状态…'
  if (task.value?.browserskill && busy.value === 'retry-local') return '正在执行…'
  if (tabChoices.value.length && !task.value?.dispatched) return '请选择标签页'
  if (task.value?.blocker === 'login_required') return skillLoginRetried.value ? '复查后仍需登录' : '等待你登录'
  return task.value ? statusLabels[task.value.status] : busy.value ? '加载中…' : '待确认'
})
const canChooseMode = computed(() => task.value?.status === 'choose_mode' || task.value?.status === 'waiting_device'
  || (task.value?.status === 'waiting_cloud' && !task.value.cloud_session_id))
const operationTitles: Record<BrowserTask['operation'], string> = {
  overview: '读取网页概览', read: '读取网页', fill_preview: '填写网页表单', workflow: '读取网站数据',
}
const title = computed(() => task.value ? operationTitles[task.value.operation] : '浏览器任务')
const targetPage = computed(() => {
  try {
    const url = new URL(task.value?.url ?? '')
    if (url.protocol === 'http:' || url.protocol === 'https:') return url
  } catch { /* 目标无法打开时仍保留原始地址供查看。 */ }
  return null
})
const externalTarget = computed(() => targetPage.value?.origin !== window.location.origin)
const inputActive = ref(false)
const previewPaused = computed(() => !canOperate.value || inputActive.value || !!busy.value || !current())
const { frame, previewError, loginState } = useCloudBrowserPreview(session, previewPaused, endSession)

function endSession(message: string): void {
  session.value = null
  sessionError.value = message
}

watch([sessionId, sessionRevision], ([id], _, onCleanup) => {
  let valid = true
  onCleanup(() => { valid = false })
  session.value = null
  sessionError.value = ''
  if (!id || !current()) return
  void getCloudBrowserSession(id).then(value => {
    if (!valid || !current()) return
    if (value.status === 'active') session.value = value
    else endSession('云端会话已结束，可以继续任务来重新打开。')
  }).catch(reason => {
    if (valid && current()) endSession(browserError(reason))
  })
})

async function update(operation: Operation, work: () => Promise<BrowserTask>): Promise<boolean> {
  if (busy.value || !current()) return false
  busy.value = operation
  if (operation !== 'poll') error.value = ''
  try {
    const value = await work()
    if (!current()) return false
    task.value = value
    if (operation === 'execute' && value.cloud_session_id && !session.value) sessionRevision.value++
    if (operation !== 'poll' || value.status === 'completed' || value.status === 'cancelled') error.value = ''
    return true
  } catch (reason) {
    if (!current() || operation === 'poll') return false
    error.value = browserError(reason)
    // 云端请求可能已创建会话。读取已持久化的状态后即可恢复画面。
    if (operation !== 'refresh') {
      try {
        const value = await getBrowserTask(props.taskId)
        if (current()) task.value = value
      } catch { /* 保留触发原操作时的错误。 */ }
    }
    return false
  } finally {
    if (current()) busy.value = null
  }
}

function refresh(): void {
  void update('refresh', () => getBrowserTask(props.taskId))
}

function chooseMode(mode: BrowserMode): void {
  if (!canOperate.value || !canChooseMode.value || !task.value || task.value.mode === mode
    || localBridgeState.value === 'running'
    || !(mode === 'local' ? task.value.local_enabled : task.value.cloud_enabled)) return
  void update(mode, () => setBrowserTaskMode(props.taskId, mode))
}

function execute(): void {
  if (canOperate.value && task.value?.status === 'waiting_cloud' && task.value.cloud_enabled) {
    void update('execute', () => executeBrowserTask(props.taskId))
  }
}

watch(cloudLoginTaskId, (taskId, _, onCleanup) => {
  showManualLogin.value = false
  if (!taskId || !current()) return
  function checkLogin() {
    if (!taskId || cloudLoginTaskId.value !== taskId || !current() || inputActive.value || inputPending.value
      || busy.value || loginState.value === 'waiting') return
    // 新会话先取第一帧，避免后台探测抢占会话锁并延迟登录画面。
    if (session.value && !frame.value && !showManualLogin.value) return
    const check = update('poll', () => executeBrowserTask(taskId, true))
    activeLoginCheck = check
    void check.finally(() => { if (activeLoginCheck === check) activeLoginCheck = null })
  }
  const timer = window.setInterval(checkLogin, pollIntervalMs)
  const stopPreviewCheck = watch(loginState, (state) => { if (state === 'changed') checkLogin() })
  const fallback = window.setTimeout(() => { showManualLogin.value = true }, loginFallbackMs)
  onCleanup(() => {
    stopPreviewCheck()
    window.clearInterval(timer)
    window.clearTimeout(fallback)
  })
})

async function sendInput(input: CloudBrowserInput): Promise<boolean> {
  const id = session.value?.id
  if (!id || !canOperate.value || !current() || inputPending.value || (busy.value && busy.value !== 'poll')) return false
  inputPending.value = true
  try {
    // 登录状态检查和远程输入共用同一个页面，检查中收到的操作等检查结束再发送。
    await activeLoginCheck
    if (!canOperate.value || !current() || sessionId.value !== id || session.value?.id !== id || busy.value) return false
    busy.value = 'input'
    error.value = ''
    const value = await sendCloudBrowserInput(id, input)
    if (!current() || session.value?.id !== id) return false
    session.value = value
    return true
  } catch (reason) {
    if (!current() || session.value?.id !== id) return false
    if (browserSessionGone(reason)) endSession(browserError(reason))
    else error.value = browserError(reason)
    return false
  } finally {
    if (current()) {
      inputPending.value = false
      if (busy.value === 'input') busy.value = null
    }
  }
}

function continueAnswer(): void {
  if (!busy.value && canOperate.value && current() && task.value?.status === 'completed') {
    automaticallyContinued = true
    emit('answer', { question_id: props.questionId, selected_options: [], text: '已完成浏览器任务' })
  }
}

watch(() => canOperate.value && !busy.value && task.value?.status === 'completed', (ready) => {
  // 每张卡只自动接续一次。网络失败时保留按钮，原有提交链会沿用幂等键。
  if (ready && !automaticallyContinued) continueAnswer()
})

const skillTask = computed(() => canOperate.value && task.value?.browserskill
  && task.value.status === 'waiting_device' && task.value.id === props.taskId ? task.value : null)

async function runBrowserSkill(confirmed = false, choice?: string): Promise<void> {
  const target = skillTask.value
  if (!target || target.dispatched || busy.value || !current()) return
  skillLoginRetried.value = false
  const ok = await update('retry-local', () => choice
    ? executeBrowserSkill(target.id, confirmed, choice) : executeBrowserSkill(target.id, confirmed))
  skillLoginRetried.value = ok && target.blocker === 'login_required' && skillTask.value?.blocker === 'login_required'
}

watch(() => skillTask.value?.id, (id, _, onCleanup) => {
  if (!id) return
  const target = skillTask.value
  if (target && !target.confirm_action && !target.message && !tabChoices.value.length) void runBrowserSkill()
  const timer = window.setInterval(() => {
    if (skillTask.value?.dispatched && !skillTask.value.blocker) void update('poll', () => getBrowserTask(id))
  }, pollIntervalMs)
  onCleanup(() => window.clearInterval(timer))
}, { flush: 'post' })

async function runLocalBridge(): Promise<void> {
  const signal = localBridgeController?.signal
  const taskId = pendingDeviceTaskId.value
  if (!signal || !taskId || !current() || !task.value?.local_enabled || !task.value.url
    || localBridgeState.value === 'checking' || localBridgeState.value === 'running') return
  const stillPending = () => !signal.aborted && current() && pendingDeviceTaskId.value === taskId

  localBridgeState.value = 'checking'
  const extension = await requestBrowserBridge({ type: 'status' }, signal)
  if (!stillPending()) return
  if (task.value?.operation === 'overview' && !extension?.overviewSupported) {
    localBridgeState.value = 'upgrade'
    return
  }
  if (task.value?.operation === 'workflow' && !extension?.workflowSupported) {
    localBridgeState.value = 'upgrade'
    return
  }
  if (extension?.status !== 'ready' || !extension.autoEnabled || !task.value?.local_enabled || busy.value === 'cloud') {
    localBridgeState.value = 'manual'
    return
  }

  automaticDeviceRunStarted = true
  localBridgeState.value = 'running'
  const result = await requestBrowserBridge({ type: 'run', taskId }, signal)
  if (!stillPending()) return
  localBridgeState.value = result?.status === 'done' || result?.status === 'waiting' ? result.status : 'manual'
  if (result?.status === 'done' || result?.status === 'waiting') {
    // 服务端回执决定是否续答，并提供目标网页尚未就绪的提示。
    void update('poll', () => getBrowserTask(taskId))
  }
}

async function retryLocalBridge(): Promise<void> {
  const taskId = pendingDeviceTaskId.value
  if (!taskId || localBridgeState.value !== 'waiting' || busy.value || !current()) return
  if (task.value?.message && !await update('retry-local', () => retryLocalBrowserTask(taskId))) return
  if (pendingDeviceTaskId.value === taskId) await runLocalBridge()
}

async function focusLoginPage(): Promise<void> {
  const signal = localBridgeController?.signal
  if (!signal || !current() || !canOperate.value || task.value?.blocker !== 'login_required') return
  const response = await requestBrowserBridge({ type: 'focus', taskId: props.taskId }, signal)
  if (!signal.aborted && current() && response?.status !== 'ready') {
    error.value = '本机登录标签页暂不可用，请在登录后的目标网页继续任务。'
  }
}

watch(() => task.value?.blocker === 'login_required' && pendingDeviceTaskId.value, (taskId, _, onCleanup) => {
  if (!taskId || !current()) return
  const controller = new AbortController()
  let checking = false
  const timer = window.setInterval(() => {
    if (checking || busy.value || !current() || pendingDeviceTaskId.value !== taskId) return
    checking = true
    void requestBrowserBridge({ type: 'resume', taskId }, controller.signal).finally(() => { checking = false })
  }, pollIntervalMs)
  onCleanup(() => {
    controller.abort()
    window.clearInterval(timer)
  })
})

watch(pendingDeviceTaskId, (taskId, _, onCleanup) => {
  if (!taskId || !current()) {
    if (task.value?.status !== 'waiting_device') {
      automaticDeviceRunStarted = false
      localBridgeState.value = 'manual'
    }
    return
  }
  const controller = new AbortController()
  localBridgeController = controller
  if (!automaticDeviceRunStarted) {
    if (task.value?.message) localBridgeState.value = 'waiting'
    else void runLocalBridge()
  }
  const timer = window.setInterval(() => {
    void update('poll', () => getBrowserTask(taskId))
  }, pollIntervalMs)
  onCleanup(() => {
    controller.abort()
    localBridgeController = null
    window.clearInterval(timer)
    if (localBridgeState.value === 'checking' || localBridgeState.value === 'running') localBridgeState.value = 'manual'
  })
})
onMounted(refresh)
onBeforeUnmount(() => { alive = false })
</script>

<template>
  <section
    class="browser-task"
    :aria-label="title"
  >
    <header class="browser-task__heading">
      <span
        class="browser-task__icon"
        aria-hidden="true"
      />
      <h3>{{ title }}</h3>
      <span
        class="browser-task__status"
        :class="{ 'browser-task__status--completed': task?.status === 'completed' }"
        role="status"
      >
        {{ visibleStatus }}
      </span>
    </header>
    <p
      v-if="task?.browserskill && task.tab_status"
      class="browser-task__hint"
      role="status"
    >
      {{ tabHints[task.tab_status] }}
    </p>
    <p
      v-if="error"
      class="browser-task__error"
      role="alert"
    >
      {{ error }}
    </p>
    <button
      v-if="!task && !busy"
      type="button"
      @click="refresh"
    >
      重新加载
    </button>
    <template v-if="task">
      <div class="browser-task__source">
        <span v-if="task.mode">{{ modeNames[task.mode] }}</span>
        <small>{{ task.url }}</small>
      </div>
      <p
        v-if="task.operation === 'fill_preview'"
        class="browser-task__hint"
      >
        填写后在这里预览字段，由你在目标网页确认提交。
      </p>
      <template v-if="pending && task.status === 'choose_mode'">
        <div
          v-if="task.local_enabled || task.cloud_enabled"
          class="browser-task__modes"
          role="group"
          aria-label="执行方式"
        >
          <button
            v-if="task.local_enabled"
            type="button"
            :disabled="disabled || !!busy"
            @click="chooseMode('local')"
          >
            <strong>{{ busy === 'local' ? '正在选择…' : '使用本机扩展' }}</strong>
            <span>使用当前浏览器与已登录页面</span>
          </button>
          <button
            v-if="task.cloud_enabled"
            type="button"
            :disabled="disabled || !!busy"
            @click="chooseMode('cloud')"
          >
            <strong>{{ busy === 'cloud' ? '正在打开…' : '使用云端浏览器' }}</strong>
            <span>在序列中打开网页，需要时手动登录</span>
          </button>
        </div>
        <p
          v-else
          class="browser-task__hint"
        >
          当前没有可用的执行方式。
        </p>
      </template>
      <template v-else-if="pending && task.status === 'waiting_device' && task.browserskill">
        <p
          class="browser-task__hint"
          role="status"
        >
          BrowserSkill · {{ skillLoginChecking ? '正在检查原任务窗口，页面可读取后会自动继续。'
            : busy === 'retry-local' ? '优先使用已打开的页面。如浏览器提示借用，请在浏览器中确认。'
              : task.message || task.confirm_action || '正在读取本机浏览器…' }}
        </p>
        <p
          v-if="task.confirm_action && task.message"
          class="browser-task__hint"
        >
          {{ task.confirm_action }}
        </p>
        <div class="browser-task__actions">
          <template v-if="!task.dispatched && tabChoices.length">
            <button
              v-for="[choice, label] in tabChoices"
              :key="choice"
              type="button"
              :disabled="disabled || !!busy"
              @click="runBrowserSkill(true, choice)"
            >
              借用 {{ label }}
            </button>
          </template>
          <button
            v-else-if="!task.dispatched && (task.confirm_action || task.message || error)"
            type="button"
            :disabled="disabled || !!busy"
            @click="runBrowserSkill(true)"
          >
            {{ skillLoginChecking ? '正在检测登录状态…'
              : task.confirm_action ? '确认执行此步' : task.blocker === 'login_required' ? '已登录，继续' : '重新读取' }}
          </button>
          <RouterLink :to="{ path: '/capabilities', query: { tab: 'connectors', connector: 'browser' } }">
            管理配对设备
          </RouterLink>
        </div>
      </template>
      <template v-else-if="pending && task.status === 'waiting_device'">
        <p
          v-if="task.message"
          class="browser-task__hint"
          role="status"
        >
          {{ task.message }}
        </p>
        <p
          v-if="localBridgeState === 'checking' || localBridgeState === 'running' || localBridgeState === 'done'"
          class="browser-task__hint"
          role="status"
        >
          {{ localBridgeState === 'checking' ? '正在检查本机扩展…'
            : localBridgeState === 'running' ? '本机扩展正在执行…' : '正在同步执行结果…' }}
        </p>
        <p
          v-else-if="localBridgeState === 'upgrade'"
          class="browser-task__hint"
        >
          {{ task.operation === 'workflow' ? '多步读取需要序列浏览器扩展 0.5.0 或更新版本。'
            : '页面概览需要序列浏览器扩展 0.4.0 或更新版本。' }}安装或更新后刷新此对话。
        </p>
        <p
          v-if="!task.url"
          class="browser-task__hint"
        >
          请切到要读取的网页，在本机 Edge 的序列扩展中点「使用当前网页」。
        </p>
        <p
          v-else-if="localBridgeState === 'manual'"
          class="browser-task__hint"
        >
          安装并配对扩展。切到已打开的目标网页，或从这里打开网页，再点击扩展图标执行本任务。
        </p>
        <p
          v-else-if="!task.message"
          class="browser-task__hint"
        >
          请打开目标网页，完成登录并等页面加载后重试。
        </p>
        <div class="browser-task__actions">
          <button
            v-if="task.blocker === 'login_required'"
            type="button"
            :disabled="disabled || !!busy"
            @click="focusLoginPage"
          >
            前往本机标签页
          </button>
          <a
            v-if="targetPage"
            :href="targetPage.href"
            :target="externalTarget ? '_blank' : undefined"
            rel="noopener noreferrer"
          >打开目标网页{{ externalTarget ? ' ↗' : '' }}</a>
          <RouterLink
            :to="{ path: '/capabilities', query: { tab: 'connectors', connector: 'browser' } }"
          >
            安装或配对扩展
          </RouterLink>
          <button
            type="button"
            :disabled="disabled || !!busy"
            @click="refresh"
          >
            {{ busy === 'refresh' ? '刷新中…' : '刷新状态' }}
          </button>
          <button
            v-if="localBridgeState === 'waiting'"
            type="button"
            :disabled="disabled || !!busy"
            @click="retryLocalBridge"
          >
            {{ busy === 'retry-local' ? '正在检查…'
              : task.blocker === 'login_required' ? '登录完成，继续任务' : '重试自动执行' }}
          </button>
          <button
            v-if="task.cloud_enabled && task.url"
            type="button"
            :disabled="disabled || !!busy || localBridgeState === 'running'"
            @click="chooseMode('cloud')"
          >
            {{ busy === 'cloud' ? '正在切换…' : '切换到云端' }}
          </button>
        </div>
      </template>
      <template v-else-if="pending && task.status === 'waiting_cloud'">
        <p
          v-if="task.message"
          class="browser-task__hint"
        >
          {{ task.message }}
        </p>
        <p
          v-if="sessionError"
          class="browser-task__error"
          role="status"
        >
          {{ sessionError }}
        </p>
        <template v-if="session?.status === 'active'">
          <p class="browser-task__hint">
            {{ cloudLoginTaskId ? '在画面里直接填写、修改并提交。登录后会自动继续原任务。'
              : '点击画面可直接打字或粘贴。到达目标页面后，点击「继续任务」。' }}
          </p>
          <CloudBrowserControl
            :key="session.id"
            :frame="frame"
            :preview-error="previewError"
            :disabled="disabled || (!!busy && busy !== 'poll' && busy !== 'input')"
            :send-input="sendInput"
            @input-active="inputActive = $event"
          />
        </template>
        <div class="browser-task__actions">
          <button
            v-if="task.cloud_enabled && (!cloudLoginTaskId || showManualLogin || sessionError)"
            class="browser-task__primary"
            type="button"
            :disabled="disabled || inputPending || !!busy"
            @click="execute"
          >
            {{ busy === 'execute' ? '正在检查…'
              : cloudLoginTaskId && !sessionError ? '登录完成，继续任务' : '继续任务' }}
          </button>
          <button
            v-if="task.local_enabled && !task.cloud_session_id"
            type="button"
            :disabled="disabled || !!busy"
            @click="chooseMode('local')"
          >
            {{ busy === 'local' ? '正在切换…' : '切换到本机' }}
          </button>
        </div>
      </template>
      <template v-else-if="task.status === 'completed'">
        <BrowserResultTable
          v-if="task.result && 'columns' in task.result"
          :result="task.result"
        />
        <section
          v-else-if="task.result && 'tables' in task.result"
          class="browser-task__preview"
          aria-label="网站读取结果"
        >
          <strong>{{ task.result.title || '网站读取结果' }}</strong>
          <p v-if="task.result.step_issue">
            {{ task.result.step_issue === 'control_changed' ? '网页控件已变化，已重新读取当前页面。'
              : '上一步结果未确认，已读取当前页面。' }}
          </p>
          <details v-if="task.result.tables.length">
            <summary>查看本步读取的表格</summary>
            <BrowserResultTable
              v-for="(table, index) in task.result.tables"
              :key="index"
              :result="{ ...table, url: task.result.url, title: '' }"
            />
          </details>
        </section>
        <section
          v-else-if="task.result && 'fields' in task.result"
          class="browser-task__preview"
          aria-label="填表预览"
        >
          <strong>{{ task.result.title || '填表预览' }}</strong>
          <dl>
            <div
              v-for="(field, index) in task.result.fields"
              :key="index"
            >
              <dt>{{ field.label }}</dt>
              <dd>{{ field.value }}</dd>
            </div>
          </dl>
        </section>
        <section
          v-else-if="task.result && 'table_headers' in task.result"
          class="browser-task__preview"
          aria-label="网页概览"
        >
          <strong>{{ task.result.title || '网页概览' }}</strong>
          <ul
            v-if="task.result.table_headers.length"
            aria-label="检测到的表头"
          >
            <li
              v-for="(headings, index) in task.result.table_headers"
              :key="index"
            >
              {{ headings.join(' · ') }}
            </li>
          </ul>
          <details v-if="task.result.text">
            <summary>查看页面正文{{ task.result.truncated ? '（部分）' : '' }}</summary>
            <p>{{ task.result.text }}</p>
          </details>
        </section>
        <button
          v-if="pending"
          class="browser-task__primary"
          type="button"
          :disabled="disabled || !!busy"
          @click="continueAnswer"
        >
          继续问答
        </button>
      </template>
    </template>
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;

.browser-task {
  display: grid;
  justify-items: start;
  gap: 10px;
  min-width: 0;
  padding: 14px;
  margin-top: 12px;
  border: 1px solid $line;
  border-radius: $panel-radius;
  background: $paper;
  color: $ink;
  font-size: 13px;
  overflow-wrap: anywhere;

  &__heading, &__actions, &__source { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; width: 100%; }
  &__heading h3 { margin: 0; flex: 1; font-size: 15px; }
  &__icon { width: 20px; height: 16px; border: 1px solid $green; border-radius: 4px; background: linear-gradient($selection 5px, $green 5px, $green 6px, transparent 6px); }
  &__status { font-weight: 600; color: $muted; }
  &__status--completed { color: $log-success; }
  &__source { align-items: baseline; color: $muted; }
  &__source span { padding-right: 8px; border-right: 1px solid $line; }
  &__source small { font: 12px $log-mono; }
  &__hint, &__error { margin: 0; line-height: 1.6; }
  &__hint { color: $muted; }
  &__error { padding: 8px 10px; color: $log-error; background: $log-error-bg; border-radius: $control-radius; }
  &__actions a { color: $green; padding-block: 5px; }

  &__modes { display: flex; flex-wrap: wrap; gap: 8px; width: 100%; }
  &__modes button {
    display: grid;
    flex: 1 1 160px;
    gap: 3px;
    text-align: start;
    span { color: $muted; font-size: 12px; }
  }

  & > button, &__modes button, &__actions button { @include secondary-action; }
  button.browser-task__primary { color: $on-green; border-color: $green; background: $green; }
  button.browser-task__primary:hover:enabled { background: $green-hover; }
  :is(button, a):focus-visible { outline: 2px solid $green; outline-offset: 2px; }
  & > :is(section, .cloud-browser) { width: 100%; }

  &__preview {
    padding: 10px 12px;
    border: 1px solid $line;
    border-radius: $control-radius;
    background: $surface;
    ul { margin: 6px 0; padding-inline-start: 18px; }
    details { margin-top: 6px; }
    details p { max-height: 18rem; overflow: auto; white-space: pre-wrap; }
    dl { margin: 6px 0 0; }
    dl > div { display: grid; grid-template-columns: minmax(6ch, 1fr) 2fr; gap: 8px; padding: 6px 0; border-top: 1px solid $line; }
    dt { color: $muted; }
    dd { margin: 0; white-space: pre-wrap; }
  }
}
</style>
