<script setup lang="ts">
import { ref, reactive, computed, onMounted } from 'vue'
import Toast from '../components/Toast.vue'
import { useToast } from '../composables/useToast'
import type { Settings, DiscoverySources } from '../types'

const { show: showToast } = useToast()

// ------------------------------------------------------------------
// Form state
// ------------------------------------------------------------------
const _defaultSources: DiscoverySources = {
  remotive: false, hn_who_is_hiring: false, greenhouse: false,
  lever: false, smartrecruiters: false,
  careerjunction: false, pnet: false, executive_placements: false,
  emerge: false, hire_resolve: false,
}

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
      rate_vs_market: 0.40,
      contract_length_score: 0.20,
      extension_likelihood: 0.20,
      ir35_penalty: 0.15,
      client_type: 0.05,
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
  discovery: {
    sources: { ..._defaultSources },
  },
})

const errors = ref<Record<string, string>>({})

const sourceList: { key: keyof DiscoverySources; label: string }[] = [
  { key: 'remotive',            label: 'Remotive' },
  { key: 'hn_who_is_hiring',    label: "HN Who's Hiring" },
  { key: 'greenhouse',          label: 'Greenhouse' },
  { key: 'lever',               label: 'Lever' },
  { key: 'smartrecruiters',     label: 'SmartRecruiters' },
  { key: 'careerjunction',      label: 'Career Junction' },
  { key: 'pnet',                label: 'PNet' },
  { key: 'executive_placements', label: 'Executive Placements' },
  { key: 'emerge',              label: 'e-Merge IT' },
  { key: 'hire_resolve',        label: 'Hire Resolve' },
]

const allSourcesEnabled = computed(() =>
  sourceList.every(({ key }) => form.discovery!.sources[key])
)

function toggleAllSources() {
  const enable = !allSourcesEnabled.value
  for (const { key } of sourceList) {
    form.discovery!.sources[key] = enable
  }
}

// ------------------------------------------------------------------
// Weight key groups
// ------------------------------------------------------------------
const companyWeightKeys = ['stability', 'culture', 'compensation', 'funding'] as const
const jobWeightKeys = ['salary', 'recency', 'remote'] as const
const contractWeightKeys = ['rate_vs_market', 'contract_length_score', 'extension_likelihood', 'ir35_penalty', 'client_type'] as const

const contractWeightLabels: Record<string, string> = {
  rate_vs_market: 'Rate vs Market',
  contract_length_score: 'Contract Length',
  extension_likelihood: 'Extension Likelihood',
  ir35_penalty: 'IR35 Penalty',
  client_type: 'Client Type',
}

// Three-tier labels: [low, mid, high] per signal
const _weightScale: Record<string, [string, string, string]> = {
  stability:             ['Startup OK',      'Balanced',       'Job security'],
  culture:               ['Culture flex',    'Some fit',       'Strong culture'],
  compensation:          ['Pay flexible',    'Fair pay',       'Top pay'],
  funding:               ['Bootstrap OK',    'Some funding',   'Well funded'],
  salary:                ['Floor flexible',  'Near floor',     'Must meet floor'],
  recency:               ['Old posts OK',    'Somewhat fresh', 'Fresh only'],
  remote:                ['Office OK',       'Flexible',       'Remote first'],
  rate_vs_market:        ['Below mkt OK',   'Market rate',    'Above market'],
  contract_length_score: ['Short term OK',   'Medium term',    'Longer term'],
  extension_likelihood:  ['Fixed term OK',   'Prefer extend',  'Must extend'],
  ir35_penalty:          ['IR35 OK',         'Prefer outside', 'Outside IR35'],
  client_type:           ['Agency OK',       'No preference',  'Direct client'],
}

function weightHint(key: string, value: number): string {
  const scale = _weightScale[key]
  if (!scale) return ''
  if (value < 0.33) return scale[0]
  if (value > 0.66) return scale[2]
  return scale[1]
}

