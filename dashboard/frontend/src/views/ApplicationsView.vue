<script setup lang="ts">
import { ref, watch, onMounted, computed } from 'vue'
import type { ApplicationSummary, ApplicationDetail, BlockedApplication, PendingApprovalApp } from '../types'
import BlockedCard from '../components/BlockedCard.vue'
import EmailQueue from '../components/EmailQueue.vue'
import SidePanel from '../components/SidePanel.vue'
import { useOverviewStore } from '../stores/overview'

const store = useOverviewStore()

const activeTab = ref<'blocked' | 'all'>('all')
const stateFilter = ref('')
const page = ref(1)

const applications = ref<ApplicationSummary[]>([])
const total = ref(0)
const blocked = ref<BlockedApplication[]>([])
const pendingApproval = ref<PendingApprovalApp[]>([])
const loading = ref(false)

// Side panel
const selectedApp = ref<ApplicationDetail | null>(null)
const panelOpen = ref(false)
const panelLoading = ref(false)
const detailTab = ref<'details' | 'emails'>('details')
const emailCount = ref(0)

const hasBlocked = computed(() => blocked.value.length > 0 || pendingApproval.value.length > 0)
const PER_PAGE = 50

function stateBadgeClass(state: string): string {
  const map: Record<string, string> = {
    submitted:            'bg-blue-700 text-blue-100',
    needs_input:          'bg-amber-700 text-amber-100',
    awaiting_approval:    'bg-purple-700 text-purple-100',
    ready_to_submit:      'bg-indigo-700 text-indigo-100',
    rejected:             'bg-red-800 text-red-100',
    interview_scheduled:  'bg-green-700 text-green-100',
    assessment_sent:      'bg-blue-700 text-blue-100',
    offer_received:       'bg-yellow-600 text-yellow-100',
    interviewing:         'bg-green-700 text-green-100',
    offer:                'bg-emerald-700 text-emerald-100',
    pending:              'bg-gray-700 text-gray-300',
    form_fetched:         'bg-gray-700 text-gray-300',
  }
  return map[state] ?? 'bg-gray-700 text-gray-300'
}

function emailBadgeClass(status: string): string {
  const map: Record<string, string> = {
    interview_invite: 'bg-green-700 text-green-100',
    offer:            'bg-yellow-600 text-yellow-100',
    assessment:       'bg-blue-700 text-blue-100',
    rejection:        'bg-red-800 text-red-100',
    automated_ack:    'bg-gray-600 text-gray-300',
    follow_up_needed: 'bg-amber-700 text-amber-100',
    unknown:          'bg-gray-700 text-gray-400',
  }
  return map[status] ?? ''
}

