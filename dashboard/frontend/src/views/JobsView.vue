<script setup lang="ts">
import { ref, watch, onMounted } from 'vue'
import type { JobSummary, JobDetail } from '../types'
import SidePanel from '../components/SidePanel.vue'
import ScoreBreakdown from '../components/ScoreBreakdown.vue'

// Filters
const search = ref('')
const source = ref('')
const atsType = ref('')
const status = ref('')
const minScore = ref<number | null>(null)
const page = ref(1)

// Data
const jobs = ref<JobSummary[]>([])
const total = ref(0)
const loading = ref(false)

// Side panel
const selectedJob = ref<JobDetail | null>(null)
const panelOpen = ref(false)
const panelLoading = ref(false)

const PER_PAGE = 50

function scorePillClass(score: number | null): string {
  if (score === null) return 'bg-gray-700 text-gray-400'
  if (score >= 0.75) return 'bg-green-700 text-green-100'
  if (score >= 0.5) return 'bg-amber-600 text-amber-100'
  return 'bg-red-700 text-red-100'
}

function stateBadgeClass(state: string): string {
  const map: Record<string, string> = {
    submitted: 'bg-blue-700 text-blue-100',
    needs_input: 'bg-amber-700 text-amber-100',
    ready_to_submit: 'bg-indigo-700 text-indigo-100',
    rejected: 'bg-red-800 text-red-100',
    interviewing: 'bg-green-700 text-green-100',
  }
  return map[state] ?? 'bg-gray-700 text-gray-300'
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

async function loadJobs() {
  loading.value = true
  const params = new URLSearchParams({
    page: String(page.value),
    per_page: String(PER_PAGE),
  })
  if (search.value) params.set('search', search.value)
  if (source.value) params.set('source', source.value)
  if (atsType.value) params.set('ats_type', atsType.value)
  if (status.value) params.set('status', status.value)
  if (minScore.value !== null) params.set('min_score', String(minScore.value))

  try {
    const res = await fetch(`/api/jobs?${params}`)
    const data = await res.json()
    jobs.value = data.items
    total.value = data.total
  } finally {
    loading.value = false
  }
}

async function openJob(id: number) {
  panelOpen.value = true
  panelLoading.value = true
  selectedJob.value = null
  try {
    const res = await fetch(`/api/jobs/${id}`)
    selectedJob.value = await res.json()
  } finally {
    panelLoading.value = false
  }
}

// Debounce search
let searchTimer: ReturnType<typeof setTimeout>
watch(search, () => {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => { page.value = 1; loadJobs() }, 350)
})

watch([source, atsType, status, minScore], () => { page.value = 1; loadJobs() })
watch(page, loadJobs)

