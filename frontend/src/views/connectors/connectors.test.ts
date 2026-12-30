import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { toDataURL } from 'qrcode'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import * as api from '../../api/connectors'
import {
  browserSkillEnabled, createBrowserPairing, getBrowserCapabilities, listBrowserDevices, pairBrowserSkill,
} from '../../api/browser'
import { useAuthStore } from '../../stores/auth'
import { useConnectorsStore } from '../../stores/connectors'
import ConnectorNotice from '../../components/ConnectorNotice.vue'
import ConnectorConfigDialog from './ConnectorConfigDialog.vue'
import ConnectorsView from './ConnectorsView.vue'

vi.mock('qrcode', () => ({ toDataURL: vi.fn() }))
vi.mock('../../api/browser', () => ({
  createBrowserPairing: vi.fn(), getBrowserCapabilities: vi.fn(), listBrowserDevices: vi.fn(),
  browserSkillEnabled: vi.fn(), pairBrowserSkill: vi.fn(), revokeBrowserSkill: vi.fn(),
}))
vi.mock('../../api/connectors', async original => ({
  ...await original<typeof api>(), listConnectors: vi.fn(), getConnector: vi.fn(),
  authenticateConnector: vi.fn(), getConnectorAuthStatus: vi.fn(), testConnector: vi.fn(),
  listBuiltinConnectors: vi.fn(), getYangJiBaoHoldings: vi.fn(),
  installConnector: vi.fn(), setConnectorEnabled: vi.fn(), savePersonalAccount: vi.fn(),
  updateConnectorConfig: vi.fn(),
  listRssSources: vi.fn(),
  removePersonalAccount: vi.fn(),
}))

const health: api.ConnectorHealth = {
  auth_status: 'required', auth_action: 'authorize', last_error_code: 'auth_required',
  last_checked_at: '2026-11-18T00:00:00Z', last_success_at: null,
}
const connector: api.ConnectorView = {
  key: 'test', name: '测试连接器', kind: 'cli', description: '', icon: '', enabled: true,
  status: 'degraded', tool_count: 0, last_error: '需要登录', ...health,
}
const detail: api.ConnectorDetail = { ...connector, config_fields: [], config_values: {}, tools: [] }
const pending: api.AuthResult = {
  auth_url: 'https://example.com/authorize', output: '等待授权', already_logged_in: false,
  state: 'awaiting_user', expires_at: '2099-01-01T00:00:00Z',
}
function signIn(role: 'admin' | 'member' = 'admin'): void {
  const auth = useAuthStore()
  auth.session = {
    user: { id: 'u1', username: 'test', display_name: '测试' }, csrf_token: '', expires_at: '',
    workspaces: [
      { id: 'w1', name: '空间一', slug: 'one', status: 'active', role },
      { id: 'w2', name: '空间二', slug: 'two', status: 'active', role },
    ],
  }
  auth.selectedWorkspaceId = 'w1'
}
beforeEach(() => {
  setActivePinia(createPinia())
  vi.resetAllMocks()
  vi.useFakeTimers()
  signIn()
  vi.mocked(getBrowserCapabilities).mockResolvedValue({ local_enabled: false, cloud_enabled: false })
  vi.mocked(api.listConnectors).mockResolvedValue([connector])
  vi.mocked(api.listBuiltinConnectors).mockResolvedValue([])
  vi.mocked(api.getConnector).mockResolvedValue(detail)
  vi.mocked(api.listRssSources).mockResolvedValue([
    { name: 'OpenAI 官方动态', category: '官方动态', url: 'https://openai.com/news/rss.xml' },
  ])
  vi.mocked(api.authenticateConnector).mockResolvedValue(pending)
  vi.mocked(api.getConnectorAuthStatus).mockResolvedValue(pending)
  vi.mocked(api.testConnector).mockResolvedValue({ ...health, status: 'connected', tool_count: 1, message: '健康' })
})
afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
})

