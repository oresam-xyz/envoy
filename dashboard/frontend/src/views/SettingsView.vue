<script setup lang="ts">
import { ref, reactive, computed, onMounted } from 'vue'
import Toast from '../components/Toast.vue'
import { useToast } from '../composables/useToast'
import type { TargetCompany } from '../types'
import type { Settings, DiscoverySources, DiscoverySourceOverrides, EmailAlertAdapters } from '../types'

const { show: showToast } = useToast()

// ------------------------------------------------------------------
// Tab navigation
// ------------------------------------------------------------------
type SettingsTab = 'application' | 'discovery' | 'email' | 'platforms' | 'credentials' | 'data'
const activeTab = ref<SettingsTab>('application')
const tabs: { id: SettingsTab; label: string }[] = [
  { id: 'application', label: 'Application' },
  { id: 'discovery',   label: 'Discovery' },
  { id: 'email',       label: 'Email' },
  { id: 'platforms',   label: 'Platforms' },
  { id: 'credentials', label: 'Credentials' },
  { id: 'data',        label: 'Data' },
]

// ------------------------------------------------------------------
// Form state
// ------------------------------------------------------------------
const _defaultSources: DiscoverySources = {
  remotive: false, hn_who_is_hiring: false, greenhouse: false,
  lever: false, smartrecruiters: false,
  careerjunction: false, pnet: false, executive_placements: false,
  emerge: false, hire_resolve: false, jobspresso: false, peopleperhour: false, freelancer: false, twine: false, truelancer: false, upwork: false,
  jobicy: false, working_nomads: false,
  arc_dev: false,
  indeed: false,
  hitmarker: false,
}

const form = reactive<Omit<Settings, 'scoring'> & { scoring: { source_auto_disable: boolean } }>({
  scoring: {
    source_auto_disable: false,
  },
  limits: {
    max_applications_per_day: 20,
    min_match_score: 0.6,
    max_per_company: 1,
    submission_delay_min_seconds: 45,
    submission_delay_max_seconds: 90,
    auto_submit_enabled: false,
  },
  application: {
    referral_source: '',
  },
  discovery: {
    sources: { ..._defaultSources },
    source_overrides: Object.fromEntries(
      (Object.keys(_defaultSources) as (keyof DiscoverySources)[]).map(k => [
        k, { auto_submit: null as boolean | null, min_score: null as number | null },
      ])
    ) as DiscoverySourceOverrides,
  },
  email: {
    alert_adapters: {
      careerjunction_alert: true,
      executiveplacements_alert: true,
      fiverr_alert: true,
      freelancer_alert: true,
      twine_alert: true,
      generic_alert: true,
    } as EmailAlertAdapters,
    classifier: {
      confidence_threshold: 0.7,
      llm_fallback: true,
    },
  },
  github_monitor: {
    enabled: false,
    seed_enabled: true,
  },
  gitlab_monitor: {
    enabled: false,
  },
  outreach: {
    enabled: false,
  },
  llm: {
    business_hours_suppress: true,
    business_hours_start: 8,
    business_hours_end: 18,
    business_hours_weekdays_only: true,
  },
})

const errors = ref<Record<string, string>>({})

// ------------------------------------------------------------------
// Credentials
// ------------------------------------------------------------------
interface CredentialEntry {
  key: string
  label: string
  category: string
  is_set: boolean
  inputValue: string
  showValue: boolean
  revealedValue: string
  revealing: boolean
  clearing: boolean
  saving: boolean
}

const credentialsAvailable = ref(true)
const credentials = ref<CredentialEntry[]>([])

const credentialsByCategory = computed(() => {
  const map: Record<string, CredentialEntry[]> = {}
  for (const c of credentials.value) {
    if (!map[c.category]) map[c.category] = []
    map[c.category].push(c)
  }
  return map
})

async function loadCredentials() {
  const res = await fetch('/api/credentials')
  if (!res.ok) return
  const data = await res.json()
  credentialsAvailable.value = data.available
  if (data.available) {
    credentials.value = data.keys.map((k: Omit<CredentialEntry, 'inputValue' | 'showValue' | 'revealedValue' | 'revealing' | 'clearing' | 'saving'>) => ({
      ...k,
      inputValue: '',
      showValue: false,
      revealedValue: '',
      revealing: false,
      clearing: false,
      saving: false,
    }))
  }
}

async function saveCredential(entry: CredentialEntry) {
  if (!entry.inputValue) return
  entry.saving = true
  try {
    const res = await fetch(`/api/credentials/${entry.key}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ value: entry.inputValue }),
    })
    if (res.ok) {
      entry.is_set = true
      entry.inputValue = ''
      entry.showValue = false
      entry.revealedValue = ''
      showToast(`${entry.label} saved`, 'success')
    } else {
      const err = await res.json()
      showToast(err.detail ?? 'Failed to save credential', 'error')
    }
  } catch {
    showToast('Network error', 'error')
  } finally {
    entry.saving = false
  }
}

async function toggleReveal(entry: CredentialEntry) {
  if (entry.showValue) {
    entry.showValue = false
    entry.revealedValue = ''
    return
  }
  if (!entry.is_set) {
    entry.showValue = true
    return
  }
  entry.revealing = true
  try {
    const res = await fetch(`/api/credentials/${entry.key}/reveal`)
    if (res.ok) {
      const data = await res.json()
      entry.revealedValue = data.value
      entry.showValue = true
    } else {
      showToast('Failed to reveal credential', 'error')
    }
  } catch {
    showToast('Network error', 'error')
  } finally {
    entry.revealing = false
  }
}

async function clearCredential(entry: CredentialEntry) {
  const res = await fetch(`/api/credentials/${entry.key}`, { method: 'DELETE' })
  if (res.ok) {
    entry.is_set = false
    entry.clearing = false
    entry.inputValue = ''
    entry.revealedValue = ''
    entry.showValue = false
    showToast(`${entry.label} cleared`, 'success')
  } else {
    showToast('Failed to clear credential', 'error')
    entry.clearing = false
  }
}

// ------------------------------------------------------------------
// Freelance platform bid budgets
// ------------------------------------------------------------------

interface BidBudget {
  platform: string
  proposals_remaining: number
  proposals_per_period: number
  period_days: number
  period_start: string
  updated_at: string
}

const PLATFORM_LABELS: Record<string, string> = {
  upwork:        'Upwork',
  freelancer:    'Freelancer.com',
  truelancer:    'Truelancer',
  peopleperhour: 'PeoplePerHour',
  twine:         'Twine',
}

const bidBudgets = ref<BidBudget[]>([])
const bidEditState = ref<Record<string, { remaining: number; per_period: number; saving: boolean }>>({})

async function loadBidBudgets() {
  try {
    const res = await fetch('/api/settings/bid-budgets')
    if (!res.ok) return
    const data = await res.json()
    bidBudgets.value = data.budgets ?? []
    for (const b of bidBudgets.value) {
      bidEditState.value[b.platform] = {
        remaining:  b.proposals_remaining,
        per_period: b.proposals_per_period,
        saving: false,
      }
    }
  } catch { /* network error — silently ignore */ }
}

function daysLeftInPeriod(budget: BidBudget): number {
  const start = new Date(budget.period_start)
  const end = new Date(start)
  end.setDate(end.getDate() + budget.period_days)
  const now = new Date()
  return Math.max(0, Math.ceil((end.getTime() - now.getTime()) / 86_400_000))
}

async function saveBidBudget(platform: string) {
  const edit = bidEditState.value[platform]
  if (!edit) return
  edit.saving = true
  try {
    const res = await fetch(`/api/settings/bid-budgets/${platform}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        proposals_remaining:  edit.remaining,
        proposals_per_period: edit.per_period,
      }),
    })
    if (res.ok) {
      const updated: BidBudget = await res.json()
      const idx = bidBudgets.value.findIndex(b => b.platform === platform)
      if (idx !== -1) bidBudgets.value[idx] = updated
      showToast(`${PLATFORM_LABELS[platform] ?? platform} budget saved`, 'success')
    } else {
      showToast('Failed to save bid budget', 'error')
    }
  } catch {
    showToast('Network error', 'error')
  } finally {
    edit.saving = false
  }
}

