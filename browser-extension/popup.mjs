import { readActiveTable } from './read-table.mjs'
import { resolveDeviceTaskReader } from './device-task.mjs'
import {
  AUTO_ACCESS_ORIGINS, AUTO_ACCESS_STATUS_KEY, DEVICE_TASKS_PATH, PAIRING_STATUS_KEY,
  SNAPSHOT_LIMITS, SNAPSHOT_PATH, STORAGE_KEY, PilotError, parseColumns, parseDeviceTasks,
  parseServer, postJson,
} from './settings.mjs'

const pairForm = document.querySelector('#pair-form')
const snapshotForm = document.querySelector('#snapshot-form')
const serverInput = document.querySelector('#server')
const codeInput = document.querySelector('#code')
const columnsInput = document.querySelector('#columns')
const pairButton = document.querySelector('#pair')
const connectionButton = document.querySelector('#connection')
const autoAccessSection = document.querySelector('#auto-access')
const autoAccessToggle = document.querySelector('#auto-access-toggle')
const snapshotButton = document.querySelector('#snapshot')
const destination = document.querySelector('#destination')
const status = document.querySelector('#status')
const tasksSection = document.querySelector('#tasks')
const taskMessage = document.querySelector('#task-message')
const taskList = document.querySelector('#task-list')

let pairing
let hasBroadAccess = false
let serviceAllowed = false
let ready = false
let busy = false
let taskPage
let tasks = []

function setBusy(value) {
  busy = value
  pairButton.disabled = !ready || busy
  connectionButton.disabled = !ready || busy || !pairing
  autoAccessToggle.disabled = !ready || busy || !pairing
  snapshotButton.disabled = !ready || busy || !pairing
  for (const button of taskList.querySelectorAll('button')) button.disabled = !ready || busy
}

function renderPairing() {
  if (pairing) {
    serverInput.value = pairing.origin
    destination.textContent = `将上传当前标签页的标题、脱敏地址和指定列至 ${pairing.origin}。`
    pairButton.textContent = '重新配对'
  } else {
    destination.textContent = '配对后可上传当前标签页的标题、页面地址和指定列。'
    pairButton.textContent = '配对设备'
  }
  connectionButton.hidden = !pairing
  autoAccessSection.hidden = !pairing
  tasksSection.hidden = !pairing
}

async function refreshAutoAccess() {
  const target = pairing
  const [granted, servicePermission] = await Promise.all([
    chrome.permissions.getAll(),
    target ? chrome.permissions.contains({ origins: [target.pattern] }) : false,
  ])
  if (target !== pairing) return
  hasBroadAccess = granted.origins?.some((origin) => AUTO_ACCESS_ORIGINS.includes(origin)) ?? false
  serviceAllowed = servicePermission
  autoAccessToggle.textContent = hasBroadAccess ? '关闭所有网站访问'
    : serviceAllowed ? '允许访问所有网站' : '恢复序列站点权限'
  setBusy(busy)
}

function showError(error, output = status) {
  output.textContent = error instanceof PilotError ? error.message : '操作未完成，请重试。'
}

async function requireServicePermission(target) {
  if (!await chrome.permissions.contains({ origins: [target.pattern] })) {
    throw new PilotError('服务访问权限已撤销，请重新配对。')
  }
}

async function getActiveHttpTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true })
  if (typeof tab?.id !== 'number' || !/^https?:\/\//u.test(tab.url ?? '')) {
    throw new PilotError('请在目标 HTTP 或 HTTPS 页面打开扩展。')
  }
  return tab
}

async function executeInPage(tab, func, args) {
  try {
    const [injected] = await chrome.scripting.executeScript({
      target: { tabId: tab.id, frameIds: [0] },
      world: 'ISOLATED',
      func,
      args: [tab.url, ...args],
    })
    return injected?.result
  } catch {
    throw new PilotError('无法访问此标签页，请在目标页面重新打开扩展。')
  }
}

async function verifyTaskPage(expected) {
  const tab = await getActiveHttpTab()
  if (tab.id !== expected.id || tab.url !== expected.url || (tab.pendingUrl && tab.pendingUrl !== expected.url)) {
    throw new PilotError('当前页面已切换，请在目标页面重新打开扩展。')
  }
  return tab
}

