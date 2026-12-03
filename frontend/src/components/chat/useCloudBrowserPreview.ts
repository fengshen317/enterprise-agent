import { ref, watch, type Ref } from 'vue'
import { getCloudBrowserFrame, getCloudBrowserSession, type CloudBrowserSession } from '../../api/browser'
import { ApiError } from '../../api/client'

const previewIntervalMs = 700
const retryIntervalMs = 2000
const sessionIntervalMs = 5000

export function browserSessionGone(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 404 || error.status === 410)
}

export function browserError(error: unknown): string {
  return error instanceof Error ? error.message : '浏览器操作失败，请稍后重试'
}

export function useCloudBrowserPreview(
  session: Ref<CloudBrowserSession | null>,
  paused: Readonly<Ref<boolean>>,
  ended: (message: string) => void,
): { frame: Ref<string>; previewError: Ref<string> } {
  const frame = ref('')
  const previewError = ref('')

  function replaceFrame(value = ''): void {
    if (frame.value) URL.revokeObjectURL(frame.value)
    frame.value = value
  }

  watch(() => session.value?.status === 'active' ? session.value.id : null, (id, _, onCleanup) => {
    if (!id) return
    const sessionId = id
    const controller = new AbortController()
    let timer: number | undefined
    let lastStatus = Date.now()
    let checkingStatus = false

    async function checkSession(): Promise<void> {
      const before = session.value
      checkingStatus = true
      lastStatus = Date.now()
      try {
        const latest = await getCloudBrowserSession(sessionId)
        if (controller.signal.aborted || session.value !== before) return
        if (latest.status === 'closed') ended('云端会话已结束，可以重新打开。')
        else session.value = latest
      } catch (error) {
        if (!controller.signal.aborted && session.value === before && browserSessionGone(error)) ended(browserError(error))
      } finally {
        checkingStatus = false
      }
    }

    async function poll(): Promise<void> {
      let next = previewIntervalMs
      try {
        if (!paused.value) {
          const jpeg = await getCloudBrowserFrame(sessionId, controller.signal)
          if (controller.signal.aborted) return
          replaceFrame(URL.createObjectURL(jpeg))
          previewError.value = ''
          if (!checkingStatus && Date.now() - lastStatus >= sessionIntervalMs) void checkSession()
        }
      } catch (error) {
        if (controller.signal.aborted) return
        if (browserSessionGone(error)) {
          ended(browserError(error))
          return
        }
        previewError.value = browserError(error)
        next = retryIntervalMs
      } finally {
        if (!controller.signal.aborted && session.value?.status === 'active' && session.value.id === id) {
          timer = window.setTimeout(() => void poll(), next)
        }
      }
    }

    onCleanup(() => {
      controller.abort()
      if (timer !== undefined) window.clearTimeout(timer)
      replaceFrame()
      previewError.value = ''
    })
    void poll()
  })
  return { frame, previewError }
}
