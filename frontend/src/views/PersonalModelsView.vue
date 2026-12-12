<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { useAuthStore } from '../stores/auth'
import ModelDefaults from './ModelDefaults.vue'

const auth = useAuthStore()
const route = useRoute()
const admin = computed(() => auth.session?.system_admin === true)
</script>

<template>
  <ModelDefaults
    :key="String(admin) + String(route.query.section)"
    :admin="admin"
    :initial="String(route.query.section ?? '')"
  />
</template>
