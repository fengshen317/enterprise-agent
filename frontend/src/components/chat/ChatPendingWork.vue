<script setup lang="ts">
import { chatWorkStatuses, type ChatWork } from '../../api/chatWork'
import ChatDialog from './ChatDialog.vue'

defineProps<{ tasks: ChatWork[]; loading: boolean; error: string }>()
const emit = defineEmits<{ close: []; refresh: []; select: [task: ChatWork] }>()
</script>

<template>
  <ChatDialog
    title="待处理"
    @close="emit('close')"
  >
    <div class="chat-pending">
      <div
        v-if="error"
        class="chat-pending__feedback"
      >
        <p role="alert">
          {{ error }}
        </p>
        <button
          type="button"
          :disabled="loading"
          @click="emit('refresh')"
        >
          重新读取
        </button>
      </div>
      <p
        v-else-if="!tasks.length"
        class="chat-pending__feedback"
        role="status"
      >
        {{ loading ? '正在读取待处理任务…' : '当前工作空间没有待处理任务。' }}
      </p>
      <ul
        v-if="tasks.length"
        class="chat-pending__list"
      >
        <li
          v-for="task in tasks"
          :key="task.id"
        >
          <RouterLink
            class="chat-pending__link"
            :to="{ path: '/chat/' + encodeURIComponent(task.conversation_id), query: { work: task.id } }"
            @click.left.exact="emit('select', task)"
          >
            <span class="chat-pending__title">
              <strong>{{ task.title }}</strong>
              <small
                v-if="task.reason"
                class="chat-pending__reason"
              >{{ task.reason }}</small>
            </span>
            <span
              class="chat-pending__status"
              :class="'chat-pending__status--' + task.status"
            >{{ chatWorkStatuses[task.status] }}</span>
            <span
              class="chat-pending__arrow"
              aria-hidden="true"
            >›</span>
          </RouterLink>
        </li>
      </ul>
    </div>
  </ChatDialog>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.chat-pending {
  &__feedback { color: $muted; font-size: 13px; overflow-wrap: anywhere; }
  &__feedback p { color: $log-error; }
  &__feedback button { @include secondary-action; }
  &__list { padding: 0; margin: 0; list-style: none; border-top: 1px solid $line; }
  &__link {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto auto;
    align-items: center;
    gap: 8px;
    min-height: 48px;
    padding: 9px 4px;
    border-bottom: 1px solid $line;
    color: $ink;
    text-decoration: none;
    &:hover { background: $hero-glow; }
    &:focus-visible { outline: 2px solid $green; outline-offset: 1px; }
  }
  &__title {
    display: grid;
    gap: 4px;
    min-width: 0;
    font-size: 14px;
    strong { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  }
  &__reason {
    display: -webkit-box;
    overflow: hidden;
    color: $muted;
    overflow-wrap: anywhere;
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 2;
  }
  &__status { color: $log-warning; font-size: 11px; }
  &__status--retryable { color: $log-error; }
  &__arrow { color: $green; font-size: 18px; }
}
</style>
