<script setup>
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { loadSession, request, session } from './api'
import { Role } from './codes'
import { common, titles } from './messages/common'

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
    <strong>{{ common.app }}</strong>
    <nav v-if="signedIn" :aria-label="common.navigation">
      <RouterLink :to="{ name: 'panel' }">{{ titles.panel }}</RouterLink>
      <RouterLink :to="{ name: 'monitor' }">{{ titles.monitor }}</RouterLink>
      <RouterLink v-if="administrator" :to="{ name: 'topupLab' }">{{ titles.topupLab }}</RouterLink>
      <RouterLink v-else-if="account?.role === Role.BUYER" :to="{ name: 'topups' }">{{ titles.topups }}</RouterLink>
      <RouterLink v-if="administrator" :to="{ name: 'merchantAccounts' }">{{ titles.merchantAccounts }}</RouterLink>
      <RouterLink :to="{ name: 'statistics' }">{{ titles.statistics }}</RouterLink>
      <a v-if="administrator" href="/admin/">{{ common.admin }}</a>
      <RouterLink v-else-if="account" :to="{ name: 'profile' }">{{ titles.profile }}</RouterLink>
      <form @submit.prevent="logout">
        <button :disabled="loggingOut">{{ common.logout }}</button>
      </form>
    </nav>
    <span v-else>{{ common.guest }}</span>
  </header>
  <main>
    <p v-if="error" role="alert" class="errorlist">{{ error }}</p>
    <RouterView v-slot="{ Component, route: activeRoute }">
      <component :is="Component" :key="activeRoute.name" />
    </RouterView>
  </main>
</template>
