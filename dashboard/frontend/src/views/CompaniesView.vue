<script setup lang="ts">
import { ref, watch, onMounted } from 'vue'
import { RouterLink } from 'vue-router'
import type { Company } from '../types'
import SidePanel from '../components/SidePanel.vue'

const search = ref('')
const minRating = ref<number | null>(null)
const layoffRisk = ref('')
const page = ref(1)

const companies = ref<Company[]>([])
const total = ref(0)
const loading = ref(false)

const selectedCompany = ref<Company | null>(null)
const panelOpen = ref(false)
const panelLoading = ref(false)

const PER_PAGE = 50

function riskBadge(risk: 'none' | 'recent' | 'old'): string {
  const map: Record<string, string> = {
    none: 'text-green-400',
    old: 'text-amber-400',
    recent: 'text-red-400',
  }
  return map[risk] ?? 'text-gray-400'
}

function riskLabel(risk: 'none' | 'recent' | 'old'): string {
  const map: Record<string, string> = { none: 'None', old: 'Old >2yr', recent: 'Recent <12mo' }
  return map[risk] ?? risk
}

function fmtDate(iso: string | null): string {
  if (!iso) return '—'
  return new Date(iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
}

async function loadCompanies() {
  loading.value = true
  const params = new URLSearchParams({ page: String(page.value), per_page: String(PER_PAGE) })
  if (search.value) params.set('search', search.value)
  if (minRating.value !== null) params.set('min_rating', String(minRating.value))
  if (layoffRisk.value) params.set('layoff_risk', layoffRisk.value)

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
watch([minRating, layoffRisk], () => { page.value = 1; loadCompanies() })
watch(page, loadCompanies)
onMounted(loadCompanies)
</script>

<template>
  <div class="h-full flex overflow-hidden">
    <!-- Filter sidebar -->
    <aside class="w-56 shrink-0 bg-gray-900 border-r border-gray-800 p-4 space-y-4 overflow-y-auto">
      <h2 class="text-xs uppercase tracking-widest text-gray-500 font-semibold">Filters</h2>

      <div class="space-y-1">
        <label class="text-xs text-gray-400">Search</label>
        <input
          v-model="search"
          type="text"
          placeholder="Name / domain…"
          class="w-full bg-gray-800 border border-gray-700 rounded px-3 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-indigo-500"
        />
      </div>

      <div class="space-y-1">
        <label class="text-xs text-gray-400">Min Glassdoor rating</label>
        <input
          v-model.number="minRating"
          type="number"
          min="1"
          max="5"
          step="0.1"
          placeholder="e.g. 3.5"
          class="w-full bg-gray-800 border border-gray-700 rounded px-3 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-indigo-500"
        />
      </div>

      <div class="space-y-1">
        <label class="text-xs text-gray-400">Layoff risk</label>
        <select
          v-model="layoffRisk"
          class="w-full bg-gray-800 border border-gray-700 rounded px-3 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-indigo-500"
        >
          <option value="">All</option>
          <option value="none">None</option>
          <option value="old">Old (&gt;1yr)</option>
          <option value="recent">Recent (&lt;1yr)</option>
        </select>
      </div>
    </aside>

    <!-- Table -->
    <div class="flex-1 overflow-y-auto">
      <table class="w-full text-sm border-collapse">
        <thead class="sticky top-0 bg-gray-900 border-b border-gray-700 z-10">
          <tr>
            <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">Company</th>
            <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">Rating</th>
            <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">Layoff Risk</th>
            <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">Salary p50</th>
            <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">Jobs</th>
            <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">Score</th>
            <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">Last Enriched</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="c in companies"
            :key="c.id"
            class="border-b border-gray-800 hover:bg-gray-800/60 cursor-pointer transition-colors"
            @click="openCompany(c.id)"
          >
            <td class="px-4 py-3">
              <div class="text-gray-100 font-medium truncate max-w-[180px]">{{ c.name }}</div>
              <div v-if="c.domain" class="text-gray-500 text-xs">{{ c.domain }}</div>
            </td>
            <td class="px-4 py-3 text-gray-300">
              <span v-if="c.glassdoor_rating">
                {{ c.glassdoor_rating.toFixed(1) }} ★
                <span class="text-gray-500 text-xs">({{ c.glassdoor_review_count ?? '?' }})</span>
              </span>
              <span v-else class="text-gray-600">—</span>
            </td>
            <td class="px-4 py-3 text-xs font-medium" :class="riskBadge(c.layoff_risk)">
              {{ riskLabel(c.layoff_risk) }}
            </td>
            <td class="px-4 py-3 text-gray-300 text-xs tabular-nums">
              {{ c.eng_salary_p50 ? `$${(c.eng_salary_p50 / 1000).toFixed(0)}k` : '—' }}
            </td>
            <td class="px-4 py-3 text-gray-400 tabular-nums">{{ c.job_count ?? 0 }}</td>
            <td class="px-4 py-3">
              <span
                v-if="c.company_match_score != null"
                class="inline-block rounded-full px-2 py-0.5 text-xs font-semibold"
                :class="c.company_match_score >= 0.75
                  ? 'bg-green-700 text-green-100'
                  : c.company_match_score >= 0.5
                    ? 'bg-amber-600 text-amber-100'
                    : 'bg-red-700 text-red-100'"
              >
                {{ c.company_match_score.toFixed(2) }}
              </span>
              <span v-else class="text-gray-600">—</span>
            </td>
            <td class="px-4 py-3 text-gray-500 text-xs">{{ fmtDate(c.last_refreshed) }}</td>
          </tr>

          <tr v-if="!loading && companies.length === 0">
            <td colspan="7" class="px-4 py-12 text-center text-gray-500">No companies found</td>
          </tr>
        </tbody>
      </table>

      <div v-if="total > PER_PAGE" class="flex items-center justify-between px-4 py-3 border-t border-gray-800">
        <span class="text-xs text-gray-500">{{ total }} total</span>
        <div class="flex gap-2">
          <button :disabled="page === 1" class="px-3 py-1 text-xs rounded bg-gray-800 text-gray-300 disabled:opacity-40 hover:bg-gray-700" @click="page--">← Prev</button>
          <span class="text-xs text-gray-400 px-2 py-1">{{ page }}</span>
          <button :disabled="page * PER_PAGE >= total" class="px-3 py-1 text-xs rounded bg-gray-800 text-gray-300 disabled:opacity-40 hover:bg-gray-700" @click="page++">Next →</button>
        </div>
      </div>
    </div>

    <!-- Company detail side panel -->
    <SidePanel :open="panelOpen" :title="selectedCompany?.name ?? ''" @close="panelOpen = false">
      <div v-if="panelLoading" class="space-y-3 animate-pulse">
        <div class="h-4 bg-gray-700 rounded w-3/4" />
        <div class="h-4 bg-gray-700 rounded w-1/2" />
      </div>

      <div v-else-if="selectedCompany" class="space-y-5 text-sm">
        <!-- Identity -->
        <div>
          <h3 class="text-lg font-semibold text-gray-100">{{ selectedCompany.name }}</h3>
          <div v-if="selectedCompany.domain" class="text-gray-400 text-xs mt-1">{{ selectedCompany.domain }}</div>
          <div v-if="selectedCompany.industry" class="text-gray-500 text-xs mt-1">{{ selectedCompany.industry }} · {{ selectedCompany.size_band ?? '?' }} employees</div>
          <div v-if="selectedCompany.headquarters" class="text-gray-500 text-xs">{{ selectedCompany.headquarters }}</div>
        </div>

        <!-- Glassdoor -->
        <div v-if="selectedCompany.glassdoor_rating">
          <h4 class="text-xs uppercase tracking-widest text-gray-500 font-semibold mb-1">Glassdoor</h4>
          <div class="text-gray-200">{{ selectedCompany.glassdoor_rating.toFixed(1) }} ★ — {{ selectedCompany.glassdoor_review_count ?? '?' }} reviews</div>
          <div v-if="selectedCompany.glassdoor_ceo_approval" class="text-xs text-gray-400 mt-0.5">CEO approval: {{ (selectedCompany.glassdoor_ceo_approval * 100).toFixed(0) }}%</div>
        </div>

        <!-- Layoff -->
        <div>
          <h4 class="text-xs uppercase tracking-widest text-gray-500 font-semibold mb-1">Layoffs</h4>
          <div :class="riskBadge(selectedCompany.layoff_risk)" class="font-medium">{{ riskLabel(selectedCompany.layoff_risk) }}</div>
          <div v-if="selectedCompany.layoff_date" class="text-xs text-gray-400 mt-0.5">
            {{ fmtDate(selectedCompany.layoff_date) }}
            <span v-if="selectedCompany.layoff_size"> · {{ selectedCompany.layoff_size }} employees</span>
          </div>
        </div>

        <!-- Headcount -->
        <div>
          <h4 class="text-xs uppercase tracking-widest text-gray-500 font-semibold mb-1">Headcount trend</h4>
          <span
            class="text-xs rounded px-2 py-0.5 font-medium"
            :class="{
              'bg-green-800 text-green-200': selectedCompany.headcount_trend === 'growing',
              'bg-gray-700 text-gray-300': selectedCompany.headcount_trend === 'stable',
              'bg-red-800 text-red-200': selectedCompany.headcount_trend === 'shrinking',
              'bg-gray-800 text-gray-500': selectedCompany.headcount_trend === 'unknown',
            }"
          >
            {{ selectedCompany.headcount_trend }}
          </span>
        </div>

        <!-- Salary -->
        <div v-if="selectedCompany.eng_salary_p50">
          <h4 class="text-xs uppercase tracking-widest text-gray-500 font-semibold mb-1">Eng Salary (Levels.fyi)</h4>
          <div class="text-xs text-gray-300 space-y-0.5">
            <div v-if="selectedCompany.eng_salary_p25">p25: ${{ (selectedCompany.eng_salary_p25 / 1000).toFixed(0) }}k</div>
            <div>p50: ${{ (selectedCompany.eng_salary_p50 / 1000).toFixed(0) }}k</div>
            <div v-if="selectedCompany.eng_salary_p75">p75: ${{ (selectedCompany.eng_salary_p75 / 1000).toFixed(0) }}k</div>
            <div v-if="selectedCompany.equity_typical">Equity: {{ selectedCompany.equity_typical }}</div>
          </div>
        </div>

        <!-- Funding -->
        <div v-if="selectedCompany.funding_stage">
          <h4 class="text-xs uppercase tracking-widest text-gray-500 font-semibold mb-1">Funding</h4>
          <div class="text-xs text-gray-300">{{ selectedCompany.funding_stage }}</div>
          <div v-if="selectedCompany.total_raised" class="text-xs text-gray-400">Total raised: ${{ (selectedCompany.total_raised / 1_000_000).toFixed(0) }}M</div>
        </div>

        <!-- Jobs -->
        <div v-if="selectedCompany.jobs?.length">
          <h4 class="text-xs uppercase tracking-widest text-gray-500 font-semibold mb-2">Jobs</h4>
          <div class="space-y-1">
            <RouterLink
              v-for="j in selectedCompany.jobs"
              :key="j.id"
              to="/jobs"
              class="flex items-center justify-between rounded px-2 py-1.5 bg-gray-800 hover:bg-gray-700 transition-colors"
              @click="panelOpen = false"
            >
              <span class="text-sm text-gray-200 truncate">{{ j.title }}</span>
              <span class="text-xs text-gray-400 ml-2 shrink-0">{{ j.score?.toFixed(2) ?? '—' }}</span>
            </RouterLink>
          </div>
        </div>
      </div>
    </SidePanel>
  </div>
</template>
