<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import type {
  QueueItem, QueueItemKind,
  ReviewItem, BlockedApplication, PendingApprovalApp, EmailLog,
} from '../types/index'

// ── Raw data stores (one per source) ─────────────────────────────
const reviewItems  = ref<ReviewItem[]>([])
const blockedApps  = ref<BlockedApplication[]>([])
const pendingApps  = ref<PendingApprovalApp[]>([])
const emailItems   = ref<EmailLog[]>([])

const loading = ref(true)
const error   = ref<string | null>(null)

// ── Cast helpers (type-safe panel access) ─────────────────────────
function asReview(item: QueueItem)  { return item.data as ReviewItem }
function asBlocked(item: QueueItem) { return item.data as BlockedApplication }
function asPending(item: QueueItem) { return item.data as PendingApprovalApp }
function asEmail(item: QueueItem)   { return item.data as EmailLog }

function isDraft(item: QueueItem)   { return item.kind === 'outreach_draft' || item.kind === 'inbound_reply' }

// ── Mappers ───────────────────────────────────────────────────────
const KIND_BADGE: Record<QueueItemKind, string> = {
  contact_lookup:  'Contact Lookup',
  outreach_draft:  'Outreach Draft',
  inbound_reply:   'Inbound Reply',
  interview_slot:  'Interview Slot',
  blocked_app:     'Blocked',
  pending_approval:'Pending Approval',
  attention_email: 'Email',
}

const REVIEW_KIND_MAP: Record<string, QueueItemKind> = {
  outreach_contact: 'contact_lookup',
  outreach_draft:   'outreach_draft',
  inbound_reply:    'inbound_reply',
  interview_slot:   'interview_slot',
}

