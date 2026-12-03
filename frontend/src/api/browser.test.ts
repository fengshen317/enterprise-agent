import { afterEach, expect, it, vi } from 'vitest'
import { getCloudBrowserFrame } from './browser'
import { setSecurityContext } from './client'
import { getSessionSlot } from './sessionSlot'

afterEach(() => {
  setSecurityContext('', '')
  vi.unstubAllGlobals()
})

it('云端画面使用当前登录和工作空间范围，直接读取 JPEG 并禁止缓存', async () => {
  const fetch = vi.fn()
    .mockResolvedValueOnce(new Response(new Uint8Array([255, 216, 255, 217]), { headers: { 'Content-Type': 'image/jpeg' } }))
    .mockResolvedValueOnce(new Response('<html>登录</html>', { headers: { 'Content-Type': 'text/html' } }))
  vi.stubGlobal('fetch', fetch)
  setSecurityContext('csrf-test', 'workspace-test')
  const controller = new AbortController()
  const frame = await getCloudBrowserFrame('cloud/id', controller.signal)
  expect(frame.type).toBe('image/jpeg')
  expect(frame.size).toBe(4)
  expect(fetch).toHaveBeenCalledWith(expect.stringMatching(/\/api\/browser\/cloud\/cloud%2Fid\/frame$/), expect.objectContaining({
    credentials: 'include',
    cache: 'no-store',
    headers: {
      Accept: 'image/jpeg', 'X-Session-Slot': getSessionSlot(), 'X-CSRF-Token': 'csrf-test', 'X-Workspace-ID': 'workspace-test',
    },
  }))
  await expect(getCloudBrowserFrame('cloud/id', controller.signal)).rejects.toMatchObject({ status: 502 })
})
