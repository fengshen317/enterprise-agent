<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import ChatDialog from '../components/chat/ChatDialog.vue'
import CronBuilder from '../components/CronBuilder.vue'
import { useAuthStore } from '../stores/auth'
import { createConversation, listConversations, type Conversation } from '../api/chat'
import {
  createSchedule, deleteSchedule, getSchedule, listSchedules, runScheduleNow, scheduleCalendars,
  updateSchedule, updateScheduleEnabled, updateScheduleWeChatPush, type Schedule, type ScheduleInput,
} from '../api/schedules'

const pageSize = 20
const excerptLength = 120

const route = useRoute()
const auth = useAuthStore()
const items = ref<Schedule[]>([])
const conversations = ref<Conversation[]>([])
const loading = ref(false)
const saving = ref(false)
const creatingConversation = ref(false)
const rowBusy = ref('')
const error = ref('')
const notice = ref('')
const showForm = ref(false)
const editingId = ref('')
const form = ref<ScheduleInput>(blankForm())
const editor = ref<HTMLFormElement>()
const page = ref(0)
const hasNextPage = ref(false)
let alive = true
let revision = 0

const selectedSchedule = computed(() => typeof route.query.schedule === 'string' ? route.query.schedule : '')
const activeConversations = computed(() => conversations.value.filter(item => item.status === 'active'))

const pushChoices = [
  { id: 'ilink', label: '微信' },
  { id: 'feishu', label: '飞书' },
  { id: 'dingtalk', label: '钉钉' },
  { id: 'qq', label: 'QQ' },
]

function generationLabel(item: Schedule): string {
  if (item.generation_error === 'HTTP_402') return '生成失败 · 模型计费受限'
  const states: Record<string, string> = {
    pending: '等待生成', running: '生成中', completed: '已生成', failed: '生成失败', cancelled: '已取消',
  }
  return states[item.generation_status ?? ''] ?? '暂无生成记录'
}

function deliveryLabels(item: Schedule): string[] {
  const states: Record<string, string> = {
    sent: item.generation_status === 'failed' ? '失败通知已发送' : '已发送',
    outside_window: '超过 24 小时未互动', no_inbound: '暂无会话', rate_limited: '发送受限',
    failed: '发送失败', skipped: '已跳过', send_failed: '发送失败',
  }
  return pushChoices.flatMap(({ id, label }) => {
    const result = item.deliveries?.[id]
    if (!result && !item.push_channels?.includes(id) && !(id === 'ilink' && item.push_to_wechat)) return []
    const status = result ? (states[result] ?? '未发送 · ' + result) : '暂无投递记录'
    return [label + ' ' + status]
  })
}

function channelSummary(item: Schedule): string {
  const names = pushChoices.filter(choice => item.push_channels?.includes(choice.id)).map(choice => choice.label)
  if (!names.length && item.push_to_wechat) return '微信'
  return names.length ? names.join('、') : '不推送'
}

function blankForm(): ScheduleInput {
  return { name: '', prompt: '', conversation_id: '', cron_expression: '0 9 * * *', timezone: 'Asia/Shanghai',
    calendar_mode: 'all_days', enabled: true, push_to_wechat: false, push_channels: [] }
}

function resetForm(): void {
  form.value = { ...blankForm(), conversation_id: activeConversations.value[0]?.id ?? '' }
  editingId.value = ''
}

function startCreate(): void {
  if (editingId.value) { cancelEdit(); return }
  showForm.value = !showForm.value
  if (showForm.value) resetForm()
}

function startEdit(item: Schedule): void {
  form.value = {
    name: item.name,
    prompt: item.prompt,
    conversation_id: item.conversation_id,
    cron_expression: item.cron_expression,
    timezone: item.timezone,
    calendar_mode: item.calendar_mode,
    revision: item.revision,
    enabled: item.enabled,
    push_to_wechat: item.push_to_wechat,
    push_channels: item.push_channels?.length ? [...item.push_channels] : (item.push_to_wechat ? ['ilink'] : []),
  }
  editingId.value = item.id
  showForm.value = true
  void nextTick(() => editor.value?.scrollIntoView?.({ block: 'start' }))
}

