<script setup lang="ts">
import { ref, computed, nextTick, watch, onMounted, onUnmounted } from 'vue'

interface StageTimings {
  [stage: string]: { duration_seconds: number }
}

interface RunError {
  stage: string
  message: string
  ts: string
}

interface RunSummary {
  discovered?: number
  new?: number
  duplicates?: number
  errors?: number
  rescored?: number
  disqualified?: number
  pending_grading?: number
  retried?: number
  retry_failed?: number
  applied?: number
  prepped?: number
  needs_input?: number
  apply_failed?: number
  emails_processed?: number
  offerzen_state?: string
  offerzen_live?: boolean
}

interface OrchestratorRun {
  id: number
  started_at: string
  completed_at?: string
  status: string
  current_stage?: string
  stage_started_at?: string
  summary?: RunSummary
  stage_timings?: StageTimings
  errors?: RunError[]
  steps?: string[] | null   // null = full cycle; array = targeted stage run
}

interface OrchestratorStatus {
  is_running: boolean
  current?: OrchestratorRun
  active_runs: OrchestratorRun[]
  last_completed?: OrchestratorRun
  recent_runs: OrchestratorRun[]
}


const STAGES = [
  {
    id: 'discovery',
    label: 'DISCOVERY',
    icon: '⊕',
    desc: 'Fetch new listings from all enabled job boards',
    statKeys: ['new', 'discovered', 'duplicates', 'errors'],
    statLabels: ['new jobs', 'total fetched', 'dupes skipped', 'errors'],
    triggerable: true,
  },
  {
    id: 'scoring',
    label: 'SCORING',
    icon: '◈',
    desc: 'LLM-score new and stale jobs against candidate profile',
    statKeys: ['pending_grading', 'disqualified'],
    statLabels: ['pending grading', 'disqualified'],
    triggerable: true,
  },
  {
    id: 'retry',
    label: 'RETRY',
    icon: '↺',
    desc: 'Re-attempt blocked applications with resolved answers',
    statKeys: ['retried', 'retry_failed'],
    statLabels: ['retried', 'failed'],
    triggerable: true,
  },
  {
    id: 'applying',
    label: 'APPLYING',
    icon: '▶',
    desc: 'Submit applications up to daily limit',
    statKeys: ['prepped', 'applied', 'apply_failed'],
    statLabels: ['prepped', 'submitted', 'failed'],
    triggerable: true,
  },
  {
    id: 'email_monitor',
    label: 'EMAIL',
    icon: '⌘',
    desc: 'Poll inbox for employer responses and classify emails',
    statKeys: ['emails_processed'],
    statLabels: ['processed'],
    triggerable: true,
  },
  {
    id: 'offerzen',
    label: 'OFFERZEN',
    icon: '◉',
    desc: 'Check OfferZen visibility and reapply if eligible',
    statKeys: ['offerzen_state'],
    statLabels: ['state'],
    triggerable: true,
  },
]

interface RunEvent {
  id: number
  run_id: number
  type: string
  payload: Record<string, any>
  ts: string
}

interface TerminalLine {
  id: number
  runId: number
  ts: string
  type: string        // original event type
  level?: string      // for log events: INFO | WARNING | ERROR
  loggerShort?: string
  text: string
  textClass: string   // tailwind classes for the message text
  prefixClass?: string
  prefix?: string
}

const status = ref<OrchestratorStatus | null>(null)
const fetchError = ref<string | null>(null)
const triggering = ref(false)
const triggerMsg = ref<string | null>(null)
const stopping = ref(false)
const eventLog = ref<RunEvent[]>([])
// Live counters accumulated from events during an active run
const liveStats = ref<Record<string, any>>({})
// Auto-scroll flag: false on load so history renders from the top;
// enabled automatically when a new run starts (stage_change event)
const autoScroll = ref(false)

let statusInterval: ReturnType<typeof setInterval> | null = null
let eventSource: EventSource | null = null

// ── status polling ────────────────────────────────────────────────

async function fetchStatus() {
  try {
    const res = await fetch('/api/orchestrator/status')
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    const text = await res.text()
    const data = JSON.parse(text)
    status.value = data
    fetchError.value = null
    // Seed liveStats from DB-backed counts so the discovery card stays accurate
    // even when SSE events were missed (page load mid-run, reconnect, etc.)
    if (data.is_running && data.live_stats) {
      liveStats.value = {
        ...liveStats.value,
        discovered: data.live_stats.discovered ?? liveStats.value.discovered,
        new: data.live_stats.new ?? liveStats.value.new,
        duplicates: data.live_stats.duplicates ?? liveStats.value.duplicates,
      }
    }
  } catch (e: any) {
    const msg = e.message ?? String(e)
    fetchError.value = msg.startsWith('JSON') ? 'Backend returned non-JSON — try refreshing' : msg
  }
}

