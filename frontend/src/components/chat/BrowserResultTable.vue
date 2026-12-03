<script setup lang="ts">
import type { BrowserTablePreview } from '../../api/browser'

defineProps<{ result: BrowserTablePreview }>()
</script>

<template>
  <section class="browser-result">
    <div class="browser-result__summary">
      <strong>{{ result.title || '浏览器读取结果' }}</strong>
      <span>{{ result.rows.length }} 行 · {{ result.columns.length }} 列</span>
    </div>
    <p class="browser-result__source">
      {{ result.url }}
    </p>
    <div
      class="browser-result__scroll"
      role="region"
      aria-label="浏览器结果表格"
      tabindex="0"
    >
      <table>
        <thead>
          <tr>
            <th
              v-for="(column, index) in result.columns"
              :key="index"
              scope="col"
            >
              {{ column }}
            </th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="(row, rowIndex) in result.rows"
            :key="rowIndex"
          >
            <td
              v-for="(cell, cellIndex) in row"
              :key="cellIndex"
            >
              {{ cell }}
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p
      v-if="!result.rows.length"
      class="browser-result__empty"
    >
      页面表格没有数据行。
    </p>
  </section>
</template>

<style scoped lang="scss">
@use '../../styles/variables' as *;

.browser-result {
  min-width: 0;
  border: 1px solid $line;
  border-radius: $control-radius;
  overflow: hidden;

  &__summary {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 6px 12px;
    flex-wrap: wrap;
    padding: 10px 12px 0;
    overflow-wrap: anywhere;
  }

  &__summary span, &__source, &__empty { color: $muted; font-size: 12px; }
  &__source { margin: 4px 12px 10px; overflow-wrap: anywhere; }
  &__empty { margin: 0; padding: 9px 12px; border-top: 1px solid $line; }
  &__scroll { overflow: auto; max-height: 280px; }
  &__scroll:focus-visible { outline: 2px solid $green; outline-offset: -2px; }

  table { width: 100%; border-collapse: collapse; font-size: 13px; text-align: left; }
  th, td {
    min-width: 90px;
    max-width: 32ch;
    padding: 7px 12px;
    border-top: 1px solid $line;
    overflow-wrap: anywhere;
    vertical-align: top;
    white-space: pre-wrap;
  }

  th { position: sticky; top: 0; background: $sidebar; color: $green; }
}
</style>
