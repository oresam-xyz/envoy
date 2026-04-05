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
</script>

<template>
  <div class="bg-gray-800 rounded-lg border border-gray-700 overflow-hidden">
    <div class="px-4 py-3 bg-gray-750 border-b border-gray-700">
      <span class="font-semibold text-gray-100">{{ app.company_name }}</span>
      <span class="text-gray-400 mx-2">—</span>
      <span class="text-gray-300 text-sm">{{ app.job_title }}</span>
    </div>

    <div class="p-4 space-y-5">
      <div
        v-for="q in app.blocked_questions"
        :key="q.id"
        class="space-y-2"
      >
        <div class="flex items-center gap-2">
          <span class="w-2 h-2 rounded-full bg-amber-400 shrink-0" />
          <span class="text-sm text-gray-200 font-medium">{{ q.question_label }}</span>
          <span
            v-if="q.required"
            class="text-[10px] uppercase tracking-wide text-red-400 border border-red-800 rounded px-1"
          >required</span>
        </div>

        <!-- select field -->
        <select
          v-if="q.options.length"
          v-model="answers[q.id]"
          class="w-full bg-gray-900 border border-gray-600 rounded px-3 py-2 text-sm text-gray-100 focus:outline-none focus:border-indigo-500"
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
            class="w-full bg-gray-900 border border-gray-600 rounded px-3 py-2 text-sm text-gray-100 resize-y focus:outline-none focus:border-indigo-500"
            :placeholder="q.suggested_answer ?? ''"
          />
        </div>

        <!-- text input -->
        <div v-else class="relative">
          <input
            v-model="answers[q.id]"
            type="text"
            class="w-full bg-gray-900 border border-gray-600 rounded px-3 py-2 text-sm text-gray-100 focus:outline-none focus:border-indigo-500"
            :placeholder="q.suggested_answer ?? ''"
          />
        </div>

        <div class="flex gap-2">
          <button
            class="text-xs px-2 py-1 rounded bg-indigo-700 hover:bg-indigo-600 disabled:opacity-50 disabled:cursor-not-allowed text-white transition-colors flex items-center gap-1"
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
            class="text-xs px-2 py-1 rounded bg-gray-700 hover:bg-gray-600 text-gray-300 transition-colors"
            @click="clearAnswer(q.id)"
          >
            Clear
          </button>
        </div>
      </div>
    </div>

    <div class="px-4 py-3 border-t border-gray-700 flex justify-end gap-3">
      <button
        :disabled="submitting"
        class="px-4 py-2 text-sm rounded bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 disabled:cursor-not-allowed text-white font-medium transition-colors"
        @click="submitAnswers"
      >
        {{ submitting ? 'Submitting…' : 'Submit Answers' }}
      </button>
    </div>
  </div>
</template>
