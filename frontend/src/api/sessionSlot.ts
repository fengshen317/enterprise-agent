const SESSION_SLOT_BYTES = 16
const SESSION_SLOT_STORAGE_KEY = 'ea-session-slot'
const SESSION_SLOT_PATTERN = /^[0-9a-f]{32}$/
let currentSessionSlot = ''

function newSlot(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(SESSION_SLOT_BYTES))
  return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
}

export function getSessionSlot(): string {
  if (!currentSessionSlot) {
    const saved = sessionStorage.getItem(SESSION_SLOT_STORAGE_KEY)
    currentSessionSlot = saved && SESSION_SLOT_PATTERN.test(saved) ? saved : newSlot()
    sessionStorage.setItem(SESSION_SLOT_STORAGE_KEY, currentSessionSlot)
  }
  return currentSessionSlot
}

function replaceSlot(): void {
  currentSessionSlot = newSlot()
  sessionStorage.setItem(SESSION_SLOT_STORAGE_KEY, currentSessionSlot)
}

function claimWithLock(): Promise<boolean> {
  return new Promise<boolean>((resolve, reject) => {
    // 复制标签页时浏览器会复制 sessionStorage，必须先认领该槽位再恢复身份。
    void navigator.locks.request('ea-session:' + getSessionSlot(), { ifAvailable: true }, lock => {
      resolve(!!lock)
      if (lock) return new Promise<void>(release => window.addEventListener('pagehide', () => release(), { once: true }))
    }).catch(reject)
  })
}

async function claimWithChannel(): Promise<void> {
  const channel = new BroadcastChannel('ea-tab-presence')
  const probe = newSlot()
  const initial = getSessionSlot()
  let ready = false
  channel.onmessage = ({ data }) => {
    if (data?.slot !== getSessionSlot() || data.probe === probe) return
    if (data.type === 'probe' && (ready || probe < data.probe)) {
      channel.postMessage({ type: 'occupied', slot: getSessionSlot(), probe: data.probe, owner: probe })
    }
  }
  const onReply = ({ data }: MessageEvent) => {
    if (data?.type === 'occupied' && data.probe === probe && data.slot === getSessionSlot()) replaceSlot()
  }
  channel.addEventListener('message', onReply)
  channel.postMessage({ type: 'probe', slot: initial, probe })
  await new Promise(resolve => setTimeout(resolve, 100))
  channel.removeEventListener('message', onReply)
  ready = true
  window.addEventListener('pagehide', () => channel.close(), { once: true })
}

export async function initializeTabSession(): Promise<void> {
  if (navigator.locks) {
    try {
      while (!await claimWithLock()) replaceSlot()
    } catch {
      if (typeof BroadcastChannel !== 'undefined') await claimWithChannel()
    }
  } else if (typeof BroadcastChannel !== 'undefined') await claimWithChannel()
  window.addEventListener('pageshow', event => { if (event.persisted) location.reload() })
}
