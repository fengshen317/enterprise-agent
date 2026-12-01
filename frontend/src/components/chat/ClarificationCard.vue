<script setup lang="ts">
import { computed, ref } from 'vue'
import { clarificationTextLimit, type Clarification, type ClarificationAnswer } from '../../api/chat'

const props = defineProps<{ question: Clarification; disabled?: boolean }>()
const emit = defineEmits<{ answer: [value: ClarificationAnswer] }>()
const selected = ref<string[]>([])
const note = ref('')
const ready = computed(() => props.question.status === 'pending' && !props.disabled
  && (selected.value.length > 0 || !!note.value.trim()))

function select(option: string, checked: boolean): void {
  if (!checked) {
    selected.value = selected.value.filter(item => item !== option)
    return
  }
  const exclusive = props.question.exclusive_options ?? []
  if (props.question.mode === 'single' || exclusive.includes(option)) selected.value = [option]
  else selected.value = props.question.options.filter(item =>
    !exclusive.includes(item) && (item === option || selected.value.includes(item)))
}

function answer(): void {
  if (ready.value) emit('answer', { question_id: props.question.id, selected_options: [...selected.value], text: note.value.trim() })
}
</script>

<template>
  <section
    class="clarification"
    :class="{ 'clarification--answered': question.status === 'answered' }"
    :aria-labelledby="'clarification-' + question.id"
  >
    <h3 :id="'clarification-' + question.id">
      {{ question.question }}
      <span
        v-if="question.status === 'answered'"
        class="clarification__confirmed"
      >已确认</span>
    </h3>
    <form
      v-if="question.status === 'pending'"
      @submit.prevent="answer"
    >
      <p v-if="question.reason">
        {{ question.reason }}
      </p>
      <fieldset
        v-if="question.mode !== 'text'"
        :disabled="disabled"
      >
        <legend>{{ question.mode === 'multiple' ? '可多选，也可以直接填写' : '可单选，也可以直接填写' }}</legend>
        <label
          v-for="option in question.options"
          :key="option"
          class="clarification__option"
        >
          <input
            :type="question.mode === 'single' ? 'radio' : 'checkbox'"
            :name="'choice-' + question.id"
            :checked="selected.includes(option)"
            @change="select(option, ($event.target as HTMLInputElement).checked)"
          />
          {{ option }}
        </label>
        <button
          v-if="question.mode === 'single' && selected.length"
          type="button"
          class="clarification__clear"
          @click="selected = []"
        >
          清除选择
        </button>
      </fieldset>
      <label class="clarification__note">
        {{ question.mode === 'text' ? '你的回答' : '补充说明' }}
        <textarea
          v-model="note"
          :disabled="disabled"
          :maxlength="clarificationTextLimit"
          rows="2"
        />
      </label>
      <button
        type="submit"
        :disabled="!ready"
      >
        提交并继续
      </button>
    </form>
    <div
      v-else-if="question.status === 'answered'"
      class="clarification__summary"
    >
      <span
        v-for="option in question.selected_options"
        :key="option"
        class="clarification__selected"
      >✓ {{ option }}</span>
      <p v-if="question.answer_text">
        {{ question.selected_options.length ? '补充：' : '' }}{{ question.answer_text }}
      </p>
    </div>
    <p v-else>
      已结束询问
    </p>
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;
.clarification {
  margin: 12px 0; padding: 16px; border: 1px solid $line; border-radius: $panel-radius;
  background: $surface; color: $ink; overflow-wrap: anywhere;
  h3 { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; margin: 0; font-size: 15px; }
  form { display: grid; gap: 12px; margin-top: 10px; }
  p, legend, &__note { color: $muted; font-size: 13px; line-height: 1.6; }
  p { margin: 0; }
  fieldset { display: grid; gap: 4px; margin: 0; padding: 0; border: 0; }
  legend { margin-bottom: 4px; }
  &__option { display: flex; align-items: baseline; gap: 8px; padding: 4px 0; font-size: 14px; cursor: pointer; }
  input { accent-color: $green; }
  &__note { display: grid; gap: 4px; }
  textarea { resize: vertical; min-height: 3em; padding: 8px; border: 1px solid $line; border-radius: $control-radius; color: $ink; font: inherit; }
  button { justify-self: start; padding: 7px 14px; border: 0; border-radius: $control-radius; color: $on-green; background: $green; }
  button:disabled { opacity: .55; }
  .clarification__clear { padding: 2px 0; background: transparent; color: $green; font-size: 12px; }
  &--answered { max-width: 680px; background: $sidebar; }
  &__summary { display: flex; gap: 8px; align-items: baseline; flex-wrap: wrap; margin-top: 10px; white-space: pre-wrap; }
  &__selected, &__confirmed { padding: 2px 7px; border-radius: $control-radius; color: $green; background: $selection; }
  &__selected { font-size: 13px; }
  &__confirmed { flex: none; font-size: 12px; font-weight: 500; }
}
</style>
