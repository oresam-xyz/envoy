<script setup lang="ts">
import { ref, computed, watch, onMounted } from 'vue'
import type { JobSummary, JobDetail, ApplicationDetail, BlockedApplication, PendingApprovalApp, EmailLog } from '../types'
import SidePanel from '../components/SidePanel.vue'
import ScoreBreakdown from '../components/ScoreBreakdown.vue'
import BlockedCard from '../components/BlockedCard.vue'
import EmailQueue from '../components/EmailQueue.vue'
import { useOverviewStore } from '../stores/overview'

type Tab = 'all' | 'discovered' | 'applied' | 'blocked' | 'active'

const store = useOverviewStore()

// Tabs
const activeTab = ref<Tab>('all')

// Filters
const search = ref('')
const source = ref('')
const atsType = ref('')
const roleType = ref('')
const emailStatusFilter = ref('')
const minScore = ref<number | null>(null)
const page = ref(1)

// Job list
const jobs = ref<JobSummary[]>([])
const total = ref(0)
const loading = ref(false)

// Blocked queue
const blocked = ref<BlockedApplication[]>([])
const pendingApproval = ref<PendingApprovalApp[]>([])

// Unlinked emails needing attention
const attentionEmails = ref<EmailLog[]>([])
const expandedEmails = ref<Set<number>>(new Set())

// Side panel
const selectedJob = ref<JobDetail | null>(null)
const selectedApp = ref<ApplicationDetail | null>(null)
const panelOpen = ref(false)
const panelLoading = ref(false)
const detailTab = ref<'details' | 'emails'>('details')
const emailCount = ref(0)

const PER_PAGE = 50

const blockedTotal = computed(() => blocked.value.length + pendingApproval.value.length)
const hasBlocked = computed(() => blockedTotal.value > 0)
const showDiscoveryColumns = computed(() => activeTab.value === 'all' || activeTab.value === 'discovered')
const showAppliedColumns = computed(() => activeTab.value === 'applied' || activeTab.value === 'active')

// ── helpers ────────────────────────────────────────────────────

function scorePillClass(score: number | null): string {
  if (score === null) return 'bg-gray-800 text-gray-500 border border-gray-700'
  if (score >= 0.75) return 'bg-cyber-green/10 text-cyber-green border border-cyber-green/30'
  if (score >= 0.5)  return 'bg-cyber-amber/10 text-cyber-amber border border-cyber-amber/30'
  return 'bg-cyber-magenta/10 text-cyber-magenta border border-cyber-magenta/30'
}

function stateBadgeClass(state: string): string {
  const map: Record<string, string> = {
    submitted:           'bg-cyan-900/30 text-cyber-cyan border border-cyber-cyan/30',
    needs_input:         'bg-cyber-amber/10 text-cyber-amber border border-cyber-amber/30',
    awaiting_approval:   'bg-cyber-magenta/10 text-cyber-magenta border border-cyber-magenta/30',
    ready_to_submit:     'bg-cyan-900/20 text-cyan-300 border border-cyan-700/40',
    rejected:            'bg-cyber-magenta/10 text-cyber-magenta border border-cyber-magenta/30',
    interview_scheduled: 'bg-cyber-green/10 text-cyber-green border border-cyber-green/30',
    assessment_sent:     'bg-cyan-900/30 text-cyan-300 border border-cyan-700/40',
    offer_received:      'bg-cyber-amber/10 text-cyber-amber border border-cyber-amber/30',
    interviewing:        'bg-cyber-green/10 text-cyber-green border border-cyber-green/30',
    pending:             'bg-gray-800 text-gray-400 border border-gray-700',
    form_fetched:        'bg-gray-800 text-gray-400 border border-gray-700',
    ats_blocked:         'bg-cyber-magenta/20 text-cyber-magenta border border-cyber-magenta/40',
  }
  return map[state] ?? 'bg-gray-800 text-gray-400 border border-gray-700'
}

function roleTypeBadgeClass(rt: string): string {
  const map: Record<string, string> = {
    permanent:        'bg-cyan-900/30 text-cyber-cyan border border-cyber-cyan/30',
    contract:         'bg-cyber-amber/10 text-cyber-amber border border-cyber-amber/30',
    contract_to_hire: 'bg-cyber-green/10 text-cyber-green border border-cyber-green/30',
  }
  return map[rt] ?? 'bg-gray-800 text-gray-500 border border-gray-700'
}

