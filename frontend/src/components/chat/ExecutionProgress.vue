<script setup lang="ts">
import { computed } from 'vue'
import type { ToolCallStatus } from '../../api/tools'

const props = defineProps<{
  steps: { title: string; status: string }[]
  agents: { id: string; title?: string; role?: string; output?: string; status: ToolCallStatus; error: string | null }[]
}>()
const runningAgents = computed(() => props.agents.filter(agent => agent.status === 'running').length)
const stepLabels: Record<string, string> = { pending: '待处理', in_progress: '进行中', completed: '已完成' }
const roleLabels: Record<string, string> = { analyst: '分析员', reviewer: '复核员' }
const agentLabels: Record<ToolCallStatus, string> = {
  awaiting_approval: '等待审批', running: '执行中', completed: '已完成',
  failed: '失败', cancelled: '已停止', denied: '已拒绝', expired: '已过期',
}

</script>

<template>
  <div
    v-if="steps.length || agents.length"
    class="execution-progress"
  >
    <div class="execution-progress__panel">
      <section
        v-if="steps.length"
        aria-label="工作计划"
      >
        <h3>任务规划</h3>
        <ol class="execution-progress__steps">
          <li
            v-for="(step, index) in steps"
            :key="index"
            class="execution-progress__row"
          >
            <span>{{ step.title }}</span>
            <span
              class="execution-progress__status"
              :data-status="step.status"
            >{{ stepLabels[step.status] ?? step.status }}</span>
          </li>
        </ol>
      </section>
      <section
        v-if="agents.length"
        aria-label="子 Agent 协作"
      >
        <h3>子 Agent 协作 <span v-if="runningAgents">· {{ runningAgents }} 个执行中</span></h3>
        <ul class="execution-progress__agents">
          <li
            v-for="agent in agents"
            :key="agent.id"
          >
            <div class="execution-progress__row">
              <span>{{ agent.title || '子任务' }} <span
                v-if="agent.role && roleLabels[agent.role]"
                class="execution-progress__role"
              >· {{ roleLabels[agent.role] }}</span></span>
              <span
                class="execution-progress__status"
                :data-status="agent.status"
              >{{ agentLabels[agent.status] }}</span>
            </div>
            <details v-if="agent.status === 'completed' && agent.output">
              <summary>查看结果</summary>
              <p class="execution-progress__output">
                {{ agent.output }}
              </p>
            </details>
            <p
              v-if="agent.error"
              class="execution-progress__error"
            >
              {{ agent.error }}
            </p>
          </li>
        </ul>
      </section>
    </div>
  </div>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;

.execution-progress {
  font-size: 12px;
  color: $ink;

  section { margin-block: 12px; }
  h3 { font-size: 14px; font-weight: 600; margin-bottom: 8px; }
  section + section { border-top: 1px solid $line; padding-top: 12px; }
  &__steps, &__agents { padding: 0; margin: 0; list-style: none; }
  &__steps { counter-reset: step; }
  &__steps li {
    &::before {
      counter-increment: step; content: counter(step);
      color: $green; min-width: 1.4em; text-align: center; font-variant-numeric: tabular-nums;
      background: $sidebar; border-radius: 4px;
    }
    > span:first-of-type { flex: 1; }
  }
  li + li { margin-top: 7px; }
  &__row { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; line-height: 1.6; overflow-wrap: anywhere; }
  &__role { color: $muted; white-space: nowrap; }
  &__status {
    color: $muted; flex-shrink: 0;
    &[data-status="running"], &[data-status="in_progress"], &[data-status="completed"] { color: $green; }
    &[data-status="failed"], &[data-status="denied"], &[data-status="expired"] { color: $log-error; }
  }
  summary { color: $green; cursor: pointer; margin-top: 4px; }
  &__output, &__error { margin: 5px 0 0; line-height: 1.65; overflow-wrap: anywhere; }
  &__output { white-space: pre-wrap; }
  &__error { color: $log-error; }

}
</style>
