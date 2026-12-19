<script setup>
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { loadSession, request, session } from './api'

const router = useRouter()
const route = useRoute()
const error = ref('')
const loggingOut = ref(false)
const account = computed(() => session.value?.account)
const administrator = computed(() => session.value?.administrator)
const signedIn = computed(() => session.value?.authenticated)

watch(signedIn, (value, previous) => {
  if (previous === true && value === false && !route.meta.public && !loggingOut.value) {
    void router.replace({ name: 'login', query: { next: route.fullPath } })
  }
})

async function logout() {
  loggingOut.value = true
  error.value = ''
  try {
    await request('/logout/', { body: {} })
    await loadSession()
    await router.push({ name: 'login' })
  } catch (failure) {
    error.value = failure.message
  } finally {
    loggingOut.value = false
  }
}
</script>

<template>
  <header>
    <strong>Payments Lab</strong>
    <nav v-if="signedIn" aria-label="Основная навигация">
      <RouterLink :to="{ name: 'panel' }">Платежи</RouterLink>
      <RouterLink v-if="administrator" :to="{ name: 'topupLab' }">Тестирование пополнений</RouterLink>
      <RouterLink v-else-if="account?.role === 'buyer'" :to="{ name: 'topups' }">Пополнения</RouterLink>
      <RouterLink :to="{ name: 'statistics' }">Статистика</RouterLink>
      <a v-if="administrator" href="/admin/">Админка Django</a>
      <RouterLink v-else-if="account" :to="{ name: 'profile' }">Профиль</RouterLink>
      <form @submit.prevent="logout">
        <button :disabled="loggingOut">Выйти</button>
      </form>
    </nav>
    <span v-else>Локальный стенд · Тестовые платежи</span>
  </header>
  <main>
    <p v-if="error" role="alert" class="errorlist">{{ error }}</p>
    <RouterView v-slot="{ Component, route: activeRoute }">
      <component :is="Component" :key="activeRoute.name" />
    </RouterView>
  </main>
</template>
