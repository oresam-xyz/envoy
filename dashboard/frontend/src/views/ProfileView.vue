<script setup lang="ts">
import { ref, reactive, computed, onMounted } from 'vue'
import Toast from '../components/Toast.vue'
import { useToast } from '../composables/useToast'
import type { CandidateProfile, PortfolioItem } from '../types'

const API = ''

// ------------------------------------------------------------------
// Tab state
// ------------------------------------------------------------------
const activeTab = ref<'about' | 'portfolio' | 'resume' | 'scoring'>('about')

// ------------------------------------------------------------------
// Toast
// ------------------------------------------------------------------
const { show: showToast } = useToast()

// ------------------------------------------------------------------
// Profile form — holds all fields; only a subset is exposed in each tab
// ------------------------------------------------------------------
const profileForm = reactive<Omit<Partial<CandidateProfile>, 'referral_source'> & {
  roles: string[]
  work_authorizations: string[]
  locations: string[]
  skills: string[]
  languages: string[]
  ethnicity: string[]
}>({
  first_name: '',
  last_name: '',
  preferred_name: '',
  email: '',
  phone: '',
  city: '',
  country: '',
  work_authorizations: [],
  requires_sponsorship: false,
  roles: [],
  remote_ok: true,
  locations: [],
  skills: [],
  salary_floor: undefined,
  salary_currency: '',
  current_company: '',
  current_title: '',
  currently_employed: true,
  years_of_experience: undefined,
  notice_period: '',
  languages: [],
  linkedin_url: '',
  github_url: '',
  portfolio_url: '',
  resume_path: '',
  photo_path: '',
  gender_identity: '',
  ethnicity: [],
  veteran_status: '',
  disability_status: '',
})

const profileErrors = ref<Record<string, string>>({})
const unemployed = ref(false)


// ------------------------------------------------------------------
// Role description + LLM review
// ------------------------------------------------------------------
interface ReviewResult {
  extracted: {
    search_terms: string[]
    employment_types: string[]
    remote_preference: string | null
    locations: string[]
    salary_floor: number | null
    day_rate_min: number | null
    ir35_preference: string | null
    seniority: string | null
    skills: string[]
  }
  missing: { field: string; question: string; why_needed: string }[]
  ambiguous: { field: string; inferred: string; question: string }[]
}

const roleDescription = ref('')
const reviewState = ref<'idle' | 'loading' | 'done' | 'error'>('idle')
const reviewError = ref('')
const reviewResult = ref<ReviewResult | null>(null)
const hasMissing = computed(() => (reviewResult.value?.missing?.length ?? 0) > 0)

// Search term generation
const searchTermState = ref<'idle' | 'loading' | 'done' | 'error'>('idle')
const searchTermError = ref('')
const newSearchTerm = ref('')
const canGenerateSearchTerms = computed(() =>
  reviewState.value === 'done' && !hasMissing.value && searchTermState.value !== 'loading'
)

const saveBlocked = computed(() => {
  if (!roleDescription.value.trim()) return false        // no description — allow save
  if (reviewState.value !== 'done') return true           // description present but not reviewed
  if (hasMissing.value) return true                       // reviewed but missing fields
  if (searchTermState.value !== 'done') return true       // search terms not yet generated
  return false
})

async function reviewDescription() {
  if (!roleDescription.value.trim()) return
  reviewState.value = 'loading'
  reviewError.value = ''
  reviewResult.value = null
  // Invalidate search terms — must regenerate after re-review
  searchTermState.value = 'idle'
  searchTermError.value = ''
  try {
    const res = await fetch(`${API}/api/profile/role-description/review`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ description: roleDescription.value }),
    })
    if (!res.ok) {
      const err = await res.json().catch(() => ({}))
      throw new Error((err as any).detail ?? `HTTP ${res.status}`)
    }
    const data: ReviewResult = await res.json()
    reviewResult.value = data
    reviewState.value = 'done'
    // Apply extracted fields to profileForm (roles populated by Generate Search Terms step)
    const ext = data.extracted
    if (ext.locations?.length) profileForm.locations = [...ext.locations]
    if (ext.remote_preference) profileForm.remote_ok = ext.remote_preference !== 'on_site'
    if (ext.skills?.length) {
      const existing = new Set(profileForm.skills as string[])
      for (const s of ext.skills) if (!existing.has(s)) (profileForm.skills as string[]).push(s)
    }
    if (ext.salary_floor) profileForm.salary_floor = ext.salary_floor
    if (ext.day_rate_min) profileForm.preferred_day_rate = ext.day_rate_min
    if (ext.ir35_preference) profileForm.ir35_preference = ext.ir35_preference
    if (ext.employment_types?.length) profileForm.role_types = [...ext.employment_types]
  } catch (e: any) {
    reviewError.value = e.message ?? 'Review failed'
    reviewState.value = 'error'
  }
}

