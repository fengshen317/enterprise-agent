import { focusDeviceTask, runDeviceTask } from './device-task.mjs'
import {
  AUTO_ACCESS_KEY, AUTO_ACCESS_ORIGINS, AUTO_ACCESS_STATUS_KEY, DEVICE_STATUS_PATH, PAIRING_STATUS_KEY,
  PAIR_PATH, STORAGE_KEY, PilotError, isTaskId, parseServer, postJson,
} from './settings.mjs'

const BRIDGE_ID = 'sequence-paired-origin'
const UNAVAILABLE = Object.freeze({ autoEnabled: false, status: 'unavailable' })
let pairingInProgress = false
let accessInProgress = false
let autoRunController = new AbortController()
const runningTasks = new Map()

function cancelAutoRuns() {
  autoRunController.abort()
  autoRunController = new AbortController()
}

async function getPairing() {
  const saved = (await chrome.storage.local.get(STORAGE_KEY))[STORAGE_KEY]
  if (typeof saved?.origin !== 'string' || typeof saved.deviceId !== 'string' || !saved.deviceId
    || typeof saved.token !== 'string' || !saved.token) return
  return { ...parseServer(saved.origin), deviceId: saved.deviceId, token: saved.token }
}

async function synchronizeBridge() {
  const server = await getPairing()
  const options = { ids: [BRIDGE_ID] }
  const [registered] = await chrome.scripting.getRegisteredContentScripts(options)
  if (!server || !await chrome.permissions.contains({ origins: [server.pattern] })) {
    if (registered) await chrome.scripting.unregisterContentScripts(options)
    return
  }
  if (registered?.matches?.[0] !== server.pattern) {
    if (registered) await chrome.scripting.unregisterContentScripts(options)
    await chrome.scripting.registerContentScripts([{
      id: BRIDGE_ID,
      matches: [server.pattern],
      js: ['sequence-bridge.js'],
      allFrames: false,
      runAt: 'document_start',
      persistAcrossSessions: true,
    }])
  }

  // 动态注册只覆盖之后的导航，已打开的序列页也需要接收授权状态。
  const tabs = await chrome.tabs.query({ url: server.pattern })
  await Promise.allSettled(tabs.filter((tab) => typeof tab.id === 'number' && tab.url
    && new URL(tab.url).origin === server.origin)
    .map((tab) => chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ['sequence-bridge.js'] })))
}

let bridgeUpdate = Promise.resolve()
function refreshBridge() {
  bridgeUpdate = bridgeUpdate.catch(() => {}).then(synchronizeBridge)
  return bridgeUpdate
}

async function hasAutoAccess(pairing, signal) {
  if (signal.aborted || accessInProgress || pairingInProgress) return false
  const {
    [STORAGE_KEY]: saved,
    [AUTO_ACCESS_KEY]: autoOrigin,
  } = await chrome.storage.local.get([STORAGE_KEY, AUTO_ACCESS_KEY])
  return saved?.deviceId === pairing.deviceId && saved.origin === pairing.origin && autoOrigin === pairing.origin
    && await chrome.permissions.contains({ origins: AUTO_ACCESS_ORIGINS })
    && !signal.aborted && !accessInProgress && !pairingInProgress
}

async function handleBridge(message, sender) {
  if (sender.frameId !== 0 || !sender.tab || !sender.url || !sender.origin
    || (sender.documentLifecycle && sender.documentLifecycle !== 'active')) return UNAVAILABLE
  const pairing = await getPairing()
  if (!pairing || sender.origin !== pairing.origin || new URL(sender.url).origin !== pairing.origin) {
    return UNAVAILABLE
  }

  const signal = autoRunController.signal
  const canRun = () => hasAutoAccess(pairing, signal)
  if (!await canRun()) return UNAVAILABLE
  if (message.action === 'status') return { autoEnabled: true, status: 'ready' }
  if (message.action === 'focus' && isTaskId(message.taskId)) {
    return { autoEnabled: true, status: await focusDeviceTask(pairing, message.taskId, sender.tab) }
  }
  if (!['run', 'resume'].includes(message.action) || !isTaskId(message.taskId)) return UNAVAILABLE

  const key = `${pairing.deviceId}:${message.taskId}`
  let pending = runningTasks.get(key)
  if (!pending) {
    pending = runDeviceTask(pairing, message.taskId, sender.tab, canRun, signal, {
      resumeOnly: message.action === 'resume',
    })
      .finally(() => runningTasks.delete(key))
    runningTasks.set(key, pending)
  }
  const status = await pending
  return { autoEnabled: await canRun(), status }
}