it('全局持续展示已启用连接器提醒，管理员入口携带连接器参数', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: { template: '<div />' } }, { path: '/admin/plugins', component: { template: '<div />' } }] })
  const wrapper = mount(ConnectorNotice, { global: { plugins: [router] } })
  await flushPromises()
  expect(wrapper.text()).toContain('测试连接器需要授权')
  expect(wrapper.get('a').attributes('href')).toBe('/admin/plugins?connector=test')
  useConnectorsStore().connectors = [{ ...connector, enabled: false }, { ...connector, key: 'config', auth_action: 'configure', auth_status: 'unknown' }]
  await flushPromises()
  expect(wrapper.text()).toContain('需要配置')
  expect(wrapper.findAll('a')).toHaveLength(1)
  wrapper.unmount()
})

it('成员只看到联系管理员，抽屉不提供写操作', async () => {
  signIn('member')
  const notice = mount(ConnectorNotice, { global: { stubs: { RouterLink: true } } })
  const drawer = mount(ConnectorConfigDialog, { props: { connectorKey: 'test' } })
  await flushPromises()
  expect(notice.text()).toContain('请联系管理员处理')
  expect(notice.find('a').exists()).toBe(false)
  expect(drawer.find('footer').exists()).toBe(false)
  expect(api.authenticateConnector).not.toHaveBeenCalled()
  notice.unmount()
  drawer.unmount()
})

it('已保存的密钥显示配置状态，输入框保持空白', async () => {
  vi.mocked(api.getConnector).mockResolvedValue({
    ...detail,
    config_fields: [{
      key: 'api_key', field_type: 'secret', label: 'API Key', is_secret: true,
      required: true, default: '', placeholder: '',
    }],
    config_values: { api_key: 'tvly-***' },
  })
  const wrapper = mount(ConnectorConfigDialog, { props: { connectorKey: 'tavily_search' } })
  await flushPromises()
  const input = wrapper.get<HTMLInputElement>('input[type="password"]')
  expect(input.element.value).toBe('')
  expect(input.attributes('placeholder')).toBe('已配置，留空保留原密钥')
  wrapper.unmount()
})

it('管理员勾选预置信源并保留自定义订阅', async () => {
  const rss: api.ConnectorDetail = {
    ...detail, key: 'rss', kind: 'api', name: 'RSS 订阅',
    config_fields: [{
      key: 'feeds', field_type: 'json', label: '订阅地址', is_secret: false,
      required: true, default: '[]', placeholder: '',
    }], config_values: { feeds: '["https://example.com/rss"]' },
  }
  vi.mocked(api.getConnector).mockResolvedValue(rss)
  vi.mocked(api.updateConnectorConfig).mockResolvedValue(rss)
  const wrapper = mount(ConnectorConfigDialog, { props: { connectorKey: 'rss' } })
  await flushPromises()
  expect(wrapper.get('textarea').element.value).toBe('https://example.com/rss')
  await wrapper.get('input[type="checkbox"][value="https://openai.com/news/rss.xml"]').setValue(true)
  const save = wrapper.findAll('button').find(button => button.text() === '保存配置')
  expect(save).toBeDefined()
  await save!.trigger('click')
  await flushPromises()
  expect(api.updateConnectorConfig).toHaveBeenCalledWith('rss', {
    feeds: '["https://openai.com/news/rss.xml","https://example.com/rss"]',
  }, {})
  wrapper.unmount()
})

