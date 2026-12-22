<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '../../stores/auth'
import { useConnectorsStore } from '../../stores/connectors'
import { getBrowserCapabilities, listBrowserDevices, type BrowserCapabilities, type BrowserDevice } from '../../api/browser'
import {
  connectorAvailable,
  connectorHealthLabel,
  getConnector,
  isPersonalConnector,
  type ConnectorView,
  type PersonalAccount,
} from '../../api/connectors'
import { connectorChat } from './connectorQuestions'
import BrowserConnectorSetup from './BrowserConnectorSetup.vue'
import ConnectorConfigDialog from './ConnectorConfigDialog.vue'

defineProps<{ embedded?: boolean }>()

const auth = useAuthStore()
const store = useConnectorsStore()
const route = useRoute()
const router = useRouter()
const bindings = ref<Record<string, boolean>>({})
const bindingRevision = new Map<string, number>()
const visibilityRevision = ref(0)
function refreshVisibleBindings(): void {
  if (document.visibilityState === 'visible') visibilityRevision.value++
}
const search = ref('')
const availableOnly = ref(false)
const selectedKey = ref('')
const bindingFirst = ref(false)
const browserKey = 'browser'
const browserCapabilities = ref<BrowserCapabilities | null>(null)
const browserDevices = ref<BrowserDevice[] | null>(null)
const browserLoading = ref(false)
const browserStatusError = ref('')
let browserRevision = 0
const browserVisible = computed(() => {
  if (availableOnly.value && !browserDevices.value?.length && !browserCapabilities.value?.cloud_enabled) return false
  const query = search.value.trim().toLocaleLowerCase()
  return ['序列浏览器', '浏览器扩展', '本机扩展', '云端浏览器', 'chrome', 'edge', browserKey]
    .some(text => text.includes(query))
})
const browserStatus = computed(() => {
  if (browserCapabilities.value?.local_enabled === false) return '未启用'
  if (browserDevices.value) return browserDevices.value.length ? '已配对' : '未配对'
  return browserLoading.value ? '正在检查…' : '待确认'
})
const isAdmin = computed(() => auth.activeWorkspace?.role === 'admin' && auth.activeWorkspace.status === 'active')
const cards = computed(() => store.connectors.filter(item => item.enabled))
const personalKeys = computed(() => cards.value.filter(item => isPersonalConnector(item.key))
  .map(item => item.key).sort().join(','))
const selectedCard = computed(() => cards.value.find(card => card.key === selectedKey.value))
function available(card: ConnectorView): boolean {
  return !store.error && connectorAvailable(card, bindings.value[card.key])
}
const visibleCards = computed(() => {
  const query = search.value.trim().toLocaleLowerCase()
  return cards.value.filter(card =>
    (!availableOnly.value || available(card)) && [card.name, card.description, card.key].some(text => text.toLocaleLowerCase().includes(query)),
  )
})

const groups = computed(() => [
  { title: '个人连接', items: visibleCards.value.filter(card => isPersonalConnector(card.key)) },
  { title: '工作空间', items: visibleCards.value.filter(card => !isPersonalConnector(card.key)) },
].filter(group => group.items.length))

function status(card: ConnectorView): string {
  if (store.error) return '待确认'
  if (isPersonalConnector(card.key)) {
    if (bindings.value[card.key] === undefined) return '待确认'
    return bindings.value[card.key] ? '已连接' : '未连接'
  }
  return connectorHealthLabel(card) === '健康' ? '已连接' : connectorHealthLabel(card)
}

function openDetails(card: ConnectorView, bind = false): void {
  bindingFirst.value = bind
  selectedKey.value = card.key
}

function updateBinding(key: string, account: PersonalAccount): void {
  bindingRevision.set(key, (bindingRevision.get(key) ?? 0) + 1)
  bindings.value = { ...bindings.value, [key]: account.bound }
}

function closeConfig(): void {
  selectedKey.value = ''
  bindingFirst.value = false
  if (route.query.connector) void router.replace({ query: { ...route.query, connector: undefined } })
}

async function loadBrowserStatus(): Promise<void> {
  if (!auth.selectedWorkspaceId || browserLoading.value) return
  const version = ++browserRevision
  browserLoading.value = true
  browserStatusError.value = ''
  try {
    const capabilities = await getBrowserCapabilities()
    if (version !== browserRevision) return
    browserCapabilities.value = capabilities
    if (!capabilities.local_enabled) {
      browserDevices.value = null
      return
    }
    const devices = await listBrowserDevices()
    if (version === browserRevision) browserDevices.value = devices
  } catch (reason) {
    if (version === browserRevision) {
      browserDevices.value = null
      browserStatusError.value = reason instanceof Error ? reason.message : '无法读取浏览器状态'
    }
  } finally {
    if (version === browserRevision) browserLoading.value = false
  }
}

watch(() => auth.selectedWorkspaceId, () => {
  // 设备及配对码只针对当前工作空间，忽略上次空间中还未返回的查询。
  browserRevision++
  browserCapabilities.value = null
  browserDevices.value = null
  browserLoading.value = false
  browserStatusError.value = ''
  void loadBrowserStatus()
}, { immediate: true, flush: 'sync' })