async function generateSearchTerms() {
  searchTermState.value = 'loading'
  searchTermError.value = ''
  try {
    const res = await fetch(`${API}/api/profile/search-terms/generate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ description: roleDescription.value }),
    })
    if (!res.ok) {
      const err = await res.json().catch(() => ({}))
      throw new Error((err as any).detail ?? `HTTP ${res.status}`)
    }
    const data = await res.json()
    profileForm.roles = data.search_terms ?? []
    searchTermState.value = 'done'
  } catch (e: any) {
    searchTermError.value = e.message ?? 'Generation failed'
    searchTermState.value = 'error'
  }
}

function addSearchTerm() {
  const term = newSearchTerm.value.trim()
  if (term && !(profileForm.roles as string[]).includes(term)) {
    (profileForm.roles as string[]).push(term)
  }
  newSearchTerm.value = ''
}


// ------------------------------------------------------------------
// Onboarding modal — shown when profile is blank
// ------------------------------------------------------------------

const showOnboardingModal = ref(false)
const onboardingPath = ref('')
const onboardingExtracting = ref(false)
const onboardingError = ref('')

function onOnboardingFileSelected(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0]
  if (!file) return
  onboardingPath.value = (file as any).path ?? file.name
  onboardingError.value = ''
}

function browseOnboardingResume() {
  const input = document.getElementById('onboarding-file-input') as HTMLInputElement
  input?.click()
}

async function onboardingExtract() {
  if (!onboardingPath.value) return
  onboardingError.value = ''
  // Save the path to the profile first so the extract endpoint can find it
  const saveRes = await fetch(`${API}/api/profile`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      first_name: '', last_name: '', email: '',
      resume_path: onboardingPath.value,
    }),
  })
  if (!saveRes.ok) {
    onboardingError.value = 'Could not save resume path — check the path is correct.'
    return
  }
  profileForm.resume_path = onboardingPath.value

  onboardingExtracting.value = true
  try {
    const res = await fetch(`${API}/api/profile/resume/extract`, { method: 'POST' })
    if (res.ok) {
      const data = await res.json()
      const updated = data.profile_fields_updated ?? []
      showOnboardingModal.value = false
      await loadProfile()
      await loadResumeStructure()
      showToast(
        updated.length
          ? `Profile seeded from CV — ${updated.length} fields populated`
          : 'CV extracted — fill in the remaining fields below',
        'success',
        5000,
      )
    } else {
      let err: any = {}
      try { err = await res.json() } catch { /* ignore */ }
      onboardingError.value = err.detail ?? `Extraction failed (HTTP ${res.status})`
    }
  } finally {
    onboardingExtracting.value = false
  }
}

async function loadProfile() {
  const res = await fetch(`${API}/api/profile`)
  const data = await res.json()
  if (data.exists === false) {
    showOnboardingModal.value = true
    return
  }
  Object.assign(profileForm, {
    ...data,
    roles: data.roles ?? [],
    work_authorizations: data.work_authorizations ?? [],
    locations: data.locations ?? [],
    skills: data.skills ?? [],
    languages: data.languages ?? [],
    ethnicity: data.ethnicity ?? [],
  })
  roleDescription.value = data.role_description ?? ''
  unemployed.value = data.currently_employed === false ? true : !data.current_company
  // If roles already saved and description exists, skip re-generation on load
  if ((data.roles?.length ?? 0) > 0 && data.role_description) {
    searchTermState.value = 'done'
    reviewState.value = 'done'
  }
}

async function saveProfile() {
  profileErrors.value = {}
  const body: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(profileForm)) {
    // Send nulls for empty strings so optional fields don't fail validation
    if (v === '' || v === undefined) {
      body[k] = null
    } else {
      body[k] = v
    }
  }
  body['role_description'] = roleDescription.value || null
  // Required fields must be strings
  for (const req of ['first_name', 'last_name', 'email']) {
    if (!body[req]) body[req] = ''
  }

  const res = await fetch(`${API}/api/profile`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (res.ok) {
    const saved = await res.json()
    const imported = saved._gitlab_imported
    const skillsAdded: string[] = saved._gitlab_skills_added ?? []
    if (imported || skillsAdded.length) {
      await loadPortfolio()
      const parts: string[] = []
      if (imported) parts.push(`Imported ${imported} GitLab project${imported !== 1 ? 's' : ''}`)
      if (skillsAdded.length) parts.push(`${skillsAdded.length} skill${skillsAdded.length !== 1 ? 's' : ''} added (${skillsAdded.slice(0, 4).join(', ')}${skillsAdded.length > 4 ? '…' : ''})`)
      if (skillsAdded.length) Object.assign(profileForm, { skills: saved.skills ?? profileForm.skills })
      showToast(`Profile saved · ${parts.join(' · ')}`, 'success', 6000)
    } else {
      showToast('Profile saved', 'success')
    }
    return
  }
  let err: any = {}
  try { err = await res.json() } catch { /* ignore */ }
  if (res.status === 422 && Array.isArray(err.detail)) {
    const messages: string[] = []
    for (const e of err.detail) {
      const loc = e.loc?.slice(1).join('.') ?? 'unknown'
      profileErrors.value[loc] = e.msg
      messages.push(`${loc}: ${e.msg}`)
    }
    showToast(`Validation errors — ${messages.join(' · ')}`, 'error', 8000)
  } else {
    const detail = err.detail ?? err.message ?? `HTTP ${res.status}`
    showToast(`Failed to save profile: ${typeof detail === 'string' ? detail : JSON.stringify(detail)}`, 'error', 8000)
  }
}

function browseResume() {
  const input = document.getElementById('resume-file-input') as HTMLInputElement
  input?.click()
}
async function onResumeSelected(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0]
  if (!file) return
  // In a browser (non-Electron) file.path is undefined — upload to server to get absolute path
  const formData = new FormData()
  formData.append('file', file)
  const res = await fetch(`${API}/api/profile/resume/upload`, { method: 'POST', body: formData })
  if (res.ok) {
    const data = await res.json()
    profileForm.resume_path = data.path
  } else {
    let err: any = {}
    try { err = await res.json() } catch { /* ignore */ }
    showToast(`Failed to upload resume: ${err.detail ?? `HTTP ${res.status}`}`, 'error', 6000)
  }
}
function browsePhoto() {
  const input = document.getElementById('photo-file-input') as HTMLInputElement
  input?.click()
}
function onPhotoSelected(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0]
  if (!file) return
  profileForm.photo_path = (file as any).path ?? file.name
}

const extracting = ref(false)
async function extractResume() {
  extracting.value = true
  try {
    // Save the current resume_path to DB before extracting — extract reads from DB.
    // Use the same null-coercion as saveProfile so required fields don't break.
    const body: Record<string, unknown> = {}
    for (const [k, v] of Object.entries(profileForm)) {
      body[k] = (v === '' || v === undefined) ? null : v
    }
    for (const req of ['first_name', 'last_name', 'email']) {
      if (!body[req]) body[req] = ''
    }
    const saveRes = await fetch(`${API}/api/profile`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
    if (!saveRes.ok) {
      showToast('Could not save resume path before extraction', 'error', 6000)
      return
    }
    const res = await fetch(`${API}/api/profile/resume/extract`, { method: 'POST' })
    if (res.ok) {
      const data = await res.json()
      const edu = (data.preview?.education ?? []).length
      const exp = (data.preview?.experience ?? []).length
      showToast(`Resume extracted — ${exp} experience entries, ${edu} education entries`, 'success')
      await loadResumeStructure()
    } else {
      let err: any = {}
      try { err = await res.json() } catch { /* ignore */ }
      showToast(`Extraction failed: ${err.detail ?? `HTTP ${res.status}`}`, 'error', 6000)
    }
  } finally {
    extracting.value = false
  }
}


// ------------------------------------------------------------------
// Resume structure tab
// ------------------------------------------------------------------

interface ResumeEntry {
  company: string
  role: string
  start: string
  end: string | null
  context: string | null
  bullets: string[]
}

interface EducationEntry {
  degree: string
  institution: string
  year: string | null
}

interface ResumeStructure {
  name: string
  title: string
  email: string
  phone: string | null
  location: string | null
  portfolio_url: string | null
  summary: string
  experience: ResumeEntry[]
  education: EducationEntry[]
}

const resumeStructure = ref<ResumeStructure | null>(null)
const resumeLoadError = ref<string | null>(null)

async function loadResumeStructure() {
  resumeLoadError.value = null
  const res = await fetch(`${API}/api/profile/resume/structure`)
  if (res.ok) {
    resumeStructure.value = await res.json()
  } else if (res.status === 404) {
    resumeStructure.value = null
  } else {
    resumeLoadError.value = `Failed to load (HTTP ${res.status})`
  }
}

// ------------------------------------------------------------------
// Portfolio tab
// ------------------------------------------------------------------
const portfolioItems = ref<(PortfolioItem & { id: number })[]>([])
const editingItem = ref<Partial<PortfolioItem> | null>(null)
const deleteConfirmId = ref<number | null>(null)
const readmeExpandedId = ref<number | null>(null)

function toggleReadme(id: number) {
  readmeExpandedId.value = readmeExpandedId.value === id ? null : id
}

// Tag inputs for portfolio editor
const portfolioTechInput = ref('')

// GitLab import

async function loadPortfolio() {
  const res = await fetch(`${API}/api/portfolio`)
  const data = await res.json()
  portfolioItems.value = data.items ?? []
}

function startAdd() {
  editingItem.value = {
    title: '',
    role: '',
    url: '',
    start_date: '',
    end_date: '',
    tech_stack: [],
    description: '',
    readme: '',
    favorite: false,
  }
}

function startEdit(item: PortfolioItem & { id: number }) {
  editingItem.value = {
    ...item,
    tech_stack: [...(item.tech_stack ?? [])],
  }
}

function cancelEdit() {
  editingItem.value = null
  portfolioTechInput.value = ''
}

function addPortfolioTag() {
  const val = portfolioTechInput.value.trim()
  if (val && editingItem.value?.tech_stack && !editingItem.value.tech_stack.includes(val)) {
    editingItem.value.tech_stack.push(val)
  }
  portfolioTechInput.value = ''
}

function removePortfolioTag(index: number) {
  editingItem.value?.tech_stack?.splice(index, 1)
}

function onEditItemChange() {
  // placeholder — kept for call-site compatibility during refactor
}

async function toggleFavorite(item: PortfolioItem & { id: number }) {
  const payload = { ...item, favorite: !item.favorite }
  await fetch(`${API}/api/portfolio/${item.id}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  await loadPortfolio()
}

async function savePortfolioItem() {
  if (!editingItem.value || !editingItem.value.title) return
  const payload: Record<string, unknown> = {
    ...editingItem.value,
    tech_stack: editingItem.value.tech_stack ?? [],
  }
  // Clean nullish optional fields
  for (const k of ['end_date', 'url', 'role', 'description', 'readme', 'start_date']) {
    if (payload[k] === '') payload[k] = null
  }
  if (payload.ongoing) {
    payload.end_date = null
  }

  const id = (editingItem.value as any).id
  const url = id ? `${API}/api/portfolio/${id}` : `${API}/api/portfolio`
  const method = id ? 'PUT' : 'POST'
  const res = await fetch(url, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  if (res.ok) {
    await loadPortfolio()
    cancelEdit()
    showToast(id ? 'Item updated' : 'Item added', 'success')
  } else {
    showToast('Failed to save item', 'error')
  }
}

function confirmDelete(id: number) {
  deleteConfirmId.value = id
}
function cancelDelete() {
  deleteConfirmId.value = null
}
async function doDelete(id: number) {
  await fetch(`${API}/api/portfolio/${id}`, { method: 'DELETE' })
  deleteConfirmId.value = null
  await loadPortfolio()
  showToast('Item deleted', 'success')
}

// ------------------------------------------------------------------
// Drag-to-reorder
// ------------------------------------------------------------------
const dragSrcIndex = ref<number | null>(null)

function onDragStart(index: number, event: DragEvent) {
  dragSrcIndex.value = index
  event.dataTransfer?.setData('text/plain', String(index))
}

function onDragOver(event: DragEvent) {
  event.preventDefault()
}

async function onDrop(targetIndex: number) {
  const src = dragSrcIndex.value
  if (src === null || src === targetIndex) return
  const items = [...portfolioItems.value]
  const [moved] = items.splice(src, 1)
  items.splice(targetIndex, 0, moved)
  portfolioItems.value = items
  dragSrcIndex.value = null
  await fetch(`${API}/api/portfolio/reorder`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ids: items.map(i => i.id) }),
  })
}

