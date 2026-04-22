<script setup lang="ts">
import { ref, computed, watch, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import type { JobSummary, JobDetail, ApplicationDetail, InterviewRound } from '../types'
import SidePanel from '../components/SidePanel.vue'
import ScoreBreakdown from '../components/ScoreBreakdown.vue'
import EmailQueue from '../components/EmailQueue.vue'
import { useOverviewStore } from '../stores/overview'

type Tab = 'all' | 'qualifying' | 'discovered' | 'applied' | 'active'
type DetailTab = 'details' | 'emails' | 'interviews'

const ALL_STATES = [
  'pending', 'form_fetched', 'needs_input', 'ready_to_submit', 'awaiting_approval',
  'submitted', 'interview_scheduled', 'assessment_sent', 'offer_received',
  'rejected', 'ats_blocked', 'disqualified',
] as const

const store = useOverviewStore()
const route = useRoute()

// Tabs
const activeTab = ref<Tab>('all')

// Score threshold for the qualifying tab (loaded from settings)
const qualifyingThreshold = ref(0.6)

// Source filter options — populated from settings on mount
const _SOURCE_LABELS: Record<string, string> = {
  remotive:             'Remotive',
  remoteok:             'RemoteOK',
  hn_who_is_hiring:     "HN Who's Hiring",
  greenhouse:           'Greenhouse',
  lever:                'Lever',
  smartrecruiters:      'SmartRecruiters',
  careerjunction:       'Career Junction',
  pnet:                 'PNet',
  executive_placements: 'Executive Placements',
  emerge:               'e-Merge IT',
  hire_resolve:         'Hire Resolve',
  wellfound:            'Wellfound',
  peopleperhour:        'PeoplePerHour',
  freelancer:           'Freelancer.com',
  mock_board:           'Mock Board',
}
// Alert-variant sub-sources derived from boards that have email alert adapters
const _ALERT_VARIANTS: Record<string, string> = {
  careerjunction:       'careerjunction_alert',
  executive_placements: 'executiveplacements_alert',
}

const availableSources = ref<{ value: string; label: string }[]>([])

// Filters
const search = ref('')
const selectedSources = ref<string[]>([])
const atsType = ref('')
const roleType = ref('')
const emailStatusFilter = ref('')
const selectedStates = ref<string[]>([])
const minScore = ref<number | null>(null)
const page = ref(1)

// Source popover
const sourcePopoverOpen = ref(false)
// State popover
const statePopoverOpen = ref(false)

// Sort state
type SortDir = 'asc' | 'desc'
const sortCol = ref<string | null>(null)
const sortDir = ref<SortDir>('desc')

function toggleSort(col: string) {
  if (sortCol.value !== col) {
    sortCol.value = col
    sortDir.value = 'desc'
  } else if (sortDir.value === 'desc') {
    sortDir.value = 'asc'
  } else {
    sortCol.value = null
    sortDir.value = 'desc'
  }
}

function sortArrow(col: string): string {
  if (sortCol.value !== col) return ''
  return sortDir.value === 'asc' ? ' ▲' : ' ▼'
}

function thSortClass(col: string): string {
  return sortCol.value === col
    ? 'text-cyber-cyan cursor-pointer select-none'
    : 'text-gray-500 cursor-pointer select-none hover:text-gray-300'
}

// Column visibility
const ALL_PIPELINE_COLS = ['title', 'company', 'score', 'role_type', 'ats', 'discovered', 'state', 'email', 'submitted'] as const
type PipelineCol = typeof ALL_PIPELINE_COLS[number]
const DEFAULT_VISIBLE_COLS = new Set<PipelineCol>(['title', 'company', 'score', 'role_type', 'ats', 'discovered', 'state', 'email', 'submitted'])
const visibleCols = ref<Set<PipelineCol>>(new Set(DEFAULT_VISIBLE_COLS))
const colsPopoverOpen = ref(false)

const COL_LABELS: Record<PipelineCol, string> = {
  title: 'Title', company: 'Company', score: 'Score',
  role_type: 'Role Type', ats: 'ATS', discovered: 'Discovered',
  state: 'State', email: 'Email', submitted: 'Submitted',
}

function toggleCol(col: PipelineCol) {
  const s = new Set(visibleCols.value)
  if (s.has(col)) { if (s.size > 1) s.delete(col) } else { s.add(col) }
  visibleCols.value = s
  localStorage.setItem('pipeline_cols', JSON.stringify([...s]))
}

// Column resize
const colWidths = ref<Record<string, number>>({})
let _resizeCol = ''
let _resizeStartX = 0
let _resizeStartW = 0

function startResize(e: MouseEvent, col: string) {
  e.preventDefault()
  _resizeCol = col
  _resizeStartX = e.clientX
  _resizeStartW = colWidths.value[col] ?? 120
  document.addEventListener('mousemove', onResizeMove)
  document.addEventListener('mouseup', stopResize)
}
function onResizeMove(e: MouseEvent) {
  const delta = e.clientX - _resizeStartX
  const w = Math.max(60, _resizeStartW + delta)
  colWidths.value = { ...colWidths.value, [_resizeCol]: w }
}
function stopResize() {
  document.removeEventListener('mousemove', onResizeMove)
  document.removeEventListener('mouseup', stopResize)
  localStorage.setItem('pipeline_col_widths', JSON.stringify(colWidths.value))
}
function resetColWidth(col: string) {
  const w = { ...colWidths.value }
  delete w[col]
  colWidths.value = w
  localStorage.setItem('pipeline_col_widths', JSON.stringify(w))
}
function thStyle(col: string): Record<string, string> {
  return colWidths.value[col] ? { width: colWidths.value[col] + 'px', minWidth: colWidths.value[col] + 'px' } : {}
}

// Job list
const jobs = ref<JobSummary[]>([])
const total = ref(0)
const loading = ref(false)

// Toast
const toast = ref<string | null>(null)
function showToast(msg: string) {
  toast.value = msg
  setTimeout(() => { toast.value = null }, 3500)
}

// Auto-submit flag (loaded from settings)
const autoSubmitEnabled = ref(false)

// Multi-select
const selectedJobIds = ref<Set<number>>(new Set())
const bulkStateTarget = ref<string>('')
const bulkActionPending = ref(false)

// Side panel
const selectedJob = ref<JobDetail | null>(null)
const selectedApp = ref<ApplicationDetail | null>(null)
const panelOpen = ref(false)
const panelLoading = ref(false)
const detailTab = ref<DetailTab>('details')
const emailCount = ref(0)

const PER_PAGE = 50

function tabCount(tab: Tab): number | null {
  const d = store.data
  if (!d) return null
  if (tab === 'all') return d.discovered
  if (tab === 'applied') return d.applied
  if (tab === 'active') return (d.interviews ?? 0) + (d.offers ?? 0)
  if (tab === 'discovered') return Math.max(0, d.discovered - (d.applied ?? 0) - (d.interviews ?? 0) - (d.offers ?? 0))
  return null
}

// ── multi-select ───────────────────────────────────────────────

const allCurrentPageSelected = computed(() =>
  sortedJobs.value.length > 0 && sortedJobs.value.every(j => selectedJobIds.value.has(j.id))
)
const someCurrentPageSelected = computed(() =>
  sortedJobs.value.some(j => selectedJobIds.value.has(j.id))
)

function toggleJobSelection(id: number, event: Event) {
  event.stopPropagation()
  const next = new Set(selectedJobIds.value)
  next.has(id) ? next.delete(id) : next.add(id)
  selectedJobIds.value = next
}

function toggleSelectAll() {
  const next = new Set(selectedJobIds.value)
  if (allCurrentPageSelected.value) {
    sortedJobs.value.forEach(j => next.delete(j.id))
  } else {
    sortedJobs.value.forEach(j => next.add(j.id))
  }
  selectedJobIds.value = next
}

async function executeBulkState() {
  if (!bulkStateTarget.value || selectedJobIds.value.size === 0) return
  bulkActionPending.value = true
  try {
    const res = await fetch('/api/jobs/bulk-state', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ job_ids: [...selectedJobIds.value], new_state: bulkStateTarget.value }),
    })
    const data = await res.json()
    showToast(`Updated ${data.succeeded} job(s)` + (data.failed ? `, ${data.failed} failed` : ''))
    selectedJobIds.value = new Set()
    bulkStateTarget.value = ''
    await loadJobs()
    store.fetch()
  } finally {
    bulkActionPending.value = false
  }
}

