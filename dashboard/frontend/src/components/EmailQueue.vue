<script setup lang="ts">
import { ref, onMounted } from 'vue'
import type { EmailLog } from '../types'

const props = defineProps<{ applicationId: number }>()
const emit = defineEmits<{ (e: 'count', n: number): void }>()

const emails = ref<EmailLog[]>([])
const loading = ref(false)
const expanded = ref<Set<number>>(new Set())

const CATEGORY_BADGE: Record<string, string> = {
  interview_invite:  'bg-green-700 text-green-100',
  offer:             'bg-yellow-600 text-yellow-100',
  assessment:        'bg-blue-700 text-blue-100',
  rejection:         'bg-red-800 text-red-100',
  automated_ack:     'bg-gray-600 text-gray-300',
  follow_up_needed:  'bg-amber-700 text-amber-100',
  unknown:           'bg-gray-700 text-gray-400',
}

function categoryClass(cat: string): string {
  return CATEGORY_BADGE[cat] ?? 'bg-gray-700 text-gray-400'
}

function relativeTime(iso: string): string {
  const diff = Date.now() - new Date(iso).getTime()
  const mins = Math.floor(diff / 60_000)
  if (mins < 60) return `${mins}m ago`
  const hrs = Math.floor(mins / 60)
  if (hrs < 24) return `${hrs}h ago`
  const days = Math.floor(hrs / 24)
  return `${days}d ago`
}

function toggleExpand(id: number) {
  if (expanded.value.has(id)) expanded.value.delete(id)
  else expanded.value.add(id)
}

async function load() {
  loading.value = true
  try {
    const res = await fetch(`/api/emails?application_id=${props.applicationId}&per_page=50`)
    const data = await res.json()
    emails.value = data.items
    emit('count', data.total)
  } finally {
    loading.value = false
  }
}

async function dismiss(email: EmailLog) {
  await fetch(`/api/emails/${email.id}/action`, { method: 'POST' })
  email.actioned = true
  emit('count', emails.value.filter(e => !e.actioned).length)
}

onMounted(load)
</script>

<template>
  <div>
    <div v-if="loading" class="space-y-2 animate-pulse">
      <div class="h-12 bg-gray-800 rounded" />
      <div class="h-12 bg-gray-800 rounded" />
    </div>

    <div v-else-if="emails.length === 0" class="flex flex-col items-center justify-center py-10 text-gray-600">
      <svg class="w-8 h-8 mb-2 opacity-40" fill="none" stroke="currentColor" stroke-width="1.5" viewBox="0 0 24 24">
        <path stroke-linecap="round" stroke-linejoin="round"
          d="M12 6v6h4.5m4.5 0a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z" />
      </svg>
      <p class="text-xs">No emails received yet.</p>
    </div>

    <div v-else class="space-y-2">
      <div
        v-for="email in emails"
        :key="email.id"
        class="rounded border border-gray-700 bg-gray-800/50 p-3"
      >
        <div class="flex items-start justify-between gap-2">
          <div class="min-w-0 flex-1">
            <p
              class="text-xs truncate"
              :class="email.actioned ? 'text-gray-400' : 'text-gray-100 font-semibold'"
            >{{ email.subject || '(no subject)' }}</p>
            <p class="text-xs text-gray-500 truncate mt-0.5">{{ email.sender }}</p>
          </div>
          <div class="flex items-center gap-1.5 shrink-0">
            <span class="inline-block rounded px-1.5 py-0.5 text-[10px]" :class="categoryClass(email.category)">
              {{ email.category }}
            </span>
            <span class="text-[10px] text-gray-500">{{ relativeTime(email.received_at) }}</span>
          </div>
        </div>

        <!-- Snippet (click to expand) -->
        <div
          v-if="email.body_snippet"
          class="mt-1.5 cursor-pointer"
          @click="toggleExpand(email.id)"
        >
          <p
            class="text-xs text-gray-400 leading-relaxed"
            :class="expanded.has(email.id) ? '' : 'line-clamp-2'"
          >{{ email.body_snippet }}</p>
          <span class="text-[10px] text-gray-600">
            {{ expanded.has(email.id) ? 'Show less' : 'Show more' }}
          </span>
        </div>

        <!-- Dismiss button for actionable categories -->
        <div
          v-if="!email.actioned && (email.category === 'follow_up_needed' || email.category === 'unknown')"
          class="mt-2"
        >
          <button
            class="text-[10px] px-2 py-0.5 rounded bg-gray-700 text-gray-300 hover:bg-gray-600 transition-colors"
            @click="dismiss(email)"
          >Dismiss</button>
        </div>
      </div>
    </div>
  </div>
</template>