function cancelEdit(): void {
  resetForm()
  notice.value = ''; error.value = ''
  showForm.value = false
}

function handleError(value: unknown): void {
  error.value = value instanceof Error ? value.message : '操作失败，请重试'
}

let resultTimer: ReturnType<typeof setTimeout> | undefined

function watchResults(rows: Schedule[], attempts = 30): void {
  clearTimeout(resultTimer)
  const pending = rows.some(item => item.generation_status === 'running' || item.generation_status === 'pending'
    || (item.last_run_id && item.last_run_at && Date.now() - Date.parse(item.last_run_at) < 120000
      && item.push_channels?.some(id => !item.deliveries?.[id])))
  if (!attempts || !pending) return
  const token = revision
  resultTimer = setTimeout(async () => {
    if (!alive || token !== revision) return
    try {
      const fresh = selectedSchedule.value
        ? [await getSchedule(selectedSchedule.value)]
        : await listSchedules(page.value * pageSize, pageSize)
      if (alive && token === revision) {
        items.value = fresh
        watchResults(fresh, attempts - 1)
      }
    } catch { /* 短暂断网时保留已显示的结果，允许手动刷新。 */ }
  }, 3000)
}

async function load(targetPage = page.value): Promise<void> {
  const token = ++revision
  loading.value = true; error.value = ''
  try {
    const [schedules, list] = await Promise.all([
      selectedSchedule.value ? getSchedule(selectedSchedule.value).then(item => [item]) : listSchedules(targetPage * pageSize, pageSize + 1),
      listConversations(),
    ])
    if (!alive || token !== revision) return
    if (!schedules.length && targetPage > 0) {
      await load(targetPage - 1)
      return
    }
    items.value = schedules.slice(0, pageSize)
    watchResults(items.value)
    hasNextPage.value = schedules.length > pageSize
    page.value = targetPage
    conversations.value = list
    if (!form.value.conversation_id) form.value.conversation_id = activeConversations.value[0]?.id ?? ''
  } catch (value) { if (alive && token === revision) handleError(value) }
  finally { if (alive && token === revision) loading.value = false }
}

async function createConversationForSchedule(): Promise<void> {
  if (creatingConversation.value || saving.value) return
  creatingConversation.value = true; error.value = ''; notice.value = ''
  try {
    const conversation = await createConversation()
    if (!alive) return
    conversations.value = [conversation, ...conversations.value.filter(item => item.id !== conversation.id)]
    form.value.conversation_id = conversation.id
    notice.value = '已新建对话并固定；首次触发后标题会更新为定时问题。'
  } catch (value) { if (alive) handleError(value) }
  finally { creatingConversation.value = false }
}

async function submit(): Promise<void> {
  if (saving.value) return
  if (!form.value.name.trim() || !form.value.prompt.trim() || !form.value.conversation_id || !form.value.cron_expression.trim()) {
    error.value = '请填写名称、定时问题、固定对话和 Cron 表达式'
    return
  }
  saving.value = true; error.value = ''; notice.value = ''
  try {
    const channels = form.value.push_channels ?? []
    const input = { ...form.value, push_channels: channels, push_to_wechat: channels.includes('ilink') }
    if (editingId.value) await updateSchedule(editingId.value, input)
    else await createSchedule(input)
    if (!alive) return
    notice.value = editingId.value ? '定时任务已更新。' : '定时任务已创建。'
    showForm.value = false
    resetForm()
    await load()
  } catch (value) { if (alive) handleError(value) }
  finally { saving.value = false }
}

async function toggle(item: Schedule): Promise<void> {
  if (rowBusy.value) return
  rowBusy.value = item.id; error.value = ''; notice.value = ''
  try {
    await updateScheduleEnabled(item.id, !item.enabled)
    if (!alive) return
    notice.value = item.enabled ? '定时任务已停用。' : '定时任务已启用。'
    await load()
  } catch (value) { if (alive) handleError(value) }
  finally { rowBusy.value = '' }
}