it('连接器页通过提醒参数打开对应抽屉并显示健康时间', async () => {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/connectors', component: ConnectorsView }, { path: '/capabilities', component: { template: '<div />' } },
      { path: '/admin/plugins', component: { template: '<div />' } }],
  })
  await router.push('/connectors?connector=test')
  const wrapper = mount(ConnectorsView, { global: { plugins: [router] } })
  await flushPromises()
  expect(wrapper.find('.connector-dialog').exists()).toBe(true)
  expect(api.getConnector).toHaveBeenCalledWith('test')
  expect(wrapper.get('.connectors__card .connectors__action').attributes('aria-label')).toBe('查看测试连接器')
  expect(wrapper.get('.connector-dialog').text()).toContain('最近成功 尚无记录')
  expect(api.authenticateConnector).not.toHaveBeenCalled()
  await wrapper.get('.connector-dialog__close').trigger('click')
  await flushPromises()
  expect(wrapper.find('.connector-dialog').exists()).toBe(false)
  expect(router.currentRoute.value.query.connector).toBeUndefined()
  wrapper.unmount()
})

it('内置浏览器显示安装与配对步骤，并只展示当前工作空间的设备', async () => {
  signIn('member')
  let extensionGranted = false
  vi.spyOn(window, 'postMessage').mockImplementation((message: { requestId: string }) => {
    window.dispatchEvent(new MessageEvent('message', {
      origin: window.location.origin,
      source: window,
      data: {
        channel: 'sequence-browser-bridge-response',
        requestId: message.requestId,
        autoEnabled: extensionGranted,
        status: extensionGranted ? 'ready' : 'unavailable',
      },
    }))
  })
  vi.mocked(getBrowserCapabilities).mockResolvedValue({ local_enabled: true, cloud_enabled: true })
  vi.mocked(listBrowserDevices).mockResolvedValueOnce([]).mockResolvedValueOnce([
    { id: 'device', name: 'Chrome 测试设备', expires_at: '2099-01-01T00:00:00Z' },
  ]).mockResolvedValue([])
  vi.mocked(createBrowserPairing).mockResolvedValue({ code: 'SINGLE-USE', expires_at: '2099-01-01T00:00:00Z' })
  vi.mocked(browserSkillEnabled).mockResolvedValue(true)
  vi.mocked(pairBrowserSkill).mockResolvedValue({ code: 'wss://test/extension#one', expires_at: '2099-01-01T00:00:00Z' })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/capabilities', component: ConnectorsView }],
  })
  await router.push('/capabilities?tab=connectors&connector=browser')
  const wrapper = mount(ConnectorsView, { global: { plugins: [router] } })
  await flushPromises()
  expect(wrapper.get('[data-connector="browser"]').text()).toContain('本机 · 未配对')
  const dialog = wrapper.get('dialog')
  expect(dialog.get('a[download]').attributes('href')).toBe('/downloads/sequence-browser-extension.zip')
  expect(dialog.text()).toContain(window.location.origin)
  expect(dialog.text()).toContain('edge://extensions')
  expect(dialog.text()).toContain('在扩展中点击「允许访问所有网站」（一次）')
  expect(dialog.text()).toContain('当前浏览器 · 自动执行未启用')
  await dialog.findAll('button').find(button => button.text() === '生成配对链接')!.trigger('click')
  await flushPromises()
  expect(dialog.get<HTMLInputElement>('[aria-label="BrowserSkill 配对链接"]').element.value).toBe('wss://test/extension#one')
  extensionGranted = true
  await dialog.findAll('button').find(button => button.text() === '检查扩展')!.trigger('click')
  await flushPromises()
  expect(dialog.text()).toContain('当前浏览器 · 已开启自动执行')
  await dialog.findAll('button').find(button => button.text() === '生成配对码')!.trigger('click')
  await flushPromises()
  expect(dialog.text()).toContain('SINGLE-USE')
  await dialog.findAll('button').find(button => button.text() === '刷新设备')!.trigger('click')
  await flushPromises()
  expect(dialog.text()).toContain('Chrome 测试设备')
  expect(wrapper.get('[data-connector="browser"]').text()).toContain('本机 · 已配对')
  useAuthStore().selectedWorkspaceId = 'w2'
  await flushPromises()
  expect(wrapper.get('dialog').text()).not.toContain('SINGLE-USE')
  expect(wrapper.get('dialog').find('[aria-label="BrowserSkill 配对链接"]').exists()).toBe(false)
  expect(wrapper.get('dialog').text()).not.toContain('Chrome 测试设备')
  wrapper.unmount()
})

