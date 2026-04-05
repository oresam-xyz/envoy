<script setup lang="ts">
import { ref, watch, onMounted, computed } from 'vue'
import type { ApplicationSummary, BlockedApplication } from '../types'
import BlockedCard from '../components/BlockedCard.vue'
import { useOverviewStore } from '../stores/overview'

const store = useOverviewStore()

const activeTab = ref<'blocked' | 'all'>('all')
const stateFilter = ref('')
const page = ref(1)

const applications = ref<ApplicationSummary[]>([])
const total = ref(0)
const blocked = ref<BlockedApplication[]>([])
const loading = ref(false)

const hasBlocked = computed(() => blocked.value.length > 0)
const PER_PAGE = 50

function stateBadgeClass(state: string): string {
  const map: Record<string, string> = {
    submitted: 'bg-blue-700 text-blue-100',
    needs_input: 'bg-amber-700 text-amber-100',
    ready_to_submit: 'bg-indigo-700 text-indigo-100',
    rejected: 'bg-red-800 text-red-100',
    interviewing: 'bg-green-700 text-green-100',
    offer: 'bg-emerald-700 text-emerald-100',
    pending: 'bg-gray-700 text-gray-300',
    form_fetched: 'bg-gray-700 text-gray-300',
  }
  return map[state] ?? 'bg-gray-700 text-gray-300'
}

function fmtDate(iso: string | null): string {
  if (!iso) return '—'
  return new Date(iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
}

async function loadBlocked() {
  const res = await fetch('/api/applications/blocked')
  blocked.value = await res.json()
  if (blocked.value.length > 0) activeTab.value = 'blocked'
  else if (activeTab.value === 'blocked') activeTab.value = 'all'
}

async function loadApplications() {
  loading.value = true
  const params = new URLSearchParams({ page: String(page.value), per_page: String(PER_PAGE) })
  if (stateFilter.value) params.set('state', stateFilter.value)
  try {
    const res = await fetch(`/api/applications?${params}`)
    const data = await res.json()
    applications.value = data.items
    total.value = data.total
  } finally {
    loading.value = false
  }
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
  <div class="h-full overflow-y-auto p-6">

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
      <div v-if="hasBlocked" class="space-y-4">
        <BlockedCard
          v-for="app in blocked"
          :key="app.id"
          :app="app"
          @resolved="onResolved"
        />
      </div>
      <p v-else class="text-gray-500 text-sm">No blocked applications.</p>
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
          <option value="ready_to_submit">Ready to submit</option>
          <option value="submitted">Submitted</option>
        </select>
      </div>

      <div class="bg-gray-900 rounded-xl border border-gray-800 overflow-hidden">
        <table class="w-full text-sm border-collapse">
          <thead class="border-b border-gray-700">
            <tr>
              <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">Company</th>
              <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">Role</th>
              <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">Submitted</th>
              <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">State</th>
              <th class="text-left px-4 py-3 text-xs text-gray-400 font-medium">External ID</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="app in applications"
              :key="app.id"
              class="border-b border-gray-800 last:border-0"
            >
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
              <td class="px-4 py-3 text-gray-500 text-xs font-mono">{{ app.external_id ?? '—' }}</td>
            </tr>

            <tr v-if="!loading && applications.length === 0">
              <td colspan="5" class="px-4 py-12 text-center text-gray-500">No applications yet</td>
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
</template>
