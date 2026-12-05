(() => {
  if (window !== window.top || globalThis.sequenceBrowserBridgeInstalled) return
  globalThis.sequenceBrowserBridgeInstalled = true
  const origin = window.location.origin

  window.addEventListener('message', async (event) => {
    const request = event.data
    if (event.source !== window || event.origin !== origin
      || request?.channel !== 'sequence-browser-bridge'
      || !['status', 'run', 'resume', 'focus'].includes(request.type)
      || typeof request.requestId !== 'string' || !request.requestId.length || request.requestId.length > 128
      || (request.type !== 'status' && (typeof request.taskId !== 'string'
        || !/^[a-zA-Z0-9_-]{1,128}$/u.test(request.taskId)))) return

    const fallback = { autoEnabled: false, status: 'unavailable' }
    let reply
    try {
      // 后台按 Chromium 提供的 sender 信息复核配对来源，页面只能传任务编号。
      reply = await chrome.runtime.sendMessage({ type: 'sequence-bridge', action: request.type, taskId: request.taskId })
    } catch {
      reply = fallback
    }
    const { autoEnabled, status } = reply ?? fallback
    window.postMessage({
      channel: 'sequence-browser-bridge-response',
      requestId: request.requestId,
      autoEnabled,
      status,
      ...(request.type === 'status' ? { overviewSupported: true, workflowSupported: true } : {}),
    }, origin)
  })
})()