it('已开放的 QQ 邮箱允许成员绑定、去问答和从详情解绑', async () => {
  signIn('member')
  const candidate: api.BuiltinConnector = {
    key: 'qq_mail', kind: 'api', name: 'QQ 邮箱', description: '阅读收件箱', icon: '✉',
    installed: true, config_fields: [],
  }
  const mail: api.ConnectorView = { ...connector, ...candidate, status: 'connected', auth_action: null, auth_status: 'unknown' }
  const account: api.PersonalAccount = {
    bound: false, guide_url: 'https://example.com/imap',
    fields: [{ key: 'email', label: 'QQ 邮箱地址', secret: false }, { key: 'auth_code', label: 'IMAP 授权码', secret: true }],
  }
  vi.mocked(api.listBuiltinConnectors).mockResolvedValue([candidate])
  vi.mocked(api.listConnectors).mockResolvedValue([connector, mail, { ...mail, key: 'disabled', enabled: false }])
  vi.mocked(api.getConnector).mockResolvedValue({ ...detail, ...mail, personal_account: account })
  vi.mocked(api.savePersonalAccount).mockResolvedValue({ ...account, bound: true })
  vi.mocked(api.removePersonalAccount).mockResolvedValue(account)
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/plugins', component: ConnectorsView },
      { path: '/chat', component: { template: '<div />' } },
      { path: '/capabilities', component: { template: '<div />' } },
    ],
  })
  await router.push('/plugins')
  const wrapper = mount(ConnectorsView, { global: { plugins: [router] } })
  await flushPromises()
  expect(api.listBuiltinConnectors).not.toHaveBeenCalled()
  expect(wrapper.find('[data-connector="disabled"]').exists()).toBe(false)
  expect(wrapper.findAll('.connectors__card')).toHaveLength(3)
  await wrapper.get('input[type="search"]').setValue('邮箱')
  expect(wrapper.findAll('.connectors__card')).toHaveLength(1)
  await wrapper.get('[aria-label="添加QQ 邮箱"]').trigger('click')
  await flushPromises()
  await wrapper.get('input[type="email"]').setValue('sample@example.com')
  await wrapper.get('input[type="password"]').setValue('sample-code')
  await wrapper.get('.personal-account__form').trigger('submit')
  await flushPromises()
  expect(api.savePersonalAccount).toHaveBeenCalledExactlyOnceWith('qq_mail', { email: 'sample@example.com', auth_code: 'sample-code' })
  expect(api.installConnector).not.toHaveBeenCalled()
  expect(api.setConnectorEnabled).not.toHaveBeenCalled()
  expect(wrapper.get('.connector-dialog__overview a').attributes('href')).toContain('/chat?plugin=qq_mail&prompt=')
  await wrapper.get('.connector-dialog__close').trigger('click')
  expect(wrapper.text()).not.toContain('我的连接器')
  expect(wrapper.find('[data-connector="qq_mail"] .connectors__action').exists()).toBe(false)
  expect(wrapper.get('[data-connector="qq_mail"] .connectors__dot').attributes('aria-label')).toContain('已连接')
  vi.mocked(api.getConnector).mockResolvedValue({ ...detail, ...mail, personal_account: { ...account, bound: true } })
  await wrapper.get('[aria-label="QQ 邮箱已连接，查看详情"]').trigger('click')
  await flushPromises()
  await wrapper.findAll('button').find(item => item.text() === '管理我的账号')!.trigger('click')
  const unbind = wrapper.findAll('.personal-account__actions button').find(button => button.text() === '解除绑定')
  await unbind!.trigger('click')
  expect(api.removePersonalAccount).not.toHaveBeenCalled()
  await wrapper.get('.personal-account__button--danger').trigger('click')
  await flushPromises()
  expect(api.removePersonalAccount).toHaveBeenCalledWith('qq_mail')
  expect(wrapper.get('[data-connector="qq_mail"] .connectors__action').text()).toBe('＋')
  expect(wrapper.find('[data-connector="qq_mail"] .connectors__dot').exists()).toBe(false)
  wrapper.unmount()
})