function renderTasks() {
  taskList.replaceChildren()
  if (!taskPage) return

  const url = new URL(taskPage.url)
  for (const task of tasks) {
    const item = document.createElement('li')
    const source = document.createElement('p')
    source.textContent = url.origin + url.pathname
    const operation = document.createElement('p')
    if (task.operation === 'read') {
      operation.textContent = `读取表格列：${task.columns.join('、')}`
    } else if (task.operation === 'overview') {
      operation.textContent = '读取页面概览'
    } else if (task.operation === 'workflow') {
      operation.textContent = '读取网站数据'
    } else {
      operation.textContent = `预览表单填写：${task.fields.map(({ label }) => label).join('、')}`
    }
    const button = document.createElement('button')
    button.type = 'button'
    button.textContent = task.operation === 'workflow' ? '使用当前网页' : '执行问答任务'
    button.setAttribute('aria-description', operation.textContent)
    button.disabled = !ready || busy
    button.addEventListener('click', (event) => {
      if (event.isTrusted && ready && !busy) void executeTask(task)
    })
    item.append(source, operation, button)
    taskList.append(item)
  }
}

async function loadTasks() {
  const target = pairing
  taskPage = undefined
  tasks = []
  renderTasks()
  if (!target) return

  taskMessage.textContent = '正在查询当前页面的问答任务。'
  try {
    await requireServicePermission(target)
    const tab = await getActiveHttpTab()
    const url = new URL(tab.url)
    if (url.username || url.password || tab.url.length > SNAPSHOT_LIMITS.urlCharacters) {
      throw new PilotError('当前页面地址无法用于查询问答任务。')
    }
    const payload = await postJson(target, DEVICE_TASKS_PATH, {
      url: tab.url, overview_supported: true, workflow_supported: true,
    }, target.token)
    const nextTasks = parseDeviceTasks(payload, tab.url)
    const currentTab = await verifyTaskPage(tab)
    if (target !== pairing) return

    taskPage = { id: currentTab.id, url: currentTab.url }
    tasks = nextTasks
    taskMessage.textContent = tasks.length ? '' : '当前页面没有待执行的问答任务。'
    renderTasks()
  } catch (error) {
    if (target === pairing) showError(error, taskMessage)
  }
}

async function executeTask(task) {
  const target = pairing
  const expected = taskPage
  if (!target || !expected || task.url !== expected.url || !tasks.includes(task)) return

  setBusy(true)
  try {
    await requireServicePermission(target)
    const tab = await verifyTaskPage(expected)
    if (task.operation === 'workflow') {
      const result = await chrome.runtime.sendMessage({
        type: 'sequence-bind-tab', taskId: task.id, tabId: tab.id, url: tab.url,
      })
      if (result === 'unavailable') throw new PilotError('请确认已允许访问所有网站，并在要读取的标签页重试。')
      status.textContent = result === 'done' ? '页面结果已回到序列问答。' : '任务状态已回到序列问答，请查看提示。'
      await loadTasks()
      return
    }
    const { func, args, resultKey } = resolveDeviceTaskReader(task)
    const processingText = {
      snapshot: '正在读取问答指定列。',
      overview: '正在读取页面概览。',
      preview: '正在校验拟填写的字段。',
    }
    status.textContent = processingText[resultKey]
    const result = await executeInPage(tab, func, args)
    const pageData = result?.[resultKey]
    if (!pageData) {
      const overviewErrors = {
        target_unavailable: '当前页面已切换，请在目标页面重新打开扩展。',
        login_required: '请登录目标网站后手动执行。',
        overview_url_limit: '页面地址超出概览长度限制。',
      }
      const error = resultKey === 'overview' ? overviewErrors[result?.error] : result?.error
      throw new PilotError(error ?? '当前页面未返回问答任务结果。')
    }
    await verifyTaskPage(expected)
    if (target !== pairing) throw new PilotError('配对设备已更换，请重新查询问答任务。')

    // 回执使用复核后的原始页面地址绑定任务，手动快照仍沿用脚本返回的脱敏地址。
    const resultPath = DEVICE_TASKS_PATH + '/' + encodeURIComponent(task.id) + '/result'
    await postJson(target, resultPath, { ...pageData, url: expected.url }, target.token)
    if (target === pairing && expected === taskPage) {
      tasks = tasks.filter((pending) => pending !== task)
      taskMessage.textContent = tasks.length ? '' : '当前页面没有待执行的问答任务。'
      renderTasks()
    }
    const truncated = (result.truncated || pageData.truncated) ? '（达到读取上限）' : ''
    if (resultKey === 'snapshot') {
      status.textContent = `已回传 ${pageData.rows.length} 行${truncated}。`
    } else if (resultKey === 'overview') {
      status.textContent = `页面概览已回传${truncated}。`
    } else {
      status.textContent = '表单填写预览已回传。'
    }
  } catch (error) {
    showError(error)
  } finally {
    setBusy(false)
  }
}

connectionButton.addEventListener('click', async (event) => {
  if (!event.isTrusted || !ready || busy || !pairing) return
  setBusy(true)
  try {
    status.textContent = '正在验证设备连接。'
    status.textContent = await chrome.runtime.sendMessage({ type: 'sequence-status' })
  } catch (error) {
    showError(error)
  } finally {
    setBusy(false)
  }
})