async function executeBulkDelete() {
  if (!confirm(`Delete ${selectedJobIds.value.size} job(s)? This cannot be undone.`)) return
  bulkActionPending.value = true
  try {
    const res = await fetch('/api/jobs/bulk-delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ job_ids: [...selectedJobIds.value] }),
    })
    const data = await res.json()
    showToast(`Deleted ${data.deleted} job(s)`)
    selectedJobIds.value = new Set()
    await loadJobs()
    store.fetch()
  } finally {
    bulkActionPending.value = false
  }
}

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
  if (!min && !max) return 'No salary'
  const fmt = (n: number) => currency ? `${currency} ${(n / 1000).toFixed(0)}k` : `${(n / 1000).toFixed(0)}k`
  if (min && max) return `${fmt(min)} – ${fmt(max)}`
  if (min) return `${fmt(min)}+`
  return `up to ${fmt(max!)}`
}

function fmtValue(v: unknown): string {
  if (Array.isArray(v)) return v.join(', ')
  return String(v ?? '—')
}

// ── data loading ───────────────────────────────────────────────

// Sorted view of fetched jobs (client-side)
const sortedJobs = computed(() => {
  if (!sortCol.value) return jobs.value
  const col = sortCol.value
  const dir = sortDir.value === 'asc' ? 1 : -1
  return [...jobs.value].sort((a, b) => {
    const av = (a as Record<string, unknown>)[col]
    const bv = (b as Record<string, unknown>)[col]
    if (av == null && bv == null) return 0
    if (av == null) return 1
    if (bv == null) return -1
    if (typeof av === 'number' && typeof bv === 'number') return (av - bv) * dir
    return String(av).localeCompare(String(bv)) * dir
  })
})

async function loadJobs() {
  loading.value = true
  const params = new URLSearchParams({
    page: String(page.value),
    per_page: String(PER_PAGE),
  })
  if (search.value)                params.set('search', search.value)
  selectedSources.value.forEach(s => params.append('source', s))
  if (atsType.value)               params.set('ats_type', atsType.value)
  if (roleType.value)              params.set('role_type', roleType.value)
  if (emailStatusFilter.value)     params.set('email_status', emailStatusFilter.value)
  selectedStates.value.forEach(s => params.append('status', s))
  if (minScore.value !== null)     params.set('min_score', String(minScore.value))
  if (activeTab.value !== 'all' && activeTab.value !== 'qualifying') {
    params.set('stage', activeTab.value)
  }

  try {
    const res = await fetch(`/api/jobs?${params}`)
    const data = await res.json()
    jobs.value = data.items
    total.value = data.total
  } finally {
    loading.value = false
  }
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
  deleteConfirming.value = false
  interviewRounds.value = []
  editingRound.value = null
  manualState.value = ''
  try {
    const jobRes = await fetch(`/api/jobs/${jobId}`)
    selectedJob.value = await jobRes.json()
    const appId = selectedJob.value?.application?.id
    if (appId) {
      const appRes = await fetch(`/api/applications/${appId}`)
      selectedApp.value = await appRes.json()
      manualState.value = selectedApp.value?.state ?? ''
      await fetchInterviewRounds(appId)
    }
  } finally {
    panelLoading.value = false
  }
}

function onScoreUpdated(breakdown: import('../types').ScoreBreakdown) {
  if (selectedJob.value) {
    selectedJob.value = { ...selectedJob.value, score: breakdown.final_score ?? selectedJob.value.score, score_breakdown: breakdown }
  }
}

function closePanel() {
  panelOpen.value = false
  detailTab.value = 'details'
  emailCount.value = 0
  deleteConfirming.value = false
  interviewRounds.value = []
  editingRound.value = null
  manualState.value = ''
}

async function fetchInterviewRounds(appId: number) {
  try {
    const res = await fetch(`/api/applications/${appId}/interview-rounds`)
    interviewRounds.value = res.ok ? await res.json() : []
  } catch { interviewRounds.value = [] }
}

async function setAppState() {
  if (!selectedJob.value || !manualState.value) return
  settingState.value = true
  try {
    let res: Response
    if (selectedApp.value) {
      res = await fetch(`/api/applications/${selectedApp.value.id}/state`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ new_state: manualState.value }),
      })
    } else {
      res = await fetch(`/api/jobs/${selectedJob.value.id}/state`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ new_state: manualState.value }),
      })
    }
    if (res.ok) {
      await res.json()
      if (selectedApp.value) {
        selectedApp.value = { ...selectedApp.value, state: manualState.value }
      } else {
        // Reload the job panel to pick up the newly-created application
        await openByJobId(selectedJob.value.id)
      }
      loadJobs()
      store.fetch()
    }
  } finally {
    settingState.value = false
  }
}

function startNewRound() {
  const nextNum = interviewRounds.value.length
    ? Math.max(...interviewRounds.value.map(r => r.round_number)) + 1
    : 1
  editingRound.value = { round_number: nextNum, status: 'scheduled' }
}