async function toggleWeChatPush(item: Schedule): Promise<void> {
  if (rowBusy.value) return
  rowBusy.value = item.id; error.value = ''; notice.value = ''
  try {
    await updateScheduleWeChatPush(item.id, !item.push_to_wechat)
    if (!alive) return
    notice.value = item.push_to_wechat ? '已关闭微信推送。' : '已开启微信推送。'
    await load()
  } catch (value) { if (alive) handleError(value) }
  finally { rowBusy.value = '' }
}

async function runNow(item: Schedule): Promise<void> {
  if (rowBusy.value) return
  rowBusy.value = item.id; error.value = ''; notice.value = ''
  try {
    const snapshot = await runScheduleNow(item.id)
    if (!alive) return
    notice.value = '已触发一次运行，结果会写入「' + item.conversation_title + '」。运行状态：' + snapshot.run.status
    await load()
  } catch (value) { if (alive) handleError(value) }
  finally { rowBusy.value = '' }
}

async function remove(item: Schedule): Promise<void> {
  if (rowBusy.value) return
  rowBusy.value = item.id; error.value = ''; notice.value = ''
  try {
    await deleteSchedule(item.id)
    if (!alive) return
    notice.value = '定时任务已删除，已有对话和运行记录保留。'
    if (editingId.value === item.id) cancelEdit()
    await load()
  } catch (value) { if (alive) handleError(value) }
  finally { rowBusy.value = '' }
}

function planLabel(expression: string): string {
  const match = /^([0-9]{1,2}) ([0-9]{1,2}) [*] [*] ([*]|1-5|1,2,3,4,5)$/.exec(expression)
  if (!match) return expression
  const frequency = match[3] === '*' ? '每天' : '周一至周五'
  return frequency + ' ' + match[2]!.padStart(2, '0') + ':' + match[1]!.padStart(2, '0')
}

function timeLabel(value: string | null, timezone: string): string {
  return value ? new Date(value).toLocaleString('zh-CN', {
    timeZone: timezone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
  }) : '—'
}

function statusLabel(value: string | null): string {
  return value === 'started' ? '已触发' : value === 'skipped' ? '已跳过' : '尚未触发'
}

function excerpt(prompt: string): string {
  const clean = prompt.trim().replace(/\s+/g, ' ')
  return clean.length > excerptLength ? clean.slice(0, excerptLength) + '…' : clean
}

watch(selectedSchedule, () => {
  items.value = []
  page.value = 0
  hasNextPage.value = false
  cancelEdit()
  void load()
}, { immediate: true })
onBeforeUnmount(() => { alive = false; revision++; clearTimeout(resultTimer) })
</script>

