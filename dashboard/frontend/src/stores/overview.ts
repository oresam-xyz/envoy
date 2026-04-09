import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import type { Overview } from '../types'

export const useOverviewStore = defineStore('overview', () => {
  const data = ref<Overview | null>(null)
  const loading = ref(false)
  let timer: ReturnType<typeof setInterval> | null = null

  const blockedCount = computed(() => data.value?.blocked_count ?? 0)
  const reviewCount = computed(() => data.value?.review_count ?? 0)

  async function fetch() {
    loading.value = true
    try {
      const res = await window.fetch('/api/overview')
      if (res.ok) data.value = await res.json()
    } catch {
      // silently ignore — stale data is fine for a local tool
    } finally {
      loading.value = false
    }
  }

  function startPolling() {
    fetch()
    timer = setInterval(fetch, 60_000)
  }

  function stopPolling() {
    if (timer !== null) {
      clearInterval(timer)
      timer = null
    }
  }

  return { data, loading, blockedCount, reviewCount, fetch, startPolling, stopPolling }
})
