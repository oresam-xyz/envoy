<script setup lang="ts">
import { ref, reactive, computed, onMounted } from 'vue'
import Toast from '../components/Toast.vue'
import { useToast } from '../composables/useToast'
import type { Settings } from '../types'

const API = 'http://localhost:8000'

const { show: showToast } = useToast()

// ------------------------------------------------------------------
// Form state
// ------------------------------------------------------------------
const form = reactive<Settings>({
  scoring: {
    company_job_blend: 0.5,
    weights: {
      stability: 0.35,
      culture: 0.35,
      compensation: 0.20,
      funding: 0.10,
      salary: 0.40,
      recency: 0.35,
      remote: 0.25,
    },
  },
  limits: {
    max_applications_per_day: 20,
    min_match_score: 0.6,
  },
  application: {
    referral_source: '',
    mode: 'auto',
  },
})

const errors = ref<Record<string, string>>({})

// ------------------------------------------------------------------
// Computed sums for weight validation warnings
// ------------------------------------------------------------------
const companyWeightKeys = ['stability', 'culture', 'compensation', 'funding'] as const
const jobWeightKeys = ['salary', 'recency', 'remote'] as const

const companySum = computed(() =>
  companyWeightKeys.reduce((sum, k) => sum + (form.scoring.weights[k] ?? 0), 0)
)
const jobSum = computed(() =>
  jobWeightKeys.reduce((sum, k) => sum + (form.scoring.weights[k] ?? 0), 0)
)

function sumWarning(sum: number): string | null {
  if (Math.abs(sum - 1.0) > 0.001) {
    return `Current sum: ${sum.toFixed(2)} (should be 1.00)`
  }
  return null
}

// ------------------------------------------------------------------
// Load / Save
// ------------------------------------------------------------------
async function loadSettings() {
  const res = await fetch(`${API}/api/settings`)
  if (!res.ok) return
  const data: Settings = await res.json()
  Object.assign(form.scoring, data.scoring)
  Object.assign(form.scoring.weights, data.scoring.weights)
  Object.assign(form.limits, data.limits)
  Object.assign(form.application, {
    referral_source: data.application?.referral_source ?? '',
    mode: data.application?.mode ?? 'auto',
  })
}

async function saveSettings() {
  errors.value = {}
  const res = await fetch(`${API}/api/settings`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(form),
  })
  if (res.ok) {
    showToast('Settings saved', 'success')
    return
  }
  const err = await res.json()
  if (res.status === 422 && Array.isArray(err.detail)) {
    for (const msg of err.detail) {
      // Use message string as key for display
      const key = typeof msg === 'string' ? msg.split(' ')[0] : JSON.stringify(msg)
      errors.value[key] = typeof msg === 'string' ? msg : JSON.stringify(msg)
    }
    showToast('Please fix the errors below', 'error')
  } else {
    showToast('Failed to save settings', 'error')
  }
}

onMounted(loadSettings)
</script>

