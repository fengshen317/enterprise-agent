import { previewActiveForm } from './preview-form.mjs'
import { collectPageOverview } from './read-overview.mjs'
import { readActiveTable } from './read-table.mjs'
import { runReadonlyPageStep } from './page-step.mjs'
import {
  DEVICE_TASKS_PATH, OVERVIEW_LIMITS, PREVIEW_LIMITS, SNAPSHOT_LIMITS, parseDeviceTasks, postJson,
} from './settings.mjs'

const PAGE_TIMEOUT_MS = 12_000
const PAGE_CHECK_INTERVAL_MS = 150
const loginBindingKey = (pairing, taskId) => `sequence-task-tab:${pairing.deviceId}:${taskId}`

export async function focusDeviceTask(pairing, taskId, source) {
  const key = loginBindingKey(pairing, taskId)
  const binding = (await chrome.storage.session.get(key))[key]
  if (!binding) return 'waiting'
  const tab = await chrome.tabs.get(binding.tabId)
  if (tab.incognito !== source.incognito) return 'waiting'
  await chrome.tabs.update(tab.id, { active: true })
  await chrome.windows.update(tab.windowId, { focused: true })
  return 'ready'
}

export function resolveDeviceTaskReader(task, automatic = false) {
  if (task.operation === 'read') {
    return { func: readActiveTable, args: [task.columns, SNAPSHOT_LIMITS, automatic], resultKey: 'snapshot' }
  }
  if (task.operation === 'overview') {
    return { func: collectPageOverview, args: [OVERVIEW_LIMITS], resultKey: 'overview' }
  }
  return { func: previewActiveForm, args: [task.fields, PREVIEW_LIMITS, automatic], resultKey: 'preview' }
}

function parseTaskTarget(task, taskId) {
  if (task?.id !== taskId || typeof task.url !== 'string' || task.url.length > SNAPSHOT_LIMITS.urlCharacters
    || !/^https?:\/\/[^/]/u.test(task.url) || /[\s\\]/u.test(task.url)) return

  const url = new URL(task.url)
  if (!url.hostname || url.hostname.includes('*') || url.username || url.password || url.port === '0') return
  parseDeviceTasks([task], task.url)
  return url
}

function hasExpectedPage(tab, url) {
  return tab.url === url && (!tab.pendingUrl || tab.pendingUrl === url)
}

async function pickTargetTab(url, source, canRun) {
  const port = url.port || (url.protocol === 'https:' ? '443' : '80')
  const pattern = `${url.protocol}//${url.hostname}:${port}/*`
  const tabs = await chrome.tabs.query({ url: pattern })
  const matching = tabs.filter((tab) => typeof tab.id === 'number' && !tab.discarded
    && tab.incognito === source.incognito && hasExpectedPage(tab, url.href))
  const reused = matching.find((tab) => tab.windowId === source.windowId) ?? matching[0]
  if (reused) return reused.id
  if (!await canRun()) return

  // 已打开的目标页保持原样；缺少目标页时保留新标签供用户登录或手动执行。
  const tab = await chrome.tabs.create({ url: url.href, active: false, windowId: source.windowId })
  return tab.id
}

export function classifyPageAccess() {
  // 只检测是否需要用户介入，账号、密码和验证码留在原站点。
  const visible = (node) => node && node.getClientRects().length > 0
    && getComputedStyle(node).visibility === 'visible'
  if (Array.from(document.querySelectorAll('input[type="password"], [data-sequence-login-required]')).some(visible)) {
    return 'login_required'
  }
  const heading = document.querySelector('main h1, [role="main"] h1, h1')
  const title = (visible(heading) ? heading.innerText : document.title).trim()
  if (/^(请先登录|登录后访问|扫码登录|扫码认证|sign in|log in|authentication required)$/iu.test(title)) {
    return 'login_required'
  }
  if (/^(无权访问|权限不足|账号无权限|access denied|forbidden|403 forbidden)$/iu.test(title)) {
    return 'permission_denied'
  }
  return 'ready'
}