onMounted(loadJobs)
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
          placeholder="Title / company…"
          class="w-full bg-gray-800 border border-gray-700 rounded px-3 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-indigo-500"
        />
      </div>

      <div class="space-y-1">
        <label class="text-xs text-gray-400">Source</label>
        <input
          v-model="source"
          type="text"
          placeholder="e.g. jobspy"
          class="w-full bg-gray-800 border border-gray-700 rounded px-3 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-indigo-500"
        />
      </div>

      <div class="space-y-1">
        <label class="text-xs text-gray-400">ATS Type</label>
        <input
          v-model="atsType"
          type="text"
          placeholder="e.g. greenhouse"
          class="w-full bg-gray-800 border border-gray-700 rounded px-3 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-indigo-500"
        />
      </div>

      <div class="space-y-1">
        <label class="text-xs text-gray-400">Status</label>
        <select
          v-model="status"
          class="w-full bg-gray-800 border border-gray-700 rounded px-3 py-1.5 text-sm text-gray-100 focus:outline-none focus:border-indigo-500"
        >
          <option value="">All</option>
          <option value="pending">Pending</option>
          <option value="submitted">Submitted</option>
          <option value="needs_input">Needs Input</option>
          <option value="ready_to_submit">Ready</option>
        </select>
      </div>

      <div class="space-y-1">
        <label class="text-xs text-gray-400">Min score: {{ minScore ?? 'any' }}</label>
        <input
          v-model.number="minScore"
          type="range"
          min="0"
          max="1"
          step="0.05"
          class="w-full accent-indigo-500"
        />
        <button
          v-if="minScore !== null"
          class="text-xs text-gray-500 hover:text-gray-300"
          @click="minScore = null"
        >
          Clear
        </button>
      </div>
    </aside>

    <!-- Main table -->
    <div class="flex-1 overflow-y-auto">
      <table class="w-full text-sm border-collapse">
        <thead class="sticky top-0 bg-gray-900 border-b border-gray-700 z-10">
          <tr>
            <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">Title</th>
            <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">Company</th>
            <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">Score</th>
            <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">ATS</th>
            <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">Status</th>
            <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">Discovered</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="job in jobs"
            :key="job.id"
            class="border-b border-gray-800 hover:bg-gray-800/60 cursor-pointer transition-colors"
            @click="openJob(job.id)"
          >
            <td class="px-4 py-3 text-gray-100 max-w-[240px] truncate">{{ job.title }}</td>
            <td class="px-4 py-3 text-gray-300 max-w-[160px] truncate">{{ job.company_name }}</td>
            <td class="px-4 py-3">
              <span
                class="inline-block rounded-full px-2 py-0.5 text-xs font-semibold tabular-nums"
                :class="scorePillClass(job.score)"
              >
                {{ job.score != null ? job.score.toFixed(2) : '—' }}
              </span>
            </td>
            <td class="px-4 py-3 text-gray-400 text-xs">{{ job.ats_type ?? '—' }}</td>
            <td class="px-4 py-3">
              <span
                class="inline-block rounded px-2 py-0.5 text-xs"
                :class="stateBadgeClass(job.status)"
              >
                {{ job.status }}
              </span>
            </td>
            <td class="px-4 py-3 text-gray-500 text-xs tabular-nums">{{ fmtDate(job.discovered_at) }}</td>
          </tr>

          <tr v-if="!loading && jobs.length === 0">
            <td colspan="6" class="px-4 py-12 text-center text-gray-500">No jobs found</td>
          </tr>
        </tbody>
      </table>

      <!-- Pagination -->
      <div v-if="total > PER_PAGE" class="flex items-center justify-between px-4 py-3 border-t border-gray-800">
        <span class="text-xs text-gray-500">{{ total }} total</span>
        <div class="flex gap-2">
          <button
            :disabled="page === 1"
            class="px-3 py-1 text-xs rounded bg-gray-800 text-gray-300 disabled:opacity-40 hover:bg-gray-700"
            @click="page--"
          >
            ← Prev
          </button>
          <span class="text-xs text-gray-400 px-2 py-1">{{ page }}</span>
          <button
            :disabled="page * PER_PAGE >= total"
            class="px-3 py-1 text-xs rounded bg-gray-800 text-gray-300 disabled:opacity-40 hover:bg-gray-700"
            @click="page++"
          >
            Next →
          </button>
        </div>
      </div>
    </div>

    <!-- Job detail side panel -->
    <SidePanel :open="panelOpen" :title="selectedJob?.title ?? ''" @close="panelOpen = false">
      <div v-if="panelLoading" class="space-y-3 animate-pulse">
        <div class="h-4 bg-gray-700 rounded w-3/4" />
        <div class="h-4 bg-gray-700 rounded w-1/2" />
      </div>

      <div v-else-if="selectedJob" class="space-y-5 text-sm">
        <!-- Header -->
        <div>
          <h3 class="text-lg font-semibold text-gray-100">{{ selectedJob.title }}</h3>
          <div class="text-gray-400 mt-1">
            {{ selectedJob.company_name }}
            <span v-if="selectedJob.location" class="mx-1 text-gray-600">·</span>
            <span v-if="selectedJob.location" class="text-gray-400">{{ selectedJob.location }}</span>
          </div>
          <div class="text-gray-400 mt-1">{{ fmtSalary(selectedJob.salary_min, selectedJob.salary_max, selectedJob.currency) }}</div>
        </div>

        <!-- Apply URL -->
        <a
          v-if="selectedJob.apply_url"
          :href="selectedJob.apply_url"
          target="_blank"
          rel="noopener"
          class="inline-flex items-center gap-1 text-indigo-400 hover:text-indigo-300 underline text-xs"
        >
          Apply URL ↗
        </a>

        <!-- Score breakdown -->
        <div v-if="selectedJob.score_breakdown">
          <h4 class="text-xs uppercase tracking-widest text-gray-500 font-semibold mb-2">Score Breakdown</h4>
          <ScoreBreakdown :breakdown="selectedJob.score_breakdown" />
        </div>

        <!-- Company -->
        <div v-if="selectedJob.company">
          <h4 class="text-xs uppercase tracking-widest text-gray-500 font-semibold mb-2">Company</h4>
          <div class="space-y-1 text-xs text-gray-300">
            <div v-if="selectedJob.company.glassdoor_rating">
              Glassdoor: {{ selectedJob.company.glassdoor_rating?.toFixed(1) }} ★
              <span v-if="selectedJob.company.glassdoor_review_count" class="text-gray-500">
                ({{ selectedJob.company.glassdoor_review_count }} reviews)
              </span>
            </div>
            <div>
              Layoff risk:
              <span :class="{
                'text-green-400': selectedJob.company.layoff_risk === 'none',
                'text-amber-400': selectedJob.company.layoff_risk === 'old',
                'text-red-400': selectedJob.company.layoff_risk === 'recent',
              }">
                {{ selectedJob.company.layoff_risk }}
              </span>
            </div>
            <div v-if="selectedJob.company.eng_salary_p50">
              Eng salary p50: ${{ (selectedJob.company.eng_salary_p50 / 1000).toFixed(0) }}k
            </div>
          </div>
        </div>

        <!-- Application -->
        <div v-if="selectedJob.application">
          <h4 class="text-xs uppercase tracking-widest text-gray-500 font-semibold mb-2">Application</h4>
          <div class="text-xs space-y-1 text-gray-300">
            <div>State: <span :class="stateBadgeClass(selectedJob.application.state)" class="rounded px-1.5 py-0.5">{{ selectedJob.application.state }}</span></div>
            <div v-if="selectedJob.application.external_id">ID: {{ selectedJob.application.external_id }}</div>
            <div v-if="selectedJob.application.submitted_at">Submitted: {{ fmtDate(selectedJob.application.submitted_at) }}</div>
          </div>
        </div>

        <!-- Description -->
        <div v-if="selectedJob.description">
          <h4 class="text-xs uppercase tracking-widest text-gray-500 font-semibold mb-2">Description</h4>
          <div class="text-xs text-gray-400 whitespace-pre-wrap leading-relaxed max-h-64 overflow-y-auto">
            {{ selectedJob.description }}
          </div>
        </div>
      </div>
    </SidePanel>
  </div>
</template>
