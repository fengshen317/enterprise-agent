import { afterEach, expect, it, vi } from 'vitest'
import { getSession, parseSession } from './auth'
import { chatAttachmentUrl } from './chatAttachments'
import { documentFileUrl } from './knowledge'
import { materialFileUrl } from './materials'
import { requestForm, requestJson, setSecurityContext } from './client'

afterEach(() => { vi.unstubAllGlobals(); setSecurityContext('', '') })
it('写操作携带 Cookie、CSRF 和空间范围，退出 204 不解析 JSON', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response(null, { status: 204 }))
  vi.stubGlobal('fetch', fetcher)
  setSecurityContext('csrf-value', 'workspace-id')
  expect(await requestJson('/api/auth/logout', { method: 'POST' })).toBeNull()
  expect(fetcher.mock.calls[0]?.[1]).toMatchObject({ credentials: 'include', headers: { 'X-CSRF-Token': 'csrf-value', 'X-Workspace-ID': 'workspace-id' } })
})
it('API、上传和原生文件链接使用当前标签页的同一个会话选择标识', async () => {
  const fetcher = vi.fn().mockImplementation(() => Promise.resolve(new Response(null, { status: 204 })))
  vi.stubGlobal('fetch', fetcher)
  setSecurityContext('csrf-value', 'space')
  await requestJson('/api/auth/logout', { method: 'POST' })
  await requestForm('/api/materials', new FormData())
  const slot = sessionStorage.getItem('ea-session-slot')
  expect(slot).toMatch(/^[0-9a-f]{32}$/)
  expect(localStorage.getItem('ea-session-slot')).toBeNull()
  for (const [, request] of fetcher.mock.calls) {
    expect(request.headers).toMatchObject({ 'X-Session-Slot': slot, 'X-Workspace-ID': 'space' })
  }
  for (const url of [chatAttachmentUrl('conversation', 'file', true), documentFileUrl('file'), materialFileUrl('file')]) {
    const query = new URL(url, location.origin).searchParams
    expect(query.get('session_slot')).toBe(slot)
    expect(query.get('workspace_id')).toBe('space')
    expect(url).not.toContain('csrf-value')
  }
})
it('登录恢复拒绝格式不正确的响应', async () => {
  expect(() => parseSession({ user: { id: 'u1' } })).toThrow('格式不正确')
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{}', { status: 200 })))
  await expect(getSession()).rejects.toThrow('格式不正确')
})
