import { onBeforeUnmount, ref } from 'vue'
import { ApiError } from '../../api/client'
import { UnconfirmedWrite } from '../../api/documentWrites'

const intervals = [15_000, 45_000, 120_000]

// 浏览器即使一直显示在线，也可能经历网关超时。有限补查后仍能在重新联网时核对。
export function useDocumentRecovery() {
  const pending = ref('')
  let cancel: (() => void) | undefined
  let disposed = false

  function stop(): void {
    cancel?.()
    cancel = undefined
    pending.value = ''
  }

  function track(error: unknown, confirmed: (document: unknown) => void, failed: (message: string) => void): boolean {
    if (!(error instanceof UnconfirmedWrite) || disposed) return false
    stop()
    pending.value = error.message
    const check = error.check
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    let step = 0
    let active = true
    let checking = false

    function schedule(): void {
      if (step < intervals.length) timer = setTimeout(verify, intervals[step++])
    }

    async function verify(): Promise<void> {
      if (!active || checking) return
      checking = true
      clearTimeout(timer)
      try {
        const receipt = await check(controller.signal)
        if (active && receipt) {
          confirmed(receipt.document)
          stop()
        }
      } catch (reason) {
        if (!active) return
        if (!(reason instanceof ApiError) || (reason.status > 0 && reason.status < 500 && !reason.isTimeout)) {
          stop()
          failed(reason instanceof Error ? reason.message : '无法核对操作，请刷新文件状态。')
        }
      } finally {
        checking = false
        if (active) schedule()
      }
    }
    cancel = () => {
      active = false
      controller.abort()
      clearTimeout(timer)
      window.removeEventListener('online', verify)
    }
    window.addEventListener('online', verify)
    schedule()
    return true
  }

  onBeforeUnmount(() => {
    disposed = true
    stop()
  })
  return { pending, stop, track }
}