// ── event stream ──────────────────────────────────────────────────

// ── terminal line builder ─────────────────────────────────────────

function shortLogger(name: string): string {
  // 'envoy.discovery.adapters.hire_resolve' → 'hire_resolve'
  const parts = name.split('.')
  return parts[parts.length - 1]
}

function eventToLine(event: RunEvent): TerminalLine {
  const p = event.payload
  const base = { id: event.id, runId: event.run_id, ts: event.ts, type: event.type }

  if (event.type === 'log') {
    const lvl = p.level as string
    const textClass =
      lvl === 'ERROR'   ? 'text-cyber-magenta' :
      lvl === 'WARNING' ? 'text-cyber-amber' :
      lvl === 'CRITICAL'? 'text-cyber-magenta font-bold' :
                          'text-gray-400'
    return {
      ...base,
      level: lvl,
      loggerShort: shortLogger(p.logger ?? ''),
      text: p.msg ?? '',
      textClass,
    }
  }

  if (event.type === 'stage_change') {
    const stage = (p.stage as string ?? '').toUpperCase()
    return {
      ...base,
      prefix: '▸',
      prefixClass: 'text-cyber-cyan',
      text: `── ${stage} ──`,
      textClass: 'text-cyber-cyan font-bold tracking-widest',
    }
  }

  if (event.type === 'adapter_complete') {
    return {
      ...base,
      prefix: '✓',
      prefixClass: 'text-cyber-green',
      text: `${p.adapter}  +${p.new} new · ${p.fetched} fetched  (total: ${p.total_new} new / ${p.total_discovered} seen)`,
      textClass: 'text-gray-300',
    }
  }

  if (event.type === 'scoring_progress') {
    return {
      ...base,
      prefix: '◈',
      prefixClass: 'text-gray-500',
      text: `pending ${p.pending_grading ?? 0} · disqualified ${p.disqualified ?? 0}${p.total ? ` of ${p.total}` : ''}`,
      textClass: 'text-gray-400',
    }
  }

  if (event.type === 'application_event') {
    const ok = p.state === 'submitted'
    return {
      ...base,
      prefix: ok ? '▶' : '⚠',
      prefixClass: ok ? 'text-cyber-green' : 'text-cyber-amber',
      text: `${p.state}  ${p.title ?? ''}${p.company ? ` @ ${p.company}` : ''}`,
      textClass: ok ? 'text-cyber-green' : 'text-cyber-amber',
    }
  }

  if (event.type === 'run_complete') {
    return {
      ...base,
      prefix: '✓',
      prefixClass: 'text-cyber-green',
      text: `Run complete  new=${p.new ?? '?'} · pending=${p.pending_grading ?? '?'} · prepped=${p.prepped ?? '?'} · submitted=${p.applied ?? '?'}${p.emails_processed != null ? ` · emails=${p.emails_processed}` : ''}`,
      textClass: 'text-cyber-green font-bold',
    }
  }

  if (event.type === 'run_failed') {
    return {
      ...base,
      prefix: '✕',
      prefixClass: 'text-cyber-magenta',
      text: `Run failed (${p.stage})  ${String(p.error ?? '').slice(0, 120)}`,
      textClass: 'text-cyber-magenta font-bold',
    }
  }

  // fallback for unknown event types
  return {
    ...base,
    text: JSON.stringify(p).slice(0, 140),
    textClass: 'text-gray-600',
  }
}

// Terminal lines in chronological order (oldest first = natural log order)
const terminalLines = computed(() =>
  [...eventLog.value].reverse().map(eventToLine)
)

function applyEvent(event: RunEvent) {
  const p = event.payload
  switch (event.type) {
    case 'stage_change':
      // New run starting — switch to tail mode so the user follows live output
      autoScroll.value = true
      if (p.stage === 'discovery') liveStats.value = {}
      break
    case 'discovery_progress':
      liveStats.value = {
        ...liveStats.value,
        new: p.new ?? liveStats.value.new,
        duplicates: p.duplicates ?? liveStats.value.duplicates,
        filtered: p.filtered ?? liveStats.value.filtered,
      }
      break
    case 'adapter_complete':
      liveStats.value = {
        ...liveStats.value,
        discovered: p.total_discovered ?? (liveStats.value.discovered ?? 0),
        new: p.total_new ?? (liveStats.value.new ?? 0),
      }
      break
    case 'scoring_progress':
      liveStats.value = {
        ...liveStats.value,
        rescored: p.rescored ?? liveStats.value.rescored,
        disqualified: p.disqualified ?? liveStats.value.disqualified,
      }
      break
    case 'application_event':
      if (p.state === 'submitted') {
        liveStats.value = { ...liveStats.value, applied: (liveStats.value.applied ?? 0) + 1 }
      } else if (p.state === 'awaiting_approval') {
        liveStats.value = { ...liveStats.value, prepped: (liveStats.value.prepped ?? 0) + 1 }
      } else if (p.state === 'needs_input') {
        liveStats.value = { ...liveStats.value, needs_input: (liveStats.value.needs_input ?? 0) + 1 }
      }
      break
    case 'run_complete':
      liveStats.value = {}
      break
  }
}

