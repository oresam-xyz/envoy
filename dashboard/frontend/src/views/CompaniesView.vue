<script setup lang="ts">
import { ref, watch, onMounted } from 'vue'
import { RouterLink } from 'vue-router'
import type { Company } from '../types'
import SidePanel from '../components/SidePanel.vue'

const search = ref('')
const sourceType = ref('')
const hasSignals = ref('')
const enrichedFilter = ref('')
const page = ref(1)

// Sort state (server-side)
type SortDir = 'asc' | 'desc'
const sortBy = ref('company_match_score')
const sortDir = ref<SortDir>('desc')

function toggleSort(col: string) {
  if (sortBy.value !== col) {
    sortBy.value = col
    sortDir.value = col === 'name' ? 'asc' : 'desc'
  } else if (sortDir.value === 'desc') {
    sortDir.value = 'asc'
  } else {
    sortBy.value = 'company_match_score'
    sortDir.value = 'desc'
  }
}

function sortArrow(col: string): string {
  if (sortBy.value !== col) return ''
  return sortDir.value === 'asc' ? ' ▲' : ' ▼'
}

function thSortClass(col: string): string {
  return sortBy.value === col
    ? 'text-cyber-cyan cursor-pointer select-none'
    : 'text-gray-500 cursor-pointer select-none hover:text-gray-300'
}

// Column visibility
const ALL_COMPANY_COLS = ['name', 'signals', 'headcount', 'funding', 'jobs', 'score', 'last_enriched'] as const
type CompanyCol = typeof ALL_COMPANY_COLS[number]
const DEFAULT_COMPANY_COLS = new Set<CompanyCol>(ALL_COMPANY_COLS)
const visibleCols = ref<Set<CompanyCol>>(new Set(DEFAULT_COMPANY_COLS))
const colsPopoverOpen = ref(false)

const COL_LABELS: Record<CompanyCol, string> = {
  name: 'Company', signals: 'Signals', headcount: 'Headcount',
  funding: 'Funding', jobs: 'Jobs', score: 'Score', last_enriched: 'Last Enriched',
}

function toggleCol(col: CompanyCol) {
  const s = new Set(visibleCols.value)
  if (s.has(col)) { if (s.size > 1) s.delete(col) } else { s.add(col) }
  visibleCols.value = s
  localStorage.setItem('companies_cols', JSON.stringify([...s]))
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
  localStorage.setItem('companies_col_widths', JSON.stringify(colWidths.value))
}
function resetColWidth(col: string) {
  const w = { ...colWidths.value }
  delete w[col]
  colWidths.value = w
  localStorage.setItem('companies_col_widths', JSON.stringify(w))
}
function thStyle(col: string): Record<string, string> {
  return colWidths.value[col] ? { width: colWidths.value[col] + 'px', minWidth: colWidths.value[col] + 'px' } : {}
}

const companies = ref<(Company & { company_type?: string })[]>([])
const total = ref(0)
const loading = ref(false)

const selectedCompany = ref<Company | null>(null)
const panelOpen = ref(false)
const panelLoading = ref(false)

const PER_PAGE = 50

function signalDotClass(valence: string): string {
  if (valence === 'positive') return 'text-cyber-green'
  if (valence === 'negative') return 'text-cyber-magenta'
  return 'text-gray-500'
}