function mapReviewItem(r: ReviewItem): QueueItem {
  const p = r.payload_original as Record<string, unknown>
  const kind = REVIEW_KIND_MAP[r.type] ?? 'contact_lookup'
  const isDraftKind = kind === 'outreach_draft' || kind === 'inbound_reply'
  return {
    key:       `review_${r.id}`,
    kind,
    title:     (p?.company_name as string) ?? `#${r.entity_id}`,
    subtitle:  isDraftKind ? (p?.to as string ?? '') : (p?.found_email as string ?? ''),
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
    subtitle:  p.company_name,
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

// ── Kind priority (lower = shown first) ──────────────────────────
const KIND_PRIORITY: Record<QueueItemKind, number> = {
  pending_approval: 0,
  blocked_app:      1,
  attention_email:  2,
  outreach_draft:   3,
  inbound_reply:    3,
  contact_lookup:   3,
  interview_slot:   3,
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
    blockedApps.value = data.blocked ?? []
    pendingApps.value = data.pending_approval ?? []
  } catch { /* non-fatal */ }
}

async function fetchEmails() {
  try {
    const r = await fetch('/api/emails?actioned=false&per_page=50')
    if (!r.ok) throw new Error(`HTTP ${r.status}`)
    const data = await r.json()
    emailItems.value = (data.items ?? []).filter(
      (e: EmailLog) => e.category === 'follow_up_needed' || e.category === 'unknown'
    )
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
const editedEmail   = ref('')

// Blocked app answer state
const draftAnswers = ref<Record<number, string>>({})
const resolving    = ref(false)

// Shared action state
const actionPending = ref(false)
const toast         = ref<string | null>(null)

function showToast(msg: string) {
  toast.value = msg
  setTimeout(() => { toast.value = null }, 3000)
}

function openItem(item: QueueItem) {
  selected.value = item

  if (isDraft(item)) {
    const r = asReview(item)
    const p = (r.payload_edited ?? r.payload_original) as Record<string, unknown>
    editedTo.value      = p?.to      as string ?? ''
    editedSubject.value = p?.subject as string ?? ''
    editedBody.value    = p?.body    as string ?? ''
  } else if (item.kind === 'contact_lookup') {
    const r = asReview(item)
    const p = (r.payload_edited ?? r.payload_original) as Record<string, unknown>
    editedEmail.value = (p?.confirmed_email as string) || (p?.found_email as string) || ''
  }
}

function closePanel() {
  selected.value = null
  draftAnswers.value = {}
  editedTo.value = editedSubject.value = editedBody.value = editedEmail.value = ''
}

// ── Review item actions ───────────────────────────────────────────
async function saveReviewEdit(item: QueueItem) {
  const r = asReview(item)
  const payload = { ...(r.payload_edited ?? r.payload_original) }
  if (isDraft(item)) {
    payload.to      = editedTo.value
    payload.subject = editedSubject.value
    payload.body    = editedBody.value
  } else {
    payload.confirmed_email = editedEmail.value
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
    showToast(isDraft(selected.value) ? 'Approved — email sent' : 'Approved — contact stored')
    closePanel()
    await fetchReviewItems()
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
      .filter(q => draftAnswers.value[q.id]?.trim())
      .map(q => ({ blocked_question_id: q.id, answer: draftAnswers.value[q.id].trim(), action: 'accept' }))

    if (!answers.length) { showToast('No answers entered'); return }

    const r = await fetch(`/api/applications/${b.id}/resolve`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ answers }),
    })
    if (!r.ok) throw new Error(`HTTP ${r.status}`)
    const result = await r.json()
    showToast(result.remaining_blocked === 0
      ? 'Resolved — re-queued for submission'
      : `Saved · ${result.remaining_blocked} question(s) remaining`)
    if (result.remaining_blocked === 0) closePanel()
    await fetchBlocked()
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
    showToast('Approved — queued for submission')
    closePanel()
    await fetchBlocked()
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
}

// ── Display helpers ───────────────────────────────────────────────
const KIND_BADGE_STYLE: Record<QueueItemKind, string> = {
  pending_approval: 'color:#e040fb;border-color:rgba(224,64,251,0.4)',
  blocked_app:      'color:#ffab00;border-color:rgba(255,171,0,0.4)',
  attention_email:  'color:#e040fb;border-color:rgba(224,64,251,0.25)',
  outreach_draft:   'color:#00e5ff;border-color:rgba(0,229,255,0.4)',
  inbound_reply:    'color:#00e5ff;border-color:rgba(0,229,255,0.4)',
  contact_lookup:   'color:#39ff14;border-color:rgba(57,255,20,0.4)',
  interview_slot:   'color:#888;border-color:rgba(136,136,136,0.4)',
}

function confColour(conf: number | null): string {
  if (conf === null) return '#888'
  if (conf >= 0.8) return '#39ff14'
  if (conf >= 0.65) return '#ffab00'
  return '#e040fb'
}

function fmtConf(conf: number | null): string {
  return conf !== null ? `${Math.round(conf * 100)}%` : '—'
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

onMounted(fetchAll)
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
            <option value="blocked_app">Blocked</option>
            <option value="attention_email">Email</option>
            <option value="outreach_draft">Outreach Draft</option>
            <option value="inbound_reply">Inbound Reply</option>
            <option value="contact_lookup">Contact Lookup</option>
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

                    <!-- Pending approval: approve/reject inline -->
                    <template v-else-if="item.kind === 'pending_approval'">
                      <button
                        @click="approvePending(item)"
                        :disabled="actionPending"
                        class="px-2.5 py-1 text-[10px] font-cyber font-bold tracking-widest rounded transition-all mr-1 disabled:opacity-40"
                        style="background:rgba(57,255,20,0.1);color:#39ff14;border:1px solid rgba(57,255,20,0.4);"
                      >APPROVE</button>
                      <button
                        @click="rejectPending(item)"
                        :disabled="actionPending"
                        class="px-2.5 py-1 text-[10px] font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
                        style="background:rgba(224,64,251,0.1);color:#e040fb;border:1px solid rgba(224,64,251,0.4);"
                      >REJECT</button>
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
        class="w-96 shrink-0 border-l border-cyan-900/40 bg-gray-900/60 flex flex-col overflow-hidden"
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

          <!-- ── contact_lookup ─────────────────────────────────── -->
          <template v-if="selected.kind === 'contact_lookup'">
            <div>
              <div class="text-[10px] font-mono text-gray-500 uppercase tracking-widest mb-1">Company</div>
              <div class="font-cyber text-gray-100">{{ selected.title }}</div>
            </div>
            <div class="flex gap-6">
              <div>
                <div class="text-[10px] font-mono text-gray-500 uppercase tracking-widest mb-1">Confidence</div>
                <span :style="{ color: confColour(asReview(selected).confidence) }" class="font-bold font-mono">
                  {{ fmtConf(asReview(selected).confidence) }}
                </span>
              </div>
              <div>
                <div class="text-[10px] font-mono text-gray-500 uppercase tracking-widest mb-1">Source</div>
                <span class="font-mono text-gray-300 text-xs">
                  {{ (asReview(selected).payload_original as Record<string,unknown>)?.source ?? '—' }}
                </span>
              </div>
            </div>
            <div v-if="asReview(selected).reason">
              <div class="text-[10px] font-mono text-gray-500 uppercase tracking-widest mb-1">Reason</div>
              <div class="text-xs font-mono text-gray-400">{{ asReview(selected).reason }}</div>
            </div>
            <div>
              <div class="text-[10px] font-mono text-gray-500 uppercase tracking-widest mb-1">Contact Email</div>
              <input
                v-model="editedEmail"
                type="email"
                :disabled="asReview(selected).status !== 'pending'"
                class="w-full text-sm font-mono bg-gray-800 border border-cyan-900/50 text-gray-200 px-3 py-2 rounded focus:outline-none focus:border-cyber-cyan disabled:opacity-50"
                placeholder="email@domain.com"
              />
            </div>
            <div>
              <div class="text-[10px] font-mono text-gray-500 uppercase tracking-widest mb-1">Payload</div>
              <pre class="text-[10px] font-mono text-gray-500 bg-gray-950 rounded p-3 overflow-auto max-h-40 whitespace-pre-wrap">{{ JSON.stringify(asReview(selected).payload_original, null, 2) }}</pre>
            </div>
          </template>

          <!-- ── outreach_draft / inbound_reply ─────────────────── -->
          <template v-else-if="isDraft(selected)">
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
            </div>
            <div
              v-for="q in asBlocked(selected).blocked_questions"
              :key="q.id"
              class="space-y-1.5"
            >
              <div class="flex items-center gap-2">
                <span class="text-xs font-mono text-gray-300">{{ q.question_label }}</span>
                <span v-if="q.required" class="text-[10px] font-mono text-cyber-magenta/70">required</span>
              </div>
              <p v-if="q.suggested_answer" class="text-[10px] font-mono text-gray-600">
                suggested: <span class="text-gray-400">{{ q.suggested_answer }}</span>
              </p>
              <select
                v-if="q.options && q.options.length"
                v-model="draftAnswers[q.id]"
                class="w-full text-xs font-mono bg-gray-800 border border-gray-700 text-gray-200 px-2 py-1.5 rounded focus:outline-none focus:border-cyber-amber"
              >
                <option value="">— select —</option>
                <option v-for="opt in q.options" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
              </select>
              <textarea
                v-else
                v-model="draftAnswers[q.id]"
                rows="2"
                :placeholder="q.suggested_answer ?? 'Your answer…'"
                class="w-full text-xs font-mono bg-gray-800 border border-gray-700 text-gray-200 px-2 py-1.5 rounded focus:outline-none focus:border-cyber-amber resize-none"
              />
            </div>
          </template>

          <!-- ── pending_approval ────────────────────────────────── -->
          <template v-else-if="selected.kind === 'pending_approval'">
            <div>
              <div class="font-cyber text-gray-100">{{ asPending(selected).job_title }}</div>
              <div class="text-xs font-mono text-gray-500 mt-0.5">@ {{ asPending(selected).company_name }}</div>
            </div>
            <p class="text-xs font-mono text-gray-500">
              This application is awaiting your approval before submission.
            </p>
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

        </div><!-- /panel body -->

        <!-- Panel actions -->
        <div class="px-5 py-4 border-t border-gray-800 shrink-0">

          <!-- contact_lookup actions -->
          <template v-if="selected.kind === 'contact_lookup' && asReview(selected).status === 'pending'">
            <div class="flex gap-3">
              <button
                @click="approveReview"
                :disabled="actionPending || !editedEmail"
                class="flex-1 py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
                style="background:rgba(57,255,20,0.1);color:#39ff14;border:1px solid rgba(57,255,20,0.4);"
              >{{ actionPending ? '…' : 'APPROVE' }}</button>
              <button
                @click="rejectReview"
                :disabled="actionPending"
                class="flex-1 py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
                style="background:rgba(224,64,251,0.1);color:#e040fb;border:1px solid rgba(224,64,251,0.4);"
              >{{ actionPending ? '…' : 'REJECT' }}</button>
            </div>
          </template>

          <!-- outreach_draft / inbound_reply actions -->
          <template v-else-if="isDraft(selected) && asReview(selected).status === 'pending'">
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
            <button
              @click="resolveBlocked"
              :disabled="resolving"
              class="w-full py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
              style="background:rgba(255,171,0,0.1);color:#ffab00;border:1px solid rgba(255,171,0,0.4);"
            >{{ resolving ? '…' : 'SAVE ANSWERS' }}</button>
          </template>

          <!-- pending_approval actions -->
          <template v-else-if="selected.kind === 'pending_approval'">
            <div class="flex gap-3">
              <button
                @click="approvePending(selected)"
                :disabled="actionPending"
                class="flex-1 py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
                style="background:rgba(57,255,20,0.1);color:#39ff14;border:1px solid rgba(57,255,20,0.4);"
              >{{ actionPending ? '…' : 'APPROVE & QUEUE' }}</button>
              <button
                @click="rejectPending(selected)"
                :disabled="actionPending"
                class="flex-1 py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all disabled:opacity-40"
                style="background:rgba(224,64,251,0.1);color:#e040fb;border:1px solid rgba(224,64,251,0.4);"
              >{{ actionPending ? '…' : 'REJECT' }}</button>
            </div>
          </template>

          <!-- attention_email action -->
          <template v-else-if="selected.kind === 'attention_email'">
            <button
              @click="dismissEmail(selected)"
              class="w-full py-2 text-xs font-cyber font-bold tracking-widest rounded transition-all"
              style="color:#888;border:1px solid #444;"
            >DISMISS</button>
          </template>

          <!-- resolved review item -->
          <template v-else-if="['contact_lookup','outreach_draft','inbound_reply','interview_slot'].includes(selected.kind)">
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