async function enableAutoAccess(origin, permissionRequest) {
  if (!await permissionRequest) throw new PilotError('未授予所有网站访问权限。')
  const pairing = await getPairing()
  if (pairing?.origin !== origin || !await chrome.permissions.contains({ origins: AUTO_ACCESS_ORIGINS })) {
    await chrome.permissions.remove({ origins: AUTO_ACCESS_ORIGINS })
    throw new PilotError('请先完成设备配对。')
  }
  try {
    await chrome.storage.local.set({ [AUTO_ACCESS_KEY]: origin })
    await refreshBridge()
  } catch (error) {
    await disableAutoAccess().catch(() => {})
    throw error
  }
  return '已允许访问所有网站。'
}

async function disableAutoAccess(origin) {
  const preference = chrome.storage.local.remove(AUTO_ACCESS_KEY)
  const removal = chrome.permissions.remove({ origins: AUTO_ACCESS_ORIGINS })
  // Chromium 撤销通配时也会移除窄权限，同一手势中紧接着恢复原配对域。
  const restoration = origin && chrome.permissions.request({ origins: [parseServer(origin).pattern] }).catch(() => false)
  await Promise.all([preference, removal, restoration])
  if ((await chrome.permissions.getAll()).origins?.some((origin) => AUTO_ACCESS_ORIGINS.includes(origin))) {
    return '已停止自动执行。请在浏览器扩展设置中收回所有网站访问权限。'
  }
  const pairing = await getPairing()
  if (pairing && !await chrome.permissions.contains({ origins: [pairing.pattern] })) {
    return '已关闭所有网站访问。请恢复序列站点权限。'
  }
  return '已关闭所有网站访问。'
}

async function restoreServiceAccess(server, permissionRequest) {
  if (!await permissionRequest) throw new PilotError('未授予序列站点权限。')
  const pairing = await getPairing()
  if (pairing?.origin !== server.origin) {
    await removePermission(server.pattern)
    throw new PilotError('请先完成设备配对。')
  }
  await refreshBridge()
  return '序列站点权限已恢复。'
}

chrome.runtime.onInstalled.addListener(() => { void refreshBridge().catch(() => {}) })
chrome.runtime.onStartup.addListener(() => { void refreshBridge().catch(() => {}) })
chrome.permissions.onRemoved.addListener(({ origins }) => {
  if (origins?.some((origin) => AUTO_ACCESS_ORIGINS.includes(origin))) {
    cancelAutoRuns()
    void chrome.storage.local.remove(AUTO_ACCESS_KEY).catch(() => {})
  }
})

async function removePermission(pattern) {
  try {
    return await chrome.permissions.remove({ origins: [pattern] })
  } catch {
    return false
  }
}

async function claimPairing(server, code, permissionRequest) {
  if (!await permissionRequest) {
    throw new PilotError('未授予 Sequence 服务访问权限。')
  }
  // 权限对话框可能关闭工具栏弹出页，后台仍可完成配对和保存设备凭据。
  await chrome.storage.local.setAccessLevel({ accessLevel: 'TRUSTED_CONTEXTS' })
  const previous = (await chrome.storage.local.get(STORAGE_KEY))[STORAGE_KEY]
  let next
  try {
    const result = await postJson(server, PAIR_PATH, { code, name: 'Sequence 浏览器扩展' })
    if (typeof result?.device_id !== 'string' || !result.device_id
      || typeof result?.token !== 'string' || !result.token) {
      throw new PilotError('Sequence 服务未返回有效的设备凭据。')
    }
    next = { ...server, deviceId: result.device_id, token: result.token }
    await chrome.storage.local.set({ [STORAGE_KEY]: next })
  } catch (error) {
    if (server.pattern !== previous?.pattern) await removePermission(server.pattern)
    throw error
  }

  const removePrevious = previous && previous.pattern !== next.pattern
  const permissionRemoved = !removePrevious || await removePermission(previous.pattern)
  cancelAutoRuns()
  await refreshBridge().catch(() => {})
  return permissionRemoved ? '设备已配对。' : '设备已配对。可在扩展设置中撤销旧服务的访问权限。'
}

