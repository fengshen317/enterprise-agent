import { requestJson } from './client'

export interface ConversationProject { id: string; name: string; description: string }
export interface LibraryConversation {
  id: string
  title: string
  status: string
  updated_at: string
  project_id: string | null
  pinned: boolean
}
export interface LibraryPage { items: LibraryConversation[]; total: number }
export interface LibraryFilters {
  query?: string
  project_id?: string
  unfiled?: boolean
  pinned?: boolean
  status?: string
  offset?: number
  limit?: number
}
export function listProjects(): Promise<ConversationProject[]> {
  return requestJson('/api/conversation-library/projects') as Promise<ConversationProject[]>
}
export function saveProject(input: { name: string; description: string }, id?: string): Promise<ConversationProject> {
  return requestJson('/api/conversation-library/projects' + (id ? '/' + encodeURIComponent(id) : ''), {
    method: id ? 'PATCH' : 'POST', body: JSON.stringify(input),
  }) as Promise<ConversationProject>
}
export function searchConversations(filters: LibraryFilters = {}): Promise<LibraryPage> {
  const query = new URLSearchParams()
  Object.entries(filters).forEach(([key, value]) => { if (value !== undefined && value !== '') query.set(key, String(value)) })
  return requestJson('/api/conversation-library/conversations?' + query.toString()) as Promise<LibraryPage>
}
export async function updateConversation(
  id: string, changes: Partial<Pick<LibraryConversation, 'title' | 'status' | 'project_id' | 'pinned'>>,
): Promise<LibraryConversation> {
  const result = await requestJson('/api/conversation-library/conversations/' + encodeURIComponent(id), {
    method: 'PATCH', body: JSON.stringify(changes),
  }) as LibraryConversation
  window.dispatchEvent(new Event('conversation-library-changed'))
  return result
}
