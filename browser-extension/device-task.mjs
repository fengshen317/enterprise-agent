import { previewActiveForm } from './preview-form.mjs'
import { collectPageOverview } from './read-overview.mjs'
import { readActiveTable } from './read-table.mjs'
import {
  DEVICE_TASKS_PATH, OVERVIEW_LIMITS, PREVIEW_LIMITS, SNAPSHOT_LIMITS, parseDeviceTasks, postJson,
} from './settings.mjs'

const PAGE_TIMEOUT_MS = 12_000
const PAGE_CHECK_INTERVAL_MS = 150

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

async function waitForTarget(tabId, url, signal) {
  const deadline = Date.now() + PAGE_TIMEOUT_MS
  while (!signal.aborted) {
    const tab = await chrome.tabs.get(tabId)
    if (tab.pendingUrl && tab.pendingUrl !== url) return 'navigation'
    if (tab.status === 'complete' && !tab.pendingUrl) {
      return tab.url === url ? 'ready' : 'navigation'
    }
    if (Date.now() >= deadline) return 'page_not_ready'
    await new Promise((resolve) => setTimeout(resolve, PAGE_CHECK_INTERVAL_MS))
  }
  return 'page_not_ready'
}

export async function runDeviceTask(pairing, taskId, source, canRun, signal) {
  if (!await canRun()) return 'unavailable'
  const path = `${DEVICE_TASKS_PATH}/${encodeURIComponent(taskId)}`
  let task
  try {
    // 等待领取回执后再打开页面，停用期间已领取的任务仍可释放给手工流程。
    task = await postJson(pairing, `${path}/claim`, { overview_supported: true }, pairing.token)
  } catch (error) {
    return error?.status === 409 ? 'waiting' : 'unavailable'
  }

  async function defer(reason = 'page_not_ready') {
    try {
      await postJson(pairing, `${path}/defer`, { reason }, pairing.token)
      return 'waiting'
    } catch {
      return 'unavailable'
    }
  }

  try {
    const url = parseTaskTarget(task, taskId)
    if (!url || !await canRun()) return defer()
    const tabId = await pickTargetTab(url, source, canRun)
    if (typeof tabId !== 'number') return defer()
    const page = await waitForTarget(tabId, url.href, signal)
    if (page !== 'ready') return defer(page)
    if (!await canRun()) return defer()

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
    return 'done'
  } catch {
    return defer()
  }
}