async function verifyPairing() {
  const saved = (await chrome.storage.local.get(STORAGE_KEY))[STORAGE_KEY]
  if (typeof saved?.origin !== 'string' || typeof saved.token !== 'string' || !saved.token) {
    throw new PilotError('请先配对设备。')
  }
  const server = parseServer(saved.origin)
  if (!await chrome.permissions.contains({ origins: [server.pattern] })) {
    throw new PilotError('服务访问权限已撤销，请重新配对。')
  }
  const device = await postJson(server, DEVICE_STATUS_PATH, {}, saved.token)
  if (typeof device?.id !== 'string' || !device.id || device.id !== saved.deviceId) {
    throw new PilotError('Sequence 服务返回的设备状态无效。')
  }
  return '设备已连接。'
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (sender.id !== chrome.runtime.id) return
  if (message?.type === 'sequence-bridge') {
    void handleBridge(message, sender).catch(() => UNAVAILABLE).then(sendResponse)
    return true
  }
  if (sender.url !== chrome.runtime.getURL('popup.html')) return
  if (message?.type === 'sequence-bind-tab' && isTaskId(message.taskId) && Number.isInteger(message.tabId)) {
    void (async () => {
      const pairing = await getPairing()
      const signal = autoRunController.signal
      if (!pairing || !await hasAutoAccess(pairing, signal)) return 'unavailable'
      const tab = await chrome.tabs.get(message.tabId)
      if (!tab.active || tab.url !== message.url || tab.pendingUrl) return 'unavailable'
      return runDeviceTask(pairing, message.taskId, tab, () => hasAutoAccess(pairing, signal), signal, {
        bindUrl: tab.url,
      })
    })().catch(() => 'unavailable').then(sendResponse)
    return true
  }
  if (['sequence-auto-enable', 'sequence-auto-disable', 'sequence-service-restore'].includes(message?.type)) {
    if (pairingInProgress || accessInProgress) {
      sendResponse('扩展正在处理权限，请稍后重试。')
      return
    }
    let server
    try {
      server = parseServer(message.origin)
    } catch {
      sendResponse('配对服务地址无效。')
      return
    }
    accessInProgress = true
    let access
    if (message.type === 'sequence-auto-enable') {
      // 弹出页在配对且收到可信点击时发送此消息，权限请求需在用户手势中发起。
      access = enableAutoAccess(server.origin, chrome.permissions.request({ origins: AUTO_ACCESS_ORIGINS }))
    } else if (message.type === 'sequence-auto-disable') {
      cancelAutoRuns()
      access = disableAutoAccess(server.origin)
    } else {
      access = restoreServiceAccess(server, chrome.permissions.request({ origins: [server.pattern] }))
    }
    void access.catch((error) => error instanceof PilotError ? error.message : '无法修改所有网站访问权限，请重试。')
      .then(async (status) => {
        try {
          await chrome.storage.session.set({ [AUTO_ACCESS_STATUS_KEY]: status })
        } catch {
          // 弹出页仍可显示同步返回的授权结果。
        } finally {
          accessInProgress = false
          sendResponse(status)
        }
      })
    return true
  }
  if (message?.type === 'sequence-status') {
    void verifyPairing()
      .catch((error) => error instanceof PilotError ? error.message : '无法验证设备连接状态，请重试。')
      .then(sendResponse)
    return true
  }
  if (message?.type !== 'sequence-pair') return
  if (pairingInProgress || accessInProgress) {
    sendResponse('设备配对已在处理。')
    return
  }

  let server
  try {
    server = parseServer(message.origin)
    if (typeof message.code !== 'string' || !message.code || message.code.length > 128) {
      throw new PilotError('请输入一次性配对码。')
    }
  } catch (error) {
    sendResponse(error instanceof PilotError ? error.message : '配对参数无效。')
    return
  }

  // 在表单提交传入的用户操作上下文中立即提出权限申请。
  let request
  try {
    request = chrome.permissions.request({ origins: [server.pattern] })
  } catch {
    sendResponse('无法请求 Sequence 服务访问权限。')
    return
  }
  pairingInProgress = true
  void claimPairing(server, message.code, request)
    .catch((error) => error instanceof PilotError ? error.message : '设备配对未完成，请重试。')
    .then(async (status) => {
      try {
        await chrome.storage.session.remove(AUTO_ACCESS_STATUS_KEY)
        await chrome.storage.session.set({ [PAIRING_STATUS_KEY]: status })
      } catch {
        // 即使会话状态无法保存，仍向尚未关闭的弹出页返回结果。
      } finally {
        pairingInProgress = false
        sendResponse(status)
      }
    })
  return true
})
