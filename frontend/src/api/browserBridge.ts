const requestChannel = 'sequence-browser-bridge'
const responseChannel = 'sequence-browser-bridge-response'
const statusTimeoutMs = 750
const executionTimeoutMs = 45_000

type BrowserBridgeRequest = { type: 'status' } | { type: 'run' | 'resume' | 'focus'; taskId: string }

export interface BrowserBridgeResponse {
  autoEnabled: boolean
  overviewSupported?: boolean
  workflowSupported?: boolean
  status: 'ready' | 'done' | 'waiting' | 'unavailable'
}

export function requestBrowserBridge(
  request: BrowserBridgeRequest,
  signal: AbortSignal,
): Promise<BrowserBridgeResponse | null> {
  const origin = window.location.origin
  if (signal.aborted || origin === 'null' || typeof window.crypto?.randomUUID !== 'function') {
    return Promise.resolve(null)
  }
  const requestId = window.crypto.randomUUID()
  return new Promise(resolve => {
    function finish(value: BrowserBridgeResponse | null): void {
      window.clearTimeout(timer)
      window.removeEventListener('message', receive)
      signal.removeEventListener('abort', abort)
      resolve(value)
    }

    function abort(): void {
      finish(null)
    }

    function receive(event: MessageEvent<unknown>): void {
      if (event.source !== window || event.origin !== origin || !event.data || typeof event.data !== 'object') return
      const data = event.data as Record<string, unknown>
      if (data.channel !== responseChannel || data.requestId !== requestId || typeof data.autoEnabled !== 'boolean'
        || (data.status !== 'ready' && data.status !== 'done' && data.status !== 'waiting' && data.status !== 'unavailable')) return
      finish({
        autoEnabled: data.autoEnabled, status: data.status,
        overviewSupported: data.overviewSupported === true, workflowSupported: data.workflowSupported === true,
      })
    }

    const timer = window.setTimeout(abort, request.type === 'run' ? executionTimeoutMs : statusTimeoutMs)
    window.addEventListener('message', receive)
    signal.addEventListener('abort', abort, { once: true })
    // 页面桥只负责交接任务编号，任务详情由配对扩展向服务端获取。
    const message = { channel: requestChannel, requestId, type: request.type }
    window.postMessage(request.type === 'status' ? message : { ...message, taskId: request.taskId }, origin)
  })
}
