<script setup lang="ts">
import { ref, reactive, onMounted } from 'vue'
import Toast from '../components/Toast.vue'
import { useToast } from '../composables/useToast'
import type { CandidateProfile, PortfolioItem } from '../types'

const API = 'http://localhost:8000'

// ------------------------------------------------------------------
// Tab state
// ------------------------------------------------------------------
const activeTab = ref<'about' | 'portfolio'>('about')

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
  salary_floor: undefined,
  salary_currency: '',
  current_company: '',
  years_of_experience: undefined,
  linkedin_url: '',
  github_url: '',
  portfolio_url: '',
  resume_path: '',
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
function addEthnicityTag() {
  const val = ethnicityInput.value.trim()
  const list = profileForm.ethnicity as string[]
  if (val && !list.includes(val)) list.push(val)
  ethnicityInput.value = ''
}

async function loadProfile() {
  const res = await fetch(`${API}/api/profile`)
  const data = await res.json()
  if (data.exists === false) return
  Object.assign(profileForm, {
    ...data,
    roles: data.roles ?? [],
    work_authorizations: data.work_authorizations ?? [],
    locations: data.locations ?? [],
    ethnicity: data.ethnicity ?? [],
  })
  unemployed.value = !data.current_company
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
    if (imported) {
      await loadPortfolio()
      showToast(`Profile saved · Imported ${imported} GitLab project${imported !== 1 ? 's' : ''} into Portfolio`, 'success')
    } else {
      showToast('Profile saved', 'success')
    }
    return
  }
  const err = await res.json()
  if (res.status === 422 && Array.isArray(err.detail)) {
    for (const e of err.detail) {
      const loc = e.loc?.slice(1).join('.') ?? 'unknown'
      profileErrors.value[loc] = e.msg
    }
    showToast('Please fix the errors below', 'error')
  } else {
    showToast('Failed to save profile', 'error')
  }
}

function browseResume() {
  const input = document.getElementById('resume-file-input') as HTMLInputElement
  input?.click()
}
function onResumeSelected(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0]
  if (!file) return
  // Electron exposes file.path; in browser fall back to file.name
  profileForm.resume_path = (file as any).path ?? file.name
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
const gitlabLoading = ref(false)
const gitlabError = ref<string | null>(null)

function isGitLabUrl(url: string | null | undefined): boolean {
  return !!url && /gitlab\.com\/[^/]+\/[^/]+/.test(url)
}

async function importFromGitLab() {
  if (!editingItem.value?.url) return
  gitlabLoading.value = true
  gitlabError.value = null
  try {
    const res = await fetch(`${API}/api/portfolio/import/gitlab`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url: editingItem.value.url }),
    })
    if (!res.ok) {
      const err = await res.json()
      gitlabError.value = err.detail ?? 'Import failed'
      return
    }
    const data = await res.json()
    // Only populate fields that are currently empty
    if (!editingItem.value.title && data.title)
      editingItem.value.title = data.title
    if (!editingItem.value.description && data.description)
      editingItem.value.description = data.description
    if (!editingItem.value.tech_stack?.length && data.tech_stack?.length)
      editingItem.value.tech_stack = data.tech_stack
    if (!editingItem.value.start_date && data.start_date)
      editingItem.value.start_date = data.start_date
  } catch {
    gitlabError.value = 'Network error'
  } finally {
    gitlabLoading.value = false
  }
}

async function loadPortfolio() {
  const res = await fetch(`${API}/api/portfolio`)
  const data = await res.json()
  portfolioItems.value = data.items ?? []
}

function startAdd() {
  gitlabLoading.value = false
  gitlabError.value = null
  editingItem.value = {
    title: '',
    role: '',
    url: '',
    start_date: '',
    end_date: '',
    tech_stack: [],
    description: '',
    highlights: [],
  }
}

function startEdit(item: PortfolioItem & { id: number }) {
  gitlabLoading.value = false
  gitlabError.value = null
  editingItem.value = {
    ...item,
    tech_stack: [...(item.tech_stack ?? [])],
    highlights: [...(item.highlights ?? [])],
  }
}