function fmtDate(iso: string | null): string {
  if (!iso) return '—'
  return new Date(iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
}

function scorePillClass(score: number): string {
  if (score >= 0.75) return 'bg-cyber-green/10 text-cyber-green border border-cyber-green/30'
  if (score >= 0.5) return 'bg-cyber-amber/10 text-cyber-amber border border-cyber-amber/30'
  return 'bg-cyber-magenta/10 text-cyber-magenta border border-cyber-magenta/30'
}

async function loadCompanies() {
  loading.value = true
  const params = new URLSearchParams({ page: String(page.value), per_page: String(PER_PAGE) })
  if (search.value)        params.set('search', search.value)
  if (sourceType.value)    params.set('source_type', sourceType.value)
  if (hasSignals.value)    params.set('has_signals', hasSignals.value)
  if (enrichedFilter.value) params.set('enriched', enrichedFilter.value)
  params.set('sort_by', sortBy.value)
  params.set('sort_dir', sortDir.value)
  try {
    const res = await fetch(`/api/companies?${params}`)
    const data = await res.json()
    companies.value = data.items
    total.value = data.total
  } finally {
    loading.value = false
  }
}

async function openCompany(id: number) {
  panelOpen.value = true
  panelLoading.value = true
  selectedCompany.value = null
  try {
    const res = await fetch(`/api/companies/${id}`)
    selectedCompany.value = await res.json()
  } finally {
    panelLoading.value = false
  }
}

let searchTimer: ReturnType<typeof setTimeout>
watch(search, () => {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => { page.value = 1; loadCompanies() }, 350)
})
watch(sourceType, () => { page.value = 1; loadCompanies() })
watch(hasSignals, () => { page.value = 1; loadCompanies() })
watch(enrichedFilter, () => { page.value = 1; loadCompanies() })
watch([sortBy, sortDir], () => { page.value = 1; loadCompanies() })
watch(page, loadCompanies)
onMounted(() => {
  try {
    const savedCols = localStorage.getItem('companies_cols')
    if (savedCols) visibleCols.value = new Set(JSON.parse(savedCols) as CompanyCol[])
    const savedWidths = localStorage.getItem('companies_col_widths')
    if (savedWidths) colWidths.value = JSON.parse(savedWidths)
  } catch { /* ignore */ }
  loadCompanies()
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
          placeholder="Name / domain…"
          class="w-full bg-gray-950 border border-cyan-900/40 rounded px-3 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-cyber-cyan font-mono placeholder:text-gray-700"
        />
      </div>

      <!-- Source type filter -->
      <div class="space-y-1.5">
        <label class="text-xs text-gray-500 font-cyber tracking-wide">Source</label>
        <div class="flex flex-col gap-1">
          <button
            v-for="opt in [
              { value: '', label: 'All' },
              { value: 'board', label: 'Board' },
              { value: 'outreach', label: 'Outreach' },
              { value: 'seeded', label: 'Seeded' },
            ]"
            :key="opt.value"
            class="w-full text-left px-2 py-1 rounded text-xs font-cyber tracking-wide transition-colors"
            :class="sourceType === opt.value
              ? 'bg-cyber-cyan/10 text-cyber-cyan border border-cyber-cyan/40'
              : 'text-gray-500 border border-transparent hover:text-gray-300 hover:border-gray-700'"
            @click="sourceType = opt.value"
          >{{ opt.label }}</button>
        </div>
      </div>

      <!-- Signals filter -->
      <div class="space-y-1.5">
        <label class="text-xs text-gray-500 font-cyber tracking-wide">Signals</label>
        <div class="flex flex-col gap-1">
          <button
            v-for="opt in [
              { value: '', label: 'All' },
              { value: 'any', label: 'Has signals' },
              { value: 'github', label: 'GitHub' },
              { value: 'gitlab', label: 'GitLab' },
              { value: 'web_search', label: 'Web search' },
              { value: 'none', label: 'No signals' },
            ]"
            :key="opt.value"
            class="w-full text-left px-2 py-1 rounded text-xs font-cyber tracking-wide transition-colors"
            :class="hasSignals === opt.value
              ? 'bg-cyber-cyan/10 text-cyber-cyan border border-cyber-cyan/40'
              : 'text-gray-500 border border-transparent hover:text-gray-300 hover:border-gray-700'"
            @click="hasSignals = opt.value"
          >{{ opt.label }}</button>
        </div>
      </div>

      <!-- Enrichment filter -->
      <div class="space-y-1.5">
        <label class="text-xs text-gray-500 font-cyber tracking-wide">Enriched</label>
        <div class="flex flex-col gap-1">
          <button
            v-for="opt in [
              { value: '', label: 'All' },
              { value: 'yes', label: 'Enriched' },
              { value: 'no', label: 'Not enriched' },
            ]"
            :key="opt.value"
            class="w-full text-left px-2 py-1 rounded text-xs font-cyber tracking-wide transition-colors"
            :class="enrichedFilter === opt.value
              ? 'bg-cyber-cyan/10 text-cyber-cyan border border-cyber-cyan/40'
              : 'text-gray-500 border border-transparent hover:text-gray-300 hover:border-gray-700'"
            @click="enrichedFilter = opt.value"
          >{{ opt.label }}</button>
        </div>
      </div>

    </aside>

    <!-- Table -->
    <div class="flex-1 overflow-y-auto" @click.self="colsPopoverOpen = false">
      <table class="w-full text-sm border-collapse table-fixed">
        <thead class="sticky top-0 bg-gray-900 border-b border-cyan-900/40 z-10">
          <tr>
            <th v-if="visibleCols.has('name')" :style="thStyle('name')" class="relative text-left px-4 py-3 text-xs font-cyber font-medium tracking-widest uppercase" :class="thSortClass('name')" @click="toggleSort('name')">
              Company{{ sortArrow('name') }}
              <span class="absolute right-0 top-0 bottom-0 w-1 cursor-col-resize hover:bg-cyber-cyan/40" @mousedown.stop="startResize($event,'name')" @dblclick.stop="resetColWidth('name')"></span>
            </th>
            <th v-if="visibleCols.has('signals')" :style="thStyle('signals')" class="relative text-left px-4 py-3 text-xs text-gray-500 font-cyber font-medium tracking-widest uppercase">
              Signals
              <span class="absolute right-0 top-0 bottom-0 w-1 cursor-col-resize hover:bg-cyber-cyan/40" @mousedown.stop="startResize($event,'signals')" @dblclick.stop="resetColWidth('signals')"></span>
            </th>
            <th v-if="visibleCols.has('headcount')" :style="thStyle('headcount')" class="relative text-left px-4 py-3 text-xs text-gray-500 font-cyber font-medium tracking-widest uppercase">
              Headcount
              <span class="absolute right-0 top-0 bottom-0 w-1 cursor-col-resize hover:bg-cyber-cyan/40" @mousedown.stop="startResize($event,'headcount')" @dblclick.stop="resetColWidth('headcount')"></span>
            </th>
            <th v-if="visibleCols.has('funding')" :style="thStyle('funding')" class="relative text-left px-4 py-3 text-xs text-gray-500 font-cyber font-medium tracking-widest uppercase">
              Funding
              <span class="absolute right-0 top-0 bottom-0 w-1 cursor-col-resize hover:bg-cyber-cyan/40" @mousedown.stop="startResize($event,'funding')" @dblclick.stop="resetColWidth('funding')"></span>
            </th>
            <th v-if="visibleCols.has('jobs')" :style="thStyle('jobs')" class="relative text-left px-4 py-3 text-xs text-gray-500 font-cyber font-medium tracking-widest uppercase">
              Jobs
              <span class="absolute right-0 top-0 bottom-0 w-1 cursor-col-resize hover:bg-cyber-cyan/40" @mousedown.stop="startResize($event,'jobs')" @dblclick.stop="resetColWidth('jobs')"></span>
            </th>
            <th v-if="visibleCols.has('score')" :style="thStyle('score')" class="relative text-left px-4 py-3 text-xs font-cyber font-medium tracking-widest uppercase" :class="thSortClass('company_match_score')" @click="toggleSort('company_match_score')">
              Score{{ sortArrow('company_match_score') }}
              <span class="absolute right-0 top-0 bottom-0 w-1 cursor-col-resize hover:bg-cyber-cyan/40" @mousedown.stop="startResize($event,'score')" @dblclick.stop="resetColWidth('score')"></span>
            </th>
            <th v-if="visibleCols.has('last_enriched')" :style="thStyle('last_enriched')" class="relative text-left px-4 py-3 text-xs font-cyber font-medium tracking-widest uppercase" :class="thSortClass('last_refreshed')" @click="toggleSort('last_refreshed')">
              Last Enriched{{ sortArrow('last_refreshed') }}
              <span class="absolute right-0 top-0 bottom-0 w-1 cursor-col-resize hover:bg-cyber-cyan/40" @mousedown.stop="startResize($event,'last_enriched')" @dblclick.stop="resetColWidth('last_enriched')"></span>
            </th>
            <!-- Columns toggle -->
            <th class="relative text-right px-2 py-3 w-24">
              <button
                class="text-xs font-cyber tracking-wide px-2 py-1 rounded border transition-colors"
                :class="colsPopoverOpen ? 'border-cyber-cyan/60 text-cyber-cyan bg-cyber-cyan/5' : 'border-gray-700 text-gray-600 hover:border-gray-500 hover:text-gray-400'"
                @click.stop="colsPopoverOpen = !colsPopoverOpen"
              >Columns</button>
              <div
                v-if="colsPopoverOpen"
                class="absolute right-0 top-full mt-1 z-30 bg-gray-900 border border-cyan-900/40 rounded shadow-lg w-36"
              >
                <label
                  v-for="col in ALL_COMPANY_COLS" :key="col"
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
            v-for="c in companies"
            :key="c.id"
            class="border-b border-cyan-900/20 hover:bg-cyan-900/10 cursor-pointer transition-colors"
            @click="openCompany(c.id)"
          >
            <td v-if="visibleCols.has('name')" class="px-4 py-3">
              <div class="flex items-center gap-2">
                <div class="text-gray-100 font-cyber font-medium truncate max-w-[160px] tracking-wide">{{ c.name }}</div>
                <span v-if="c.company_type === 'outreach'" class="shrink-0 text-[10px] px-1.5 py-0.5 rounded font-cyber tracking-wide border border-cyber-magenta/40 text-cyber-magenta">outreach</span>
                <span v-else-if="c.company_type === 'seeded'" class="shrink-0 text-[10px] px-1.5 py-0.5 rounded font-cyber tracking-wide border border-cyber-amber/40 text-cyber-amber">seeded</span>
              </div>
              <div v-if="c.domain" class="text-gray-600 text-xs font-mono">{{ c.domain }}</div>
            </td>
            <!-- Signals summary -->
            <td v-if="visibleCols.has('signals')" class="px-4 py-3">
              <div v-if="c.risk_signals && c.risk_signals.length" class="space-y-1">
                <div class="flex gap-0.5 flex-wrap">
                  <span
                    v-for="s in c.risk_signals.slice(0, 3)"
                    :key="s.label"
                    :title="`${s.valence} [${s.severity}]: ${s.label}`"
                    :class="signalDotClass(s.valence)"
                    class="text-xs"
                  >●</span>
                  <span v-if="c.risk_signals.length > 3" class="text-gray-700 text-xs">+{{ c.risk_signals.length - 3 }}</span>
                </div>
                <div class="flex gap-1 flex-wrap">
                  <span v-if="c.risk_signals.some((s: any) => s.source === 'github')" class="text-[9px] px-1 py-0.5 rounded border border-cyber-green/30 text-cyber-green font-cyber tracking-wide">gh</span>
                  <span v-if="c.risk_signals.some((s: any) => s.source === 'gitlab')" class="text-[9px] px-1 py-0.5 rounded border border-orange-700/40 text-orange-500 font-cyber tracking-wide">gl</span>
                  <span v-if="c.risk_signals.some((s: any) => s.source === 'web_search')" class="text-[9px] px-1 py-0.5 rounded border border-cyan-700/40 text-cyan-600 font-cyber tracking-wide">web</span>
                </div>
              </div>
              <span v-else-if="c.risk_signals !== null" class="text-gray-700 text-xs font-mono">none</span>
              <span v-else class="text-gray-800 text-xs font-mono">—</span>
            </td>
            <!-- Headcount -->
            <td v-if="visibleCols.has('headcount')" class="px-4 py-3 text-xs font-cyber tracking-wide" :class="{
              'text-cyber-green': c.headcount_trend === 'growing',
              'text-cyber-magenta': c.headcount_trend === 'shrinking',
              'text-gray-600': !c.headcount_trend || c.headcount_trend === 'unknown',
            }">
              {{ c.headcount_trend && c.headcount_trend !== 'unknown' ? c.headcount_trend : '—' }}
            </td>
            <!-- Funding -->
            <td v-if="visibleCols.has('funding')" class="px-4 py-3 text-gray-400 text-xs font-mono">
              {{ c.funding_stage ?? '—' }}
            </td>
            <td v-if="visibleCols.has('jobs')" class="px-4 py-3 text-gray-400 tabular-nums font-mono">{{ c.job_count ?? 0 }}</td>
            <td v-if="visibleCols.has('score')" class="px-4 py-3">
              <span
                v-if="c.company_match_score != null"
                class="inline-block rounded px-2 py-0.5 text-xs font-mono font-semibold"
                :class="scorePillClass(c.company_match_score)"
              >
                {{ c.company_match_score.toFixed(2) }}
              </span>
              <span v-else class="text-gray-700 font-mono">—</span>
            </td>
            <td v-if="visibleCols.has('last_enriched')" class="px-4 py-3 text-gray-600 text-xs font-mono">{{ fmtDate(c.last_refreshed) }}</td>
            <td></td>
          </tr>

          <tr v-if="!loading && companies.length === 0">
            <td colspan="8" class="px-4 py-12 text-center text-gray-600 font-mono">No companies found</td>
          </tr>
        </tbody>
      </table>

      <div v-if="total > PER_PAGE" class="flex items-center justify-between px-4 py-3 border-t border-cyan-900/30">
        <span class="text-xs text-gray-600 font-mono">{{ total }} total</span>
        <div class="flex gap-2">
          <button :disabled="page === 1" class="px-3 py-1 text-xs rounded bg-gray-900 border border-cyan-900/40 text-gray-400 disabled:opacity-40 hover:border-cyber-cyan hover:text-cyber-cyan font-cyber tracking-wide transition-colors" @click="page--">← Prev</button>
          <span class="text-xs text-gray-400 px-2 py-1 font-mono">{{ page }}</span>
          <button :disabled="page * PER_PAGE >= total" class="px-3 py-1 text-xs rounded bg-gray-900 border border-cyan-900/40 text-gray-400 disabled:opacity-40 hover:border-cyber-cyan hover:text-cyber-cyan font-cyber tracking-wide transition-colors" @click="page++">Next →</button>
        </div>
      </div>
    </div>

    <!-- Company detail side panel -->
    <SidePanel :open="panelOpen" :title="selectedCompany?.name ?? ''" @close="panelOpen = false">
      <div v-if="panelLoading" class="space-y-3 animate-pulse">
        <div class="h-4 bg-gray-800 rounded w-3/4" />
        <div class="h-4 bg-gray-800 rounded w-1/2" />
      </div>

      <div v-else-if="selectedCompany" class="space-y-5 text-sm">
        <!-- Identity -->
        <div>
          <h3 class="text-lg font-cyber font-semibold text-gray-100 tracking-wide">{{ selectedCompany.name }}</h3>
          <div v-if="selectedCompany.domain" class="text-gray-500 text-xs mt-1 font-mono">{{ selectedCompany.domain }}</div>
          <div v-if="selectedCompany.industry" class="text-gray-500 text-xs mt-1 font-cyber tracking-wide">{{ selectedCompany.industry }} · {{ selectedCompany.size_band ?? '?' }} employees</div>
          <div v-if="selectedCompany.headquarters" class="text-gray-500 text-xs font-cyber">{{ selectedCompany.headquarters }}</div>
        </div>

        <!-- News signals -->
        <div>
          <h4 class="text-xs uppercase tracking-widest text-gray-500 font-cyber font-semibold mb-2">News Signals</h4>
          <div v-if="selectedCompany.risk_signals && selectedCompany.risk_signals.length" class="space-y-2">
            <div
              v-for="s in selectedCompany.risk_signals"
              :key="s.label"
              class="flex items-start gap-2 text-xs"
            >
              <span class="mt-0.5 shrink-0 text-sm" :class="signalDotClass(s.valence)">●</span>
              <div class="flex-1 min-w-0">
                <div class="text-gray-200 font-mono leading-snug">{{ s.label }}</div>
                <div class="text-gray-600 font-mono mt-0.5">
                  <span>{{ s.severity }}</span>
                  <span v-if="s.date" class="ml-2">{{ s.date }}</span>
                  <span class="ml-2">conf {{ (s.confidence * 100).toFixed(0) }}%</span>
                </div>
              </div>
            </div>
          </div>
          <div v-else-if="selectedCompany.risk_signals !== null" class="text-xs text-gray-600 font-mono">
            Searched — no material signals found
          </div>
          <div v-else class="text-xs text-gray-700 font-mono">
            Not yet enriched
          </div>
        </div>

        <!-- Funding -->
        <div v-if="selectedCompany.funding_stage">
          <h4 class="text-xs uppercase tracking-widest text-gray-500 font-cyber font-semibold mb-1">Funding</h4>
          <div class="text-xs text-gray-300 font-cyber tracking-wide">{{ selectedCompany.funding_stage }}</div>
          <div v-if="selectedCompany.total_raised" class="text-xs text-gray-400 font-mono mt-0.5">Total raised: ${{ (selectedCompany.total_raised / 1_000_000).toFixed(0) }}M</div>
          <div v-if="selectedCompany.last_funding_date" class="text-xs text-gray-600 font-mono mt-0.5">Last raised: {{ fmtDate(selectedCompany.last_funding_date) }}</div>
        </div>

        <!-- Jobs -->
        <div v-if="selectedCompany.jobs?.length">
          <h4 class="text-xs uppercase tracking-widest text-gray-500 font-cyber font-semibold mb-2">Jobs</h4>
          <div class="space-y-1">
            <RouterLink
              v-for="j in selectedCompany.jobs"
              :key="j.id"
              :to="{ path: '/pipeline', query: { job: j.id } }"
              class="flex items-center justify-between rounded px-2 py-1.5 bg-gray-800 hover:bg-cyan-900/20 border border-transparent hover:border-cyan-900/40 transition-colors"
              @click="panelOpen = false"
            >
              <span class="text-sm text-gray-200 truncate font-cyber tracking-wide">{{ j.title }}</span>
              <span class="text-xs text-gray-500 ml-2 shrink-0 font-mono">{{ j.score?.toFixed(2) ?? '—' }}</span>
            </RouterLink>
          </div>
        </div>
      </div>
    </SidePanel>
  </div>
</template>
