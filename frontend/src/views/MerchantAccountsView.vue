<script setup>
import { computed, onMounted, onScopeDispose, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { request } from '../api'
import MerchantAccounts from '../components/MerchantAccounts.vue'
import { common, titles } from '../messages/common'
import { merchantText as text } from '../messages/merchantAccounts'

const route = useRoute()
const router = useRouter()
const merchants = ref()
const error = ref('')
const controller = new AbortController()
onScopeDispose(() => controller.abort())

const selected = computed(() => merchants.value?.find(item => String(item.id) === route.query.merchant_id))

async function load() {
  error.value = ''
  try {
    const { data } = await request('/api/merchant-accounts/merchants/', { signal: controller.signal })
    if (!controller.signal.aborted) merchants.value = data
  } catch (failure) {
    if (!controller.signal.aborted) error.value = failure.message
  }
}
onMounted(load)

function selectMerchant(event) {
  const merchant = event.target.value
  const query = merchant ? { merchant_id: merchant } : {}
  if (route.query.new === '1') query.new = '1'
  router.push({ name: 'merchantAccounts', query })
}

function closeEditor() {
  if (route.query.account_id || route.query.new) {
    router.replace({ name: 'merchantAccounts', query: { merchant_id: selected.value.id } })
  }
}
</script>

<template>
  <h1>{{ titles.merchantAccounts }}</h1>
  <p v-if="error" class="errorlist" role="alert">{{ error }} <button @click="load">{{ common.retry }}</button></p>
  <p v-else-if="!merchants" role="status">{{ common.loading }}</p>
  <p v-else-if="!merchants.length" role="status">{{ text.noMerchants }}</p>
  <template v-else>
    <div class="narrow">
      <label for="account-merchant">{{ common.merchant }}</label>
      <select id="account-merchant" :value="selected?.id || ''" @change="selectMerchant">
        <option value="">{{ text.choose }}</option>
        <option v-for="item in merchants" :key="item.id" :value="item.id">
          {{ item.display_name }} ({{ item.username }}) · #{{ item.id }}
        </option>
      </select>
    </div>
    <!-- Replacing the form also aborts pending requests and discards the previous shop's draft. -->
    <MerchantAccounts v-if="selected" :key="selected.id" :merchant="selected"
      :account-id="route.query.account_id" :start-new="route.query.new === '1'" @close="closeEditor" />
    <p v-else-if="route.query.merchant_id" class="errorlist" role="alert">{{ text.missingMerchant }}</p>
    <p v-else class="muted">{{ text.intro }}</p>
  </template>
</template>