function cancelEdit() {
  editingItem.value = null
  portfolioTechInput.value = ''
  gitlabLoading.value = false
  gitlabError.value = null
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

function highlightsToArray(text: string): string[] {
  return text.split('\n').map(s => s.trim()).filter(Boolean)
}

function arrayToHighlights(arr: string[] | undefined): string {
  return (arr ?? []).join('\n')
}

const highlightsText = ref('')

function onEditItemChange() {
  if (editingItem.value) {
    highlightsText.value = arrayToHighlights(editingItem.value.highlights)
  }
}

async function savePortfolioItem() {
  if (!editingItem.value || !editingItem.value.title) return
  const payload: Record<string, unknown> = {
    ...editingItem.value,
    highlights: highlightsToArray(highlightsText.value),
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
          v-for="tab in [{ id: 'about', label: 'About' }, { id: 'portfolio', label: 'Portfolio' }]"
          :key="tab.id"
          @click="activeTab = tab.id as 'about' | 'portfolio'"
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
              @change="unemployed && (profileForm.current_company = null)"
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
            <div :class="unemployed ? 'col-span-2' : ''">
              <label class="block text-xs text-gray-400 mb-1">Years of Experience</label>
              <input v-model.number="profileForm.years_of_experience" type="number" min="0" class="input w-full" placeholder="5" />
            </div>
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
              </div>
              <input id="resume-file-input" type="file" accept=".pdf" class="hidden" @change="onResumeSelected" />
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
                <div class="flex gap-2 shrink-0">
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
            <div class="flex gap-2">
              <input v-model="editingItem.url" class="input flex-1" placeholder="https://gitlab.com/…" />
              <button
                v-if="isGitLabUrl(editingItem.url)"
                @click="importFromGitLab"
                :disabled="gitlabLoading"
                class="btn-secondary text-sm shrink-0 flex items-center gap-1.5"
              >
                <span
                  v-if="gitlabLoading"
                  class="inline-block w-3 h-3 border border-current border-t-transparent rounded-full animate-spin"
                ></span>
                {{ gitlabLoading ? 'Importing…' : 'Import from GitLab' }}
              </button>
            </div>
            <p v-if="gitlabError" class="text-red-400 text-xs mt-1">{{ gitlabError }}</p>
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

          <div>
            <label class="block text-xs text-gray-400 mb-1">Highlights <span class="text-gray-600">(one per line)</span></label>
            <textarea v-model="highlightsText" rows="4" class="input w-full resize-y font-mono text-sm" placeholder="Built X that achieved Y&#10;Reduced latency by Z%"></textarea>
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
            <div class="flex gap-2">
              <input v-model="editingItem.url" class="input flex-1" placeholder="https://gitlab.com/…" />
              <button
                v-if="isGitLabUrl(editingItem.url)"
                @click="importFromGitLab"
                :disabled="gitlabLoading"
                class="btn-secondary text-sm shrink-0 flex items-center gap-1.5"
              >
                <span
                  v-if="gitlabLoading"
                  class="inline-block w-3 h-3 border border-current border-t-transparent rounded-full animate-spin"
                ></span>
                {{ gitlabLoading ? 'Importing…' : 'Import from GitLab' }}
              </button>
            </div>
            <p v-if="gitlabError" class="text-red-400 text-xs mt-1">{{ gitlabError }}</p>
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

          <div>
            <label class="block text-xs text-gray-400 mb-1">Highlights <span class="text-gray-600">(one per line)</span></label>
            <textarea v-model="highlightsText" rows="4" class="input w-full resize-y font-mono text-sm" placeholder="Built X that achieved Y&#10;Reduced latency by Z%"></textarea>
          </div>

          <div class="flex gap-3 justify-end">
            <button @click="cancelEdit" class="btn-secondary text-sm">Cancel</button>
            <button @click="savePortfolioItem" class="btn-primary text-sm" :disabled="!editingItem.title">Save</button>
          </div>
        </div><!-- end add-item panel -->
        </template><!-- end editingItem guard -->
      </div><!-- end portfolio tab -->
    </div><!-- end max-w-3xl -->
  </div><!-- end root -->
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
</style>
