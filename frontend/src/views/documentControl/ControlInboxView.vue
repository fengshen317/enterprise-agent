<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import {
  getControlInbox, markControlReminderRead, type ControlInbox, type ReceiptTask, type ReviewTask,
} from '../../api/documentControl'
import { timeLabel } from '../knowledge/knowledgeUi'
import ControlVersion from './ControlVersion.vue'

defineProps<{ embedded?: boolean }>()
const emit = defineEmits<{ updated: [] }>()
const inbox = ref<ControlInbox>({ reviews: [], receipts: [], reminders: [] })
const unread = computed(() => inbox.value.receipts.filter(item => !item.acknowledged_at).length)
const receipts = computed(() => [...inbox.value.receipts].sort((first, second) =>
  Number(!!first.acknowledged_at) - Number(!!second.acknowledged_at)))
const section = ref<'reviews' | 'receipts' | 'reminders'>('reviews')
const review = ref<ReviewTask>()
const receipt = ref<ReceiptTask>()
const loading = ref(false)
const error = ref('')
const notice = ref('')
let alive = true
let loaded = false

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const flow = await getControlInbox()
    if (!alive) return
    inbox.value = flow
    if (!loaded && !flow.reviews.length) {
      if (flow.receipts.length) section.value = 'receipts'
      else if (flow.reminders.length) section.value = 'reminders'
    }
    loaded = true
  } catch (value) {
    if (alive) error.value = value instanceof Error ? value.message : '无法读取我的待办'
  } finally {
    loading.value = false
  }
}

async function openReminder(item: ControlInbox['reminders'][number]): Promise<void> {
  try {
    await markControlReminderRead(item.id)
    review.value = { ...item }
    await load()
  } catch (value) {
    error.value = value instanceof Error ? value.message : '无法打开催办对应的审批'
  }
}

function close(): void {
  review.value = undefined
  receipt.value = undefined
}

function updated(message: string): void {
  close()
  emit('updated')
  notice.value = message
  void load()
}

void load()
onBeforeUnmount(() => { alive = false })
</script>

<template>
  <header class="document-control__heading">
    <div>
      <h1>
        我的待办
      </h1>
      <p>{{ embedded ? '查看当前工作空间分配给你的审批任务和收文。' : '查看分配给你的审批任务和收文。' }}</p>
    </div>
    <button
      type="button"
      :disabled="loading"
      @click="load"
    >
      刷新
    </button>
  </header>
  <div class="document-control__toolbar">
    <div
      class="document-control__segments"
      aria-label="待办类别"
    >
      <button
        type="button"
        :aria-pressed="section === 'reviews'"
        @click="section = 'reviews'"
      >
        待我审批 <span>{{ inbox.reviews.length }}</span>
      </button>
      <button
        type="button"
        :aria-pressed="section === 'reminders'"
        @click="section = 'reminders'"
      >
        审批催办 <span>{{ inbox.reminders.length }}</span>
      </button>
      <button
        type="button"
        :aria-pressed="section === 'receipts'"
        @click="section = 'receipts'"
      >
        我的收文 <span>{{ unread }}</span>
      </button>
    </div>
  </div>
  <p
    v-if="notice"
    class="document-control__notice"
    role="status"
  >
    {{ notice }}
  </p>
  <p
    v-if="error"
    class="document-control__error"
    role="alert"
  >
    {{ error }}
  </p>
  <p
    v-if="loading"
    role="status"
  >
    正在读取待办…
  </p>
  <section
    v-else-if="section === 'reviews'"
    class="document-control__panel"
    aria-label="待我审批"
  >
    <p
      v-if="!inbox.reviews.length"
      class="document-control__empty"
    >
      当前没有待审批的文件。
    </p>
    <ul
      v-else
      class="document-control__inbox-list"
    >
      <li
        v-for="task in inbox.reviews"
        :key="task.document_id"
      >
        <div>
          <strong>{{ task.name }}</strong>
          <p>V{{ task.version_number }} · {{ task.expected_current_id ? '版本修订' : '首版入库' }}</p>
        </div>
        <button
          type="button"
          @click="review = task"
        >
          打开审批
        </button>
      </li>
    </ul>
  </section>
  <section
    v-else-if="section === 'receipts'"
    class="document-control__panel"
    aria-label="我的收文"
  >
    <p
      v-if="!receipts.length"
      class="document-control__empty"
    >
      暂无发放给你的文件。
    </p>
    <ul
      v-else
      class="document-control__inbox-list"
    >
      <li
        v-for="task in receipts"
        :key="task.issue_id"
      >
        <div>
          <strong>{{ task.name }}</strong>
          <p>V{{ task.version_number }} · {{ task.acknowledged_at ? `签收于 ${timeLabel(task.acknowledged_at)}` : '待签收' }}</p>
        </div>
        <button
          type="button"
          @click="receipt = task"
        >
          {{ task.acknowledged_at ? '查看收文' : '查看并签收' }}
        </button>
      </li>
    </ul>
  </section>

  <section
    v-else
    class="document-control__panel"
    aria-label="审批催办"
  >
    <p
      v-if="!inbox.reminders.length"
      class="document-control__empty"
    >
      当前没有未读的审批催办。
    </p>
    <ul
      v-else
      class="document-control__inbox-list"
    >
      <li
        v-for="item in inbox.reminders"
        :key="item.id"
      >
        <div>
          <strong>{{ item.name }}</strong>
          <p>V{{ item.version_number }} · {{ item.sender_name }}：{{ item.reason }} · {{ timeLabel(item.created_at) }}</p>
        </div>
        <button
          type="button"
          @click="openReminder(item)"
        >
          查看审批
        </button>
      </li>
    </ul>
  </section>

  <ControlVersion
    v-if="review || receipt"
    :document-id="(review || receipt)!.document_id"
    :review="review"
    :receipt="receipt"
    @close="close"
    @updated="updated"
  />
</template>
