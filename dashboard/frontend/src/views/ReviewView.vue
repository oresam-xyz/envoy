<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import type {
  QueueItem, QueueItemKind,
  ReviewItem, BlockedApplication, PendingApprovalApp, UnknownAtsApp, EmailLog,
} from '../types/index'
import { useOverviewStore } from '../stores/overview'

const overviewStore = useOverviewStore()

// ── Raw data stores (one per source) ─────────────────────────────
const reviewItems    = ref<ReviewItem[]>([])
const blockedApps    = ref<BlockedApplication[]>([])
const pendingApps    = ref<PendingApprovalApp[]>([])
const unknownAtsApps = ref<UnknownAtsApp[]>([])
const emailItems     = ref<EmailLog[]>([])

const loading = ref(true)
const error   = ref<string | null>(null)

// ── Cast helpers (type-safe panel access) ─────────────────────────
function asReview(item: QueueItem)      { return item.data as ReviewItem }
function asBlocked(item: QueueItem)     { return item.data as BlockedApplication }
function asPending(item: QueueItem)     { return item.data as PendingApprovalApp }
function asUnknownAts(item: QueueItem)  { return item.data as UnknownAtsApp }

function atsNameFromDomain(domain: string | null): string {
  if (!domain) return 'Unknown ATS'
  const h = domain.toLowerCase().replace(/^www\./, '')
  if (h.endsWith('.workday.com') || h.endsWith('.myworkdayjobs.com')) return 'Workday'
  if (h === 'boards.greenhouse.io' || h.endsWith('.greenhouse.io')) return 'Greenhouse'
  if (h === 'jobs.lever.co' || h.endsWith('.lever.co')) return 'Lever'
  if (h === 'jobs.smartrecruiters.com' || h === 'careers.smartrecruiters.com') return 'SmartRecruiters'
  if (h.includes('taleo.net')) return 'Taleo'
  if (h.includes('icims.com')) return 'iCIMS'
  if (h.includes('jobvite.com')) return 'Jobvite'
  if (h.includes('ashbyhq.com')) return 'Ashby'
  if (h.includes('dover.com')) return 'Dover'
  if (h.includes('breezy.hr')) return 'Breezy HR'
  if (h.includes('workable.com')) return 'Workable'
  if (h.includes('recruitee.com')) return 'Recruitee'
  if (h.includes('teamtailor.com')) return 'Teamtailor'
  if (h.includes('pinpointhq.com')) return 'Pinpoint'
  if (h.includes('bamboohr.com')) return 'BambooHR'
  if (h.includes('personio.com') || h.includes('personio.de')) return 'Personio'
  if (h.includes('rippling.com')) return 'Rippling'
  if (h.includes('successfactors.com')) return 'SAP SuccessFactors'
  if (h.includes('oracle.com') || h.includes('oraclecloud.com')) return 'Oracle HCM'
  if (h.includes('adp.com')) return 'ADP'
  if (h.includes('paylocity.com')) return 'Paylocity'
  if (h.includes('paycom.com')) return 'Paycom'
  if (h.includes('cornerstone')) return 'Cornerstone'
  if (h.includes('indeed.com')) return 'Indeed'
  if (h.includes('linkedin.com')) return 'LinkedIn'
  if (h.includes('jazzhr.com')) return 'JazzHR'
  if (h.includes('fountainhq.com')) return 'Fountain'
  if (h.includes('comeet.com')) return 'Comeet'
  if (h.includes('simplify.hr')) return 'Simplify HR'
  if (h.includes('hireresolve')) return 'Hire Resolve'
  return domain
}
function asEmail(item: QueueItem)       { return item.data as EmailLog }

function isDraft(item: QueueItem)   { return item.kind === 'outreach_draft' || item.kind === 'inbound_reply' }

// ── Mappers ───────────────────────────────────────────────────────
const KIND_BADGE: Record<QueueItemKind, string> = {
  outreach_draft:  'Outreach Draft',
  inbound_reply:   'Inbound Reply',
  interview_slot:  'Interview Slot',
  session_expired: 'Session Expired',
  ats_blocked:     'ATS Blocked',
  submit_failed:   'Submit Failed',
  blocked_app:     'Missing Answer',
  pending_approval:'Pending Approval',
  attention_email: 'Email',
  unknown_ats:       'New ATS Needed',
  system_alert:      'System Alert',
  collab_review:     'Collab Hand-off',
}

const REVIEW_KIND_MAP: Record<string, QueueItemKind> = {
  outreach_draft:   'outreach_draft',
  inbound_reply:    'inbound_reply',
  interview_slot:   'interview_slot',
  session_expired:  'session_expired',
  ats_blocked:       'ats_blocked',
  submit_failed:     'submit_failed',
  system_alert:      'system_alert',
  collab_review:     'collab_review',
}

function mapReviewItem(r: ReviewItem): QueueItem {
  const p = r.payload_original as Record<string, unknown>
  const kind = REVIEW_KIND_MAP[r.type] ?? 'outreach_draft'
  const title = r.type === 'session_expired'
    ? String(p?.board ?? 'Unknown board')
    : r.type === 'ats_blocked'
      ? String(p?.board ?? 'Unknown ATS')
      : r.type === 'submit_failed'
        ? String(p?.reason ?? 'Submit error')
        : r.type === 'system_alert'
            ? String(p?.alert_key ?? 'System Alert').replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase())
            : r.type === 'collab_review'
                ? String(p?.company_name ?? `#${r.entity_id}`)
                : (p?.company_name as string ?? `#${r.entity_id}`)
  const subtitle = r.type === 'session_expired'
    ? 'Session expired — re-login required'
    : r.type === 'ats_blocked'
      ? 'Bot detection — resolve in Chrome'
      : r.type === 'submit_failed'
        ? `${p?.attempts ?? '?'} attempt(s) — ${p?.reason ?? 'unknown error'}`
        : r.type === 'system_alert'
            ? String(p?.message ?? '')
            : r.type === 'collab_review'
                ? String(p?.hand_off_reason ?? (p?.action === 'schedule' ? 'Scheduling request' : 'Human review needed'))
                : (p?.to as string ?? '')
  return {
    key:       `review_${r.id}`,
    kind,
    title,
    subtitle,
    timestamp: r.created_at,
    badge:     KIND_BADGE[kind],
    data:      r,
  }
}

function mapBlockedApp(b: BlockedApplication): QueueItem {
  return {
    key:       `blocked_${b.id}`,
    kind:      'blocked_app',
    title:     b.job_title,
    subtitle:  b.company_name,
    timestamp: new Date().toISOString(),
    badge:     KIND_BADGE.blocked_app,
    data:      b,
  }
}

function mapPendingApp(p: PendingApprovalApp): QueueItem {
  return {
    key:       `approval_${p.id}`,
    kind:      'pending_approval',
    title:     p.job_title,
    subtitle:  p.ats_type ?? 'unknown',
    timestamp: new Date().toISOString(),
    badge:     KIND_BADGE.pending_approval,
    data:      p,
  }
}

