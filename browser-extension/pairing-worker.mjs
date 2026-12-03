import {
  PAIRING_STATUS_KEY, PAIR_PATH, STORAGE_KEY, PilotError, parseServer, postJson,
} from './settings.mjs'

let pairingInProgress = false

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
  return permissionRemoved ? '设备已配对。' : '设备已配对。可在扩展设置中撤销旧服务的访问权限。'
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message?.type !== 'sequence-pair' || sender.id !== chrome.runtime.id
    || sender.url !== chrome.runtime.getURL('popup.html')) return
  if (pairingInProgress) {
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
