<script setup lang="ts">
import { computed, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { useOverviewStore } from '../stores/overview'

const store = useOverviewStore()
const data = computed(() => store.data)

const kpis = computed(() => {
  const d = data.value
  if (!d) return []
  return [
    { label: 'Discovered', value: d.discovered, sub: null },
    { label: 'Qualifying', value: d.qualifying, sub: 'meet score threshold' },
    { label: 'Applied', value: d.applied, sub: null },
    { label: 'Responses', value: d.responses, sub: `${(d.response_rate * 100).toFixed(1)}% response rate` },
    { label: 'Interviews', value: d.interviews, sub: null },
  ]
})

// 7a — funnel over time
const funnelMax = computed(() => {
  const d = data.value
  if (!d?.funnel_over_time?.length) return 1
  return Math.max(...d.funnel_over_time.map(w => Math.max(w.discovered, w.applied)), 1)
})

function weekLabel(isoWeek: string): string {
  // "2026-W14" → "W14" for compact display
  const m = isoWeek.match(/W(\d+)$/)
  return m ? `W${m[1]}` : isoWeek
}

// 7f.4 + 7b — max count for bar scaling
const atsMax = computed(() => {
  const d = data.value
  if (!d?.ats_distribution?.length) return 1
  return Math.max(...d.ats_distribution.map(r => r.count), 1)
})
const sourceMax = computed(() => {
  const d = data.value
  if (!d?.by_source?.length) return 1
  return Math.max(...d.by_source.map(r => r.count), 1)
})
const roleTypeMax = computed(() => {
  const d = data.value
  if (!d?.by_role_type?.length) return 1
  return Math.max(...d.by_role_type.map(r => r.count), 1)
})
const roleTypeColour: Record<string, string> = {
  permanent:        'bg-cyber-cyan/70',
  contract:         'bg-cyber-amber/70',
  contract_to_hire: 'bg-cyber-magenta/70',
  unknown:          'bg-gray-600/70',
}

// 7f.6 — score distribution bar height scaling
const scoreDistMax = computed(() => {
  const d = data.value
  if (!d?.score_distribution?.length) return 1
  return Math.max(...d.score_distribution.map(r => r.count), 1)
})

// 7f.7 — disqualifier bar scaling
const disqMax = computed(() => {
  const d = data.value
  if (!d?.disqualifier_hit_rates?.length) return 1
  return Math.max(...d.disqualifier_hit_rates.map(r => r.count), 1)
})

function fmtPct(n: number): string {
  return `${(n * 100).toFixed(0)}%`
}

// band colours
const bandColour: Record<string, string> = {
  '<0.5':   'bg-cyber-magenta',
  '0.5–0.6': 'bg-orange-400',
  '0.6–0.7': 'bg-yellow-400',
  '0.7–0.8': 'bg-lime-400',
  '0.8+':   'bg-cyber-green',
}

// Salary distribution
const salaryBands = computed(() => {
  const sd = data.value?.salary_distribution
  if (!sd) return []
  if (sd.bands) return sd.bands
  if (sd.series?.length) return sd.series[0].bands
  return []
})
const salaryMax = computed(() =>
  Math.max(...salaryBands.value.map(b => b.count), 1)
)
const salaryTitle = computed(() => {
  const sd = data.value?.salary_distribution
  if (!sd) return 'Salary Distribution'
  return sd.currency
    ? `Salary Distribution (${sd.currency} annual)`
    : 'Salary Distribution'
})

// Score → colour for salary bands (calibrated to SA recruiter score range)
function scoreColour(score: number | null | undefined): string {
  if (score == null) return 'rgba(75,85,99,0.5)'
  if (score >= 0.65) return '#00e5ff'   // cyan  — strong fit
  if (score >= 0.5)  return '#39ff14'   // green — good fit
  if (score >= 0.4)  return '#ffab00'   // amber — marginal
  return 'rgba(75,85,99,0.5)'           // gray  — poor fit
}

// Domain distribution
const domainMax = computed(() => {
  const d = data.value
  if (!d?.by_domain?.length) return 1
  return Math.max(...d.by_domain.map(r => r.count), 1)
})
const domainColours: Record<string, string> = {
  'Software Engineering':   'bg-cyber-cyan/70',
  'Data & ML':              'bg-cyber-green/70',
  'Business Analysis':      'bg-cyber-amber/70',
  'Product Management':     'bg-cyber-magenta/70',
  'Design':                 'bg-purple-400/70',
  'Engineering Management': 'bg-blue-400/70',
  'Quality Assurance':      'bg-teal-400/70',
  'Other':                  'bg-gray-600/70',
}

// Skills gap — only show missing skills
const missingSkills = computed(() =>
  (data.value?.skills_gap ?? []).filter(s => !s.in_profile)
)
const skillsMax = computed(() =>
  Math.max(...missingSkills.value.map(s => s.count), 1)
)

// Add-to-profile for skills gap
const addedSkills = ref<Set<string>>(new Set())
const addingSkill = ref<string | null>(null)

async function addSkill(skill: string) {
  if (addedSkills.value.has(skill) || addingSkill.value) return
  addingSkill.value = skill
  try {
    // Fetch current profile first so we don't clobber other fields
    const profileRes = await fetch('/api/profile')
    if (!profileRes.ok) throw new Error('Failed to fetch profile')
    const profile = await profileRes.json()
    const existing: string[] = profile.skills ?? []
    if (existing.map(s => s.toLowerCase()).includes(skill.toLowerCase())) {
      addedSkills.value = new Set([...addedSkills.value, skill])
      return
    }
    const updated = [...existing, skill]
    const res = await fetch('/api/profile', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...profile, skills: updated }),
    })
    if (!res.ok) throw new Error('Failed to update profile')
    addedSkills.value = new Set([...addedSkills.value, skill])
  } catch (e) {
    console.error('addSkill failed:', e)
  } finally {
    addingSkill.value = null
  }
}
</script>