function fmtDate(iso: string | null): string {
  if (!iso) return '—'
  return new Date(iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
}

async function loadBlocked() {
  const res = await fetch('/api/applications/blocked')
  const data = await res.json()
  // Support both old array response and new {blocked, pending_approval} shape
  blocked.value = Array.isArray(data) ? data : (data.blocked ?? [])
  pendingApproval.value = Array.isArray(data) ? [] : (data.pending_approval ?? [])
  if (blocked.value.length > 0 || pendingApproval.value.length > 0) activeTab.value = 'blocked'
  else if (activeTab.value === 'blocked') activeTab.value = 'all'
}

async function approveApp(id: number) {
  await fetch(`/api/applications/${id}/approve`, { method: 'POST' })
  loadBlocked()
  loadApplications()
  store.fetch()
}

async function rejectApp(id: number) {
  await fetch(`/api/applications/${id}/reject`, { method: 'POST' })
  loadBlocked()
  loadApplications()
  store.fetch()
}

async function loadApplications() {
  loading.value = true
  const params = new URLSearchParams({ page: String(page.value), per_page: String(PER_PAGE) })
  if (stateFilter.value === 'rejected') {
    params.set('state', 'rejected')
    params.set('exclude_rejected', 'false')
  } else {
    if (stateFilter.value) params.set('state', stateFilter.value)
    params.set('exclude_rejected', 'true')
  }
  try {
    const res = await fetch(`/api/applications?${params}`)
    const data = await res.json()
    applications.value = data.items
    total.value = data.total
  } finally {
    loading.value = false
  }
}

async function openApplication(id: number) {
  panelOpen.value = true
  panelLoading.value = true
  selectedApp.value = null
  detailTab.value = 'details'
  emailCount.value = 0
  try {
    const [appRes, emailRes] = await Promise.all([
      fetch(`/api/applications/${id}`),
      fetch(`/api/emails?application_id=${id}&per_page=1`),
    ])
    selectedApp.value = await appRes.json()
    const emailData = await emailRes.json()
    emailCount.value = emailData.total
  } finally {
    panelLoading.value = false
  }
}

function closePanel() {
  panelOpen.value = false
  detailTab.value = 'details'
  emailCount.value = 0
}

function sourceBadgeClass(source: string): string {
  const map: Record<string, string> = {
    profile:          'bg-blue-900 text-blue-300',
    learned_exact:    'bg-green-900 text-green-300',
    learned_semantic: 'bg-teal-900 text-teal-300',
    llm:              'bg-purple-900 text-purple-300',
    unknown:          'bg-gray-800 text-gray-400',
  }
  return map[source] ?? 'bg-gray-800 text-gray-400'
}

function fmtValue(v: unknown): string {
  if (Array.isArray(v)) return v.join(', ')
  return String(v ?? '—')
}

function onResolved(_appId: number) {
  loadBlocked()
  store.fetch()  // refresh badge
  loadApplications()
}

watch([stateFilter], () => { page.value = 1; loadApplications() })
watch(page, loadApplications)
onMounted(() => {
  loadBlocked()
  loadApplications()
})
</script>

<template>
  <div class="h-full flex overflow-hidden">

  <div class="flex-1 overflow-y-auto p-6">
    <!-- Tab bar -->
    <div class="flex gap-1 border-b border-gray-800 mb-6">
      <button
        class="px-4 py-2 text-sm font-medium border-b-2 transition-colors"
        :class="activeTab === 'blocked'
          ? 'border-amber-400 text-amber-400'
          : 'border-transparent text-gray-400 hover:text-gray-200'"
        @click="activeTab = 'blocked'"
      >
        Blocked
        <span
          v-if="hasBlocked"
          class="ml-1.5 text-xs bg-amber-800 text-amber-200 rounded-full px-1.5 py-0.5"
        >{{ blocked.length }}</span>
      </button>
      <button
        class="px-4 py-2 text-sm font-medium border-b-2 transition-colors"
        :class="activeTab === 'all'
          ? 'border-indigo-400 text-indigo-400'
          : 'border-transparent text-gray-400 hover:text-gray-200'"
        @click="activeTab = 'all'"
      >
        All Applications
      </button>
    </div>

    <!-- Blocked tab -->
    <section v-if="activeTab === 'blocked'">
      <!-- Pending approval (manual mode) -->
      <div v-if="pendingApproval.length" class="mb-8">
        <h3 class="text-xs font-semibold uppercase tracking-widest text-purple-400 mb-3">Pending Approval</h3>
        <div class="space-y-2">
          <div
            v-for="app in pendingApproval"
            :key="app.id"
            class="bg-gray-900 border border-purple-800/50 rounded-lg px-4 py-3 flex items-center justify-between"
          >
            <div class="min-w-0 mr-4">
              <p class="text-sm font-medium text-gray-100 truncate">{{ app.company_name }}</p>
              <p class="text-xs text-gray-400 mt-0.5 truncate">{{ app.job_title }}</p>
            </div>
            <div class="flex gap-2 flex-shrink-0">
              <button
                class="px-3 py-1.5 text-xs rounded bg-gray-800 hover:bg-gray-700 text-gray-300 transition-colors"
                @click="openApplication(app.id)"
              >Review ↗</button>
              <button
                class="px-3 py-1.5 text-xs rounded bg-green-800 hover:bg-green-700 text-green-100 transition-colors"
                @click="approveApp(app.id)"
              >Approve</button>
              <button
                class="px-3 py-1.5 text-xs rounded bg-red-900 hover:bg-red-800 text-red-200 transition-colors"
                @click="rejectApp(app.id)"
              >Reject</button>
            </div>
          </div>
        </div>
      </div>

      <!-- Needs input (blocked questions) -->
      <div v-if="blocked.length">
        <h3 v-if="pendingApproval.length" class="text-xs font-semibold uppercase tracking-widest text-amber-400 mb-3">Missing Answers</h3>
        <div class="space-y-4">
          <BlockedCard
            v-for="app in blocked"
            :key="app.id"
            :app="app"
            @resolved="onResolved"
          />
        </div>
      </div>

      <p v-if="!hasBlocked" class="text-gray-500 text-sm">No blocked applications.</p>
    </section>

    <!-- All Applications tab -->
    <section v-if="activeTab === 'all'">
      <div class="flex items-center justify-between mb-4">
        <h2 class="text-sm font-semibold text-gray-300 uppercase tracking-widest">All Applications</h2>
        <select
          v-model="stateFilter"
          class="bg-gray-800 border border-gray-700 rounded px-3 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-indigo-500"
        >
          <option value="">All states</option>
          <option value="pending">Pending</option>
          <option value="form_fetched">Form fetched</option>
          <option value="needs_input">Needs input</option>
          <option value="awaiting_approval">Pending approval</option>
          <option value="ready_to_submit">Ready to submit</option>
          <option value="submitted">Submitted</option>
          <option value="interview_scheduled">Interview scheduled</option>
          <option value="assessment_sent">Assessment sent</option>
          <option value="offer_received">Offer received</option>
          <option value="rejected">Rejected</option>
        </select>
      </div>

      <div class="bg-gray-900 rounded-xl border border-gray-800 overflow-hidden">
        <table class="w-full text-sm border-collapse">
          <thead class="border-b border-gray-700">
            <tr>
              <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">Job ID</th>
              <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">Company</th>
              <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">Role</th>
              <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">Submitted</th>
              <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">State</th>
              <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">Email</th>
              <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">External ID</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="app in applications"
              :key="app.id"
              class="border-b border-gray-800 last:border-0 hover:bg-gray-800/60 cursor-pointer transition-colors"
              @click="openApplication(app.id)"
            >
              <td class="px-4 py-3 text-gray-500 text-xs font-mono">{{ app.job_id }}</td>
              <td class="px-4 py-3 text-gray-100 font-medium truncate max-w-[160px]">{{ app.company_name }}</td>
              <td class="px-4 py-3 text-gray-300 truncate max-w-[200px]">{{ app.job_title }}</td>
              <td class="px-4 py-3 text-gray-400 text-xs tabular-nums">{{ fmtDate(app.submitted_at) }}</td>
              <td class="px-4 py-3">
                <span
                  class="inline-block rounded px-2 py-0.5 text-xs"
                  :class="stateBadgeClass(app.state)"
                >
                  {{ app.state }}
                </span>
              </td>
              <td class="px-4 py-3">
                <span
                  v-if="app.email_status"
                  class="inline-block rounded px-2 py-0.5 text-xs"
                  :class="emailBadgeClass(app.email_status)"
                >
                  {{ app.email_status }}
                </span>
                <span v-else class="text-gray-600 text-xs">—</span>
              </td>
              <td class="px-4 py-3 text-gray-500 text-xs font-mono">{{ app.external_id ?? '—' }}</td>
            </tr>

            <tr v-if="!loading && applications.length === 0">
              <td colspan="7" class="px-4 py-12 text-center text-gray-500">No applications yet</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="total > PER_PAGE" class="flex items-center justify-between mt-3">
        <span class="text-xs text-gray-500">{{ total }} total</span>
        <div class="flex gap-2">
          <button :disabled="page === 1" class="px-3 py-1 text-xs rounded bg-gray-800 text-gray-300 disabled:opacity-40 hover:bg-gray-700" @click="page--">← Prev</button>
          <span class="text-xs text-gray-400 px-2 py-1">{{ page }}</span>
          <button :disabled="page * PER_PAGE >= total" class="px-3 py-1 text-xs rounded bg-gray-800 text-gray-300 disabled:opacity-40 hover:bg-gray-700" @click="page++">Next →</button>
        </div>
      </div>
    </section>

  </div>

  <!-- Application detail side panel -->
  <SidePanel
    :open="panelOpen"
    :title="selectedApp ? `${selectedApp.company_name} — ${selectedApp.job_title}` : ''"
    @close="closePanel"
  >
    <div v-if="panelLoading" class="space-y-3 animate-pulse">
      <div class="h-4 bg-gray-700 rounded w-3/4" />
      <div class="h-4 bg-gray-700 rounded w-1/2" />
    </div>

    <div v-else-if="selectedApp" class="space-y-6 text-sm">
      <!-- Header -->
      <div>
        <h3 class="text-lg font-semibold text-gray-100">{{ selectedApp.job_title }}</h3>
        <p class="text-gray-400 mt-0.5">{{ selectedApp.company_name }}</p>
      </div>

      <!-- Sub-tabs -->
      <div class="flex gap-0 border-b border-gray-700">
        <button
          class="px-4 py-2 text-xs font-medium border-b-2 transition-colors"
          :class="detailTab === 'details'
            ? 'border-indigo-400 text-indigo-400'
            : 'border-transparent text-gray-400 hover:text-gray-200'"
          @click="detailTab = 'details'"
        >Details</button>
        <button
          class="px-4 py-2 text-xs font-medium border-b-2 transition-colors"
          :class="detailTab === 'emails'
            ? 'border-indigo-400 text-indigo-400'
            : 'border-transparent text-gray-400 hover:text-gray-200'"
          @click="detailTab = 'emails'"
        >
          Emails
          <span v-if="emailCount > 0" class="ml-1 text-gray-400">({{ emailCount }})</span>
        </button>
      </div>

      <!-- Details tab -->
      <div v-if="detailTab === 'details'" class="space-y-6">

        <!-- Approve / Reject (manual mode) -->
        <div v-if="selectedApp.state === 'awaiting_approval'" class="flex gap-2">
          <button
            class="flex-1 py-2 text-xs rounded bg-green-800 hover:bg-green-700 text-green-100 font-medium transition-colors"
            @click="approveApp(selectedApp.id); closePanel()"
          >Approve &amp; Queue</button>
          <button
            class="flex-1 py-2 text-xs rounded bg-red-900 hover:bg-red-800 text-red-200 font-medium transition-colors"
            @click="rejectApp(selectedApp.id); closePanel()"
          >Reject</button>
        </div>

        <!-- Meta -->
        <div class="space-y-1.5 text-xs text-gray-300">
          <div class="flex items-center gap-2">
            <span class="text-gray-500 w-24">State</span>
            <span class="rounded px-2 py-0.5" :class="stateBadgeClass(selectedApp.state)">{{ selectedApp.state }}</span>
          </div>
          <div v-if="selectedApp.email_status" class="flex items-center gap-2">
            <span class="text-gray-500 w-24">Email</span>
            <span class="rounded px-2 py-0.5" :class="emailBadgeClass(selectedApp.email_status)">{{ selectedApp.email_status }}</span>
          </div>
          <div v-if="selectedApp.last_email_at" class="flex items-center gap-2">
            <span class="text-gray-500 w-24">Last email</span>
            <span>{{ fmtDate(selectedApp.last_email_at) }}</span>
          </div>
          <div v-if="selectedApp.adapter" class="flex items-center gap-2">
            <span class="text-gray-500 w-24">Adapter</span>
            <span>{{ selectedApp.adapter }}</span>
          </div>
          <div v-if="selectedApp.external_id" class="flex items-center gap-2">
            <span class="text-gray-500 w-24">External ID</span>
            <span class="font-mono">{{ selectedApp.external_id }}</span>
          </div>
          <div v-if="selectedApp.submitted_at" class="flex items-center gap-2">
            <span class="text-gray-500 w-24">Submitted</span>
            <span>{{ fmtDate(selectedApp.submitted_at) }}</span>
          </div>
          <div v-if="selectedApp.apply_url" class="flex items-center gap-2">
            <span class="text-gray-500 w-24">Apply URL</span>
            <a :href="selectedApp.apply_url" target="_blank" rel="noopener" class="text-indigo-400 hover:text-indigo-300 underline truncate max-w-[200px]">↗ Open</a>
          </div>
        </div>

        <!-- Submitted answers -->
        <div v-if="selectedApp.submitted_answers?.length">
          <h4 class="text-xs uppercase tracking-widest text-gray-500 font-semibold mb-2">Submitted Answers</h4>
          <div class="overflow-x-auto rounded border border-gray-700">
            <table class="w-full text-xs border-collapse">
              <thead class="bg-gray-800 border-b border-gray-700">
                <tr>
                  <th class="text-left px-3 py-2 text-gray-400 font-medium">Field</th>
                  <th class="text-left px-3 py-2 text-gray-400 font-medium">Value</th>
                  <th class="text-left px-3 py-2 text-gray-400 font-medium">Source</th>
                  <th class="text-right px-3 py-2 text-gray-400 font-medium">Conf</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="a in selectedApp.submitted_answers"
                  :key="a.name"
                  class="border-b border-gray-800 last:border-0"
                >
                  <td class="px-3 py-2 text-gray-300 font-mono whitespace-nowrap">{{ a.name }}</td>
                  <td class="px-3 py-2 text-gray-300 max-w-[160px] truncate" :title="fmtValue(a.value)">{{ fmtValue(a.value) }}</td>
                  <td class="px-3 py-2">
                    <span class="rounded px-1.5 py-0.5" :class="sourceBadgeClass(a.source)">{{ a.source }}</span>
                  </td>
                  <td class="px-3 py-2 text-right tabular-nums text-gray-400">{{ a.confidence.toFixed(2) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <!-- Cover letter -->
        <div v-if="selectedApp.cover_letter">
          <h4 class="text-xs uppercase tracking-widest text-gray-500 font-semibold mb-2">Cover Letter</h4>
          <div class="text-xs text-gray-400 whitespace-pre-wrap leading-relaxed max-h-64 overflow-y-auto bg-gray-800/50 rounded p-3 border border-gray-700">{{ selectedApp.cover_letter }}</div>
        </div>

        <!-- Tailored CV -->
        <div v-if="selectedApp.tailored_cv">
          <h4 class="text-xs uppercase tracking-widest text-gray-500 font-semibold mb-2">Tailored CV</h4>
          <a
            :href="`/api/applications/${selectedApp.id}/cv.pdf`"
            target="_blank"
            rel="noopener"
            class="inline-flex items-center gap-1 text-indigo-400 hover:text-indigo-300 underline text-xs"
          >
            View Tailored CV PDF ↗
          </a>
        </div>
      </div>

      <!-- Emails tab -->
      <EmailQueue
        v-else
        :application-id="selectedApp.id"
        @count="emailCount = $event"
      />
    </div>
  </SidePanel>

  </div>
</template>