watch(() => route.query.connector, key => {
  selectedKey.value = typeof key === 'string' ? key : ''
}, { immediate: true })

watch(() => store.scope, () => {
  bindings.value = {}
  bindingRevision.clear()
  selectedKey.value = typeof route.query.connector === 'string' ? route.query.connector : ''
})

watch([() => store.scope, personalKeys, visibilityRevision], ([scope, keys], _, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  if (!scope || !keys) return
  const requested = keys.split(',')
  const revisions = new Map(bindingRevision)
  void Promise.allSettled(requested.map(getConnector)).then(results => {
    if (!current || scope !== store.scope) return
    const loaded = { ...bindings.value }
    results.forEach((result, index) => {
      const key = requested[index]
      // 本人刚完成的授权更新优先于较早启动的目录检查。
      if (revisions.get(key) !== bindingRevision.get(key)) return
      if (result.status === 'fulfilled' && result.value.personal_account) loaded[key] = result.value.personal_account.bound
      else delete loaded[key]
    })
    bindings.value = loaded
  })
}, { immediate: true })

onMounted(() => {
  document.addEventListener('visibilitychange', refreshVisibleBindings)
  store.acquire()
})
onUnmounted(() => {
  browserRevision++
  document.removeEventListener('visibilitychange', refreshVisibleBindings)
  store.release()
})
</script>

<template>
  <section
    class="connectors"
    :class="{ 'connectors--embedded': embedded }"
    aria-label="连接器"
  >
    <header
      v-if="!embedded"
      class="connectors__heading"
    >
      <h1>连接器</h1>
      <p>连接常用应用，在问答中处理邮件、查找资料和跟进会议。</p>
    </header>

    <div class="connectors__toolbar">
      <label><input
        v-model="availableOnly"
        type="checkbox"
      /> 仅可用</label>
      <h2>全部连接器</h2>
      <input
        v-model="search"
        class="connectors__search"
        type="search"
        aria-label="搜索连接器"
        placeholder="搜索连接器"
      />
      <RouterLink
        class="connectors__directory"
        :to="{ path: '/capabilities', query: { tab: 'tools' } }"
      >工具目录</RouterLink>
      <RouterLink
        v-if="isAdmin"
        class="connectors__directory"
        to="/admin/plugins"
      >插件管理</RouterLink>
    </div>
    <div
      v-if="store.error"
      class="connectors__feedback"
    >
      <p role="alert">
        {{ store.error }}
      </p>
      <button
        type="button"
        class="connectors__text-button"
        @click="store.refresh(true)"
      >
        重新加载
      </button>
    </div>
    <p
      v-if="store.loading"
      class="connectors__empty"
      role="status"
    >
      正在加载连接器…
    </p>
    <div
      v-if="visibleCards.length || browserVisible"
      class="connectors__grid"
    >
      <template
        v-for="group in groups"
        :key="group.title"
      >
        <h2>{{ group.title }}</h2>
        <article
          v-for="card in group.items"
          :key="card.key"
          class="connectors__card"
          :data-connector="card.key"
        >
          <div class="connectors__top">
            <span
              class="connectors__icon"
              aria-hidden="true"
            >{{ card.icon || '⬡' }}</span>
            <button
              v-if="available(card)"
              type="button"
              class="connectors__dot"
              :aria-label="card.name + '已连接，查看详情'"
              title="已连接，查看详情"
              @click="openDetails(card)"
            >
              <i aria-hidden="true" />
            </button>
            <button
              v-else
              type="button"
              class="connectors__action"
              :aria-label="(isPersonalConnector(card.key) ? '添加' : '查看') + card.name"
              @click="openDetails(card, isPersonalConnector(card.key))"
            >
              ＋
            </button>
          </div>
          <button
            type="button"
            class="connectors__main"
            :aria-label="'查看' + card.name + '详情，' + status(card)"
            @click="openDetails(card)"
          >
            <strong>{{ card.name }}</strong>
            <span>{{ card.description }}</span>
          </button>
          <footer class="connectors__footer">
            <span>{{ status(card) }}</span>
            <RouterLink
              v-if="available(card)"
              class="connectors__ask"
              :to="connectorChat(card.key, card.name)"
              :aria-label="'使用' + card.name + '去问问'"
            >去问问 ↗</RouterLink>
          </footer>
        </article>
      </template>
      <h2 v-if="browserVisible">
        浏览器
      </h2>
      <article
        v-if="browserVisible"
        class="connectors__card"
        :data-connector="browserKey"
      >
        <div class="connectors__top">
          <span
            class="connectors__icon connectors__icon--browser"
            aria-hidden="true"
          ><i /></span>
          <button
            type="button"
            class="connectors__browser-action"
            @click="selectedKey = browserKey"
          >
            安装与配对
          </button>
        </div>
        <button
          type="button"
          class="connectors__main"
          @click="selectedKey = browserKey"
        >
          <strong>序列浏览器</strong>
          <span>在问答中用本机扩展或云端浏览器读取网页、填写表单。</span>
        </button>
        <footer class="connectors__footer">
          <span>本机 · {{ browserStatus }}</span>
          <span v-if="browserCapabilities?.cloud_enabled">云端可用</span>
        </footer>
      </article>
    </div>
    <p
      v-else-if="!store.error && !store.loading"
      class="connectors__empty"
    >
      {{ search.trim() || availableOnly ? '没有找到匹配的连接器' : '暂无已启动的连接器' }}
    </p>
    <BrowserConnectorSetup
      v-if="selectedKey === browserKey"
      :key="auth.selectedWorkspaceId"
      :status="browserStatus"
      :cloud-enabled="browserCapabilities?.cloud_enabled"
      :local-enabled="browserCapabilities?.local_enabled"
      :devices="browserDevices"
      :loading="browserLoading"
      :status-error="browserStatusError"
      @close="closeConfig"
      @refresh="loadBrowserStatus"
    />
    <ConnectorConfigDialog
      v-else-if="selectedCard"
      :key="selectedCard.key"
      :connector-key="selectedCard.key"
      member-mode
      :overview-first="!bindingFirst"
      @account-updated="updateBinding(selectedKey, $event)"
      @close="closeConfig"
    />
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;

