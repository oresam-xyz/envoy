<script setup lang="ts">
import type { ScoreBreakdown } from '../types'

defineProps<{ breakdown: ScoreBreakdown }>()

function barWidth(value: number | null): string {
  if (value === null) return '0%'
  return `${Math.round(Math.max(0, Math.min(1, value)) * 100)}%`
}

function barColor(value: number | null): string {
  if (value === null) return 'bg-gray-700'
  if (value >= 0.75) return 'bg-green-600'
  if (value >= 0.5) return 'bg-amber-500'
  return 'bg-red-600'
}
</script>

<template>
  <div class="space-y-3">
    <div class="flex items-center gap-3 text-xs text-gray-400 mb-1">
      <span>Company: <span class="text-gray-200">{{ breakdown.company_score?.toFixed(2) ?? '—' }}</span></span>
      <span>Job: <span class="text-gray-200">{{ breakdown.job_score?.toFixed(2) ?? '—' }}</span></span>
      <span>Final: <span class="text-gray-200 font-semibold">{{ breakdown.final_score?.toFixed(2) ?? '—' }}</span></span>
    </div>

    <div v-if="breakdown.status === 'disqualified'" class="text-xs text-red-400 bg-red-900/30 rounded px-2 py-1">
      Disqualified: {{ breakdown.disqualify_reason ?? 'unknown' }}
    </div>

    <div
      v-for="signal in breakdown.signals"
      :key="signal.name"
      class="grid grid-cols-[100px_1fr_48px] items-center gap-2 text-xs"
    >
      <span class="text-gray-400 capitalize truncate">{{ signal.name }}</span>
      <div v-if="signal.contributed" class="flex items-center gap-2">
        <div class="h-2 flex-1 rounded bg-gray-800 overflow-hidden">
          <div
            class="h-full rounded transition-all"
            :class="barColor(signal.value)"
            :style="{ width: barWidth(signal.value) }"
          />
        </div>
        <span class="text-gray-300 w-8 text-right shrink-0">{{ signal.value?.toFixed(2) ?? '—' }}</span>
      </div>
      <div v-else class="col-span-2 text-gray-600 italic">— no data</div>
      <span v-if="signal.note && signal.contributed" class="col-start-2 col-span-2 text-gray-500 -mt-2 truncate">
        {{ signal.note }}
      </span>
    </div>
  </div>
</template>
