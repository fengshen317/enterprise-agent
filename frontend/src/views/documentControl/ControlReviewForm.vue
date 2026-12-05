<script setup lang="ts">
import { computed, ref } from 'vue'
import type { ControlMember } from '../../api/documentControl'

const props = defineProps<{ members: ControlMember[]; busy?: boolean }>()
const emit = defineEmits<{ submit: [reviewerId: string] }>()
const reviewerId = ref('')
const hasOtherMember = computed(() => props.members.length >= 2)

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
      {{ hasOtherMember ? '请选择一位未上传此版本的成员。' : '当前空间暂无其他可用审批人。' }}
    </p>
    <div class="document-control__actions">
      <button
        type="submit"
        class="document-control__primary"
        :disabled="busy || !hasOtherMember || !reviewerId"
      >
        {{ busy ? '正在提交…' : '提交审批' }}
      </button>
    </div>
  </form>
</template>
