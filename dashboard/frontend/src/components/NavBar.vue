<script setup lang="ts">
import { computed, onMounted, onUnmounted } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { useOverviewStore } from '../stores/overview'
import { useOrchestratorStore } from '../stores/orchestrator'

const store = useOverviewStore()
const orchStore = useOrchestratorStore()
const route = useRoute()
const blockedCount = computed(() => store.blockedCount)
const needsAttention = computed(() => store.data?.needs_attention ?? 0)
const reviewCount = computed(() => store.reviewCount)
const reviewBadge = computed(() => blockedCount.value + needsAttention.value + reviewCount.value)

onMounted(() => {
  store.startPolling()
  orchStore.startPolling()
})
onUnmounted(() => {
  store.stopPolling()
  orchStore.stopPolling()
})

function isActive(path: string) {
  return route.path === path
}

const links = [
  { to: '/',             label: 'Overview' },
  { to: '/pipeline',     label: 'Pipeline' },
  { to: '/orchestrator', label: 'Orchestrator' },
  { to: '/companies',    label: 'Companies' },
  { to: '/profile',      label: 'Profile' },
  { to: '/settings',     label: 'Settings' },
  { to: '/review',       label: 'Review' },
]
</script>

<template>
  <nav class="w-52 shrink-0 flex flex-col h-full bg-gray-900 border-r border-cyan-900/40 scanlines">
    <!-- Logo -->
    <div class="px-5 py-6 shrink-0">
      <span class="font-cyber font-bold text-xl tracking-widest text-cyber-cyan text-glow-cyan">
        ENVOY
      </span>
      <div class="mt-0.5 text-[10px] font-mono text-gray-500 tracking-widest uppercase">
        Job Agent
      </div>
    </div>

    <!-- Divider -->
    <div class="mx-4 mb-2 h-px bg-cyan-900/40" />

    <!-- Nav items -->
    <div class="flex-1 flex flex-col gap-0.5 px-2 py-1">
      <RouterLink
        v-for="link in links"
        :key="link.to"
        :to="link.to"
        class="relative flex items-center gap-2.5 px-3 py-2.5 rounded text-sm font-cyber font-medium tracking-wide transition-all duration-150"
        :class="isActive(link.to)
          ? 'bg-cyan-900/20 text-cyber-cyan border-l-2 border-cyber-cyan glow-cyan-sm'
          : 'text-gray-400 hover:text-gray-100 hover:bg-gray-800/50 border-l-2 border-transparent'"
      >
        {{ link.label }}
        <span
          v-if="link.label === 'Review' && reviewBadge > 0"
          class="ml-auto flex h-4 min-w-4 px-1 items-center justify-center rounded-full bg-cyber-amber text-black text-[10px] font-bold font-mono"
        >
          {{ reviewBadge > 9 ? '9+' : reviewBadge }}
        </span>
        <span
          v-if="link.label === 'Orchestrator' && orchStore.isRunning"
          class="ml-auto w-2 h-2 rounded-full bg-cyber-cyan"
          style="animation: pulse 2s ease-in-out infinite"
        />
      </RouterLink>
    </div>

    <!-- Bottom divider -->
    <div class="mx-4 mt-2 h-px bg-cyan-900/40" />

    <!-- Footer -->
    <div class="px-5 py-4 shrink-0">
      <div class="text-[10px] font-mono text-gray-600 tracking-widest uppercase">
        v0.1.0
      </div>
    </div>
  </nav>
</template>