it('共享连接器须健康检查确认，绿点打开详情，示例跳转只携带草稿', async () => {
  signIn('member')
  const ready = { ...connector, name: '研发检索', status: 'connected' as const, auth_status: 'not_required' as const,
    auth_action: null, last_error_code: null, last_error: null }
  vi.mocked(api.listConnectors).mockResolvedValue([ready, { ...ready, key: 'unknown', last_checked_at: null }])
  vi.mocked(api.getConnector).mockResolvedValue({ ...detail, ...ready })
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/connectors', component: ConnectorsView }, { path: '/capabilities', component: { template: '<div />' } },
    { path: '/chat', component: { template: '<div />' } },
  ] })
  await router.push('/connectors')
  const wrapper = mount(ConnectorsView, { global: { plugins: [router] } })
  await flushPromises()
  expect(wrapper.findAll('.connectors__dot')).toHaveLength(1)
  expect(wrapper.get('[data-connector="unknown"]').find('.connectors__ask').exists()).toBe(false)
  await wrapper.get('.connectors__dot').trigger('click')
  await flushPromises()
  await wrapper.get('.connector-dialog__question a').trigger('click')
  await flushPromises()
  expect(router.currentRoute.value.query).toEqual({ plugin: 'test', prompt: '请介绍研发检索提供的工具及其用法' })
  wrapper.unmount()
})

it('已安装但停用的连接器可以在抽屉启用和停用', async () => {
  const disabled: api.ConnectorDetail = { ...detail, status: 'disabled', enabled: false }
  vi.mocked(api.setConnectorEnabled).mockResolvedValue(disabled)
  const wrapper = mount(ConnectorConfigDialog, { props: { connectorKey: 'test' } })
  await flushPromises()
  vi.mocked(api.getConnector).mockResolvedValue(disabled)
  const toggle = wrapper.get('.connector-dialog__section button')
  expect(toggle.text()).toBe('停用连接器')
  await toggle.trigger('click')
  await flushPromises()
  expect(api.setConnectorEnabled).toHaveBeenCalledExactlyOnceWith('test', false)
  expect(toggle.text()).toBe('启用连接器')
  wrapper.unmount()
})

it('绑定账号可在抽屉同步持仓，单独展示两类涨跌幅和对应时间', async () => {
  vi.mocked(api.getConnector).mockResolvedValue({ ...detail, key: 'yangjibao', can_view_holdings: true })
  vi.mocked(api.getYangJiBaoHoldings).mockResolvedValue({
    synced_at: '2026-11-18T06:00:00Z', fund_count: 1,
    funds: [{
      code: '000001', name: '测试基金', holding_amount: 1234.56, estimated_change_percent: 0,
      latest_nav_change_percent: -1.25, quote_time: '2026-11-18 13:55', nav_date: '2026-11-17',
      share: 600.1234, cost_amount: 1050, estimated_today_profit_amount: -3.5,
    }],
  })
  const wrapper = mount(ConnectorConfigDialog, { props: { connectorKey: 'yangjibao' } })
  await flushPromises()
  expect(api.getYangJiBaoHoldings).not.toHaveBeenCalled()
  await wrapper.get('.yangjibao-holdings button').trigger('click')
  await flushPromises()
  const table = wrapper.get('table').text()
  for (const text of ['持仓金额', '盘中估算涨跌幅', '披露净值涨跌幅', '1,234.56', '0.00%', '-1.25%', '13:55', '2026-11-17']) {
    expect(table).toContain(text)
  }
  const expand = wrapper.get('.yangjibao-holdings__expand')
  expect(expand.attributes('aria-expanded')).toBe('false')
  await expand.trigger('click')
  expect(expand.attributes('aria-expanded')).toBe('true')
  const details = wrapper.get('dl').text()
  for (const text of ['持有份额', '600.1234', '持仓成本', '1,050.00', '参考单日收益', '3.50', '暂无']) {
    expect(details).toContain(text)
  }
  await expand.trigger('click')
  expect(wrapper.find('dl').exists()).toBe(false)
  vi.mocked(api.getConnector).mockResolvedValue({ ...detail, key: 'yangjibao', can_view_holdings: false })
  useAuthStore().selectWorkspace('w2')
  await flushPromises()
  expect(wrapper.find('.yangjibao-holdings').exists()).toBe(false)
  wrapper.unmount()
})