async function resetBidPeriod(platform: string) {
  const edit = bidEditState.value[platform]
  if (!edit) return
  edit.saving = true
  try {
    const res = await fetch(`/api/settings/bid-budgets/${platform}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reset_period: true, proposals_remaining: edit.per_period }),
    })
    if (res.ok) {
      const updated: BidBudget = await res.json()
      const idx = bidBudgets.value.findIndex(b => b.platform === platform)
      if (idx !== -1) bidBudgets.value[idx] = updated
      edit.remaining = updated.proposals_remaining
      showToast(`${PLATFORM_LABELS[platform] ?? platform} period reset`, 'success')
    } else {
      showToast('Failed to reset period', 'error')
    }
  } catch {
    showToast('Network error', 'error')
  } finally {
    edit.saving = false
  }
}

// ------------------------------------------------------------------
// Data management
// ------------------------------------------------------------------
const confirmPending = ref<string | null>(null)
const nukeConfirm = ref('')
const isDeleting = ref(false)

const _CATEGORY_LABELS: Record<string, string> = {
  candidate: 'candidate data',
  applications: 'application data',
  jobs: 'job & company data',
  system: 'system caches & settings',
  all: 'EVERYTHING',
}

async function executeDelete(category: string) {
  isDeleting.value = true
  try {
    const body = category === 'all' ? { confirm: 'RESET' } : {}
    const res = await fetch(`/api/settings/data/${category}`, {
      method: 'DELETE',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
    if (res.ok) {
      const data = await res.json()
      const total = Object.values(data.deleted as Record<string, unknown>)
        .filter((v): v is number => typeof v === 'number')
        .reduce((a, b) => a + b, 0)
      showToast(`Deleted ${total} records from ${_CATEGORY_LABELS[category]}`, 'success')
    } else {
      showToast('Delete failed — check API logs', 'error')
    }
  } catch {
    showToast('Network error during delete', 'error')
  } finally {
    isDeleting.value = false
    confirmPending.value = null
    nukeConfirm.value = ''
  }
}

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
  { key: 'jobspresso',          label: 'Jobspresso' },
  { key: 'peopleperhour',       label: 'PeoplePerHour' },
  { key: 'freelancer',          label: 'Freelancer.com' },
  { key: 'twine',               label: 'Twine' },
  { key: 'truelancer',          label: 'Truelancer' },
  { key: 'upwork',              label: 'Upwork' },
  { key: 'jobicy',              label: 'Jobicy' },
  { key: 'working_nomads',      label: 'Working Nomads' },
  { key: 'arc_dev',             label: 'Arc.dev' },
  { key: 'indeed',              label: 'Indeed ZA' },
  { key: 'hitmarker',          label: 'Hitmarker' },
]

const allSourcesEnabled = computed(() =>
  sourceList.every(({ key }) => form.discovery!.sources[key])
)

// Sources whose dedicated ATS adapter supports auto-submit (populated from API).
const autoSubmitSources = ref<Set<string>>(new Set())

const emailAlertAdapterList: { key: keyof EmailAlertAdapters; label: string }[] = [
  { key: 'careerjunction_alert',      label: 'Career Junction Alerts' },
  { key: 'executiveplacements_alert', label: 'Executive Placements Alerts' },
  { key: 'fiverr_alert',              label: 'Fiverr Inquiries' },
  { key: 'freelancer_alert',          label: 'Freelancer Notifications' },
  { key: 'twine_alert',               label: 'Twine Job Alerts' },
  { key: 'generic_alert',             label: 'Generic Job Alert (LLM catch-all)' },
]

function toggleAllSources() {
  const enable = !allSourcesEnabled.value
  for (const { key } of sourceList) {
    form.discovery!.sources[key] = enable
  }
}

// ------------------------------------------------------------------
// Load / Save
// ------------------------------------------------------------------
async function loadSettings() {
  const res = await fetch('/api/settings')
  if (!res.ok) return
  const data: Settings = await res.json()
  if (data.scoring) {
    form.scoring.source_auto_disable = data.scoring.source_auto_disable ?? false
  }
  Object.assign(form.limits, data.limits)
  Object.assign(form.application, {
    referral_source: data.application?.referral_source ?? '',
  })
  if (data.discovery?.sources) {
    Object.assign(form.discovery!.sources, data.discovery.sources)
  }
  if (data.discovery?.auto_submit_sources) {
    autoSubmitSources.value = new Set(data.discovery.auto_submit_sources)
  }
  if (data.discovery?.source_overrides) {
    for (const k of Object.keys(_defaultSources) as (keyof DiscoverySources)[]) {
      const ov = data.discovery.source_overrides[k]
      if (ov) {
        form.discovery!.source_overrides![k] = {
          auto_submit: ov.auto_submit ?? null,
          min_score: ov.min_score ?? null,
        }
      }
    }
  }
  if (data.email) {
    if (data.email.alert_adapters) {
      Object.assign(form.email!.alert_adapters, data.email.alert_adapters)
    }
    if (data.email.classifier) {
      Object.assign(form.email!.classifier, data.email.classifier)
    }
  }
  if (data.github_monitor && form.github_monitor) {
    Object.assign(form.github_monitor, data.github_monitor)
  }
  if (data.gitlab_monitor && form.gitlab_monitor) {
    Object.assign(form.gitlab_monitor, data.gitlab_monitor)
  }
  if (data.outreach && form.outreach) {
    Object.assign(form.outreach, data.outreach)
  }
  if (data.llm && form.llm) {
    Object.assign(form.llm, data.llm)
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

// ------------------------------------------------------------------
// Source health
// ------------------------------------------------------------------
interface SourceHealthEntry {
  scored_count: number
  qualifying_count: number
  avg_score: number | null
  flagged: boolean   // true when qualifying_count === 0
  low_avg: boolean   // true when avg_score < 0.4
}
const sourceHealth = ref<Record<string, SourceHealthEntry>>({})

async function loadSourceHealth() {
  try {
    const res = await fetch('/api/settings/source-health')
    if (!res.ok) return
    const data = await res.json()
    const map: Record<string, SourceHealthEntry> = {}
    for (const s of data.sources) map[s.source] = s
    sourceHealth.value = map
  } catch { /* silently ignore */ }
}

// ------------------------------------------------------------------
// LLM cost tracking
// ------------------------------------------------------------------
interface LlmPeriod { input_tokens: number; output_tokens: number; calls: number; cost_usd: number }
interface LlmCostSummary {
  today: LlmPeriod
  this_month: LlmPeriod
  all_time: LlmPeriod
  daily: { date: string; calls: number; cost_usd: number }[]
}
const llmCost = ref<LlmCostSummary | null>(null)

async function loadLlmCost() {
  try {
    const res = await fetch('/api/settings/llm-cost')
    if (!res.ok) return
    llmCost.value = await res.json()
  } catch { /* silently ignore */ }
}

// ------------------------------------------------------------------
// Target Companies
// ------------------------------------------------------------------
const targetCompanies = ref<TargetCompany[]>([])
const tcAddForm = reactive({ name: '', domain: '', careers_url: '', ats_type: '', ats_token: '' })
const tcAddLoading = ref(false)
const tcDetectingId = ref<number | null>(null)

async function loadTargetCompanies() {
  const res = await fetch('/api/target-companies')
  if (res.ok) targetCompanies.value = await res.json()
}

async function addTargetCompany() {
  if (!tcAddForm.name.trim()) return
  tcAddLoading.value = true
  try {
    const res = await fetch('/api/target-companies', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name: tcAddForm.name.trim(),
        domain: tcAddForm.domain.trim() || null,
        careers_url: tcAddForm.careers_url.trim() || null,
        ats_type: tcAddForm.ats_type || null,
        ats_token: tcAddForm.ats_token.trim() || null,
      }),
    })
    if (res.ok) {
      Object.assign(tcAddForm, { name: '', domain: '', careers_url: '', ats_type: '', ats_token: '' })
      await loadTargetCompanies()
      showToast('Company added', 'success')
    }
  } finally {
    tcAddLoading.value = false
  }
}

async function toggleTargetCompany(company: TargetCompany) {
  await fetch(`/api/target-companies/${company.id}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled: !company.enabled }),
  })
  await loadTargetCompanies()
}

