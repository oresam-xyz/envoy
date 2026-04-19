<script setup lang="ts">
import { ref, reactive } from 'vue'
import type { BlockedApplication } from '../types'
import { useToast } from '../composables/useToast'

const props = defineProps<{ app: BlockedApplication }>()
const emit = defineEmits<{ resolved: [id: number] }>()

const { show } = useToast()

// Local answer state keyed by blocked_question id
const answers = reactive<Record<number, string>>({})
const generating = reactive<Record<number, boolean>>({})

// Initialise answers from pre-computed suggestions
for (const q of props.app.blocked_questions) {
  answers[q.id] = q.suggested_answer ?? ''
  generating[q.id] = false
}

const submitting = ref(false)
const rejecting = ref(false)

async function generateSuggestion(questionId: number) {
  generating[questionId] = true
  try {
    const res = await fetch(`/api/applications/${props.app.id}/suggest`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ blocked_question_id: questionId }),
    })
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: 'Generation failed' }))
      show(err.detail ?? 'Generation failed', 'error')
      return
    }
    const data = await res.json()
    answers[questionId] = data.suggested_answer ?? ''
  } finally {
    generating[questionId] = false
  }
}

async function submitAnswers() {
  submitting.value = true
  try {
    const payload = props.app.blocked_questions.map((q) => ({
      blocked_question_id: q.id,
      answer: answers[q.id] ?? '',
      action: 'accept',
    }))

    const res = await fetch(`/api/applications/${props.app.id}/resolve`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ answers: payload }),
    })

    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: 'Request failed' }))
      show(err.detail ?? 'Failed to resolve', 'error')
      return
    }

    show('Application unblocked — ready to submit', 'success')
    emit('resolved', props.app.id)
  } finally {
    submitting.value = false
  }
}

function clearAnswer(id: number) {
  answers[id] = ''
}

async function rejectApplication() {
  rejecting.value = true
  try {
    const res = await fetch(`/api/applications/${props.app.id}/reject`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    })
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: 'Reject failed' }))
      show(err.detail ?? 'Reject failed', 'error')
      return
    }
    show('Application rejected', 'success')
    emit('resolved', props.app.id)
  } finally {
    rejecting.value = false
  }
}
</script>

<template>
  <div class="bg-gray-900 rounded border border-cyan-900/40 overflow-hidden">
    <div class="px-4 py-3 bg-gray-950/60 border-b border-cyan-900/40">
      <span class="font-cyber font-semibold text-gray-100 tracking-wide">{{ app.company_name }}</span>
      <span class="text-gray-600 mx-2">—</span>
      <span class="text-gray-300 text-sm font-mono">{{ app.job_title }}</span>
    </div>

    <div class="p-4 space-y-5">
      <div
        v-for="q in app.blocked_questions"
        :key="q.id"
        class="space-y-2"
      >
        <div class="flex items-center gap-2">
          <span class="w-2 h-2 rounded-full bg-cyber-amber shrink-0" />
          <span class="text-sm text-gray-200 font-cyber font-medium tracking-wide">{{ q.question_label }}</span>
          <span
            v-if="q.required"
            class="text-[10px] uppercase tracking-wide text-cyber-magenta border border-cyber-magenta/40 rounded px-1 font-mono"
          >required</span>
        </div>
        <div v-if="q.reasoning" class="text-xs text-amber-500/70 font-mono pl-4">
          {{ q.reasoning }}
        </div>

        <!-- select field -->
        <select
          v-if="q.options.length"
          v-model="answers[q.id]"
          class="w-full bg-gray-950 border border-cyan-900/40 rounded px-3 py-2 text-sm text-gray-100 focus:outline-none focus:border-cyber-cyan font-mono"
        >
          <option value="" disabled>— choose —</option>
          <option v-for="opt in q.options" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </option>
        </select>

        <!-- textarea -->
        <div v-else-if="q.field_type === 'textarea'" class="relative">
          <textarea
            v-model="answers[q.id]"
            rows="4"
            class="w-full bg-gray-950 border border-cyan-900/40 rounded px-3 py-2 text-sm text-gray-100 resize-y focus:outline-none focus:border-cyber-cyan font-mono"
            :placeholder="q.suggested_answer ?? ''"
          />
        </div>

        <!-- text input -->
        <div v-else class="relative">
          <input
            v-model="answers[q.id]"
            type="text"
            class="w-full bg-gray-950 border border-cyan-900/40 rounded px-3 py-2 text-sm text-gray-100 focus:outline-none focus:border-cyber-cyan font-mono"
            :placeholder="q.suggested_answer ?? ''"
          />
        </div>

        <div class="flex gap-2">
          <button
            class="text-xs px-2 py-1 rounded bg-cyan-900/30 hover:bg-cyan-900/50 border border-cyber-cyan/40 disabled:opacity-40 disabled:cursor-not-allowed text-cyber-cyan font-cyber tracking-wide transition-colors flex items-center gap-1"
            :disabled="generating[q.id]"
            @click="generateSuggestion(q.id)"
          >
            <svg v-if="generating[q.id]" class="animate-spin h-3 w-3" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24">
              <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" />
              <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v8z" />
            </svg>
            {{ generating[q.id] ? 'Generating…' : 'Use suggestion' }}
          </button>
          <button
            class="text-xs px-2 py-1 rounded bg-gray-800 hover:bg-gray-700 border border-gray-700 text-gray-400 font-cyber tracking-wide transition-colors"
            @click="clearAnswer(q.id)"
          >
            Clear
          </button>
        </div>
      </div>
    </div>

    <div class="px-4 py-3 border-t border-cyan-900/40 flex justify-between gap-3">
      <button
        :disabled="rejecting || submitting"
        class="px-4 py-2 text-sm rounded bg-gray-900 hover:bg-red-950/40 border border-red-900/50 hover:border-red-700/60 disabled:opacity-40 disabled:cursor-not-allowed text-red-400 font-cyber font-semibold tracking-wide transition-all"
        @click="rejectApplication"
      >
        {{ rejecting ? 'Rejecting…' : 'Reject Job' }}
      </button>
      <button
        :disabled="submitting || rejecting"
        class="px-4 py-2 text-sm rounded bg-cyan-900/30 hover:bg-cyan-900/50 border border-cyber-cyan/60 disabled:opacity-40 disabled:cursor-not-allowed text-cyber-cyan font-cyber font-semibold tracking-wide transition-all glow-cyan-sm"
        @click="submitAnswers"
      >
        {{ submitting ? 'Submitting…' : 'Submit Answers' }}
      </button>
    </div>
  </div>
</template>