<template>
  <div class="flex flex-col h-full overflow-y-auto bg-gray-950 text-gray-100">
    <Toast />

    <div class="max-w-2xl w-full mx-auto px-6 py-8 space-y-10">
      <h1 class="text-xl font-semibold text-white">Settings</h1>

      <!-- Validation error banner -->
      <div v-if="Object.keys(errors).length" class="bg-red-900/40 border border-red-700 rounded p-3 text-sm text-red-300 space-y-1">
        <p v-for="(msg, key) in errors" :key="key">{{ msg }}</p>
      </div>

      <!-- ============================================================ -->
      <!-- Scoring Weights -->
      <!-- ============================================================ -->
      <section>
        <h2 class="text-sm font-semibold text-gray-200 mb-1">Scoring Weights</h2>
        <p class="text-xs text-gray-500 mb-6">
          These weights control how jobs are ranked. Changes take effect on the next discovery run.
        </p>

        <!-- Company signals -->
        <div class="mb-6">
          <div class="flex items-center justify-between mb-3">
            <h3 class="text-xs font-semibold uppercase tracking-wider text-gray-500">Company Signals</h3>
            <span
              class="text-xs px-2 py-0.5 rounded"
              :class="sumWarning(companySum) ? 'bg-yellow-900/50 text-yellow-300' : 'bg-gray-800 text-gray-400'"
            >
              Sum: {{ companySum.toFixed(2) }}
              <span v-if="sumWarning(companySum)"> ⚠ should be 1.00</span>
            </span>
          </div>
          <div
            v-for="key in companyWeightKeys"
            :key="key"
            class="flex items-center gap-4 mb-3"
          >
            <label class="w-28 text-sm text-gray-300 capitalize">{{ key }}</label>
            <input
              type="range"
              min="0" max="1" step="0.05"
              :value="form.scoring.weights[key]"
              @input="form.scoring.weights[key] = parseFloat(($event.target as HTMLInputElement).value)"
              class="flex-1 accent-indigo-500"
            />
            <span class="w-10 text-right text-sm text-gray-400 font-mono">{{ form.scoring.weights[key].toFixed(2) }}</span>
          </div>
        </div>

        <!-- Job signals -->
        <div class="mb-6">
          <div class="flex items-center justify-between mb-3">
            <h3 class="text-xs font-semibold uppercase tracking-wider text-gray-500">Job Signals</h3>
            <span
              class="text-xs px-2 py-0.5 rounded"
              :class="sumWarning(jobSum) ? 'bg-yellow-900/50 text-yellow-300' : 'bg-gray-800 text-gray-400'"
            >
              Sum: {{ jobSum.toFixed(2) }}
              <span v-if="sumWarning(jobSum)"> ⚠ should be 1.00</span>
            </span>
          </div>
          <div
            v-for="key in jobWeightKeys"
            :key="key"
            class="flex items-center gap-4 mb-3"
          >
            <label class="w-28 text-sm text-gray-300 capitalize">{{ key }}</label>
            <input
              type="range"
              min="0" max="1" step="0.05"
              :value="form.scoring.weights[key]"
              @input="form.scoring.weights[key] = parseFloat(($event.target as HTMLInputElement).value)"
              class="flex-1 accent-indigo-500"
            />
            <span class="w-10 text-right text-sm text-gray-400 font-mono">{{ form.scoring.weights[key].toFixed(2) }}</span>
          </div>
        </div>

        <!-- Blend -->
        <div>
          <h3 class="text-xs font-semibold uppercase tracking-wider text-gray-500 mb-3">Company vs Job Blend</h3>
          <div class="flex items-center gap-4">
            <span class="text-xs text-gray-500 w-28">Company score</span>
            <input
              type="range"
              min="0" max="1" step="0.05"
              :value="form.scoring.company_job_blend"
              @input="form.scoring.company_job_blend = parseFloat(($event.target as HTMLInputElement).value)"
              class="flex-1 accent-indigo-500"
            />
            <span class="text-xs text-gray-500 w-24 text-right">Job score</span>
            <span class="w-10 text-right text-sm text-gray-400 font-mono">{{ form.scoring.company_job_blend.toFixed(2) }}</span>
          </div>
          <p class="text-xs text-gray-600 mt-1">
            {{ (form.scoring.company_job_blend * 100).toFixed(0) }}% company weight,
            {{ ((1 - form.scoring.company_job_blend) * 100).toFixed(0) }}% job weight
          </p>
        </div>
      </section>

      <!-- ============================================================ -->
      <!-- Application Limits -->
      <!-- ============================================================ -->
      <section>
        <h2 class="text-sm font-semibold text-gray-200 mb-6">Application Limits</h2>

        <div class="flex items-center gap-4 mb-6">
          <label class="w-48 text-sm text-gray-300">Min match score to apply</label>
          <input
            type="range"
            min="0" max="1" step="0.05"
            :value="form.limits.min_match_score"
            @input="form.limits.min_match_score = parseFloat(($event.target as HTMLInputElement).value)"
            class="flex-1 accent-indigo-500"
          />
          <span class="w-10 text-right text-sm text-gray-400 font-mono">{{ form.limits.min_match_score.toFixed(2) }}</span>
        </div>
        <p class="text-xs text-gray-600 -mt-4 mb-6 ml-52">Jobs scoring below this threshold are skipped</p>

        <div class="flex items-center gap-4">
          <label class="w-48 text-sm text-gray-300">Max applications / day</label>
          <input
            v-model.number="form.limits.max_applications_per_day"
            type="number" min="0" max="500"
            class="input w-28"
          />
        </div>
        <p class="text-xs text-gray-600 mt-2 ml-52">Set to 0 to disable the daily limit</p>
      </section>

      <!-- ============================================================ -->
      <!-- Application -->
      <!-- ============================================================ -->
      <section>
        <h2 class="text-sm font-semibold text-gray-200 mb-1">Application</h2>
        <p class="text-xs text-gray-500 mb-6">
          Settings applied at submission time.
        </p>

        <!-- Application Mode -->
        <div class="flex items-center justify-between mb-2">
          <div>
            <label class="text-sm text-gray-300">Application Mode</label>
            <p class="text-xs text-gray-600 mt-0.5">Manual mode holds each application for your approval before submitting</p>
          </div>
          <button
            type="button"
            class="relative inline-flex h-6 w-11 flex-shrink-0 items-center rounded-full transition-colors focus:outline-none"
            :class="form.application.mode === 'manual' ? 'bg-indigo-600' : 'bg-gray-600'"
            @click="form.application.mode = form.application.mode === 'manual' ? 'auto' : 'manual'"
          >
            <span
              class="inline-block h-4 w-4 transform rounded-full bg-white transition-transform"
              :class="form.application.mode === 'manual' ? 'translate-x-6' : 'translate-x-1'"
            />
          </button>
        </div>
        <p class="text-xs text-gray-500 mb-6">
          {{ form.application.mode === 'manual' ? 'Manual — review &amp; approve before submitting' : 'Auto — submit immediately when ready' }}
        </p>

        <div>
          <label class="block text-xs text-gray-400 mb-1">Referral Source</label>
          <input
            v-model="form.application.referral_source"
            class="input w-full"
            placeholder="Leave blank to use the board name (e.g. Indeed, Remote OK)"
          />
          <p class="text-xs text-gray-600 mt-1">
            Pre-fills "How did you hear about this role?" — defaults to the job board name, or "Job Application Agent" if unknown.
          </p>
        </div>
      </section>

      <!-- Save -->
      <button @click="saveSettings" class="btn-primary w-full">Save Settings</button>
    </div>
  </div>
</template>

<style scoped>
.input {
  @apply bg-gray-800 border border-gray-700 rounded px-3 py-1.5 text-sm text-gray-100 placeholder-gray-600
         focus:outline-none focus:ring-1 focus:ring-indigo-500 focus:border-indigo-500;
}
.btn-primary {
  @apply px-4 py-2 bg-indigo-600 hover:bg-indigo-500 text-white text-sm font-medium rounded transition-colors;
}
</style>
