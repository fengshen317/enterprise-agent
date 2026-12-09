<script setup lang="ts">
import { onMounted, ref } from 'vue'
import {
  getKnowledgeVisualSettings,
  saveKnowledgeVisualSettings,
  testKnowledgeVisualSettings,
  type KnowledgeVisualProfile,
} from '../../api/knowledgeModel'

const profile = ref<KnowledgeVisualProfile>({ url: '', model: 'PP-OCRv5_mobile', revision: '1', enabled: true })
const source = ref('unset')
const profiles = ref<{
  id: string
  profile: KnowledgeVisualProfile
  source: 'deployment' | 'saved'
  reference_count?: number
}[]>([])
const activeProfileId = ref('')
const selectedProfileId = ref('')
const busy = ref(false)
const message = ref('')
const error = ref('')

async function refresh(): Promise<void> {
  const result = await getKnowledgeVisualSettings()
  source.value = result.source
  profiles.value = result.profiles ?? []
  activeProfileId.value = result.active_profile_id ?? ''
  selectedProfileId.value = activeProfileId.value
  if (result.profile) profile.value = { ...result.profile }
}

async function run(action: 'test' | 'save'): Promise<void> {
  busy.value = true
  message.value = ''
  error.value = ''
  try {
    if (action === 'test') {
      const result = await testKnowledgeVisualSettings(profile.value)
      message.value = `${result.message}，耗时 ${result.latency_ms} ms`
    } else {
      const result = await saveKnowledgeVisualSettings(profile.value)
      source.value = result.source
      profiles.value = result.profiles ?? []
      activeProfileId.value = result.active_profile_id ?? ''
      selectedProfileId.value = activeProfileId.value
      message.value = '已保存，新领取的解析任务会使用此配置；已开始任务不受影响。'
    }
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '视觉解析配置操作失败'
  } finally {
    busy.value = false
  }
}

function selectProfile(event: Event): void {
  const id = (event.target as HTMLSelectElement).value
  const selected = profiles.value.find(item => item.id === id)
  if (!selected) return
  profile.value = { ...selected.profile }
  source.value = selected.source
}

onMounted(() => { void refresh().catch((cause: unknown) => { error.value = cause instanceof Error ? cause.message : '读取配置失败' }) })
</script>

<template>
  <section
    class="knowledge-visual-profile"
    aria-labelledby="visual-profile-title"
  >
    <header>
      <div>
        <h2 id="visual-profile-title">
          视觉解析模型
        </h2>
        <p>供知识库扫描 PDF 和图文混排页面识别使用。新配置只影响之后领取的解析任务。</p>
      </div>
      <span>{{ source === 'saved' ? '后台配置' : source === 'deployment' ? '部署配置' : '未配置' }}</span>
    </header>
    <label
      v-if="profiles.length"
    >已有档案
      <select
        v-model="selectedProfileId"
        :disabled="busy"
        @change="selectProfile"
      >
        <option
          v-for="item in profiles"
          :key="item.id"
          :value="item.id"
        >{{ item.profile.model }} · 修订 {{ item.profile.revision }} · 已绑定 {{ item.reference_count ?? 0 }} 个库 · {{ item.source === 'deployment' ? '部署配置' : '已保存' }}</option>
      </select>
    </label>
    <p v-if="selectedProfileId && selectedProfileId !== activeProfileId">
      当前选择尚未生效；点击“验证并保存”后会切换为系统默认档案。
    </p>
    <form @submit.prevent="run('save')">
      <label>服务地址<input
        v-model.trim="profile.url"
        type="url"
        placeholder="http://vision-service:38650/parse"
        required
      /></label>
      <div class="knowledge-visual-profile__row">
        <label>模型名称<input
          v-model.trim="profile.model"
          required
        /></label>
        <label>配置修订<input
          v-model.trim="profile.revision"
          required
        /></label>
      </div>
      <label class="knowledge-visual-profile__enabled"><input
        v-model="profile.enabled"
        type="checkbox"
      />启用视觉解析</label>
      <p
        v-if="message"
        role="status"
      >
        {{ message }}
      </p>
      <p
        v-if="error"
        role="alert"
      >
        {{ error }}
      </p>
      <div class="knowledge-visual-profile__actions">
        <button
          type="button"
          :disabled="busy"
          @click="run('test')"
        >
          {{ busy ? '正在处理…' : '测试连接' }}
        </button>
        <button
          type="submit"
          :disabled="busy"
        >
          验证并保存
        </button>
      </div>
    </form>
  </section>
</template>

<style scoped lang="scss">
.knowledge-visual-profile { margin: 1rem 0; padding: 1.25rem; border: 1px solid #d7e3d8; border-radius: 16px; background: #fff; }
.knowledge-visual-profile header, .knowledge-visual-profile__row, .knowledge-visual-profile__actions { display: flex; gap: 1rem; align-items: center; justify-content: space-between; }
.knowledge-visual-profile h2 { margin: 0; font-size: 1.1rem; }
.knowledge-visual-profile p { color: #63756b; }
.knowledge-visual-profile form { display: grid; gap: .9rem; max-width: 760px; margin-top: 1rem; }
.knowledge-visual-profile label { display: grid; gap: .35rem; color: #315b49; }
.knowledge-visual-profile input:not([type='checkbox']) { min-height: 42px; padding: .55rem .75rem; border: 1px solid #ccd9cf; border-radius: 8px; }
.knowledge-visual-profile__row > label { flex: 1; }
.knowledge-visual-profile__enabled { display: flex !important; align-items: center; }
.knowledge-visual-profile__actions { justify-content: flex-start; }
.knowledge-visual-profile button { padding: .6rem 1rem; border: 1px solid #adc5b3; border-radius: 8px; background: #f7faf6; color: #164c37; cursor: pointer; }
@media (max-width: 640px) { .knowledge-visual-profile__row { align-items: stretch; flex-direction: column; } }
</style>
