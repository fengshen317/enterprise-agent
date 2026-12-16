<script setup lang="ts">
import { computed, ref } from 'vue'
import type { ControlMember } from '../../api/documentControl'

const props = defineProps<{
  members: ControlMember[]
  busy?: boolean
  confirming?: boolean
  reassign?: boolean
  configured?: boolean
  publishMode?: 'direct' | 'approval'
}>()
const emit = defineEmits<{ submit: [reviewerId: string] }>()
const reviewerId = ref('')
const hasOtherMember = computed(() => props.members.length > 0)

function submit(): void {
  if (props.configured && !props.reassign) {
    if (!props.busy) emit('submit', '')
    return
  }
  if (!props.busy && hasOtherMember.value && props.members.some(member => member.user_id === reviewerId.value)) {
    emit('submit', reviewerId.value)
  }
}
</script>

<template>
  <form
    class="document-control__form"
    @submit.prevent="submit"
  >
    <template v-if="configured && !reassign">
      <p
        v-if="publishMode === 'direct'"
        class="document-control__muted"
      >
        此库采用直接发布模式。提交后进入待发布，不经过审批节点。
      </p>
      <p
        v-else
        class="document-control__muted"
      >
        此库使用已配置的顺序审批模板。提交时将固定审批节点、审批人及期限；后续模板调整不影响本次流程。
      </p>
      <div class="document-control__actions">
        <button
          type="submit"
          class="document-control__primary"
          :disabled="busy"
        >
          {{ confirming ? '正在核对…' : busy ? '正在提交…' : publishMode === 'direct' ? '提交待发布' : '提交审批' }}
        </button>
      </div>
    </template>
    <template v-else>
      <label>指定审批人
        <select
          v-model="reviewerId"
          required
          :disabled="busy || !hasOtherMember"
        >
          <option
            disabled
            value=""
          >请选择审批人</option>
          <option
            v-for="member in members"
            :key="member.user_id"
            :value="member.user_id"
          >{{ member.display_name }}</option>
        </select>
      </label>
      <p class="document-control__muted">
        {{ hasOtherMember
          ? reassign ? '原审批人已失去审批资格，请选择新的审批人。' : '请选择一位未参与编制且能读取该文件的审批人。'
          : '暂无符合条件的审批人。' }}
      </p>
      <div class="document-control__actions">
        <button
          type="submit"
          class="document-control__primary"
          :disabled="busy || !hasOtherMember || !reviewerId"
        >
          {{ confirming ? '正在核对…' : busy ? '正在提交…' : reassign ? '确认改派' : '提交审批' }}
        </button>
      </div>
    </template>
  </form>
</template>
