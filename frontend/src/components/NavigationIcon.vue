<script setup lang="ts">
const paths = {
  chat: 'M4 4h16v12H9l-5 4z M8 9h8',
  knowledge: 'M3 5q5-2 9 1 4-3 9-1v14q-5-2-9 1-4-3-9-1z M12 6v14',
  documentControl: 'M3 7h7l2 2h9v11H3z M3 7V4h7l2 3h7v2 M9 14l2 2 4-4',
  materials: 'M6 3h8l4 4v14H6z M14 3v5h4 M9 12h6 M9 16h5',
  schedules: 'M4 5h16v15H4z M8 3v4 M16 3v4 M4 10h16 M9 14h4',
  capabilities: 'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  channels: 'M3 4h13v10H8l-4 3v-3H3z M18 8h3v12l-4-3h-6',
  admin: 'M12 2l8 3v6c0 5-4 8-8 11-4-3-8-6-8-11V5z M8.5 11.5l2.5 2.5 4.5-5',
  models: 'M12 3l9 5-9 5-9-5z M3 12l9 5 9-5 M3 16l9 5 9-5',
  menu: 'M4 6h16 M4 12h16 M4 18h16',
} as const
defineProps<{ icon: keyof typeof paths }>()
</script>

<template>
  <svg
    aria-hidden="true"
    width="19"
    height="19"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.6"
    stroke-linecap="round"
    stroke-linejoin="round"
  >
    <path :d="paths[icon]" />
  </svg>
</template>
