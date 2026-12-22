<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { listWeChatAccounts, loadEnterpriseBinding, type EnterpriseChannel } from '../../api/channels'
import { useAuthStore } from '../../stores/auth'
import ChannelMark from './ChannelMark.vue'

type Channel = 'wechat' | EnterpriseChannel
interface ChannelState { bound: boolean; configured: boolean; paused?: boolean }
const channels: { key: Channel; name: string; description: string }[] = [
  { key: 'wechat', name: '个人微信', description: '通过微信单聊向智能体提问，并在聊天窗口接收任务结果。' },
  { key: 'qq', name: 'QQ 机器人', description: '添加机器人为好友，在 QQ 私聊中提问并查看回复。' },
  { key: 'feishu', name: '飞书机器人', description: '绑定企业自建应用，在飞书单聊中提问、接收工作台通知。' },
  { key: 'dingtalk', name: '钉钉机器人', description: '连接企业内部机器人，在钉钉单聊中查看回复和定时任务结果。' },
]
const auth = useAuthStore()
const states = ref<Partial<Record<Channel, ChannelState>>>({})
const errors = ref<Partial<Record<Channel, string>>>({})
const revision = ref(0)
watch([() => auth.selectedWorkspaceId, revision], (_scope, _previous, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  states.value = {}
  errors.value = {}
  channels.forEach(async ({ key }) => {
    try {
      let state: ChannelState
      if (key === 'wechat') {
        const accounts = await listWeChatAccounts()
        state = { bound: accounts.length > 0, configured: true, paused: accounts.length > 0 && accounts.every(row => row.status === 'paused') }
      } else {
        const binding = await loadEnterpriseBinding(key)
        state = { bound: binding.bound, configured: binding.app_configured }
      }
      if (current) states.value[key] = state
    } catch (error) {
      if (current) errors.value[key] = error instanceof Error ? error.message : '绑定状态读取失败'
    }
  })
}, { immediate: true })
const search = ref('')
const boundOnly = ref(false)
const filtered = computed(() => channels.filter(item => (!boundOnly.value || states.value[item.key]?.bound) && (item.name + item.description + item.key).toLowerCase().includes(search.value.trim().toLowerCase())))

const groups = computed(() => [
  { name: '个人通讯', items: filtered.value.filter(item => ['wechat', 'qq'].includes(item.key)) },
  { name: '企业协作', items: filtered.value.filter(item => ['feishu', 'dingtalk'].includes(item.key)) },
].filter(group => group.items.length))

function label(key: Channel): string {
  const status = states.value[key]
  if (!status) return errors.value[key] ? '状态读取失败' : '读取中…'
  if (status.paused) return '会话暂停'
  return status.bound ? '已绑定' : status.configured ? '待绑定' : '待管理员配置'
}
function configure(key: Channel): boolean {
  return key !== 'wechat' && auth.session?.system_admin === true && states.value[key]?.configured === false
}
function action(key: Channel): string {
  if (states.value[key]?.bound) return '管理绑定'
  if (configure(key)) return '配置机器人'
  return states.value[key]?.configured ? '连接' : '查看详情'
}
function destination(key: Channel): string {
  return '/channels/' + key + (key === 'wechat' ? '' : configure(key) ? '#configuration' : '#binding')
}
</script>

<template>
  <section class="channel-directory">
    <header>
      <h1>通讯通道</h1><input
        v-model="search"
        type="search"
        aria-label="搜索通道"
        placeholder="搜索通道"
      />
      <label><input
        v-model="boundOnly"
        type="checkbox"
      /> 已绑定</label>
      <p>连接常用聊天应用，在单聊中向智能体提问、接收定时任务结果。</p>
    </header>
    <p v-if="!filtered.length">
      没有匹配的通道
    </p>
    <div
      v-for="group in groups"
      :key="group.name"
      class="channel-directory__grid"
    >
      <h2 class="channel-directory__group">
        {{ group.name }}
      </h2>
      <article
        v-for="channel in group.items"
        :key="channel.key"
        class="channel-directory__tile"
      >
        <div class="channel-directory__top">
          <ChannelMark :channel="channel.key" /><h2>{{ channel.name }}</h2>
          <RouterLink
            :to="destination(channel.key)"
            class="channel-directory__action"
            :class="{ 'channel-directory__action--bound': states[channel.key]?.bound }"
          >
            {{ action(channel.key) }}
          </RouterLink>
        </div>
        <p>{{ channel.description }}</p>
        <div class="channel-directory__footer">
          <span :class="{ 'channel-directory__bound': states[channel.key]?.bound && !states[channel.key]?.paused }">{{ label(channel.key) }}</span>
          <button
            v-if="errors[channel.key]"
            type="button"
            :title="errors[channel.key]"
            @click="revision++"
          >
            重新读取
          </button>
          <RouterLink
            v-else-if="channel.key !== 'wechat' && auth.session?.system_admin && states[channel.key]?.configured"
            :to="'/channels/' + channel.key + '#configuration'"
          >机器人配置</RouterLink>
        </div>
      </article>
    </div>
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.channel-directory {
  max-width: 920px; margin: auto; padding: clamp(24px, 4vw, 52px) clamp(18px, 4.3vw, 58px) 44px;
  h1 { @include page-title; margin: 0; }
  header { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
  &__group { grid-column: 1 / -1; margin-top: 16px; }
  input[type='search'] { margin-left: auto; width: min(100%, 220px); border-radius: 24px; background: $paper; border: 1px solid $line; padding: 9px 14px; }
  header p { width: 100%; margin: 8px 0 24px; color: $muted; }
  &__grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }
  &__tile { display: flex; flex-direction: column; min-width: 0; padding: 14px; border-radius: 12px; &:hover { background: $surface; } }
  &__top, &__footer { display: flex; align-items: center; gap: 10px; }
  &__top svg { flex: none; }
  h2 { font-size: 17px; line-height: 1.4; margin: 0; }
  &__action { margin-left: auto; white-space: nowrap; background: $green; color: $on-green; text-decoration: none; border: 1px solid $green; border-radius: $control-radius; padding: 7px 12px; font-size: 13px; }
  &__action--bound { background: $surface; color: $green; border-color: $line; }
  &__tile p { margin: 5px 0 8px 46px; color: $muted; font-size: 14px; line-height: 1.7; }
  &__footer { margin-top: auto; justify-content: space-between; min-height: 24px; color: $muted; font-size: 12px; }
  &__footer span::before { display: inline-block; content: ''; width: 7px; height: 7px; border-radius: 50%; margin-right: 6px; background: #a1ada2; }
  &__footer span.channel-directory__bound::before { background: #1da562; }
  &__footer button, &__footer a { color: $green; font: inherit; background: transparent; border: 0; text-decoration: underline; }
  @media (max-width: 760px) { &__grid { grid-template-columns: 1fr; gap: 12px; } &__tile { padding: 17px; } }
}
</style>