<template>
  <section
    class="schedules"
    :data-sequence-account="auth.session?.user.username"
  >
    <header class="schedules__heading">
      <div>
        <h1>定时任务</h1><p class="schedules__description">
          按设定时间运行 Agent，并把结果写入指定对话。
        </p>
      </div>
      <button
        class="schedules__primary"
        type="button"
        :disabled="saving"
        @click="startCreate"
      >
        ＋ 新建定时任务
      </button>
    </header>
    <p
      v-if="error && !showForm"
      class="schedules__error"
      role="alert"
    >
      {{ error }}
    </p>
    <p
      v-if="notice && !showForm"
      class="schedules__notice"
      role="status"
    >
      {{ notice }}
    </p>
    <ChatDialog
      v-if="showForm"
      :title="editingId ? '编辑定时任务' : '新建定时任务'"
      wide
      @close="!saving && !creatingConversation && cancelEdit()"
    >
      <p
        v-if="error || notice"
        :class="error ? 'schedules__error' : 'schedules__notice'"
        role="status"
      >
        {{ error || notice }}
      </p>
      <form
        ref="editor"
        class="schedules__form"
        @submit.prevent="submit"
      >
        <div class="schedules__fields">
          <label>名称<input
            v-model="form.name"
            name="scheduleName"
            maxlength="100"
            required
            :disabled="saving"
            placeholder="例如：每日晨报"
          /></label>
          <div class="schedules__field">
            <label for="schedule-conversation">固定对话</label>
            <div class="schedules__conversation">
              <select
                id="schedule-conversation"
                v-model="form.conversation_id"
                name="scheduleConversation"
                required
                :disabled="saving || !activeConversations.length"
              >
                <option
                  value=""
                  disabled
                >
                  选择对话
                </option>
                <option
                  v-for="item in activeConversations"
                  :key="item.id"
                  :value="item.id"
                >
                  {{ item.title }}
                </option>
              </select><button
                type="button"
                class="schedules__new-conversation"
                :disabled="saving || creatingConversation"
                @click="createConversationForSchedule"
              >
                {{ creatingConversation ? '新建中…' : '＋ 新建对话' }}
              </button>
            </div>
          </div>
        </div>
        <div class="schedules__cron">
          <span class="schedules__cron-label">执行时间</span>
          <CronBuilder v-model="form.cron_expression" />
          <div class="schedules__fields">
            <label>时区<input
              v-model="form.timezone"
              name="scheduleTimezone"
              maxlength="64"
              list="schedule-timezones"
              required
              :disabled="saving"
            /></label>
            <label>日期筛选<select
              v-model="form.calendar_mode"
              name="scheduleCalendar"
              :disabled="saving"
            >
              <option
                v-for="(label, mode) in scheduleCalendars"
                :key="mode"
                :value="mode"
              >{{ label }}</option>
            </select></label>
          </div>
          <p
            v-if="form.calendar_mode === 'cn_workday'"
            class="schedules__hint"
          >
            按北京时间跳过放假日；调休上班日仍须匹配执行时间。要包含周末调休，频率请选择每天。
          </p>
          <p
            v-else-if="form.calendar_mode === 'cn_a_share'"
            class="schedules__hint"
          >
            按北京时间跳过周末和沪深交易所公告的休市日。待下一年休市公告补齐后，自动恢复计算。
          </p>
        </div>
        <label class="schedules__prompt">任务指令<textarea
          v-model="form.prompt"
          name="schedulePrompt"
          rows="4"
          maxlength="20000"
          required
          :disabled="saving"
          placeholder="到期后自动提交给 Agent 的问题或目标"
        /></label>
        <label class="schedules__check"><input
          v-model="form.enabled"
          name="scheduleEnabled"
          type="checkbox"
          :disabled="saving"
        />启用自动触发</label>
        <fieldset class="schedules__channels">
          <legend>结果推送</legend>
          <label
            v-for="choice in pushChoices"
            :key="choice.id"
            class="schedules__check"
          ><input
            v-model="form.push_channels"
            :value="choice.id"
            type="checkbox"
            :disabled="saving"
          />{{ choice.label }}</label>
        </fieldset>
        <p class="schedules__hint">
          不勾选表示只留在网页。微信受 24 小时窗口限制；飞书可主动推送；钉钉需要先打开过单聊；QQ 主动消息需要好友且允许接收。
        </p>
        <div class="schedules__actions">
          <button
            class="schedules__primary"
            type="submit"
            :disabled="saving || !activeConversations.length"
          >
            {{ saving ? '保存中…' : editingId ? '保存修改' : '保存定时任务' }}
          </button>
          <button
            type="button"
            :disabled="saving"
            @click="cancelEdit"
          >
            取消
          </button>
        </div>
        <p
          v-if="!activeConversations.length"
          class="schedules__hint"
        >
          当前没有可用对话，请先在问答工作台创建对话。
        </p>
      </form>
    </ChatDialog>
    <section
      class="schedules__card"
      aria-label="定时任务列表"
    >
      <div class="schedules__toolbar">
        <span>{{ selectedSchedule ? '所选定时任务' : '我的定时任务' }} <strong v-if="!loading && !error">{{ items.length }}</strong></span>
        <RouterLink
          v-if="selectedSchedule"
          to="/schedules"
        >
          查看全部任务
        </RouterLink>
        <button
          type="button"
          :disabled="loading"
          @click="load()"
        >
          刷新
        </button>
      </div>
      <div
        v-if="items.length"
        class="schedules__columns"
      >
        <span>任务名称</span><span>执行计划</span><span>状态</span><span>操作</span>
      </div>
      <div
        class="schedules__results"
        :aria-busy="loading"
        :data-sequence-read-table="!loading && !error ? '名称,状态' : undefined"
      >
        <article
          v-for="item in items"
          :key="item.id"
          class="schedules__item"
          data-sequence-read-row
        >
          <div class="schedules__item-main">
            <div class="schedules__identity">
              <div class="schedules__item-heading">
                <h3 data-sequence-read-column="名称">
                  {{ item.name }}
                </h3>
              </div>
              <p
                v-if="!selectedSchedule"
                class="schedules__excerpt"
              >
                {{ excerpt(item.prompt) }}
              </p>
              <div
                v-if="item.last_run_id"
                class="schedules__outcome"
              >
                <strong>{{ generationLabel(item) }}</strong>
                <span
                  v-for="label in deliveryLabels(item)"
                  :key="label"
                >{{ label }}</span>
              </div>
            </div>
            <dl class="schedules__timing">
              <div>
                <dt>{{ planLabel(item.cron_expression) }}</dt>
                <dd v-if="item.calendar_waiting_year">
                  等待 {{ item.calendar_waiting_year }} 年日历
                </dd>
                <dd v-else-if="!item.enabled || !item.next_run_at">
                  暂无下次计划
                </dd>
                <dd v-else>
                  {{ Date.parse(item.next_run_at) < Date.now() ? '已过期' : '下次' }} {{ timeLabel(item.next_run_at, item.timezone) }}
                </dd>
              </div>
            </dl>
            <span
              class="schedules__state"
              data-sequence-read-column="状态"
              :class="{
                'schedules__state--on': item.enabled && !item.calendar_waiting_year,
                'schedules__state--waiting': item.calendar_waiting_year,
              }"
            >
              {{ item.calendar_waiting_year ? '等待日历' : item.enabled ? '已启用' : '已停用' }}
            </span>
            <button
              type="button"
              class="schedules__toggle"
              :disabled="!!rowBusy"
              @click="toggle(item)"
            >
              {{ item.enabled ? '暂停' : '启用' }}
            </button>
          </div>
          <details
            class="schedules__details"
            :open="selectedSchedule === item.id"
          >
            <summary>任务详情</summary>
            <div class="schedules__item-footer">
              <RouterLink
                class="schedules__conversation-link"
                :to="'/chat/' + item.conversation_id"
              >
                {{ item.conversation_title || '打开固定对话' }} ↗
              </RouterLink>
              <div class="schedules__row-actions">
                <button
                  type="button"
                  :disabled="!!rowBusy"
                  @click="runNow(item)"
                >
                  {{ rowBusy === item.id ? '处理中…' : '运行一次' }}
                </button><button
                  type="button"
                  :disabled="!!rowBusy"
                  @click="startEdit(item)"
                >
                  编辑
                </button><button
                  type="button"
                  :disabled="!!rowBusy"
                  @click="toggleWeChatPush(item)"
                >
                  {{ item.push_to_wechat ? '关闭微信推送' : '推送到微信' }}
                </button><button
                  type="button"
                  :disabled="!!rowBusy"
                  @click="remove(item)"
                >
                  删除
                </button>
              </div>
            </div>

            <dl class="schedules__details-grid">
              <div><dt>Cron / 时区</dt><dd><code>{{ item.cron_expression }}</code> · {{ item.timezone }}</dd></div>
              <div>
                <dt>最近触发</dt>
                <dd>
                  {{ statusLabel(item.last_status) }}
                  <template v-if="item.last_run_at">
                    · {{ timeLabel(item.last_run_at, item.timezone) }}
                  </template>
                  <template v-if="item.last_error_code">
                    · {{ item.last_error_code }}
                  </template>
                </dd>
              </div>
              <div><dt>日期筛选</dt><dd>{{ scheduleCalendars[item.calendar_mode] }}</dd></div>
              <div v-if="item.generation_model">
                <dt>最近运行模型</dt>
                <dd>{{ item.generation_model }} {{ item.generation_error }}</dd>
              </div>
              <div><dt>结果推送</dt><dd>{{ channelSummary(item) }}</dd></div>
            </dl>
            <h4>任务指令</h4>
            <p class="schedules__full-prompt">
              {{ item.prompt }}
            </p>
          </details>
        </article>
        <p
          v-if="!items.length && !error"
          class="schedules__empty"
        >
          {{ loading ? '正在读取定时任务…' : selectedSchedule ? '当前空间找不到此任务。' : '还没有定时任务。' }}
        </p>
      </div>
      <div
        v-if="!selectedSchedule && (page || hasNextPage)"
        class="schedules__pagination"
        aria-label="定时任务分页"
      >
        <button
          type="button"
          :disabled="!page || loading || !!rowBusy"
          @click="load(page - 1)"
        >
          上一页
        </button>
        <span>第 {{ page + 1 }} 页</span>
        <button
          type="button"
          :disabled="!hasNextPage || loading || !!rowBusy"
          @click="load(page + 1)"
        >
          下一页
        </button>
      </div>
    </section>
    <datalist id="schedule-timezones">
      <option value="Asia/Shanghai" /><option value="UTC" /><option value="Asia/Tokyo" /><option value="Europe/London" /><option value="America/New_York" />
    </datalist>
  </section>
