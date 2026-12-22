<script lang="ts">
import { ref } from 'vue'

const themeKey = 'sequence.workbench.theme'
const light = ref(false)
try {
  light.value = localStorage.getItem(themeKey) === 'light'
} catch { /* 禁用存储时仍可在当前页面切换。 */ }
function applyTheme(value: boolean) {
  light.value = value
  const theme = value ? 'light' : 'dark'
  document.documentElement.dataset.theme = theme
  try {
    localStorage.setItem(themeKey, theme)
  } catch { /* 无持久化权限时沿用内存状态。 */ }
}
applyTheme(light.value)
</script>

<script setup lang="ts">
const lightMode = light
</script>

<template>
  <button
    class="workspace__theme"
    type="button"
    @click="applyTheme(!lightMode)"
  >
    <svg
      width="16"
      height="16"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      stroke-width="1.6"
      aria-hidden="true"
    >
      <path
        v-if="lightMode"
        d="M20 15A9 9 0 0 1 9 4a9 9 0 1 0 11 11Z"
      />
      <g v-else>
        <circle
          cx="12"
          cy="12"
          r="4"
        />
        <path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5" />
      </g>
    </svg>
    {{ lightMode ? '深色模式' : '浅色模式' }}
  </button>
</template>
