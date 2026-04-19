<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useRouter } from 'vue-router'
import NavBar from './components/NavBar.vue'
import Toast from './components/Toast.vue'
import { useOverviewStore } from './stores/overview'

const showMenu = ref(false)
const router = useRouter()
const store = useOverviewStore()

const photoUrl = ref<string | null>(null)

const reviewBadge = computed(() =>
  store.blockedCount + (store.data?.needs_attention ?? 0) + store.reviewCount
)

async function loadPhoto() {
  try {
    const res = await fetch('/api/profile/photo')
    if (res.ok) {
      const blob = await res.blob()
      photoUrl.value = URL.createObjectURL(blob)
    }
  } catch {
    // no photo — fall back to initial
  }
}

function toggleMenu() {
  showMenu.value = !showMenu.value
}

function handleOutsideClick(e: MouseEvent) {
  const target = e.target as HTMLElement
  if (!target.closest('#user-menu-root')) {
    showMenu.value = false
  }
}

onMounted(() => {
  document.addEventListener('click', handleOutsideClick)
  loadPhoto()
})
onUnmounted(() => document.removeEventListener('click', handleOutsideClick))

function navigate(path: string) {
  showMenu.value = false
  router.push(path)
}
</script>

<template>
  <div class="flex h-full bg-gray-950">
    <NavBar />
    <div class="flex-1 flex flex-col overflow-hidden">
      <!-- Header -->
      <header class="shrink-0 h-12 flex items-center justify-end gap-3 px-4 bg-gray-900 border-b border-cyan-900/40">

        <!-- Notification bell -->
        <button
          @click="navigate('/review')"
          class="relative w-8 h-8 flex items-center justify-center text-gray-400 hover:text-cyan-400 transition-colors duration-150"
          title="Review queue"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" class="w-5 h-5">
            <path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/>
            <path d="M13.73 21a2 2 0 0 1-3.46 0"/>
          </svg>
          <span
            v-if="reviewBadge > 0"
            class="absolute -top-0.5 -right-0.5 flex h-4 min-w-4 px-1 items-center justify-center rounded-full bg-amber-400 text-black text-[9px] font-bold font-mono leading-none"
          >
            {{ reviewBadge > 9 ? '9+' : reviewBadge }}
          </span>
        </button>

        <!-- User avatar -->
        <div id="user-menu-root" class="relative">
          <button
            @click.stop="toggleMenu"
            class="w-8 h-8 rounded-full border border-cyan-500 overflow-hidden flex items-center justify-center cursor-pointer hover:border-cyan-400 transition-all duration-150 bg-cyan-900/30"
            style="box-shadow: 0 0 6px rgba(34,211,238,0.25)"
            title="Profile & settings"
          >
            <img
              v-if="photoUrl"
              :src="photoUrl"
              alt="Profile"
              class="w-full h-full object-cover"
            />
            <span v-else class="text-cyan-400 text-sm font-bold font-mono">O</span>
          </button>

          <transition
            enter-active-class="transition duration-100 ease-out"
            enter-from-class="opacity-0 scale-95"
            enter-to-class="opacity-100 scale-100"
            leave-active-class="transition duration-75 ease-in"
            leave-from-class="opacity-100 scale-100"
            leave-to-class="opacity-0 scale-95"
          >
            <div
              v-if="showMenu"
              class="absolute top-10 right-0 z-50 w-40 bg-gray-900 border border-cyan-900/40 rounded shadow-xl py-1"
              style="box-shadow: 0 0 12px rgba(34,211,238,0.1)"
            >
              <button
                @click="navigate('/profile')"
                class="w-full text-left px-4 py-2.5 text-sm font-mono text-gray-400 hover:text-cyan-400 hover:bg-gray-800/50 transition-colors duration-100 tracking-wide"
              >
                Profile
              </button>
              <button
                @click="navigate('/settings')"
                class="w-full text-left px-4 py-2.5 text-sm font-mono text-gray-400 hover:text-cyan-400 hover:bg-gray-800/50 transition-colors duration-100 tracking-wide"
              >
                Settings
              </button>
            </div>
          </transition>
        </div>
      </header>

      <!-- Main content -->
      <main class="flex-1 overflow-hidden">
        <RouterView />
      </main>
    </div>
    <Toast />
  </div>
</template>