function emailBadgeClass(status: string): string {
  const map: Record<string, string> = {
    interview_invite: 'bg-cyber-green/10 text-cyber-green border border-cyber-green/30',
    offer:            'bg-cyber-amber/10 text-cyber-amber border border-cyber-amber/30',
    assessment:       'bg-cyan-900/30 text-cyan-300 border border-cyan-700/40',
    rejection:        'bg-cyber-magenta/10 text-cyber-magenta border border-cyber-magenta/30',
    automated_ack:    'bg-gray-800 text-gray-500 border border-gray-700',
    follow_up_needed: 'bg-cyber-amber/10 text-cyber-amber border border-cyber-amber/30',
    unknown:          'bg-gray-800 text-gray-400 border border-gray-700',
  }
  return map[status] ?? ''
}

function sourceBadgeClass(src: string): string {
  const map: Record<string, string> = {
    profile:          'bg-cyan-900/30 text-cyber-cyan border border-cyber-cyan/30',
    learned_exact:    'bg-cyber-green/10 text-cyber-green border border-cyber-green/30',
    learned_semantic: 'bg-cyber-green/10 text-green-300 border border-green-700/40',
    llm:              'bg-cyber-magenta/10 text-cyber-magenta border border-cyber-magenta/30',
    unknown:          'bg-gray-800 text-gray-400 border border-gray-700',
  }
  return map[src] ?? 'bg-gray-800 text-gray-400 border border-gray-700'
}

function fmtDate(iso: string | null): string {
  if (!iso) return '—'
  return new Date(iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

function fmtSalary(min: number | null, max: number | null, currency: string | null): string {
  if (!min && !max) return '—'
  const c = currency ?? 'USD'
  const fmt = (n: number) => `${c} ${(n / 1000).toFixed(0)}k`
  if (min && max) return `${fmt(min)} – ${fmt(max)}`
  if (min) return `${fmt(min)}+`
  return `up to ${fmt(max!)}`
}

function fmtValue(v: unknown): string {
  if (Array.isArray(v)) return v.join(', ')
  return String(v ?? '—')
}

// ── data loading ───────────────────────────────────────────────

async function loadJobs() {
  loading.value = true
  const params = new URLSearchParams({
    page: String(page.value),
    per_page: String(PER_PAGE),
  })
  if (search.value)             params.set('search', search.value)
  if (source.value)             params.set('source', source.value)
  if (atsType.value)            params.set('ats_type', atsType.value)
  if (roleType.value)           params.set('role_type', roleType.value)
  if (emailStatusFilter.value)  params.set('email_status', emailStatusFilter.value)
  if (minScore.value !== null)  params.set('min_score', String(minScore.value))
  if (activeTab.value !== 'all') params.set('stage', activeTab.value)

  try {
    const res = await fetch(`/api/jobs?${params}`)
    const data = await res.json()
    jobs.value = data.items
    total.value = data.total
  } finally {
    loading.value = false
  }
}

async function loadBlocked() {
  const res = await fetch('/api/applications/blocked')
  const data = await res.json()
  blocked.value = Array.isArray(data) ? data : (data.blocked ?? [])
  pendingApproval.value = Array.isArray(data) ? [] : (data.pending_approval ?? [])
}

async function loadAttentionEmails() {
  try {
    const res = await fetch('/api/emails?actioned=false&per_page=50')
    const data = await res.json()
    attentionEmails.value = (data.items ?? []).filter(
      (e: EmailLog) => e.category === 'follow_up_needed' || e.category === 'unknown'
    )
  } catch {
    attentionEmails.value = []
  }
}

async function dismissEmail(email: EmailLog) {
  await fetch(`/api/emails/${email.id}/action`, { method: 'POST' })
  email.actioned = true
  attentionEmails.value = attentionEmails.value.filter(e => e.id !== email.id)
  store.fetch()
}

async function openRow(job: JobSummary) {
  return openByJobId(job.id)
}

async function openByJobId(jobId: number) {
  panelOpen.value = true
  panelLoading.value = true
  selectedJob.value = null
  selectedApp.value = null
  detailTab.value = 'details'
  emailCount.value = 0
  try {
    const jobRes = await fetch(`/api/jobs/${jobId}`)
    selectedJob.value = await jobRes.json()
    const appId = selectedJob.value?.application?.id
    if (appId) {
      const appRes = await fetch(`/api/applications/${appId}`)
      selectedApp.value = await appRes.json()
    }
  } finally {
    panelLoading.value = false
  }
}

function closePanel() {
  panelOpen.value = false
  detailTab.value = 'details'
  emailCount.value = 0
}

async function approveApp(id: number) {
  await fetch(`/api/applications/${id}/approve`, { method: 'POST' })
  loadBlocked()
  loadJobs()
  store.fetch()
}

async function rejectApp(id: number) {
  await fetch(`/api/applications/${id}/reject`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({}),
  })
  loadBlocked()
  loadJobs()
  store.fetch()
}

function onResolved() {
  loadBlocked()
  loadJobs()
  store.fetch()
}

// ── watchers ───────────────────────────────────────────────────

let searchTimer: ReturnType<typeof setTimeout>
watch(search, () => {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => { page.value = 1; if (activeTab.value !== 'blocked') loadJobs() }, 350)
})

