<script setup>
import { ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { request, session, url } from '../api'
import { decimalMoney } from '../format'
import { common, titles } from '../messages/common'
import { statisticsText } from '../messages/reports'

const route = useRoute()
const router = useRouter()
const selected = ref('')
const report = ref()
const profiles = ref([])
const error = ref('')
const percentage = new Intl.NumberFormat('ru', { minimumFractionDigits: 1, maximumFractionDigits: 1 })

watch(() => route.query.profile, async (profile, _, cleanup) => {
  const controller = new AbortController()
  cleanup(() => controller.abort())
  selected.value = typeof profile === 'string' ? profile : ''
  error.value = ''
  report.value = undefined
  try {
    // An explicitly supplied empty profile is still a filter for access control.
    const query = Object.hasOwn(route.query, 'profile') ? '?' + new URLSearchParams({ profile: profile ?? '' }) : ''
    const { data } = await request('/api/statistics/' + query, { signal: controller.signal })
    if (controller.signal.aborted) return
    profiles.value = data.profiles
    report.value = data
  } catch (failure) {
    if (controller.signal.aborted) return
    if (failure.data?.profiles) profiles.value = failure.data.profiles
    error.value = failure.message
  }
}, { immediate: true })

function applyFilter() {
  return router.push(url('/statistics/', { profile: selected.value }))
}
</script>

<template>
  <h1>{{ titles.statistics }}</h1>
  <form v-if="session.administrator" class="filter" @submit.prevent="applyFilter">
    <div>
      <label for="profile-filter">{{ statisticsText.account }}</label>
      <select id="profile-filter" v-model="selected">
        <option value="">{{ statisticsText.allAccounts }}</option>
        <option v-for="profile in profiles" :key="profile.id" :value="String(profile.id)">{{ profile.label }}</option>
      </select>
    </div>
    <button>{{ statisticsText.apply }}</button>
  </form>
  <p v-if="error" class="errorlist" role="alert">{{ error }}</p>
  <p v-else-if="!report" role="status">{{ statisticsText.loading }}</p>
  <template v-if="report">
    <p class="muted">{{ report.selected_profile?.display_name || statisticsText.allAccounts }} · {{ statisticsText.allTime }}</p>
    <dl class="metrics">
      <div><dt>{{ statisticsText.total }}</dt><dd>{{ report.total }}</dd></div>
      <div><dt>{{ statisticsText.paid }}</dt><dd>{{ report.succeeded }}</dd></div>
      <div><dt>{{ statisticsText.declined }}</dt><dd>{{ report.declined }}</dd></div>
      <div><dt>{{ statisticsText.successRate }}</dt><dd>{{ report.success_rate == null ? '—' : percentage.format(report.success_rate) + '%' }}</dd></div>
    </dl>
    <div class="charts">
      <section v-for="(rows, title) in { [statisticsText.states]: report.states, [statisticsText.scenarios]: report.scenarios }" :key="title">
        <h2>{{ title }}</h2>
        <table :aria-label="title">
          <tbody>
            <tr v-for="item in rows" :key="item.value">
              <th scope="row">{{ item.label }}</th>
              <td><meter :value="item.count" :max="report.total || 1" :aria-label="item.label"></meter></td>
              <td>{{ item.count }}</td>
            </tr>
          </tbody>
        </table>
      </section>
    </div>
    <section class="list">
      <h2>{{ statisticsText.amounts }}</h2>
      <table>
        <thead><tr><th scope="col">{{ common.currency }}</th><th scope="col">{{ common.amount }}</th></tr></thead>
        <tbody v-for="(amount, currency) in report.amounts" :key="currency">
          <tr><th scope="row">{{ currency }}</th><td>{{ decimalMoney(amount) }}</td></tr>
        </tbody>
      </table>
    </section>
  </template>
</template>
