import { ApiError, requestJson } from './client'

export const libraryRoleLabels = {
  reader: '阅读者',
  contributor: '资料员',
  reviewer: '审批人',
  publisher: '文控员',
  manager: '库管理员',
  history: '历史阅读者',
} as const

export type LibraryRole = keyof typeof libraryRoleLabels
export type LibraryCapability = 'read' | 'contribute' | 'review' | 'publish' | 'manage' | 'history'
export interface LibraryGrant {
  subject_type: 'user' | 'group'
  subject_id: string
  roles: LibraryRole[]
}
export interface LibraryPolicy {
  visibility: 'workspace' | 'restricted'
  revision: number
  grants: LibraryGrant[]
}
export interface PermissionUser { user_id: string; display_name: string; workspace_role?: 'admin' | 'member' }
export interface PermissionGroupInput { name: string; kind: 'department' | 'project'; member_ids: string[] }
export interface PermissionGroup extends PermissionGroupInput { id: string }
export interface PermissionSubjects { users: PermissionUser[]; groups: PermissionGroup[] }
export type LibraryPermissions = LibraryPolicy & PermissionSubjects & {
  owner_user_id?: string
  online_editing_enabled: boolean
}

function object(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

function invalid(): never {
  throw new ApiError('权限接口返回格式不正确', 502)
}

function isGroup(value: unknown): value is PermissionGroup {
  return object(value) && typeof value.id === 'string' && typeof value.name === 'string'
    && (value.kind === 'department' || value.kind === 'project') && Array.isArray(value.member_ids)
    && value.member_ids.every(id => typeof id === 'string')
}

function isSubjects(value: unknown): value is PermissionSubjects {
  return object(value) && Array.isArray(value.users)
    && value.users.every(user => object(user) && typeof user.user_id === 'string' && typeof user.display_name === 'string')
    && Array.isArray(value.groups) && value.groups.every(isGroup)
}

function isGrant(value: unknown): value is LibraryGrant {
  return object(value) && (value.subject_type === 'user' || value.subject_type === 'group')
    && typeof value.subject_id === 'string' && Array.isArray(value.roles)
    && value.roles.every(role => typeof role === 'string' && Object.hasOwn(libraryRoleLabels, role))
}

function permissionsPath(id: string): string {
  return `/api/knowledge-bases/${encodeURIComponent(id)}/permissions`
}

function parsePermissions(value: unknown): LibraryPermissions {
  if (!object(value) || (value.visibility !== 'workspace' && value.visibility !== 'restricted')
    || typeof value.revision !== 'number' || !Array.isArray(value.grants) || !value.grants.every(isGrant)
    || typeof value.online_editing_enabled !== 'boolean'
    || !isSubjects(value)) return invalid()
  return {
    visibility: value.visibility,
    revision: value.revision,
    grants: value.grants,
    users: value.users,
    groups: value.groups,
    owner_user_id: typeof value.owner_user_id === 'string' ? value.owner_user_id : undefined,
    online_editing_enabled: value.online_editing_enabled,
  }
}

export async function loadPermissionSubjects(): Promise<PermissionSubjects> {
  const value = await requestJson('/api/knowledge-permission-subjects')
  return isSubjects(value) ? value : invalid()
}

export async function getLibraryPermissions(id: string): Promise<LibraryPermissions> {
  return parsePermissions(await requestJson(permissionsPath(id)))
}

export async function updateLibraryPermissions(id: string, policy: LibraryPolicy): Promise<LibraryPermissions> {
  return parsePermissions(await requestJson(permissionsPath(id), { method: 'PATCH', body: JSON.stringify(policy) }))
}

export async function setLibraryOnlineEditing(id: string, enabled: boolean): Promise<void> {
  await requestJson(`/api/knowledge-bases/${encodeURIComponent(id)}/online-editing`, {
    method: 'PUT', body: JSON.stringify({ enabled }),
  })
}

export async function savePermissionGroup(input: PermissionGroupInput, id?: string): Promise<PermissionGroup> {
  const path = '/api/knowledge-permission-groups' + (id ? `/${encodeURIComponent(id)}` : '')
  const value = await requestJson(path, { method: id ? 'PATCH' : 'POST', body: JSON.stringify(input) })
  return isGroup(value) ? value : invalid()
}