autoAccessToggle.addEventListener('click', async (event) => {
  if (!event.isTrusted || !ready || busy || !pairing || autoAccessToggle.disabled) return
  setBusy(true)
  try {
    const type = hasBroadAccess ? 'sequence-auto-disable'
      : serviceAllowed ? 'sequence-auto-enable' : 'sequence-service-restore'
    status.textContent = await chrome.runtime.sendMessage({ type, origin: pairing.origin })
    await refreshAutoAccess()
  } catch (error) {
    showError(error)
  } finally {
    setBusy(false)
  }
})

pairForm.addEventListener('submit', async (event) => {
  event.preventDefault()
  if (!event.isTrusted || busy || !ready) return

  try {
    const server = parseServer(serverInput.value)
    if (hasBroadAccess && server.origin !== pairing?.origin) {
      throw new PilotError('更换序列服务前，请先关闭所有网站访问。')
    }
    const code = codeInput.value.trim()
    if (!code) throw new PilotError('请输入一次性配对码。')
    codeInput.value = ''
    setBusy(true)
    status.textContent = '正在请求服务访问权限。'
    status.textContent = await chrome.runtime.sendMessage({ type: 'sequence-pair', origin: server.origin, code })
  } catch (error) {
    showError(error)
  } finally {
    setBusy(false)
  }
})

snapshotForm.addEventListener('submit', async (event) => {
  event.preventDefault()
  if (!event.isTrusted || busy || !pairing) return

  const target = pairing
  try {
    const columns = parseColumns(columnsInput.value)
    setBusy(true)
    await requireServicePermission(target)
    const tab = await getActiveHttpTab()

    status.textContent = '正在读取指定列。'
    const result = await executeInPage(tab, readActiveTable, [columns, SNAPSHOT_LIMITS])
    if (!result?.snapshot) {
      throw new PilotError(result?.error ?? '当前标签页未返回表格快照。')
    }

    status.textContent = '正在上传快照。'
    const receipt = await postJson(target, SNAPSHOT_PATH, result.snapshot, target.token)
    if (typeof receipt?.id !== 'string' || !receipt.id) {
      throw new PilotError('Sequence 服务未返回快照编号。')
    }
    const limitNotice = result.truncated ? '（达到读取上限）' : ''
    status.textContent =
      `已上传 ${result.snapshot.rows.length} 行${limitNotice}，快照编号 ${receipt.id}。`
  } catch (error) {
    showError(error)
  } finally {
    setBusy(false)
  }
})

function loadPairing(saved) {
  pairing = typeof saved?.origin === 'string' && typeof saved.token === 'string' && saved.token
    ? { ...saved, ...parseServer(saved.origin) }
    : undefined
  renderPairing()
  setBusy(busy)
}

chrome.storage.onChanged.addListener((changes, area) => {
  if (area === 'local' && changes[STORAGE_KEY]) {
    loadPairing(changes[STORAGE_KEY].newValue)
    if (ready) void loadTasks()
  }
  if (area === 'local' && changes[STORAGE_KEY]) {
    void refreshAutoAccess().catch(() => {})
  }
  if (area === 'session' && changes[PAIRING_STATUS_KEY] && !busy) {
    status.textContent = changes[PAIRING_STATUS_KEY].newValue ?? ''
  }
  if (area === 'session' && changes[AUTO_ACCESS_STATUS_KEY] && !busy) {
    status.textContent = changes[AUTO_ACCESS_STATUS_KEY].newValue ?? ''
  }
})

function refreshBrowserPermissions() {
  void refreshAutoAccess().catch(() => {})
}
chrome.permissions.onAdded.addListener(refreshBrowserPermissions)
chrome.permissions.onRemoved.addListener(refreshBrowserPermissions)

try {
  // local 默认还对内容脚本开放，设备令牌只允许扩展自身页面访问。
  await chrome.storage.local.setAccessLevel({ accessLevel: 'TRUSTED_CONTEXTS' })
  const [stored, session] = await Promise.all([
    chrome.storage.local.get(STORAGE_KEY),
    chrome.storage.session.get([PAIRING_STATUS_KEY, AUTO_ACCESS_STATUS_KEY]),
  ])
  loadPairing(stored[STORAGE_KEY])
  status.textContent = session[AUTO_ACCESS_STATUS_KEY] ?? session[PAIRING_STATUS_KEY] ?? ''
  await refreshAutoAccess()
  ready = true
  setBusy(false)
  void loadTasks()
} catch {
  status.textContent = '无法初始化扩展的受限存储，请检查浏览器版本和扩展权限。'
}