it('列表刷新共享请求，慢请求完成后间隔十五秒继续', async () => {
  let resolve: ((value: api.ConnectorView[]) => void) | undefined
  vi.mocked(api.listConnectors).mockImplementationOnce(() => new Promise(done => { resolve = done }))
  const store = useConnectorsStore()
  store.acquire()
  store.acquire()
  void store.refresh()
  await vi.advanceTimersByTimeAsync(60_000)
  expect(api.listConnectors).toHaveBeenCalledTimes(1)
  resolve?.([connector])
  await flushPromises()
  await vi.advanceTimersByTimeAsync(14_999)
  expect(api.listConnectors).toHaveBeenCalledTimes(1)
  await vi.advanceTimersByTimeAsync(1)
  expect(api.listConnectors).toHaveBeenCalledTimes(2)
  store.release()
  store.release()
})

it('空间切换清空旧数据并忽略旧列表响应', async () => {
  let resolve: ((value: api.ConnectorView[]) => void) | undefined
  vi.mocked(api.listConnectors).mockImplementationOnce(() => new Promise(done => { resolve = done }))
  const store = useConnectorsStore()
  store.acquire()
  useAuthStore().selectWorkspace('w2')
  await flushPromises()
  expect(store.connectors).toEqual([connector])
  resolve?.([{ ...connector, name: '旧空间' }])
  await flushPromises()
  expect(store.connectors[0]?.name).toBe('测试连接器')
  store.release()
})

it('页面隐藏时暂停刷新，恢复可见时立即更新', async () => {
  const store = useConnectorsStore()
  store.acquire()
  await flushPromises()
  const visibility = vi.spyOn(document, 'visibilityState', 'get')
  visibility.mockReturnValue('hidden')
  document.dispatchEvent(new Event('visibilitychange'))
  await vi.advanceTimersByTimeAsync(60_000)
  expect(api.listConnectors).toHaveBeenCalledTimes(1)
  visibility.mockReturnValue('visible')
  document.dispatchEvent(new Event('visibilitychange'))
  await flushPromises()
  expect(api.listConnectors).toHaveBeenCalledTimes(2)
  store.release()
  visibility.mockRestore()
})

it('授权使用安全链接，串行轮询完成后自动检查并清除提醒', async () => {
  let resolve: ((value: api.AuthResult) => void) | undefined
  vi.mocked(api.getConnectorAuthStatus).mockImplementationOnce(() => new Promise(done => { resolve = done }))
  const store = useConnectorsStore()
  await store.refresh()
  const wrapper = mount(ConnectorConfigDialog, { props: { connectorKey: 'test' } })
  await flushPromises()
  await wrapper.get('footer button').trigger('click')
  await flushPromises()
  expect(wrapper.get('a').attributes('href')).toBe(pending.auth_url)
  expect(wrapper.get('a').attributes('rel')).toContain('noopener')
  await vi.advanceTimersByTimeAsync(10_000)
  expect(api.getConnectorAuthStatus).toHaveBeenCalledTimes(1)
  vi.mocked(api.listConnectors).mockResolvedValue([{ ...connector, status: 'connected', auth_status: 'authorized', auth_action: null }])
  resolve?.({ ...pending, state: 'completed' })
  await flushPromises()
  expect(api.getConnector).toHaveBeenCalledWith('test')
  expect(store.attention).toEqual([])
  expect(wrapper.text()).toContain('授权已完成')
  await vi.advanceTimersByTimeAsync(10_000)
  expect(api.getConnectorAuthStatus).toHaveBeenCalledTimes(1)
  wrapper.unmount()
})

