<script setup lang="ts">
defineProps<{ open: boolean; title?: string }>()
const emit = defineEmits<{ close: [] }>()
</script>

<template>
  <Teleport to="body">
    <!-- Backdrop -->
    <Transition name="backdrop">
      <div
        v-if="open"
        class="fixed inset-0 z-30 bg-black/50"
        @click="emit('close')"
      />
    </Transition>

    <!-- Panel -->
    <Transition name="panel">
      <div
        v-if="open"
        class="fixed right-0 top-0 bottom-0 z-40 w-[480px] bg-gray-900 border-l border-cyan-900/50 glow-cyan-sm flex flex-col shadow-2xl"
      >
        <div class="flex items-center justify-between px-5 py-4 border-b border-cyan-900/40 shrink-0">
          <h2 class="font-cyber font-semibold text-gray-100 truncate tracking-wide">{{ title }}</h2>
          <button
            class="text-gray-500 hover:text-gray-100 transition-colors text-lg"
            @click="emit('close')"
          >
            ✕
          </button>
        </div>
        <div class="overflow-y-auto flex-1 p-5">
          <slot />
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.backdrop-enter-active,
.backdrop-leave-active {
  transition: opacity 0.2s ease;
}
.backdrop-enter-from,
.backdrop-leave-to {
  opacity: 0;
}

.panel-enter-active,
.panel-leave-active {
  transition: transform 0.25s ease;
}
.panel-enter-from,
.panel-leave-to {
  transform: translateX(100%);
}
</style>
