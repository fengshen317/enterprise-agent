<script setup lang="ts">
import type { EnterpriseChannel } from '../../api/channels'
defineProps<{ channel: EnterpriseChannel | 'wechat' }>()
</script>

<template>
  <svg
    viewBox="0 0 32 32"
    width="34"
    height="34"
    aria-hidden="true"
    focusable="false"
  >
    <g v-if="channel === 'wechat'"><path
      fill="#26b75c"
      d="M2 11C2 6 7 2 13 2s11 4 11 9-5 9-11 9l-4-.5L4 22l1-5c-2-2-3-3-3-6Z"
    /><path
      fill="#9ce2a7"
      d="M13 20c0-4 4-7 9-7s9 3 9 7c0 2-1 4-3 5l1 4-4-2-3 .3c-5 0-9-3-9-7Z"
    /><g fill="#125c35"><circle
      cx="9"
      cy="9"
      r="1.4"
    /><circle
      cx="17"
      cy="9"
      r="1.4"
    /><circle
      cx="19"
      cy="19"
      r="1.1"
    /><circle
      cx="25"
      cy="19"
      r="1.1"
    /></g></g>
    <g v-else-if="channel === 'qq'"><ellipse
      cx="16"
      cy="17"
      rx="10"
      ry="13"
      fill="#233847"
    /><ellipse
      cx="16"
      cy="21"
      rx="7.5"
      ry="7"
      fill="white"
    /><path
      d="M7 16q9 4 18 0"
      fill="none"
      stroke="#e1564a"
      stroke-width="3.5"
    /><path
      d="M13 12q3-3 6 0-3 3-6 0"
      fill="#eeb447"
    /><g fill="white"><ellipse
      cx="13"
      cy="9"
      rx="1"
      ry="2"
    /><ellipse
      cx="18"
      cy="9"
      rx="1"
      ry="2"
    /></g></g>
    <g v-else-if="channel === 'feishu'"><path
      fill="#1cc6a7"
      d="M4 3h10l9 10-7 6z"
    /><path
      fill="#2856cc"
      d="M3 12c6 4 11 5 16 1 4-4 8-5 12-4-2 4-7 15-15 17C8 28 3 23 3 12Z"
    /><path
      fill="#4199ef"
      d="M3 12c4 6 9 9 18 10-9 10-17 6-18-10Z"
    /></g>
    <g v-else-if="channel === 'dingtalk'"><rect
      width="32"
      height="32"
      rx="11"
      fill="#1689ee"
    /><path
      fill="white"
      d="m5 6 21 6-6 9-3 1-5 7 2-8-3-1 5-3-7-2-2-3 9 2-8-4Z"
    /></g>
  </svg>
</template>