async function pageAccess(tabId) {
  const [injected] = await chrome.scripting.executeScript({
    target: { tabId, frameIds: [0] }, world: 'ISOLATED', func: classifyPageAccess,
  })
  return injected?.result ?? 'page_not_ready'
}

async function waitForTarget(tabId, url, signal, sameOrigin = false) {
  const deadline = Date.now() + PAGE_TIMEOUT_MS
  while (!signal.aborted) {
    const tab = await chrome.tabs.get(tabId)
    if (tab.status === 'complete' && !tab.pendingUrl && /^https?:\/\//u.test(tab.url ?? '')) {
      const matched = sameOrigin ? new URL(tab.url).origin === new URL(url).origin : tab.url === url
      const access = await pageAccess(tabId)
      if (access !== 'ready') return access
      if (matched) return 'ready'
      const current = new URL(tab.url)
      const route = current.hash ? current.hash.slice(1).split('?', 1)[0] : current.pathname
      return /\/(?:login|signin|sign-in|auth)(?:\/|$)/iu.test(route)
        ? 'login_required' : 'navigation'
    }
    if (Date.now() >= deadline) return 'page_not_ready'
    await new Promise((resolve) => setTimeout(resolve, PAGE_CHECK_INTERVAL_MS))
  }
  return 'page_not_ready'
}

