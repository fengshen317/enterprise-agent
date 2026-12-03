import { readActiveTable } from './read-table.mjs'
import {
  PAIRING_STATUS_KEY, SNAPSHOT_LIMITS, SNAPSHOT_PATH, STORAGE_KEY,
  PilotError, parseColumns, parseServer, postJson,
} from './settings.mjs'

const pairForm = document.querySelector('#pair-form')
const snapshotForm = document.querySelector('#snapshot-form')
const serverInput = document.querySelector('#server')
const codeInput = document.querySelector('#code')
const columnsInput = document.querySelector('#columns')
const pairButton = document.querySelector('#pair')
const snapshotButton = document.querySelector('#snapshot')
const destination = document.querySelector('#destination')
const status = document.querySelector('#status')

let pairing
let ready = false
let busy = false

function setBusy(value) {
  busy = value
  pairButton.disabled = !ready || busy
  snapshotButton.disabled = !ready || busy || !pairing
}

function renderPairing() {
  if (pairing) {
    serverInput.value = pairing.origin
    destination.textContent = `将上传当前标签页的标题、脱敏地址和指定列至 ${pairing.origin}。`
    pairButton.textContent = '重新配对'
  }
}

function showError(error) {
  status.textContent = error instanceof PilotError ? error.message : '操作未完成，请重试。'
}

pairForm.addEventListener('submit', async (event) => {
  event.preventDefault()
  if (!event.isTrusted || busy || !ready) return

  try {
    const server = parseServer(serverInput.value)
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
    const hasPermission = await chrome.permissions.contains({ origins: [target.pattern] })
    if (!hasPermission) throw new PilotError('服务访问权限已撤销，请重新配对。')

    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true })
    if (typeof tab?.id !== 'number' || !/^https?:\/\//u.test(tab.url ?? '')) {
      throw new PilotError('请在要读取的 HTTP 或 HTTPS 页面打开扩展。')
    }

    status.textContent = '正在读取指定列。'
    let injected
    try {
      [injected] = await chrome.scripting.executeScript({
        target: { tabId: tab.id, frameIds: [0] },
        world: 'ISOLATED',
        func: readActiveTable,
        args: [tab.url, columns, SNAPSHOT_LIMITS],
      })
    } catch {
      throw new PilotError('无法读取此标签页，请在目标页面重新打开扩展。')
    }
    const result = injected?.result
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
  if (typeof saved?.origin === 'string' && typeof saved.token === 'string' && saved.token) {
    pairing = { ...saved, ...parseServer(saved.origin) }
    renderPairing()
    setBusy(busy)
  }
}

chrome.storage.onChanged.addListener((changes, area) => {
  if (area === 'local' && changes[STORAGE_KEY]) loadPairing(changes[STORAGE_KEY].newValue)
  if (area === 'session' && changes[PAIRING_STATUS_KEY] && !busy) {
    status.textContent = changes[PAIRING_STATUS_KEY].newValue ?? ''
  }
})

try {
  // local 默认还对内容脚本开放，设备令牌只允许扩展自身页面访问。
  await chrome.storage.local.setAccessLevel({ accessLevel: 'TRUSTED_CONTEXTS' })
  const [stored, session] = await Promise.all([
    chrome.storage.local.get(STORAGE_KEY),
    chrome.storage.session.get(PAIRING_STATUS_KEY),
  ])
  loadPairing(stored[STORAGE_KEY])
  status.textContent = session[PAIRING_STATUS_KEY] ?? ''
  ready = true
  setBusy(false)
} catch {
  status.textContent = '无法初始化扩展的受限存储，请检查浏览器版本和扩展权限。'
}