const terminalEl = ref<HTMLElement | null>(null)

function connectEventStream() {
  if (eventSource) {
    eventSource.close()
    eventSource = null
  }
  const es = new EventSource('/api/orchestrator/stream')
  eventSource = es

  // Buffer incoming events and flush once per animation frame to avoid
  // hammering Vue reactivity during high-volume catch-up bursts
  let pending: RunEvent[] = []
  let rafId: number | null = null

  function flush() {
    rafId = null
    if (!pending.length) return
    const batch = pending.splice(0)
    eventLog.value = [...eventLog.value, ...batch].slice(-600)
    batch.forEach(applyEvent)
    if (autoScroll.value) {
      nextTick(() => {
        if (terminalEl.value) terminalEl.value.scrollTop = 0
      })
    }
  }

  es.onmessage = (e) => {
    try {
      pending.push(JSON.parse(e.data) as RunEvent)
      if (rafId === null) rafId = requestAnimationFrame(flush)
    } catch { /* ignore malformed */ }
  }

  es.onerror = () => {
    // EventSource reconnects automatically — nothing to do
  }
}

async function stopAndRestart() {
  stopping.value = true
  try {
    await fetch('/api/orchestrator/stop', { method: 'POST' })
    autoScroll.value = true
    await fetchStatus()
  } finally {
    stopping.value = false
  }
}

// ── trigger ───────────────────────────────────────────────────────

async function triggerRun(stageId?: string) {
  triggering.value = true
  triggerMsg.value = null
  try {
    const url = stageId ? `/api/orchestrator/run?steps=${stageId}` : '/api/orchestrator/run'
    const res = await fetch(url, { method: 'POST' })
    if (res.status === 202) {
      triggerMsg.value = stageId ? `started_${stageId}` : 'started'
      autoScroll.value = true
      await fetchStatus()
    } else if (res.status === 409) {
      triggerMsg.value = 'already_running'
    } else {
      triggerMsg.value = `error_${res.status}`
    }
  } catch (e: any) {
    triggerMsg.value = 'network_error'
  } finally {
    triggering.value = false
    setTimeout(() => { triggerMsg.value = null }, 4000)
  }
}

// ── lifecycle ─────────────────────────────────────────────────────

onMounted(async () => {
  await fetchStatus()
  statusInterval = setInterval(fetchStatus, 5000)
  connectEventStream()
})

onUnmounted(() => {
  if (statusInterval) clearInterval(statusInterval)
  if (eventSource) { eventSource.close(); eventSource = null }
})


// ── display helpers ───────────────────────────────────────────────

const activeRun = computed(() => status.value?.current ?? null)
const lastRun = computed(() => status.value?.last_completed ?? null)
const recentRuns = computed(() => status.value?.recent_runs ?? [])
const multiRunActive = computed(() => (status.value?.active_runs?.length ?? 0) > 1)

function stageStatus(stageId: string): 'running' | 'done' | 'error' | 'pending' | 'idle' {
  if (!status.value) return 'idle'
  const activeRuns = status.value.active_runs ?? (activeRun.value ? [activeRun.value] : [])
  if (activeRuns.length) {
    // Aggregate across all concurrent runs — take the highest-priority status seen.
    // Priority: running > error > done > pending > idle
    // First-match would return wrong state when Run A has stage 'done' but Run B has it 'running'.
    const rank = { running: 4, error: 3, done: 2, pending: 1, idle: 0 } as const
    let best: keyof typeof rank = 'idle'
    for (const run of activeRuns) {
      const runSteps = run.steps ?? null
      if (runSteps && !runSteps.includes(stageId)) continue
      let s: keyof typeof rank
      if (run.current_stage === stageId) s = 'running'
      else if (run.errors?.some(e => e.stage === stageId)) s = 'error'
      else if (run.stage_timings?.[stageId]) s = 'done'
      else s = 'pending'
      if (rank[s] > rank[best]) best = s
    }
    return best
  }
  if (!lastRun.value) return 'idle'
  if (lastRun.value.errors?.some(e => e.stage === stageId)) return 'error'
  if (lastRun.value.stage_timings?.[stageId]) return 'done'
  return 'idle'
}