async function deleteTargetCompany(id: number) {
  await fetch(`/api/target-companies/${id}`, { method: 'DELETE' })
  await loadTargetCompanies()
}

async function redetectAts(company: TargetCompany) {
  tcDetectingId.value = company.id
  try {
    await fetch(`/api/target-companies/${company.id}/detect`, { method: 'POST' })
    await loadTargetCompanies()
  } finally {
    tcDetectingId.value = null
  }
}

onMounted(() => { loadSettings(); loadCredentials(); loadBidBudgets(); loadSourceHealth(); loadLlmCost(); loadTargetCompanies() })
</script>

<template>
  <div class="flex flex-col h-full overflow-y-auto bg-gray-950 text-gray-100">
    <Toast />

    <div class="max-w-2xl w-full mx-auto px-6 py-8">
      <h1 class="text-2xl font-cyber font-bold text-cyber-cyan text-glow-cyan tracking-widest uppercase mb-6">Settings</h1>

      <!-- Tab bar -->
      <div class="tab-bar">
        <button
          v-for="tab in tabs"
          :key="tab.id"
          class="tab-btn"
          :class="activeTab === tab.id ? 'tab-btn--active' : ''"
          @click="activeTab = tab.id"
        >{{ tab.label }}</button>
      </div>

      <!-- Validation error banner (visible on any tab) -->
      <div v-if="Object.keys(errors).length" class="bg-cyber-magenta/10 border border-cyber-magenta/50 rounded p-3 text-sm text-cyber-magenta space-y-1 font-mono mb-8">
        <p v-for="(msg, key) in errors" :key="key">{{ msg }}</p>
      </div>

      <!-- ============================================================ -->
      <!-- Tab: Application -->
      <!-- ============================================================ -->
      <div v-if="activeTab === 'application'" class="space-y-8">

        <!-- Limits -->
        <div>
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-4">Limits</h3>

          <div class="flex items-center gap-4">
            <label class="w-48 text-sm text-gray-300 font-cyber tracking-wide">Max applications / day</label>
            <input v-model.number="form.limits.max_applications_per_day" type="number" min="0" max="500" class="input w-28" />
          </div>
          <p class="text-xs text-gray-600 mt-2 mb-5 ml-52 font-mono">Set to 0 to disable the daily limit</p>

          <div class="flex items-center gap-4">
            <label class="w-48 text-sm text-gray-300 font-cyber tracking-wide">Max per company / 30 days</label>
            <input v-model.number="form.limits.max_per_company" type="number" min="0" max="50" class="input w-28" />
          </div>
          <p class="text-xs text-gray-600 mt-2 mb-5 ml-52 font-mono">Set to 0 to disable. Recruiter boards (Hire Resolve, EP, e-Merge) are always exempt.</p>

          <div class="flex items-center gap-4">
            <label class="w-48 text-sm text-gray-300 font-cyber tracking-wide">Submission delay (sec)</label>
            <div class="flex items-center gap-2">
              <input v-model.number="form.limits.submission_delay_min_seconds" type="number" min="0" max="300" class="input w-20" placeholder="min" />
              <span class="text-gray-500 font-mono text-xs">–</span>
              <input v-model.number="form.limits.submission_delay_max_seconds" type="number" min="0" max="600" class="input w-20" placeholder="max" />
            </div>
          </div>
          <p class="text-xs text-gray-600 mt-2 ml-52 font-mono">Random delay between submissions. Set both to 0 to disable.</p>

          <div class="flex items-center justify-between mt-5">
            <div>
              <span class="text-sm text-gray-300 font-cyber tracking-wide">Auto-Submit Applications</span>
              <p class="text-xs text-gray-600 mt-0.5 font-mono">
                Automatically submit after prep for Email, Hire Resolve, EP, and Lever.
                Freelance platforms always require manual approval regardless of this setting.
              </p>
            </div>
            <button
              type="button"
              class="relative inline-flex h-6 w-11 flex-shrink-0 items-center rounded-full transition-colors focus:outline-none ml-4"
              :class="form.limits.auto_submit_enabled ? 'bg-cyber-cyan' : 'bg-gray-700'"
              @click="form.limits.auto_submit_enabled = !form.limits.auto_submit_enabled"
            >
              <span
                class="inline-block h-4 w-4 transform rounded-full transition-transform"
                :class="form.limits.auto_submit_enabled ? 'translate-x-6 bg-black' : 'translate-x-1 bg-gray-400'"
              />
            </button>
          </div>
        </div>

        <!-- Submission -->
        <div>
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-4">Submission</h3>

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
        </div>

        <!-- LLM Spend -->
        <div v-if="llmCost && llmCost.all_time.calls > 0">
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">LLM Spend</h3>
          <div class="grid grid-cols-3 gap-3 mb-3">
            <div class="bg-gray-900 border border-gray-800 rounded p-3 text-center">
              <p class="text-xs text-gray-500 font-cyber tracking-wide mb-1">Today</p>
              <p class="text-lg font-mono text-cyber-cyan">${{ llmCost.today.cost_usd.toFixed(4) }}</p>
              <p class="text-xs text-gray-600 font-mono">{{ llmCost.today.calls }} calls</p>
            </div>
            <div class="bg-gray-900 border border-gray-800 rounded p-3 text-center">
              <p class="text-xs text-gray-500 font-cyber tracking-wide mb-1">This Month</p>
              <p class="text-lg font-mono text-cyber-cyan">${{ llmCost.this_month.cost_usd.toFixed(4) }}</p>
              <p class="text-xs text-gray-600 font-mono">{{ llmCost.this_month.calls }} calls</p>
            </div>
            <div class="bg-gray-900 border border-gray-800 rounded p-3 text-center">
              <p class="text-xs text-gray-500 font-cyber tracking-wide mb-1">All Time</p>
              <p class="text-lg font-mono text-cyber-cyan">${{ llmCost.all_time.cost_usd.toFixed(4) }}</p>
              <p class="text-xs text-gray-600 font-mono">{{ llmCost.all_time.calls }} calls</p>
            </div>
          </div>
          <p class="text-xs text-gray-700 font-mono text-right">Haiku · $0.80/M in · $4.00/M out</p>
        </div>

        <!-- LLM Schedule -->
        <div>
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">LLM Schedule</h3>
          <p class="text-xs text-gray-600 mb-4 font-mono">
            Suppress automated LLM calls (scoring, cover letters, answers) during business hours to avoid competing with interactive use.
          </p>
          <div class="space-y-4">
            <div class="flex items-center justify-between">
              <div>
                <span class="text-sm text-gray-300 font-cyber tracking-wide">Suppress During Business Hours</span>
                <p class="text-xs text-gray-600 mt-0.5 font-mono">Pause background LLM tasks during the configured window.</p>
              </div>
              <button
                type="button"
                class="relative inline-flex h-6 w-11 flex-shrink-0 items-center rounded-full transition-colors focus:outline-none ml-4"
                :class="form.llm!.business_hours_suppress ? 'bg-cyber-cyan' : 'bg-gray-700'"
                @click="form.llm!.business_hours_suppress = !form.llm!.business_hours_suppress"
              >
                <span
                  class="inline-block h-4 w-4 transform rounded-full transition-transform"
                  :class="form.llm!.business_hours_suppress ? 'translate-x-6 bg-black' : 'translate-x-1 bg-gray-400'"
                />
              </button>
            </div>
            <div v-if="form.llm!.business_hours_suppress" class="space-y-3 pl-0">
              <div class="flex items-center gap-4">
                <label class="w-48 text-sm text-gray-300 font-cyber tracking-wide">Window Start (hour)</label>
                <input v-model.number="form.llm!.business_hours_start" type="number" min="0" max="23" class="input w-20" />
                <span class="text-xs text-gray-600 font-mono">0–23, SAST</span>
              </div>
              <div class="flex items-center gap-4">
                <label class="w-48 text-sm text-gray-300 font-cyber tracking-wide">Window End (hour)</label>
                <input v-model.number="form.llm!.business_hours_end" type="number" min="0" max="23" class="input w-20" />
                <span class="text-xs text-gray-600 font-mono">exclusive</span>
              </div>
              <div class="flex items-center justify-between">
                <div>
                  <span class="text-sm text-gray-300 font-cyber tracking-wide">Weekdays Only</span>
                  <p class="text-xs text-gray-600 mt-0.5 font-mono">Always run on weekends regardless of the window.</p>
                </div>
                <button
                  type="button"
                  class="relative inline-flex h-6 w-11 flex-shrink-0 items-center rounded-full transition-colors focus:outline-none ml-4"
                  :class="form.llm!.business_hours_weekdays_only ? 'bg-cyber-cyan' : 'bg-gray-700'"
                  @click="form.llm!.business_hours_weekdays_only = !form.llm!.business_hours_weekdays_only"
                >
                  <span
                    class="inline-block h-4 w-4 transform rounded-full transition-transform"
                    :class="form.llm!.business_hours_weekdays_only ? 'translate-x-6 bg-black' : 'translate-x-1 bg-gray-400'"
                  />
                </button>
              </div>
            </div>
          </div>
        </div>

        <button @click="saveSettings" class="btn-primary w-full">Save Settings</button>
      </div>

      <!-- ============================================================ -->
      <!-- Tab: Discovery -->
      <!-- ============================================================ -->
      <div v-else-if="activeTab === 'discovery'" class="space-y-6">
        <!-- Target Companies -->
        <div class="border border-gray-800 rounded p-4 bg-gray-900/50 space-y-3">
          <p class="text-sm font-cyber text-gray-300 tracking-wide uppercase">Target Companies</p>
          <p class="text-xs text-gray-500 leading-relaxed">Pin companies to monitor directly. Greenhouse, Lever, and SmartRecruiters boards are fetched automatically on the next discovery run.</p>

          <!-- Add form -->
          <div class="grid grid-cols-2 gap-3">
            <input
              v-model="tcAddForm.name"
              placeholder="Company name *"
              class="bg-gray-900 border border-gray-700 rounded px-3 py-1.5 text-sm text-gray-200 placeholder-gray-600 focus:outline-none focus:border-cyber-cyan/60 w-full"
            />
            <input
              v-model="tcAddForm.domain"
              placeholder="Domain (e.g. stripe.com)"
              class="bg-gray-900 border border-gray-700 rounded px-3 py-1.5 text-sm text-gray-200 placeholder-gray-600 focus:outline-none focus:border-cyber-cyan/60 w-full"
            />
          </div>
          <input
            v-model="tcAddForm.careers_url"
            placeholder="Careers URL — triggers ATS auto-detection"
            class="bg-gray-900 border border-gray-700 rounded px-3 py-1.5 text-sm text-gray-200 placeholder-gray-600 focus:outline-none focus:border-cyber-cyan/60 w-full"
          />
          <div class="grid grid-cols-2 gap-3">
            <select
              v-model="tcAddForm.ats_type"
              class="bg-gray-900 border border-gray-700 rounded px-3 py-1.5 text-sm text-gray-200 focus:outline-none focus:border-cyber-cyan/60 w-full"
            >
              <option value="">ATS type (auto-detect)</option>
              <option value="greenhouse">Greenhouse</option>
              <option value="lever">Lever</option>
              <option value="smartrecruiters">SmartRecruiters</option>
            </select>
            <input
              v-model="tcAddForm.ats_token"
              placeholder="Board token / slug (optional override)"
              class="bg-gray-900 border border-gray-700 rounded px-3 py-1.5 text-sm text-gray-200 placeholder-gray-600 focus:outline-none focus:border-cyber-cyan/60 w-full"
            />
          </div>
          <button
            @click="addTargetCompany"
            :disabled="!tcAddForm.name.trim() || tcAddLoading"
            class="px-4 py-1.5 text-xs font-cyber font-semibold tracking-widest uppercase rounded border border-cyber-cyan/40 bg-cyber-cyan/10 text-cyber-cyan hover:bg-cyber-cyan/20 disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
          >
            {{ tcAddLoading ? 'Adding…' : 'Add' }}
          </button>

          <!-- Company list -->
          <div v-if="targetCompanies.length > 0" class="space-y-0 pt-1">
            <div
              v-for="company in targetCompanies"
              :key="company.id"
              class="flex items-center gap-3 py-2 border-b border-gray-800/40 last:border-0"
            >
              <div class="flex-1 min-w-0">
                <div class="flex items-center gap-2 flex-wrap">
                  <span class="text-sm text-gray-200 font-cyber">{{ company.name }}</span>
                  <span v-if="company.domain" class="text-xs text-gray-500 font-mono">{{ company.domain }}</span>
                  <span
                    v-if="company.ats_type"
                    class="text-xs font-mono px-1.5 py-0.5 rounded border bg-cyber-cyan/10 text-cyber-cyan border-cyber-cyan/30"
                  >{{ company.ats_type }}</span>
                  <span
                    v-else
                    class="text-xs font-mono px-1.5 py-0.5 rounded border bg-yellow-500/10 text-yellow-400 border-yellow-500/30"
                  >unresolved</span>
                  <span v-if="company.ats_token" class="text-xs text-gray-600 font-mono">{{ company.ats_token }}</span>
                </div>
              </div>
              <div class="flex items-center gap-3 flex-shrink-0">
                <button
                  v-if="company.careers_url"
                  @click="redetectAts(company)"
                  :disabled="tcDetectingId === company.id"
                  title="Re-run ATS detection"
                  class="text-xs text-gray-500 hover:text-gray-300 font-mono disabled:opacity-30 transition-colors"
                >{{ tcDetectingId === company.id ? '…' : '⟳' }}</button>
                <button
                  type="button"
                  @click="toggleTargetCompany(company)"
                  :class="['relative inline-flex h-4 w-7 items-center rounded-full transition-colors flex-shrink-0', company.enabled ? 'bg-cyber-cyan/70' : 'bg-gray-700']"
                >
                  <span :class="['inline-block h-3 w-3 transform rounded-full bg-white transition-transform', company.enabled ? 'translate-x-3.5' : 'translate-x-0.5']" />
                </button>
                <button
                  @click="deleteTargetCompany(company.id)"
                  title="Remove"
                  class="text-xs text-gray-600 hover:text-red-400 font-mono transition-colors"
                >×</button>
              </div>
            </div>
          </div>
        </div>

        <p class="text-xs text-gray-500">
          Enable or disable job boards. Takes effect on the next discovery run.
        </p>

        <!-- Source health auto-suppression -->
        <div class="border border-gray-800 rounded p-4 bg-gray-900/50">
          <div class="flex items-start justify-between gap-4">
            <div>
              <span class="text-sm text-gray-300 font-cyber tracking-wide">Auto-suppress low-quality sources</span>
              <p class="text-xs text-gray-500 mt-1">
                Automatically disables discovery sources that have produced zero qualifying jobs (requires ≥100 scored jobs).
                Sources that contribute at least one qualifying job are preserved, even if noisy.
              </p>
            </div>
            <button
              type="button"
              class="flex-shrink-0 relative inline-flex h-6 w-11 items-center rounded-full transition-colors focus:outline-none"
              :class="form.scoring.source_auto_disable ? 'bg-cyber-cyan' : 'bg-gray-700'"
              @click="form.scoring.source_auto_disable = !form.scoring.source_auto_disable"
            >
              <span
                class="inline-block h-4 w-4 transform rounded-full transition-transform"
                :class="form.scoring.source_auto_disable ? 'translate-x-6 bg-black' : 'translate-x-1 bg-gray-400'"
              />
            </button>
          </div>
        </div>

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
          <div v-for="{ key, label } in sourceList" :key="key" class="flex items-center gap-3 py-2.5 border-b border-gray-800/40 last:border-0">
            <!-- Source name + health badges -->
            <div class="flex items-center gap-2 flex-wrap flex-1 min-w-0">
              <span class="text-sm text-gray-300 font-cyber tracking-wide">{{ label }}</span>
              <template v-if="sourceHealth[key]">
                <span
                  v-if="sourceHealth[key].flagged"
                  class="text-xs font-mono px-1.5 py-0.5 rounded border bg-cyber-magenta/20 text-cyber-magenta border-cyber-magenta/40"
                >⚠ 0 qualifying</span>
                <span
                  v-else-if="sourceHealth[key].low_avg"
                  class="text-xs font-mono px-1.5 py-0.5 rounded border bg-cyber-amber/20 text-cyber-amber border-cyber-amber/40"
                >avg {{ sourceHealth[key].avg_score?.toFixed(2) }}</span>
                <span
                  v-else
                  class="text-xs font-mono text-gray-600"
                >avg {{ sourceHealth[key].avg_score?.toFixed(2) }}</span>
              </template>
            </div>
            <!-- Per-source overrides + enable toggle — all on one line -->
            <div class="flex items-center gap-2 flex-shrink-0">
              <select
                v-if="autoSubmitSources.has(key)"
                class="src-override-select"
                :class="{ 'src-override-select--set': form.discovery!.source_overrides![key]?.auto_submit !== null && form.discovery!.source_overrides![key]?.auto_submit !== undefined }"
                title="Auto-apply override"
                :value="form.discovery!.source_overrides![key]?.auto_submit == null ? '' : String(form.discovery!.source_overrides![key]?.auto_submit)"
                @change="(e: Event) => {
                  const v = (e.target as HTMLSelectElement).value
                  form.discovery!.source_overrides![key] = {
                    ...form.discovery!.source_overrides![key],
                    min_score: form.discovery!.source_overrides![key]?.min_score ?? null,
                    auto_submit: v === '' ? null : v === 'true',
                  }
                }"
              >
                <option value="">auto</option>
                <option value="true">on</option>
                <option value="false">off</option>
              </select>
              <input
                type="number" min="0" max="1" step="0.05"
                placeholder="score"
                class="src-override-input"
                :class="{ 'src-override-input--set': form.discovery!.source_overrides![key]?.min_score !== null && form.discovery!.source_overrides![key]?.min_score !== undefined }"
                :title="`Min score (global: ${form.limits.min_match_score})`"
                :value="form.discovery!.source_overrides![key]?.min_score ?? ''"
                @input="(e: Event) => {
                  const v = (e.target as HTMLInputElement).value
                  form.discovery!.source_overrides![key] = {
                    ...form.discovery!.source_overrides![key],
                    auto_submit: form.discovery!.source_overrides![key]?.auto_submit ?? null,
                    min_score: v === '' ? null : parseFloat(v),
                  }
                }"
              />
              <button
                type="button"
                class="flex-shrink-0 relative inline-flex h-6 w-11 items-center rounded-full transition-colors focus:outline-none"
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
        </div>

        <!-- GitHub Org Monitor -->
        <div>
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">GitHub Org Monitor</h3>
          <p class="text-xs text-gray-600 mb-4">
            Polls GitHub org activity (new repos, team changes) for companies in the DB and adds pre-hiring signals to scoring.
            Requires a <code class="text-cyber-cyan">github_token</code> credential to be set.
          </p>
          <div class="flex items-center justify-between">
            <span class="text-sm text-gray-300 font-cyber tracking-wide">Enabled</span>
            <button
              type="button"
              class="relative inline-flex h-6 w-11 flex-shrink-0 items-center rounded-full transition-colors focus:outline-none"
              :class="form.github_monitor!.enabled ? 'bg-cyber-cyan' : 'bg-gray-700'"
              @click="form.github_monitor!.enabled = !form.github_monitor!.enabled"
            >
              <span
                class="inline-block h-4 w-4 transform rounded-full transition-transform"
                :class="form.github_monitor!.enabled ? 'translate-x-6 bg-black' : 'translate-x-1 bg-gray-400'"
              />
            </button>
          </div>
          <div class="flex items-center justify-between mt-3">
            <div>
              <span class="text-sm text-gray-300 font-cyber tracking-wide">Seed from GitHub Search</span>
              <p class="text-xs text-gray-600 mt-0.5">Weekly: discovers orgs active in your tech stack before they post jobs.</p>
            </div>
            <button
              type="button"
              class="relative inline-flex h-6 w-11 flex-shrink-0 cursor-pointer items-center rounded-full transition-colors focus:outline-none"
              :class="form.github_monitor!.seed_enabled ? 'bg-cyber-cyan' : 'bg-gray-700'"
              @click="form.github_monitor!.seed_enabled = !form.github_monitor!.seed_enabled"
            >
              <span
                class="inline-block h-4 w-4 transform rounded-full transition-transform"
                :class="form.github_monitor!.seed_enabled ? 'translate-x-6 bg-black' : 'translate-x-1 bg-gray-400'"
              />
            </button>
          </div>
        </div>

        <!-- GitLab Org Monitor -->
        <div>
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">GitLab Org Monitor</h3>
          <p class="text-xs text-gray-600 mb-4">
            Polls GitLab group activity (new projects, member changes) for companies in the DB and adds pre-hiring signals to scoring.
            Requires a <code class="text-cyber-cyan">gitlab_token</code> credential to be set (PAT with read_api scope).
          </p>
          <div class="flex items-center justify-between">
            <span class="text-sm text-gray-300 font-cyber tracking-wide">Enabled</span>
            <button
              type="button"
              class="relative inline-flex h-6 w-11 flex-shrink-0 items-center rounded-full transition-colors focus:outline-none"
              :class="form.gitlab_monitor!.enabled ? 'bg-cyber-cyan' : 'bg-gray-700'"
              @click="form.gitlab_monitor!.enabled = !form.gitlab_monitor!.enabled"
            >
              <span
                class="inline-block h-4 w-4 transform rounded-full transition-transform"
                :class="form.gitlab_monitor!.enabled ? 'translate-x-6 bg-black' : 'translate-x-1 bg-gray-400'"
              />
            </button>
          </div>
        </div>

        <!-- Proactive Outreach -->
        <div>
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">Proactive Outreach</h3>
          <p class="text-xs text-gray-600 mb-4">
            When VCS signals (GitHub or GitLab) fire for a company with no active job posting, finds a contact email,
            drafts a signal-anchored cold email, and queues it for review. Requires VCS credentials and Gmail credentials.
          </p>
          <div class="flex items-center justify-between">
            <span class="text-sm text-gray-300 font-cyber tracking-wide">Enabled</span>
            <button
              type="button"
              class="relative inline-flex h-6 w-11 flex-shrink-0 items-center rounded-full transition-colors focus:outline-none"
              :class="form.outreach!.enabled ? 'bg-cyber-cyan' : 'bg-gray-700'"
              @click="form.outreach!.enabled = !form.outreach!.enabled"
            >
              <span
                class="inline-block h-4 w-4 transform rounded-full transition-transform"
                :class="form.outreach!.enabled ? 'translate-x-6 bg-black' : 'translate-x-1 bg-gray-400'"
              />
            </button>
          </div>
        </div>

        <button @click="saveSettings" class="btn-primary w-full">Save Settings</button>
      </div>

      <!-- ============================================================ -->
      <!-- Tab: Email -->
      <!-- ============================================================ -->
      <div v-else-if="activeTab === 'email'" class="space-y-8">
        <p class="text-xs text-gray-500">
          Control which job-alert email adapters are active and tune the classification engine.
        </p>

        <!-- Alert Adapters -->
        <div>
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">Alert Adapters</h3>
          <p class="text-xs text-gray-600 mb-4">Disable an adapter to stop parsing that source's automated emails as job alerts (they'll fall through to normal classification instead).</p>
          <div class="space-y-3">
            <div v-for="{ key, label } in emailAlertAdapterList" :key="key" class="flex items-center justify-between">
              <span class="text-sm text-gray-300 font-cyber tracking-wide">{{ label }}</span>
              <button
                type="button"
                class="relative inline-flex h-6 w-11 flex-shrink-0 items-center rounded-full transition-colors focus:outline-none"
                :class="form.email!.alert_adapters[key] ? 'bg-cyber-cyan' : 'bg-gray-700'"
                @click="form.email!.alert_adapters[key] = !form.email!.alert_adapters[key]"
              >
                <span
                  class="inline-block h-4 w-4 transform rounded-full transition-transform"
                  :class="form.email!.alert_adapters[key] ? 'translate-x-6 bg-black' : 'translate-x-1 bg-gray-400'"
                />
              </button>
            </div>
          </div>
        </div>

        <!-- Classifier -->
        <div>
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">Classifier</h3>
          <div class="space-y-5">
            <!-- Confidence threshold slider -->
            <div>
              <div class="flex items-center justify-between mb-1">
                <label class="text-sm text-gray-300 font-cyber tracking-wide">Confidence Threshold</label>
                <span class="text-cyber-cyan font-mono text-sm">{{ form.email!.classifier.confidence_threshold.toFixed(2) }}</span>
              </div>
              <input
                type="range" min="0.5" max="0.9" step="0.05"
                :value="form.email!.classifier.confidence_threshold"
                @input="form.email!.classifier.confidence_threshold = parseFloat(($event.target as HTMLInputElement).value)"
                class="w-full accent-cyber-cyan"
              />
              <p class="text-xs text-gray-600 mt-1">Minimum confidence for a classification to update application state and trigger notifications. Below this, the result is logged but no state change occurs.</p>
            </div>

            <!-- LLM fallback toggle -->
            <div class="flex items-center justify-between">
              <div>
                <span class="text-sm text-gray-300 font-cyber tracking-wide">LLM Fallback</span>
                <p class="text-xs text-gray-600 mt-0.5">When disabled, only keyword heuristics are used — faster but less accurate on ambiguous emails.</p>
              </div>
              <button
                type="button"
                class="relative inline-flex h-6 w-11 flex-shrink-0 items-center rounded-full transition-colors focus:outline-none ml-4"
                :class="form.email!.classifier.llm_fallback ? 'bg-cyber-cyan' : 'bg-gray-700'"
                @click="form.email!.classifier.llm_fallback = !form.email!.classifier.llm_fallback"
              >
                <span
                  class="inline-block h-4 w-4 transform rounded-full transition-transform"
                  :class="form.email!.classifier.llm_fallback ? 'translate-x-6 bg-black' : 'translate-x-1 bg-gray-400'"
                />
              </button>
            </div>
          </div>
        </div>

        <button @click="saveSettings" class="btn-primary w-full">Save Settings</button>
      </div>

      <!-- ============================================================ -->
      <!-- Tab: Platforms — Freelance bid budgets                       -->
      <!-- ============================================================ -->
      <div v-else-if="activeTab === 'platforms'" class="space-y-6">
        <p class="text-xs text-gray-500">
          Track how many proposals you have left for each bid-limited freelance platform.
          The orchestrator skips a platform's jobs when the budget hits zero and resets
          the count automatically when the period rolls over.
        </p>

        <div v-if="bidBudgets.length === 0" class="text-xs text-gray-600 font-mono py-4 text-center">
          No budget data — run the orchestrator once to initialise.
        </div>

        <div v-for="budget in bidBudgets" :key="budget.platform" class="border border-gray-800 rounded p-4 space-y-4">
          <!-- Header row -->
          <div class="flex items-center justify-between">
            <span class="text-sm font-cyber font-semibold tracking-wide"
                  :class="budget.proposals_remaining === 0 ? 'text-cyber-magenta' : 'text-cyber-cyan'">
              {{ PLATFORM_LABELS[budget.platform] ?? budget.platform }}
            </span>
            <span class="font-mono text-xs"
                  :class="budget.proposals_remaining === 0 ? 'text-cyber-magenta' : 'text-cyber-green'">
              {{ budget.proposals_remaining === 0 ? 'EXHAUSTED' : `${budget.proposals_remaining} remaining` }}
            </span>
          </div>

          <!-- Progress bar -->
          <div class="w-full bg-gray-800 rounded-full h-1.5">
            <div
              class="h-1.5 rounded-full transition-all"
              :class="budget.proposals_remaining === 0 ? 'bg-cyber-magenta' : 'bg-cyber-cyan'"
              :style="`width: ${Math.round((budget.proposals_remaining / budget.proposals_per_period) * 100)}%`"
            />
          </div>

          <!-- Stats row -->
          <div class="flex gap-6 text-xs font-mono text-gray-500">
            <span>Period: {{ budget.period_days }} days</span>
            <span>Resets in: {{ daysLeftInPeriod(budget) }} days</span>
            <span>Allocation: {{ budget.proposals_per_period }}/period</span>
          </div>

          <!-- Edit fields -->
          <div v-if="bidEditState[budget.platform]" class="flex flex-wrap items-end gap-3 pt-1">
            <div class="flex flex-col gap-1">
              <label class="text-xs text-gray-500 font-cyber tracking-wide">Remaining now</label>
              <input
                v-model.number="bidEditState[budget.platform].remaining"
                type="number" min="0" :max="bidEditState[budget.platform].per_period * 5"
                class="input w-24"
              />
            </div>
            <div class="flex flex-col gap-1">
              <label class="text-xs text-gray-500 font-cyber tracking-wide">Per period</label>
              <input
                v-model.number="bidEditState[budget.platform].per_period"
                type="number" min="1" max="500"
                class="input w-24"
              />
            </div>
            <button
              class="btn-primary text-sm px-4 py-2 self-end"
              :disabled="bidEditState[budget.platform].saving"
              @click="saveBidBudget(budget.platform)"
            >{{ bidEditState[budget.platform].saving ? '…' : 'Save' }}</button>
            <button
              class="text-xs font-cyber tracking-wide text-gray-500 hover:text-cyber-amber border border-gray-700 hover:border-cyber-amber rounded px-3 py-2 self-end transition-colors"
              :disabled="bidEditState[budget.platform].saving"
              @click="resetBidPeriod(budget.platform)"
              title="Restart the period from today and refill to current Per Period value"
            >Reset period</button>
          </div>
        </div>
      </div>

      <!-- ============================================================ -->
      <!-- Tab: Credentials -->
      <!-- ============================================================ -->
      <div v-else-if="activeTab === 'credentials'" class="space-y-6">
        <p class="text-xs text-gray-500 font-mono">
          Secrets are encrypted at rest. Values are never echoed back — entering a new value overwrites the existing one.
        </p>

        <div v-if="!credentialsAvailable" class="cred-unavailable">
          <span class="font-mono text-xs">Set <code class="text-cyber-amber">JOB_AGENT_MASTER_PASSWORD</code> in the server environment to manage credentials here.</span>
        </div>

        <template v-else>
          <div v-for="(entries, category) in credentialsByCategory" :key="category" class="mb-6">
            <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">{{ category }}</h3>
            <div v-for="entry in entries" :key="entry.key" class="cred-row">
              <div class="cred-label-col">
                <span class="text-sm text-gray-300 font-cyber tracking-wide">{{ entry.label }}</span>
                <span class="text-xs text-gray-600 font-mono mt-0.5">{{ entry.key }}</span>
              </div>
              <span class="cred-badge" :class="entry.is_set ? 'cred-badge-set' : 'cred-badge-unset'">
                {{ entry.is_set ? '● SET' : '○ NOT SET' }}
              </span>
              <div class="cred-input-group">
                <div class="cred-input-wrap">
                  <input
                    v-if="entry.showValue && entry.revealedValue"
                    :key="entry.key + '-revealed'"
                    :value="entry.revealedValue"
                    type="text"
                    autocomplete="off"
                    spellcheck="false"
                    class="cred-input"
                    readonly
                  />
                  <input
                    v-else
                    :key="entry.key + '-input'"
                    v-model="entry.inputValue"
                    :type="entry.showValue ? 'text' : 'password'"
                    :autocomplete="entry.showValue ? 'off' : 'new-password'"
                    spellcheck="false"
                    class="cred-input"
                    :placeholder="entry.is_set ? '••••••••' : 'Enter value'"
                    @keydown.enter="saveCredential(entry)"
                  />
                  <button type="button" class="cred-eye" :title="entry.showValue ? 'Hide' : 'Show'" :disabled="entry.revealing" @click="toggleReveal(entry)">
                    {{ entry.revealing ? '…' : entry.showValue ? '🙈' : '👁' }}
                  </button>
                </div>
                <button type="button" class="cred-btn-save" :disabled="!entry.inputValue || entry.saving" @click="saveCredential(entry)">
                  {{ entry.saving ? '…' : 'Save' }}
                </button>
                <template v-if="entry.is_set">
                  <template v-if="entry.clearing">
                    <button type="button" class="cred-btn-cancel" @click="entry.clearing = false">Cancel</button>
                    <button type="button" class="cred-btn-clear" @click="clearCredential(entry)">Confirm</button>
                  </template>
                  <button v-else type="button" class="cred-btn-clear" @click="entry.clearing = true">Clear</button>
                </template>
              </div>
            </div>
          </div>
        </template>
      </div>

      <!-- ============================================================ -->
      <!-- Tab: Data -->
      <!-- ============================================================ -->
      <div v-else-if="activeTab === 'data'">
        <section class="dz-container">
          <div class="dz-header">
            <span class="dz-title">⚠ DANGER ZONE</span>
            <p class="dz-subtitle">Irreversible data operations. Back up first if in doubt.</p>
          </div>

          <div class="dz-row">
            <div class="dz-row-text">
              <h3 class="dz-row-title">Download Backup</h3>
              <p class="dz-row-desc">Full SQLite snapshot — includes all jobs, applications, profile, settings, and caches.</p>
            </div>
            <a href="/api/settings/backup" download class="dz-btn-safe">Download</a>
          </div>

          <div class="dz-row">
            <div class="dz-row-text">
              <h3 class="dz-row-title">Delete Candidate Data</h3>
              <p class="dz-row-desc">Clears profile, portfolio, answer bank, and blocked questions. Jobs and applications are preserved.</p>
            </div>
            <div class="dz-confirm-wrap">
              <template v-if="confirmPending === 'candidate'">
                <span class="dz-confirm-label">Are you sure?</span>
                <button class="dz-btn-cancel" @click="confirmPending = null">Cancel</button>
                <button class="dz-btn-danger" :disabled="isDeleting" @click="executeDelete('candidate')">Confirm</button>
              </template>
              <button v-else class="dz-btn-danger" @click="confirmPending = 'candidate'">Delete</button>
            </div>
          </div>

          <div class="dz-row">
            <div class="dz-row-text">
              <h3 class="dz-row-title">Delete Application Data</h3>
              <p class="dz-row-desc">Clears applications, email logs, review queue, and pipeline run history. Discovered jobs and companies are preserved.</p>
            </div>
            <div class="dz-confirm-wrap">
              <template v-if="confirmPending === 'applications'">
                <span class="dz-confirm-label">Are you sure?</span>
                <button class="dz-btn-cancel" @click="confirmPending = null">Cancel</button>
                <button class="dz-btn-danger" :disabled="isDeleting" @click="executeDelete('applications')">Confirm</button>
              </template>
              <button v-else class="dz-btn-danger" @click="confirmPending = 'applications'">Delete</button>
            </div>
          </div>

          <div class="dz-row">
            <div class="dz-row-text">
              <h3 class="dz-row-title">Delete Jobs &amp; Companies</h3>
              <p class="dz-row-desc">Clears all discovered jobs, companies, enrichment data, and Wellfound slug cache. Also clears application data (FK dependency). Profile is preserved.</p>
            </div>
            <div class="dz-confirm-wrap">
              <template v-if="confirmPending === 'jobs'">
                <span class="dz-confirm-label">Are you sure?</span>
                <button class="dz-btn-cancel" @click="confirmPending = null">Cancel</button>
                <button class="dz-btn-danger" :disabled="isDeleting" @click="executeDelete('jobs')">Confirm</button>
              </template>
              <button v-else class="dz-btn-danger" @click="confirmPending = 'jobs'">Delete</button>
            </div>
          </div>

          <div class="dz-row">
            <div class="dz-row-text">
              <h3 class="dz-row-title">Reset System Data</h3>
              <p class="dz-row-desc">Reseeds settings from config.yaml and clears LLM scoring, location, exchange rate, and slug caches. Profile and job data are preserved.</p>
            </div>
            <div class="dz-confirm-wrap">
              <template v-if="confirmPending === 'system'">
                <span class="dz-confirm-label">Are you sure?</span>
                <button class="dz-btn-cancel" @click="confirmPending = null">Cancel</button>
                <button class="dz-btn-danger" :disabled="isDeleting" @click="executeDelete('system')">Confirm</button>
              </template>
              <button v-else class="dz-btn-danger" @click="confirmPending = 'system'">Reset</button>
            </div>
          </div>

          <div class="dz-row dz-nuclear">
            <div class="dz-row-text">
              <h3 class="dz-row-title">Complete Reset</h3>
              <p class="dz-row-desc">Wipes everything — profile, portfolio, jobs, applications, email logs, companies, and all system caches. Type <span class="dz-code">RESET</span> to unlock.</p>
            </div>
            <div class="dz-confirm-wrap">
              <input v-model="nukeConfirm" class="dz-nuke-input" placeholder="type RESET" spellcheck="false" autocomplete="off" />
              <button class="dz-btn-nuke" :disabled="nukeConfirm !== 'RESET' || isDeleting" @click="executeDelete('all')">Nuke</button>
            </div>
          </div>
        </section>
      </div>

    </div>
  </div>
