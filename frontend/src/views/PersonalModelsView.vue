<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '../stores/auth'
import SystemModelSettings from '../components/SystemModelSettings.vue'
import KnowledgeModelSettingsView from './knowledge/KnowledgeModelSettingsView.vue'
import ModelProfilesPanel from './ModelProfilesPanel.vue'

type ModelSection = 'personal' | 'enterprise' | 'embedding' | 'visual'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()
const revision = ref(0)
const profiles = ref<InstanceType<typeof ModelProfilesPanel>>()
const sections = [
  { id: 'personal', label: '我的模型', description: '管理自己的问答模型和默认选择。' },
  { id: 'enterprise', label: '企业语言模型', description: '统一管理问答、智能体和任务使用的企业模型。' },
  { id: 'embedding', label: '向量模型', description: '配置知识库检索使用的向量服务、维度与可用档案。' },
  { id: 'visual', label: '视觉解析模型', description: '配置扫描件和图文混合文档使用的视觉解析服务。' },
] as const
const isSystemAdmin = computed(() => auth.session?.system_admin === true)
const activeSection = computed<ModelSection>(() => {
  const requested = route.query.section
  if (requested === 'personal') return requested
  if (isSystemAdmin.value && (requested === 'enterprise' || requested === 'embedding' || requested === 'visual')) return requested
  return 'personal'
})
const visitedSections = ref<ModelSection[]>([activeSection.value])

watch(activeSection, (section) => {
  // 首次进入时再读取该类配置，切走后保留未提交的表单内容。
  if (!visitedSections.value.includes(section)) visitedSections.value.push(section)
})

function selectSection(section: ModelSection): void {
  if (section !== 'personal' && !isSystemAdmin.value) return
  void router.replace({ path: '/account/models', query: { ...route.query, section } })
}

watch(isSystemAdmin, (allowed) => {
  // 管理员权限变化时，避免留下不可访问的配置页地址。
  if (!allowed && route.query.section !== 'personal') selectSection('personal')
})
</script>

<template>
  <section class="model-center">
    <header class="model-center__heading">
      <p class="model-center__eyebrow">
        系统设置 / 模型
      </p>
      <h1>模型配置</h1>
      <p>在这里管理问答、知识检索与文档解析使用的模型。各类模型按原有生效规则独立保存。</p>
    </header>

    <div class="model-center__layout">
      <nav
        class="model-center__nav"
        aria-label="模型配置分类"
      >
        <p class="model-center__nav-title">
          配置分类
        </p>
        <button
          v-for="section in sections"
          v-show="section.id === 'personal' || isSystemAdmin"
          :key="section.id"
          type="button"
          :aria-current="activeSection === section.id ? 'page' : undefined"
          @click="selectSection(section.id)"
        >
          <span>{{ section.label }}</span>
          <span aria-hidden="true">›</span>
        </button>
        <p
          v-if="!isSystemAdmin"
          class="model-center__nav-help"
        >
          企业和知识库模型由系统管理员维护。
        </p>
      </nav>

      <div class="model-center__content">
        <header class="model-center__section-heading">
          <div>
            <p class="model-center__section-index">
              {{ isSystemAdmin ? `0${sections.findIndex(item => item.id === activeSection) + 1} / 04` : '01 / 01' }}
            </p>
            <h2>{{ sections.find(item => item.id === activeSection)?.label }}</h2>
            <p>{{ sections.find(item => item.id === activeSection)?.description }}</p>
          </div>
          <button
            v-if="activeSection === 'personal'"
            class="model-center__add"
            type="button"
            @click="profiles?.open()"
          >
            ＋ 添加模型
          </button>
        </header>

        <section
          v-if="visitedSections.includes('personal')"
          v-show="activeSection === 'personal'"
          aria-label="我的模型"
        >
          <ModelProfilesPanel
            ref="profiles"
            external-add
            id-prefix="personal-"
            personal
            :disabled="false"
            :revision="revision"
          />
        </section>
        <section
          v-if="isSystemAdmin && visitedSections.includes('enterprise')"
          v-show="activeSection === 'enterprise'"
          aria-label="企业语言模型"
        >
          <SystemModelSettings @updated="revision++" />
        </section>
        <section
          v-if="isSystemAdmin && visitedSections.includes('embedding')"
          v-show="activeSection === 'embedding'"
          aria-label="向量模型"
        >
          <KnowledgeModelSettingsView
            embedded
            mode="embedding"
          />
        </section>
        <section
          v-if="isSystemAdmin && visitedSections.includes('visual')"
          v-show="activeSection === 'visual'"
          aria-label="视觉解析模型"
        >
          <KnowledgeModelSettingsView
            embedded
            mode="visual"
          />
        </section>
      </div>
    </div>
  </section>
</template>

<style scoped lang="scss">
@use '../styles/variables' as *;

.model-center {
  @include page-frame;
  max-width: 1520px;
  margin: 0 auto;
  color: $ink;

  &__heading { margin-bottom: 32px; }
  &__eyebrow, &__section-index { color: $green; font-size: 12px; font-weight: 700; letter-spacing: .08em; }
  h1 { @include page-title; margin: 8px 0 10px; }
  p { margin: 0; color: $muted; line-height: 1.6; }
  &__layout { display: grid; grid-template-columns: 220px minmax(0, 1fr); gap: clamp(24px, 3vw, 48px); align-items: start; }
  &__nav { position: sticky; top: 24px; display: grid; gap: 4px; padding: 8px; border: 1px solid $line; border-radius: $panel-radius; background: $surface; }
  &__nav-title { padding: 10px 12px; font-size: 12px; font-weight: 700; }
  &__nav button { display: flex; align-items: center; justify-content: space-between; gap: 12px; width: 100%; padding: 11px 12px; border: 0; border-radius: $control-radius; background: transparent; color: $ink; font: inherit; text-align: left; cursor: pointer; }
  &__nav button:hover, &__nav button[aria-current='page'] { background: $sidebar; color: $green; }
  &__nav button[aria-current='page'] { font-weight: 700; }
  &__nav-help { padding: 8px 12px; font-size: 12px; }
  &__content { min-width: 0; }
  &__section-heading { display: flex; align-items: flex-end; justify-content: space-between; gap: 16px; margin-bottom: 22px; padding-bottom: 19px; border-bottom: 1px solid $line; }
  &__section-heading h2 { margin: 5px 0 6px; font-size: clamp(23px, 2.4vw, 30px); line-height: 1.2; }
  &__section-index { color: $green !important; }
  &__add { flex: none; padding: 10px 15px; border: 0; border-radius: $control-radius; background: $green; color: $on-green; font: inherit; cursor: pointer; }
  &__add:hover { filter: brightness(.94); }
  button:focus-visible { outline: 2px solid $green; outline-offset: 2px; }

  @media (max-width: 760px) {
    padding: 24px 16px;
    &__layout { grid-template-columns: minmax(0, 1fr); gap: 20px; }
    &__nav { position: static; display: flex; overflow-x: auto; }
    &__nav-title, &__nav-help { display: none; }
    &__nav button { width: auto; flex: none; white-space: nowrap; }
    &__nav button span:last-child { display: none; }
    &__section-heading { align-items: flex-start; }
  }
}
</style>
