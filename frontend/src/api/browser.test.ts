import { afterEach, expect, it, vi } from 'vitest'
import {
  executeBrowserSkill, executeBrowserTask, getBrowserTask, getCloudBrowserFrame, listBrowserDevices, retryLocalBrowserTask,
  setBrowserTaskMode,
} from './browser'
import { setSecurityContext } from './client'
import { getSessionSlot } from './sessionSlot'

afterEach(() => {
  setSecurityContext('', '')
  vi.unstubAllGlobals()
})

it('浏览器任务请求编码编号，并校验执行状态与设备数据', async () => {
  const waiting = {
    id: 'task/id', url: 'https://example.test/form', operation: 'fill_preview', mode: 'cloud', status: 'waiting_cloud',
    cloud_session_id: null, local_enabled: true, cloud_enabled: true, message: '请先登录',
  }
  const completed = {
    ...waiting, status: 'completed', result: { url: waiting.url, title: '表单', fields: [{ label: '备注', value: '稍后确认' }] },
  }
  const devices = [{ id: 'device', name: 'Chrome', expires_at: '2099-01-01T00:00:00Z' }]
  const fetcher = vi.fn()
    .mockResolvedValueOnce(Response.json(waiting))
    .mockResolvedValueOnce(Response.json(waiting))
    .mockResolvedValueOnce(Response.json(completed))
    .mockResolvedValueOnce(Response.json(devices))
    .mockResolvedValueOnce(Response.json(waiting))
    .mockResolvedValueOnce(Response.json({ ...waiting, id: 'other' }))
  vi.stubGlobal('fetch', fetcher)
  const taskPath = '/api/browser/tasks/task%2Fid'
  expect(await getBrowserTask(waiting.id)).toEqual({ ...waiting, result: null })
  await setBrowserTaskMode(waiting.id, 'cloud')
  expect(await executeBrowserTask(waiting.id)).toEqual(completed)
  expect(await listBrowserDevices()).toEqual(devices)
  expect(await retryLocalBrowserTask(waiting.id)).toEqual({ ...waiting, result: null })
  expect(fetcher.mock.calls.map(call => call[0])).toEqual([
    taskPath, taskPath + '/mode', taskPath + '/execute', '/api/browser/devices', taskPath + '/retry-local',
  ])
  expect(fetcher.mock.calls[1]?.[1]).toMatchObject({ method: 'POST', body: '{"mode":"cloud"}' })
  expect(fetcher.mock.calls[2]?.[1]).toMatchObject({ method: 'POST', body: '{}' })
  expect(fetcher.mock.calls[4]?.[1]).toMatchObject({ method: 'POST', body: '{}' })
  await expect(getBrowserTask(waiting.id)).rejects.toMatchObject({ status: 502 })
})

it('借用选项只提交任务内的选择标识，解析归还回执并拒绝未知状态', async () => {
  const task = {
    id: 'a', url: 'https://example.test', operation: 'overview', mode: 'local', status: 'waiting_device',
    cloud_session_id: null, local_enabled: true, cloud_enabled: true, browserskill: true,
  }
  const fetcher = vi.fn()
    .mockResolvedValueOnce(Response.json({ ...task, tab_choices: { key: '窗口 1' } }))
    .mockResolvedValueOnce(Response.json({ ...task, status: 'completed', tab_status: 'returned' }))
    .mockResolvedValueOnce(Response.json({ ...task, tab_status: 'invalid' }))
  vi.stubGlobal('fetch', fetcher)
  expect((await getBrowserTask('a')).tab_choices).toEqual({ key: '窗口 1' })
  expect((await executeBrowserSkill('a', true, 'key')).tab_status).toBe('returned')
  expect(fetcher.mock.calls[1]?.[0]).toBe('/api/browser/bsk/tasks/a?confirmed=true&tab_choice=key')
  await expect(getBrowserTask('a')).rejects.toMatchObject({ status: 502 })
})

it('云端画面使用当前登录和工作空间范围，直接读取 JPEG 并禁止缓存', async () => {
  const fetch = vi.fn()
    .mockResolvedValueOnce(new Response(new Uint8Array([255, 216, 255, 217]), {
      headers: { 'Content-Type': 'image/jpeg', 'X-Sequence-Browser-Login': 'waiting' },
    }))
    .mockResolvedValueOnce(new Response('<html>登录</html>', { headers: { 'Content-Type': 'text/html' } }))
  vi.stubGlobal('fetch', fetch)
  setSecurityContext('csrf-test', 'workspace-test')
  const controller = new AbortController()
  const frame = await getCloudBrowserFrame('cloud/id', controller.signal)
  expect(frame.blob.type).toBe('image/jpeg')
  expect(frame.blob.size).toBe(4)
  expect(frame.loginState).toBe('waiting')
  expect(fetch).toHaveBeenCalledWith(expect.stringMatching(/\/api\/browser\/cloud\/cloud%2Fid\/frame$/), expect.objectContaining({
    credentials: 'include',
    cache: 'no-store',
    headers: {
      Accept: 'image/jpeg', 'X-Session-Slot': getSessionSlot(), 'X-CSRF-Token': 'csrf-test', 'X-Workspace-ID': 'workspace-test',
    },
  }))
  await expect(getCloudBrowserFrame('cloud/id', controller.signal)).rejects.toMatchObject({ status: 502 })
})