.connectors {
  max-width: $plugin-content-width;
  margin-inline: auto;
  padding: 1.25rem $plugin-content-gutter 1.75rem;
  color: $ink;

  &--embedded { padding: 0; }

  &__heading {
    margin-block: 0 1.2rem;

    h1 { @include page-title; margin: 0; }
    p { margin: .45rem 0 0; color: $muted; }
  }

  &__main {
    display: grid; flex: 1; align-content: start; gap: .25rem; text-align: left;
    min-width: 0; padding: 0; background: transparent; border: 0; color: inherit; font: inherit;
    overflow-wrap: anywhere;
    span { font-size: .82rem; color: $muted; line-height: 1.5; }
  }
  &__top, &__footer { display: flex; align-items: center; justify-content: space-between; gap: .25rem; flex-wrap: wrap; }
  &__footer { padding-top: .45rem; color: $muted; font-size: .8rem; border-top: 1px solid $line; }
  &__ask { color: $green; text-decoration: none; font-weight: 600; }
  &__dot, &__action { display: grid; place-items: center; width: 32px; height: 32px; padding: 0; border: 0; background: transparent; color: $green; }
  &__action { background: $selection; border-radius: $control-radius; font-size: 20px; }
  &__dot i { width: 9px; height: 9px; border-radius: 50%; background: $log-success; }
  &__text-button { border: 0; background: transparent; color: $green; }
  &__toolbar { display: flex; flex-wrap: wrap; justify-content: flex-start; align-items: center; gap: .65rem; margin-block: 1rem .65rem; }
  &__toolbar h2 { margin: 0 auto 0 0; font-size: 1.1rem; }
  &__directory { color: $green; font-size: 13px; text-decoration: none; padding: 8px; }
  &__search { min-width: 0; width: min(100%, 15rem); min-height: 2.2rem; padding: .35rem .7rem; border: 1px solid $line; border-radius: 24px; background: $paper; color: inherit; font: inherit; }
  &__search::placeholder { color: $muted; }
  &__grid { @include plugin-grid; h2 { grid-column: 1 / -1; margin-top: 14px; font-size: 17px; } }
  &__card {
    @include plugin-card;
    display: grid; grid-template-columns: 36px minmax(0, 1fr) auto; align-items: center;
    background: transparent; border-color: transparent;
    &:hover { background: $surface; }
  }
  &__top { display: contents; }
  &__top > :last-child:not(&__icon) { grid-area: 1 / 3; }
  &__main { grid-area: 1 / 2; }
  &__footer { grid-column: 2 / -1; border: 0; padding: 0; }
  @media (max-width: 820px) { &__grid { grid-template-columns: 1fr; } }
  &__icon { display: grid; place-items: center; width: clamp(24px, 4vw, 36px); height: clamp(24px, 4vw, 36px); border-radius: 12px; font-size: 22px; background: $selection; color: $green; }
  &__icon--browser i { width: 18px; height: 14px; border: 1px solid $green; border-radius: 3px; box-shadow: inset 0 4px $sidebar, inset 0 5px $green; }
  &__browser-action { @include secondary-action; padding: 5px 8px; font-size: 12px; }
  [data-connector="qq_mail"] &__icon { background: #f5e4c9; color: #835a24; }
  [data-connector="ima"] &__icon { background: #e2f0f7; color: #286d9b; }
  [data-connector="tavily_search"] &__icon { background: #f1e8f5; color: #76518e; }
  &__empty { padding-block: 1.3rem; color: $muted; text-align: center; }
  &__feedback { display: flex; align-items: center; flex-wrap: wrap; gap: .65rem; color: #963c2d; }

}
</style>
