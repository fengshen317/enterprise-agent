<script setup lang="ts">
import { toDataURL } from 'qrcode'
import { computed, onMounted, onUnmounted, ref, useId, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { ApiError } from '../../api/client'
import { useAuthStore } from '../../stores/auth'
import { useConnectorsStore } from '../../stores/connectors'
import { connectorChat, connectorQuestions } from './connectorQuestions'
import YangJiBaoHoldings from './YangJiBaoHoldings.vue'
import PersonalConnectorAccount from './PersonalConnectorAccount.vue'
import RssSourcePicker from './RssSourcePicker.vue'
import {
  connectorAvailable,
  getConnector,
  updateConnectorConfig,
  setConnectorEnabled,
  testConnector,
  authenticateConnector,
  getConnectorAuthStatus,
  connectorHealthLabel,
  connectorTime,
  type AuthResult,
  type ConnectorDetail,
  type ConnectorTestResult,
  type PersonalAccount,
} from '../../api/connectors'

const props = defineProps<{ connectorKey: string; adminMode?: boolean; memberMode?: boolean; overviewFirst?: boolean }>()
const emit = defineEmits<{ close: []; accountUpdated: [account: PersonalAccount]; mailReady: [] }>()
const auth = useAuthStore()
const store = useConnectorsStore()
const isAdmin = computed(() => !props.memberMode
  && auth.activeWorkspace?.role === 'admin' && auth.activeWorkspace.status === 'active')
const personalScan = computed(() => !props.adminMode && detail.value?.personal_account?.auth_mode === 'scan')
const isYangJiBao = computed(() => props.connectorKey === 'yangjibao')
const titleId = useId()
const closeButton = ref<HTMLButtonElement | null>(null)

const detail = ref<ConnectorDetail | null>(null)
const loading = ref(false)
const saving = ref(false)
const testing = ref(false)
const changingEnabled = ref(false)
const authenticating = ref(false)
const error = ref('')
const testResult = ref<ConnectorTestResult | null>(null)
const authResult = ref<AuthResult | null>(null)
const showAccount = ref(!props.overviewFirst)
const accountOnly = computed(() => props.memberMode && Boolean(detail.value?.personal_account))
const ready = computed(() => detail.value && connectorAvailable(detail.value, detail.value.personal_account?.bound))
const qrImage = ref('')
const qrError = ref('')

const configDraft = ref<Record<string, string>>({})
const AUTH_POLL_MS = 2000
const AUTH_TIMEOUT_MS = 5 * 60 * 1000
const QR_WIDTH_PX = 220
let generation = 0
let stopped = false
let pollTimer: ReturnType<typeof setTimeout> | undefined
let expiresAt = 0
const trustedAuthUrl = computed(() => {
  try {
    const url = new URL(authResult.value?.auth_url ?? '')
    return url.protocol === 'https:' ? url.href : ''
  } catch { return '' }
})
const authHost = computed(() => trustedAuthUrl.value ? new URL(trustedAuthUrl.value).hostname : '')
const qrContent = computed(() =>
  isYangJiBao.value && authenticating.value && authResult.value?.state === 'awaiting_user'
    ? authResult.value.qr_content ?? '' : '',
)
const canStartAuth = computed(() => detail.value?.enabled && (personalScan.value
  || (isYangJiBao.value ? detail.value.auth_action !== 'configure' : detail.value.auth_action === 'authorize' || authResult.value)))
const authButtonLabel = computed(() => {
  if (!isYangJiBao.value) return authenticating.value ? '授权中…' : detail.value?.personal_account?.bound ? '重新授权我的账号' : '绑定我的腾讯会议'
  if (authenticating.value) return qrContent.value ? '等待扫码…' : '正在获取二维码…'
  if (authResult.value?.state === 'expired' || authResult.value?.state === 'failed') return '重新获取二维码'
  return detail.value?.auth_status === 'authorized' ? '重新扫码' : '扫码连接'
})
const authLabels: Record<AuthResult['state'], string> = {
  starting: '正在准备授权', awaiting_user: '等待浏览器授权', completed: '授权已完成',
  expired: '授权已过期，请重新发起', failed: '授权失败，请重试',
}

watch(qrContent, async (content, _, onCleanup) => {
  let active = true
  onCleanup(() => { active = false })
  qrImage.value = ''
  qrError.value = ''
  if (!content) return
  try {
    const image = await toDataURL(content, { errorCorrectionLevel: 'M', margin: 1, width: QR_WIDTH_PX })
    if (active) qrImage.value = image
  } catch {
    if (active) qrError.value = '二维码生成失败，请关闭后重新扫码。'
  }
})

function current(version: number): boolean { return !stopped && version === generation }

function showError(value: unknown): void {
  error.value = value instanceof Error ? value.message : '操作失败，请重试'
}

async function load(): Promise<void> {
  const version = generation
  loading.value = true
  error.value = ''
  try {
    const result = await getConnector(props.connectorKey)
    if (!current(version)) return
    detail.value = result
    if (props.memberMode && result.personal_account) emit('accountUpdated', result.personal_account)
    configDraft.value = { ...detail.value.config_values }
    // 密钥字段初始化为空（留空表示不修改）
    for (const f of detail.value.config_fields) {
      if (f.is_secret) {
        configDraft.value[f.key] = ''
      }
    }
  } catch (value) {
    if (current(version)) {
      if (props.memberMode && props.connectorKey === 'qq_mail' && value instanceof ApiError && value.status === 404) {
        error.value = '当前工作空间未开放 QQ 邮箱，请联系空间管理员。'
      } else showError(value)
    }
  } finally {
    if (current(version)) loading.value = false
  }
}

async function save(): Promise<void> {
  if (saving.value || !detail.value || !isAdmin.value) return
  const version = generation
  saving.value = true
  error.value = ''
  testResult.value = null
  try {
    const nonSecret: Record<string, unknown> = {}
    const secrets: Record<string, string> = {}
    for (const f of detail.value.config_fields) {
      const val = configDraft.value[f.key] ?? ''
      if (f.is_secret) {
        if (val) secrets[f.key] = val
      } else {
        nonSecret[f.key] = val
      }
    }
    const result = await updateConnectorConfig(props.connectorKey, nonSecret, secrets)
    if (!current(version)) return
    detail.value = result
    configDraft.value = { ...detail.value.config_values }
    for (const f of detail.value.config_fields) {
      if (f.is_secret) configDraft.value[f.key] = ''
    }
    await store.refresh(true)
  } catch (value) {
    if (current(version)) showError(value)
  } finally {
    if (current(version)) saving.value = false
  }
}

async function test(): Promise<void> {
  if (testing.value || !isAdmin.value) return
  const version = generation
  testing.value = true
  error.value = ''
  try {
    const result = await testConnector(props.connectorKey)
    if (!current(version)) return
    testResult.value = result
    const [updated] = await Promise.all([getConnector(props.connectorKey), store.refresh(true)])
    if (!current(version)) return
    detail.value = updated
  } catch (value) {
    if (current(version)) showError(value)
  } finally {
    if (current(version)) testing.value = false
  }
}

async function toggleEnabled(): Promise<void> {
  if (!detail.value || !isAdmin.value || props.adminMode || changingEnabled.value) return
  const version = generation
  changingEnabled.value = true
  error.value = ''
  testResult.value = null
  authResult.value = null
  try {
    const updated = await setConnectorEnabled(props.connectorKey, !detail.value.enabled)
    if (!current(version)) return
    detail.value = updated
    const [latest] = await Promise.all([getConnector(props.connectorKey), store.refresh(true)])
    if (current(version)) detail.value = latest
  } catch (value) {
    if (current(version)) showError(value)
  } finally {
    if (current(version)) changingEnabled.value = false
  }
}

async function acceptAuth(result: AuthResult, version: number): Promise<void> {
  if (!current(version)) return
  error.value = ''
  authResult.value = result
  if (result.state === 'completed') {
    authenticating.value = false
    await load()
    await store.refresh(true)
    return
  }
  if (result.state === 'expired' || result.state === 'failed') {
    authenticating.value = false
    return
  }
  if (Date.now() >= expiresAt) {
    authResult.value = { ...result, state: 'expired' }
    authenticating.value = false
    return
  }
  // 完成本次请求后才安排下一次，防止慢请求与旧空间响应交叉。
  pollTimer = setTimeout(() => { void pollAuth(version) }, Math.min(AUTH_POLL_MS, expiresAt - Date.now()))
}

async function pollAuth(version: number): Promise<void> {
  if (!current(version)) return
  if (Date.now() >= expiresAt && authResult.value) {
    await acceptAuth({ ...authResult.value, state: 'expired' }, version)
    return
  }
  try {
    await acceptAuth(await getConnectorAuthStatus(props.connectorKey), version)
  } catch (value) {
    if (!current(version)) return
    showError(value)
    if (isYangJiBao.value && value instanceof ApiError && [401, 403, 404].includes(value.status)) {
      authResult.value = null
      authenticating.value = false
      return
    }
    pollTimer = setTimeout(() => { void pollAuth(version) }, Math.max(0, Math.min(AUTH_POLL_MS, expiresAt - Date.now())))
  }
}

async function authenticate(): Promise<void> {
  if (authenticating.value || (!isAdmin.value && !personalScan.value)) return
  clearTimeout(pollTimer)
  const version = generation
  authenticating.value = true
  error.value = ''
  authResult.value = null
  testResult.value = null
  try {
    const result = await authenticateConnector(props.connectorKey)
    if (!current(version)) return
    const serverExpiry = Date.parse(result.expires_at ?? '')
    expiresAt = Number.isFinite(serverExpiry) ? serverExpiry : Date.now() + AUTH_TIMEOUT_MS
    await acceptAuth(result, version)
  } catch (value) {
    if (current(version)) { showError(value); authenticating.value = false }
  }
}

function stop(): void {
  generation++
  clearTimeout(pollTimer)
  authResult.value = null
  authenticating.value = false
}

function close(): void {
  stopped = true
  stop()
  emit('close')
}

watch(() => [store.scope, props.connectorKey], () => {
  stop()
  detail.value = null
  testResult.value = null
  configDraft.value = {}
  error.value = ''
  saving.value = false
  testing.value = false
  changingEnabled.value = false
  if (store.scope) void load()
}, { flush: 'sync' })
function updateAccount(account: PersonalAccount): void {
  if (!detail.value) return
  detail.value = { ...detail.value, personal_account: account, can_view_holdings: isYangJiBao.value && account.bound }
  if (!account.bound) stop()
  if (props.memberMode && account.bound) showAccount.value = false
  emit('accountUpdated', account)
}

watch(() => props.memberMode && detail.value?.key === 'qq_mail' && detail.value.enabled && detail.value.personal_account?.bound,
  ready => { if (ready) emit('mailReady') })

onMounted(() => {
  closeButton.value?.focus()
  void load()
})
onUnmounted(() => { stopped = true; stop() })
</script>

<template>
  <div
    class="connector-dialog__overlay"
    :class="{ 'connector-dialog__overlay--member': memberMode }"
    @click.self="close"
  >
    <div
      class="connector-dialog"
      role="dialog"
      aria-modal="true"
      :aria-labelledby="titleId"
      @keydown.esc.stop="close"
    >
      <header class="connector-dialog__header">
        <h2 :id="titleId">
          {{ detail?.name ?? '加载中…' }}
        </h2>
        <button
          ref="closeButton"
          class="connector-dialog__close"
          type="button"
          aria-label="关闭插件详情"
          @click="close"
        >
          ✕
        </button>
      </header>

      <div
        v-if="loading"
        class="connector-dialog__loading"
      >
        加载中…
      </div>

      <div
        v-else-if="!detail && error"
        class="connector-dialog__section"
      >
        <p role="alert">
          {{ error }}
        </p>
        <button
          type="button"
          @click="load"
        >
          重新加载
        </button>
      </div>
      <template v-else-if="detail">
        <section
          v-if="memberMode && (!accountOnly || !showAccount)"
          class="connector-dialog__overview"
        >
          <span
            class="connector-dialog__tile"
            aria-hidden="true"
          >{{ detail.icon || '⬡' }}</span>
          <p>{{ ready ? '已连接' : !detail.enabled ? '未开放' : detail.personal_account ? '待绑定' : connectorHealthLabel(detail) }} · {{ detail.personal_account ? '个人账号' : '工作空间共享' }}</p>
          <p>{{ detail.description }}</p>
          <RouterLink
            v-if="ready"
            class="connector-dialog__btn connector-dialog__btn--primary"
            :to="connectorChat(detail.key, detail.name)"
          >去问问</RouterLink>
          <button
            v-if="accountOnly && (detail.enabled || detail.personal_account?.bound)"
            type="button"
            class="connector-dialog__btn connector-dialog__btn--secondary"
            @click="showAccount = true"
          >
            {{ detail.personal_account?.bound ? '管理我的账号' : '＋ 添加连接' }}
          </button>
          <RouterLink
            class="connectors__tools-link"
            :to="{ path: '/capabilities', query: { tab: 'tools', source: detail.key } }"
          >查看工具目录</RouterLink>
          <h3>试试这样问</h3>
          <div
            v-for="question in connectorQuestions(detail.key, detail.name)"
            :key="question"
            class="connector-dialog__question"
          >
            <RouterLink
              v-if="ready"
              :to="connectorChat(detail.key, detail.name, question)"
            >{{ question }} ↗</RouterLink>
            <span v-else>{{ question }}</span>
          </div>
        </section>
        <!-- 状态信息 -->
        <div
          v-if="!accountOnly"
          class="connector-dialog__status"
        >
          <span>{{ detail.kind.toUpperCase() }}</span>
          <span>工具数：{{ detail.tools.length }}</span>
          <span>{{ connectorHealthLabel(detail) }}</span>
          <span
            v-if="detail.last_error"
            class="connector-dialog__status-error"
          >
            {{ detail.last_error }}
          </span>
        </div>
        <div
          v-if="!accountOnly"
          class="connector-dialog__section"
        >
          <p>最近检查 {{ connectorTime(detail.last_checked_at) }}</p>
          <p>最近成功 {{ connectorTime(detail.last_success_at) }}</p>
          <button
            v-if="isAdmin && !adminMode"
            type="button"
            class="connector-dialog__btn connector-dialog__btn--secondary"
            :disabled="changingEnabled || authenticating || testing || saving"
            @click="toggleEnabled"
          >
            {{ changingEnabled ? '正在更新…' : detail.enabled ? '停用连接器' : '启用连接器' }}
          </button>
          <p v-if="!isAdmin && !ready && (!detail.personal_account || !detail.enabled)">
            请联系管理员配置或授权插件
          </p>
        </div>

        <p
          v-if="accountOnly && detail.key === 'qq_mail' && !detail.enabled"
          class="connector-dialog__section"
        >
          当前工作空间未开放 QQ 邮箱，请联系空间管理员。
        </p>
        <button
          v-if="accountOnly && showAccount"
          type="button"
          class="connector-dialog__back"
          @click="showAccount = false"
        >
          ← 返回连接详情
        </button>
        <PersonalConnectorAccount
          v-if="detail.personal_account && !adminMode && (!memberMode || showAccount)"
          :key="store.scope + detail.key"
          class="connector-dialog__section"
          :connector-key="detail.key"
          :account="detail.personal_account"
          :enabled="detail.enabled"
          :confirm-before-unbind="memberMode"
          @updated="updateAccount"
        />
        <YangJiBaoHoldings
          v-if="!adminMode && isYangJiBao && detail.enabled && detail.can_view_holdings && !authenticating"
          :key="store.scope"
        />

        <!-- 配置表单 -->
        <section
          v-if="!memberMode && detail.config_fields.length"
          class="connector-dialog__section"
        >
          <h3>配置</h3>
          <div
            v-for="field in detail.config_fields"
            :key="field.key"
            class="connector-dialog__field"
          >
            <RssSourcePicker
              v-if="props.connectorKey === 'rss' && field.key === 'feeds'"
              v-model="configDraft[field.key]"
              :disabled="!isAdmin"
            />
            <template v-else>
              <label class="connector-dialog__label">
                {{ field.label }}
                <span
                  v-if="field.required"
                  class="connector-dialog__required"
                >*</span>
              </label>
              <input
                v-if="field.is_secret"
                v-model="configDraft[field.key]"
                type="password"
                class="connector-dialog__input"
                :placeholder="detail.config_values[field.key] ? '已配置，留空保留原密钥' : '输入新的密钥'"
                autocomplete="new-password"
                :disabled="!isAdmin"
              />
              <input
                v-else-if="field.field_type === 'number'"
                v-model="configDraft[field.key]"
                type="number"
                class="connector-dialog__input"
                :placeholder="field.placeholder"
                :disabled="!isAdmin"
              />
              <textarea
                v-else-if="field.field_type === 'json'"
                v-model="configDraft[field.key]"
                class="connector-dialog__input"
                rows="6"
                :aria-label="field.label"
                :placeholder="field.placeholder || field.default"
                :disabled="!isAdmin"
              />
              <input
                v-else
                v-model="configDraft[field.key]"
                type="text"
                class="connector-dialog__input"
                :placeholder="field.placeholder || field.default"
                :disabled="!isAdmin"
              />
            </template>
          </div>
        </section>

        <!-- 工具列表 -->
        <section
          v-if="!accountOnly && detail.tools.length"
          class="connector-dialog__section"
        >
          <h3>工具（{{ detail.tools.length }}）</h3>
          <div
            v-for="tool in detail.tools"
            :key="tool.name"
            class="connector-dialog__tool"
          >
            <div class="connector-dialog__tool-header">
              <strong>{{ tool.name }}</strong>
              <span class="connector-dialog__risk">{{ tool.risk }}</span>
            </div>
            <p class="connector-dialog__tool-desc">
              {{ tool.description }}
            </p>
          </div>
        </section>

        <!-- 测试结果 -->
        <div
          v-if="testResult"
          class="connector-dialog__test-result"
        >
          <span :class="testResult.status === 'connected' ? 'connector-dialog__test-ok' : 'connector-dialog__test-fail'">
            {{ testResult.status === 'connected' ? '✓ 连接正常' : '✗ 连接失败' }}
          </span>
          <span>{{ testResult.message }}（发现 {{ testResult.tool_count }} 个工具）</span>
        </div>

        <p
          v-if="error"
          class="connector-dialog__error"
        >
          {{ error }}
        </p>

        <!-- 授权结果 -->
        <div
          v-if="authResult"
          class="connector-dialog__auth-result"
          aria-live="polite"
        >
          <p>{{ qrContent ? '等待微信扫码' : authLabels[authResult.state] }}</p>
          <p v-if="authResult.expires_at">
            授权截止 {{ connectorTime(authResult.expires_at) }}
          </p>
          <template v-if="qrContent">
            <p>{{ authResult.output }}</p>
            <img
              v-if="qrImage"
              :src="qrImage"
              :width="QR_WIDTH_PX"
              :height="QR_WIDTH_PX"
              class="connector-dialog__qr"
              alt="养基宝微信扫码授权二维码"
            />
            <p v-else>
              {{ qrError || '正在生成二维码…' }}
            </p>
          </template>
          <p
            v-else-if="authResult.already_logged_in"
            class="connector-dialog__auth-ok"
          >
            ✓ {{ authResult.output }}
          </p>
          <p v-else-if="trustedAuthUrl && authenticating">
            请在浏览器中完成授权：
            <a
              :href="trustedAuthUrl"
              target="_blank"
              rel="noopener noreferrer"
            >打开授权页面（{{ authHost }}）</a>
          </p>
          <p
            v-else
            class="connector-dialog__auth-output"
          >
            {{ authResult.output }}
          </p>
        </div>

        <!-- 操作按钮 -->
        <footer
          v-if="isAdmin || (personalScan && showAccount)"
          class="connector-dialog__footer"
        >
          <button
            v-if="canStartAuth"
            class="connector-dialog__btn connector-dialog__btn--secondary"
            :disabled="authenticating || testing || saving || changingEnabled"
            @click="authenticate"
          >
            {{ authButtonLabel }}
          </button>
          <button
            v-if="isAdmin"
            class="connector-dialog__btn connector-dialog__btn--secondary"
            :disabled="testing || authenticating || saving || changingEnabled || !detail.enabled"
            @click="test"
          >
            {{ testing ? '检查中…' : '重新检查' }}
          </button>
          <button
            v-if="detail.config_fields.length"
            class="connector-dialog__btn connector-dialog__btn--primary"
            :disabled="saving || authenticating || testing || changingEnabled"
            @click="save"
          >
            {{ saving ? '保存中…' : '保存配置' }}
          </button>
        </footer>
      </template>
    </div>
  </div>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;

.connector-dialog__overlay {
  position: fixed;
  inset: 0;
  background: #10221875;
  display: flex;
  justify-content: flex-end;
  z-index: 100;
}

.connector-dialog__overlay--member {
  align-items: center; justify-content: center; padding: 16px;
  .connector-dialog { width: min(540px, 100%); max-height: 88dvh; height: auto; border-radius: 18px; }
}
.connector-dialog {
  --connector-dialog-gutter: clamp(1rem, 5vw, 1.5rem);
  width: 480px;
  max-width: 100vw;
  height: 100dvh;
  background: $surface;
  box-shadow: -4px 0 20px rgba(0, 0, 0, 0.15);
  display: flex;
  flex-direction: column;
  overflow-y: auto;

  &__back { margin: 12px var(--connector-dialog-gutter); align-self: flex-start; border: 0; color: $green; background: none; }
  &__overview { padding: 18px var(--connector-dialog-gutter); p { color: $muted; margin: 8px 0; } h3 { margin: 18px 0 8px; font-size: 16px; } a { color: $green; } .connector-dialog__btn { color: $on-green; margin-right: 12px; } }
  &__tile { display: inline-grid; place-items: center; width: 48px; height: 48px; border-radius: 12px; background: $selection; color: $green; }
  &__question { padding: 9px 0; border-top: 1px solid $line; font-size: 14px; }
  &__header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 1.25rem var(--connector-dialog-gutter);
    border-bottom: 1px solid $line;

    h2 {
      margin: 0;
      font-size: 1.15rem;
    }
  }

  &__close {
    background: none;
    border: none;
    font-size: 1.25rem;
    cursor: pointer;
    color: $muted;
    padding: 0.25rem;

    &:hover { color: $ink; }
  }

  &__loading {
    padding: 2rem;
    color: $muted;
  }

  &__status {
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem 1rem;
    padding: 0.75rem var(--connector-dialog-gutter);
    font-size: 0.85rem;
    color: $muted;
    border-bottom: 1px solid $line;
  }

  &__status-error {
    color: $log-error;
  }

  &__section {
    padding: 1rem var(--connector-dialog-gutter);

    h3 {
      margin: 0 0 0.75rem;
      font-size: 0.95rem;
      font-weight: 600;
    }
  }

  &__field {
    margin-bottom: 1rem;
  }

  &__label {
    display: block;
    font-size: 0.85rem;
    font-weight: 500;
    margin-bottom: 0.35rem;
    color: $ink;
  }

  &__required {
    color: $log-error;
  }

  &__input {
    width: 100%;
    padding: 0.55rem 0.75rem;
    border: 1px solid $line;
    border-radius: $control-radius;
    background: $paper;
    color: $ink;
    font-size: 0.9rem;
    box-sizing: border-box;

    &:focus {
      outline: 2px solid $green;
      outline-offset: 2px;
      border-color: $green;
    }
  }

  &__tool {
    padding: 0.65rem 0;
    border-bottom: 1px solid $line;

    &:last-child { border-bottom: none; }
  }

  &__tool-header {
    display: flex;
    justify-content: space-between;
    align-items: center;

    strong {
      font-size: 0.9rem;
    }
  }

  &__risk {
    font-size: 0.75rem;
    padding: 0.15rem 0.5rem;
    border-radius: 4px;
    background: $sidebar;
    color: $muted;
  }

  &__tool-desc {
    margin: 0.25rem 0 0;
    font-size: 0.82rem;
    color: $muted;
  }

  &__test-result {
    margin: 0.75rem var(--connector-dialog-gutter);
    padding: 0.75rem 1rem;
    border-radius: 8px;
    background: $paper;
    font-size: 0.85rem;
    display: flex;
    gap: 0.75rem;
    align-items: center;
  }

  &__auth-result {
    margin: 0.75rem var(--connector-dialog-gutter);
    padding: 0.75rem 1rem;
    border-radius: 8px;
    background: $selection;
    font-size: 0.85rem;

    a {
      color: $green;
      font-weight: 600;
    }
  }

  &__auth-output {
    margin: 0;
    color: $muted;
    word-break: break-all;
  }

  &__qr {
    display: block;
    max-width: 100%;
    height: auto;
    margin: 1rem auto 0.25rem;
    border: 1px solid #dce6e0;
    border-radius: 8px;
    background: #fff;
  }

  &__auth-ok {
    margin: 0;
    color: $log-success;
    font-weight: 600;
  }

  &__test-ok {
    color: $log-success;
    font-weight: 600;
  }

  &__test-fail {
    color: $log-error;
    font-weight: 600;
  }

  &__error {
    margin: 0.5rem var(--connector-dialog-gutter);
    color: $log-error;
    font-size: 0.85rem;
  }

  &__footer {
    display: flex;
    flex-wrap: wrap;
    justify-content: flex-end;
    gap: 0.75rem;
    padding: 1.25rem var(--connector-dialog-gutter);
    margin-top: auto;
    border-top: 1px solid $line;
  }

  &__btn {
    padding: 0.55rem 1.25rem;
    border: none;
    border-radius: 8px;
    font-size: 0.9rem;
    text-decoration: none;
    cursor: pointer;
    transition: opacity 0.2s;

    &:disabled {
      opacity: 0.5;
      cursor: not-allowed;
    }

    &--primary {
      background: $green;
      color: #fff;

      &:hover:not(:disabled) {
        background: $ink;
      }
    }

    &--secondary {
      background: #ecf0f1;
      color: #333;

      &:hover:not(:disabled) {
        background: #ddd;
      }
    }
  }
}
</style>