it('授权到期停止轮询并允许重新发起', async () => {
  vi.mocked(api.authenticateConnector).mockResolvedValue({ ...pending, expires_at: new Date(Date.now() + 3000).toISOString() })
  const wrapper = mount(ConnectorConfigDialog, { props: { connectorKey: 'test' } })
  await flushPromises()
  await wrapper.get('footer button').trigger('click')
  await flushPromises()
  await vi.advanceTimersByTimeAsync(8000)
  expect(api.getConnectorAuthStatus).toHaveBeenCalledTimes(1)
  expect(wrapper.text()).toContain('授权已过期')
  wrapper.unmount()
})

it('养基宝在抽屉内显示微信二维码，过期可重新获取且成功后刷新状态', async () => {
  const qr = {
    ...pending, auth_url: '', qr_content: 'http://weixin.qq.com/q/test',
    output: '请打开微信扫一扫，按手机提示确认授权。',
  }
  vi.mocked(api.getConnector).mockResolvedValue({ ...detail, key: 'yangjibao', name: '养基宝持仓' })
  vi.mocked(api.authenticateConnector).mockResolvedValue(qr)
  vi.mocked(api.getConnectorAuthStatus)
    .mockResolvedValueOnce({ ...qr, qr_content: '', state: 'expired' })
    .mockResolvedValueOnce({ ...qr, qr_content: '', state: 'completed' })
  vi.mocked(toDataURL).mockImplementation(async () => 'data:image/png;base64,test')

  const wrapper = mount(ConnectorConfigDialog, { props: { connectorKey: 'yangjibao' } })
  await flushPromises()
  const action = wrapper.get('footer button')
  expect(action.text()).toBe('扫码连接')
  expect(wrapper.text()).not.toContain('保存配置')
  await action.trigger('click')
  await flushPromises()
  expect(wrapper.get('img').attributes('alt')).toContain('微信扫码')
  expect(toDataURL).toHaveBeenCalledWith(qr.qr_content, expect.objectContaining({ width: 220 }))
  expect(wrapper.text()).toContain('等待微信扫码')
  expect(wrapper.find('a').exists()).toBe(false)

  await vi.advanceTimersByTimeAsync(2000)
  expect(wrapper.find('img').exists()).toBe(false)
  expect(action.text()).toBe('重新获取二维码')
  await action.trigger('click')
  await flushPromises()
  expect(wrapper.find('img').exists()).toBe(true)
  await vi.advanceTimersByTimeAsync(2000)
  expect(wrapper.find('img').exists()).toBe(false)
  expect(wrapper.text()).toContain('授权已完成')
  expect(api.getConnector).toHaveBeenCalledWith('yangjibao')
  wrapper.unmount()
})

it('切换空间后迟到的授权完成响应无法触发检查', async () => {
  let resolve: ((value: api.AuthResult) => void) | undefined
  vi.mocked(api.getConnectorAuthStatus).mockImplementationOnce(() => new Promise(done => { resolve = done }))
  const wrapper = mount(ConnectorConfigDialog, { props: { connectorKey: 'test' } })
  await flushPromises()
  await wrapper.get('footer button').trigger('click')
  await flushPromises()
  await vi.advanceTimersByTimeAsync(2000)
  useAuthStore().selectWorkspace('w2')
  resolve?.({ ...pending, state: 'completed' })
  await flushPromises()
  expect(api.testConnector).not.toHaveBeenCalled()
  expect(wrapper.find('a').exists()).toBe(false)
  wrapper.unmount()
})