</template>

<style scoped lang="scss">
@use '../styles/variables' as *;

.schedules {
  @include directory-page;

  &__heading, &__toolbar, &__item-heading, &__item-footer, &__pagination {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
  }

  &__heading {
    margin-bottom: 28px;

    h1 { @include page-title; }
  }

  &__description { margin: 8px 0 0; color: $muted; font-size: 14px; line-height: 1.6; }

  button {
    min-height: 34px;
    padding: 6px 12px;
    border: 1px solid $line;
    border-radius: 24px;
    background: $surface;
    color: $green;
    font: inherit;
    font-size: 13px;
    white-space: nowrap;

    &:enabled:hover { background: $paper; border-color: $green; }
    &:disabled { opacity: .55; }
  }

  button.schedules__primary {
    min-height: 40px;
    padding-inline: 16px;
    border-color: $green;
    background: $green;
    color: $on-green;

    font-weight: 650;
    &:enabled:hover { background: $green-hover; }
  }

  &__form { scroll-margin-top: 20px; }
  :deep(.chat-dialog--wide) { width: min(680px, calc(100vw - 28px)); }
  &__fields input, &__fields select { min-width: 0; }
  &__form :deep(.cron-builder) { border: 0; padding: 0; }
  &__form :deep(.cron-builder__modes button) { border-radius: 20px; font-size: 13px; }

  &__fields {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 14px 20px;

    input, select { display: block; width: 100%; margin-top: 6px; }
  }

  &__field { min-width: 0; }
  &__fields label, &__prompt, &__cron-label, &__check { color: $green; font-size: 13px; font-weight: 600; }
  &__conversation { display: flex; align-items: flex-end; gap: 8px; }
  &__conversation select { flex: 1; min-width: 0; }
  &__cron { margin: 20px 0; }
  &__cron-label { display: block; margin-bottom: 8px; }
  &__cron &__fields { margin-top: 14px; }

  input, select, textarea {
    border: 1px solid $line;
    border-radius: 6px;
    padding: 9px 10px;
    background: $surface;
    color: $ink;
    font: inherit;
    font-size: 13px;
  }

  :is(input, select, textarea, button, summary, a):focus-visible { outline: 2px solid $green; outline-offset: 2px; }
  textarea { display: block; width: 100%; min-height: 112px; margin-top: 6px; resize: vertical; line-height: 1.65; }
  &__check { display: flex; align-items: center; width: fit-content; gap: 8px; margin-top: 14px; }
  &__channels {
    display: flex; flex-wrap: wrap; gap: 8px 20px;
    margin: 16px 0 0; padding: 0; border: 0;
    legend { font-size: 13px; font-weight: 600; padding: 0; }
    label { margin-top: 6px; }
  }
  &__check input { margin: 0; accent-color: $green; }
  &__hint { margin: 8px 0 0; color: $muted; font-size: 12px; line-height: 1.6; }
  &__toggle { align-self: center; justify-self: end; }
  &__actions { display: flex; flex-direction: row-reverse; gap: 10px; margin-top: 18px; }

  &__toolbar {
    padding: 12px 0;
    border-bottom: 1px solid $line;
    border-radius: $panel-radius $panel-radius 0 0;
    background: transparent;
    font-size: 14px;

    strong { margin-left: 5px; color: $muted; font-size: 12px; }
    a { margin-left: auto; }
  }

  &__item { padding: 22px 0; border-bottom: 1px solid $line; }

  &__columns { color: $muted; font-size: 13px; padding-block: 14px; border-bottom: 1px solid $line; }
  &__columns, &__item-main {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(175px, .8fr) 80px 56px;
    align-items: center;
    gap: 18px 24px;
  }

  &__item-heading {
    justify-content: flex-start;
    flex-wrap: wrap;
    gap: 6px 10px;

    h3 { margin: 0; font-size: 16px; overflow-wrap: anywhere; }
  }

  &__outcome {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 14px;
    margin-top: 8px;
    font-size: 12px;
    line-height: 1.6;
    span { color: $muted; }
  }

  &__excerpt {
    display: -webkit-box;
    overflow: hidden;
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 1;
    margin: 7px 0 0;
    color: $muted;
    font-size: 13px;
    line-height: 1.5;
    overflow-wrap: anywhere;
  }

  &__state {
    padding: 3px 7px;
    border-radius: 20px;
    background: $paper;
    color: $muted;
    font-size: 11px;
    white-space: nowrap;

    &--on { background: $log-success-bg; color: $log-success; }
    &--waiting { background: $log-warning-bg; color: $log-warning; }
  }

  &__timing, &__details-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 10px;
    margin: 0;

    dt { margin-bottom: 5px; color: $muted; font-size: 12px; }
    dd { margin: 0; font-size: 13px; line-height: 1.55; overflow-wrap: anywhere; }
  }

  &__timing {
    font-variant-numeric: tabular-nums;
    grid-template-columns: 1fr;
    overflow-wrap: anywhere;
    dt { font-size: 14px; color: $ink; }
    dd { color: $muted; }
  }
  &__state { justify-self: start; }
  &__item-footer { padding-top: 13px; }
  &__conversation-link {
    min-width: 0;
    overflow: hidden;
    color: $green;
    font-size: 13px;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  &__row-actions {
    display: flex;
    flex: 0 0 auto;
    flex-wrap: wrap;
    gap: 6px;

    button:first-child { background: $paper; font-weight: 600; }
    button:last-child { color: $log-error; }
  }

  &__details {
    margin-top: 12px;
    font-size: 13px;

    summary { width: fit-content; cursor: pointer; color: $green; }
    h4 { margin: 12px 0 6px; font-size: 13px; }
  }

  &__details-grid { margin-top: 10px; padding: 12px; border-radius: 6px; background: $paper; }
  &__full-prompt { margin: 0; max-height: 320px; overflow: auto; line-height: 1.7; white-space: pre-wrap; overflow-wrap: anywhere; }
  &__pagination { justify-content: flex-end; padding: 12px 20px; border-top: 1px solid $line; font-size: 13px; }
  &__error, &__notice { padding: 12px 16px; border-radius: 6px; font-size: 13px; line-height: 1.6; }
  &__error { background: $log-error-bg; color: $log-error; }
  &__notice { background: $selection; color: $green; }
  &__empty { padding: 24px; color: $muted; font-size: 13px; }
}

@media (max-width: 835px) {
  .schedules {
    &__columns { display: none; }
    &__item-main { grid-template-columns: minmax(0, 1fr) auto auto; gap: 12px; }
    &__timing { grid-column: 1 / -1; grid-row: 2; }
    &__timing > div { display: flex; flex-wrap: wrap; gap: 8px; }
    &__item-footer { flex-direction: column; align-items: flex-start; }
    &__row-actions, &__conversation-link { max-width: 100%; }
  }
}

@media (max-width: 600px) {
  .schedules {
    padding-block: 24px;
    &__fields, &__details-grid { grid-template-columns: minmax(0, 1fr); }
    &__heading { align-items: flex-start; flex-direction: column; margin-bottom: 18px; }

  }
}
</style>
