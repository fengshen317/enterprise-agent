<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { authoringAction, connectorWriteAction } from './authoringTools'
import { decideApproval, type Approval } from '../../api/approvals'

const props = defineProps<{ approval: Approval; runId: string }>()
const emit = defineEmits<{ decided: [approval: Approval] }>()
const busy = ref(false)
const error = ref('')
const now = ref(Date.now())
const clock = setInterval(() => { now.value = Date.now() }, 1000)
const remaining = computed(() => Math.max(0, Math.ceil((Date.parse(props.approval.expires_at) - now.value) / 1000)))
const connectorAction = computed(() => connectorWriteAction(props.approval.tool_name))
const mailAction = computed(() => Boolean(connectorAction.value) && props.approval.tool_name.startsWith('qq_mail__'))
const imaAction = computed(() => Boolean(connectorAction.value) && props.approval.tool_name.startsWith('ima__'))
const preview = computed(() => {
  const args = props.approval.args_preview
  // 旧审批只有微信开关，新审批用渠道列表展示同一设置。
  return Object.entries(args).filter(([key, value]) =>
    value !== null && value !== '' && (key !== 'push_to_wechat' || !('push_channels' in args)))
})
const fieldLabels: Record<string, string> = {
  summary: '操作', effect: '影响', name: '名称', key: '标识', description: '说明', visibility: '可见范围',
  version: '版本', skill_id: '技能 ID', schedule_id: '任务 ID', tool_keys: '工具', skill_ids: '绑定技能',
  knowledge_scope: '知识库范围', cron: 'Cron 表达式', cron_expression: 'Cron 表达式', timezone: '时区',
  preview: '内容预览', calendar_mode: '日期规则', prompt: '任务指令',
  enabled: '启用任务', push_to_wechat: '微信推送', skills: '绑定技能及版本', content_md: '技能正文',
  push_channels: '推送渠道',
  instructions: 'Agent 指令', allow_planning: '允许规划', allow_delegation: '允许委派',
}
const connectorFieldLabels: Record<string, string> = {
  meeting_id: '会议 ID', meeting_code: '会议号', sub_meeting_id: '子会议 ID',
  start: '开始时间', end: '结束时间',
  sender: '发件人', to: '收件人', cc: '抄送', body: '邮件正文',
}
function fieldLabel(key: string): string {
  if (imaAction.value) {
    const imaLabels: Record<string, string> = {
      title: '笔记标题', content_md: '笔记正文', note_excerpt: '原笔记摘录',
      knowledge_base: '目标知识库', folder_path: '目标目录',
    }
    if (imaLabels[key]) return imaLabels[key]
  }
  if (connectorAction.value) {
    if (key === 'subject') return mailAction.value ? '邮件主题' : '会议主题'
    return connectorFieldLabels[key] ?? fieldLabels[key] ?? key
  }
  return fieldLabels[key] ?? key
}
function isChange(value: unknown): value is { before: unknown; after: unknown } {
  return typeof value === 'object' && value !== null && 'before' in value && 'after' in value
}
const pushChannelLabels: Record<string, string> = { ilink: '微信', feishu: '飞书', dingtalk: '钉钉', qq: 'QQ' }
function previewText(key: string, value: unknown): string {
  if (key === 'visibility' && value === 'private') return '仅自己可见'
  if (key === 'knowledge_scope' && typeof value === 'object' && value !== null && 'mode' in value) {
    if (value.mode === 'all_readable') return '全部可读知识库'
    if (value.mode === 'selected' && 'kb_ids' in value && Array.isArray(value.kb_ids)
      && value.kb_ids.every(id => typeof id === 'string')) return value.kb_ids.join('、') || '无'
  }
  if (Array.isArray(value) && value.every(item => typeof item === 'string')) {
    if (key === 'push_channels') return value.map(item => pushChannelLabels[item] ?? item).join('、') || '不推送'
    return value.join('、') || '无'
  }
  if (typeof value === 'boolean') return value ? '是' : '否'
  if (typeof value === 'object') return JSON.stringify(value, null, 2)
  return String(value)
}
const risks: Record<string, string> = { write: '写入操作', delete: '删除操作', external: '外发操作' }
async function decide(decision: 'approve' | 'reject'): Promise<void> {
  if (busy.value || props.approval.status !== 'pending' || !remaining.value) return
  busy.value = true; error.value = ''
  try { emit('decided', await decideApproval(props.runId, props.approval.id, decision)) }
  catch (value) { error.value = value instanceof Error ? value.message : '审批失败，请重试' }
  finally { busy.value = false }
}
onBeforeUnmount(() => clearInterval(clock))
</script>

