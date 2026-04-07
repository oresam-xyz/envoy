<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { useOverviewStore } from '../stores/overview'

const store = useOverviewStore()
const data = computed(() => store.data)

const kpis = computed(() => {
  const d = data.value
  if (!d) return []
  return [
    { label: 'Discovered', value: d.discovered, sub: null },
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
  permanent:        'bg-blue-500/80',
  contract:         'bg-amber-500/80',
  contract_to_hire: 'bg-purple-500/80',
  unknown:          'bg-gray-500/80',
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
  '<0.5': 'bg-red-500',
  '0.5–0.6': 'bg-orange-400',
  '0.6–0.7': 'bg-yellow-400',
  '0.7–0.8': 'bg-lime-400',
  '0.8+': 'bg-green-400',
}
</script>

<template>
  <div class="h-full overflow-y-auto p-6 space-y-6">
    <!-- Blocked alert -->
    <div
      v-if="data && data.blocked_count > 0"
      class="flex items-center gap-3 bg-amber-900/40 border border-amber-700 rounded-lg px-4 py-3 text-sm"
    >
      <span class="text-amber-400 font-semibold">
        {{ data.blocked_count }} application{{ data.blocked_count === 1 ? '' : 's' }} waiting for your input
      </span>
      <RouterLink
        to="/applications"
        class="ml-auto text-amber-300 hover:text-white underline transition-colors"
      >
        Review now →
      </RouterLink>
    </div>

    <!-- KPI cards -->
    <div v-if="data" class="grid grid-cols-2 md:grid-cols-4 gap-4">
      <div
        v-for="kpi in kpis"
        :key="kpi.label"
        class="bg-gray-800 rounded-xl p-5 border border-gray-700"
      >
        <div class="text-3xl font-bold text-gray-100 tabular-nums">{{ kpi.value }}</div>
        <div class="text-sm text-gray-400 mt-1">{{ kpi.label }}</div>
        <div v-if="kpi.sub" class="text-xs text-gray-500 mt-1">{{ kpi.sub }}</div>
      </div>
    </div>

    <!-- Loading state -->
    <div v-else class="grid grid-cols-4 gap-4">
      <div
        v-for="i in 4"
        :key="i"
        class="bg-gray-800 rounded-xl p-5 border border-gray-700 animate-pulse h-24"
      />
    </div>

    <!-- ── 7a: Pipeline Trend ─────────────────────────────────────────────── -->
    <div
      v-if="data && data.funnel_over_time && data.funnel_over_time.length > 0"
      class="bg-gray-800 rounded-xl p-5 border border-gray-700"
    >
      <h2 class="text-sm font-semibold text-gray-300 mb-4">Pipeline Trend</h2>
      <!-- Discovered row -->
      <div class="mb-3">
        <div class="flex items-center gap-2 mb-1">
          <span class="w-16 text-xs text-indigo-400 font-medium">Discovered</span>
        </div>
        <div class="flex items-end gap-1 h-10">
          <div
            v-for="w in data.funnel_over_time"
            :key="w.week"
            class="flex-1 flex flex-col items-center gap-0.5"
          >
            <div
              class="w-full bg-indigo-500/70 rounded-sm transition-all"
              :style="{ height: `${Math.max(2, (w.discovered / funnelMax) * 40)}px` }"
              :title="`${weekLabel(w.week)}: ${w.discovered}`"
            />
          </div>
        </div>
        <div class="flex gap-1 mt-0.5">
          <div
            v-for="w in data.funnel_over_time"
            :key="w.week"
            class="flex-1 text-center text-gray-600 text-[10px]"
          >{{ weekLabel(w.week) }}</div>
        </div>
      </div>
      <!-- Applied row -->
      <div>
        <div class="flex items-center gap-2 mb-1">
          <span class="w-16 text-xs text-green-400 font-medium">Applied</span>
        </div>
        <div class="flex items-end gap-1 h-10">
          <div
            v-for="w in data.funnel_over_time"
            :key="w.week"
            class="flex-1 flex flex-col items-center gap-0.5"
          >
            <div
              class="w-full bg-green-500/70 rounded-sm transition-all"
              :style="{ height: `${Math.max(2, (w.applied / funnelMax) * 40)}px` }"
              :title="`${weekLabel(w.week)}: ${w.applied}`"
            />
          </div>
        </div>
      </div>
    </div>

    <!-- ── 7f.4 + 7b: Discovery Breakdown ────────────────────────────────── -->
    <div
      v-if="data && ((data.ats_distribution && data.ats_distribution.length > 0) || (data.by_source && data.by_source.length > 0))"
      class="grid grid-cols-1 md:grid-cols-2 gap-4"
    >
      <!-- ATS Distribution (7f.4) -->
      <div
        v-if="data.ats_distribution && data.ats_distribution.length > 0"
        class="bg-gray-800 rounded-xl p-5 border border-gray-700"
      >
        <h2 class="text-sm font-semibold text-gray-300 mb-4">ATS Distribution</h2>
        <div class="space-y-2">
          <div v-for="row in data.ats_distribution" :key="row.ats_type" class="flex items-center gap-2">
            <span class="w-28 text-xs text-gray-400 truncate">{{ row.ats_type }}</span>
            <div class="flex-1 h-4 bg-gray-700 rounded-sm overflow-hidden">
              <div
                class="h-full bg-indigo-500/80 rounded-sm transition-all"
                :style="{ width: `${(row.count / atsMax) * 100}%` }"
              />
            </div>
            <span class="w-10 text-right text-xs text-gray-500">{{ fmtPct(row.pct) }}</span>
          </div>
        </div>
      </div>

      <!-- By Source (7b) -->
      <div
        v-if="data.by_source && data.by_source.length > 0"
        class="bg-gray-800 rounded-xl p-5 border border-gray-700"
      >
        <h2 class="text-sm font-semibold text-gray-300 mb-4">By Source</h2>
        <div class="space-y-2">
          <div v-for="row in data.by_source" :key="row.source" class="flex items-center gap-2">
            <span class="w-28 text-xs text-gray-400 truncate">{{ row.source }}</span>
            <div class="flex-1 h-4 bg-gray-700 rounded-sm overflow-hidden">
              <div
                class="h-full bg-cyan-500/80 rounded-sm transition-all"
                :style="{ width: `${(row.count / sourceMax) * 100}%` }"
              />
            </div>
            <span class="w-10 text-right text-xs text-gray-500">{{ row.count }}</span>
            <span v-if="row.avg_score != null" class="w-10 text-right text-xs text-gray-600">
              {{ row.avg_score.toFixed(2) }}
            </span>
          </div>
        </div>
      </div>
    </div>

    <!-- ── 2.3f: By Role Type ────────────────────────────────────────────── -->
    <div
      v-if="data?.by_role_type?.length"
      class="bg-gray-800 rounded-xl p-5 border border-gray-700"
    >
      <h2 class="text-sm font-semibold text-gray-300 mb-4">By Role Type</h2>
      <div class="space-y-2">
        <div
          v-for="row in data.by_role_type"
          :key="row.role_type"
          class="flex items-center gap-2"
        >
          <span class="w-32 text-xs text-gray-400 truncate capitalize">
            {{ row.role_type.replace(/_/g, ' ') }}
          </span>
          <div class="flex-1 h-4 bg-gray-700 rounded-sm overflow-hidden">
            <div
              class="h-full rounded-sm transition-all"
              :class="roleTypeColour[row.role_type] ?? 'bg-gray-500/80'"
              :style="{ width: `${(row.count / roleTypeMax) * 100}%` }"
            />
          </div>
          <span class="w-10 text-right text-xs text-gray-500">{{ row.count }}</span>
          <span v-if="row.avg_score != null" class="w-10 text-right text-xs text-gray-600">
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
          class="bg-gray-800 rounded-xl p-5 border border-gray-700"
        >
          <h2 class="text-sm font-semibold text-gray-300 mb-4">Score Distribution</h2>
          <div class="flex items-end gap-2 h-24">
            <div
              v-for="row in data.score_distribution"
              :key="row.band"
              class="flex-1 flex flex-col items-center gap-1"
            >
              <span class="text-[10px] text-gray-500">{{ row.count }}</span>
              <div
                class="w-full rounded-sm transition-all"
                :class="bandColour[row.band] ?? 'bg-gray-500'"
                :style="{ height: `${Math.max(4, (row.count / scoreDistMax) * 64)}px` }"
                :title="`${row.band}: ${row.count} (${fmtPct(row.pct)})`"
              />
              <span class="text-[10px] text-gray-500 text-center leading-tight">{{ row.band }}</span>
            </div>
          </div>
        </div>

        <!-- Disqualifier Hit Rate (7f.7) -->
        <div
          v-if="data.disqualifier_hit_rates && data.disqualifier_hit_rates.length > 0"
          class="bg-gray-800 rounded-xl p-5 border border-gray-700"
        >
          <h2 class="text-sm font-semibold text-gray-300 mb-4">Disqualifier Hit Rate</h2>
          <div class="space-y-2">
            <div v-for="row in data.disqualifier_hit_rates" :key="row.signal" class="flex items-center gap-2">
              <span class="w-36 text-xs text-gray-400 truncate">{{ row.signal }}</span>
              <div class="flex-1 h-4 bg-gray-700 rounded-sm overflow-hidden">
                <div
                  class="h-full bg-red-500/70 rounded-sm transition-all"
                  :style="{ width: `${(row.count / disqMax) * 100}%` }"
                />
              </div>
              <span class="w-10 text-right text-xs text-gray-500">{{ fmtPct(row.pct) }}</span>
            </div>
          </div>
        </div>
      </div>

      <!-- Score Band vs. Application Rate (7f.8) -->
      <div
        v-if="data.score_band_stats && data.score_band_stats.length > 0"
        class="bg-gray-800 rounded-xl p-5 border border-gray-700"
      >
        <h2 class="text-sm font-semibold text-gray-300 mb-4">Score Band vs. Application Rate</h2>
        <table class="w-full text-xs">
          <thead>
            <tr class="text-gray-500 border-b border-gray-700">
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
              class="border-b border-gray-700/50 hover:bg-gray-700/30"
            >
              <td class="py-1.5">
                <span
                  class="inline-block w-2 h-2 rounded-full mr-1.5"
                  :class="bandColour[row.band] ?? 'bg-gray-500'"
                />
                <span class="text-gray-300">{{ row.band }}</span>
              </td>
              <td class="text-right text-gray-400 tabular-nums">{{ row.total_jobs }}</td>
              <td class="text-right text-gray-400 tabular-nums">{{ row.applied }}</td>
              <td class="text-right text-gray-400 tabular-nums">{{ fmtPct(row.applied_pct) }}</td>
              <td class="text-right text-gray-400 tabular-nums">{{ row.responses }}</td>
              <td class="text-right text-gray-400 tabular-nums">{{ fmtPct(row.response_pct) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>
