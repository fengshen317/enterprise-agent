<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
import { createBrowserPairing, type BrowserDevice, type BrowserPairing } from '../../api/browser'
import ChatDialog from '../../components/chat/ChatDialog.vue'
import { browserError } from '../../components/chat/useCloudBrowserPreview'

const props = defineProps<{
  status: string
  cloudEnabled?: boolean
  localEnabled?: boolean
  devices: BrowserDevice[] | null
  loading: boolean
  statusError: string
}>()
const emit = defineEmits<{ close: []; refresh: [] }>()
const origin = window.location.origin
const pairing = ref<BrowserPairing | null>(null)
const pairingBusy = ref(false)
const pairingError = ref('')
let alive = true

function timeLabel(stamp: string): string {
  const date = new Date(stamp)
  return Number.isNaN(date.getTime()) ? stamp : date.toLocaleString('zh-CN')
}

async function pair(): Promise<void> {
  if (!props.localEnabled || pairingBusy.value) return
  pairingBusy.value = true
  pairingError.value = ''
  try {
    const value = await createBrowserPairing()
    if (alive) pairing.value = value
  } catch (reason) {
    if (alive) pairingError.value = browserError(reason)
  } finally {
    if (alive) pairingBusy.value = false
  }
}

onBeforeUnmount(() => { alive = false })
</script>

<template>
  <ChatDialog
    title="序列浏览器"
    @close="emit('close')"
  >
    <div class="browser-setup">
      <dl class="browser-setup__status">
        <div><dt>本机扩展</dt><dd>{{ status }}</dd></div>
        <div>
          <dt>云端浏览器</dt>
          <dd>{{ cloudEnabled ? '可用' : cloudEnabled === false ? '未启用' : '待确认' }}</dd>
        </div>
      </dl>
      <section class="browser-setup__section">
        <h3>安装本机扩展</h3>
        <ol>
          <li>
            <a
              href="/downloads/sequence-browser-extension.zip"
              download="sequence-browser-extension.zip"
            >下载 Chrome / Edge 扩展</a>并解压到本地。
          </li>
          <li>在浏览器地址栏打开 <code>chrome://extensions</code> 或 <code>edge://extensions</code>，启用开发者模式。</li>
          <li>选择「加载已解压的扩展程序」，打开包含 <code>manifest.json</code> 的文件夹。</li>
        </ol>
      </section>
      <section class="browser-setup__section">
        <h3>配对到当前工作空间</h3>
        <p>打开「序列浏览器扩展」，将下列地址填入 Sequence 服务地址，再输入一次性配对码。</p>
        <code class="browser-setup__origin">{{ origin }}</code>
        <div class="browser-setup__actions">
          <button
            type="button"
            :disabled="!localEnabled || pairingBusy"
            @click="pair"
          >
            {{ pairingBusy ? '正在生成…' : '生成配对码' }}
          </button>
          <div
            v-if="pairing"
            class="browser-setup__code"
            role="status"
          >
            <code>{{ pairing.code }}</code>
            <small>有效至 {{ timeLabel(pairing.expires_at) }}</small>
          </div>
        </div>
        <p
          v-if="pairingError"
          class="browser-setup__error"
          role="alert"
        >
          {{ pairingError }}
        </p>
      </section>
      <section class="browser-setup__section">
        <div class="browser-setup__device-heading">
          <h3>已配对设备</h3>
          <button
            type="button"
            :disabled="loading"
            @click="emit('refresh')"
          >
            {{ loading ? '正在检查…' : '刷新设备' }}
          </button>
        </div>
        <p
          v-if="statusError"
          class="browser-setup__error"
          role="alert"
        >
          {{ statusError }}
        </p>
        <ul
          v-if="devices?.length"
          class="browser-setup__devices"
        >
          <li
            v-for="device in devices"
            :key="device.id"
          >
            <strong>{{ device.name }}</strong>
            <span>已配对 · 有效至 {{ timeLabel(device.expires_at) }}</span>
          </li>
        </ul>
        <p v-else-if="devices && !loading && !statusError">
          暂无配对设备。在扩展中完成配对后点击刷新。
        </p>
      </section>
    </div>
  </ChatDialog>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;

.browser-setup {
  display: grid;
  gap: 15px;
  color: $ink;
  font-size: 13px;
  line-height: 1.65;
  overflow-wrap: anywhere;

  &__status { display: flex; flex-wrap: wrap; gap: 8px 20px; margin: 0; padding: 8px 10px; background: $sidebar; border-radius: $control-radius; }
  &__status div { display: flex; gap: 8px; }
  &__status dt, p { color: $muted; }
  &__status dd { margin: 0; color: $green; font-weight: 650; }
  &__section { display: grid; justify-items: start; gap: 6px; }
  &__section + &__section { padding-top: 13px; border-top: 1px solid $line; }
  h3, p, ol { margin: 0; }
  h3 { font-size: 14px; }
  ol { padding-inline-start: 1.35em; }
  ol li + li { margin-top: 4px; }
  a { color: $green; font-weight: 650; }
  code { font: 12px $log-mono; }
  &__origin, &__code code { padding: 5px 8px; border-radius: $control-radius; background: $selection; color: $green; user-select: all; }
  &__code code { font-weight: 650; }
  &__actions, &__code, &__device-heading { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
  &__device-heading { justify-content: space-between; width: 100%; }
  &__actions button, &__device-heading button { @include secondary-action; }
  &__error { color: $log-error; }
  &__devices { padding: 0; margin: 0; width: 100%; list-style: none; }
  &__devices li { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 4px 12px; padding: 8px 0; border-bottom: 1px solid $line; }
  &__devices span { color: $muted; font-size: 12px; }
  :is(button, a):focus-visible { outline: 2px solid $green; outline-offset: 2px; }
}
</style>