watch(activeTab, (newTab) => {
  page.value = 1
  if (newTab !== 'blocked') loadJobs()
  if (newTab === 'blocked' || hasBlocked.value) {
    loadBlocked()
    loadAttentionEmails()
  }
})

watch([source, atsType, roleType, emailStatusFilter, minScore], () => {
  page.value = 1
  if (activeTab.value !== 'blocked') loadJobs()
})

watch(page, () => {
  if (activeTab.value !== 'blocked') loadJobs()
})

onMounted(() => {
  loadJobs()
  loadBlocked()
  loadAttentionEmails()
})
</script>

<template>
  <div class="h-full flex overflow-hidden">
    <!-- Filter sidebar -->
    <aside class="w-52 shrink-0 bg-gray-900 border-r border-cyan-900/40 p-4 space-y-4 overflow-y-auto">
      <h2 class="text-xs uppercase tracking-widest text-gray-500 font-cyber font-semibold">Filters</h2>

      <div class="space-y-1">
        <label class="text-xs text-gray-500 font-cyber tracking-wide">Search</label>
        <input
          v-model="search"
          type="text"
          placeholder="Title / company…"
          class="w-full bg-gray-950 border border-cyan-900/40 rounded px-3 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-cyber-cyan font-mono placeholder:text-gray-700"
        />
      </div>

      <div class="space-y-1">
        <label class="text-xs text-gray-500 font-cyber tracking-wide">Source</label>
        <input
          v-model="source"
          type="text"
          placeholder="e.g. remotive"
          class="w-full bg-gray-950 border border-cyan-900/40 rounded px-3 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-cyber-cyan font-mono placeholder:text-gray-700"
        />
      </div>

      <div class="space-y-1">
        <label class="text-xs text-gray-500 font-cyber tracking-wide">ATS Type</label>
        <input
          v-model="atsType"
          type="text"
          placeholder="e.g. greenhouse"
          class="w-full bg-gray-950 border border-cyan-900/40 rounded px-3 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-cyber-cyan font-mono placeholder:text-gray-700"
        />
      </div>

      <div class="space-y-1">
        <label class="text-xs text-gray-500 font-cyber tracking-wide">Role Type</label>
        <select
          v-model="roleType"
          class="w-full bg-gray-950 border border-cyan-900/40 rounded px-3 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-cyber-cyan font-mono"
        >
          <option value="">All</option>
          <option value="permanent">Permanent</option>
          <option value="contract">Contract</option>
          <option value="contract_to_hire">Contract-to-hire</option>
        </select>
      </div>

      <div class="space-y-1">
        <label class="text-xs text-gray-500 font-cyber tracking-wide">Email Status</label>
        <select
          v-model="emailStatusFilter"
          class="w-full bg-gray-950 border border-cyan-900/40 rounded px-3 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-cyber-cyan font-mono"
        >
          <option value="">All</option>
          <option value="interview_invite">Interview invite</option>
          <option value="offer">Offer</option>
          <option value="assessment">Assessment</option>
          <option value="rejection">Rejection</option>
          <option value="follow_up_needed">Follow-up needed</option>
          <option value="unknown">Unknown</option>
        </select>
      </div>

      <div class="space-y-1">
        <label class="text-xs text-gray-500 font-cyber tracking-wide">
          Min score: <span class="text-cyber-cyan font-mono">{{ minScore ?? 'any' }}</span>
        </label>
        <input
          v-model.number="minScore"
          type="range" min="0" max="1" step="0.05"
          class="w-full accent-cyber-cyan"
        />
        <button
          v-if="minScore !== null"
          class="text-xs text-gray-600 hover:text-cyber-cyan font-cyber tracking-wide transition-colors"
          @click="minScore = null"
        >
          Clear
        </button>
      </div>
    </aside>

    <!-- Main content -->
    <div class="flex-1 flex flex-col overflow-hidden">
      <!-- Tab bar -->
      <div class="flex gap-1 border-b border-cyan-900/40 px-4 pt-3 shrink-0 bg-gray-950/30">
        <button
          v-for="tab in (['all', 'discovered', 'applied', 'blocked', 'active'] as Tab[])"
          :key="tab"
          class="px-4 py-2 text-sm font-cyber font-medium tracking-wide border-b-2 transition-colors capitalize whitespace-nowrap"
          :class="activeTab === tab
            ? (tab === 'blocked' ? 'border-cyber-amber text-cyber-amber' : 'border-cyber-cyan text-cyber-cyan')
            : 'border-transparent text-gray-400 hover:text-gray-200'"
          @click="activeTab = tab"
        >
          {{ tab === 'active' ? 'Interview / Offer' : tab.charAt(0).toUpperCase() + tab.slice(1) }}
          <span
            v-if="tab === 'blocked' && (hasBlocked || attentionEmails.length > 0)"
            class="ml-1.5 text-xs bg-cyber-amber/20 text-cyber-amber border border-cyber-amber/40 rounded-full px-1.5 py-0.5 font-mono"
          >{{ blockedTotal + attentionEmails.length }}</span>
        </button>
      </div>

      <!-- Blocked tab -->
      <div v-if="activeTab === 'blocked'" class="flex-1 overflow-y-auto p-6 space-y-8">
        <!-- Pending approval -->
        <div v-if="pendingApproval.length">
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-cyber-magenta mb-3">Pending Approval</h3>
          <div class="space-y-2">
            <div
              v-for="app in pendingApproval"
              :key="app.id"
              class="bg-gray-900 border border-cyber-magenta/40 rounded px-4 py-3 flex items-center justify-between cursor-pointer hover:bg-cyan-900/10 transition-colors"
              @click="openByJobId(app.job_id)"
            >
              <div class="min-w-0 mr-4">
                <p class="text-sm font-cyber font-medium text-gray-100 truncate tracking-wide">{{ app.company_name }}</p>
                <p class="text-xs text-gray-400 mt-0.5 truncate font-mono">{{ app.job_title }}</p>
              </div>
              <div class="flex gap-2 flex-shrink-0">
                <button
                  class="px-3 py-1.5 text-xs rounded bg-cyber-green/10 hover:bg-cyber-green/20 border border-cyber-green/40 text-cyber-green font-cyber tracking-wide transition-colors"
                  @click.stop="approveApp(app.id)"
                >Approve</button>
                <button
                  class="px-3 py-1.5 text-xs rounded bg-cyber-magenta/10 hover:bg-cyber-magenta/20 border border-cyber-magenta/40 text-cyber-magenta font-cyber tracking-wide transition-colors"
                  @click.stop="rejectApp(app.id)"
                >Reject</button>
              </div>
            </div>
          </div>
        </div>

        <!-- Needs input -->
        <div v-if="blocked.length">
          <h3 v-if="pendingApproval.length" class="text-xs font-cyber font-semibold uppercase tracking-widest text-cyber-amber mb-3">Missing Answers</h3>
          <div class="space-y-4">
            <BlockedCard
              v-for="app in blocked"
              :key="app.id"
              :app="app"
              @resolved="onResolved"
            />
          </div>
        </div>

        <!-- Emails needing attention -->
        <div v-if="attentionEmails.length">
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-cyber-magenta mb-3">Emails Needing Attention</h3>
          <div class="space-y-2">
            <div
              v-for="email in attentionEmails"
              :key="email.id"
              class="bg-gray-900 border border-cyber-magenta/30 rounded px-4 py-3"
            >
              <div
                class="flex items-start justify-between gap-3 cursor-pointer"
                @click="expandedEmails.has(email.id) ? expandedEmails.delete(email.id) : expandedEmails.add(email.id)"
              >
                <div class="min-w-0 flex-1">
                  <p class="text-sm font-cyber font-medium text-gray-100 truncate tracking-wide">{{ email.subject || '(no subject)' }}</p>
                  <p class="text-xs text-gray-500 mt-0.5 truncate font-mono">{{ email.sender }}</p>
                </div>
                <div class="flex items-center gap-2 shrink-0">
                  <span
                    class="inline-block rounded px-1.5 py-0.5 text-[10px] font-mono"
                    :class="email.category === 'follow_up_needed' ? 'bg-cyber-amber/20 text-cyber-amber border border-cyber-amber/40' : 'bg-gray-700 text-gray-400 border border-gray-600'"
                  >{{ email.category }}</span>
                  <button
                    class="px-2.5 py-1 text-xs rounded bg-gray-800 hover:bg-gray-700 border border-gray-600 text-gray-300 font-cyber tracking-wide transition-colors"
                    @click.stop="dismissEmail(email)"
                  >Dismiss</button>
                </div>
              </div>
              <div v-if="email.body_snippet" class="mt-2">
                <p
                  class="text-xs text-gray-400 leading-relaxed whitespace-pre-line"
                  :class="expandedEmails.has(email.id) ? '' : 'line-clamp-2'"
                >{{ email.body_snippet }}</p>
                <span class="text-[10px] text-gray-600 cursor-pointer hover:text-gray-400 transition-colors" @click="expandedEmails.has(email.id) ? expandedEmails.delete(email.id) : expandedEmails.add(email.id)">
                  {{ expandedEmails.has(email.id) ? 'Show less' : 'Show more' }}
                </span>
              </div>
            </div>
          </div>
        </div>

        <p v-if="!hasBlocked && !attentionEmails.length" class="text-gray-600 text-sm font-mono">Nothing needs attention.</p>
      </div>

      <!-- Table tabs (all / discovered / applied / active) -->
      <div v-else class="flex-1 overflow-y-auto">
        <table class="w-full text-sm border-collapse">
          <thead class="sticky top-0 bg-gray-900 border-b border-cyan-900/40 z-10">
            <tr>
              <th class="text-left px-4 py-3 text-xs text-gray-500 font-cyber font-medium tracking-widest uppercase">Title</th>
              <th class="text-left px-4 py-3 text-xs text-gray-500 font-cyber font-medium tracking-widest uppercase">Company</th>
              <th class="text-left px-4 py-3 text-xs text-gray-500 font-cyber font-medium tracking-widest uppercase">Score</th>
              <!-- Discovery columns -->
              <template v-if="showDiscoveryColumns">
                <th class="text-left px-4 py-3 text-xs text-gray-500 font-cyber font-medium tracking-widest uppercase">Role Type</th>
                <th class="text-left px-4 py-3 text-xs text-gray-500 font-cyber font-medium tracking-widest uppercase">ATS</th>
                <th class="text-left px-4 py-3 text-xs text-gray-500 font-cyber font-medium tracking-widest uppercase">Discovered</th>
              </template>
              <!-- Applied/active columns -->
              <template v-if="showAppliedColumns">
                <th class="text-left px-4 py-3 text-xs text-gray-500 font-cyber font-medium tracking-widest uppercase">State</th>
                <th class="text-left px-4 py-3 text-xs text-gray-500 font-cyber font-medium tracking-widest uppercase">Email</th>
                <th class="text-left px-4 py-3 text-xs text-gray-500 font-cyber font-medium tracking-widest uppercase">Submitted</th>
              </template>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="job in jobs"
              :key="job.id"
              class="border-b border-cyan-900/20 hover:bg-cyan-900/10 cursor-pointer transition-colors"
              @click="openRow(job)"
            >
              <td class="px-4 py-3 text-gray-100 max-w-[220px] truncate">{{ job.title }}</td>
              <td class="px-4 py-3 text-gray-300 max-w-[150px] truncate font-cyber tracking-wide">{{ job.company_name }}</td>
              <td class="px-4 py-3">
                <span
                  class="inline-block rounded px-2 py-0.5 text-xs font-mono font-semibold tabular-nums"
                  :class="scorePillClass(job.score)"
                >
                  {{ job.score != null ? job.score.toFixed(2) : '—' }}
                </span>
              </td>
              <!-- Discovery columns -->
              <template v-if="showDiscoveryColumns">
                <td class="px-4 py-3">
                  <span
                    v-if="job.role_type && job.role_type !== 'unknown'"
                    class="inline-block rounded px-2 py-0.5 text-xs font-mono"
                    :class="roleTypeBadgeClass(job.role_type)"
                  >{{ job.role_type.replace('_', ' ') }}</span>
                  <span v-else class="text-gray-700 text-xs font-mono">—</span>
                </td>
                <td class="px-4 py-3 text-gray-500 text-xs font-mono">{{ job.ats_type ?? '—' }}</td>
                <td class="px-4 py-3 text-gray-600 text-xs tabular-nums font-mono">{{ fmtDate(job.discovered_at) }}</td>
              </template>
              <!-- Applied/active columns -->
              <template v-if="showAppliedColumns">
                <td class="px-4 py-3">
                  <span
                    class="inline-block rounded px-2 py-0.5 text-xs font-mono"
                    :class="stateBadgeClass(job.status)"
                  >{{ job.status }}</span>
                </td>
                <td class="px-4 py-3">
                  <span
                    v-if="job.email_status"
                    class="inline-block rounded px-2 py-0.5 text-xs font-mono"
                    :class="emailBadgeClass(job.email_status)"
                  >{{ job.email_status }}</span>
                  <span v-else class="text-gray-700 text-xs font-mono">—</span>
                </td>
                <td class="px-4 py-3 text-gray-600 text-xs tabular-nums font-mono">{{ fmtDate(job.discovered_at) }}</td>
              </template>
            </tr>

            <tr v-if="!loading && jobs.length === 0">
              <td colspan="6" class="px-4 py-12 text-center text-gray-600 font-mono">No jobs found</td>
            </tr>
          </tbody>
        </table>

        <!-- Pagination -->
        <div v-if="total > PER_PAGE" class="flex items-center justify-between px-4 py-3 border-t border-cyan-900/30">
          <span class="text-xs text-gray-600 font-mono">{{ total }} total</span>
          <div class="flex gap-2">
            <button
              :disabled="page === 1"
              class="px-3 py-1 text-xs rounded bg-gray-900 border border-cyan-900/40 text-gray-400 disabled:opacity-40 hover:border-cyber-cyan hover:text-cyber-cyan font-cyber tracking-wide transition-colors"
              @click="page--"
            >← Prev</button>
            <span class="text-xs text-gray-400 px-2 py-1 font-mono">{{ page }}</span>
            <button
              :disabled="page * PER_PAGE >= total"
              class="px-3 py-1 text-xs rounded bg-gray-900 border border-cyan-900/40 text-gray-400 disabled:opacity-40 hover:border-cyber-cyan hover:text-cyber-cyan font-cyber tracking-wide transition-colors"
              @click="page++"
            >Next →</button>
          </div>
        </div>
      </div>
    </div>

    <!-- Side panel -->
    <SidePanel
      :open="panelOpen"
      :title="selectedJob ? `${selectedJob.company_name} — ${selectedJob.title}` : ''"
      @close="closePanel"
    >
      <div v-if="panelLoading" class="space-y-3 animate-pulse">
        <div class="h-4 bg-gray-800 rounded w-3/4" />
        <div class="h-4 bg-gray-800 rounded w-1/2" />
        <div class="h-4 bg-gray-800 rounded w-2/3" />
      </div>

      <div v-else-if="selectedJob" class="space-y-5 text-sm">
        <!-- Header -->
        <div>
          <h3 class="text-lg font-cyber font-semibold text-gray-100 tracking-wide">{{ selectedJob.title }}</h3>
          <div class="text-gray-400 mt-1 font-cyber tracking-wide">
            {{ selectedJob.company_name }}
            <span v-if="selectedJob.location" class="mx-1 text-gray-700">·</span>
            <span v-if="selectedJob.location" class="text-gray-500">{{ selectedJob.location }}</span>
          </div>
          <div class="flex items-center gap-3 mt-1">
            <span class="text-gray-400 font-mono text-xs">{{ fmtSalary(selectedJob.salary_min, selectedJob.salary_max, selectedJob.currency) }}</span>
            <span
              v-if="selectedJob.role_type && selectedJob.role_type !== 'unknown'"
              class="inline-block rounded px-2 py-0.5 text-xs font-mono"
              :class="roleTypeBadgeClass(selectedJob.role_type)"
            >{{ selectedJob.role_type.replace('_', ' ') }}</span>
          </div>
        </div>

        <!-- Apply URL -->
        <a
          v-if="selectedJob.apply_url"
          :href="selectedJob.apply_url"
          target="_blank"
          rel="noopener"
          class="inline-flex items-center gap-1 text-cyber-cyan hover:text-white text-xs font-mono transition-colors"
        >Apply URL ↗</a>

        <!-- Sub-tabs (only shown when there's an application) -->
        <div v-if="selectedApp" class="flex gap-0 border-b border-cyan-900/40">
          <button
            class="px-4 py-2 text-xs font-cyber font-medium tracking-wide border-b-2 transition-colors"
            :class="detailTab === 'details' ? 'border-cyber-cyan text-cyber-cyan' : 'border-transparent text-gray-400 hover:text-gray-200'"
            @click="detailTab = 'details'"
          >Details</button>
          <button
            class="px-4 py-2 text-xs font-cyber font-medium tracking-wide border-b-2 transition-colors"
            :class="detailTab === 'emails' ? 'border-cyber-cyan text-cyber-cyan' : 'border-transparent text-gray-400 hover:text-gray-200'"
            @click="detailTab = 'emails'"
          >
            Emails
            <span v-if="emailCount > 0" class="ml-1 text-gray-500 font-mono">({{ emailCount }})</span>
          </button>
        </div>

        <!-- Emails tab -->
        <EmailQueue
          v-if="detailTab === 'emails' && selectedApp"
          :application-id="selectedApp.id"
          @count="emailCount = $event"
        />

        <!-- Details tab content -->
        <template v-if="detailTab === 'details'">

          <!-- Approve / Reject (manual mode) -->
          <div v-if="selectedApp?.state === 'awaiting_approval'" class="flex gap-2">
            <button
              class="flex-1 py-2 text-xs rounded bg-cyber-green/10 hover:bg-cyber-green/20 border border-cyber-green/40 text-cyber-green font-cyber font-medium tracking-wide transition-colors"
              @click="approveApp(selectedApp.id); closePanel()"
            >Approve &amp; Queue</button>
            <button
              class="flex-1 py-2 text-xs rounded bg-cyber-magenta/10 hover:bg-cyber-magenta/20 border border-cyber-magenta/40 text-cyber-magenta font-cyber font-medium tracking-wide transition-colors"
              @click="rejectApp(selectedApp.id); closePanel()"
            >Reject</button>
          </div>

          <!-- Application state -->
          <div v-if="selectedApp" class="space-y-1.5 text-xs text-gray-300">
            <h4 class="text-xs uppercase tracking-widest text-gray-500 font-cyber font-semibold mb-2">Application</h4>
            <div class="flex items-center gap-2">
              <span class="text-gray-600 w-24 font-cyber tracking-wide">State</span>
              <span class="rounded px-2 py-0.5 font-mono" :class="stateBadgeClass(selectedApp.state)">{{ selectedApp.state }}</span>
            </div>
            <div v-if="selectedApp.email_status" class="flex items-center gap-2">
              <span class="text-gray-600 w-24 font-cyber tracking-wide">Email</span>
              <span class="rounded px-2 py-0.5 font-mono" :class="emailBadgeClass(selectedApp.email_status)">{{ selectedApp.email_status }}</span>
            </div>
            <div v-if="selectedApp.last_email_at" class="flex items-center gap-2">
              <span class="text-gray-600 w-24 font-cyber tracking-wide">Last email</span>
              <span class="font-mono">{{ fmtDate(selectedApp.last_email_at) }}</span>
            </div>
            <div v-if="selectedApp.adapter" class="flex items-center gap-2">
              <span class="text-gray-600 w-24 font-cyber tracking-wide">Adapter</span>
              <span class="font-mono">{{ selectedApp.adapter }}</span>
            </div>
            <div v-if="selectedApp.external_id" class="flex items-center gap-2">
              <span class="text-gray-600 w-24 font-cyber tracking-wide">External ID</span>
              <span class="font-mono">{{ selectedApp.external_id }}</span>
            </div>
            <div v-if="selectedApp.submitted_at" class="flex items-center gap-2">
              <span class="text-gray-600 w-24 font-cyber tracking-wide">Submitted</span>
              <span class="font-mono">{{ fmtDate(selectedApp.submitted_at) }}</span>
            </div>
          </div>

          <!-- Score breakdown -->
          <div v-if="selectedJob.score_breakdown">
            <h4 class="text-xs uppercase tracking-widest text-gray-500 font-cyber font-semibold mb-2">Score Breakdown</h4>
            <ScoreBreakdown :breakdown="selectedJob.score_breakdown" />
          </div>

          <!-- Company -->
          <div v-if="selectedJob.company">
            <h4 class="text-xs uppercase tracking-widest text-gray-500 font-cyber font-semibold mb-2">Company</h4>
            <div class="space-y-2 text-xs text-gray-300 font-mono">
              <!-- Risk signals -->
              <div v-if="selectedJob.company.risk_signals && selectedJob.company.risk_signals.length">
                <div class="text-gray-500 mb-1">News signals</div>
                <div
                  v-for="s in selectedJob.company.risk_signals.slice(0, 5)"
                  :key="s.label"
                  class="flex items-start gap-1.5 mb-0.5"
                >
                  <span class="mt-0.5 shrink-0" :class="{
                    'text-cyber-green': s.valence === 'positive',
                    'text-cyber-magenta': s.valence === 'negative',
                    'text-gray-400': s.valence === 'neutral',
                  }">●</span>
                  <span class="text-gray-300 leading-snug">
                    {{ s.label }}
                    <span class="text-gray-600 ml-1" v-if="s.date">{{ s.date }}</span>
                    <span class="text-gray-700 ml-1">[{{ s.severity }}]</span>
                  </span>
                </div>
              </div>
              <div v-else-if="selectedJob.company.risk_signals !== null" class="text-gray-600">
                Searched — no signals found
              </div>
              <div v-else class="text-gray-700">
                Not yet enriched
              </div>
              <!-- Headcount + funding -->
              <div v-if="selectedJob.company.headcount_trend && selectedJob.company.headcount_trend !== 'unknown'" class="text-gray-400">
                Headcount: <span :class="{
                  'text-cyber-green': selectedJob.company.headcount_trend === 'growing',
                  'text-cyber-magenta': selectedJob.company.headcount_trend === 'shrinking',
                }">{{ selectedJob.company.headcount_trend }}</span>
              </div>
              <div v-if="selectedJob.company.funding_stage" class="text-gray-400">
                Funding: {{ selectedJob.company.funding_stage }}
              </div>
              <div v-if="selectedJob.company.layoff_flag" class="text-cyber-magenta">
                Layoff recorded{{ selectedJob.company.layoff_date ? ` (${selectedJob.company.layoff_date})` : '' }}
              </div>
            </div>
          </div>

          <!-- Submitted answers -->
          <div v-if="selectedApp?.submitted_answers?.length">
            <h4 class="text-xs uppercase tracking-widest text-gray-500 font-cyber font-semibold mb-2">Submitted Answers</h4>
            <div class="overflow-x-auto rounded border border-cyan-900/40">
              <table class="w-full text-xs border-collapse">
                <thead class="bg-gray-950/60 border-b border-cyan-900/40">
                  <tr>
                    <th class="text-left px-3 py-2 text-gray-500 font-cyber tracking-wide">Field</th>
                    <th class="text-left px-3 py-2 text-gray-500 font-cyber tracking-wide">Value</th>
                    <th class="text-left px-3 py-2 text-gray-500 font-cyber tracking-wide">Source</th>
                    <th class="text-right px-3 py-2 text-gray-500 font-cyber tracking-wide">Conf</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="a in selectedApp.submitted_answers"
                    :key="a.name"
                    class="border-b border-cyan-900/20 last:border-0"
                  >
                    <td class="px-3 py-2 text-gray-300 font-mono whitespace-nowrap">{{ a.name }}</td>
                    <td class="px-3 py-2 text-gray-300 max-w-[140px] truncate font-mono" :title="fmtValue(a.value)">{{ fmtValue(a.value) }}</td>
                    <td class="px-3 py-2">
                      <span class="rounded px-1.5 py-0.5 font-mono" :class="sourceBadgeClass(a.source)">{{ a.source }}</span>
                    </td>
                    <td class="px-3 py-2 text-right tabular-nums text-gray-400 font-mono">{{ a.confidence.toFixed(2) }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>

          <!-- Cover letter -->
          <div v-if="selectedApp?.cover_letter">
            <h4 class="text-xs uppercase tracking-widest text-gray-500 font-cyber font-semibold mb-2">Cover Letter</h4>
            <div class="text-xs text-gray-400 whitespace-pre-wrap leading-relaxed max-h-48 overflow-y-auto bg-gray-950/60 rounded p-3 border border-cyan-900/40 font-mono">{{ selectedApp.cover_letter }}</div>
          </div>

          <!-- Tailored CV -->
          <div v-if="selectedApp?.tailored_cv">
            <h4 class="text-xs uppercase tracking-widest text-gray-500 font-cyber font-semibold mb-2">Tailored CV</h4>
            <a
              :href="`/api/applications/${selectedApp.id}/cv.pdf`"
              target="_blank"
              rel="noopener"
              class="inline-flex items-center gap-1 text-cyber-cyan hover:text-white text-xs font-mono transition-colors"
            >View Tailored CV PDF ↗</a>
          </div>

          <!-- Description -->
          <div v-if="selectedJob.description">
            <h4 class="text-xs uppercase tracking-widest text-gray-500 font-cyber font-semibold mb-2">Description</h4>
            <div class="text-xs text-gray-400 whitespace-pre-wrap leading-relaxed max-h-64 overflow-y-auto font-mono">{{ selectedJob.description }}</div>
          </div>

        </template>
      </div>
    </SidePanel>
  </div>
</template>
