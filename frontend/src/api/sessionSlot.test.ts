import { afterEach, expect, it, vi } from 'vitest'

afterEach(() => {
  vi.unstubAllGlobals()
  sessionStorage.clear()
  window.dispatchEvent(new Event('pagehide'))
})

it('复制的标签页重新认领独立槽位，刷新后可复用已释放的槽位', async () => {
  const occupied = '1'.repeat(32)
  sessionStorage.setItem('ea-session-slot', occupied)
  const requests: string[] = []
  const request = vi.fn(async (name: string, _: object, callback: (lock: object | null) => unknown) => {
    requests.push(name)
    await callback(name === 'ea-session:' + occupied ? null : {})
  })
  vi.stubGlobal('navigator', { locks: { request } })
  vi.resetModules()
  const tab = await import('./sessionSlot')
  await tab.initializeTabSession()
  const newSlot = tab.getSessionSlot()
  expect(newSlot).toMatch(/^[a-f0-9]{32}$/)
  expect(newSlot).not.toBe(occupied)
  expect(requests).toEqual(['ea-session:' + occupied, 'ea-session:' + newSlot])
  window.dispatchEvent(new Event('pagehide'))
  vi.resetModules()
  const refreshed = await import('./sessionSlot')
  await refreshed.initializeTabSession()
  expect(refreshed.getSessionSlot()).toBe(newSlot)
})