function formatDateRange(item: PortfolioItem): string {
  const start = item.start_date ?? ''
  const end = item.end_date ? item.end_date : 'Ongoing'
  if (!start && !item.end_date) return ''
  if (!start) return end
  return `${start} – ${end}`
}

// ------------------------------------------------------------------
// Scoring weights (stored in /api/settings, logically a candidate preference)
// ------------------------------------------------------------------
const scoringForm = reactive({
  min_match_score: 0.6,
  company_job_blend: 0.5,
  weights: {
    stability: 0.35,
    culture: 0.35,
    compensation: 0.20,
    funding: 0.10,
    salary: 0.40,
    recency: 0.35,
    remote: 0.25,
    rate_vs_market: 0.40,
    contract_length_score: 0.20,
    extension_likelihood: 0.20,
    ir35_penalty: 0.15,
    client_type: 0.05,
    interview_weight: 0.70,
  } as Record<string, number>,
})

const companyWeightKeys = ['stability', 'culture', 'compensation', 'funding'] as const
const jobWeightKeys = ['salary', 'recency', 'remote'] as const
const contractWeightKeys = ['rate_vs_market', 'contract_length_score', 'extension_likelihood', 'ir35_penalty', 'client_type'] as const

const contractWeightLabels: Record<string, string> = {
  rate_vs_market: 'Rate vs Market',
  contract_length_score: 'Contract Length',
  extension_likelihood: 'Extension Likelihood',
  ir35_penalty: 'IR35 Penalty',
  client_type: 'Client Type',
}

const _weightScale: Record<string, [string, string, string]> = {
  stability:             ['Startup OK',      'Balanced',       'Job security'],
  culture:               ['Culture flex',    'Some fit',       'Strong culture'],
  compensation:          ['Pay flexible',    'Fair pay',       'Top pay'],
  funding:               ['Bootstrap OK',    'Some funding',   'Well funded'],
  salary:                ['Floor flexible',  'Near floor',     'Must meet floor'],
  recency:               ['Old posts OK',    'Somewhat fresh', 'Fresh only'],
  remote:                ['Office OK',       'Flexible',       'Remote first'],
  rate_vs_market:        ['Below mkt OK',    'Market rate',    'Above market'],
  contract_length_score: ['Short term OK',   'Medium term',    'Longer term'],
  extension_likelihood:  ['Fixed term OK',   'Prefer extend',  'Must extend'],
  ir35_penalty:          ['IR35 OK',         'Prefer outside', 'Outside IR35'],
  client_type:           ['Agency OK',       'No preference',  'Direct client'],
}

function weightHint(key: string, value: number): string {
  const scale = _weightScale[key]
  if (!scale) return ''
  if (value < 0.33) return scale[0]
  if (value > 0.66) return scale[2]
  return scale[1]
}

async function loadScoringSettings() {
  const res = await fetch(`${API}/api/settings`)
  if (!res.ok) return
  const data = await res.json()
  if (data.limits?.min_match_score !== undefined)
    scoringForm.min_match_score = data.limits.min_match_score
  if (data.scoring?.company_job_blend !== undefined)
    scoringForm.company_job_blend = data.scoring.company_job_blend
  if (data.scoring?.weights)
    Object.assign(scoringForm.weights, data.scoring.weights)
}

async function saveScoringSettings() {
  const res = await fetch(`${API}/api/settings`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      scoring: { company_job_blend: scoringForm.company_job_blend, weights: scoringForm.weights },
      limits: { min_match_score: scoringForm.min_match_score },
    }),
  })
  if (res.ok) {
    showToast('Scoring preferences saved', 'success')
  } else {
    showToast('Failed to save scoring preferences', 'error')
  }
}

// ------------------------------------------------------------------
// Init
// ------------------------------------------------------------------
onMounted(async () => {
  await loadProfile()
  await loadPortfolio()
  await loadResumeStructure()
  await loadScoringSettings()
})
</script>


