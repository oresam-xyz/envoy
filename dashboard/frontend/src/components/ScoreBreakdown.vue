<script setup lang="ts">
import { ref, watch, computed } from 'vue'
import type { ScoreBreakdown, QualityGrades } from '../types'

const props = defineProps<{
  breakdown: ScoreBreakdown
  qualityGrades?: QualityGrades | null
  jobId: number
  source?: string | null
}>()

const _FREELANCER_SOURCES = new Set(['freelancer', 'twine', 'truelancer', 'upwork', 'peopleperhour'])
const isFreelancer = computed(() => !!props.source && _FREELANCER_SOURCES.has(props.source))

const emit = defineEmits<{
  (e: 'scoreUpdated', breakdown: ScoreBreakdown): void
}>()

const fitScore = ref(props.breakdown.fit_score ?? 0.5)
const interviewScore = ref(props.breakdown.interview_score ?? 0.5)
const displayFinal = ref(props.breakdown.final_score ?? 0)
const saving = ref(false)

watch(() => props.breakdown, (bd) => {
  fitScore.value = bd.fit_score ?? 0.5
  interviewScore.value = bd.interview_score ?? 0.5
  displayFinal.value = bd.final_score ?? 0
})

let debounceTimer: ReturnType<typeof setTimeout> | null = null

function onSliderChange() {
  const iw = props.breakdown.interview_weight ?? 0.7
  displayFinal.value = Math.round((fitScore.value * (1 - iw) + interviewScore.value * iw) * 100) / 100

  if (debounceTimer) clearTimeout(debounceTimer)
  debounceTimer = setTimeout(async () => {
    saving.value = true
    try {
      const res = await fetch(`/api/jobs/${props.jobId}/score`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ fit_score: fitScore.value, interview_score: interviewScore.value }),
      })
      if (res.ok) {
        const data = await res.json()
        emit('scoreUpdated', data.score_breakdown)
      }
    } finally {
      saving.value = false
    }
  }, 400)
}

function scoreColour(v: number): string {
  if (v >= 0.65) return '#00e5ff'
  if (v >= 0.5)  return '#39ff14'
  if (v >= 0.4)  return '#ffab00'
  return 'rgba(75,85,99,0.6)'
}

function pct(v: number | null | undefined): string {
  return v != null ? `${Math.round(v * 100)}%` : '—'
}
</script>

<template>
  <div class="space-y-4">

    <!-- Final score -->
    <div class="flex items-baseline gap-3">
      <span class="font-mono text-2xl font-bold" :style="{ color: scoreColour(displayFinal) }">
        {{ displayFinal.toFixed(2) }}
      </span>
      <span class="text-xs text-gray-500 font-cyber uppercase tracking-widest">final score</span>
      <span v-if="saving" class="text-xs text-gray-600 ml-auto animate-pulse">saving…</span>
    </div>

    <!-- Disqualified -->
    <div
      v-if="breakdown.status === 'disqualified'"
      class="text-xs text-cyber-magenta bg-cyber-magenta/10 border border-cyber-magenta/30 rounded px-2 py-1"
    >
      Disqualified: {{ breakdown.disqualify_reason ?? 'unknown' }}
    </div>

    <!-- Fit / Interview sliders -->
    <div v-else class="space-y-3">

      <!-- Fit score -->
      <div class="space-y-1">
        <div class="flex items-center justify-between text-xs">
          <span class="text-gray-400 font-cyber uppercase tracking-widest">Fit</span>
          <span class="font-mono font-semibold" :style="{ color: scoreColour(fitScore) }">
            {{ pct(fitScore) }}
          </span>
        </div>
        <input
          type="range" min="0" max="1" step="0.01"
          v-model.number="fitScore"
          @input="onSliderChange"
          class="w-full h-1 rounded appearance-none cursor-pointer bg-gray-700"
          :style="`accent-color: ${scoreColour(fitScore)}`"
        />
        <p v-if="breakdown.fit_reasoning" class="text-xs text-gray-500 leading-relaxed">
          {{ breakdown.fit_reasoning }}
        </p>
      </div>

      <!-- Interview score -->
      <div class="space-y-1">
        <div class="flex items-center justify-between text-xs">
          <span class="text-gray-400 font-cyber uppercase tracking-widest">{{ isFreelancer ? 'Win probability' : 'Interview' }}</span>
          <span class="font-mono font-semibold" :style="{ color: scoreColour(interviewScore) }">
            {{ pct(interviewScore) }}
          </span>
        </div>
        <input
          type="range" min="0" max="1" step="0.01"
          v-model.number="interviewScore"
          @input="onSliderChange"
          class="w-full h-1 rounded appearance-none cursor-pointer bg-gray-700"
          :style="`accent-color: ${scoreColour(interviewScore)}`"
        />
        <p v-if="breakdown.llm_reasoning" class="text-xs text-gray-500 leading-relaxed">
          {{ breakdown.llm_reasoning }}
        </p>
      </div>

      <!-- Blend note -->
      <p class="text-xs text-gray-600">
        Blend: {{ Math.round((1 - (breakdown.interview_weight ?? 0.7)) * 100) }}% fit ·
        {{ Math.round((breakdown.interview_weight ?? 0.7) * 100) }}% {{ isFreelancer ? 'win probability' : 'interview' }}
      </p>
    </div>

    <!-- Application quality grades -->
    <div
      v-if="qualityGrades && (qualityGrades.summary || qualityGrades.cover_letter)"
      class="border-t border-gray-800 pt-3 space-y-2"
    >
      <p class="text-xs text-gray-500 font-cyber uppercase tracking-widest mb-2">Application Quality</p>

      <div v-if="qualityGrades.summary" class="flex items-start gap-2 text-xs">
        <span
          class="mt-0.5 shrink-0 font-bold"
          :class="qualityGrades.summary.passed ? 'text-green-400' : 'text-cyber-magenta'"
        >{{ qualityGrades.summary.passed ? '✓' : '✗' }}</span>
        <div>
          <span class="text-gray-300">Summary</span>
          <span class="text-gray-600 ml-1">
            ({{ qualityGrades.summary.attempts }} attempt{{ qualityGrades.summary.attempts !== 1 ? 's' : '' }})
          </span>
          <p v-if="qualityGrades.summary.violation" class="text-cyber-magenta/80 mt-0.5">
            {{ qualityGrades.summary.violation }}
          </p>
        </div>
      </div>

      <div v-if="qualityGrades.cover_letter" class="flex items-start gap-2 text-xs">
        <span
          class="mt-0.5 shrink-0 font-bold"
          :class="qualityGrades.cover_letter.passed ? 'text-green-400' : 'text-cyber-magenta'"
        >{{ qualityGrades.cover_letter.passed ? '✓' : '✗' }}</span>
        <div>
          <span class="text-gray-300">Cover Letter</span>
          <span class="text-gray-600 ml-1">
            ({{ qualityGrades.cover_letter.attempts }} attempt{{ qualityGrades.cover_letter.attempts !== 1 ? 's' : '' }})
          </span>
          <p v-if="qualityGrades.cover_letter.violation" class="text-cyber-magenta/80 mt-0.5">
            {{ qualityGrades.cover_letter.violation }}
          </p>
        </div>
      </div>
    </div>

  </div>
</template>
