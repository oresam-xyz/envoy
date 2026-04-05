<script setup lang="ts">
import NavBar from './components/NavBar.vue'
import Toast from './components/Toast.vue'
</script>

<template>
  <div class="flex flex-col h-full bg-gray-950">
    <NavBar />
    <main class="flex-1 overflow-hidden">
      <RouterView />
    </main>
    <Toast />
  </div>
</template>