<template>
  <div class="flex flex-col h-full overflow-y-auto bg-gray-950 text-gray-100">
    <Toast />

    <div class="max-w-2xl w-full mx-auto px-6 py-8">
      <!-- Page header -->
      <h1 class="text-2xl font-cyber font-bold text-cyber-cyan text-glow-cyan tracking-widest uppercase mb-6">Profile</h1>

      <!-- Tabs -->
      <div class="tab-bar">
        <button
          v-for="tab in [{ id: 'about', label: 'About' }, { id: 'portfolio', label: 'Portfolio' }, { id: 'resume', label: 'Resume' }, { id: 'scoring', label: 'Scoring' }]"
          :key="tab.id"
          @click="activeTab = tab.id as 'about' | 'portfolio' | 'resume' | 'scoring'"
          class="tab-btn"
          :class="activeTab === tab.id ? 'tab-btn--active' : ''"
        >{{ tab.label }}</button>
      </div>

      <!-- ============================================================ -->
      <!-- ABOUT TAB -->
      <!-- ============================================================ -->
      <div v-if="activeTab === 'about'" class="space-y-8">

        <!-- Role description -->
        <section>
          <h2 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-4">What are you looking for?</h2>
          <p class="text-xs text-gray-500 mb-3">Describe your ideal next role — seniority, remote preference, employment type, locations, tech stack, what you want to avoid. The more detail, the better the scoring.</p>
          <textarea
            v-model="roleDescription"
            rows="7"
            class="input w-full resize-y font-mono text-sm mb-3"
            placeholder="e.g. I'm a senior backend engineer with 8 years experience looking for remote-first or Cape Town-based roles. Open to permanent or outside-IR35 contract (6+ months). Prefer Python or Go, small team, real ownership — not enterprise ticket queues. Not interested in inside-IR35 or pure ops roles."
          />
          <div class="flex items-center gap-3 flex-wrap">
            <button
              @click="reviewDescription"
              :disabled="reviewState === 'loading' || !roleDescription.trim()"
              class="btn-primary text-sm"
            >
              {{ reviewState === 'loading' ? 'Reviewing…' : 'Review' }}
            </button>
            <button
              @click="generateSearchTerms"
              :disabled="!canGenerateSearchTerms"
              class="btn-primary text-sm"
              :style="!canGenerateSearchTerms ? 'opacity: 0.4; cursor: not-allowed;' : ''"
            >
              {{ searchTermState === 'loading' ? 'Generating…' : 'Generate Search Terms' }}
            </button>
            <span v-if="reviewState === 'error'" class="text-sm font-mono" style="color: #e040fb;">{{ reviewError }}</span>
            <span v-if="searchTermState === 'error'" class="text-sm font-mono" style="color: #e040fb;">{{ searchTermError }}</span>
            <span v-if="reviewState === 'done' && !hasMissing && searchTermState === 'done'" class="text-sm font-mono" style="color: #39ff14;">All good — ready to save</span>
            <span v-else-if="reviewState === 'done' && !hasMissing && searchTermState !== 'done'" class="text-sm font-mono" style="color: #ffab00;">Generate search terms to continue</span>
          </div>

          <!-- Derived fields panel -->
          <div
            v-if="reviewResult"
            class="mt-4 rounded border p-4"
            style="background: rgba(0,229,255,0.04); border-color: rgba(0,229,255,0.2);"
          >
            <h3 class="text-xs font-cyber uppercase tracking-widest mb-3" style="color: #00e5ff;">Extracted Preferences</h3>

            <div class="grid grid-cols-2 gap-x-6 gap-y-2 text-xs font-mono mb-3">
              <div v-if="reviewResult.extracted.remote_preference">
                <span class="text-gray-500">Remote</span>
                <span class="ml-2 text-gray-200">{{ reviewResult.extracted.remote_preference }}</span>
              </div>
              <div v-if="reviewResult.extracted.locations?.length">
                <span class="text-gray-500">Locations</span>
                <span class="ml-2 text-gray-200">{{ reviewResult.extracted.locations.join(', ') }}</span>
              </div>
              <div v-if="reviewResult.extracted.seniority">
                <span class="text-gray-500">Seniority</span>
                <span class="ml-2 text-gray-200">{{ reviewResult.extracted.seniority }}</span>
              </div>
              <div v-if="reviewResult.extracted.employment_types?.length">
                <span class="text-gray-500">Employment</span>
                <span class="ml-2 text-gray-200">{{ reviewResult.extracted.employment_types.join(', ') }}</span>
              </div>
              <div v-if="reviewResult.extracted.ir35_preference">
                <span class="text-gray-500">IR35</span>
                <span class="ml-2 text-gray-200">{{ reviewResult.extracted.ir35_preference }}</span>
              </div>
              <div v-if="reviewResult.extracted.salary_floor">
                <span class="text-gray-500">Salary floor</span>
                <span class="ml-2 text-gray-200">{{ reviewResult.extracted.salary_floor.toLocaleString() }}</span>
              </div>
              <div v-if="reviewResult.extracted.day_rate_min">
                <span class="text-gray-500">Day rate min</span>
                <span class="ml-2 text-gray-200">{{ reviewResult.extracted.day_rate_min.toLocaleString() }}</span>
              </div>
            </div>

            <!-- Ambiguous -->
            <div v-if="reviewResult.ambiguous?.length" class="mt-3 pt-3 border-t" style="border-color: rgba(0,229,255,0.1);">
              <p class="text-xs font-cyber uppercase tracking-widest text-gray-500 mb-2">Worth clarifying</p>
              <div v-for="item in reviewResult.ambiguous" :key="item.field" class="mb-2 text-xs text-gray-400">
                {{ item.question }}
                <span class="text-gray-600 ml-1">(inferred: {{ item.inferred }})</span>
              </div>
            </div>

            <!-- Missing -->
            <div
              v-if="reviewResult.missing?.length"
              class="mt-3 pt-3 border-t"
              style="border-color: rgba(224,64,251,0.2);"
            >
              <p class="text-xs font-cyber uppercase tracking-widest mb-3" style="color: #e040fb;">Missing Information</p>
              <p class="text-xs text-gray-500 mb-3">Edit your description above to address these, then click Review again.</p>
              <div v-for="item in reviewResult.missing" :key="item.field" class="mb-2 flex gap-2 items-start">
                <span class="shrink-0 mt-0.5" style="color: #e040fb;">▸</span>
                <span class="text-xs text-gray-300">{{ item.question }}</span>
              </div>
            </div>
          </div>
        </section>

        <!-- Skills — display only, sourced from CV extraction + description review -->
        <section v-if="(profileForm.skills as string[]).length">
          <h2 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">Skills</h2>
          <p class="text-xs text-gray-600 mb-2">Extracted from your CV and description. Used by LLM fit scoring and CV tailoring.</p>
          <div class="flex flex-wrap gap-1">
            <span
              v-for="tag in (profileForm.skills as string[])"
              :key="tag"
              class="px-2 py-0.5 text-xs rounded font-mono"
              style="background: rgba(57,255,20,0.07); color: #39ff14; border: 1px solid rgba(57,255,20,0.25);"
            >{{ tag }}</span>
          </div>
        </section>

        <!-- Search Terms — generated from description + resume + portfolio -->
        <section v-if="(profileForm.roles as string[]).length">
          <h2 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">Search Terms</h2>
          <p class="text-xs text-gray-600 mb-2">These job titles will be used to search job boards. Click &times; to remove, or add your own below.</p>
          <div class="flex flex-wrap gap-1 mb-3">
            <span
              v-for="(term, idx) in (profileForm.roles as string[])"
              :key="term"
              class="px-2 py-0.5 text-xs rounded font-mono inline-flex items-center gap-1"
              style="background: rgba(0,229,255,0.07); color: #00e5ff; border: 1px solid rgba(0,229,255,0.25);"
            >
              {{ term }}
              <button
                @click="(profileForm.roles as string[]).splice(idx, 1)"
                class="hover:text-white ml-0.5 text-xs leading-none"
                style="color: rgba(0,229,255,0.5);"
              >&times;</button>
            </span>
          </div>
          <div class="flex gap-2">
            <input
              v-model="newSearchTerm"
              @keydown.enter.prevent="addSearchTerm"
              class="input text-xs flex-1"
              placeholder="Add a search term…"
            />
            <button @click="addSearchTerm" class="btn-primary text-xs px-3" :disabled="!newSearchTerm.trim()">Add</button>
          </div>
        </section>

        <button
          @click="saveProfile"
          :disabled="saveBlocked"
          class="btn-primary w-full"
          :style="saveBlocked ? 'opacity: 0.4; cursor: not-allowed;' : ''"
        >Save Profile</button>
        <p v-if="hasMissing" class="text-xs text-center mt-2" style="color: #e040fb;">
          Address the missing information above before saving.
        </p>
        <p v-else-if="reviewState === 'done' && !hasMissing && searchTermState !== 'done'" class="text-xs text-center mt-2" style="color: #e040fb;">
          Generate search terms before saving.
        </p>
        <p v-else-if="saveBlocked" class="text-xs text-center mt-2" style="color: #e040fb;">
          Review your description before saving.
        </p>
      </div>

      <!-- ============================================================ -->
      <!-- PORTFOLIO TAB -->
      <!-- ============================================================ -->
      <div v-if="activeTab === 'portfolio'" class="space-y-8">

        <!-- Links -->
        <section>
          <h2 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-4">Links</h2>
          <div class="space-y-3 mb-4">
            <div>
              <label class="block text-xs text-gray-400 mb-1">LinkedIn URL</label>
              <input v-model="profileForm.linkedin_url" class="input w-full" placeholder="https://linkedin.com/in/…" />
            </div>
            <div>
              <label class="block text-xs text-gray-400 mb-1">Git Profile URL</label>
              <input v-model="profileForm.github_url" class="input w-full" placeholder="https://github.com/… or gitlab.com/…" />
            </div>
            <div>
              <label class="block text-xs text-gray-400 mb-1">Portfolio URL</label>
              <input v-model="profileForm.portfolio_url" class="input w-full" placeholder="https://…" />
            </div>
          </div>
          <button @click="saveProfile" class="btn-primary text-sm">Save &amp; Import from GitLab</button>
          <p class="text-xs text-gray-600 mt-2">If a GitLab namespace URL is set above, saving will automatically import all public projects.</p>
        </section>

        <!-- Portfolio items -->
        <div>
        <div class="flex justify-between items-center mb-6">
          <p class="text-sm text-gray-400">{{ portfolioItems.length }} item{{ portfolioItems.length !== 1 ? 's' : '' }}</p>
          <button @click="startAdd(); onEditItemChange()" class="btn-primary text-sm">+ Add Item</button>
        </div>

        <!-- Card list -->
        <div class="space-y-3 mb-6">
          <template
            v-for="(item, index) in portfolioItems"
            :key="item.id"
          >
            <!-- Card -->
            <div
              draggable="true"
              @dragstart="onDragStart(index, $event)"
              @dragover="onDragOver"
              @drop="onDrop(index)"
              class="bg-gray-900 border border-cyan-900/40 rounded p-4 cursor-grab active:cursor-grabbing transition-all"
              :class="{ 'opacity-50': dragSrcIndex === index, 'border-cyber-cyan/50 glow-cyan-sm': editingItem && (editingItem as any).id === item.id }"
            >
              <!-- README expanded view -->
              <div
                v-if="readmeExpandedId === item.id && item.readme"
                class="mb-3 rounded p-3 text-xs font-mono text-gray-400 whitespace-pre-wrap overflow-auto max-h-64"
                style="background: rgba(0,0,0,0.35); border: 1px solid rgba(0,229,255,0.12);"
              >{{ item.readme }}</div>

              <div class="flex items-start justify-between gap-3">
                <div class="flex-1 min-w-0">
                  <div class="flex items-center gap-2 flex-wrap mb-1">
                    <a
                      v-if="item.url"
                      :href="item.url"
                      target="_blank"
                      rel="noopener noreferrer"
                      class="font-cyber font-medium text-gray-100 hover:text-cyber-cyan transition-colors"
                      @click.stop
                    >{{ item.title }} ↗</a>
                    <span v-else class="font-medium text-white">{{ item.title }}</span>
                    <span v-if="item.role" class="text-gray-400 text-sm">· {{ item.role }}</span>
                    <span v-if="formatDateRange(item)" class="text-gray-500 text-xs">{{ formatDateRange(item) }}</span>
                  </div>
                  <div class="flex flex-wrap gap-1 mb-2">
                    <span
                      v-for="tech in (item.tech_stack ?? []).slice(0, 8)"
                      :key="tech"
                      class="px-1.5 py-0.5 bg-gray-800 text-gray-300 text-xs rounded"
                    >{{ tech }}</span>
                    <span v-if="(item.tech_stack ?? []).length > 8" class="text-gray-500 text-xs">+{{ (item.tech_stack ?? []).length - 8 }}</span>
                  </div>
                  <p v-if="item.description" class="text-gray-400 text-xs mt-1 line-clamp-2">{{ item.description }}</p>
                  <!-- README expand toggle -->
                  <button
                    v-if="item.readme"
                    @click.stop="toggleReadme(item.id)"
                    class="mt-1 text-xs font-mono transition-colors"
                    style="color: rgba(0,229,255,0.5);"
                    :style="readmeExpandedId === item.id ? 'color: #00e5ff;' : ''"
                  >{{ readmeExpandedId === item.id ? '▴ hide readme' : '▾ readme' }}</button>
                </div>
                <div class="flex gap-2 shrink-0 items-center">
                  <button
                    @click.stop="toggleFavorite(item)"
                    class="text-sm leading-none"
                    :class="item.favorite ? 'text-yellow-400 hover:text-yellow-300' : 'text-gray-600 hover:text-gray-400'"
                    :title="item.favorite ? 'Remove from favourites' : 'Mark as favourite'"
                  >{{ item.favorite ? '★' : '☆' }}</button>
                  <button @click="startEdit(item); onEditItemChange()" class="text-xs text-cyber-cyan hover:text-white font-cyber tracking-wide transition-colors">Edit</button>
                  <template v-if="deleteConfirmId === item.id">
                    <button @click="doDelete(item.id)" class="text-xs text-red-400 hover:text-red-300">Confirm</button>
                    <button @click="cancelDelete" class="text-xs text-gray-500 hover:text-gray-300">Cancel</button>
                  </template>
                  <button v-else @click="confirmDelete(item.id)" class="text-xs text-gray-500 hover:text-red-400">Delete</button>
                </div>
              </div>
            </div>

            <!-- Inline edit panel — shown directly below the item being edited -->
            <template v-if="editingItem">
            <div
              v-if="(editingItem as any).id === item.id"
              class="bg-gray-900 border border-cyber-cyan/50 rounded p-6 space-y-4 glow-cyan-sm"
            >
          <h3 class="text-sm font-semibold text-white">{{ (editingItem as any).id ? 'Edit Item' : 'New Item' }}</h3>

          <div class="grid grid-cols-2 gap-4">
            <div>
              <label class="block text-xs text-gray-400 mb-1">Title *</label>
              <input v-model="editingItem.title" class="input w-full" placeholder="Job Search Agent" />
            </div>
            <div>
              <label class="block text-xs text-gray-400 mb-1">Role</label>
              <input v-model="editingItem.role" class="input w-full" placeholder="Lead Engineer" />
            </div>
          </div>

          <div>
            <label class="block text-xs text-gray-400 mb-1">URL</label>
            <input v-model="editingItem.url" class="input w-full" placeholder="https://gitlab.com/…" />
          </div>

          <div class="grid grid-cols-3 gap-4 items-end">
            <div>
              <label class="block text-xs text-gray-400 mb-1">Start Date</label>
              <input v-model="editingItem.start_date" class="input w-full" placeholder="2023-04" />
            </div>
            <div>
              <label class="block text-xs text-gray-400 mb-1">End Date</label>
              <input v-model="editingItem.end_date" class="input w-full" placeholder="2024-01" :disabled="(editingItem as any).ongoing" />
            </div>
            <label class="flex items-center gap-2 text-sm cursor-pointer select-none pb-1">
              <input type="checkbox" :checked="!(editingItem as any).end_date" @change="(e) => { if ((e.target as HTMLInputElement).checked) editingItem!.end_date = null; }" class="rounded border-gray-600 bg-gray-800 text-indigo-500" />
              <span class="text-gray-300">Ongoing</span>
            </label>
          </div>

          <div>
            <label class="block text-xs text-gray-400 mb-1">Tech Stack</label>
            <div class="flex flex-wrap gap-1 mb-2">
              <span
                v-for="(tag, i) in editingItem.tech_stack ?? []"
                :key="i"
                class="inline-flex items-center gap-1 px-2 py-0.5 bg-gray-800 text-gray-300 border border-gray-700 text-xs rounded font-mono"
              >
                {{ tag }}
                <button @click="removePortfolioTag(i)" class="hover:text-white">&times;</button>
              </span>
            </div>
            <input
              v-model="portfolioTechInput"
              class="input w-full"
              placeholder="Python, React… press Enter to add"
              @keydown.enter.prevent="addPortfolioTag"
            />
          </div>

          <div>
            <label class="block text-xs text-gray-400 mb-1">CV Description</label>
            <textarea v-model="editingItem.description" rows="2" class="input w-full resize-y" placeholder="1-2 sentence plain-text description for the CV…"></textarea>
            <p class="text-xs text-gray-600 mt-1">Shown on the CV. Generated automatically from the README if left blank.</p>
          </div>

          <details class="group">
            <summary class="text-xs text-gray-500 cursor-pointer select-none hover:text-gray-300 transition-colors list-none flex items-center gap-1">
              <span class="group-open:hidden">▾</span><span class="hidden group-open:inline">▴</span>
              <span>README / full description</span>
            </summary>
            <div class="mt-2">
              <textarea v-model="(editingItem as any).readme" rows="8" class="input w-full resize-y font-mono text-xs" placeholder="Full README content (used to generate CV description and extract tech stack)…"></textarea>
            </div>
          </details>

          <div class="flex gap-3 justify-end">
            <button @click="cancelEdit" class="btn-secondary text-sm">Cancel</button>
            <button @click="savePortfolioItem" class="btn-primary text-sm" :disabled="!editingItem.title">Save</button>
          </div>
            </div><!-- end per-item edit panel -->
            </template><!-- end editingItem guard -->
          </template><!-- end v-for -->
          <p v-if="!portfolioItems.length" class="text-sm text-gray-600 py-8 text-center">No portfolio items yet. Click "+ Add Item" to get started.</p>
        </div><!-- end card list -->

        <!-- "Add Item" edit panel — shown at the bottom when creating a new item -->
        <template v-if="editingItem">
        <div v-if="!(editingItem as any).id" class="bg-gray-900 border border-cyber-cyan/50 rounded p-6 space-y-4 glow-cyan-sm">
          <h3 class="text-sm font-semibold text-white">New Item</h3>

          <div class="grid grid-cols-2 gap-4">
            <div>
              <label class="block text-xs text-gray-400 mb-1">Title *</label>
              <input v-model="editingItem.title" class="input w-full" placeholder="Job Search Agent" />
            </div>
            <div>
              <label class="block text-xs text-gray-400 mb-1">Role</label>
              <input v-model="editingItem.role" class="input w-full" placeholder="Lead Engineer" />
            </div>
          </div>

          <div>
            <label class="block text-xs text-gray-400 mb-1">URL</label>
            <input v-model="editingItem.url" class="input w-full" placeholder="https://gitlab.com/…" />
          </div>

          <div class="grid grid-cols-3 gap-4 items-end">
            <div>
              <label class="block text-xs text-gray-400 mb-1">Start Date</label>
              <input v-model="editingItem.start_date" class="input w-full" placeholder="2023-04" />
            </div>
            <div>
              <label class="block text-xs text-gray-400 mb-1">End Date</label>
              <input v-model="editingItem.end_date" class="input w-full" placeholder="2024-01" :disabled="(editingItem as any).ongoing" />
            </div>
            <label class="flex items-center gap-2 text-sm cursor-pointer select-none pb-1">
              <input type="checkbox" :checked="!(editingItem as any).end_date" @change="(e) => { if ((e.target as HTMLInputElement).checked) editingItem!.end_date = null; }" class="rounded border-gray-600 bg-gray-800 text-indigo-500" />
              <span class="text-gray-300">Ongoing</span>
            </label>
          </div>

          <div>
            <label class="block text-xs text-gray-400 mb-1">Tech Stack</label>
            <div class="flex flex-wrap gap-1 mb-2">
              <span
                v-for="(tag, i) in editingItem.tech_stack ?? []"
                :key="i"
                class="inline-flex items-center gap-1 px-2 py-0.5 bg-gray-800 text-gray-300 border border-gray-700 text-xs rounded font-mono"
              >
                {{ tag }}
                <button @click="removePortfolioTag(i)" class="hover:text-white">&times;</button>
              </span>
            </div>
            <input
              v-model="portfolioTechInput"
              class="input w-full"
              placeholder="Python, React… press Enter to add"
              @keydown.enter.prevent="addPortfolioTag"
            />
          </div>

          <div>
            <label class="block text-xs text-gray-400 mb-1">CV Description</label>
            <textarea v-model="editingItem.description" rows="2" class="input w-full resize-y" placeholder="1-2 sentence plain-text description for the CV…"></textarea>
            <p class="text-xs text-gray-600 mt-1">Shown on the CV. Generated automatically from the README if left blank.</p>
          </div>

          <details class="group">
            <summary class="text-xs text-gray-500 cursor-pointer select-none hover:text-gray-300 transition-colors list-none flex items-center gap-1">
              <span class="group-open:hidden">▾</span><span class="hidden group-open:inline">▴</span>
              <span>README / full description</span>
            </summary>
            <div class="mt-2">
              <textarea v-model="(editingItem as any).readme" rows="8" class="input w-full resize-y font-mono text-xs" placeholder="Full README content (used to generate CV description and extract tech stack)…"></textarea>
            </div>
          </details>

          <div class="flex gap-3 justify-end">
            <button @click="cancelEdit" class="btn-secondary text-sm">Cancel</button>
            <button @click="savePortfolioItem" class="btn-primary text-sm" :disabled="!editingItem.title">Save</button>
          </div>
        </div><!-- end add-item panel -->
        </template><!-- end editingItem guard -->
        </div><!-- end portfolio items -->
      </div><!-- end portfolio tab -->

      <!-- ============================================================ -->
      <!-- RESUME TAB -->
      <!-- ============================================================ -->
      <div v-if="activeTab === 'resume'" class="space-y-8">

        <!-- Files + email -->
        <section>
          <h2 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-4">Files</h2>
          <div class="space-y-3 mb-4">
            <div>
              <label class="block text-xs text-gray-400 mb-1">Email <span class="text-gray-600">(used for job inbox + application tracking)</span></label>
              <input v-model="profileForm.email" type="email" class="input w-full" placeholder="you@example.com" />
              <p v-if="profileErrors.email" class="text-red-400 text-xs mt-1">{{ profileErrors.email }}</p>
            </div>
            <div>
              <label class="block text-xs text-gray-400 mb-1">Resume PDF</label>
              <div class="flex gap-2">
                <input v-model="profileForm.resume_path" class="input flex-1" placeholder="/home/user/resume.pdf" />
                <button @click="browseResume" class="btn-secondary text-sm">Browse</button>
                <button
                  @click="extractResume"
                  :disabled="!profileForm.resume_path || extracting"
                  class="btn-secondary text-sm whitespace-nowrap"
                  title="Extract structured data from the PDF via LLM"
                >{{ extracting ? 'Extracting…' : 'Extract' }}</button>
              </div>
              <input id="resume-file-input" type="file" accept=".pdf" class="hidden" @change="onResumeSelected" />
              <p class="text-xs text-gray-600 mt-1">After setting the path, click Extract to parse experience &amp; education for the tailored CV.</p>
            </div>
            <div>
              <label class="block text-xs text-gray-400 mb-1">Photo <span class="text-gray-600">(headshot — embedded in tailored CV)</span></label>
              <div class="flex gap-2">
                <input v-model="profileForm.photo_path" class="input flex-1" placeholder="/home/user/.envoy/photo.jpg" />
                <button @click="browsePhoto" class="btn-secondary text-sm">Browse</button>
              </div>
              <input id="photo-file-input" type="file" accept="image/*" class="hidden" @change="onPhotoSelected" />
            </div>
          </div>
          <button @click="saveProfile" class="btn-primary text-sm">Save</button>
        </section>

        <!-- Extracted resume data -->
        <!-- Empty state -->
        <div v-if="!resumeStructure && !resumeLoadError" class="py-12 text-center">
          <p class="text-gray-500 text-sm mb-3">No extracted resume data yet.</p>
          <p class="text-gray-600 text-xs">Set your Resume PDF path above and click <strong class="text-gray-400">Extract</strong>.</p>
        </div>

        <div v-if="resumeLoadError" class="py-8 text-center text-red-400 text-sm">{{ resumeLoadError }}</div>

        <template v-if="resumeStructure">

          <!-- Header: name, title, contact -->
          <section>
            <h2 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-4">Header</h2>
            <div class="grid grid-cols-2 gap-x-8 gap-y-2 text-sm">
              <div><span class="text-gray-500 text-xs">Name</span><p class="text-gray-100 mt-0.5">{{ resumeStructure.name }}</p></div>
              <div><span class="text-gray-500 text-xs">Title</span><p class="text-gray-100 mt-0.5">{{ resumeStructure.title }}</p></div>
              <div><span class="text-gray-500 text-xs">Email</span><p class="text-gray-300 mt-0.5">{{ resumeStructure.email }}</p></div>
              <div><span class="text-gray-500 text-xs">Phone</span><p class="text-gray-300 mt-0.5">{{ resumeStructure.phone ?? '—' }}</p></div>
              <div><span class="text-gray-500 text-xs">Location</span><p class="text-gray-300 mt-0.5">{{ resumeStructure.location ?? '—' }}</p></div>
              <div><span class="text-gray-500 text-xs">Portfolio URL</span><p class="text-gray-300 mt-0.5 break-all">{{ resumeStructure.portfolio_url ?? '—' }}</p></div>
            </div>
          </section>

          <!-- Summary -->
          <section>
            <h2 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">Summary</h2>
            <p class="text-sm text-gray-300 leading-relaxed">{{ resumeStructure.summary }}</p>
          </section>

          <!-- Experience -->
          <section v-if="resumeStructure.experience?.length">
            <h2 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-4">
              Experience <span class="text-gray-700 font-normal normal-case tracking-normal">({{ resumeStructure.experience.length }})</span>
            </h2>
            <div class="space-y-5">
              <div v-for="(entry, i) in resumeStructure.experience" :key="i" class="bg-gray-900 border border-cyan-900/40 rounded p-4">
                <div class="flex items-baseline justify-between gap-4 mb-1">
                  <span class="font-semibold text-white text-sm">{{ entry.company }} · {{ entry.role }}</span>
                  <span class="text-xs text-gray-500 whitespace-nowrap shrink-0">
                    {{ entry.start }}{{ entry.end ? ` – ${entry.end}` : ' – Present' }}
                  </span>
                </div>
                <p v-if="entry.context" class="text-xs text-gray-500 italic mb-2">{{ entry.context }}</p>
                <ul class="space-y-1">
                  <li v-for="(bullet, j) in entry.bullets" :key="j" class="text-xs text-gray-400 flex gap-2">
                    <span class="text-gray-600 shrink-0">•</span>
                    <span>{{ bullet }}</span>
                  </li>
                </ul>
              </div>
            </div>
          </section>

          <!-- Education -->
          <section v-if="resumeStructure.education?.length">
            <h2 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-4">
              Education <span class="text-gray-700 font-normal normal-case tracking-normal">({{ resumeStructure.education.length }})</span>
            </h2>
            <div class="space-y-3">
              <div v-for="(edu, i) in resumeStructure.education" :key="i" class="bg-gray-900 border border-cyan-900/40 rounded p-4">
                <p class="font-semibold text-white text-sm">{{ edu.degree }}</p>
                <p class="text-sm text-gray-400">{{ edu.institution }}</p>
                <p v-if="edu.year" class="text-xs text-gray-600 mt-0.5">{{ edu.year }}</p>
              </div>
            </div>
          </section>

          <div v-if="!resumeStructure.experience?.length && !resumeStructure.education?.length" class="text-sm text-gray-600">
            No experience or education entries were extracted.
          </div>

        </template>
      </div><!-- end resume tab -->

      <!-- ============================================================ -->
      <!-- SCORING TAB -->
      <!-- ============================================================ -->
      <div v-if="activeTab === 'scoring'" class="space-y-8">
        <p class="text-xs text-gray-500">
          Adjust how much each signal matters when ranking jobs. These express your priorities — what you care about in a role and a company.
        </p>

        <!-- Min match score -->
        <div>
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">Application Threshold</h3>
          <div class="flex items-center gap-4 mb-1">
            <label class="w-28 text-sm text-gray-300 font-cyber tracking-wide">Min score to apply</label>
            <input
              type="range" min="0" max="1" step="0.05"
              :value="scoringForm.min_match_score"
              @input="scoringForm.min_match_score = parseFloat(($event.target as HTMLInputElement).value)"
              class="flex-1 accent-cyber-cyan"
            />
            <span class="w-10 text-right text-sm text-cyber-cyan font-mono">{{ scoringForm.min_match_score.toFixed(2) }}</span>
          </div>
          <p class="text-xs text-gray-600 ml-32 font-mono">Jobs scoring below this threshold are skipped</p>
        </div>

        <!-- Company signals -->
        <div>
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">Company Signals</h3>
          <div v-for="key in companyWeightKeys" :key="key" class="flex items-center gap-4 mb-3">
            <label class="w-28 text-sm text-gray-300 capitalize font-cyber tracking-wide">{{ key }}</label>
            <input
              type="range" min="0" max="1" step="0.05"
              :value="scoringForm.weights[key]"
              @input="scoringForm.weights[key] = parseFloat(($event.target as HTMLInputElement).value)"
              class="flex-1 accent-cyber-cyan"
            />
            <span class="w-28 text-xs text-cyber-cyan font-mono text-right">{{ weightHint(key, scoringForm.weights[key] ?? 0) }}</span>
          </div>
        </div>

        <!-- Job signals -->
        <div>
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">Job Signals</h3>
          <div v-for="key in jobWeightKeys" :key="key" class="flex items-center gap-4 mb-3">
            <label class="w-28 text-sm text-gray-300 capitalize font-cyber tracking-wide">{{ key }}</label>
            <input
              type="range" min="0" max="1" step="0.05"
              :value="scoringForm.weights[key]"
              @input="scoringForm.weights[key] = parseFloat(($event.target as HTMLInputElement).value)"
              class="flex-1 accent-cyber-cyan"
            />
            <span class="w-28 text-xs text-cyber-cyan font-mono text-right">{{ weightHint(key, scoringForm.weights[key] ?? 0) }}</span>
          </div>
        </div>

        <!-- Contract signals -->
        <div>
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">Contract Signals</h3>
          <div v-for="key in contractWeightKeys" :key="key" class="flex items-center gap-4 mb-3">
            <label class="w-28 text-sm text-gray-300 font-cyber tracking-wide">{{ contractWeightLabels[key] }}</label>
            <input
              type="range" min="0" max="1" step="0.05"
              :value="scoringForm.weights[key]"
              @input="scoringForm.weights[key] = parseFloat(($event.target as HTMLInputElement).value)"
              class="flex-1 accent-cyber-cyan"
            />
            <span class="w-28 text-xs text-cyber-cyan font-mono text-right">{{ weightHint(key, scoringForm.weights[key] ?? 0) }}</span>
          </div>
        </div>

        <!-- LLM profile score blend -->
        <div>
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">LLM Score — Skill Fit vs Interview Probability</h3>
          <div class="flex items-center gap-4 mb-1">
            <span class="text-xs text-gray-500 w-28 font-cyber tracking-wide">Skill fit first</span>
            <input
              type="range" min="0" max="1" step="0.05"
              :value="scoringForm.weights.interview_weight"
              @input="scoringForm.weights.interview_weight = parseFloat(($event.target as HTMLInputElement).value)"
              class="flex-1 accent-cyber-cyan"
            />
            <span class="text-xs text-gray-500 w-28 text-right font-cyber tracking-wide">Shortlist prob first</span>
          </div>
          <p class="text-xs text-gray-600 ml-32 font-mono">
            {{ Math.round((1 - scoringForm.weights.interview_weight) * 100) }}% skill fit
            + {{ Math.round(scoringForm.weights.interview_weight * 100) }}% interview probability.
            Default 30 / 70.
          </p>
        </div>

        <!-- Blend -->
        <div>
          <h3 class="text-xs font-cyber font-semibold uppercase tracking-widest text-gray-500 mb-3">Company quality vs Role fit</h3>
          <div class="flex items-center gap-4 mb-1">
            <span class="text-xs text-gray-500 w-28 font-cyber tracking-wide">Role fit first</span>
            <input
              type="range" min="0" max="1" step="0.05"
              :value="scoringForm.company_job_blend"
              @input="scoringForm.company_job_blend = parseFloat(($event.target as HTMLInputElement).value)"
              class="flex-1 accent-cyber-cyan"
            />
            <span class="text-xs text-gray-500 w-28 text-right font-cyber tracking-wide">Company first</span>
          </div>
          <p class="text-xs text-gray-600 ml-32 font-mono">
            {{ Math.round((1 - scoringForm.company_job_blend) * 100) }}% role fit
            + {{ Math.round(scoringForm.company_job_blend * 100) }}% company quality.
            Default 50 / 50.
          </p>
        </div>

        <button @click="saveScoringSettings" class="btn-primary w-full">Save Scoring Preferences</button>
      </div><!-- end scoring tab -->

    </div><!-- end max-w-3xl -->
  </div><!-- end root -->

  <!-- Onboarding modal — shown when profile is blank -->
  <Teleport to="body">
    <Transition name="modal-backdrop">
      <div
        v-if="showOnboardingModal"
        class="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm px-4"
      >
        <Transition name="modal-card">
          <div
            v-if="showOnboardingModal"
            class="w-full max-w-md bg-gray-900 border border-cyber-cyan/50 rounded shadow-2xl overflow-hidden glow-cyan-sm"
          >
            <!-- Header -->
            <div class="px-6 pt-6 pb-4 border-b border-cyan-900/40">
              <div class="flex items-center gap-3 mb-1">
                <span class="text-2xl">📄</span>
                <h2 class="text-lg font-semibold text-white">Welcome — set up your profile</h2>
              </div>
              <p class="text-sm text-gray-400 ml-9">
                Your profile is empty. Point to your CV and we'll extract your details automatically.
              </p>
            </div>

            <!-- Body -->
            <div class="px-6 py-5 space-y-4">
              <div>
                <label class="block text-xs font-medium text-gray-400 mb-1.5">Resume PDF path</label>
                <div class="flex gap-2">
                  <input
                    v-model="onboardingPath"
                    class="input flex-1"
                    placeholder="/home/you/resume.pdf"
                    @keyup.enter="onboardingExtract"
                  />
                  <button class="btn-secondary shrink-0" @click="browseOnboardingResume">Browse</button>
                </div>
                <input
                  id="onboarding-file-input"
                  type="file"
                  accept=".pdf"
                  class="hidden"
                  @change="onOnboardingFileSelected"
                />
              </div>

              <p v-if="onboardingError" class="text-red-400 text-xs">{{ onboardingError }}</p>

              <p class="text-xs text-gray-500">
                Name, email, phone, location, work history, and education will be pre-filled.
                You can edit everything afterwards.
              </p>
            </div>

            <!-- Footer -->
            <div class="px-6 pb-6 flex items-center justify-between gap-3">
              <button
                class="text-xs text-gray-500 hover:text-gray-300 transition-colors"
                @click="showOnboardingModal = false"
              >
                Skip — fill in manually
              </button>
              <button
                class="btn-primary"
                :disabled="!onboardingPath || onboardingExtracting"
                @click="onboardingExtract"
              >
                {{ onboardingExtracting ? 'Extracting…' : 'Extract & populate' }}
              </button>
            </div>
          </div>
        </Transition>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
