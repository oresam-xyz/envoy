<script setup lang="ts">
import type { ScoreBreakdown } from '../types'

defineProps<{ breakdown: ScoreBreakdown }>()
</script>

<template>
  <div class="space-y-3">
    <div class="flex items-center gap-3 text-xs text-gray-400 mb-1 font-mono">
      <span>Final: <span class="text-cyber-cyan font-semibold">{{ breakdown.final_score?.toFixed(2) ?? '—' }}</span></span>
    </div>

    <div v-if="breakdown.status === 'disqualified'" class="text-xs text-cyber-magenta bg-cyber-magenta/10 border border-cyber-magenta/30 rounded px-2 py-1">
      Disqualified: {{ breakdown.disqualify_reason ?? 'unknown' }}
    </div>

    <div v-else-if="breakdown.llm_reasoning" class="mt-2 p-3 bg-gray-900 rounded border border-gray-800">
      <p class="text-xs text-gray-400 font-cyber uppercase tracking-widest mb-1">LLM Reasoning</p>
      <p class="text-sm text-gray-200">{{ breakdown.llm_reasoning }}</p>
    </div>
  </div>
</template>