</template>

<style scoped>
/* ------------------------------------------------------------------ */
/* Tab bar                                                             */
/* ------------------------------------------------------------------ */
.tab-bar {
  display: flex;
  gap: 0;
  border-bottom: 1px solid rgba(0, 229, 255, 0.15);
  margin-bottom: 2rem;
}
.tab-btn {
  padding: 0.5rem 1.25rem;
  font-family: 'Rajdhani', sans-serif;
  font-size: 0.8rem;
  font-weight: 600;
  letter-spacing: 0.1em;
  text-transform: uppercase;
  color: #6b7280;
  background: none;
  border: none;
  border-bottom: 2px solid transparent;
  cursor: pointer;
  transition: color 0.15s ease, border-color 0.15s ease;
  margin-bottom: -1px;
}
.tab-btn:hover { color: #9ca3af; }
.tab-btn--active {
  color: #00e5ff;
  border-bottom-color: #00e5ff;
}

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

/* ------------------------------------------------------------------ */
/* Per-source override controls (discovery tab)                        */
/* ------------------------------------------------------------------ */
.src-override-input,
.src-override-select {
  background: #07070f;
  border: 1px solid rgba(255, 255, 255, 0.06);
  border-radius: 0.25rem;
  color: #4b5563;
  font-size: 0.7rem;
  font-family: 'Share Tech Mono', ui-monospace, monospace;
  transition: border-color 0.15s, color 0.15s;
}
.src-override-input {
  width: 3.5rem;
  padding: 0.2rem 0.35rem;
}
.src-override-input::placeholder { color: #1f2937; }
.src-override-select {
  padding: 0.2rem 0.25rem;
  cursor: pointer;
  appearance: none;
  -webkit-appearance: none;
  text-align: center;
  width: 2.8rem;
}
.src-override-input:focus,
.src-override-select:focus {
  outline: none;
  border-color: rgba(0, 229, 255, 0.4);
  color: #9ca3af;
}
/* Amber glow when an override is active */
.src-override-input--set,
.src-override-select--set {
  border-color: rgba(245, 158, 11, 0.45);
  color: #d4a74a;
}
.src-override-input--set:focus,
.src-override-select--set:focus {
  border-color: rgba(245, 158, 11, 0.7);
}

/* ------------------------------------------------------------------ */
/* Credentials                                                         */
/* ------------------------------------------------------------------ */
.cred-unavailable {
  background-color: rgba(255, 171, 0, 0.06);
  border: 1px solid rgba(255, 171, 0, 0.35);
  border-radius: 0.375rem;
  padding: 0.75rem 1rem;
  color: rgba(255, 171, 0, 0.85);
}

.cred-row {
  display: flex;
  align-items: center;
  gap: 1rem;
  padding: 0.625rem 0;
  border-bottom: 1px solid rgba(255, 255, 255, 0.04);
}
.cred-row:last-child { border-bottom: none; }

.cred-label-col {
  display: flex;
  flex-direction: column;
  width: 10rem;
  flex-shrink: 0;
}

.cred-badge {
  width: 6rem;
  flex-shrink: 0;
  font-family: 'Share Tech Mono', ui-monospace, monospace;
  font-size: 0.65rem;
  letter-spacing: 0.08em;
  text-align: center;
}
.cred-badge-set   { color: #39ff14; }
.cred-badge-unset { color: rgba(255, 171, 0, 0.75); }

.cred-input-group {
  display: flex;
  align-items: center;
  gap: 0.375rem;
  flex: 1;
}

.cred-input-wrap {
  position: relative;
  flex: 1;
}

.cred-input {
  width: 100%;
  background-color: #07070f;
  border: 1px solid rgba(8, 145, 178, 0.4);
  border-radius: 0.25rem;
  padding: 0.3rem 2rem 0.3rem 0.6rem;
  font-size: 0.8rem;
  color: #f3f4f6;
  font-family: 'Share Tech Mono', ui-monospace, monospace;
}
.cred-input::placeholder { color: #374151; }
.cred-input:focus {
  outline: none;
  border-color: #00e5ff;
  box-shadow: 0 0 0 1px #00e5ff;
}

.cred-eye {
  position: absolute;
  right: 0.4rem;
  top: 50%;
  transform: translateY(-50%);
  background: none;
  border: none;
  cursor: pointer;
  font-size: 0.75rem;
  line-height: 1;
  padding: 0;
  opacity: 0.5;
}
.cred-eye:hover { opacity: 1; }

.cred-btn-save {
  padding: 0.3rem 0.65rem;
  background-color: rgba(22, 78, 99, 0.3);
  border: 1px solid rgba(0, 229, 255, 0.5);
  color: #00e5ff;
  font-family: 'Rajdhani', sans-serif;
  font-size: 0.75rem;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  border-radius: 0.25rem;
  cursor: pointer;
  transition: all 0.15s ease;
  white-space: nowrap;
}
.cred-btn-save:hover:not(:disabled) { background-color: rgba(22, 78, 99, 0.5); }
.cred-btn-save:disabled { opacity: 0.3; cursor: not-allowed; }

.cred-btn-clear {
  padding: 0.3rem 0.65rem;
  background-color: rgba(185, 28, 28, 0.15);
  border: 1px solid rgba(224, 64, 251, 0.4);
  color: #e040fb;
  font-family: 'Rajdhani', sans-serif;
  font-size: 0.75rem;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  border-radius: 0.25rem;
  cursor: pointer;
  transition: all 0.15s ease;
  white-space: nowrap;
}
.cred-btn-clear:hover { background-color: rgba(185, 28, 28, 0.3); }

.cred-btn-cancel {
  padding: 0.3rem 0.55rem;
  background: transparent;
  border: 1px solid rgba(107, 114, 128, 0.4);
  color: #6b7280;
  font-family: 'Rajdhani', sans-serif;
  font-size: 0.7rem;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  border-radius: 0.25rem;
  cursor: pointer;
  transition: all 0.15s ease;
  white-space: nowrap;
}
.cred-btn-cancel:hover { border-color: #9ca3af; color: #9ca3af; }

/* ------------------------------------------------------------------ */
/* Danger Zone                                                         */
/* ------------------------------------------------------------------ */
.dz-container {
  border: 1px solid rgba(224, 64, 251, 0.5);
  border-radius: 0.375rem;
  background-color: rgba(88, 10, 50, 0.12);
  overflow: hidden;
  box-shadow: 0 0 20px rgba(224, 64, 251, 0.08), inset 0 0 40px rgba(224, 64, 251, 0.04);
}

.dz-header {
  padding: 0.875rem 1.25rem 0.75rem;
  background-color: rgba(224, 64, 251, 0.1);
  border-bottom: 1px solid rgba(224, 64, 251, 0.3);
}

.dz-title {
  display: block;
  font-family: 'Rajdhani', sans-serif;
  font-size: 0.75rem;
  font-weight: 700;
  letter-spacing: 0.2em;
  text-transform: uppercase;
  color: #e040fb;
  text-shadow: 0 0 8px rgba(224, 64, 251, 0.7);
}

.dz-subtitle {
  margin-top: 0.2rem;
  font-family: 'Share Tech Mono', ui-monospace, monospace;
  font-size: 0.7rem;
  color: rgba(224, 64, 251, 0.6);
}

.dz-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 1.5rem;
  padding: 1rem 1.25rem;
  border-bottom: 1px solid rgba(224, 64, 251, 0.12);
}

.dz-row:last-child { border-bottom: none; }

.dz-nuclear {
  background-color: rgba(224, 64, 251, 0.07);
}

.dz-row-text { flex: 1; }

.dz-row-title {
  font-family: 'Rajdhani', sans-serif;
  font-size: 0.875rem;
  font-weight: 600;
  letter-spacing: 0.05em;
  color: #f3f4f6;
  margin-bottom: 0.2rem;
}

.dz-row-desc {
  font-family: 'Share Tech Mono', ui-monospace, monospace;
  font-size: 0.7rem;
  color: #6b7280;
  line-height: 1.4;
}

.dz-code {
  color: #e040fb;
  font-family: 'Share Tech Mono', ui-monospace, monospace;
}

.dz-confirm-wrap {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  flex-shrink: 0;
}

.dz-confirm-label {
  font-family: 'Share Tech Mono', ui-monospace, monospace;
  font-size: 0.7rem;
  color: #e040fb;
}

.dz-btn-safe {
  padding: 0.375rem 0.875rem;
  background-color: rgba(22, 78, 99, 0.25);
  border: 1px solid rgba(0, 229, 255, 0.5);
  color: #00e5ff;
  font-family: 'Rajdhani', sans-serif;
  font-size: 0.8rem;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  border-radius: 0.25rem;
  text-decoration: none;
  transition: all 0.15s ease;
  white-space: nowrap;
}
.dz-btn-safe:hover { background-color: rgba(22, 78, 99, 0.45); }

.dz-btn-danger {
  padding: 0.375rem 0.875rem;
  background-color: rgba(185, 28, 28, 0.2);
  border: 1px solid rgba(224, 64, 251, 0.5);
  color: #e040fb;
  font-family: 'Rajdhani', sans-serif;
  font-size: 0.8rem;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  border-radius: 0.25rem;
  cursor: pointer;
  transition: all 0.15s ease;
  white-space: nowrap;
}
.dz-btn-danger:hover { background-color: rgba(185, 28, 28, 0.35); border-color: #e040fb; }
.dz-btn-danger:disabled { opacity: 0.4; cursor: not-allowed; }

.dz-btn-cancel {
  padding: 0.375rem 0.625rem;
  background: transparent;
  border: 1px solid rgba(107, 114, 128, 0.4);
  color: #6b7280;
  font-family: 'Rajdhani', sans-serif;
  font-size: 0.75rem;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  border-radius: 0.25rem;
  cursor: pointer;
  transition: all 0.15s ease;
}
.dz-btn-cancel:hover { border-color: #9ca3af; color: #9ca3af; }

.dz-nuke-input {
  background-color: rgba(0, 0, 0, 0.4);
  border: 1px solid rgba(224, 64, 251, 0.4);
  border-radius: 0.25rem;
  padding: 0.35rem 0.6rem;
  font-size: 0.75rem;
  color: #e040fb;
  font-family: 'Share Tech Mono', ui-monospace, monospace;
  width: 110px;
  transition: border-color 0.15s ease;
}
.dz-nuke-input::placeholder { color: rgba(224, 64, 251, 0.3); }
.dz-nuke-input:focus { outline: none; border-color: #e040fb; box-shadow: 0 0 0 1px #e040fb; }

.dz-btn-nuke {
  padding: 0.375rem 0.875rem;
  background-color: rgba(127, 0, 60, 0.4);
  border: 1px solid rgba(224, 64, 251, 0.7);
  color: #e040fb;
  font-family: 'Rajdhani', sans-serif;
  font-size: 0.8rem;
  font-weight: 700;
  letter-spacing: 0.12em;
  text-transform: uppercase;
  border-radius: 0.25rem;
  cursor: pointer;
  transition: all 0.15s ease;
  box-shadow: 0 0 8px rgba(224, 64, 251, 0.2);
  white-space: nowrap;
}
.dz-btn-nuke:hover:not(:disabled) {
  background-color: rgba(127, 0, 60, 0.65);
  box-shadow: 0 0 14px rgba(224, 64, 251, 0.4);
}
.dz-btn-nuke:disabled { opacity: 0.3; cursor: not-allowed; box-shadow: none; }
</style>
