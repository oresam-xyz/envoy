<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { useOverviewStore } from '../stores/overview'

const store = useOverviewStore()
const data = computed(() => store.data)

const kpis = computed(() => {
  const d = data.value
  if (!d) return []
  return [
    { label: 'Discovered', value: d.discovered, sub: null },
    { label: 'Applied', value: d.applied, sub: null },
    { label: 'Responses', value: d.responses, sub: `${(d.response_rate * 100).toFixed(1)}% response rate` },
    { label: 'Interviews', value: d.interviews, sub: null },
  ]
})
</script>

<template>
  <div class="h-full overflow-y-auto p-6 space-y-6">
    <!-- Blocked alert -->
    <div
      v-if="data && data.blocked_count > 0"
      class="flex items-center gap-3 bg-amber-900/40 border border-amber-700 rounded-lg px-4 py-3 text-sm"
    >
      <span class="text-amber-400 font-semibold">
        {{ data.blocked_count }} application{{ data.blocked_count === 1 ? '' : 's' }} waiting for your input
      </span>
      <RouterLink
        to="/applications"
        class="ml-auto text-amber-300 hover:text-white underline transition-colors"
      >
        Review now →
      </RouterLink>
    </div>

    <!-- KPI cards -->
    <div v-if="data" class="grid grid-cols-2 md:grid-cols-4 gap-4">
      <div
        v-for="kpi in kpis"
        :key="kpi.label"
        class="bg-gray-800 rounded-xl p-5 border border-gray-700"
      >
        <div class="text-3xl font-bold text-gray-100 tabular-nums">{{ kpi.value }}</div>
        <div class="text-sm text-gray-400 mt-1">{{ kpi.label }}</div>
        <div v-if="kpi.sub" class="text-xs text-gray-500 mt-1">{{ kpi.sub }}</div>
      </div>
    </div>

    <!-- Loading state -->
    <div v-else class="grid grid-cols-4 gap-4">
      <div
        v-for="i in 4"
        :key="i"
        class="bg-gray-800 rounded-xl p-5 border border-gray-700 animate-pulse h-24"
      />
    </div>
  </div>
</template>
