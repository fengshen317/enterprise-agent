import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch, type Ref } from 'vue'
import { listConversationWork, listPendingWork, type ChatWork } from '../../api/chatWork'

const refreshIntervalMs = 5_000

function useWorkFeed(
  key: Readonly<Ref<string>>,
  read: () => Promise<ChatWork[]>,
  shouldPoll: (items: ChatWork[]) => boolean,
) {
  const items = shallowRef<ChatWork[]>([])
  const loading = ref(false)
  const error = ref('')
  let request = 0
  let timer: ReturnType<typeof setTimeout> | undefined

  async function refresh(): Promise<void> {
    clearTimeout(timer)
    if (!key.value) return
    const current = ++request
    loading.value = true
    try {
      const result = await read()
      if (current !== request) return
      items.value = result
      error.value = ''
    } catch (value) {
      if (current === request) error.value = value instanceof Error ? value.message : '任务数据暂时无法读取'
    } finally {
      if (current === request) {
        loading.value = false
        if (shouldPoll(items.value)) timer = setTimeout(() => { void refresh() }, refreshIntervalMs)
      }
    }
  }

  function clear(): void {
    // 切换身份和对话后，旧请求的响应不能覆盖当前工作区。
    request++
    clearTimeout(timer)
  }

  watch(key, () => {
    clear()
    items.value = []
    loading.value = false
    error.value = ''
    void refresh()
  }, { immediate: true, flush: 'sync' })

  onBeforeUnmount(clear)
  return { items, loading, error, refresh }
}

export function useChatWork(
  scope: Readonly<Ref<string>>,
  conversationId: Readonly<Ref<string>>,
  active: Readonly<Ref<boolean>>,
) {
  const currentKey = computed(() => scope.value && conversationId.value ? JSON.stringify([scope.value, conversationId.value]) : '')
  const current = useWorkFeed(currentKey, () => listConversationWork(conversationId.value), items => active.value
    || items.some(item => item.status !== 'completed' && item.status !== 'cancelled' && item.status !== 'blocked'))
  const pending = useWorkFeed(scope, listPendingWork, items => active.value || items.length > 0)

  function refresh(): void {
    void current.refresh()
    void pending.refresh()
  }

  onMounted(() => window.addEventListener('focus', refresh))
  onBeforeUnmount(() => window.removeEventListener('focus', refresh))
  return { current, pending, refresh }
}
