<script setup lang="ts">
import { computed, onMounted, onUnmounted } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { useOverviewStore } from '../stores/overview'

const store = useOverviewStore()
const route = useRoute()
const blockedCount = computed(() => store.blockedCount)
const needsAttention = computed(() => store.data?.needs_attention ?? 0)
const navBadge = computed(() => blockedCount.value + needsAttention.value)

onMounted(() => store.startPolling())
onUnmounted(() => store.stopPolling())

function isActive(path: string) {
  return route.path === path
}
</script>

<template>
  <nav class="flex items-center justify-between px-6 h-14 bg-gray-900 border-b border-gray-800 shrink-0">
    <span class="text-indigo-400 font-semibold tracking-wide text-sm">JOB AGENT</span>
    <div class="flex items-center gap-1">
      <RouterLink
        v-for="link in [
          { to: '/', label: 'Overview' },
          { to: '/jobs', label: 'Jobs' },
          { to: '/companies', label: 'Companies' },
          { to: '/applications', label: 'Applications' },
          { to: '/profile', label: 'Profile' },
          { to: '/settings', label: 'Settings' },
        ]"
        :key="link.to"
        :to="link.to"
        class="relative px-4 py-1.5 rounded text-sm transition-colors"
        :class="isActive(link.to)
          ? 'text-white bg-gray-700'
          : 'text-gray-400 hover:text-gray-100 hover:bg-gray-800'"
      >
        {{ link.label }}
        <span
          v-if="link.label === 'Applications' && navBadge > 0"
          class="absolute -top-1 -right-1 flex h-4 w-4 items-center justify-center rounded-full bg-red-600 text-[10px] font-bold text-white"
        >
          {{ navBadge > 9 ? '9+' : navBadge }}
        </span>
      </RouterLink>
    </div>
  </nav>
</template>