function stageDuration(stageId: string): string | null {
  const activeRuns = status.value?.active_runs ?? (activeRun.value ? [activeRun.value] : [])
  // Pick the first active run that has timing for this stage, then fall back to last run
  const src = activeRuns.find(r => r.stage_timings?.[stageId]) ?? lastRun.value
  const t = src?.stage_timings?.[stageId]
  if (!t) return null
  const s = t.duration_seconds
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`
}

function stageStat(_stageId: string, key: string): string | null {
  // During an active run, prefer live event-driven stats; fall back to summary.
  // After completion, use the final summary_json from the DB.
  const live = status.value?.is_running ? liveStats.value : null
  const summary = activeRun.value?.summary ?? lastRun.value?.summary
  const val = (live && live[key] !== undefined) ? live[key] : (summary as any)?.[key]
  return val !== undefined && val !== null ? String(val) : null
}

function stageErrors(stageId: string): RunError[] {
  const activeRuns = status.value?.active_runs ?? (activeRun.value ? [activeRun.value] : [])
  if (activeRuns.length) {
    return activeRuns.flatMap(r => r.errors?.filter(e => e.stage === stageId) ?? [])
  }
  return lastRun.value?.errors?.filter(e => e.stage === stageId) ?? []
}

function parseUtc(iso: string | null | undefined): Date {
  if (!iso || typeof iso !== 'string') return new Date(0)
  // SQLite datetime('now') returns UTC without 'Z' — append it so JS doesn't
  // misinterpret as local time. Strings that already carry tz info are untouched.
  const s = (iso.endsWith('Z') || iso.includes('+') || iso.includes('-', 10)) ? iso : iso + 'Z'
  return new Date(s)
}

function elapsedSince(iso: string | null | undefined): string {
  if (!iso) return '—'
  const diff = Math.floor((Date.now() - parseUtc(iso).getTime()) / 1000)
  if (diff < 60) return `${diff}s ago`
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`
  return `${Math.floor(diff / 3600)}h ago`
}

