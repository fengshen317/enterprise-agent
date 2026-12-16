<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import ControlCatalog from './ControlCatalog.vue'
import ControlInboxView from './ControlInboxView.vue'
import ControlledLibrary from './ControlledLibrary.vue'

const route = useRoute()
const kbId = computed(() => String(route.params.kbId ?? ''))
const inInbox = computed(() => route.name === 'document-control-inbox')
</script>

<template>
  <section
    class="document-control"
    :class="{ 'document-control--library': Boolean(kbId) && !inInbox }"
  >
    <nav
      v-if="!kbId"
      class="document-control__nav"
      aria-label="知识库导航"
    >
      <RouterLink
        :to="{ name: 'document-control' }"
        :aria-current="inInbox ? undefined : 'page'"
      >
        受控文件库
      </RouterLink>
      <RouterLink
        :to="{ name: 'document-control-inbox' }"
        :aria-current="inInbox ? 'page' : undefined"
      >
        我的待办
      </RouterLink>
    </nav>
    <ControlInboxView v-if="inInbox" />
    <div
      v-else-if="kbId"
      :key="kbId"
      class="document-control__library-content"
    >
      <ControlledLibrary
        :kb-id="kbId"
        :editing-failed="route.query.editing === 'failed'"
      />
    </div>
    <ControlCatalog v-else />
  </section>
</template>

<style lang="scss" src="./documentControl.scss"></style>