<template>
  <div class="h-full overflow-y-auto p-6 space-y-6">
    <!-- Blocked alert -->
    <div
      v-if="data && data.blocked_count > 0"
      class="flex items-center gap-3 bg-cyber-amber/10 border border-cyber-amber rounded px-4 py-3 text-sm"
    >
      <span class="text-cyber-amber font-cyber font-semibold tracking-wide">
        {{ data.blocked_count }} application{{ data.blocked_count === 1 ? '' : 's' }} waiting for your input
      </span>
      <RouterLink
        to="/review"
        class="ml-auto text-cyber-amber hover:text-white font-mono text-xs transition-colors"
      >
        Review now →
      </RouterLink>
    </div>

    <!-- KPI cards -->
    <div v-if="data" class="grid grid-cols-2 md:grid-cols-5 gap-4">
      <div
        v-for="kpi in kpis"
        :key="kpi.label"
        class="bg-gray-900 rounded p-5 border border-cyan-900/40 scanlines"
      >
        <div class="text-3xl font-bold text-gray-100 font-mono tabular-nums">{{ kpi.value }}</div>
        <div class="text-xs text-gray-400 mt-1 font-cyber tracking-widest uppercase">{{ kpi.label }}</div>
        <div v-if="kpi.sub" class="text-xs text-gray-600 mt-1 font-mono">{{ kpi.sub }}</div>
      </div>
    </div>

    <!-- Loading state -->
    <div v-else class="grid grid-cols-2 md:grid-cols-5 gap-4">
      <div
        v-for="i in 5"
        :key="i"
        class="bg-gray-900 rounded p-5 border border-cyan-900/40 animate-pulse h-24"
      />
    </div>

    <!-- ── Qualifying Jobs ───────────────────────────────────────────────── -->
    <div
      v-if="data && data.qualifying_jobs && data.qualifying_jobs.length > 0"
      class="bg-gray-900 rounded border border-cyan-900/40"
    >
      <div class="flex items-center gap-3 px-5 py-3 border-b border-cyan-900/30">
        <h2 class="text-xs font-cyber font-semibold text-gray-400 tracking-widest uppercase">Qualifying Jobs</h2>
        <span class="text-xs font-mono text-cyber-cyan tabular-nums">{{ data.qualifying }}</span>
        <RouterLink to="/pipeline?tab=qualifying" class="ml-auto text-xs font-mono text-gray-600 hover:text-cyber-cyan transition-colors">
          View all →
        </RouterLink>
      </div>
      <div class="max-h-80 overflow-y-auto divide-y divide-cyan-900/20">
        <RouterLink
          v-for="job in data.qualifying_jobs"
          :key="job.id"
          :to="`/pipeline?tab=qualifying`"
          class="flex items-center gap-3 px-5 py-2.5 hover:bg-cyan-900/10 transition-colors group"
        >
          <!-- Score badge -->
          <span
            class="w-10 text-center text-xs font-mono tabular-nums shrink-0 rounded px-1 py-0.5"
            :class="job.score >= 0.8 ? 'text-cyber-green bg-cyber-green/10' : job.score >= 0.7 ? 'text-cyber-cyan bg-cyan-900/30' : 'text-gray-400 bg-gray-800'"
          >{{ (job.score * 100).toFixed(0) }}</span>

          <!-- Title + company -->
          <div class="flex-1 min-w-0">
            <div class="text-sm text-gray-200 font-medium truncate group-hover:text-white transition-colors">{{ job.title }}</div>
            <div class="text-xs text-gray-500 font-mono truncate">{{ job.company_name }}</div>
          </div>

          <!-- Salary -->
          <div v-if="job.salary_min || job.salary_max" class="text-xs font-mono text-gray-500 shrink-0 text-right">
            <span v-if="job.salary_min && job.salary_max">
              {{ job.currency ?? '' }} {{ Math.round(job.salary_min / 1000) }}–{{ Math.round(job.salary_max / 1000) }}k
            </span>
            <span v-else-if="job.salary_min">{{ job.currency ?? '' }} {{ Math.round(job.salary_min / 1000) }}k+</span>
            <span v-else>{{ job.currency ?? '' }} {{ Math.round(job.salary_max / 1000) }}k</span>
          </div>

          <!-- Remote badge -->
          <span v-if="job.remote" class="text-[10px] font-mono text-cyber-cyan/60 shrink-0">remote</span>
        </RouterLink>
      </div>
    </div>

    <!-- ── 7a: Pipeline Trend ─────────────────────────────────────────────── -->
    <div
      v-if="data && data.funnel_over_time && data.funnel_over_time.length > 0"
      class="bg-gray-900 rounded p-5 border border-cyan-900/40"
    >
      <h2 class="text-xs font-cyber font-semibold text-gray-400 tracking-widest uppercase mb-4">Pipeline Trend</h2>
      <!-- Discovered row -->
      <div class="mb-3">
        <div class="flex items-center gap-2 mb-1">
          <span class="w-16 text-xs text-cyber-cyan font-cyber font-medium tracking-wide">Discovered</span>
        </div>
        <div class="flex items-end gap-1 h-10">
          <div
            v-for="w in data.funnel_over_time"
            :key="w.week"
            class="flex-1 flex flex-col items-center gap-0.5"
          >
            <div
              class="w-full bg-cyber-cyan/60 rounded-sm transition-all"
              :style="{ height: `${Math.max(2, (w.discovered / funnelMax) * 40)}px` }"
              :title="`${weekLabel(w.week)}: ${w.discovered}`"
            />
          </div>
        </div>
        <div class="flex gap-1 mt-0.5">
          <div
            v-for="w in data.funnel_over_time"
            :key="w.week"
            class="flex-1 text-center text-gray-700 text-[10px] font-mono"
          >{{ weekLabel(w.week) }}</div>
        </div>
      </div>
      <!-- Applied row -->
      <div>
        <div class="flex items-center gap-2 mb-1">
          <span class="w-16 text-xs text-cyber-green font-cyber font-medium tracking-wide">Applied</span>
        </div>
        <div class="flex items-end gap-1 h-10">
          <div
            v-for="w in data.funnel_over_time"
            :key="w.week"
            class="flex-1 flex flex-col items-center gap-0.5"
          >
            <div
              class="w-full bg-cyber-green/60 rounded-sm transition-all"
              :style="{ height: `${Math.max(2, (w.applied / funnelMax) * 40)}px` }"
              :title="`${weekLabel(w.week)}: ${w.applied}`"
            />
          </div>
        </div>
      </div>
    </div>

    <!-- ── Salary Distribution + By Domain ──────────────────────────────── -->
    <div
      v-if="data && (data.salary_distribution || data.by_domain?.length)"
      class="grid grid-cols-1 md:grid-cols-2 gap-4"
    >
      <!-- Salary Distribution -->
      <div
        v-if="data.salary_distribution && salaryBands.length"
        class="bg-gray-900 rounded p-5 border border-cyan-900/40"
      >
        <h2 class="text-xs font-cyber font-semibold text-gray-400 tracking-widest uppercase mb-1">
          {{ salaryTitle }}
        </h2>
        <p class="text-[10px] text-gray-600 font-mono mb-4">bar colour = avg match score — brighter = better fit</p>
        <div class="space-y-2">
          <div v-for="band in salaryBands" :key="band.band" class="flex items-center gap-2">
            <span class="w-24 text-xs text-gray-400 truncate font-mono">{{ band.band }}</span>
            <div class="flex-1 h-3 bg-gray-800 rounded-sm overflow-hidden">
              <div
                class="h-full rounded-sm transition-all"
                :style="{
                  width: `${(band.count / salaryMax) * 100}%`,
                  backgroundColor: scoreColour(band.avg_score),
                }"
              />
            </div>
            <span class="w-8 text-right text-xs text-gray-500 font-mono">{{ band.count }}</span>
            <span class="w-10 text-right text-[10px] font-mono" :style="{ color: scoreColour(band.avg_score) }">
              {{ band.avg_score != null ? band.avg_score.toFixed(2) : '—' }}
            </span>
          </div>
        </div>
        <p
          v-if="data.salary_distribution.no_salary_count > 0"
          class="mt-3 text-[10px] text-gray-600 font-mono"
        >
          {{ data.salary_distribution.no_salary_count }} jobs have no salary data
        </p>
        <p
          v-if="!data.salary_distribution.converted && data.salary_distribution.currency === null"
          class="mt-1 text-[10px] text-gray-600 font-mono"
        >
          Set salary currency in profile to convert all values
        </p>
      </div>

      <!-- By Domain -->
      <div
        v-if="data.by_domain && data.by_domain.length"
        class="bg-gray-900 rounded p-5 border border-cyan-900/40"
      >
        <h2 class="text-xs font-cyber font-semibold text-gray-400 tracking-widest uppercase mb-4">By Domain</h2>
        <div class="space-y-2">
          <div v-for="row in data.by_domain" :key="row.domain" class="flex items-center gap-2">
            <span class="w-36 text-xs text-gray-400 truncate font-mono">{{ row.domain }}</span>
            <div class="flex-1 h-3 bg-gray-800 rounded-sm overflow-hidden">
              <div
                class="h-full rounded-sm transition-all"
                :class="domainColours[row.domain] ?? 'bg-gray-600/70'"
                :style="{ width: `${(row.count / domainMax) * 100}%` }"
              />
            </div>
            <span class="w-8 text-right text-xs text-gray-500 font-mono">{{ row.count }}</span>
          </div>
        </div>
      </div>
    </div>

    <!-- ── Skills Gap ──────────────────────────────────────────────────────── -->
    <div
      v-if="data && data.skills_gap !== undefined"
      class="bg-gray-900 rounded p-5 border border-cyan-900/40"
    >
      <h2 class="text-xs font-cyber font-semibold text-gray-400 tracking-widest uppercase mb-1">Skills to Develop</h2>
      <p class="text-[10px] text-gray-600 font-mono mb-4">Skills required in job listings but not in your profile</p>
      <div v-if="missingSkills.length" class="space-y-2">
        <div v-for="s in missingSkills" :key="s.skill" class="flex items-center gap-2">
          <span class="w-36 text-xs text-gray-300 truncate font-mono capitalize">{{ s.skill }}</span>
          <div class="flex-1 h-3 bg-gray-800 rounded-sm overflow-hidden">
            <div
              class="h-full bg-cyber-magenta/60 rounded-sm transition-all"
              :style="{ width: `${(s.count / skillsMax) * 100}%` }"
            />
          </div>
          <span class="w-16 text-right text-[10px] text-gray-500 font-mono">{{ s.count }} listings</span>
          <button
            v-if="!addedSkills.has(s.skill)"
            :disabled="addingSkill === s.skill"
            @click="addSkill(s.skill)"
            class="ml-1 text-[10px] font-mono px-2 py-0.5 rounded border transition-colors"
            :class="addingSkill === s.skill
              ? 'border-gray-700 text-gray-600 cursor-not-allowed'
              : 'border-cyber-cyan/40 text-cyber-cyan/70 hover:border-cyber-cyan hover:text-cyber-cyan'"
          >{{ addingSkill === s.skill ? '…' : '+ add' }}</button>
          <span v-else class="ml-1 text-[10px] font-mono text-cyber-green/70 w-[42px] text-center">✓ added</span>
        </div>
      </div>
      <p v-else class="text-xs text-gray-600 font-mono">
        No data yet — skill tags populate after jobs are re-discovered.
      </p>
    </div>

    <!-- ── 7f.4 + 7b: Discovery Breakdown ────────────────────────────────── -->
    <div
      v-if="data && ((data.ats_distribution && data.ats_distribution.length > 0) || (data.by_source && data.by_source.length > 0))"
      class="grid grid-cols-1 md:grid-cols-2 gap-4"
    >
      <!-- ATS Distribution (7f.4) -->
      <div
        v-if="data.ats_distribution && data.ats_distribution.length > 0"
        class="bg-gray-900 rounded p-5 border border-cyan-900/40"
      >
        <h2 class="text-xs font-cyber font-semibold text-gray-400 tracking-widest uppercase mb-4">ATS Distribution</h2>
        <div class="space-y-2">
          <div v-for="row in data.ats_distribution" :key="row.ats_type" class="flex items-center gap-2">
            <span class="w-28 text-xs text-gray-400 truncate font-mono">{{ row.ats_type }}</span>
            <div class="flex-1 h-3 bg-gray-800 rounded-sm overflow-hidden">
              <div
                class="h-full bg-cyber-cyan/70 rounded-sm transition-all"
                :style="{ width: `${(row.count / atsMax) * 100}%` }"
              />
            </div>
            <span class="w-10 text-right text-xs text-gray-500 font-mono">{{ fmtPct(row.pct) }}</span>
          </div>
        </div>
      </div>

      <!-- By Source (7b) -->
      <div
        v-if="data.by_source && data.by_source.length > 0"
        class="bg-gray-900 rounded p-5 border border-cyan-900/40"
      >
        <h2 class="text-xs font-cyber font-semibold text-gray-400 tracking-widest uppercase mb-1">By Source</h2>
        <p class="text-[10px] text-gray-600 font-mono mb-4">bar colour = avg match score</p>
        <div class="space-y-2">
          <div v-for="row in data.by_source" :key="row.source" class="flex items-center gap-2">
            <span class="w-28 text-xs text-gray-400 truncate font-mono">{{ row.source }}</span>
            <div class="flex-1 h-3 bg-gray-800 rounded-sm overflow-hidden">
              <div
                class="h-full rounded-sm transition-all"
                :style="{
                  width: `${(row.count / sourceMax) * 100}%`,
                  backgroundColor: scoreColour(row.avg_score),
                }"
              />
            </div>
            <span class="w-10 text-right text-xs text-gray-500 font-mono">{{ row.count }}</span>
            <span
              v-if="row.avg_score != null"
              class="w-10 text-right text-xs font-mono"
              :style="{ color: scoreColour(row.avg_score) }"
            >{{ row.avg_score.toFixed(2) }}</span>
          </div>
        </div>
      </div>
    </div>

    <!-- ── 2.3f: By Role Type ────────────────────────────────────────────── -->
    <div
      v-if="data?.by_role_type?.length"
      class="bg-gray-900 rounded p-5 border border-cyan-900/40"
    >
      <h2 class="text-xs font-cyber font-semibold text-gray-400 tracking-widest uppercase mb-4">By Role Type</h2>
      <div class="space-y-2">
        <div
          v-for="row in data.by_role_type"
          :key="row.role_type"
          class="flex items-center gap-2"
        >
          <span class="w-32 text-xs text-gray-400 truncate capitalize font-mono">
            {{ row.role_type.replace(/_/g, ' ') }}
          </span>
          <div class="flex-1 h-3 bg-gray-800 rounded-sm overflow-hidden">
            <div
              class="h-full rounded-sm transition-all"
              :class="roleTypeColour[row.role_type] ?? 'bg-gray-600/70'"
              :style="{ width: `${(row.count / roleTypeMax) * 100}%` }"
            />
          </div>
          <span class="w-10 text-right text-xs text-gray-500 font-mono">{{ row.count }}</span>
          <span v-if="row.avg_score != null" class="w-10 text-right text-xs text-gray-600 font-mono">
            {{ row.avg_score.toFixed(2) }}
          </span>
        </div>
      </div>
    </div>

    <!-- ── 7f.6 + 7f.7 + 7f.8: Scoring Insights ──────────────────────────── -->
    <div
      v-if="data && (
        (data.score_distribution && data.score_distribution.length > 0) ||
        (data.disqualifier_hit_rates && data.disqualifier_hit_rates.length > 0) ||
        (data.score_band_stats && data.score_band_stats.length > 0)
      )"
      class="space-y-4"
    >
      <div class="grid grid-cols-1 md:grid-cols-2 gap-4">

        <!-- Score Distribution (7f.6) -->
        <div
          v-if="data.score_distribution && data.score_distribution.length > 0"
          class="bg-gray-900 rounded p-5 border border-cyan-900/40"
        >
          <h2 class="text-xs font-cyber font-semibold text-gray-400 tracking-widest uppercase mb-4">Score Distribution</h2>
          <div class="flex items-end gap-2 h-24">
            <div
              v-for="row in data.score_distribution"
              :key="row.band"
              class="flex-1 flex flex-col items-center gap-1"
            >
              <span class="text-[10px] text-gray-600 font-mono">{{ row.count }}</span>
              <div
                class="w-full rounded-sm transition-all"
                :class="bandColour[row.band] ?? 'bg-gray-500'"
                :style="{ height: `${Math.max(4, (row.count / scoreDistMax) * 64)}px` }"
                :title="`${row.band}: ${row.count} (${fmtPct(row.pct)})`"
              />
              <span class="text-[10px] text-gray-500 text-center leading-tight font-mono">{{ row.band }}</span>
            </div>
          </div>
        </div>

        <!-- Disqualifier Hit Rate (7f.7) -->
        <div
          v-if="data.disqualifier_hit_rates && data.disqualifier_hit_rates.length > 0"
          class="bg-gray-900 rounded p-5 border border-cyan-900/40"
        >
          <h2 class="text-xs font-cyber font-semibold text-gray-400 tracking-widest uppercase mb-4">Disqualifier Hit Rate</h2>
          <div class="space-y-2">
            <div v-for="row in data.disqualifier_hit_rates" :key="row.signal" class="flex items-center gap-2">
              <span class="w-36 text-xs text-gray-400 truncate font-mono">{{ row.signal }}</span>
              <div class="flex-1 h-3 bg-gray-800 rounded-sm overflow-hidden">
                <div
                  class="h-full bg-cyber-magenta/60 rounded-sm transition-all"
                  :style="{ width: `${(row.count / disqMax) * 100}%` }"
                />
              </div>
              <span class="w-10 text-right text-xs text-gray-500 font-mono">{{ fmtPct(row.pct) }}</span>
            </div>
          </div>
        </div>
      </div>

      <!-- Score Band vs. Application Rate (7f.8) -->
      <div
        v-if="data.score_band_stats && data.score_band_stats.length > 0"
        class="bg-gray-900 rounded p-5 border border-cyan-900/40"
      >
        <h2 class="text-xs font-cyber font-semibold text-gray-400 tracking-widest uppercase mb-4">Score Band vs. Application Rate</h2>
        <table class="w-full text-xs">
          <thead>
            <tr class="text-gray-500 border-b border-cyan-900/40 font-cyber tracking-wide uppercase">
              <th class="text-left py-1 font-medium">Band</th>
              <th class="text-right py-1 font-medium">Jobs</th>
              <th class="text-right py-1 font-medium">Applied</th>
              <th class="text-right py-1 font-medium">Applied %</th>
              <th class="text-right py-1 font-medium">Responses</th>
              <th class="text-right py-1 font-medium">Response %</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in data.score_band_stats"
              :key="row.band"
              class="border-b border-cyan-900/20 hover:bg-cyan-900/10"
            >
              <td class="py-1.5">
                <span
                  class="inline-block w-2 h-2 rounded-full mr-1.5"
                  :class="bandColour[row.band] ?? 'bg-gray-500'"
                />
                <span class="text-gray-300 font-mono">{{ row.band }}</span>
              </td>
              <td class="text-right text-gray-400 tabular-nums font-mono">{{ row.total_jobs }}</td>
              <td class="text-right text-gray-400 tabular-nums font-mono">{{ row.applied }}</td>
              <td class="text-right text-gray-400 tabular-nums font-mono">{{ fmtPct(row.applied_pct) }}</td>
              <td class="text-right text-gray-400 tabular-nums font-mono">{{ row.responses }}</td>
              <td class="text-right text-gray-400 tabular-nums font-mono">{{ fmtPct(row.response_pct) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>