async function saveRound() {
  if (!selectedApp.value || !editingRound.value) return
  savingRound.value = true
  try {
    const isNew = !editingRound.value.id
    const url = isNew
      ? `/api/applications/${selectedApp.value.id}/interview-rounds`
      : `/api/applications/${selectedApp.value.id}/interview-rounds/${editingRound.value.id}`
    await fetch(url, {
      method: isNew ? 'POST' : 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(editingRound.value),
    })
    editingRound.value = null
    await fetchInterviewRounds(selectedApp.value.id)
  } finally {
    savingRound.value = false
  }
}

async function deleteRound(roundId: number) {
  if (!selectedApp.value) return
  await fetch(`/api/applications/${selectedApp.value.id}/interview-rounds/${roundId}`, {
    method: 'DELETE',
  })
  await fetchInterviewRounds(selectedApp.value.id)
}

function editRound(round: InterviewRound) {
  editingRound.value = { ...round }
}

function cancelEdit() {
  editingRound.value = null
}

const deleteConfirming = ref(false)
const preparing = ref(false)

// ── Interview rounds ────────────────────────────────────────────
const interviewRounds = ref<InterviewRound[]>([])
const editingRound = ref<Partial<InterviewRound> | null>(null)
const savingRound = ref(false)

// ── Manual state override ───────────────────────────────────────
const manualState = ref('')
const settingState = ref(false)

async function prepareApp(jobId: number) {
  preparing.value = true
  try {
    const res = await fetch(`/api/jobs/${jobId}/prepare`, { method: 'POST' })
    const data = await res.json().catch(() => ({}))
    if (!res.ok) {
      showToast(`Prepare failed: ${data.detail ?? res.statusText}`)
      return
    }
    const { state: initialState, app_id } = data as { state?: string; app_id?: number }
    if (!initialState || initialState === 'failed' || initialState === 'rejected') {
      showToast(`Prepare failed — state: ${initialState ?? 'unknown'}`)
      await openByJobId(jobId)
      loadJobs()
      store.fetch()
      return
    }

    await openByJobId(jobId)
    loadJobs()
    store.fetch()

    // Background prepare: pipeline runs async — poll until it leaves pending
    if (initialState === 'pending') {
      showToast('Preparing application in background…')
      const finalState = await pollJobState(jobId)
      await openByJobId(jobId)
      loadJobs()
      store.fetch()
      if (autoSubmitEnabled.value && finalState === 'awaiting_approval' && app_id) {
        showToast('Prepared — auto-submitting…')
        await fetch(`/api/applications/${app_id}/approve`, { method: 'POST' })
        await openByJobId(jobId)
        loadJobs()
        store.fetch()
        showToast('Submission started — check Review Queue for result')
      } else if (finalState === 'awaiting_approval') {
        showToast('Prepared — check Review Queue to approve')
      } else if (finalState === 'needs_input') {
        showToast('Missing answers — check Review Queue (Blocked section)')
      } else if (finalState === 'failed' || finalState === 'rejected') {
        showToast(`Prepare failed — state: ${finalState}`)
      } else {
        showToast(`Application state: ${finalState}`)
      }
      return
    }

    if (autoSubmitEnabled.value && initialState === 'awaiting_approval' && app_id) {
      showToast('Prepared — auto-submitting…')
      await fetch(`/api/applications/${app_id}/approve`, { method: 'POST' })
      await openByJobId(jobId)
      loadJobs()
      store.fetch()
      showToast('Submission started — check Review Queue for result')
    } else if (initialState === 'awaiting_approval') {
      showToast('Prepared — check Review Queue to approve')
    } else if (initialState === 'needs_input') {
      showToast('Missing answers — check Review Queue (Blocked section)')
    } else {
      showToast(`Application state: ${initialState}`)
    }
  } finally {
    preparing.value = false
  }
}

// Poll GET /api/jobs/{id} every 5s until the app leaves pending state (max 5 min)
async function pollJobState(jobId: number): Promise<string> {
  for (let i = 0; i < 60; i++) {
    await new Promise(r => setTimeout(r, 5000))
    try {
      const r = await fetch(`/api/jobs/${jobId}`)
      if (r.ok) {
        const j = await r.json()
        const s = j.status as string | undefined
        if (s && s !== 'pending') return s
      }
    } catch { /* ignore transient errors, keep polling */ }
  }
  return 'pending' // timed out
}

async function deleteJob(jobId: number) {
  if (!deleteConfirming.value) {
    deleteConfirming.value = true
    return
  }
  const res = await fetch(`/api/jobs/${jobId}`, { method: 'DELETE' })
  if (!res.ok) {
    deleteConfirming.value = false
    return
  }
  closePanel()
  jobs.value = jobs.value.filter(j => j.id !== jobId)
  total.value = Math.max(0, total.value - 1)
  store.fetch()
}

async function approveApp(id: number) {
  await fetch(`/api/applications/${id}/approve`, { method: 'POST' })
  loadJobs()
  store.fetch()
}

async function rejectApp(id: number) {
  await fetch(`/api/applications/${id}/reject`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({}),
  })
  loadJobs()
  store.fetch()
}

// ── watchers ───────────────────────────────────────────────────

let searchTimer: ReturnType<typeof setTimeout>
watch(search, () => {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => { page.value = 1; loadJobs() }, 350)
})

watch(activeTab, (newTab) => {
  page.value = 1
  selectedJobIds.value = new Set()
  selectedStates.value = newTab === 'applied' ? ['submitted'] : []
  minScore.value = newTab === 'qualifying' ? qualifyingThreshold.value : null
  loadJobs()
})

watch([selectedSources, selectedStates, atsType, roleType, emailStatusFilter, minScore], () => {
  page.value = 1
  loadJobs()
})

watch(page, () => {
  loadJobs()
})