function mapEmailLog(e: EmailLog): QueueItem {
  return {
    key:       `email_${e.id}`,
    kind:      'attention_email',
    title:     e.subject || '(no subject)',
    subtitle:  e.sender,
    timestamp: e.received_at,
    badge:     KIND_BADGE.attention_email,
    data:      e,
  }
}

function mapUnknownAts(u: UnknownAtsApp): QueueItem {
  return {
    key:       `unknown_ats_${u.id}`,
    kind:      'unknown_ats',
    title:     u.job_title,
    subtitle:  u.redirect_domain ? `→ ${u.redirect_domain}` : u.company_name,
    timestamp: new Date().toISOString(),
    badge:     KIND_BADGE.unknown_ats,
    data:      u,
  }
}

// ── Kind priority (lower = shown first) ──────────────────────────
const KIND_PRIORITY: Record<QueueItemKind, number> = {
  pending_approval: 0,
  blocked_app:      1,
  session_expired:  1,
  ats_blocked:      1,
  submit_failed:    1,
  unknown_ats:      2,
  attention_email:  3,
  outreach_draft:   4,
  inbound_reply:    4,
  interview_slot:    4,
  system_alert:      1,
  collab_review:     3,
}

// ── Merged, sorted, filtered, paged list ─────────────────────────
const PAGE_SIZE = 25
const page = ref(1)
const filterKind = ref<QueueItemKind | ''>('')

const allItems = computed<QueueItem[]>(() => {
  const items: QueueItem[] = [
    ...reviewItems.value.map(mapReviewItem),
    ...blockedApps.value.map(mapBlockedApp),
    ...pendingApps.value.map(mapPendingApp),
    ...unknownAtsApps.value.map(mapUnknownAts),
    ...emailItems.value.map(mapEmailLog),
  ]
  items.sort((a, b) => {
    const pd = KIND_PRIORITY[a.kind] - KIND_PRIORITY[b.kind]
    if (pd !== 0) return pd
    return new Date(b.timestamp).getTime() - new Date(a.timestamp).getTime()
  })
  return items
})

const filteredItems = computed<QueueItem[]>(() =>
  filterKind.value ? allItems.value.filter(i => i.kind === filterKind.value) : allItems.value
)

const totalPages = computed(() => Math.max(1, Math.ceil(filteredItems.value.length / PAGE_SIZE)))

const pagedItems = computed(() =>
  filteredItems.value.slice((page.value - 1) * PAGE_SIZE, page.value * PAGE_SIZE)
)

function setFilter(kind: QueueItemKind | '') {
  filterKind.value = kind
  page.value = 1
}

// ── Fetch functions ───────────────────────────────────────────────
async function fetchReviewItems() {
  try {
    const r = await fetch('/api/review')
    if (!r.ok) throw new Error(`HTTP ${r.status}`)
    reviewItems.value = await r.json()
  } catch (e: unknown) {
    error.value = e instanceof Error ? e.message : String(e)
  }
}

async function fetchBlocked() {
  try {
    const r = await fetch('/api/applications/blocked')
    if (!r.ok) throw new Error(`HTTP ${r.status}`)
    const data = await r.json()
    blockedApps.value    = data.blocked ?? []
    pendingApps.value    = data.pending_approval ?? []
    unknownAtsApps.value = data.unknown_ats ?? []
  } catch { /* non-fatal */ }
}

async function fetchEmails() {
  try {
    const r = await fetch('/api/emails?actioned=false&attention=true&per_page=50')
    if (!r.ok) throw new Error(`HTTP ${r.status}`)
    const data = await r.json()
    emailItems.value = data.items ?? []
  } catch { emailItems.value = [] }
}

async function fetchAll() {
  loading.value = true
  error.value = null
  await Promise.all([fetchReviewItems(), fetchBlocked(), fetchEmails()])
  page.value = 1
  loading.value = false
}

// ── Selected item + panel state ───────────────────────────────────
const selected = ref<QueueItem | null>(null)

// Review item edit state
const editedTo      = ref('')
const editedSubject = ref('')
const editedBody    = ref('')

// Blocked app answer state
const draftAnswers = ref<Record<number, string>>({})
const resolving    = ref(false)

// Pending approval detail (fetched on panel open)
const pendingAppDetail = ref<{
  apply_url: string | null
  cover_letter: string | null
  submitted_answers: Array<{ name: string; value: string; source: string; confidence: number }> | null
} | null>(null)
const pendingDetailLoading = ref(false)
const coverLetterCopied = ref(false)

function copyToClipboard(text: string | null) {
  if (!text) return
  navigator.clipboard.writeText(text).then(() => {
    coverLetterCopied.value = true
    setTimeout(() => { coverLetterCopied.value = false }, 2000)
  })
}

// Shared action state
const actionPending     = ref(false)
const autoSubmitEnabled = ref(false)
const toast         = ref<string | null>(null)

function showToast(msg: string) {
  toast.value = msg
  setTimeout(() => { toast.value = null }, 3000)
}

function openItem(item: QueueItem) {
  selected.value = item
  pendingAppDetail.value = null
  draftAnswers.value = {}

  if (isDraft(item)) {
    const r = asReview(item)
    const p = (r.payload_edited ?? r.payload_original) as Record<string, unknown>
    editedTo.value      = p?.to      as string ?? ''
    editedSubject.value = p?.subject as string ?? ''
    editedBody.value    = p?.body    as string ?? ''
  } else if (item.kind === 'blocked_app') {
    // Pre-initialise every key so Vue 3 reactivity tracks mutations reliably
    asBlocked(item).blocked_questions.forEach(q => { draftAnswers.value[q.id] = '' })
  } else if (item.kind === 'pending_approval') {
    const p = asPending(item)
    pendingDetailLoading.value = true
    fetch(`/api/applications/${p.id}`)
      .then(r => r.json())
      .then(data => {
        pendingAppDetail.value = {
          apply_url: data.apply_url ?? p.apply_url ?? null,
          cover_letter: data.cover_letter ?? null,
          submitted_answers: data.submitted_answers ?? null,
        }
      })
      .catch(() => {
        pendingAppDetail.value = { apply_url: p.apply_url ?? null, cover_letter: null, submitted_answers: null }
      })
      .finally(() => { pendingDetailLoading.value = false })
  }
}

function closePanel() {
  selected.value = null
  pendingAppDetail.value = null
  coverLetterCopied.value = false
  draftAnswers.value = {}
  editedTo.value = editedSubject.value = editedBody.value = ''
}