function runDuration(run: OrchestratorRun): string | null {
  if (!run.completed_at || !run.started_at) return null
  const s = Math.floor((parseUtc(run.completed_at).getTime() - parseUtc(run.started_at).getTime()) / 1000)
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`
}

function statusColor(s: string) {
  return { completed: 'text-cyber-green', running: 'text-cyber-cyan', failed: 'text-cyber-magenta' }[s] ?? 'text-gray-500'
}

function stageGlowClass(s: ReturnType<typeof stageStatus>) {
  return {
    running: 'border-cyber-cyan glow-cyan-sm stage-pulse',
    done:    'border-cyber-green/60',
    error:   'border-cyber-magenta/70',
    pending: 'border-gray-700/60',
    idle:    'border-gray-700/30',
  }[s]
}

function stageLabelColor(s: ReturnType<typeof stageStatus>) {
  return {
    running: 'text-cyber-cyan text-glow-cyan',
    done:    'text-cyber-green',
    error:   'text-cyber-magenta',
    pending: 'text-gray-500',
    idle:    'text-gray-600',
  }[s]
}

function stageIconColor(s: ReturnType<typeof stageStatus>) {
  return {
    running: 'text-cyber-cyan',
    done:    'text-cyber-green',
    error:   'text-cyber-magenta',
    pending: 'text-gray-600',
    idle:    'text-gray-700',
  }[s]
}

function currentStageSince(stageId: string): string | null {
  const activeRuns = status.value?.active_runs ?? (activeRun.value ? [activeRun.value] : [])
  const run = activeRuns.find(r => r.current_stage === stageId)
  if (!run?.stage_started_at) return null
  return elapsedSince(run.stage_started_at)
}

// When multiple runs are active, returns the run_id executing a given stage (for labelling)
// Returns true when the given stage ran (or the run was a full cycle with steps=null)
function runHadStage(run: OrchestratorRun, stageId: string): boolean {
  return run.steps === null || (run.steps?.includes(stageId) ?? false)
}

// Show stat for a run only if the stage that produces it was actually executed
function runStat(run: OrchestratorRun, stageId: string, key: string): string {
  if (!runHadStage(run, stageId)) return '—'
  const v = (run.summary as any)?.[key]
  return v !== undefined && v !== null ? String(v) : '—'
}

function stageRunId(stageId: string): number | null {
  const activeRuns = status.value?.active_runs ?? (activeRun.value ? [activeRun.value] : [])
  if (activeRuns.length <= 1) return null
  const run = activeRuns.find(r => r.current_stage === stageId)
  return run?.id ?? null
}

// ── log helpers ───────────────────────────────────────────────────

function logTimestamp(iso: string): string {
  try {
    return new Date(iso).toLocaleTimeString('en-ZA', { hour12: false })
  } catch {
    return iso.slice(11, 19)
  }
}
</script>

<template>
  <div class="p-6 space-y-5 max-w-7xl mx-auto">

    <!-- Header -->
    <div class="flex items-center justify-between flex-wrap gap-3">
      <div>
        <h1 class="font-cyber font-bold text-xl tracking-widest text-cyber-cyan text-glow-cyan">
          ORCHESTRATOR
        </h1>
        <p class="text-xs font-mono text-gray-500 mt-0.5 tracking-wide">
          Live pipeline status · status polls every 5s · log stream via SSE
        </p>
      </div>

      <div class="flex items-center gap-3 flex-wrap">
        <!-- Trigger feedback -->
        <span
          v-if="triggerMsg === 'already_running'"
          class="text-xs font-mono text-cyber-amber"
        >Already running</span>
        <span
          v-else-if="triggerMsg === 'started'"
          class="text-xs font-mono text-cyber-green"
        >▶ Cycle started</span>
        <span
          v-else-if="triggerMsg?.startsWith('started_')"
          class="text-xs font-mono text-cyber-green"
        >▶ {{ triggerMsg.slice(8).toUpperCase() }} started</span>
        <span
          v-else-if="triggerMsg && triggerMsg.startsWith('error')"
          class="text-xs font-mono text-cyber-magenta"
        >Trigger failed ({{ triggerMsg }})</span>
        <span
          v-else-if="triggerMsg === 'network_error'"
          class="text-xs font-mono text-cyber-magenta"
        >Network error</span>

        <!-- Status badge -->
        <span
          v-if="status"
          class="flex items-center gap-1.5 px-3 py-1.5 rounded border font-mono text-xs font-bold tracking-widest"
          :class="status.is_running
            ? 'border-cyber-cyan/60 bg-cyber-cyan/5 text-cyber-cyan stage-pulse'
            : 'border-gray-700 bg-gray-800/50 text-gray-500'"
        >
          <span class="w-1.5 h-1.5 rounded-full" :class="status.is_running ? 'bg-cyber-cyan' : 'bg-gray-600'" />
          {{ status.is_running ? 'RUNNING' : 'IDLE' }}
          <template v-if="activeRun"> · {{ elapsedSince(activeRun.started_at) }}</template>
          <template v-else-if="lastRun?.completed_at"> · {{ elapsedSince(lastRun.completed_at) }}</template>
        </span>

        <!-- Stop run + restart -->
        <button
          v-if="status?.is_running"
          :disabled="stopping"
          @click="stopAndRestart"
          class="flex items-center gap-1.5 px-3 py-1.5 rounded border font-cyber font-bold text-xs tracking-widest transition-all duration-150 border-cyber-amber/50 text-cyber-amber hover:bg-cyber-amber/10 cursor-pointer"
          title="Run appears stuck — click to stop it and restart the orchestrator"
        >
          {{ stopping ? '…' : '⚠ STOP' }}
        </button>

        <!-- Run Now button -->
        <button
          :disabled="triggering || status?.is_running"
          @click="triggerRun"
          class="flex items-center gap-2 px-4 py-1.5 rounded border font-cyber font-bold text-xs tracking-widest transition-all duration-150"
          :class="(triggering || status?.is_running)
            ? 'border-gray-700 text-gray-600 cursor-not-allowed'
            : 'border-cyber-cyan/60 text-cyber-cyan hover:bg-cyber-cyan/10 hover:glow-cyan-sm cursor-pointer'"
        >
          <span v-if="triggering" class="stage-pulse">…</span>
          <span v-else-if="status?.is_running">RUNNING</span>
          <span v-else>▶ RUN NOW</span>
        </button>
      </div>
    </div>

    <!-- API error banner -->
    <div
      v-if="fetchError"
      class="border border-cyber-magenta/40 bg-cyber-magenta/5 rounded px-4 py-2 text-xs font-mono text-cyber-magenta"
    >
      ⚠ {{ fetchError }}
    </div>

    <!-- No data yet -->
    <div
      v-if="status && !status.is_running && !status.last_completed"
      class="border border-gray-700/50 rounded-lg p-8 text-center text-gray-500 font-mono text-sm"
    >
      No orchestrator runs recorded yet.<br/>
      <span class="text-xs">Click <span class="text-cyber-cyan font-bold">▶ RUN NOW</span> or start the orchestrator to see live pipeline status.</span>
    </div>

    <!-- Flow diagram -->
    <div v-if="status" class="bg-gray-900/60 border border-cyan-900/30 rounded-lg p-5">
      <div class="flex items-stretch gap-0 overflow-x-auto pb-2">
        <template v-for="(stage, i) in STAGES" :key="stage.id">
          <!-- Separator before monitors, gap between monitors -->
          <div v-if="stage.id === 'email_monitor'" class="w-8 shrink-0 border-l border-dashed border-gray-700/50 ml-1" />
          <div v-else-if="stage.id === 'offerzen'" class="w-3 shrink-0" />

          <!-- Stage node -->
          <div
            class="flex-1 min-w-[140px] border-2 rounded-lg p-4 transition-all duration-300"
            :class="stageGlowClass(stageStatus(stage.id))"
          >
            <div class="flex items-center gap-2 mb-3">
              <span class="text-lg leading-none" :class="stageIconColor(stageStatus(stage.id))">{{ stage.icon }}</span>
              <span class="font-cyber font-bold text-xs tracking-widest" :class="stageLabelColor(stageStatus(stage.id))">
                {{ stage.label }}
              </span>
            </div>

            <!-- Running badge -->
            <div
              v-if="stageStatus(stage.id) === 'running'"
              class="mb-2 inline-flex items-center gap-1.5 px-1.5 py-0.5 bg-cyber-cyan/10 border border-cyber-cyan/30 rounded text-[10px] font-mono text-cyber-cyan"
            >
              <span class="w-1 h-1 rounded-full bg-cyber-cyan stage-pulse inline-block" />
              {{ currentStageSince(stage.id) ?? 'running…' }}
              <span v-if="stageRunId(stage.id) !== null" class="text-cyber-cyan/60">#{{ stageRunId(stage.id) }}</span>
            </div>

            <!-- Error badge -->
            <div
              v-else-if="stageStatus(stage.id) === 'error'"
              class="mb-2 inline-flex items-center gap-1 px-1.5 py-0.5 bg-cyber-magenta/10 border border-cyber-magenta/30 rounded text-[10px] font-mono text-cyber-magenta"
            >
              ✕ {{ stageErrors(stage.id).length }} error{{ stageErrors(stage.id).length !== 1 ? 's' : '' }}
            </div>

            <!-- Duration -->
            <div v-if="stageDuration(stage.id)" class="mb-2 text-[10px] font-mono text-gray-500">
              {{ stageDuration(stage.id) }}
            </div>

            <!-- Stats -->
            <div class="space-y-1">
              <div v-for="(key, ki) in stage.statKeys" :key="key" class="flex items-center justify-between gap-2">
                <span class="text-[10px] font-mono text-gray-600">{{ stage.statLabels[ki] }}</span>
                <span class="text-[11px] font-mono font-bold" :class="stageStat(stage.id, key) !== null ? 'text-gray-300' : 'text-gray-700'">
                  {{ stageStat(stage.id, key) ?? '—' }}
                </span>
              </div>
            </div>

            <!-- Error text -->
            <div v-if="stageErrors(stage.id).length" class="mt-3 space-y-1">
              <div
                v-for="err in stageErrors(stage.id)"
                :key="err.ts"
                class="text-[9px] font-mono text-cyber-magenta/70 border border-cyber-magenta/20 rounded px-1.5 py-1 leading-tight"
                :title="err.message"
              >
                {{ err.message.slice(0, 80) }}{{ err.message.length > 80 ? '…' : '' }}
              </div>
            </div>

            <!-- Per-stage trigger -->
            <button
              v-if="stage.triggerable"
              :disabled="triggering || stageStatus(stage.id) === 'running'"
              @click.stop="triggerRun(stage.id)"
              class="mt-3 w-full text-[9px] font-mono font-bold tracking-widest py-0.5 rounded border transition-all duration-150"
              :class="(triggering || stageStatus(stage.id) === 'running')
                ? 'border-gray-700/40 text-gray-700 cursor-not-allowed'
                : 'border-gray-700/60 text-gray-600 hover:border-cyber-cyan/50 hover:text-cyber-cyan hover:bg-cyber-cyan/5 cursor-pointer'"
            >
              {{ stageStatus(stage.id) === 'running' ? '…' : '▶ RUN' }}
            </button>
          </div>

          <!-- Arrow connector — only between core pipeline stages, not before/between monitors -->
          <div v-if="i < STAGES.length - 1 && STAGES[i].id !== 'applying' && STAGES[i].id !== 'email_monitor'" class="flex items-center px-1 shrink-0">
            <svg width="24" height="16" viewBox="0 0 24 16" fill="none">
              <path
                d="M0 8 H18 M14 3 L20 8 L14 13"
                :stroke="stageStatus(STAGES[i + 1].id) === 'running' ? '#00e5ff'
                       : stageStatus(stage.id) === 'done' ? '#39ff14'
                       : '#1f2937'"
                stroke-width="1.5"
                stroke-linecap="round"
                stroke-linejoin="round"
              />
            </svg>
          </div>
        </template>
      </div>

      <!-- Active stage description / last run footer -->
      <div class="mt-4 pt-4 border-t border-cyan-900/20 min-h-[1.5rem]">
        <template v-for="stage in STAGES" :key="stage.id + '-desc'">
          <div v-if="stageStatus(stage.id) === 'running'" class="text-[11px] font-mono text-gray-400">
            <span class="text-cyber-cyan">{{ stage.label }}</span>
            <span class="text-gray-600 mx-1">›</span>
            {{ stage.desc }}
          </div>
        </template>
        <div v-if="!status.is_running && lastRun" class="text-[11px] font-mono text-gray-600">
          Last cycle completed in {{ runDuration(lastRun) ?? '?' }}
          <template v-if="lastRun.errors?.length">
            ·&nbsp;<span class="text-cyber-magenta">{{ lastRun.errors.length }} error{{ lastRun.errors.length !== 1 ? 's' : '' }}</span>
          </template>
        </div>
      </div>
    </div>

    <!-- Last completed run summary -->
    <div v-if="!status?.is_running && lastRun?.summary" class="bg-gray-900/60 border border-cyan-900/20 rounded-lg p-5">
      <div class="flex items-center justify-between mb-4">
        <h2 class="font-cyber font-bold text-sm tracking-widest text-gray-300">LAST RUN SUMMARY</h2>
        <div class="flex items-center gap-3">
          <span
            class="text-xs font-mono font-bold px-2 py-0.5 rounded border"
            :class="lastRun.status === 'completed'
              ? 'text-cyber-green border-cyber-green/40 bg-cyber-green/5'
              : 'text-cyber-magenta border-cyber-magenta/40 bg-cyber-magenta/5'"
          >{{ lastRun.status.toUpperCase() }}</span>
          <span class="text-xs font-mono text-gray-500">
            {{ runDuration(lastRun) ?? '' }}
            <template v-if="lastRun.completed_at"> · {{ elapsedSince(lastRun.completed_at) }}</template>
          </span>
        </div>
      </div>
      <div class="grid grid-cols-3 sm:grid-cols-6 gap-3">
        <div
          v-for="[label, key] in [['Fetched','discovered'],['New','new'],['Pending','pending_grading'],['Prepped','prepped'],['Applied','applied'],['Emails','emails_processed']]"
          :key="label"
          class="text-center"
        >
          <div class="text-xl font-cyber font-bold text-gray-200">{{ (lastRun.summary as any)[key] ?? '—' }}</div>
          <div class="text-[10px] font-mono text-gray-600 mt-0.5 tracking-wide">{{ label }}</div>
        </div>
      </div>
    </div>

    <!-- ── Terminal log pane ─────────────────────────────────── -->
    <div class="bg-gray-950 border border-cyan-900/20 rounded-lg overflow-hidden">
      <!-- Header -->
      <div class="flex items-center justify-between px-5 py-2 border-b border-cyan-900/15 bg-gray-900/40">
        <div class="flex items-center gap-3">
          <h2 class="font-cyber font-bold text-xs tracking-widest text-gray-400">LOG</h2>
          <span v-if="status?.is_running" class="flex items-center gap-1 text-[10px] font-mono text-cyber-cyan">
            <span class="w-1 h-1 rounded-full bg-cyber-cyan stage-pulse inline-block" />
            streaming
          </span>
          <span v-else-if="eventLog.length" class="text-[10px] font-mono text-gray-600">
            {{ eventLog.length }} lines
          </span>
        </div>
        <!-- Auto-scroll toggle -->
        <button
          v-if="eventLog.length"
          @click="autoScroll = !autoScroll; autoScroll && terminalEl && (terminalEl.scrollTop = 0)"
          class="text-[10px] font-mono px-2 py-0.5 rounded border transition-colors"
          :class="autoScroll
            ? 'border-cyber-cyan/40 text-cyber-cyan bg-cyber-cyan/5'
            : 'border-gray-700 text-gray-600 hover:border-gray-600'"
        >{{ autoScroll ? '⬇ tail' : '⬇ tail' }}</button>
      </div>

      <!-- Terminal body -->
      <div
        ref="terminalEl"
        class="overflow-y-auto font-mono text-[11px] leading-[1.6]"
        style="height: 480px; scrollbar-width: thin; scrollbar-color: #0e4f5a transparent;"
        @scroll="autoScroll = terminalEl ? terminalEl.scrollTop <= 20 : true"
      >
        <div v-if="!terminalLines.length" class="px-5 py-6 text-gray-600 text-center">
          {{ status?.is_running ? 'Waiting for log output…' : 'Run the orchestrator to see live logs here.' }}
        </div>

        <div v-else class="px-2 py-1">
          <div
            v-for="line in terminalLines"
            :key="line.id"
            class="flex items-baseline gap-0 hover:bg-white/[0.02] px-1 py-px rounded"
            :class="line.type === 'run_failed' ? 'bg-cyber-magenta/5' : line.type === 'stage_change' ? 'mt-2 mb-0.5' : ''"
          >
            <!-- Timestamp -->
            <span class="shrink-0 text-gray-700 w-16 mr-2 select-none">{{ logTimestamp(line.ts) }}</span>
            <!-- Run ID badge — only shown when multiple runs are active to reduce noise -->
            <span
              v-if="multiRunActive"
              class="shrink-0 w-10 mr-1 text-[9px] font-mono text-gray-600 select-none text-right"
              :title="`run #${line.runId}`"
            >#{{ line.runId }}</span>

            <!-- Level badge (log events only) -->
            <span
              v-if="line.level"
              class="shrink-0 w-14 mr-2 text-[10px] font-bold select-none"
              :class="line.level === 'ERROR' || line.level === 'CRITICAL' ? 'text-cyber-magenta'
                    : line.level === 'WARNING' ? 'text-cyber-amber'
                    : 'text-gray-600'"
            >{{ line.level }}</span>
            <!-- Structural event prefix -->
            <span v-else-if="line.prefix" class="shrink-0 w-4 mr-2 select-none" :class="line.prefixClass">{{ line.prefix }}</span>
            <span v-else class="shrink-0 w-16 mr-2" />

            <!-- Logger name (log events only) -->
            <span
              v-if="line.loggerShort"
              class="shrink-0 w-28 mr-3 text-gray-600 truncate select-none"
              :title="line.loggerShort"
            >{{ line.loggerShort }}</span>
            <span v-else class="shrink-0 w-28 mr-3" />

            <!-- Message -->
            <span class="min-w-0 break-words" :class="line.textClass">{{ line.text }}</span>
          </div>
        </div>
      </div>
    </div>

    <!-- Recent runs table -->
    <div v-if="recentRuns.length > 0" class="bg-gray-900/60 border border-cyan-900/20 rounded-lg overflow-hidden">
      <div class="px-5 py-3 border-b border-cyan-900/20">
        <h2 class="font-cyber font-bold text-xs tracking-widest text-gray-400">RUN HISTORY</h2>
      </div>
      <div class="overflow-x-auto overflow-y-auto" style="max-height: 420px;">
      <table class="w-full text-xs font-mono">
        <thead>
          <tr class="border-b border-cyan-900/10 text-gray-600 text-[10px] tracking-widest uppercase">
            <th class="text-left px-5 py-2 font-normal">Started</th>
            <th class="text-left px-3 py-2 font-normal">Duration</th>
            <th class="text-left px-3 py-2 font-normal">Status / Stages</th>
            <th class="text-right px-3 py-2 font-normal">New</th>
            <th class="text-right px-3 py-2 font-normal">Disqual</th>
            <th class="text-right px-3 py-2 font-normal">Pending</th>
            <th class="text-right px-3 py-2 font-normal">Submitted</th>
            <th class="text-right px-3 py-2 font-normal">Emails</th>
            <th class="text-right px-5 py-2 font-normal">Errors</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="run in recentRuns"
            :key="run.id"
            class="border-b border-cyan-900/10 hover:bg-cyan-900/5 transition-colors"
          >
            <td class="px-5 py-2.5 text-gray-400">
              {{ parseUtc(run.started_at).toLocaleString('en-ZA', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) }}
            </td>
            <td class="px-3 py-2.5 text-gray-500">{{ runDuration(run) ?? (run.status === 'running' ? '…' : '—') }}</td>
            <td class="px-3 py-2.5">
              <div class="flex items-center gap-2 flex-wrap">
                <span class="font-bold" :class="statusColor(run.status)">{{ run.status.toUpperCase() }}</span>
                <!-- Stage badges — only shown for targeted (non-full-cycle) runs -->
                <template v-if="run.steps !== null && run.steps?.length">
                  <span
                    v-for="s in run.steps"
                    :key="s"
                    class="px-1 py-px rounded text-[9px] font-bold tracking-wide border border-gray-700/60 text-gray-500"
                  >{{ s }}</span>
                </template>
              </div>
            </td>
            <td class="px-3 py-2.5 text-right text-gray-400">{{ runStat(run, 'discovery', 'new') }}</td>
            <td class="px-3 py-2.5 text-right text-gray-400">{{ runStat(run, 'scoring', 'disqualified') }}</td>
            <td class="px-3 py-2.5 text-right text-gray-400">{{ runStat(run, 'scoring', 'pending_grading') }}</td>
            <td class="px-3 py-2.5 text-right text-gray-400">{{ runStat(run, 'applying', 'applied') }}</td>
            <td class="px-3 py-2.5 text-right text-gray-400">{{ runStat(run, 'email_monitor', 'emails_processed') }}</td>
            <td class="px-5 py-2.5 text-right">
              <span v-if="run.errors?.length" class="text-cyber-magenta font-bold">{{ run.errors.length }}</span>
              <span v-else class="text-gray-700">—</span>
            </td>
          </tr>
        </tbody>
      </table>
      </div>
    </div>

  </div>
</template>

<style scoped>
.stage-pulse {
  animation: stage-glow-pulse 2s ease-in-out infinite;
}
@keyframes stage-glow-pulse {
  0%, 100% { opacity: 1; }
  50%       { opacity: 0.5; }
}
</style>
