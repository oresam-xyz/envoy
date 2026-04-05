<script setup lang="ts">
import { useToast } from '../composables/useToast'

const { toasts, dismiss } = useToast()
</script>

<template>
  <div class="fixed bottom-4 right-4 z-50 flex flex-col gap-2">
    <Transition
      v-for="toast in toasts"
      :key="toast.id"
      name="toast"
      appear
    >
      <div
        class="flex items-center gap-3 rounded-lg px-4 py-3 shadow-xl text-sm font-medium cursor-pointer"
        :class="{
          'bg-green-700 text-green-50': toast.type === 'success',
          'bg-red-700 text-red-50': toast.type === 'error',
          'bg-indigo-700 text-indigo-50': toast.type === 'info',
        }"
        @click="dismiss(toast.id)"
      >
        {{ toast.message }}
        <button class="ml-2 opacity-60 hover:opacity-100">✕</button>
      </div>
    </Transition>
  </div>
</template>

<style scoped>
.toast-enter-active,
.toast-leave-active {
  transition: all 0.25s ease;
}
.toast-enter-from,
.toast-leave-to {
  opacity: 0;
  transform: translateX(1rem);
}
</style>
