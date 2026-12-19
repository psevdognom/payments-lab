<script setup>
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { loadSession, request, url } from '../api'
import { loginText } from '../messages/common'

const route = useRoute()
const router = useRouter()
const username = ref('')
const password = ref('')
const pending = ref(false)
const error = ref('')

async function login() {
  if (pending.value) return
  pending.value = true
  error.value = ''
  try {
    const { data } = await request(url('/login/', { next: route.query.next }), {
      body: { username: username.value, password: password.value },
    })
    password.value = ''
    await loadSession()
    const redirect = new URL(data.redirect, window.location.origin)
    const target = redirect.pathname + redirect.search + redirect.hash
    const destination = router.resolve(target)
    if (destination.name === 'missing') {
      window.location.assign(target)
    } else {
      await router.replace(destination.name === 'login' ? '/' : target)
    }
  } catch (failure) {
    error.value = failure.message
  } finally {
    pending.value = false
  }
}
</script>

<template>
  <h1>{{ loginText.heading }}</h1>
  <section class="narrow">
    <form @submit.prevent="login">
      <label for="username">{{ loginText.username }}</label>
      <input id="username" v-model="username" autocomplete="username" required>
      <label for="password">{{ loginText.password }}</label>
      <input id="password" v-model="password" type="password" autocomplete="current-password" required>
      <button class="primary" :disabled="pending">{{ loginText.submit }}</button>
      <p v-if="error" class="errorlist" role="alert">{{ error }}</p>
    </form>
  </section>
</template>
