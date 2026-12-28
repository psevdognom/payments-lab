<script setup>
import { onMounted, onScopeDispose, ref } from 'vue'
import { request, session } from '../api'
import { Role } from '../codes'
import MerchantAccounts from '../components/MerchantAccounts.vue'
import { titles, profileText } from '../messages/common'

const account = ref()
const name = ref('')
const error = ref('')
const saved = ref(false)
const pending = ref(false)
const controller = new AbortController()
onScopeDispose(() => controller.abort())

onMounted(async () => {
  try {
    const { data } = await request('/api/profile/', { signal: controller.signal })
    account.value = data
    name.value = data.display_name
  } catch (failure) {
    if (!controller.signal.aborted) error.value = failure.message
  }
})

async function save() {
  if (pending.value) return
  pending.value = true
  error.value = ''
  saved.value = false
  try {
    const { data } = await request('/api/profile/', {
      body: { display_name: name.value },
      signal: controller.signal,
    })
    if (controller.signal.aborted) return
    account.value = data
    name.value = data.display_name
    session.value = { ...session.value, account: data }
    saved.value = true
  } catch (failure) {
    if (!controller.signal.aborted) error.value = failure.message
  } finally {
    pending.value = false
  }
}
</script>

<template>
  <h1>{{ titles.profile }}</h1>
  <section class="narrow">
    <template v-if="account">
      <dl class="account">
        <dt>{{ profileText.username }}</dt><dd>{{ account.username }}</dd>
        <dt>{{ profileText.role }}</dt><dd>{{ account.role_label }}</dd>
      </dl>
      <form @submit.prevent="save">
        <label for="display-name">{{ profileText.displayName }}</label>
        <input id="display-name" v-model="name" maxlength="100" required @input="saved = false">
        <button class="primary" :disabled="pending">{{ profileText.save }}</button>
      </form>
      <p v-if="saved" role="status">{{ profileText.saved }}</p>
    </template>
    <p v-else-if="!error" role="status">{{ profileText.loading }}</p>
    <p v-if="error" class="errorlist" role="alert">{{ error }}</p>
  </section>
  <MerchantAccounts v-if="account?.role === Role.MERCHANT && !session?.administrator" />
</template>