// ── Review item actions ───────────────────────────────────────────
async function saveReviewEdit(item: QueueItem) {
  const r = asReview(item)
  const payload = {
    ...(r.payload_edited ?? r.payload_original),
    to:      editedTo.value,
    subject: editedSubject.value,
    body:    editedBody.value,
  }
  await fetch(`/api/review/${r.id}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ payload_edited: payload }),
  })
  r.payload_edited = payload as Record<string, unknown>
}

async function approveReview() {
  if (!selected.value) return
  actionPending.value = true
  try {
    await saveReviewEdit(selected.value)
    const r = asReview(selected.value)
    const res = await fetch(`/api/review/${r.id}/approve`, { method: 'POST' })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    showToast('Approved — email sent')
    closePanel()
    await fetchReviewItems()
    overviewStore.fetch()
  } catch (e: unknown) {
    showToast('Error: ' + (e instanceof Error ? e.message : String(e)))
  } finally {
    actionPending.value = false
  }
}

async function rejectReview() {
  if (!selected.value) return
  actionPending.value = true
  try {
    const r = asReview(selected.value)
    const res = await fetch(`/api/review/${r.id}/reject`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ notes: 'Rejected via dashboard' }),
    })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    showToast('Rejected')
    closePanel()
    await fetchReviewItems()
    overviewStore.fetch()
  } catch (e: unknown) {
    showToast('Error: ' + (e instanceof Error ? e.message : String(e)))
  } finally {
    actionPending.value = false
  }
}

// ── Blocked app actions ───────────────────────────────────────────
async function resolveBlocked() {
  if (!selected.value) return
  resolving.value = true
  try {
    const b = asBlocked(selected.value)
    const answers = b.blocked_questions
      .map(q => {
        const typed = draftAnswers.value[q.id]?.trim() ?? ''
        // If the user left the field blank but there's a suggestion, use it
        const answer = typed || q.suggested_answer?.trim() || ''
        return answer ? { blocked_question_id: q.id, answer, action: 'accept' } : null
      })
      .filter(Boolean) as { blocked_question_id: number; answer: string; action: string }[]

    if (!answers.length) { showToast('Enter or accept an answer for at least one question'); return }

    const r = await fetch(`/api/applications/${b.id}/resolve`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ answers }),
    })
    if (!r.ok) throw new Error(`HTTP ${r.status}`)
    const result = await r.json()
    showToast(result.remaining_blocked === 0
      ? 'Resolved — ready for manual apply'
      : `Saved · ${result.remaining_blocked} question(s) remaining`)
    if (result.remaining_blocked === 0) closePanel()
    await fetchBlocked()
    if (result.remaining_blocked === 0) overviewStore.fetch()
  } catch (e: unknown) {
    showToast('Error: ' + (e instanceof Error ? e.message : String(e)))
  } finally {
    resolving.value = false
  }
}

// ── Pending approval actions ──────────────────────────────────────
async function approvePending(item: QueueItem) {
  actionPending.value = true
  try {
    const p = asPending(item)
    const res = await fetch(`/api/applications/${p.id}/approve`, { method: 'POST' })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    const data = await res.json()
    const state = data?.state ?? ''
    if (state === 'pending') {
      showToast('Submission started — refreshing in 10s…')
      closePanel()
      setTimeout(async () => {
        await fetchBlocked()
        overviewStore.fetch()
      }, 10_000)
    } else if (state === 'submitted') {
      showToast('Submitted')
      closePanel()
      await fetchBlocked()
      overviewStore.fetch()
    } else if (state === 'skipped') {
      showToast('No auto-submit adapter — apply manually via the link above')
    } else {
      showToast('Submission failed — application remains in queue')
      await fetchBlocked()
      overviewStore.fetch()
    }
  } catch (e: unknown) {
    showToast('Error: ' + (e instanceof Error ? e.message : String(e)))
  } finally {
    actionPending.value = false
  }
}

async function markApplied(item: QueueItem) {
  actionPending.value = true
  try {
    const p = asPending(item)
    const res = await fetch(`/api/applications/${p.id}/mark-applied`, { method: 'POST' })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    showToast('Marked as applied')
    closePanel()
    await fetchBlocked()
    overviewStore.fetch()
  } catch (e: unknown) {
    showToast('Error: ' + (e instanceof Error ? e.message : String(e)))
  } finally {
    actionPending.value = false
  }
}

async function rejectPending(item: QueueItem) {
  actionPending.value = true
  try {
    const p = asPending(item)
    const res = await fetch(`/api/applications/${p.id}/reject`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    showToast('Rejected')
    closePanel()
    await fetchBlocked()
    overviewStore.fetch()
  } catch (e: unknown) {
    showToast('Error: ' + (e instanceof Error ? e.message : String(e)))
  } finally {
    actionPending.value = false
  }
}

async function rejectBlocked(item: QueueItem) {
  resolving.value = true
  try {
    const b = asBlocked(item)
    const res = await fetch(`/api/applications/${b.id}/reject`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    showToast('Rejected')
    closePanel()
    await fetchBlocked()
    overviewStore.fetch()
  } catch (e: unknown) {
    showToast('Error: ' + (e instanceof Error ? e.message : String(e)))
  } finally {
    resolving.value = false
  }
}

async function dismissUnknownAts(item: QueueItem) {
  actionPending.value = true
  try {
    const u = asUnknownAts(item)
    const res = await fetch(`/api/applications/${u.id}/dismiss`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    showToast('Dismissed')
    closePanel()
    await fetchBlocked()
    overviewStore.fetch()
  } catch (e: unknown) {
    showToast('Error: ' + (e instanceof Error ? e.message : String(e)))
  } finally {
    actionPending.value = false
  }
}

// ── Email actions ─────────────────────────────────────────────────
async function dismissEmail(item: QueueItem) {
  const e = asEmail(item)
  await fetch(`/api/emails/${e.id}/action`, { method: 'POST' })
  emailItems.value = emailItems.value.filter(x => x.id !== e.id)
  if (selected.value?.key === item.key) closePanel()
  showToast('Dismissed')
  overviewStore.fetch()
}

// ── Display helpers ───────────────────────────────────────────────
const KIND_BADGE_STYLE: Record<QueueItemKind, string> = {
  pending_approval: 'color:#e040fb;border-color:rgba(224,64,251,0.4)',
  blocked_app:      'color:#ffab00;border-color:rgba(255,171,0,0.4)',
  session_expired:  'color:#ffab00;border-color:rgba(255,171,0,0.4)',
  ats_blocked:      'color:#e040fb;border-color:rgba(224,64,251,0.4)',
  submit_failed:    'color:#ff1744;border-color:rgba(255,23,68,0.4)',
  unknown_ats:      'color:#ff6d00;border-color:rgba(255,109,0,0.4)',
  attention_email:  'color:#e040fb;border-color:rgba(224,64,251,0.25)',
  outreach_draft:   'color:#00e5ff;border-color:rgba(0,229,255,0.4)',
  inbound_reply:    'color:#00e5ff;border-color:rgba(0,229,255,0.4)',
  interview_slot:    'color:#888;border-color:rgba(136,136,136,0.4)',
  system_alert:      'color:#e040fb;border-color:rgba(224,64,251,0.4)',
  collab_review:     'color:#ffab00;border-color:rgba(255,171,0,0.4)',
}

function relTime(iso: string): string {
  const diff = Math.floor((Date.now() - new Date(iso).getTime()) / 1000)
  if (diff < 60) return `${diff}s`
  if (diff < 3600) return `${Math.floor(diff / 60)}m`
  if (diff < 86400) return `${Math.floor(diff / 3600)}h`
  return `${Math.floor(diff / 86400)}d`
}

// Summary counts for header
const pendingReviewCount   = computed(() => reviewItems.value.filter(r => r.status === 'pending').length)
const blockedCount         = computed(() => blockedApps.value.length)
const pendingApprovalCount = computed(() => pendingApps.value.length)
const attentionEmailCount  = computed(() => emailItems.value.length)

onMounted(() => {
  fetchAll()
  fetch('/api/settings').then(r => r.json()).then(s => {
    autoSubmitEnabled.value = s?.limits?.auto_submit_enabled ?? false
  })
})

// ── Open external URL in Chrome via backend ───────────────────────
function openInChrome(url: string | null | undefined) {
  if (!url) return
  fetch('/api/util/open-in-chrome', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ url }),
  })
}
</script>

<template>
  <div class="flex h-full overflow-hidden">

    <!-- ── List panel ─────────────────────────────────────────────── -->
    <div class="flex flex-col flex-1 overflow-hidden p-6 gap-4">

      <!-- Header -->
      <div class="flex items-center justify-between shrink-0">
        <div>
          <h1 class="font-cyber font-bold text-xl tracking-widest text-cyber-cyan text-glow-cyan">
            REVIEW QUEUE
          </h1>
          <p class="text-xs font-mono text-gray-500 mt-0.5">
            {{ allItems.length }} item{{ allItems.length !== 1 ? 's' : '' }}
            <template v-if="pendingReviewCount">
              · <span class="text-cyber-cyan">{{ pendingReviewCount }} pending</span>
            </template>
            <template v-if="pendingApprovalCount">
              · <span class="text-cyber-magenta">{{ pendingApprovalCount }} awaiting approval</span>
            </template>
            <template v-if="blockedCount">
              · <span class="text-cyber-amber">{{ blockedCount }} blocked</span>
            </template>
            <template v-if="attentionEmailCount">
              · <span class="text-cyber-magenta">{{ attentionEmailCount }} email{{ attentionEmailCount !== 1 ? 's' : '' }}</span>
            </template>
          </p>
        </div>
        <div class="flex items-center gap-3">
          <select
            :value="filterKind"
            @change="setFilter(($event.target as HTMLSelectElement).value as QueueItemKind | '')"
            class="text-xs font-mono bg-gray-800 border border-cyan-900/50 text-gray-300 px-2 py-1.5 rounded focus:outline-none focus:border-cyber-cyan"
          >
            <option value="">All kinds</option>
            <option value="pending_approval">Pending Approval</option>
            <option value="blocked_app">Missing Answer</option>
            <option value="ats_blocked">ATS Blocked</option>
            <option value="submit_failed">Submit Failed</option>
            <option value="unknown_ats">New ATS Needed</option>
            <option value="attention_email">Email</option>
            <option value="outreach_draft">Outreach Draft</option>
            <option value="inbound_reply">Inbound Reply</option>
            <option value="collab_review">Collab Hand-off</option>
            <option value="session_expired">Session Expired</option>
            <option value="interview_slot">Interview Slot</option>
          </select>
          <button
            @click="fetchAll"
            class="text-xs font-mono text-gray-400 hover:text-cyber-cyan border border-gray-700 hover:border-cyber-cyan/50 px-3 py-1.5 rounded transition-colors"
          >
            Refresh
          </button>
        </div>
      </div>

      <!-- Loading / error -->
      <div v-if="loading" class="shrink-0 text-gray-500 font-mono text-sm">Loading…</div>
      <div v-else-if="error" class="shrink-0 text-cyber-magenta font-mono text-sm">{{ error }}</div>

      <!-- Table + pagination -->
      <template v-else>
        <!-- Empty state -->
        <div v-if="allItems.length === 0" class="flex-1 flex items-center justify-center">
          <div class="text-center">
            <div class="text-4xl mb-3">✓</div>
            <p class="font-mono text-gray-500 text-sm">Nothing to review</p>
          </div>
        </div>

        <template v-else>
          <!-- Table -->
          <div class="flex-1 overflow-auto min-h-0">
            <table class="w-full text-sm font-mono border-collapse">
              <thead>
                <tr class="text-left text-gray-500 text-xs uppercase tracking-widest border-b border-gray-800">
                  <th class="pb-2 pr-3 font-normal w-36">Kind</th>
                  <th class="pb-2 pr-3 font-normal">Title</th>
                  <th class="pb-2 pr-3 font-normal">Detail</th>
                  <th class="pb-2 pr-3 font-normal w-10">Age</th>
                  <th class="pb-2 font-normal w-44 text-right">Actions</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="item in pagedItems"
                  :key="item.key"
                  @click="openItem(item)"
                  class="border-b border-gray-800/50 cursor-pointer transition-colors"
                  :class="selected?.key === item.key ? 'bg-cyan-900/15' : 'hover:bg-gray-800/40'"
                >
                  <!-- Kind badge -->
                  <td class="py-2.5 pr-3">
                    <span
                      class="px-1.5 py-0.5 rounded text-[10px] font-bold uppercase tracking-wider border"
                      :style="KIND_BADGE_STYLE[item.kind]"
                    >{{ item.badge }}</span>
                  </td>

                  <!-- Title -->
                  <td class="py-2.5 pr-3 text-gray-200 font-cyber max-w-[180px] truncate">
                    {{ item.title }}
                  </td>

                  <!-- Subtitle / detail -->
                  <td class="py-2.5 pr-3 text-gray-500 text-xs max-w-[200px] truncate">
                    {{ item.subtitle }}
                  </td>

                  <!-- Age -->
                  <td class="py-2.5 pr-3 text-gray-600 text-xs tabular-nums">
                    {{ relTime(item.timestamp) }}
                  </td>

                  <!-- Inline actions -->
                  <td class="py-2.5 text-right" @click.stop>
                    <!-- Attention email: dismiss inline -->
                    <button
                      v-if="item.kind === 'attention_email'"
                      @click="dismissEmail(item)"
                      class="px-2.5 py-1 text-[10px] font-cyber font-bold tracking-widest rounded transition-all"
                      style="color:#888;border:1px solid #444;"
                    >DISMISS</button>

                    <!-- Pending approval: open panel for cheat-sheet -->
                    <template v-else-if="item.kind === 'pending_approval'">
                      <span class="text-[10px] font-mono text-cyber-magenta/70 hover:text-cyber-magenta transition-colors">
                        Apply →
                      </span>
                    </template>

                    <!-- Everything else: open panel -->
                    <span
                      v-else
                      class="text-[10px] font-mono text-gray-600 hover:text-cyber-cyan transition-colors"
                    >Review →</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <!-- Pagination -->
          <div class="shrink-0 flex items-center justify-between pt-2 border-t border-gray-800">
            <span class="text-xs font-mono text-gray-600">
              {{ filteredItems.length }}{{ filterKind ? ` of ${allItems.length}` : '' }} total · {{ PAGE_SIZE }} per page
            </span>
            <div class="flex items-center gap-3">
              <button
                :disabled="page <= 1"
                @click="page--"
                class="px-3 py-1 text-xs font-mono text-gray-400 border border-gray-700 rounded disabled:opacity-30 hover:border-cyber-cyan hover:text-cyber-cyan transition-colors"
              >← Prev</button>
              <span class="text-xs font-mono text-gray-400">{{ page }} / {{ totalPages }}</span>
              <button
                :disabled="page >= totalPages"
                @click="page++"
                class="px-3 py-1 text-xs font-mono text-gray-400 border border-gray-700 rounded disabled:opacity-30 hover:border-cyber-cyan hover:text-cyber-cyan transition-colors"
              >Next →</button>
            </div>
          </div>
        </template>
      </template>

    </div><!-- /list panel -->

    <!-- ── Detail panel ───────────────────────────────────────────── -->
    <transition name="slide">
      <div
        v-if="selected"
        class="shrink-0 border-l border-cyan-900/40 bg-gray-900/60 flex flex-col overflow-hidden"
        :class="selected.kind === 'blocked_app' ? 'w-[520px]' : 'w-96'"
      >
        <!-- Panel header -->
        <div class="px-5 py-4 border-b border-gray-800 flex items-center justify-between shrink-0">
          <span
            class="text-[10px] font-bold uppercase tracking-wider border px-1.5 py-0.5 rounded"
            :style="KIND_BADGE_STYLE[selected.kind]"
          >{{ selected.badge }}</span>
          <button @click="closePanel" class="text-gray-500 hover:text-gray-200 text-lg leading-none">×</button>
        </div>

        <!-- Panel body -->
        <div class="flex-1 overflow-auto p-5 space-y-5">

          <!-- ── outreach_draft / inbound_reply ─────────────────── -->
          <template v-if="isDraft(selected)">
            <div>
              <div class="text-[10px] font-mono text-gray-500 uppercase tracking-widest mb-1">Company</div>
              <div class="font-cyber text-gray-100">{{ selected.title }}</div>
            </div>
            <div>
              <div class="text-[10px] font-mono text-gray-500 uppercase tracking-widest mb-1">To</div>
              <input
                v-model="editedTo"
                type="email"
                :disabled="asReview(selected).status !== 'pending'"
                class="w-full text-sm font-mono bg-gray-800 border border-cyan-900/50 text-gray-200 px-3 py-2 rounded focus:outline-none focus:border-cyber-cyan disabled:opacity-50"
              />
            </div>
            <div>
              <div class="text-[10px] font-mono text-gray-500 uppercase tracking-widest mb-1">Subject</div>
              <input
                v-model="editedSubject"
                type="text"
                :disabled="asReview(selected).status !== 'pending'"
                class="w-full text-sm font-mono bg-gray-800 border border-cyan-900/50 text-gray-200 px-3 py-2 rounded focus:outline-none focus:border-cyber-cyan disabled:opacity-50"
              />
            </div>
            <div>
              <div class="text-[10px] font-mono text-gray-500 uppercase tracking-widest mb-1">Body</div>
              <textarea
                v-model="editedBody"
                rows="12"
                :disabled="asReview(selected).status !== 'pending'"
                class="w-full text-sm font-mono bg-gray-800 border border-cyan-900/50 text-gray-200 px-3 py-2 rounded focus:outline-none focus:border-cyber-cyan disabled:opacity-50 resize-y"
              />
            </div>
          </template>

          <!-- ── blocked_app ─────────────────────────────────────── -->
          <template v-else-if="selected.kind === 'blocked_app'">
            <div>
              <div class="font-cyber text-gray-100">{{ asBlocked(selected).job_title }}</div>
              <div class="text-xs font-mono text-gray-500 mt-0.5">@ {{ asBlocked(selected).company_name }}</div>
              <div class="text-[10px] font-mono text-cyber-amber/70 mt-1">
                {{ asBlocked(selected).blocked_questions.length }} unanswered question{{ asBlocked(selected).blocked_questions.length !== 1 ? 's' : '' }}
              </div>
            </div>
            <div
              v-for="(q, idx) in asBlocked(selected).blocked_questions"
              :key="q.id"
              class="rounded-lg p-3 space-y-2"
              style="background:rgba(255,171,0,0.04);border:1px solid rgba(255,171,0,0.15);"
            >
              <!-- Question header -->
              <div class="flex items-start justify-between gap-2">
                <span class="text-xs font-mono text-gray-200 leading-snug flex-1">
                  <span class="text-cyber-amber/60 mr-1.5">Q{{ idx + 1 }}.</span>{{ q.question_label }}
                </span>
                <div class="flex items-center gap-1.5 shrink-0">
                  <span v-if="q.field_type" class="text-[9px] font-mono text-gray-600 uppercase tracking-wider">{{ q.field_type }}</span>
                  <span v-if="q.required" class="text-[9px] font-mono text-cyber-magenta/80 uppercase tracking-wider border border-cyber-magenta/30 px-1 py-0.5 rounded">req</span>
                  <span v-else class="text-[9px] font-mono text-gray-600 uppercase tracking-wider">opt</span>
                </div>
              </div>

              <!-- Reasoning -->
              <div v-if="q.reasoning" class="rounded px-2 py-1.5" style="background:rgba(255,109,0,0.04);border:1px solid rgba(255,109,0,0.15);">
                <div class="text-[9px] font-mono text-orange-400/60 uppercase tracking-widest mb-1">Why blocked</div>
                <p class="text-[11px] font-mono text-gray-400 leading-relaxed">{{ q.reasoning }}</p>
              </div>

              <!-- LLM suggestion -->
              <div v-if="q.suggested_answer" class="rounded px-2 py-1.5" style="background:rgba(0,229,255,0.05);border:1px solid rgba(0,229,255,0.12);">
                <div class="text-[9px] font-mono text-cyber-cyan/60 uppercase tracking-widest mb-1">Suggested</div>
                <p class="text-[11px] font-mono text-gray-400 leading-relaxed whitespace-pre-wrap">{{ q.suggested_answer }}</p>
                <button
                  @click="draftAnswers[q.id] = q.suggested_answer"
                  class="mt-1.5 text-[9px] font-mono text-cyber-cyan/70 hover:text-cyber-cyan uppercase tracking-widest transition-colors"
                >Use suggestion ↓</button>
              </div>

              <!-- Answer input -->
              <select
                v-if="q.options && q.options.length"
                v-model="draftAnswers[q.id]"
                class="w-full text-xs font-mono bg-gray-800 text-gray-200 px-2 py-1.5 rounded focus:outline-none"
                style="border:1px solid rgba(255,171,0,0.3);outline:none;"
              >
                <option value="">— select —</option>
                <option v-for="opt in q.options" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
              </select>
              <textarea
                v-else
                v-model="draftAnswers[q.id]"
                rows="4"
                :placeholder="q.suggested_answer ? 'Override suggestion or leave blank to use it…' : 'Your answer…'"
                class="w-full text-xs font-mono bg-gray-800 text-gray-200 px-2 py-2 rounded focus:outline-none resize-y"
                style="border:1px solid rgba(255,171,0,0.3);"
              />
            </div>
          </template>

          <!-- ── pending_approval ────────────────────────────────── -->
          <template v-else-if="selected.kind === 'pending_approval'">
            <div>
              <div class="font-cyber text-gray-100">{{ asPending(selected).job_title }}</div>
              <div class="text-xs font-mono text-gray-500 mt-0.5">{{ asPending(selected).ats_type ?? 'unknown' }} · {{ asPending(selected).company_name }}</div>
            </div>

            <!-- Apply URL + Tailored CV -->
            <div class="space-y-2">
              <div v-if="asPending(selected).apply_url || pendingAppDetail?.apply_url">
                <div class="text-[10px] font-mono text-gray-500 uppercase tracking-widest mb-1.5">Apply URL</div>
                <button
                  @click="openInChrome(pendingAppDetail?.apply_url ?? asPending(selected).apply_url)"
                  class="flex items-center gap-2 w-full px-3 py-2 rounded text-xs font-cyber font-bold tracking-widest transition-all cursor-pointer"
                  style="background:rgba(0,229,255,0.08);color:#00e5ff;border:1px solid rgba(0,229,255,0.35);"
                >
                  <span>OPEN APPLY URL</span>
                  <span class="ml-auto text-[10px] opacity-60">↗</span>
                </button>
              </div>
              <div>
                <div class="text-[10px] font-mono text-gray-500 uppercase tracking-widest mb-1.5">Tailored CV</div>
                <a
                  :href="`/api/applications/${asPending(selected).id}/cv.pdf`"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="flex items-center gap-2 w-full px-3 py-2 rounded text-xs font-cyber font-bold tracking-widest transition-all"
                  style="background:rgba(57,255,20,0.06);color:#39ff14;border:1px solid rgba(57,255,20,0.3);"
                >
                  <span>DOWNLOAD TAILORED CV</span>
                  <span class="ml-auto text-[10px] opacity-60">⬇</span>
                </a>
              </div>
            </div>

            <!-- Cover letter / Proposal (shown immediately below CV) -->
            <div v-if="pendingAppDetail?.cover_letter">
              <div class="flex items-center justify-between mb-1.5">
                <div class="text-[10px] font-mono text-gray-500 uppercase tracking-widest">
                  {{ ['freelancer','upwork','twine','truelancer','peopleperhour'].includes(pendingAppDetail.adapter) ? 'Proposal' : 'Cover Letter' }}
                </div>
                <button
                  @click="copyToClipboard(pendingAppDetail.cover_letter)"
                  class="text-[10px] font-mono uppercase tracking-widest px-2 py-0.5 rounded transition-all"
                  style="color:#00e5ff;border:1px solid rgba(0,229,255,0.3);background:rgba(0,229,255,0.05);"
                  title="Copy to clipboard"
                >{{ coverLetterCopied ? 'COPIED ✓' : 'COPY' }}</button>
              </div>
              <div class="text-xs font-mono text-gray-400 leading-relaxed whitespace-pre-wrap bg-gray-950 rounded p-3 max-h-48 overflow-auto">{{ pendingAppDetail.cover_letter }}</div>
            </div>

            <!-- Loading state -->
            <div v-if="pendingDetailLoading" class="text-xs font-mono text-gray-600 animate-pulse">
              Loading prep details…
            </div>

            <!-- Answer cheat-sheet -->
            <!-- Filter out proposal_text / cover_letter fields when cover_letter is shown separately above -->
            <div v-else-if="pendingAppDetail?.submitted_answers?.length">
              <div class="text-[10px] font-mono text-gray-500 uppercase tracking-widest mb-2">Answer Cheat-Sheet</div>
              <div class="space-y-2">
                <div
                  v-for="ans in pendingAppDetail.submitted_answers.filter(a =>
                    !(pendingAppDetail.cover_letter && (a.name === 'proposal_text' || a.name === 'cover_letter'))
                  )"
                  :key="ans.name"
                  class="rounded p-2.5"
                  style="background:rgba(255,255,255,0.03);border:1px solid rgba(255,255,255,0.07);"
                >
                  <div class="flex items-start justify-between gap-2 mb-1">
                    <span class="text-[10px] font-mono text-gray-400 leading-tight">{{ ans.name }}</span>
                    <span
                      class="text-[9px] font-mono shrink-0 uppercase tracking-widest"
                      :style="ans.source === 'profile' ? 'color:#39ff14' : ans.source === 'llm' ? 'color:#00e5ff' : 'color:#888'"
                    >{{ ans.source }}</span>
                  </div>
                  <div class="text-xs font-mono text-gray-200 whitespace-pre-wrap break-words">{{ ans.value }}</div>
                </div>
              </div>
            </div>
            <div v-else-if="pendingAppDetail && !pendingAppDetail.submitted_answers?.length" class="text-xs font-mono text-gray-600">
              No form questions — this role uses CV-only application.
            </div>
          </template>

          <!-- ── collab_review ──────────────────────────────────── -->
          <template v-else-if="selected.kind === 'collab_review'">
            <div>
              <div class="font-cyber" style="color:#ffab00;">🤝 Collaboration Hand-off</div>
              <div class="text-xs font-mono text-gray-500 mt-0.5">
                {{ (asReview(selected).payload_original as any).company_name || `#${asReview(selected).entity_id}` }}
              </div>
            </div>
            <div>
              <div class="text-[10px] font-mono text-gray-500 uppercase tracking-widest mb-1">Reason</div>
              <p class="text-xs font-mono leading-relaxed" style="color:#aaa;">
                {{ (asReview(selected).payload_original as any).hand_off_reason
                   || ((asReview(selected).payload_original as any).action === 'schedule' ? 'Scheduling request — no calendar available.' : 'Substantive conversation requires human judgment.')
                }}
              </p>
            </div>
            <div>
              <div class="text-[10px] font-mono text-gray-500 uppercase tracking-widest mb-1">Reply-to</div>
              <p class="text-xs font-mono" style="color:#ccc;">{{ (asReview(selected).payload_original as any).to }}</p>
            </div>
            <div>
              <div class="text-[10px] font-mono text-gray-500 uppercase tracking-widest mb-1">Subject</div>
              <p class="text-xs font-mono" style="color:#ccc;">{{ (asReview(selected).payload_original as any).subject }}</p>
            </div>
            <div>
              <p class="text-xs font-mono" style="color:#666;">
                Open Gmail to reply directly — this item has no auto-send draft.
              </p>
            </div>
          </template>

          <!-- ── attention_email ─────────────────────────────────── -->
          <template v-else-if="selected.kind === 'attention_email'">
            <div>
              <div class="font-cyber text-gray-100">{{ asEmail(selected).subject || '(no subject)' }}</div>
              <div class="text-xs font-mono text-gray-500 mt-0.5">{{ asEmail(selected).sender }}</div>
            </div>
            <div>
              <div class="text-[10px] font-mono text-gray-500 uppercase tracking-widest mb-1">Category</div>
              <span class="inline-block rounded px-1.5 py-0.5 text-[10px] font-mono bg-cyber-amber/20 text-cyber-amber border border-cyber-amber/40">
                {{ asEmail(selected).category }}
              </span>
            </div>
            <div v-if="asEmail(selected).body_snippet">
              <div class="text-[10px] font-mono text-gray-500 uppercase tracking-widest mb-1">Snippet</div>
              <p class="text-xs font-mono text-gray-400 leading-relaxed whitespace-pre-line">{{ asEmail(selected).body_snippet }}</p>
            </div>
          </template>

          <!-- ── session_expired ─────────────────────────────────── -->
          <template v-else-if="selected.kind === 'session_expired'">
            <div>
              <div class="font-cyber" style="color:#ffab00;">🔑 Session Expired</div>
              <div class="text-xs font-mono text-gray-500 mt-0.5">
                {{ (asReview(selected).payload_original as any).board }}
              </div>
            </div>
            <div>
              <p class="text-xs font-mono leading-relaxed" style="color:#aaa;">
                The persistent Chrome session for
                <strong style="color:#fff;">{{ (asReview(selected).payload_original as any).board }}</strong>
                has expired. Log in again in the Chrome window, then mark this resolved.
              </p>
            </div>
            <div v-if="(asReview(selected).payload_original as any).board_url">
              <button
                @click="openInChrome((asReview(selected).payload_original as any).board_url)"
                class="inline-block text-xs font-mono px-3 py-1.5 rounded transition-colors cursor-pointer"
                style="color:#00e5ff;border:1px solid rgba(0,229,255,0.4);background:rgba(0,229,255,0.05);"
              >Open {{ (asReview(selected).payload_original as any).board }} ↗</button>
            </div>
          </template>

          <!-- ── system_alert ───────────────────────────────────── -->
          <template v-else-if="selected.kind === 'system_alert'">
            <div>
              <div class="font-cyber" style="color:#e040fb;">⚠ System Alert</div>
              <div class="text-xs font-mono text-gray-500 mt-0.5">
                {{ String((asReview(selected).payload_original as any).alert_key ?? '').replace(/_/g, ' ') }}
              </div>
            </div>
            <div>
              <p class="text-xs font-mono leading-relaxed" style="color:#aaa;">
                {{ (asReview(selected).payload_original as any).message }}
              </p>
            </div>
            <div v-if="(asReview(selected).payload_original as any).action">
              <p class="text-xs font-mono" style="color:#ffab00;">
                → {{ (asReview(selected).payload_original as any).action }}
              </p>
            </div>
          </template>

          <!-- ── unknown_ats ───────────────────────────────────── -->
          <template v-else-if="selected.kind === 'unknown_ats'">
            <div>
              <div class="font-cyber" style="color:#ff6d00;">🔧 New ATS Needed</div>
              <div class="text-xs font-mono text-gray-500 mt-0.5">
                {{ asUnknownAts(selected).company_name }}
              </div>
            </div>
            <div>
              <p class="text-xs font-mono leading-relaxed" style="color:#aaa;">
                CareerJunction redirected this application to an external ATS that we don't have an adapter for yet.
              </p>
              <div v-if="asUnknownAts(selected).redirect_domain" class="mt-3 px-3 py-2 rounded font-mono" style="background:rgba(255,109,0,0.08);border:1px solid rgba(255,109,0,0.3);color:#ff6d00;">
                <div class="text-sm font-bold">{{ atsNameFromDomain(asUnknownAts(selected).redirect_domain) }}</div>
                <div class="text-xs mt-0.5 opacity-60">{{ asUnknownAts(selected).redirect_domain }}</div>
              </div>
              <p class="text-xs font-mono mt-3" style="color:#666;">
                Implement a new ATS adapter for this domain to enable auto-submit, then dismiss this item.
              </p>
            </div>
            <div>
              <button
                @click="openInChrome(asUnknownAts(selected).apply_url)"
                class="inline-block text-xs font-mono px-3 py-1.5 rounded transition-colors cursor-pointer"
                style="color:#00e5ff;border:1px solid rgba(0,229,255,0.4);background:rgba(0,229,255,0.05);"
              >Open CJ apply link ↗</button>
            </div>
          </template>

          <!-- ── submit_failed ─────────────────────────────────── -->
          <template v-else-if="selected.kind === 'submit_failed'">
            <div>
              <div class="font-cyber" style="color:#ff1744;">❌ Submit Failed</div>
              <div class="text-xs font-mono text-gray-500 mt-0.5">
                {{ (asReview(selected).payload_original as any).attempts ?? '?' }} attempt(s)
              </div>
            </div>
            <div>
              <p class="text-xs font-mono" style="color:#aaa;">
                Auto-submission hit the retry cap. Review the error below, then RETRY to reset
                the backoff counter, or DISMISS to reject the application.
              </p>
              <p class="text-xs font-mono mt-2 px-2 py-1 rounded" style="background:rgba(255,23,68,0.08);color:#ff6b6b;">
                {{ (asReview(selected).payload_original as any).reason || 'No details' }}
              </p>
            </div>
          </template>

          <!-- ── ats_blocked ────────────────────────────────────── -->
          <template v-else-if="selected.kind === 'ats_blocked'">
            <div>
              <div class="font-cyber" style="color:#e040fb;">🚫 ATS Blocked</div>
              <div class="text-xs font-mono text-gray-500 mt-0.5">
                {{ (asReview(selected).payload_original as any).board || 'Unknown ATS' }}
              </div>
            </div>
            <div>
              <p class="text-xs font-mono leading-relaxed" style="color:#aaa;">
                <strong style="color:#fff;">{{ (asReview(selected).payload_original as any).board || 'The ATS' }}</strong>
                blocked this session with a bot-detection challenge.
              </p>
              <ol class="text-xs font-mono mt-2 space-y-1" style="color:#aaa;list-style:decimal;padding-left:1.25rem;">
                <li>Open the apply link in Chrome</li>
                <li>Complete the Cloudflare / bot challenge</li>
                <li>Click <strong style="color:#fff;">RETRY</strong> to re-queue the application</li>
              </ol>
              <p v-if="(asReview(selected).payload_original as any).message" class="text-xs font-mono mt-2 opacity-50">
                {{ (asReview(selected).payload_original as any).message }}
              </p>
            </div>
            <div>
              <button
                @click="openInChrome((asReview(selected).payload_original as any).apply_url || (asReview(selected).payload_original as any).board_url)"
                class="inline-block text-xs font-mono px-3 py-1.5 rounded transition-colors cursor-pointer"
                style="color:#00e5ff;border:1px solid rgba(0,229,255,0.4);background:rgba(0,229,255,0.05);"
              >Open apply link ↗</button>
            </div>
          </template>

        </div><!-- /panel body -->

        <!-- Panel actions -->
        <div class="px-5 py-4 border-t border-gray-800 shrink-0">

          <!-- outreach_draft / inbound_reply actions -->
          <template v-if="isDraft(selected) && asReview(selected).status === 'pending'">
            <div class="flex gap-3">
              <button
                @click="approveReview"
                :disabled="actionPending || !editedTo"
                class="flex-1 py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
                style="background:rgba(57,255,20,0.1);color:#39ff14;border:1px solid rgba(57,255,20,0.4);"
              >{{ actionPending ? '…' : 'APPROVE & SEND' }}</button>
              <button
                @click="rejectReview"
                :disabled="actionPending"
                class="flex-1 py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
                style="background:rgba(224,64,251,0.1);color:#e040fb;border:1px solid rgba(224,64,251,0.4);"
              >{{ actionPending ? '…' : 'REJECT' }}</button>
            </div>
          </template>

          <!-- blocked_app action -->
          <template v-else-if="selected.kind === 'blocked_app'">
            <div class="flex gap-3">
              <button
                @click="resolveBlocked"
                :disabled="resolving"
                class="flex-1 py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
                style="background:rgba(255,171,0,0.1);color:#ffab00;border:1px solid rgba(255,171,0,0.4);"
              >{{ resolving ? 'SAVING…' : 'SAVE ANSWERS' }}</button>
              <button
                @click="rejectBlocked(selected)"
                :disabled="resolving"
                class="flex-1 py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
                style="background:rgba(224,64,251,0.1);color:#e040fb;border:1px solid rgba(224,64,251,0.4);"
              >REJECT</button>
            </div>
          </template>

          <!-- pending_approval actions -->
          <template v-else-if="selected.kind === 'pending_approval'">
            <div class="flex gap-3">
              <button
                v-if="autoSubmitEnabled"
                @click="approvePending(selected)"
                :disabled="actionPending"
                class="flex-1 py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
                style="background:rgba(57,255,20,0.1);color:#39ff14;border:1px solid rgba(57,255,20,0.4);"
              >{{ actionPending ? 'SUBMITTING…' : 'APPROVE & SUBMIT' }}</button>
              <button
                v-else
                @click="markApplied(selected)"
                :disabled="actionPending"
                class="flex-1 py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
                style="background:rgba(57,255,20,0.1);color:#39ff14;border:1px solid rgba(57,255,20,0.4);"
              >{{ actionPending ? 'SAVING…' : 'MARK AS APPLIED' }}</button>
              <button
                @click="rejectPending(selected)"
                :disabled="actionPending"
                class="flex-1 py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
                style="background:rgba(224,64,251,0.1);color:#e040fb;border:1px solid rgba(224,64,251,0.4);"
              >{{ actionPending ? '…' : 'SKIP' }}</button>
            </div>
          </template>

          <!-- unknown_ats action -->
          <template v-else-if="selected.kind === 'unknown_ats'">
            <button
              @click="dismissUnknownAts(selected)"
              :disabled="actionPending"
              class="w-full py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
              style="background:rgba(255,109,0,0.1);color:#ff6d00;border:1px solid rgba(255,109,0,0.4);"
            >{{ actionPending ? '…' : 'DISMISS' }}</button>
          </template>

          <!-- collab_review action -->
          <template v-else-if="selected.kind === 'collab_review' && asReview(selected).status === 'pending'">
            <button
              @click="approveReview"
              :disabled="actionPending"
              class="w-full py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
              style="background:rgba(255,171,0,0.1);color:#ffab00;border:1px solid rgba(255,171,0,0.4);"
            >{{ actionPending ? '…' : 'ACKNOWLEDGE' }}</button>
          </template>

          <!-- attention_email action -->
          <template v-else-if="selected.kind === 'attention_email'">
            <button
              @click="dismissEmail(selected)"
              class="w-full py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all"
              style="color:#888;border:1px solid #444;"
            >DISMISS</button>
          </template>

          <!-- system_alert action -->
          <template v-else-if="selected.kind === 'system_alert' && asReview(selected).status === 'pending'">
            <button
              @click="approveReview"
              :disabled="actionPending"
              class="w-full py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
              style="background:rgba(224,64,251,0.1);color:#e040fb;border:1px solid rgba(224,64,251,0.4);"
            >{{ actionPending ? '…' : 'ACKNOWLEDGE' }}</button>
          </template>

          <!-- session_expired action -->
          <template v-else-if="selected.kind === 'session_expired' && asReview(selected).status === 'pending'">
            <button
              @click="approveReview"
              :disabled="actionPending"
              class="w-full py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
              style="background:rgba(255,171,0,0.1);color:#ffab00;border:1px solid rgba(255,171,0,0.4);"
            >{{ actionPending ? '…' : 'MARK RESOLVED' }}</button>
          </template>

          <!-- submit_failed actions -->
          <template v-else-if="selected.kind === 'submit_failed' && asReview(selected).status === 'pending'">
            <div class="flex gap-3">
              <button
                @click="approveReview"
                :disabled="actionPending"
                class="flex-1 py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
                style="background:rgba(57,255,20,0.1);color:#39ff14;border:1px solid rgba(57,255,20,0.4);"
              >{{ actionPending ? '…' : 'RETRY' }}</button>
              <button
                @click="rejectReview"
                :disabled="actionPending"
                class="flex-1 py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
                style="background:rgba(100,100,100,0.1);color:#888;border:1px solid rgba(100,100,100,0.4);"
              >{{ actionPending ? '…' : 'DISMISS' }}</button>
            </div>
          </template>

          <!-- ats_blocked actions -->
          <template v-else-if="selected.kind === 'ats_blocked' && asReview(selected).status === 'pending'">
            <div class="flex gap-3">
              <button
                @click="approveReview"
                :disabled="actionPending"
                class="flex-1 py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
                style="background:rgba(57,255,20,0.1);color:#39ff14;border:1px solid rgba(57,255,20,0.4);"
              >{{ actionPending ? '…' : 'RETRY' }}</button>
              <button
                @click="rejectReview"
                :disabled="actionPending"
                class="flex-1 py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
                style="background:rgba(100,100,100,0.1);color:#888;border:1px solid rgba(100,100,100,0.4);"
              >{{ actionPending ? '…' : 'DISMISS' }}</button>
            </div>
          </template>

          <!-- resolved review item -->
          <template v-else-if="['contact_lookup','outreach_draft','inbound_reply','interview_slot','session_expired','ats_blocked','submit_failed','system_alert','collab_review'].includes(selected.kind)">
            <span
              class="text-xs font-mono uppercase tracking-widest"
              :class="asReview(selected).status === 'approved' ? 'text-cyber-green' : 'text-gray-500'"
            >{{ asReview(selected).status }}</span>
          </template>

        </div>
      </div>
    </transition>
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
.slide-enter-active, .slide-leave-active { transition: width 0.2s ease, opacity 0.2s ease; }
.slide-enter-from, .slide-leave-to { width: 0; opacity: 0; }
.fade-enter-active, .fade-leave-active { transition: opacity 0.3s; }
.fade-enter-from, .fade-leave-to { opacity: 0; }
</style>
