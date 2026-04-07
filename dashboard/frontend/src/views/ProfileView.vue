<script setup lang="ts">
import { ref, reactive, onMounted } from 'vue'
import Toast from '../components/Toast.vue'
import { useToast } from '../composables/useToast'
import type { CandidateProfile, PortfolioItem } from '../types'

const API = 'http://localhost:8000'

// ------------------------------------------------------------------
// Tab state
// ------------------------------------------------------------------
const activeTab = ref<'about' | 'portfolio' | 'resume'>('about')

// ------------------------------------------------------------------
// Toast
// ------------------------------------------------------------------
const { show: showToast } = useToast()

// ------------------------------------------------------------------
// About tab — profile form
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
const eeoOpen = ref(false)
const unemployed = ref(false)

function removeTag(list: string[], index: number) {
  list.splice(index, 1)
}

const workAuthInput = ref('')
const rolesInput = ref('')
const prefLocInput = ref('')
const skillsInput = ref('')
const languagesInput = ref('')
const ethnicityInput = ref('')

function addWorkAuthTag() {
  const val = workAuthInput.value.trim()
  if (val && !profileForm.work_authorizations.includes(val)) profileForm.work_authorizations.push(val)
  workAuthInput.value = ''
}
function addRolesTag() {
  const val = rolesInput.value.trim()
  if (val && !profileForm.roles.includes(val)) profileForm.roles.push(val)
  rolesInput.value = ''
}
function addPrefLocTag() {
  const val = prefLocInput.value.trim()
  if (val && !profileForm.locations.includes(val)) profileForm.locations.push(val)
  prefLocInput.value = ''
}
function addSkillsTag() {
  const val = skillsInput.value.trim()
  if (val && !(profileForm.skills as string[]).includes(val)) (profileForm.skills as string[]).push(val)
  skillsInput.value = ''
}
function addLanguagesTag() {
  const val = languagesInput.value.trim()
  if (val && !(profileForm.languages as string[]).includes(val)) (profileForm.languages as string[]).push(val)
  languagesInput.value = ''
}
function addEthnicityTag() {
  const val = ethnicityInput.value.trim()
  const list = profileForm.ethnicity as string[]
  if (val && !list.includes(val)) list.push(val)
  ethnicityInput.value = ''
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
  unemployed.value = data.currently_employed === false ? true : !data.current_company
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
function onResumeSelected(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0]
  if (!file) return
  profileForm.resume_path = (file as any).path ?? file.name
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
  for (const k of ['end_date', 'url', 'role', 'description', 'start_date']) {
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
// Init
// ------------------------------------------------------------------
onMounted(async () => {
  await loadProfile()
  await loadPortfolio()
  await loadResumeStructure()
})
</script>


<template>
  <div class="flex flex-col h-full overflow-y-auto bg-gray-950 text-gray-100">
    <Toast />

    <div class="max-w-3xl w-full mx-auto px-6 py-8">
      <!-- Page header -->
      <h1 class="text-xl font-semibold text-white mb-6">Profile</h1>

      <!-- Tabs -->
      <div class="flex gap-1 mb-8 border-b border-gray-800">
        <button
          v-for="tab in [{ id: 'about', label: 'About' }, { id: 'portfolio', label: 'Portfolio' }, { id: 'resume', label: 'Extracted Resume' }]"
          :key="tab.id"
          @click="activeTab = tab.id as 'about' | 'portfolio' | 'resume'"
          class="px-4 py-2 text-sm font-medium transition-colors border-b-2 -mb-px"
          :class="activeTab === tab.id
            ? 'border-indigo-500 text-white'
            : 'border-transparent text-gray-400 hover:text-gray-200'"
        >
          {{ tab.label }}
        </button>
      </div>

      <!-- ============================================================ -->
      <!-- ABOUT TAB -->
      <!-- ============================================================ -->
      <div v-if="activeTab === 'about'" class="space-y-8">

        <!-- Identity -->
        <section>
          <h2 class="text-xs font-semibold uppercase tracking-wider text-gray-500 mb-4">Identity</h2>
          <div class="grid grid-cols-3 gap-4 mb-4">
            <div>
              <label class="block text-xs text-gray-400 mb-1">First Name *</label>
              <input v-model="profileForm.first_name" class="input w-full" placeholder="Jane" />
              <p v-if="profileErrors.first_name" class="text-red-400 text-xs mt-1">{{ profileErrors.first_name }}</p>
            </div>
            <div>
              <label class="block text-xs text-gray-400 mb-1">Last Name *</label>
              <input v-model="profileForm.last_name" class="input w-full" placeholder="Doe" />
              <p v-if="profileErrors.last_name" class="text-red-400 text-xs mt-1">{{ profileErrors.last_name }}</p>
            </div>
            <div>
              <label class="block text-xs text-gray-400 mb-1">Preferred Name</label>
              <input v-model="profileForm.preferred_name" class="input w-full" placeholder="J" />
            </div>
          </div>
          <div class="grid grid-cols-2 gap-4">
            <div>
              <label class="block text-xs text-gray-400 mb-1">Email *</label>
              <input v-model="profileForm.email" type="email" class="input w-full" placeholder="jane@example.com" />
              <p v-if="profileErrors.email" class="text-red-400 text-xs mt-1">{{ profileErrors.email }}</p>
            </div>
            <div>
              <label class="block text-xs text-gray-400 mb-1">Phone</label>
              <input v-model="profileForm.phone" class="input w-full" placeholder="+1 555 000 0000" />
            </div>
          </div>
        </section>

        <!-- Location & Work Auth -->
        <section>
          <h2 class="text-xs font-semibold uppercase tracking-wider text-gray-500 mb-4">Location &amp; Work Authorization</h2>
          <div class="grid grid-cols-2 gap-4 mb-4">
            <div>
              <label class="block text-xs text-gray-400 mb-1">City</label>
              <input v-model="profileForm.city" class="input w-full" placeholder="New York" />
            </div>
            <div>
              <label class="block text-xs text-gray-400 mb-1">Country (ISO)</label>
              <input v-model="profileForm.country" class="input w-full" placeholder="US" maxlength="2" />
            </div>
          </div>
          <div class="mb-4">
            <label class="block text-xs text-gray-400 mb-1">Work Authorizations</label>
            <div class="flex flex-wrap gap-1 mb-2">
              <span
                v-for="(tag, i) in profileForm.work_authorizations"
                :key="i"
                class="inline-flex items-center gap-1 px-2 py-0.5 bg-indigo-900 text-indigo-200 text-xs rounded"
              >
                {{ tag }}
                <button @click="removeTag(profileForm.work_authorizations, i)" class="hover:text-white">&times;</button>
              </span>
            </div>
            <input
              v-model="workAuthInput"
              class="input w-full"
              placeholder="ZA, GB, EU… press Enter to add"
              @keydown.enter.prevent="addWorkAuthTag"
            />
          </div>
          <label class="flex items-center gap-2 text-sm cursor-pointer select-none">
            <input type="checkbox" v-model="profileForm.requires_sponsorship" class="rounded border-gray-600 bg-gray-800 text-indigo-500" />
            <span class="text-gray-300">Requires sponsorship</span>
          </label>
        </section>

        <!-- Job Preferences -->
        <section>
          <h2 class="text-xs font-semibold uppercase tracking-wider text-gray-500 mb-4">Job Preferences</h2>

          <div class="mb-4">
            <label class="block text-xs text-gray-400 mb-1">Target Roles</label>
            <div class="flex flex-wrap gap-1 mb-2">
              <span
                v-for="(tag, i) in profileForm.roles"
                :key="i"
                class="inline-flex items-center gap-1 px-2 py-0.5 bg-gray-700 text-gray-200 text-xs rounded"
              >
                {{ tag }}
                <button @click="removeTag(profileForm.roles, i)" class="hover:text-white">&times;</button>
              </span>
            </div>
            <input
              v-model="rolesInput"
              class="input w-full"
              placeholder="Software Engineer… press Enter to add"
              @keydown.enter.prevent="addRolesTag"
            />
          </div>

          <label class="flex items-center gap-2 text-sm cursor-pointer select-none mb-4">
            <input type="checkbox" v-model="profileForm.remote_ok" class="rounded border-gray-600 bg-gray-800 text-indigo-500" />
            <span class="text-gray-300">Open to remote</span>
          </label>
          <div>
            <label class="block text-xs text-gray-400 mb-1">Preferred Locations</label>
            <div class="flex flex-wrap gap-1 mb-2">
              <span
                v-for="(tag, i) in profileForm.locations"
                :key="i"
                class="inline-flex items-center gap-1 px-2 py-0.5 bg-gray-700 text-gray-200 text-xs rounded"
              >
                {{ tag }}
                <button @click="removeTag(profileForm.locations, i)" class="hover:text-white">&times;</button>
              </span>
            </div>
            <input
              v-model="prefLocInput"
              class="input w-full"
              placeholder="Remote, New York… press Enter to add"
              @keydown.enter.prevent="addPrefLocTag"
            />
          </div>


          <div>
            <label class="block text-xs text-gray-400 mb-1">Skills</label>
            <p class="text-xs text-gray-500 mb-2">Used by LLM fit scoring and CV tailoring. Be specific — e.g. Python, Kubernetes, BPMN.</p>
            <div class="flex flex-wrap gap-1 mb-2">
              <span
                v-for="(tag, i) in (profileForm.skills as string[])"
                :key="i"
                class="inline-flex items-center gap-1 px-2 py-0.5 bg-emerald-900 text-emerald-200 text-xs rounded"
              >
                {{ tag }}
                <button @click="removeTag(profileForm.skills as string[], i)" class="hover:text-white">&times;</button>
              </span>
            </div>
            <input
              v-model="skillsInput"
              class="input w-full"
              placeholder="Python… press Enter to add"
              @keydown.enter.prevent="addSkillsTag"
            />
          </div>
        </section>

        <!-- Compensation -->
        <section>
          <h2 class="text-xs font-semibold uppercase tracking-wider text-gray-500 mb-4">Compensation</h2>
          <div class="grid grid-cols-2 gap-4">
            <div>
              <label class="block text-xs text-gray-400 mb-1">Salary Floor</label>
              <input v-model.number="profileForm.salary_floor" type="number" min="0" class="input w-full" placeholder="120000" />
            </div>
            <div>
              <label class="block text-xs text-gray-400 mb-1">Currency (ISO 4217)</label>
              <input v-model="profileForm.salary_currency" class="input w-full" placeholder="USD" maxlength="3" />
            </div>
          </div>
        </section>

        <!-- Professional -->
        <section>
          <h2 class="text-xs font-semibold uppercase tracking-wider text-gray-500 mb-4">Professional</h2>
          <label class="flex items-center gap-2 text-sm cursor-pointer select-none mb-4">
            <input
              type="checkbox"
              v-model="unemployed"
              @change="profileForm.currently_employed = !unemployed; unemployed && (profileForm.current_company = null)"
              class="rounded border-gray-600 bg-gray-800 text-indigo-500"
            />
            <span class="text-gray-300">Currently unemployed</span>
          </label>
          <div class="grid grid-cols-2 gap-4 mb-4">
            <div v-if="!unemployed">
              <label class="block text-xs text-gray-400 mb-1">Current Company</label>
              <input
                v-model="profileForm.current_company"
                class="input w-full"
                placeholder="Acme Corp"
              />
            </div>
            <div v-if="!unemployed">
              <label class="block text-xs text-gray-400 mb-1">Current Title</label>
              <input
                v-model="profileForm.current_title"
                class="input w-full"
                placeholder="Senior Software Engineer"
              />
            </div>
            <div :class="unemployed ? 'col-span-2' : 'col-span-2'">
              <label class="block text-xs text-gray-400 mb-1">Years of Experience</label>
              <input v-model.number="profileForm.years_of_experience" type="number" min="0" class="input w-full" placeholder="5" />
            </div>
          </div>
          <div>
            <label class="block text-xs text-gray-400 mb-1">Notice Period</label>
            <select v-model="profileForm.notice_period" class="input w-full">
              <option value="">— select —</option>
              <option value="Available immediately">Available immediately</option>
              <option value="1 week">1 week</option>
              <option value="2 weeks">2 weeks</option>
              <option value="1 month">1 month</option>
              <option value="2 months">2 months</option>
              <option value="3 months">3 months</option>
              <option value="6 months">6 months</option>
            </select>
          </div>
          <div class="mb-4">
            <label class="block text-xs text-gray-400 mb-1">Languages</label>
            <p class="text-xs text-gray-500 mb-2">Used to answer "Do you speak X?" questions on ATS forms.</p>
            <div class="flex flex-wrap gap-1 mb-2">
              <span
                v-for="(tag, i) in (profileForm.languages as string[])"
                :key="i"
                class="inline-flex items-center gap-1 px-2 py-0.5 bg-gray-700 text-gray-200 text-xs rounded"
              >
                {{ tag }}
                <button @click="removeTag(profileForm.languages as string[], i)" class="hover:text-white">&times;</button>
              </span>
            </div>
            <input
              v-model="languagesInput"
              class="input w-full"
              placeholder="English… press Enter to add"
              @keydown.enter.prevent="addLanguagesTag"
            />
          </div>
          <div class="space-y-3">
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
            <div>
              <label class="block text-xs text-gray-400 mb-1">Resume Path</label>
              <div class="flex gap-2">
                <input v-model="profileForm.resume_path" class="input flex-1" placeholder="/home/user/resume.pdf" />
                <button @click="browseResume" class="btn-secondary text-sm">Browse</button>
                <button
                  @click="extractResume"
                  :disabled="!profileForm.resume_path || extracting"
                  class="btn-secondary text-sm whitespace-nowrap"
                  title="Extract structured data (experience, education) from the PDF via LLM"
                >{{ extracting ? 'Extracting…' : 'Extract' }}</button>
              </div>
              <input id="resume-file-input" type="file" accept=".pdf" class="hidden" @change="onResumeSelected" />
              <p class="text-xs text-gray-600 mt-1">After setting the path, click Extract to parse experience &amp; education for the tailored CV.</p>
            </div>
            <div>
              <label class="block text-xs text-gray-400 mb-1">Photo Path <span class="text-gray-600">(headshot — embedded in tailored CV)</span></label>
              <div class="flex gap-2">
                <input v-model="profileForm.photo_path" class="input flex-1" placeholder="/home/user/.envoy/photo.jpg" />
                <button @click="browsePhoto" class="btn-secondary text-sm">Browse</button>
              </div>
              <input id="photo-file-input" type="file" accept="image/*" class="hidden" @change="onPhotoSelected" />
            </div>
          </div>
        </section>

        <!-- EEO — collapsible -->
        <section>
          <details :open="eeoOpen" @toggle="eeoOpen = ($event.target as HTMLDetailsElement).open">
            <summary class="text-xs font-semibold uppercase tracking-wider text-gray-500 cursor-pointer select-none list-none flex items-center gap-2">
              <span class="text-gray-600">{{ eeoOpen ? '▾' : '▸' }}</span>
              Optional — EEO Disclosure
            </summary>
            <div class="mt-4 space-y-4">
              <div class="grid grid-cols-3 gap-4">
                <div>
                  <label class="block text-xs text-gray-400 mb-1">Gender Identity</label>
                  <input v-model="profileForm.gender_identity" class="input w-full" placeholder="e.g. Woman" />
                </div>
                <div>
                  <label class="block text-xs text-gray-400 mb-1">Veteran Status</label>
                  <input v-model="profileForm.veteran_status" class="input w-full" placeholder="Not a veteran" />
                </div>
                <div>
                  <label class="block text-xs text-gray-400 mb-1">Disability Status</label>
                  <input v-model="profileForm.disability_status" class="input w-full" placeholder="No disability" />
                </div>
              </div>
              <div>
                <label class="block text-xs text-gray-400 mb-1">Ethnicity</label>
                <div class="flex flex-wrap gap-1 mb-2">
                  <span
                    v-for="(tag, i) in profileForm.ethnicity"
                    :key="i"
                    class="inline-flex items-center gap-1 px-2 py-0.5 bg-gray-700 text-gray-200 text-xs rounded"
                  >
                    {{ tag }}
                    <button @click="removeTag(profileForm.ethnicity as string[], i)" class="hover:text-white">&times;</button>
                  </span>
                </div>
                <input
                  v-model="ethnicityInput"
                  class="input w-full"
                  placeholder="Press Enter to add"
                  @keydown.enter.prevent="addEthnicityTag"
                />
              </div>
            </div>
          </details>
        </section>

        <button @click="saveProfile" class="btn-primary w-full">Save Profile</button>
      </div>

      <!-- ============================================================ -->
      <!-- PORTFOLIO TAB -->
      <!-- ============================================================ -->
      <div v-if="activeTab === 'portfolio'">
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
              class="bg-gray-900 border border-gray-800 rounded-lg p-4 cursor-grab active:cursor-grabbing"
              :class="{ 'opacity-50': dragSrcIndex === index, 'border-indigo-800': editingItem && (editingItem as any).id === item.id }"
            >
              <div class="flex items-start justify-between gap-3">
                <div class="flex-1 min-w-0">
                  <div class="flex items-center gap-2 flex-wrap mb-1">
                    <a
                      v-if="item.url"
                      :href="item.url"
                      target="_blank"
                      rel="noopener noreferrer"
                      class="font-medium text-white hover:text-indigo-300 transition-colors"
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
                </div>
                <div class="flex gap-2 shrink-0 items-center">
                  <button
                    @click.stop="toggleFavorite(item)"
                    class="text-sm leading-none"
                    :class="item.favorite ? 'text-yellow-400 hover:text-yellow-300' : 'text-gray-600 hover:text-gray-400'"
                    :title="item.favorite ? 'Remove from favourites' : 'Mark as favourite'"
                  >{{ item.favorite ? '★' : '☆' }}</button>
                  <button @click="startEdit(item); onEditItemChange()" class="text-xs text-indigo-400 hover:text-indigo-300">Edit</button>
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
              class="bg-gray-900 border border-indigo-800 rounded-lg p-6 space-y-4"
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
                class="inline-flex items-center gap-1 px-2 py-0.5 bg-gray-700 text-gray-200 text-xs rounded"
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
            <label class="block text-xs text-gray-400 mb-1">Description</label>
            <textarea v-model="editingItem.description" rows="3" class="input w-full resize-y" placeholder="Brief description of the project…"></textarea>
          </div>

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
        <div v-if="!(editingItem as any).id" class="bg-gray-900 border border-indigo-800 rounded-lg p-6 space-y-4">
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
                class="inline-flex items-center gap-1 px-2 py-0.5 bg-gray-700 text-gray-200 text-xs rounded"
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
            <label class="block text-xs text-gray-400 mb-1">Description</label>
            <textarea v-model="editingItem.description" rows="3" class="input w-full resize-y" placeholder="Brief description of the project…"></textarea>
          </div>

          <div class="flex gap-3 justify-end">
            <button @click="cancelEdit" class="btn-secondary text-sm">Cancel</button>
            <button @click="savePortfolioItem" class="btn-primary text-sm" :disabled="!editingItem.title">Save</button>
          </div>
        </div><!-- end add-item panel -->
        </template><!-- end editingItem guard -->
      </div><!-- end portfolio tab -->

      <!-- ============================================================ -->
      <!-- EXTRACTED RESUME TAB -->
      <!-- ============================================================ -->
      <div v-if="activeTab === 'resume'" class="space-y-8">

        <!-- Empty state -->
        <div v-if="!resumeStructure && !resumeLoadError" class="py-12 text-center">
          <p class="text-gray-500 text-sm mb-3">No extracted resume data yet.</p>
          <p class="text-gray-600 text-xs">Set your Resume Path in the About tab and click <strong class="text-gray-400">Extract</strong>.</p>
        </div>

        <div v-if="resumeLoadError" class="py-8 text-center text-red-400 text-sm">{{ resumeLoadError }}</div>

        <template v-if="resumeStructure">

          <!-- Header: name, title, contact -->
          <section>
            <h2 class="text-xs font-semibold uppercase tracking-wider text-gray-500 mb-4">Header</h2>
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
            <h2 class="text-xs font-semibold uppercase tracking-wider text-gray-500 mb-3">Summary</h2>
            <p class="text-sm text-gray-300 leading-relaxed">{{ resumeStructure.summary }}</p>
          </section>

          <!-- Experience -->
          <section v-if="resumeStructure.experience?.length">
            <h2 class="text-xs font-semibold uppercase tracking-wider text-gray-500 mb-4">
              Experience <span class="text-gray-700 font-normal normal-case tracking-normal">({{ resumeStructure.experience.length }})</span>
            </h2>
            <div class="space-y-5">
              <div v-for="(entry, i) in resumeStructure.experience" :key="i" class="bg-gray-900 border border-gray-800 rounded-lg p-4">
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
            <h2 class="text-xs font-semibold uppercase tracking-wider text-gray-500 mb-4">
              Education <span class="text-gray-700 font-normal normal-case tracking-normal">({{ resumeStructure.education.length }})</span>
            </h2>
            <div class="space-y-3">
              <div v-for="(edu, i) in resumeStructure.education" :key="i" class="bg-gray-900 border border-gray-800 rounded-lg p-4">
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
            class="w-full max-w-md bg-gray-900 border border-gray-700 rounded-xl shadow-2xl overflow-hidden"
          >
            <!-- Header -->
            <div class="px-6 pt-6 pb-4 border-b border-gray-800">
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
.input {
  @apply bg-gray-800 border border-gray-700 rounded px-3 py-1.5 text-sm text-gray-100 placeholder-gray-600
         focus:outline-none focus:ring-1 focus:ring-indigo-500 focus:border-indigo-500;
}
.btn-primary {
  @apply px-4 py-1.5 bg-indigo-600 hover:bg-indigo-500 text-white text-sm font-medium rounded transition-colors
         disabled:opacity-50 disabled:cursor-not-allowed;
}
.btn-secondary {
  @apply px-4 py-1.5 bg-gray-700 hover:bg-gray-600 text-gray-200 text-sm font-medium rounded transition-colors;
}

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