function setWeight(key: string, value: number) {
  ;(form.scoring.weights as Record<string, number>)[key] = value
}

// ------------------------------------------------------------------
// Load / Save
// ------------------------------------------------------------------
async function loadSettings() {
  const res = await fetch('/api/settings')
  if (!res.ok) return
  const data: Settings = await res.json()
  // Patch individual fields — never replace form.scoring.weights wholesale
  // so keys absent from the API response keep their initialized defaults.
  if (data.scoring.company_job_blend !== undefined)
    form.scoring.company_job_blend = data.scoring.company_job_blend
  if (data.scoring.weights)
    Object.assign(form.scoring.weights, data.scoring.weights)
  Object.assign(form.limits, data.limits)
  Object.assign(form.application, {
    referral_source: data.application?.referral_source ?? '',
    mode: data.application?.mode ?? 'auto',
  })
  if (data.discovery?.sources) {
    Object.assign(form.discovery!.sources, data.discovery.sources)
  }
}

async function saveSettings() {
  errors.value = {}
  const res = await fetch('/api/settings', {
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
      <h1 class="text-2xl font-cyber font-bold text-cyber-cyan text-glow-cyan tracking-widest uppercase">Settings</h1>

      <!-- Validation error banner -->
      <div v-if="Object.keys(errors).length" class="bg-cyber-magenta/10 border border-cyber-magenta/50 rounded p-3 text-sm text-cyber-magenta space-y-1 font-mono">
        <p v-for="(msg, key) in errors" :key="key">{{ msg }}</p>
      </div>

      <!-- ============================================================ -->
      <!-- Scoring Preferences -->
      <!-- ============================================================ -->
      <section>
        <h2 class="text-sm font-cyber font-semibold text-gray-200 tracking-wide mb-1">Scoring Preferences</h2>
        <p class="text-xs text-gray-500 mb-6">
          Slide each dial to express how much it matters. The LLM uses these preferences to rank jobs.
        </p>

        <!-- Company signals -->
        <div class="mb-6">
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">Company Signals</h3>
          <div
            v-for="key in companyWeightKeys"
            :key="key"
            class="flex items-center gap-4 mb-3"
          >
            <label class="w-28 text-sm text-gray-300 capitalize font-cyber tracking-wide">{{ key }}</label>
            <input
              type="range"
              min="0" max="1" step="0.05"
              :value="form.scoring.weights[key]"
              @input="setWeight(key, parseFloat(($event.target as HTMLInputElement).value))"
              class="flex-1 accent-cyber-cyan"
            />
            <span class="w-28 text-xs text-cyber-cyan font-mono text-right">{{ weightHint(key, form.scoring.weights[key] ?? 0) }}</span>
          </div>
        </div>

        <!-- Job signals -->
        <div class="mb-6">
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">Job Signals</h3>
          <div
            v-for="key in jobWeightKeys"
            :key="key"
            class="flex items-center gap-4 mb-3"
          >
            <label class="w-28 text-sm text-gray-300 capitalize font-cyber tracking-wide">{{ key }}</label>
            <input
              type="range"
              min="0" max="1" step="0.05"
              :value="form.scoring.weights[key]"
              @input="setWeight(key, parseFloat(($event.target as HTMLInputElement).value))"
              class="flex-1 accent-cyber-cyan"
            />
            <span class="w-28 text-xs text-cyber-cyan font-mono text-right">{{ weightHint(key, form.scoring.weights[key] ?? 0) }}</span>
          </div>
        </div>

        <!-- Contract signals -->
        <div class="mb-6">
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">Contract Signals</h3>
          <div
            v-for="key in contractWeightKeys"
            :key="key"
            class="flex items-center gap-4 mb-3"
          >
            <label class="w-28 text-sm text-gray-300 font-cyber tracking-wide">{{ contractWeightLabels[key] }}</label>
            <input
              type="range"
              min="0" max="1" step="0.05"
              :value="form.scoring.weights[key]"
              @input="setWeight(key, parseFloat(($event.target as HTMLInputElement).value))"
              class="flex-1 accent-cyber-cyan"
            />
            <span class="w-28 text-xs text-cyber-cyan font-mono text-right">{{ weightHint(key, form.scoring.weights[key] ?? 0) }}</span>
          </div>
        </div>

        <!-- Blend -->
        <div>
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">Company quality vs Role fit</h3>
          <div class="flex items-center gap-4">
            <span class="text-xs text-gray-500 w-28 font-cyber tracking-wide">Role fit first</span>
            <input
              type="range"
              min="0" max="1" step="0.05"
              :value="form.scoring.company_job_blend"
              @input="form.scoring.company_job_blend = parseFloat(($event.target as HTMLInputElement).value)"
              class="flex-1 accent-cyber-cyan"
            />
            <span class="text-xs text-gray-500 w-28 text-right font-cyber tracking-wide">Company first</span>
          </div>
        </div>
      </section>

      <!-- ============================================================ -->
      <!-- Application Limits -->
      <!-- ============================================================ -->
      <section>
        <h2 class="text-sm font-cyber font-semibold text-gray-200 tracking-wide mb-6">Application Limits</h2>

        <div class="flex items-center gap-4 mb-6">
          <label class="w-48 text-sm text-gray-300 font-cyber tracking-wide">Min match score to apply</label>
          <input
            type="range"
            min="0" max="1" step="0.05"
            :value="form.limits.min_match_score"
            @input="form.limits.min_match_score = parseFloat(($event.target as HTMLInputElement).value)"
            class="flex-1 accent-cyber-cyan"
          />
          <span class="w-10 text-right text-sm text-cyber-cyan font-mono">{{ form.limits.min_match_score.toFixed(2) }}</span>
        </div>
        <p class="text-xs text-gray-600 -mt-4 mb-6 ml-52 font-mono">Jobs scoring below this threshold are skipped</p>

        <div class="flex items-center gap-4">
          <label class="w-48 text-sm text-gray-300 font-cyber tracking-wide">Max applications / day</label>
          <input
            v-model.number="form.limits.max_applications_per_day"
            type="number" min="0" max="500"
            class="input w-28"
          />
        </div>
        <p class="text-xs text-gray-600 mt-2 ml-52 font-mono">Set to 0 to disable the daily limit</p>
      </section>

      <!-- ============================================================ -->
      <!-- Application -->
      <!-- ============================================================ -->
      <section>
        <h2 class="text-sm font-cyber font-semibold text-gray-200 tracking-wide mb-1">Application</h2>
        <p class="text-xs text-gray-500 mb-6">
          Settings applied at submission time.
        </p>

        <!-- Application Mode -->
        <div class="flex items-center justify-between mb-2">
          <div>
            <label class="text-sm text-gray-300 font-cyber tracking-wide">Application Mode</label>
            <p class="text-xs text-gray-600 mt-0.5 font-mono">Manual mode holds each application for your approval before submitting</p>
          </div>
          <button
            type="button"
            class="relative inline-flex h-6 w-11 flex-shrink-0 items-center rounded-full transition-colors focus:outline-none"
            :class="form.application.mode === 'manual' ? 'bg-cyber-cyan' : 'bg-gray-700'"
            @click="form.application.mode = form.application.mode === 'manual' ? 'auto' : 'manual'"
          >
            <span
              class="inline-block h-4 w-4 transform rounded-full transition-transform"
              :class="form.application.mode === 'manual' ? 'translate-x-6 bg-black' : 'translate-x-1 bg-gray-400'"
            />
          </button>
        </div>
        <p class="text-xs text-gray-500 mb-6 font-mono">
          {{ form.application.mode === 'manual' ? 'Manual — review &amp; approve before submitting' : 'Auto — submit immediately when ready' }}
        </p>

        <div>
          <label class="block text-xs text-gray-500 mb-1 font-cyber tracking-wide">Referral Source</label>
          <input
            v-model="form.application.referral_source"
            class="input w-full"
            placeholder="Leave blank to use the board name (e.g. Indeed, Remote OK)"
          />
          <p class="text-xs text-gray-600 mt-1 font-mono">
            Pre-fills "How did you hear about this role?" — defaults to the job board name, or "Job Application Agent" if unknown.
          </p>
        </div>
      </section>

      <!-- ============================================================ -->
      <!-- Discovery Sources -->
      <!-- ============================================================ -->
      <section>
        <h2 class="text-sm font-cyber font-semibold text-gray-200 tracking-wide mb-1">Discovery Sources</h2>
        <p class="text-xs text-gray-500 mb-6">
          Enable or disable job boards. Takes effect on the next discovery run.
        </p>
        <div class="space-y-3">
          <!-- Enable all -->
          <div class="flex items-center justify-between pb-3 mb-1 border-b border-gray-800">
            <span class="text-sm text-gray-400 font-cyber tracking-wide">Enable all</span>
            <button
              type="button"
              class="relative inline-flex h-6 w-11 flex-shrink-0 items-center rounded-full transition-colors focus:outline-none"
              :class="allSourcesEnabled ? 'bg-cyber-cyan' : 'bg-gray-700'"
              @click="toggleAllSources"
            >
              <span
                class="inline-block h-4 w-4 transform rounded-full transition-transform"
                :class="allSourcesEnabled ? 'translate-x-6 bg-black' : 'translate-x-1 bg-gray-400'"
              />
            </button>
          </div>
          <div
            v-for="{ key, label } in sourceList"
            :key="key"
            class="flex items-center justify-between"
          >
            <span class="text-sm text-gray-300 font-cyber tracking-wide">{{ label }}</span>
            <button
              type="button"
              class="relative inline-flex h-6 w-11 flex-shrink-0 items-center rounded-full transition-colors focus:outline-none"
              :class="form.discovery!.sources[key] ? 'bg-cyber-cyan' : 'bg-gray-700'"
              @click="form.discovery!.sources[key] = !form.discovery!.sources[key]"
            >
              <span
                class="inline-block h-4 w-4 transform rounded-full transition-transform"
                :class="form.discovery!.sources[key] ? 'translate-x-6 bg-black' : 'translate-x-1 bg-gray-400'"
              />
            </button>
          </div>
        </div>
      </section>

      <!-- Save -->
      <button @click="saveSettings" class="btn-primary w-full">Save Settings</button>
    </div>
  </div>
</template>

<style scoped>
.input {
  background-color: #07070f;
  border: 1px solid rgba(8, 145, 178, 0.4);
  border-radius: 0.25rem;
  padding: 0.375rem 0.75rem;
  font-size: 0.875rem;
  color: #f3f4f6;
  font-family: 'Share Tech Mono', ui-monospace, monospace;
}
.input::placeholder { color: #374151; }
.input:focus {
  outline: none;
  border-color: #00e5ff;
  box-shadow: 0 0 0 1px #00e5ff;
}
.btn-primary {
  padding: 0.5rem 1rem;
  background-color: rgba(22, 78, 99, 0.3);
  border: 1px solid rgba(0, 229, 255, 0.6);
  color: #00e5ff;
  font-size: 0.875rem;
  font-family: 'Rajdhani', sans-serif;
  font-weight: 600;
  letter-spacing: 0.1em;
  text-transform: uppercase;
  border-radius: 0.25rem;
  transition: all 0.15s ease;
  box-shadow: 0 0 4px rgba(0, 229, 255, 0.3);
}
.btn-primary:hover { background-color: rgba(22, 78, 99, 0.5); }
</style>
