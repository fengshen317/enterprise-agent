<script setup lang="ts">
import { ref, toRaw, watch } from 'vue'
import type { ControlMember, DocumentControlSettings } from '../../api/documentControl'

const props = defineProps<{
  reviewers: ControlMember[]
  members: ControlMember[]
  initial?: DocumentControlSettings | null
  busy?: boolean
}>()
const emit = defineEmits<{ save: [settings: DocumentControlSettings] }>()
const settings = ref<DocumentControlSettings>(emptySettings())
const error = ref('')

function emptySettings(): DocumentControlSettings {
  return {
    publish_mode: 'approval',
    nodes: [{ name: '部门审核', decision_mode: 'all', reviewer_ids: [], due_hours: null }],
    release_mode: 'manual',
    allow_scheduled_release: true,
    require_publisher_distinct: true,
    require_acknowledgment: false,
    auto_release_actor_id: null,
    auto_release_recipient_ids: [],
  }
}

function reset(): void {
  settings.value = props.initial ? structuredClone(toRaw(props.initial)) : emptySettings()
}

// 文件队列刷新会返回新的对象，流程内容未变时保留当前编辑。
watch(() => JSON.stringify(props.initial), reset, { immediate: true })

function setMode(value: 'direct' | 'approval'): void {
  settings.value.publish_mode = value
  if (value === 'direct') {
    settings.value.nodes = []
    settings.value.release_mode = 'manual'
  }
  else if (!settings.value.nodes.length) settings.value.nodes = emptySettings().nodes
}

function addNode(): void {
  if (settings.value.nodes.length >= 8) return
  settings.value.nodes.push({
    name: '审批节点 ' + (settings.value.nodes.length + 1),
    decision_mode: 'all',
    reviewer_ids: [],
    due_hours: null,
  })
}

function removeNode(index: number): void {
  settings.value.nodes.splice(index, 1)
  settings.value.nodes.forEach((node, position) => {
    if (!node.name.trim()) node.name = '审批节点 ' + (position + 1)
  })
}

function save(): void {
  error.value = ''
  if (settings.value.publish_mode === 'approval' && settings.value.nodes.some(node => !node.reviewer_ids.length)) {
    error.value = '每个审批节点至少指定一位审批人。'
    return
  }
  if (settings.value.release_mode === 'after_approval' && settings.value.require_acknowledgment
    && !settings.value.auto_release_recipient_ids?.length) {
    error.value = '自动发布且要求签收时，至少选择一位签收对象。'
    return
  }
  emit('save', structuredClone(toRaw(settings.value)))
}
</script>

<template>
  <section
    class="document-control__panel document-control__settings"
    aria-label="发布与审批设置"
  >
    <h2>发布与审批</h2>
    <p class="document-control__muted">
      模板只影响之后的新送审。已在流转中的文件继续使用送审时固定的流程和审批人。
    </p>
    <form
      class="document-control__approval-settings"
      @submit.prevent="save"
    >
      <fieldset>
        <legend>发布模式</legend>
        <label>
          <input
            type="radio"
            name="publish-mode"
            :checked="settings.publish_mode === 'approval'"
            :disabled="busy"
            @change="setMode('approval')"
          />
          审批后发布
        </label>
        <label>
          <input
            type="radio"
            name="publish-mode"
            :checked="settings.publish_mode === 'direct'"
            :disabled="busy"
            @change="setMode('direct')"
          />
          直接发布
          <small>跳过审批。具有文控员权限的编制人可直接发布，其他编制人提交后由文控员发布。</small>
        </label>
      </fieldset>

      <div
        v-if="settings.publish_mode === 'approval'"
        class="document-control__approval-nodes"
      >
        <article
          v-for="(node, index) in settings.nodes"
          :key="index"
          class="document-control__approval-node"
        >
          <div class="document-control__toolbar">
            <h3>第 {{ index + 1 }} 节点</h3>
            <button
              type="button"
              :disabled="busy || settings.nodes.length <= 1"
              @click="removeNode(index)"
            >
              删除节点
            </button>
          </div>
          <label>
            节点名称
            <input
              v-model.trim="node.name"
              maxlength="100"
              required
              :disabled="busy"
            />
          </label>
          <label>
            审批方式
            <select
              v-model="node.decision_mode"
              :disabled="busy"
            >
              <option value="all">会签 · 全部同意后推进</option>
              <option value="any">或签 · 任一人同意后推进</option>
            </select>
          </label>
          <label>
            审批人
            <select
              v-model="node.reviewer_ids"
              multiple
              size="4"
              :disabled="busy"
              required
            >
              <option
                v-for="member in reviewers"
                :key="member.user_id"
                :value="member.user_id"
              >
                {{ member.display_name }}
              </option>
            </select>
          </label>
          <label>
            处理时限（小时，可选）
            <input
              v-model.number="node.due_hours"
              type="number"
              min="1"
              max="720"
              :disabled="busy"
            />
          </label>
          <p class="document-control__muted">
            超时只提醒，不会自动批准；审批人需能读取该文件，且不能是本轮编制人。
          </p>
        </article>
        <button
          type="button"
          :disabled="busy || settings.nodes.length >= 8"
          @click="addNode"
        >
          添加顺序节点
        </button>
      </div>

      <fieldset>
        <legend>发布与签收规则</legend>
        <label>
          <input
            v-model="settings.require_publisher_distinct"
            type="checkbox"
            :disabled="busy"
          />
          发布人必须与审批人不同
        </label>
        <label>
          <input
            v-model="settings.allow_scheduled_release"
            type="checkbox"
            :disabled="busy"
          />
          允许发布人预约生效时间
        </label>
        <label>
          <input
            v-model="settings.require_acknowledgment"
            type="checkbox"
            :disabled="busy"
          />
          默认要求指定人员签收
        </label>
      </fieldset>
      <fieldset v-if="settings.publish_mode === 'approval'">
        <legend>审批通过后的发布</legend>
        <label>
          <input
            v-model="settings.release_mode"
            type="radio"
            value="manual"
            :disabled="busy"
            @change="settings.auto_release_recipient_ids = []"
          />
          由发布人检查后手动发布
        </label>
        <label>
          <input
            v-model="settings.release_mode"
            type="radio"
            value="after_approval"
            :disabled="busy"
          />
          最后一个审批节点通过后自动生效
        </label>
        <div v-if="settings.release_mode === 'after_approval'">
          <p class="document-control__muted">
            自动发布由当前配置人授权执行。发布人必须有知识库发布权限；流程保存后，送审版本会固定当时的签收名单。
          </p>
          <label
            v-for="member in members"
            :key="member.user_id"
          >
            <input
              v-model="settings.auto_release_recipient_ids"
              type="checkbox"
              :value="member.user_id"
              :disabled="busy"
            />
            {{ member.display_name }}
          </label>
        </div>
      </fieldset>
      <p
        v-if="error"
        class="document-control__error"
        role="alert"
      >
        {{ error }}
      </p>
      <button
        type="submit"
        class="document-control__primary"
        :disabled="busy"
      >
        {{ busy ? '正在保存…' : '保存发布流程' }}
      </button>
    </form>
  </section>
</template>
