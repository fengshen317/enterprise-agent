<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
import { toDataURL } from 'qrcode'
import { ApiError } from '../../api/client'
import {
  cancelQQOnboarding, confirmQQOnboarding, pollQQOnboarding, startQQOnboarding,
  type EnterpriseApp, type QQOnboarding,
} from '../../api/channels'

const props = defineProps<{ app: EnterpriseApp | null }>()
const emit = defineEmits<{ saved: [] }>()
const POLL_INTERVAL_MS = 2000
const QR_WIDTH_PX = 220

const session = ref<QQOnboarding | null>(null)
const qrImage = ref('')
const retryingPoll = ref(false)
const error = ref('')
const busy = ref(false)
const sandbox = ref(props.app?.sandbox ?? false)
let mounted = true
let timer: ReturnType<typeof setTimeout> | undefined

function report(value: unknown): void {
  error.value = value instanceof Error ? value.message : 'QQ 扫码操作失败，请重试'
}

function cancelCurrent(): void {
  clearTimeout(timer)
  const current = session.value
  session.value = null
  retryingPoll.value = false
  qrImage.value = ''
  if (current) void cancelQQOnboarding(current.id).catch(() => {
    // 页面离开后无法重试，后端也会自动清理过期授权。
  })
}

function schedulePoll(id: string): void {
  timer = setTimeout(() => void poll(id), POLL_INTERVAL_MS)
}

async function poll(id: string): Promise<void> {
  try {
    const next = await pollQQOnboarding(id)
    if (!mounted || session.value?.id !== id) return
    retryingPoll.value = false
    session.value = next
    if (next.status === 'waiting') schedulePoll(id)
  } catch (value) {
    if (!mounted || session.value?.id !== id) return
    if (value instanceof ApiError && value.isTimeout) {
      // 查询超时后，手机端仍可完成授权，需要继续查询同一会话。
      retryingPoll.value = true
      schedulePoll(id)
      return
    }
    cancelCurrent()
    report(value)
  }
}

async function start(): Promise<void> {
  if (busy.value) return
  cancelCurrent()
  busy.value = true
  error.value = ''
  try {
    const next = await startQQOnboarding()
    if (!mounted) {
      await cancelQQOnboarding(next.id)
      return
    }
    session.value = next
    if (next.status === 'waiting') {
      try {
        qrImage.value = await toDataURL(next.qr_url, { errorCorrectionLevel: 'M', margin: 2, width: QR_WIDTH_PX })
      } catch {
        error.value = '无法显示二维码，请打开 QQ 授权页或重新获取。'
      }
      if (mounted) schedulePoll(next.id)
    }
  } catch (value) {
    if (mounted) report(value)
  } finally {
    busy.value = false
  }
}

async function confirm(): Promise<void> {
  const current = session.value
  if (busy.value || current?.status !== 'authorized') return
  busy.value = true
  error.value = ''
  try {
    await confirmQQOnboarding(current.id, sandbox.value)
    session.value = null
    if (mounted) emit('saved')
  } catch (value) {
    if (mounted) report(value)
  } finally {
    busy.value = false
  }
}

onBeforeUnmount(() => {
  mounted = false
  cancelCurrent()
})
</script>

<template>
  <div class="qq-onboarding">
    <p v-if="app?.external_app_id">
      当前机器人 App ID {{ app.external_app_id }}
    </p>
    <p
      v-if="error"
      class="qq-onboarding__error"
      role="alert"
    >
      {{ error }}
    </p>
    <div
      v-if="session?.status === 'waiting'"
      class="qq-onboarding__scan"
    >
      <img
        v-if="qrImage"
        :src="qrImage"
        width="220"
        height="220"
        alt="QQ 机器人授权二维码"
      />
      <div class="qq-onboarding__details">
        <p>用手机 QQ 扫码，选择要接入的机器人并确认授权。</p>
        <p
          v-if="retryingPoll"
          role="status"
        >
          状态查询超时，正在自动重试。仍可使用此二维码。
        </p>
        <a
          :href="session.qr_url"
          target="_blank"
          rel="noopener noreferrer"
        >打开 QQ 授权页</a>
      </div>
    </div>
    <template v-else-if="session?.status === 'authorized'">
      <p role="status">
        已授权机器人 App ID {{ session.app_id }}
      </p>
      <p v-if="app?.external_app_id && app.external_app_id !== session.app_id">
        保存后会替换当前机器人，已绑定成员需要重新绑定。
      </p>
      <label class="qq-onboarding__check">
        <input
          v-model="sandbox"
          name="qqQrSandbox"
          type="checkbox"
        />
        使用沙箱环境
      </label>
    </template>
    <p
      v-else-if="session?.status === 'expired' || session?.status === 'failed'"
      role="status"
    >
      {{ session.status === 'expired' ? '二维码已过期，请重新获取。' : 'QQ 授权失败，请重新获取二维码。' }}
    </p>
    <div class="qq-onboarding__actions">
      <button
        v-if="session?.status === 'authorized'"
        type="button"
        :disabled="busy"
        @click="confirm"
      >
        确认接入
      </button>
      <button
        v-else
        type="button"
        :disabled="busy"
        @click="start"
      >
        {{ busy ? '正在获取二维码…' : session ? '重新获取二维码' : '扫码接入 QQ 机器人' }}
      </button>
      <button
        v-if="session?.status === 'waiting' || session?.status === 'authorized'"
        type="button"
        class="qq-onboarding__cancel"
        :disabled="busy"
        @click="cancelCurrent"
      >
        取消
      </button>
    </div>
  </div>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;

.qq-onboarding {
  display: grid;
  gap: 10px;

  &__scan {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 16px;
  }
  &__scan img {
    max-width: 100%;
    height: auto;
    border: 1px solid $line;
    border-radius: $control-radius;
  }
  &__details {
    display: grid;
    gap: 8px;
  }
  &__details a { color: $green; }
  &__check, &__actions {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
  }
  &__actions button {
    padding: 7px 12px;
    border: 1px solid $green;
    border-radius: $control-radius;
    background: $green;
    color: $on-green;
    font-weight: 650;
  }
  &__actions &__cancel {
    border-color: $line;
    background: $surface;
    color: $muted;
  }
  &__error { color: $log-error; }
}
</style>