export async function runDeviceTask(pairing, taskId, source, canRun, signal, options = {}) {
  const { resumeOnly = false, bindUrl } = options
  if (!await canRun()) return 'unavailable'
  const path = `${DEVICE_TASKS_PATH}/${encodeURIComponent(taskId)}`
  const key = (id) => loginBindingKey(pairing, id)
  const workflowKey = (id) => `sequence-workflow-tab:${pairing.deviceId}:${id}`
  const receiptKey = `sequence-workflow-step:${pairing.deviceId}:${taskId}`
  const binding = (await chrome.storage.session.get(key(taskId)))[key(taskId)]
  if (resumeOnly && !binding) return 'waiting'
  if (resumeOnly) {
    try {
      const tab = await chrome.tabs.get(binding.tabId)
      const target = new URL(binding.url)
      if (tab.incognito !== source.incognito || tab.status !== 'complete' || tab.pendingUrl
        || !/^https?:\/\//u.test(tab.url ?? '') || new URL(tab.url).origin !== target.origin
        || await pageAccess(tab.id) !== 'ready') return 'waiting'
      if (!binding.workflow && tab.url !== target.href) {
        await chrome.tabs.update(tab.id, { url: target.href })
        return 'waiting'
      }
    } catch {
      return 'waiting'
    }
  }
  let task
  try {
    // 等待领取回执后再打开页面，停用期间已领取的任务仍可释放给手工流程。
    task = await postJson(pairing, `${path}/claim`, {
      overview_supported: true, workflow_supported: true,
      ...(resumeOnly ? { resume_login: true } : {}),
      ...(bindUrl ? { bind_url: bindUrl } : {}),
    }, pairing.token)
  } catch (error) {
    return error?.status === 409 ? 'waiting' : 'unavailable'
  }

  async function defer(reason = 'page_not_ready', tabId = null) {
    try {
      if (reason === 'login_required' && typeof tabId === 'number') {
        await chrome.storage.session.set({ [key(taskId)]: {
          tabId, url: task.url, workflow: task.operation === 'workflow' && task.workflow_step > 1,
        } })
      }
      await postJson(pairing, `${path}/defer`, { reason }, pairing.token)
      return 'waiting'
    } catch {
      return 'unavailable'
    }
  }

  try {
    const url = parseTaskTarget(task, taskId)
    if (!url || !await canRun()) return defer()
    const workflow = task.operation === 'workflow'
    const existing = workflow && task.workflow_step > 1
      ? (await chrome.storage.session.get(workflowKey(task.workflow_id)))[workflowKey(task.workflow_id)]
      : binding
    if (workflow && task.workflow_step > 1 && !existing) return defer('navigation')
    const tabId = existing?.tabId ?? (bindUrl ? source.id : await pickTargetTab(url, source, canRun))
    if (typeof tabId !== 'number') return defer()
    const page = await waitForTarget(tabId, url.href, signal, workflow && task.workflow_step > 1)
    if (page !== 'ready') return defer(page, tabId)
    if (!await canRun()) return defer()
    if (workflow) {
      const current = await chrome.tabs.get(tabId)
      if (current.incognito !== source.incognito || current.pendingUrl
        || new URL(current.url).origin !== url.origin) return defer('navigation')
      let receipt = (await chrome.storage.session.get(receiptKey))[receiptKey]
      if (task.action && !receipt) {
        await chrome.storage.session.set({ [receiptKey]: 'submitted' })
        const [executed] = await chrome.scripting.executeScript({
          target: { tabId, frameIds: [0] }, world: 'ISOLATED', func: runReadonlyPageStep,
          args: [current.url, { action: task.action }],
        })
        receipt = executed?.result?.applied ? 'applied' : 'control_changed'
        await chrome.storage.session.set({ [receiptKey]: receipt })
      }
      if (task.action) {
        const refreshed = await waitForTarget(tabId, url.href, signal, true)
        if (refreshed !== 'ready') return defer(refreshed, tabId)
      }
      const observed = await chrome.tabs.get(tabId)
      if (observed.pendingUrl || new URL(observed.url).origin !== url.origin) return defer('navigation')
      const [state] = await chrome.scripting.executeScript({
        target: { tabId, frameIds: [0] }, world: 'ISOLATED', func: runReadonlyPageStep,
        args: [observed.url, { tableFocus: task.table_focus }],
      })
      if (!state?.result || state.result.error || !await canRun()) return defer()
      if (!state.result.tables.length && task.table_focus?.length) {
        // ECharts 实例由目标站点创建，单独在其页面上下文读取已显示的图表，参数不包含扩展凭据。
        const [chartState] = await chrome.scripting.executeScript({
          target: { tabId, frameIds: [0] }, world: 'MAIN', func: runReadonlyPageStep,
          args: [observed.url, { tableFocus: task.table_focus, chartsOnly: true }],
        })
        const currentPage = await chrome.tabs.get(tabId)
        if (currentPage.pendingUrl || currentPage.url !== observed.url || !await canRun()) return defer('navigation')
        if (!Array.isArray(chartState?.result?.tables)) return defer()
        state.result.tables = chartState.result.tables
      }
      await chrome.storage.session.set({ [workflowKey(task.workflow_id)]: { tabId } })
      await postJson(pairing, `${path}/result`, {
        ...state.result, url: observed.url, title: (observed.title ?? '').slice(0, 300),
        step_issue: receipt === 'submitted' ? 'action_unconfirmed' : receipt === 'control_changed' ? receipt : null,
      }, pairing.token, signal)
      await chrome.storage.session.remove([key(taskId), receiptKey])
      return 'done'
    }

    const { func, args, resultKey } = resolveDeviceTaskReader(task, true)
    const [injected] = await chrome.scripting.executeScript({
      target: { tabId, frameIds: [0] },
      world: 'ISOLATED',
      func,
      args: [url.href, ...args],
    })
    const current = await chrome.tabs.get(tabId)
    if (!hasExpectedPage(current, url.href) || current.status !== 'complete') return defer('navigation')
    const result = injected?.result?.[resultKey]
    if (!result || !await canRun()) return defer()

    // Chromium 的规范化地址用于页面复核，服务端回执使用服务端签发的地址绑定任务。
    await postJson(pairing, `${path}/result`, { ...result, url: task.url }, pairing.token, signal)
    if (binding) await chrome.storage.session.remove(key(taskId))
    return 'done'
  } catch {
    return defer()
  }
}
