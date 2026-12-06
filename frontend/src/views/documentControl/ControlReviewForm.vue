<script setup lang="ts">
import { computed, ref } from 'vue'
import type { ControlMember } from '../../api/documentControl'

const props = defineProps<{ members: ControlMember[]; busy?: boolean; reassign?: boolean }>()
const emit = defineEmits<{ submit: [reviewerId: string] }>()
const reviewerId = ref('')
const hasOtherMember = computed(() => props.members.length > 0)

function submit(): void {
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
        {{ busy ? '正在提交…' : reassign ? '确认改派' : '提交审批' }}
      </button>
    </div>
  </form>
</template>