onMounted(async () => {
  // Load score threshold + available sources from settings
  try {
    const res = await fetch('/api/settings')
    const s = await res.json()
    if (s.limits?.min_match_score != null) {
      qualifyingThreshold.value = s.limits.min_match_score
      // minScore is set below, after the active tab is resolved from query params
    }
    autoSubmitEnabled.value = s.limits?.auto_submit_enabled ?? false
    if (s.discovery?.sources) {
      const entries: { value: string; label: string }[] = []
      for (const key of Object.keys(s.discovery.sources).sort()) {
        entries.push({ value: key, label: _SOURCE_LABELS[key] ?? key })
        if (_ALERT_VARIANTS[key]) {
          entries.push({ value: _ALERT_VARIANTS[key], label: `${_SOURCE_LABELS[key] ?? key} (Alert)` })
        }
      }
      availableSources.value = entries
    }
  } catch { /* use defaults */ }

  // Honour ?tab= query param (e.g. from Overview "View all" link)
  const tabParam = route.query.tab as string | undefined
  if (tabParam && ['all', 'qualifying', 'discovered', 'applied', 'active'].includes(tabParam)) {
    activeTab.value = tabParam as Tab
  }

  // Apply per-tab filter defaults
  if (activeTab.value === 'qualifying') minScore.value = qualifyingThreshold.value
  if (activeTab.value === 'applied')    selectedStates.value = ['submitted']

  // Restore localStorage preferences
  try {
    const savedCols = localStorage.getItem('pipeline_cols')
    if (savedCols) visibleCols.value = new Set(JSON.parse(savedCols) as PipelineCol[])
    const savedWidths = localStorage.getItem('pipeline_col_widths')
    if (savedWidths) colWidths.value = JSON.parse(savedWidths)
  } catch { /* ignore */ }

  await loadJobs()

  // Honour ?job= query param (e.g. from Companies view job link)
  const jobParam = route.query.job as string | undefined
  if (jobParam) {
    const jobId = parseInt(jobParam, 10)
    if (!isNaN(jobId)) await openByJobId(jobId)
  }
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

      <div class="space-y-1 relative">
        <label class="text-xs text-gray-500 font-cyber tracking-wide">Source</label>
        <button
          class="w-full text-left bg-gray-950 border rounded px-3 py-1.5 text-xs font-mono transition-colors"
          :class="selectedSources.length ? 'border-cyber-cyan/60 text-cyber-cyan' : 'border-cyan-900/40 text-gray-400 hover:border-cyan-700'"
          @click="sourcePopoverOpen = !sourcePopoverOpen"
        >
          {{ selectedSources.length ? `${selectedSources.length} selected` : 'All sources' }}
        </button>
        <div
          v-if="sourcePopoverOpen"
          class="absolute left-0 right-0 top-full mt-1 z-30 bg-gray-900 border border-cyan-900/40 rounded shadow-lg max-h-56 overflow-y-auto"
        >
          <label
            v-for="src in availableSources" :key="src.value"
            class="flex items-center gap-2 px-3 py-1.5 cursor-pointer hover:bg-cyan-900/10 text-xs font-mono text-gray-300"
          >
            <input
              type="checkbox"
              :value="src.value"
              v-model="selectedSources"
              class="accent-cyber-cyan"
            />
            {{ src.label }}
          </label>
          <div v-if="selectedSources.length" class="border-t border-cyan-900/30 px-3 py-1.5">
            <button class="text-xs text-gray-600 hover:text-cyber-cyan font-cyber tracking-wide transition-colors" @click="selectedSources = []">Clear</button>
          </div>
        </div>
      </div>

      <div class="space-y-1">
        <label class="text-xs text-gray-500 font-cyber tracking-wide">ATS Type</label>
        <select
          v-model="atsType"
          class="w-full bg-gray-950 border border-cyan-900/40 rounded px-3 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-cyber-cyan font-mono"
        >
          <option value="">All</option>
          <option value="greenhouse">Greenhouse</option>
          <option value="lever">Lever</option>
          <option value="smartrecruiters">SmartRecruiters</option>
          <option value="workday">Workday</option>
          <option value="careerjunction">Career Junction</option>
          <option value="executive_placements">Executive Placements</option>
          <option value="hire_resolve">Hire Resolve</option>
          <option value="emerge">e-Merge IT</option>
          <option value="pnet">PNet</option>
          <option value="email">Email</option>
          <option value="peopleperhour">PeoplePerHour</option>
          <option value="mock_board">Mock Board</option>
        </select>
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

      <div class="space-y-1 relative">
        <label class="text-xs text-gray-500 font-cyber tracking-wide">State</label>
        <button
          class="w-full text-left bg-gray-950 border rounded px-3 py-1.5 text-xs font-mono transition-colors"
          :class="selectedStates.length ? 'border-cyber-cyan/60 text-cyber-cyan' : 'border-cyan-900/40 text-gray-400 hover:border-cyan-700'"
          @click="statePopoverOpen = !statePopoverOpen"
        >
          {{ selectedStates.length ? `${selectedStates.length} selected` : 'All states' }}
        </button>
        <div
          v-if="statePopoverOpen"
          class="absolute left-0 right-0 top-full mt-1 z-30 bg-gray-900 border border-cyan-900/40 rounded shadow-lg max-h-64 overflow-y-auto"
        >
          <label
            v-for="s in ALL_STATES" :key="s"
            class="flex items-center gap-2 px-3 py-1.5 cursor-pointer hover:bg-cyan-900/10 text-xs font-mono text-gray-300"
          >
            <input
              type="checkbox"
              :value="s"
              v-model="selectedStates"
              class="accent-cyber-cyan"
            />
            {{ s }}
          </label>
          <div v-if="selectedStates.length" class="border-t border-cyan-900/30 px-3 py-1.5">
            <button class="text-xs text-gray-600 hover:text-cyber-cyan font-cyber tracking-wide transition-colors" @click="selectedStates = []">Clear</button>
          </div>
        </div>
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
          v-for="tab in (['all', 'discovered', 'qualifying', 'applied', 'active'] as Tab[])"
          :key="tab"
          class="px-4 py-2 text-sm font-cyber font-medium tracking-wide border-b-2 transition-colors capitalize whitespace-nowrap"
          :class="activeTab === tab
            ? 'border-cyber-cyan text-cyber-cyan'
            : 'border-transparent text-gray-400 hover:text-gray-200'"
          @click="activeTab = tab"
        >
          <template v-if="tab === 'qualifying'">
            Qualifying
            <span class="ml-1 text-xs font-mono text-cyber-cyan/70">
              {{ store.data ? (store.data.scored === store.data.discovered ? store.data.qualifying : `${store.data.qualifying} / ${store.data.scored}`) : '' }}
            </span>
          </template>
          <template v-else>
            {{ tab === 'active' ? 'Interview / Offer' : tab.charAt(0).toUpperCase() + tab.slice(1) }}
            <span v-if="tabCount(tab) !== null" class="ml-1 text-xs font-mono text-cyber-cyan/70">{{ tabCount(tab) }}</span>
          </template>
        </button>
      </div>

      <!-- Bulk action bar -->
      <div
        v-if="selectedJobIds.size > 0"
        class="flex items-center gap-3 px-4 py-2 border-b border-cyan-900/40 bg-gray-900/80 shrink-0"
      >
        <span class="text-xs font-cyber text-cyber-cyan tracking-widest">{{ selectedJobIds.size }} selected</span>
        <span class="text-gray-700">|</span>
        <select
          v-model="bulkStateTarget"
          class="text-xs font-mono bg-gray-800 border border-gray-700 rounded px-2 py-1 text-gray-300 focus:outline-none focus:border-cyan-700"
        >
          <option value="">Set state…</option>
          <option v-for="s in ALL_STATES" :key="s" :value="s">{{ s }}</option>
        </select>
        <button
          @click="executeBulkState"
          :disabled="!bulkStateTarget || bulkActionPending"
          class="text-xs font-cyber font-bold tracking-widest px-3 py-1 rounded transition-all disabled:opacity-30"
          style="color:#00e5ff;border:1px solid rgba(0,229,255,0.4);background:rgba(0,229,255,0.06);"
        >{{ bulkActionPending ? '…' : 'Apply' }}</button>
        <span class="flex-1" />
        <button
          @click="executeBulkDelete"
          :disabled="bulkActionPending"
          class="text-xs font-cyber font-bold tracking-widest px-3 py-1 rounded transition-all disabled:opacity-30"
          style="color:#ff4d4d;border:1px solid rgba(255,77,77,0.35);background:rgba(255,77,77,0.06);"
        >Delete {{ selectedJobIds.size }}</button>
        <button
          @click="selectedJobIds = new Set()"
          class="text-xs font-mono text-gray-600 hover:text-gray-400"
        >✕</button>
      </div>

      <!-- Job table -->
      <div class="flex-1 overflow-y-auto" @click.self="sourcePopoverOpen = false; statePopoverOpen = false; colsPopoverOpen = false">
        <table class="w-full text-sm border-collapse table-fixed">
          <thead class="sticky top-0 bg-gray-900 border-b border-cyan-900/40 z-10">
            <tr>
              <th class="w-10 px-3 py-3 shrink-0">
                <input
                  type="checkbox"
                  class="accent-cyber-cyan cursor-pointer"
                  :checked="allCurrentPageSelected"
                  :indeterminate="someCurrentPageSelected && !allCurrentPageSelected"
                  @click.stop="toggleSelectAll"
                />
              </th>
              <th v-if="visibleCols.has('title')" :style="thStyle('title')" class="relative text-left px-4 py-3 text-xs font-cyber font-medium tracking-widest uppercase" :class="thSortClass('title')" @click="toggleSort('title')">
                Title{{ sortArrow('title') }}
                <span class="absolute right-0 top-0 bottom-0 w-1 cursor-col-resize hover:bg-cyber-cyan/40" @mousedown.stop="startResize($event,'title')" @dblclick.stop="resetColWidth('title')"></span>
              </th>
              <th v-if="visibleCols.has('company')" :style="thStyle('company')" class="relative text-left px-4 py-3 text-xs font-cyber font-medium tracking-widest uppercase" :class="thSortClass('company_name')" @click="toggleSort('company_name')">
                Company{{ sortArrow('company_name') }}
                <span class="absolute right-0 top-0 bottom-0 w-1 cursor-col-resize hover:bg-cyber-cyan/40" @mousedown.stop="startResize($event,'company')" @dblclick.stop="resetColWidth('company')"></span>
              </th>
              <th v-if="visibleCols.has('score')" :style="thStyle('score')" class="relative text-left px-4 py-3 text-xs font-cyber font-medium tracking-widest uppercase" :class="thSortClass('score')" @click="toggleSort('score')">
                Score{{ sortArrow('score') }}
                <span class="absolute right-0 top-0 bottom-0 w-1 cursor-col-resize hover:bg-cyber-cyan/40" @mousedown.stop="startResize($event,'score')" @dblclick.stop="resetColWidth('score')"></span>
              </th>
              <th v-if="visibleCols.has('role_type')" :style="thStyle('role_type')" class="relative text-left px-4 py-3 text-xs font-cyber font-medium tracking-widest uppercase" :class="thSortClass('role_type')" @click="toggleSort('role_type')">
                Role Type{{ sortArrow('role_type') }}
                <span class="absolute right-0 top-0 bottom-0 w-1 cursor-col-resize hover:bg-cyber-cyan/40" @mousedown.stop="startResize($event,'role_type')" @dblclick.stop="resetColWidth('role_type')"></span>
              </th>
              <th v-if="visibleCols.has('ats')" :style="thStyle('ats')" class="relative text-left px-4 py-3 text-xs font-cyber font-medium tracking-widest uppercase" :class="thSortClass('ats_type')" @click="toggleSort('ats_type')">
                ATS{{ sortArrow('ats_type') }}
                <span class="absolute right-0 top-0 bottom-0 w-1 cursor-col-resize hover:bg-cyber-cyan/40" @mousedown.stop="startResize($event,'ats')" @dblclick.stop="resetColWidth('ats')"></span>
              </th>
              <th v-if="visibleCols.has('discovered')" :style="thStyle('discovered')" class="relative text-left px-4 py-3 text-xs font-cyber font-medium tracking-widest uppercase" :class="thSortClass('discovered_at')" @click="toggleSort('discovered_at')">
                Discovered{{ sortArrow('discovered_at') }}
                <span class="absolute right-0 top-0 bottom-0 w-1 cursor-col-resize hover:bg-cyber-cyan/40" @mousedown.stop="startResize($event,'discovered')" @dblclick.stop="resetColWidth('discovered')"></span>
              </th>
              <th v-if="visibleCols.has('state')" :style="thStyle('state')" class="relative text-left px-4 py-3 text-xs font-cyber font-medium tracking-widest uppercase" :class="thSortClass('status')" @click="toggleSort('status')">
                State{{ sortArrow('status') }}
                <span class="absolute right-0 top-0 bottom-0 w-1 cursor-col-resize hover:bg-cyber-cyan/40" @mousedown.stop="startResize($event,'state')" @dblclick.stop="resetColWidth('state')"></span>
              </th>
              <th v-if="visibleCols.has('email')" :style="thStyle('email')" class="relative text-left px-4 py-3 text-xs font-cyber font-medium tracking-widest uppercase" :class="thSortClass('email_status')" @click="toggleSort('email_status')">
                Email{{ sortArrow('email_status') }}
                <span class="absolute right-0 top-0 bottom-0 w-1 cursor-col-resize hover:bg-cyber-cyan/40" @mousedown.stop="startResize($event,'email')" @dblclick.stop="resetColWidth('email')"></span>
              </th>
              <th v-if="visibleCols.has('submitted')" :style="thStyle('submitted')" class="relative text-left px-4 py-3 text-xs font-cyber font-medium tracking-widest uppercase" :class="thSortClass('submitted_at')" @click="toggleSort('submitted_at')">
                Submitted{{ sortArrow('submitted_at') }}
                <span class="absolute right-0 top-0 bottom-0 w-1 cursor-col-resize hover:bg-cyber-cyan/40" @mousedown.stop="startResize($event,'submitted')" @dblclick.stop="resetColWidth('submitted')"></span>
              </th>
              <!-- Columns toggle button -->
              <th class="relative text-right px-2 py-3 w-24">
                <button
                  class="text-xs font-cyber tracking-wide px-2 py-1 rounded border transition-colors"
                  :class="colsPopoverOpen ? 'border-cyber-cyan/60 text-cyber-cyan bg-cyber-cyan/5' : 'border-gray-700 text-gray-600 hover:border-gray-500 hover:text-gray-400'"
                  @click.stop="colsPopoverOpen = !colsPopoverOpen; sourcePopoverOpen = false; statePopoverOpen = false"
                >Columns</button>
                <div
                  v-if="colsPopoverOpen"
                  class="absolute right-0 top-full mt-1 z-30 bg-gray-900 border border-cyan-900/40 rounded shadow-lg w-36"
                >
                  <label
                    v-for="col in ALL_PIPELINE_COLS" :key="col"
                    class="flex items-center gap-2 px-3 py-1.5 cursor-pointer hover:bg-cyan-900/10 text-xs font-mono text-gray-300"
                  >
                    <input type="checkbox" :checked="visibleCols.has(col)" @change="toggleCol(col)" class="accent-cyber-cyan" />
                    {{ COL_LABELS[col] }}
                  </label>
                </div>
              </th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="job in sortedJobs"
              :key="job.id"
              class="border-b border-cyan-900/20 hover:bg-cyan-900/10 cursor-pointer transition-colors"
              :class="{ 'bg-cyan-900/15': selectedJobIds.has(job.id) }"
              @click="openRow(job)"
            >
              <td class="w-10 px-3 py-3 shrink-0" @click.stop="toggleJobSelection(job.id, $event)">
                <input
                  type="checkbox"
                  class="accent-cyber-cyan cursor-pointer"
                  :checked="selectedJobIds.has(job.id)"
                  @click.stop="toggleJobSelection(job.id, $event)"
                />
              </td>
              <td v-if="visibleCols.has('title')" class="px-4 py-3 text-gray-100 truncate">{{ job.title }}</td>
              <td v-if="visibleCols.has('company')" class="px-4 py-3 text-gray-300 truncate font-cyber tracking-wide">{{ job.company_name }}</td>
              <td v-if="visibleCols.has('score')" class="px-4 py-3">
                <span
                  class="inline-block rounded px-2 py-0.5 text-xs font-mono font-semibold tabular-nums"
                  :class="scorePillClass(job.score)"
                >
                  {{ job.score != null ? job.score.toFixed(2) : '—' }}
                </span>
              </td>
              <td v-if="visibleCols.has('role_type')" class="px-4 py-3">
                <span
                  v-if="job.role_type && job.role_type !== 'unknown'"
                  class="inline-block rounded px-2 py-0.5 text-xs font-mono"
                  :class="roleTypeBadgeClass(job.role_type)"
                >{{ job.role_type.replace('_', ' ') }}</span>
                <span v-else class="text-gray-700 text-xs font-mono">—</span>
              </td>
              <td v-if="visibleCols.has('ats')" class="px-4 py-3 text-gray-500 text-xs font-mono">{{ job.ats_type ?? '—' }}</td>
              <td v-if="visibleCols.has('discovered')" class="px-4 py-3 text-gray-600 text-xs tabular-nums font-mono">{{ fmtDate(job.discovered_at) }}</td>
              <td v-if="visibleCols.has('state')" class="px-4 py-3">
                <span
                  v-if="job.status"
                  class="inline-block rounded px-2 py-0.5 text-xs font-mono"
                  :class="stateBadgeClass(job.status)"
                >{{ job.status }}</span>
                <span v-else class="text-gray-700 text-xs font-mono">—</span>
              </td>
              <td v-if="visibleCols.has('email')" class="px-4 py-3">
                <span
                  v-if="job.email_status"
                  class="inline-block rounded px-2 py-0.5 text-xs font-mono"
                  :class="emailBadgeClass(job.email_status)"
                >{{ job.email_status }}</span>
                <span v-else class="text-gray-700 text-xs font-mono">—</span>
              </td>
              <td v-if="visibleCols.has('submitted')" class="px-4 py-3 text-gray-600 text-xs tabular-nums font-mono">{{ fmtDate(job.submitted_at ?? null) }}</td>
              <td></td>
            </tr>

            <tr v-if="!loading && jobs.length === 0">
              <td colspan="11" class="px-4 py-12 text-center text-gray-600 font-mono">No jobs found</td>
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
          <div class="flex items-start justify-between gap-2">
            <h3 class="text-lg font-cyber font-semibold text-gray-100 tracking-wide">{{ selectedJob.title }}</h3>
            <button
              class="shrink-0 px-2 py-1 text-xs rounded border font-cyber tracking-wide transition-colors"
              :class="deleteConfirming
                ? 'bg-cyber-magenta/20 border-cyber-magenta/60 text-cyber-magenta hover:bg-cyber-magenta/30'
                : 'bg-transparent border-gray-700 text-gray-600 hover:border-cyber-magenta/50 hover:text-cyber-magenta'"
              :title="deleteConfirming ? 'Click again to confirm deletion' : 'Delete this listing'"
              @click="deleteJob(selectedJob!.id)"
            >{{ deleteConfirming ? 'Confirm?' : '🗑' }}</button>
          </div>
          <div class="text-gray-400 mt-1 font-cyber tracking-wide">
            {{ selectedJob.company_name }}
            <span v-if="selectedJob.location" class="mx-1 text-gray-700">·</span>
            <span v-if="selectedJob.location" class="text-gray-500">{{ selectedJob.location }}</span>
          </div>
          <div class="flex items-center gap-3 mt-1">
            <span class="text-gray-400 font-mono text-xs">{{ fmtSalary(
              selectedJob.salary_min_converted ?? selectedJob.salary_min,
              selectedJob.salary_max_converted ?? selectedJob.salary_max,
              selectedJob.salary_converted_currency ?? selectedJob.currency
            ) }}</span>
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
          <button
            class="px-4 py-2 text-xs font-cyber font-medium tracking-wide border-b-2 transition-colors"
            :class="detailTab === 'interviews' ? 'border-cyber-cyan text-cyber-cyan' : 'border-transparent text-gray-400 hover:text-gray-200'"
            @click="detailTab = 'interviews'"
          >
            Interviews
            <span v-if="interviewRounds.length > 0" class="ml-1 text-gray-500 font-mono">({{ interviewRounds.length }})</span>
          </button>
        </div>

        <!-- Emails tab -->
        <EmailQueue
          v-if="detailTab === 'emails' && selectedApp"
          :application-id="selectedApp.id"
          @count="emailCount = $event"
        />

        <!-- Interviews tab -->
        <template v-if="detailTab === 'interviews' && selectedApp">
          <div class="space-y-3">
            <!-- Add round button -->
            <div class="flex items-center justify-between">
              <h4 class="text-xs uppercase tracking-widest text-gray-500 font-cyber font-semibold">Interview Rounds</h4>
              <button
                v-if="!editingRound"
                @click="startNewRound"
                class="text-xs font-cyber font-medium tracking-wide px-3 py-1 rounded border transition-colors"
                style="color:#00e5ff;border-color:rgba(0,229,255,0.4);background:rgba(0,229,255,0.06);"
              >+ Add Round</button>
            </div>

            <!-- New / edit form -->
            <div
              v-if="editingRound"
              class="rounded-lg p-3 space-y-2 text-xs"
              style="background:rgba(0,229,255,0.04);border:1px solid rgba(0,229,255,0.2);"
            >
              <div class="grid grid-cols-2 gap-2">
                <div>
                  <div class="text-[10px] text-gray-500 uppercase tracking-widest mb-1">Round #</div>
                  <input
                    v-model.number="editingRound.round_number"
                    type="number" min="1"
                    class="w-full bg-gray-800 border border-cyan-900/40 rounded px-2 py-1 font-mono text-gray-200 focus:outline-none focus:border-cyber-cyan"
                  />
                </div>
                <div>
                  <div class="text-[10px] text-gray-500 uppercase tracking-widest mb-1">Type</div>
                  <select
                    v-model="editingRound.interview_type"
                    class="w-full bg-gray-800 border border-cyan-900/40 rounded px-2 py-1 font-mono text-gray-200 focus:outline-none focus:border-cyber-cyan"
                  >
                    <option value="">—</option>
                    <option value="recruiter_screen">Recruiter / Screening</option>
                    <option value="phone_screen">Phone Screen</option>
                    <option value="technical">Technical</option>
                    <option value="behavioral">Behavioral</option>
                    <option value="panel">Panel</option>
                    <option value="final">Final</option>
                    <option value="other">Other</option>
                  </select>
                </div>
                <div>
                  <div class="text-[10px] text-gray-500 uppercase tracking-widest mb-1">Status</div>
                  <select
                    v-model="editingRound.status"
                    class="w-full bg-gray-800 border border-cyan-900/40 rounded px-2 py-1 font-mono text-gray-200 focus:outline-none focus:border-cyber-cyan"
                  >
                    <option value="scheduled">Scheduled</option>
                    <option value="completed">Completed</option>
                    <option value="cancelled">Cancelled</option>
                  </select>
                </div>
                <div>
                  <div class="text-[10px] text-gray-500 uppercase tracking-widest mb-1">Outcome</div>
                  <select
                    v-model="editingRound.outcome"
                    class="w-full bg-gray-800 border border-cyan-900/40 rounded px-2 py-1 font-mono text-gray-200 focus:outline-none focus:border-cyber-cyan"
                  >
                    <option value="">—</option>
                    <option value="pending">Pending</option>
                    <option value="pass">Pass</option>
                    <option value="fail">Fail</option>
                    <option value="hold">Hold</option>
                  </select>
                </div>
                <div>
                  <div class="text-[10px] text-gray-500 uppercase tracking-widest mb-1">Scheduled</div>
                  <input
                    v-model="editingRound.scheduled_at"
                    type="datetime-local"
                    class="w-full bg-gray-800 border border-cyan-900/40 rounded px-2 py-1 font-mono text-gray-200 focus:outline-none focus:border-cyber-cyan"
                  />
                </div>
                <div>
                  <div class="text-[10px] text-gray-500 uppercase tracking-widest mb-1">Interviewer</div>
                  <input
                    v-model="editingRound.interviewer_name"
                    type="text" placeholder="Name"
                    class="w-full bg-gray-800 border border-cyan-900/40 rounded px-2 py-1 font-mono text-gray-200 focus:outline-none focus:border-cyber-cyan"
                  />
                </div>
              </div>
              <div>
                <div class="text-[10px] text-gray-500 uppercase tracking-widest mb-1">Feedback / Notes</div>
                <textarea
                  v-model="editingRound.feedback"
                  rows="4"
                  placeholder="Interview notes, feedback received…"
                  class="w-full bg-gray-800 border border-cyan-900/40 rounded px-2 py-1.5 font-mono text-gray-200 focus:outline-none focus:border-cyber-cyan resize-y text-xs"
                />
              </div>
              <div class="flex gap-2 pt-1">
                <button
                  @click="saveRound"
                  :disabled="savingRound"
                  class="flex-1 py-1.5 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
                  style="background:rgba(57,255,20,0.1);color:#39ff14;border:1px solid rgba(57,255,20,0.4);"
                >{{ savingRound ? 'SAVING…' : 'SAVE' }}</button>
                <button
                  @click="cancelEdit"
                  class="px-4 py-1.5 text-xs font-cyber font-bold tracking-widest rounded transition-all"
                  style="color:#888;border:1px solid #444;"
                >CANCEL</button>
              </div>
            </div>

            <!-- Round cards -->
            <div v-if="interviewRounds.length === 0 && !editingRound" class="text-xs font-mono text-gray-600 py-4 text-center">
              No interview rounds recorded yet
            </div>
            <div
              v-for="round in interviewRounds"
              :key="round.id"
              class="rounded-lg p-3 space-y-2"
              style="background:rgba(255,255,255,0.03);border:1px solid rgba(255,255,255,0.08);"
            >
              <!-- Round header -->
              <div class="flex items-center justify-between gap-2">
                <div class="flex items-center gap-2">
                  <span class="text-[10px] font-bold font-cyber tracking-widest px-1.5 py-0.5 rounded"
                    style="background:rgba(0,229,255,0.1);color:#00e5ff;border:1px solid rgba(0,229,255,0.3);">
                    R{{ round.round_number }}
                  </span>
                  <span v-if="round.interview_type" class="text-xs font-mono text-gray-400">
                    {{ round.interview_type.replace('_', ' ') }}
                  </span>
                  <span
                    v-if="round.outcome"
                    class="text-[9px] font-mono font-bold uppercase tracking-widest px-1.5 py-0.5 rounded"
                    :style="round.outcome === 'pass' ? 'color:#39ff14;border:1px solid rgba(57,255,20,0.4);background:rgba(57,255,20,0.06);'
                          : round.outcome === 'fail' ? 'color:#e040fb;border:1px solid rgba(224,64,251,0.4);background:rgba(224,64,251,0.06);'
                          : round.outcome === 'hold' ? 'color:#ffab00;border:1px solid rgba(255,171,0,0.4);background:rgba(255,171,0,0.06);'
                          : 'color:#888;border:1px solid #444;'"
                  >{{ round.outcome }}</span>
                </div>
                <div class="flex items-center gap-2 shrink-0">
                  <span class="text-[9px] font-mono text-gray-600 uppercase">{{ round.status }}</span>
                  <button @click="editRound(round)" class="text-[10px] font-mono text-gray-600 hover:text-cyber-cyan transition-colors">edit</button>
                  <button @click="deleteRound(round.id)" class="text-[10px] font-mono text-gray-700 hover:text-cyber-magenta transition-colors">del</button>
                </div>
              </div>
              <div v-if="round.scheduled_at" class="text-[10px] font-mono text-gray-600">
                {{ new Date(round.scheduled_at).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) }}
                <span v-if="round.interviewer_name" class="ml-2 text-gray-700">· {{ round.interviewer_name }}</span>
              </div>
              <div v-if="round.feedback" class="text-xs font-mono text-gray-400 leading-relaxed whitespace-pre-wrap">{{ round.feedback }}</div>
            </div>
          </div>
        </template>

        <!-- Details tab content -->
        <template v-if="detailTab === 'details'">

          <!-- Prepare Application (no active application, or stuck in an unprepped state) -->
          <div v-if="!selectedApp || selectedApp.state === 'pending'">
            <button
              class="w-full py-2 text-xs rounded border font-cyber font-medium tracking-wide transition-colors"
              :class="preparing
                ? 'bg-cyber-cyan/5 border-cyber-cyan/20 text-cyber-cyan/40 cursor-not-allowed'
                : 'bg-cyber-cyan/10 hover:bg-cyber-cyan/20 border-cyber-cyan/40 text-cyber-cyan'"
              :disabled="preparing"
              @click="prepareApp(selectedJob!.id)"
            >
              <span v-if="preparing">{{ autoSubmitEnabled ? 'Submitting…' : 'Preparing…' }}</span>
              <span v-else>{{ autoSubmitEnabled ? 'Auto Submit' : 'Prepare Application' }}</span>
            </button>
          </div>

          <!-- Approve / Reject (manual mode) -->
          <div v-if="selectedApp?.state === 'awaiting_approval'" class="flex gap-2">
            <button
              class="flex-1 py-2 text-xs rounded bg-cyber-green/10 hover:bg-cyber-green/20 border border-cyber-green/40 text-cyber-green font-cyber font-medium tracking-wide transition-colors"
              @click="approveApp(selectedApp.id); closePanel()"
            >{{ autoSubmitEnabled ? 'Approve &amp; Submit' : 'Approve &amp; Queue' }}</button>
            <button
              class="flex-1 py-2 text-xs rounded bg-cyber-magenta/10 hover:bg-cyber-magenta/20 border border-cyber-magenta/40 text-cyber-magenta font-cyber font-medium tracking-wide transition-colors"
              @click="rejectApp(selectedApp.id); closePanel()"
            >Reject</button>
          </div>

          <!-- Application state (always visible — creates bare app if none exists yet) -->
          <div class="space-y-1.5 text-xs text-gray-300">
            <h4 class="text-xs uppercase tracking-widest text-gray-500 font-cyber font-semibold mb-2">Application</h4>
            <div class="flex items-center gap-2 flex-wrap">
              <span class="text-gray-600 w-24 font-cyber tracking-wide shrink-0">State</span>
              <span v-if="selectedApp" class="rounded px-2 py-0.5 font-mono shrink-0" :class="stateBadgeClass(selectedApp.state)">{{ selectedApp.state }}</span>
              <span v-else class="rounded px-2 py-0.5 font-mono shrink-0 bg-gray-800 text-gray-600 border border-gray-700">none</span>
              <div class="flex items-center gap-1 ml-auto">
                <select
                  v-model="manualState"
                  class="text-[10px] font-mono bg-gray-800 border border-cyan-900/40 text-gray-300 px-1.5 py-1 rounded focus:outline-none focus:border-cyber-cyan"
                >
                  <option v-for="s in ALL_STATES" :key="s" :value="s">{{ s }}</option>
                </select>
                <button
                  @click="setAppState"
                  :disabled="settingState || (!!selectedApp && manualState === selectedApp.state) || !manualState"
                  class="text-[10px] font-cyber font-bold tracking-widest px-2 py-1 rounded transition-all disabled:opacity-30"
                  style="color:#00e5ff;border:1px solid rgba(0,229,255,0.4);background:rgba(0,229,255,0.06);"
                >{{ settingState ? '…' : 'Set' }}</button>
              </div>
            </div>
            <div v-if="selectedApp?.email_status" class="flex items-center gap-2">
              <span class="text-gray-600 w-24 font-cyber tracking-wide">Email</span>
              <span class="rounded px-2 py-0.5 font-mono" :class="emailBadgeClass(selectedApp.email_status)">{{ selectedApp.email_status }}</span>
            </div>
            <div v-if="selectedApp?.last_email_at" class="flex items-center gap-2">
              <span class="text-gray-600 w-24 font-cyber tracking-wide">Last email</span>
              <span class="font-mono">{{ fmtDate(selectedApp.last_email_at) }}</span>
            </div>
            <div v-if="selectedApp?.adapter" class="flex items-center gap-2">
              <span class="text-gray-600 w-24 font-cyber tracking-wide">Adapter</span>
              <span class="font-mono">{{ selectedApp.adapter }}</span>
            </div>
            <div v-if="selectedApp?.external_id" class="flex items-center gap-2">
              <span class="text-gray-600 w-24 font-cyber tracking-wide">External ID</span>
              <span class="font-mono">{{ selectedApp.external_id }}</span>
            </div>
            <div v-if="selectedApp?.submitted_at" class="flex items-center gap-2">
              <span class="text-gray-600 w-24 font-cyber tracking-wide">Submitted</span>
              <span class="font-mono">{{ fmtDate(selectedApp.submitted_at) }}</span>
            </div>
          </div>

          <!-- Score breakdown -->
          <div v-if="selectedJob.score_breakdown">
            <h4 class="text-xs uppercase tracking-widest text-gray-500 font-cyber font-semibold mb-2">Score Breakdown</h4>
            <ScoreBreakdown
              :breakdown="selectedJob.score_breakdown"
              :quality-grades="selectedApp?.quality_grades ?? null"
              :job-id="selectedJob.id"
              :source="selectedJob.source"
              @score-updated="onScoreUpdated"
            />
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

  <!-- Toast -->
  <transition name="fade">
    <div
      v-if="toast"
      class="fixed bottom-6 right-6 px-4 py-2.5 rounded font-mono text-xs text-gray-900 font-bold z-50"
      style="background:#00e5ff;"
    >{{ toast }}</div>
  </transition>
</template>

<style scoped>
.fade-enter-active, .fade-leave-active { transition: opacity 0.3s; }
.fade-enter-from, .fade-leave-to { opacity: 0; }
</style>