it('卸载停止旧授权轮询，拒绝非HTTPS授权地址', async () => {
  vi.mocked(api.authenticateConnector).mockResolvedValue({ ...pending, auth_url: 'javascript:alert(1)' })
  const wrapper = mount(ConnectorConfigDialog, { props: { connectorKey: 'test' } })
  await flushPromises()
  await wrapper.get('footer button').trigger('click')
  await flushPromises()
  expect(wrapper.find('a').exists()).toBe(false)
  wrapper.unmount()
  await vi.advanceTimersByTimeAsync(10_000)
  expect(api.getConnectorAuthStatus).not.toHaveBeenCalled()
})

it('健康标签区分未启用、授权、配置、异常和待确认', () => {
  expect(api.connectorHealthLabel({ ...connector, enabled: false })).toBe('未启用')
  expect(api.connectorHealthLabel(connector)).toBe('需要授权')
  expect(api.connectorHealthLabel({ ...connector, auth_status: 'unknown', auth_action: 'configure' })).toBe('需要配置')
  expect(api.connectorHealthLabel({ ...connector, auth_status: 'required', auth_action: 'configure' })).toBe('需要配置')
  expect(api.connectorHealthLabel({ ...connector, auth_status: 'authorized', auth_action: 'retry' })).toBe('连接异常')
  expect(api.connectorHealthLabel({ ...connector, status: 'connected', auth_status: 'unknown', auth_action: null })).toBe('待确认')
  expect(api.connectorHealthLabel({ ...connector, status: 'connected', auth_status: 'authorized', auth_action: null })).toBe('健康')
  expect(api.connectorHealthLabel({ ...connector, auth_status: 'unknown', auth_action: 'retry', last_error_code: 'timeout' })).toBe('待确认')
  expect(api.connectorHealthLabel({ ...connector, auth_status: 'unknown', auth_action: 'retry', last_error_code: 'check_failed' })).toBe('待确认')
  expect(api.connectorHealthLabel({ ...connector, auth_status: 'unknown', auth_action: 'retry', last_error_code: null })).toBe('待确认')
  expect(api.connectorHealthLabel({ ...connector, auth_status: 'unknown', auth_action: 'retry', last_error_code: 'network_error' })).toBe('连接异常')
})

it.each(['tmeet', 'yangjibao'])('普通成员可以为 %s 扫码，完成后只刷新个人状态', async key => {
  signIn('member')
  const account: api.PersonalAccount = { bound: false, auth_mode: 'scan', fields: [], guide_url: 'https://meeting.tencent.com/' }
  const personal = { ...detail, key, name: key, personal_account: account, auth_action: null, auth_status: 'unknown' as const }
  vi.mocked(api.getConnector).mockResolvedValue(personal)
  vi.mocked(api.authenticateConnector).mockResolvedValue(pending)
  const wrapper = mount(ConnectorConfigDialog, { props: { connectorKey: key, memberMode: true }, global: { stubs: { RouterLink: true } } })
  await flushPromises()
  expect(wrapper.text()).toContain('我的账号')
  expect(wrapper.text()).toContain('账号和数据仅供本人')
  expect(wrapper.find('form').exists()).toBe(false)
  const start = wrapper.findAll('button').find(button => /绑定我的腾讯会议|扫码连接/.test(button.text()))
  expect(start).toBeDefined()
  await start!.trigger('click')
  await flushPromises()
  expect(api.authenticateConnector).toHaveBeenCalledWith(key)
  vi.mocked(api.getConnectorAuthStatus).mockResolvedValue({ ...pending, state: 'completed' })
  vi.mocked(api.getConnector).mockResolvedValue({ ...personal, personal_account: { ...account, bound: true } })
  await vi.advanceTimersByTimeAsync(2000)
  await flushPromises()
  expect(wrapper.text()).toContain('已绑定我的账号')
  expect(api.testConnector).not.toHaveBeenCalled()
  expect(api.setConnectorEnabled).not.toHaveBeenCalled()
  wrapper.unmount()
})
