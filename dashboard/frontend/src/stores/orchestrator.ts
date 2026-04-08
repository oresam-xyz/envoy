import { defineStore } from 'pinia'
import { ref } from 'vue'

export const useOrchestratorStore = defineStore('orchestrator', () => {
  const isRunning = ref(false)
  const currentStage = ref<string | null>(null)
  let timer: ReturnType<typeof setInterval> | null = null

  async function fetch() {
    try {
      const res = await window.fetch('/api/orchestrator/status')
      if (res.ok) {
        const data = await res.json()
        isRunning.value = data.is_running ?? false
        currentStage.value = data.current?.current_stage ?? null
      }
    } catch {
      // ignore — local tool, stale is fine
    }
  }

  function startPolling() {
    fetch()
    timer = setInterval(fetch, 5_000)
  }

  function stopPolling() {
    if (timer !== null) {
      clearInterval(timer)
      timer = null
    }
  }

  return { isRunning, currentStage, fetch, startPolling, stopPolling }
})
