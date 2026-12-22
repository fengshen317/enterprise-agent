import { createApp } from 'vue'
import { initializeTabSession } from './api/sessionSlot'
import { createPinia } from 'pinia'
import { useAuthStore } from './stores/auth'
import LoginView from './views/LoginView.vue'
import ChangePasswordView from './views/ChangePasswordView.vue'
import PersonalModelsView from './views/PersonalModelsView.vue'
import PersonalConnectionsView from './views/PersonalConnectionsView.vue'
import { createRouter, createWebHistory } from 'vue-router'
import App from './App.vue'
import SystemStatusView from './views/SystemStatusView.vue'
import ChatView from './views/ChatView.vue'
import ConversationLibraryView from './views/ConversationLibraryView.vue'
import AdminView from './views/AdminView.vue'
import AdminDashboardView from './views/AdminDashboardView.vue'
import RagflowAdminView from './views/knowledge/RagflowAdminView.vue'
import SystemLogsView from './views/SystemLogsView.vue'
import AgentEditorView from './views/agents/AgentEditorView.vue'
import CapabilityCenterView from './views/capabilities/CapabilityCenterView.vue'
import SkillEditorView from './views/capabilities/SkillEditorView.vue'
import KnowledgeDetailView from './views/knowledge/KnowledgeDetailView.vue'
import KnowledgeDocumentView from './views/knowledge/KnowledgeDocumentView.vue'
import MaterialsView from './views/MaterialsView.vue'
import SchedulesView from './views/SchedulesView.vue'
import { legacyConnectorsRoute, legacyPluginsRoute } from './views/capabilities/capabilityRoutes'
import ChannelDirectoryView from './views/channels/ChannelDirectoryView.vue'
import EnterpriseChannelView from './views/channels/EnterpriseChannelView.vue'
import WeChatChannelView from './views/channels/WeChatChannelView.vue'
import './styles/main.scss'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/chat' },
    { path: '/login', name: 'login', component: LoginView },
    { path: '/account/password', name: 'change-password', component: ChangePasswordView, meta: { title: '修改密码' } },
    { path: '/account/models', component: PersonalModelsView, meta: { title: '模型配置' } },
    { path: '/account/connections', component: PersonalConnectionsView, meta: { title: '我的账号' } },
    { path: '/chat/:conversationId?', name: 'chat', component: ChatView, meta: { title: '问答' } },
    { path: '/conversations', component: ConversationLibraryView, meta: { title: '全部对话' } },
    { path: '/conversation-projects/:projectId', component: ConversationLibraryView, meta: { title: '项目对话' } },
    { path: '/agents', redirect: to => ({ path: '/capabilities', query: { ...to.query, tab: 'agents' } }) },
    { path: '/agents/new', component: AgentEditorView, meta: { title: '智能体' } },
    { path: '/agents/:agentId', component: AgentEditorView, meta: { title: '智能体' } },
    { path: '/capabilities', component: CapabilityCenterView, meta: { title: '插件' } },
    legacyPluginsRoute,
    { path: '/capabilities/skills/new', component: SkillEditorView, meta: { title: '插件' } },
    { path: '/capabilities/skills/:skillId', component: SkillEditorView, meta: { title: '插件' } },
    legacyConnectorsRoute,
    { path: '/system', component: SystemStatusView, meta: { title: '系统概览' } },
    { path: '/knowledge', redirect: { name: 'document-control' } },
    { path: '/knowledge/documents/:documentId', name: 'knowledge-document', component: KnowledgeDocumentView, meta: { title: '文档原文' } },
    { path: '/knowledge/:kbId', component: KnowledgeDetailView, meta: { title: '知识库详情' } },
    {
      path: '/document-control', name: 'document-control',
      component: () => import('./views/documentControl/DocumentControlView.vue'), meta: { title: '知识库' },
    },
    {
      path: '/document-control/inbox', name: 'document-control-inbox',
      component: () => import('./views/documentControl/DocumentControlView.vue'), meta: { title: '我的待办' },
    },
    {
      path: '/document-control/libraries/:kbId', name: 'controlled-library',
      component: () => import('./views/documentControl/DocumentControlView.vue'), meta: { title: '受控文件库' },
    },
    { path: '/materials/:materialId?', component: MaterialsView, meta: { title: '我的材料' } },
    { path: '/schedules', component: SchedulesView, meta: { title: '定时任务' } },
    { path: '/channels', component: ChannelDirectoryView, meta: { title: '通讯通道' } },
    { path: '/channels/wechat', component: WeChatChannelView, meta: { title: '微信' } },
    { path: '/channels/feishu', component: EnterpriseChannelView, props: { channel: 'feishu' }, meta: { title: '飞书' } },
    { path: '/channels/dingtalk', component: EnterpriseChannelView, props: { channel: 'dingtalk' }, meta: { title: '钉钉' } },
    { path: '/channels/qq', component: EnterpriseChannelView, props: { channel: 'qq' }, meta: { title: 'QQ' } },
    { path: '/tasks/:taskId?', redirect: '/chat' },
    { path: '/admin', component: AdminDashboardView, meta: { management: true, title: '管理后台' } },
    { path: '/admin/members', component: AdminView, meta: { management: true, title: '成员与权限' } },
    { path: '/admin/plugins', component: CapabilityCenterView, meta: { admin: true, title: '插件管理' } },
    { path: '/admin/api-settings', redirect: to => to.hash === '#member-initial-password'
      ? '/admin/members#member-initial-password' : '/account/models' },
    { path: '/admin/knowledge-model', redirect: { path: '/account/models', query: { section: 'embedding' } } },
    { path: '/admin/ragflow', component: RagflowAdminView, meta: { systemAdmin: true, title: 'RAGFlow 后台' } },
    { path: '/admin/system-logs', component: SystemLogsView, meta: { admin: true, title: '系统日志' } },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})

const pinia = createPinia()
const auth = useAuthStore(pinia)
router.beforeEach(async to => {
  if (!auth.initialized) {
    try { await auth.restore() } catch { auth.clear() }
  }
  const linkedConversation = to.name === 'chat' && !!to.params.conversationId
  if (to.name !== 'login' && !auth.authenticated) {
    return linkedConversation ? { name: 'login', query: { return_to: to.fullPath } } : '/login'
  }
  if (auth.session?.must_change_password && to.name !== 'change-password') return { name: 'change-password' }
  if (to.name === 'login' && auth.authenticated) return '/chat'
  if (to.meta.systemAdmin && auth.session?.system_admin !== true) return '/chat'
  if (to.meta.admin || to.meta.management) {
    try { await auth.restore() } catch { return '/chat' }
    const workspaceAdmin = auth.activeWorkspace?.role === 'admin' && auth.activeWorkspace.status === 'active'
    if (!workspaceAdmin && !(to.meta.management && auth.session?.system_admin)) return '/chat'
  }
  const workspaceId = to.query.workspace_id
  if (linkedConversation && typeof workspaceId === 'string' && workspaceId !== auth.selectedWorkspaceId
    && auth.session?.workspaces.some(workspace => workspace.id === workspaceId)) {
    auth.selectWorkspace(workspaceId)
  }
})
function expire(): void { auth.clear(); void router.replace('/login') }
window.addEventListener('auth-expired', expire)
void initializeTabSession().then(() => createApp(App).use(pinia).use(router).mount('#app'))
