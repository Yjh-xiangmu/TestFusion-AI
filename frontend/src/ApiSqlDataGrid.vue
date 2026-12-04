<script setup lang="ts">
import type { JsonScalar } from './apiWorkspace'

defineProps<{ columns: string[]; rows: JsonScalar[][]; label: string }>()
</script>

<template>
  <div class="wb-sql-grid-scroll">
    <table class="kv-table wb-sql-data-grid" :aria-label="label">
      <thead>
        <tr>
          <th scope="col" class="wb-sql-row-number">#</th>
          <th v-for="(name, index) in columns" :key="index" scope="col">{{ name }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="(row, index) in rows" :key="index">
          <th scope="row" class="wb-sql-row-number">{{ index + 1 }}</th>
          <td v-for="(value, column) in row" :key="column" class="mono" :class="{ 'wb-sql-null': value === null }">
            {{ value === null ? 'NULL' : String(value) }}
          </td>
        </tr>
        <tr v-if="!rows.length"><td :colspan="columns.length + 1" class="wb-sql-empty-cell">没有匹配的数据。</td></tr>
      </tbody>
    </table>
  </div>
</template>