<template>
  <section
    class="approval"
    role="alertdialog"
    aria-label="写操作审批"
  >
    <header class="approval__head">
      <div>
        <span class="approval__eyebrow">APPROVAL REQUIRED</span>
        <h3>需要你的批准</h3>
      </div>
      <span class="approval__risk">{{ risks[approval.risk_level] ?? '高风险操作' }}</span>
    </header>
    <p class="approval__tool">
      Agent 请求执行「{{ connectorAction ?? authoringAction(approval.tool_name) ?? approval.tool_name }}」
    </p>
    <dl class="approval__preview">
      <template
        v-for="[key, value] in preview"
        :key="key"
      >
        <dt>{{ fieldLabel(key) }}</dt>
        <dd
          v-if="isChange(value)"
          class="approval__change"
        >
          <span><small>修改前</small>{{ previewText(key, value.before) }}</span>
          <span><small>修改后</small>{{ previewText(key, value.after) }}</span>
        </dd>
        <dd
          v-else-if="typeof value === 'string' && ((mailAction && key === 'body')
            || (imaAction && ['content_md', 'note_excerpt'].includes(key)))"
          class="approval__body"
          tabindex="0"
          v-text="value"
        />
        <dd v-else>
          {{ previewText(key, value) }}
        </dd>
      </template>
    </dl>
    <p class="approval__hint">
      批准后立即执行并写入审计；{{ remaining }} 秒后自动过期。
    </p>
    <p
      v-if="error"
      class="approval__error"
      role="alert"
    >
      {{ error }}
    </p>
    <div class="approval__actions">
      <button
        type="button"
        class="approval__approve"
        :disabled="busy || approval.status !== 'pending' || !remaining"
        @click="decide('approve')"
      >
        {{ busy ? '正在提交…' : '批准并执行' }}
      </button>
      <button
        type="button"
        class="approval__reject"
        :disabled="busy || approval.status !== 'pending' || !remaining"
        @click="decide('reject')"
      >
        拒绝
      </button>
    </div>
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.approval {
  border: 1px solid #e0c9a8; background: #fcf7ec; border-radius: 8px; padding: 14px 16px; margin-bottom: 10px;
  &__head { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; h3 { font-size: 14px; margin-top: 5px; color: #684b28; } }
  &__eyebrow { font-size: 9px; letter-spacing: 1.4px; color: #a07a45; }
  &__risk { border: 1px solid #d9b98b; color: #7d5a2e; border-radius: 20px; padding: 4px 9px; font-size: 10px; white-space: nowrap; }
  &__tool { margin: 10px 0 8px; font-size: 12px; color: #5f4a2e; }
  &__preview { overflow-y: auto; max-height: 40vh; display: grid; grid-template-columns: 86px minmax(0, 1fr); gap: 6px 10px; margin: 0; font-size: 11px; line-height: 1.7; dt { color: #9b7a50; } dd { white-space: pre-wrap; margin: 0; overflow-wrap: anywhere; color: #57432b; } }
  &__preview &__body { max-block-size: 12rem; overflow: auto; white-space: break-spaces; }
  &__change { display: grid; gap: 6px; span { padding: 5px 8px; background: #fff8ec; } small { display: block; color: #8b6731; } }
  &__hint { color: #9a7b54; font-size: 10px; margin: 10px 0; }
  &__error { color: #8b493c; font-size: 11px; margin: 8px 0; }
  &__actions { display: flex; gap: 9px; }
  &__approve, &__reject { border: 0; border-radius: 5px; padding: 8px 14px; font-size: 12px; }
  &__approve { background: #6a4e2c; color: #fff8eb; }
  &__reject { background: #f1e6d4; color: #7a5b32; }
  button:disabled { opacity: .55; }
}
</style>
