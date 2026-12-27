import { computed, onBeforeUnmount, reactive, watch, type Ref } from 'vue'
import type { Message } from '../../api/chat'
import type { MemoryChoice, MemoryEntry, MemoryReference } from '../../api/chatMemory'

interface MemoryPanel {
  proposal?: string
  command?: boolean
  refs?: MemoryReference[]
  skipped?: Message['memory_skipped']
}

const noticeDuration = 6000

export function useChatMemory(scope: Ref<string>, input: Ref<string>, clearDraft: () => void) {
  const state = reactive<{ panel?: MemoryPanel; choice?: MemoryChoice; notice: string }>({ notice: '' })
  const caption = computed(() => state.choice?.enabled === false ? '本次不用记忆'
    : '本次排除 ' + (state.choice?.excluded_ids?.length ?? 0) + ' 条记忆')
  let original = ''
  let timer: ReturnType<typeof setTimeout> | undefined

  function close() {
    state.panel = undefined
    original = ''
  }
  function open(panel: MemoryPanel = {}) {
    state.notice = ''
    state.panel = panel
  }
  function propose(): boolean {
    const text = input.value.trim()
    const proposal = text.replace(/^(?:请(?:你)?|麻烦(?:你)?)?(?:帮我)?记住(?:一下)?[\s，,：:]*/u, '')
    if (!proposal || proposal === text || /[?？]$|[吗呢]。?$/u.test(text)) return false
    original = input.value
    open({ command: true, proposal })
    return true
  }
  function saved(item: MemoryEntry, enabled: boolean) {
    if (state.panel?.command && original === input.value) clearDraft()
    close()
    state.notice = '已保存' + (item.project_id ? '项目记忆' : '个人记忆') + (enabled ? '' : '，当前已关闭使用')
    clearTimeout(timer)
    timer = setTimeout(() => { state.notice = '' }, noticeDuration)
  }
  function choose(choice?: MemoryChoice) {
    state.choice = choice
    close()
  }
  // 只在面板中持有编辑内容和临时选择，切换用户、空间、项目或对话时立即清空。
  watch(scope, () => {
    choose()
    state.notice = ''
  }, { flush: 'sync' })
  onBeforeUnmount(() => clearTimeout(timer))
  return { state, caption, open, close, propose, saved, choose }
}