/* ------------------------------------------------------------------ */
/* Tab bar                                                             */
/* ------------------------------------------------------------------ */
.tab-bar {
  display: flex;
  gap: 0;
  border-bottom: 1px solid rgba(0, 229, 255, 0.15);
  margin-bottom: 2rem;
}
.tab-btn {
  padding: 0.5rem 1.25rem;
  font-family: 'Rajdhani', sans-serif;
  font-size: 0.8rem;
  font-weight: 600;
  letter-spacing: 0.1em;
  text-transform: uppercase;
  color: #6b7280;
  background: none;
  border: none;
  border-bottom: 2px solid transparent;
  cursor: pointer;
  transition: color 0.15s ease, border-color 0.15s ease;
  margin-bottom: -1px;
}
.tab-btn:hover { color: #9ca3af; }
.tab-btn--active {
  color: #00e5ff;
  border-bottom-color: #00e5ff;
}

.input {
  background-color: #07070f;
  border: 1px solid rgba(8, 145, 178, 0.4);
  border-radius: 0.25rem;
  padding: 0.375rem 0.75rem;
  font-size: 0.875rem;
  color: #f3f4f6;
  font-family: 'Share Tech Mono', ui-monospace, monospace;
}
.input::placeholder { color: #374151; }
.input:focus {
  outline: none;
  border-color: #00e5ff;
  box-shadow: 0 0 0 1px #00e5ff;
}
.btn-primary {
  padding: 0.5rem 1rem;
  background-color: rgba(22, 78, 99, 0.3);
  border: 1px solid rgba(0, 229, 255, 0.6);
  color: #00e5ff;
  font-size: 0.875rem;
  font-family: 'Rajdhani', sans-serif;
  font-weight: 600;
  letter-spacing: 0.1em;
  text-transform: uppercase;
  border-radius: 0.25rem;
  transition: all 0.15s ease;
  box-shadow: 0 0 4px rgba(0, 229, 255, 0.3);
}
.btn-primary:hover { background-color: rgba(22, 78, 99, 0.5); }
.btn-primary:disabled { opacity: 0.4; cursor: not-allowed; }
.btn-secondary {
  padding: 0.375rem 1rem;
  background-color: #1f2937;
  border: 1px solid #374151;
  color: #d1d5db;
  font-size: 0.875rem;
  font-family: 'Rajdhani', sans-serif;
  letter-spacing: 0.05em;
  border-radius: 0.25rem;
  transition: colors 0.15s ease;
}
.btn-secondary:hover { background-color: #374151; }

/* Onboarding modal transitions */
.modal-backdrop-enter-active,
.modal-backdrop-leave-active {
  transition: opacity 0.2s ease;
}
.modal-backdrop-enter-from,
.modal-backdrop-leave-to {
  opacity: 0;
}
.modal-card-enter-active {
  transition: opacity 0.2s ease, transform 0.2s ease;
}
.modal-card-leave-active {
  transition: opacity 0.15s ease, transform 0.15s ease;
}
.modal-card-enter-from,
.modal-card-leave-to {
  opacity: 0;
  transform: translateY(-12px) scale(0.97);
}
</style>
