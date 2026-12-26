<script setup>
import { computed, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { request, session, url } from '../api'
import { Operation, Role, StepKind } from '../codes'
import FlowDialog from '../components/FlowDialog.vue'
import { flowLabels } from '../flowLabels'
import { dateTime, money, shortId, time } from '../format'
import { common, titles } from '../messages/common'
import { monitor, steps, topupFunds, topupMonitor } from '../messages/monitor'
import { topUpText } from '../messages/topups'
import { usePolling } from '../usePolling'

const route = useRoute()
const router = useRouter()
const topup = route.name === 'topupMonitor'
const canViewTopups = session.value.administrator || session.value.account?.role === Role.BUYER
const kind = topup ? Operation.TOPUPS : Operation.PAYMENTS
const endpoint = topup ? '/api/monitor/topups/' : '/api/monitor/'
const text = topup ? { ...monitor, ...topupMonitor } : monitor
const report = shallowRef()
const providers = shallowRef({})
const provider = ref('')
const states = shallowRef({})
const updated = ref()
const search = ref('')
const query = ref('')
const state = ref('')
const page = ref(1)
const labels = flowLabels('PSP')
const selectionKey = topup ? 'topup' : 'payment'
const selected = computed(() => {
  const id = route.query[selectionKey]
  return typeof id === 'string' ? id : ''
})
const buyer = computed(() => topup && typeof route.query.buyer_id === 'string' ? route.query.buyer_id : '')

function details(row) {
  const query = { [selectionKey]: row.id }
  if (topup && session.value.administrator) query.buyer_id = row.buyer.id
  return { query }
}

const { error, restart } = usePolling(async signal => {
  const path = url(endpoint, { page: page.value, state: state.value, provider: provider.value, q: query.value })
  const { data } = await request(path, { signal })
  if (signal.aborted) return
  report.value = data
  states.value = data.states
  providers.value = data.providers
  updated.value = new Date()
})

watch(search, (value, _, cleanup) => {
  const timer = setTimeout(() => { query.value = value.trim() }, 300)
  cleanup(() => clearTimeout(timer))
})
watch([state, provider, query], () => { page.value = 1 })
watch([page, state, provider, query], () => {
  report.value = undefined
  restart()
}, { immediate: true })

function funds(payment) {
  if (topup) return topupFunds[payment.state]
  if (!payment.tracks_balance) return text.untracked
  return payment.state === 'succeeded' || payment.state === 'declined'
    ? text[payment.state] : text.reserved
}
</script>

<template>
  <div class="heading">
    <h1>{{ text.heading }}</h1>
    <span v-if="report && !error" class="live">{{ text.updated }} {{ time(updated) }} · {{ text.interval }}</span>
  </div>
  <section>
    <div v-if="canViewTopups" class="tabs">
      <RouterLink :to="{ name: 'monitor' }">{{ titles.panel }}</RouterLink>
      <RouterLink :to="{ name: 'topupMonitor' }">{{ titles.topups }}</RouterLink>
    </div>
    <div class="controls">
      <input type="search" v-model="search" :placeholder="text.search" :aria-label="text.search">
      <select v-model="state" :aria-label="common.status">
        <option value="">{{ text.all }}</option>
        <option v-for="(label, key) in states" :key="key" :value="key">{{ label }}</option>
      </select>
      <select v-if="topup" v-model="provider" :aria-label="text.service">
        <option value="">{{ text.allProviders }}</option>
        <option v-for="(label, key) in providers" :key="key" :value="key">{{ label }}</option>
      </select>
      <strong v-if="report">{{ text.found }} · {{ report.total }}</strong>
    </div>
    <p v-if="error" class="errorlist" role="alert">{{ error }}</p>
    <p v-else-if="!report" role="status">{{ common.loadingHistory }}</p>
    <template v-if="report">
      <div class="scroll">
        <table>
          <thead><tr>
            <th>{{ text.operation }}</th><th>{{ text.account }}</th>
            <th v-if="topup">{{ text.service }}</th><th>{{ common.amount }}</th>
            <th>{{ text.funds }}</th><th>{{ common.status }}</th><th>{{ text.step }}</th><th></th>
          </tr></thead>
          <tbody>
            <tr v-for="p in report[kind]" :key="p.id" @click="router.push(details(p))">
              <td>
                <RouterLink class="code" :title="p.id" :to="details(p)" @click.stop>{{ shortId(p.id) }}</RouterLink>
                <small>{{ dateTime(p.created) }}</small>
              </td>
              <td class="wrap">
                {{ p.buyer?.display_name || '—' }}
                <small v-if="topup">{{ p.buyer.username }}</small>
                <small v-else>→ {{ p.merchant.display_name }}</small>
              </td>
              <td v-if="topup" class="wrap">
                {{ p.provider_name }}
                <small v-if="p.crypto_network">{{ report.networks[p.crypto_network] }}</small>
                <small v-else>{{ p.provider_status }}</small>
              </td>
              <td><strong>{{ money(p.amount, p.currency) }}</strong></td>
              <td>{{ funds(p) }}</td>
              <td><span class="tag" :class="p.state">{{ report.states[p.state] }}</span></td>
              <td v-if="topup" class="wrap">
                {{ report.steps[p.current_step] }}
                <small>{{ p.current_step === StepKind.BROKER_WAIT ? topUpText.brokerWait : p.reason }}</small>
              </td>
              <td v-else class="wrap">{{ steps[p.state] }}<small v-if="p.last_event">{{ labels.title(p.last_event) }}</small></td>
              <td aria-hidden="true">›</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="!report.total" class="muted">{{ text.empty }}</p>
      <div v-if="report.pages > 1" class="pagination">
        <button :disabled="report.page === 1" @click="page = report.page - 1">{{ text.previous }}</button>
        {{ report.page }} / {{ report.pages }}
        <button :disabled="report.page === report.pages" @click="page = report.page + 1">{{ text.next }}</button>
      </div>
    </template>
  </section>
  <FlowDialog v-if="selected" :key="selected" :run="{ id: selected }" :kind="kind"
    :buyer="buyer" :network-labels="report?.networks"
    @close="router.replace({ query: {} })" />
</template>

<style scoped>
.tabs{display:flex;gap:.2rem;margin-bottom:1.25rem;border-bottom:1px solid var(--line)}
.tabs a{padding:.5rem 1rem;text-decoration:none;font-weight:600;color:var(--muted)}
.tabs a[aria-current]{color:var(--green);border-bottom:3px solid;background:#eff9f4}
.heading,.controls{display:flex;align-items:center;gap:1rem;flex-wrap:wrap;margin-bottom:1.25rem}
.heading{justify-content:space-between}
h1{margin:0;font-size:clamp(1.9rem,4vw,2.65rem)}
.live{color:var(--green);font-size:.9rem}
.live::before,.tag::before{content:'';display:inline-block;width:.48rem;height:.48rem;border-radius:50%;background:currentColor;margin-right:.45rem;vertical-align:.1em}
.live::before{background:#159866;box-shadow:0 0 0 4px #1598661a}
input{max-width:24rem}
select{max-width:15rem}
.controls strong{margin-left:auto;color:var(--muted);font-size:.9rem}
table{font-size:.9rem;font-variant-numeric:tabular-nums}
th{background:#f3f7f4}
tbody tr{cursor:pointer}
tbody tr:hover,tbody tr:focus-within{background:#eff9f4}
td{padding-block:.9rem}
.wrap{white-space:normal;min-width:8rem;overflow-wrap:anywhere}
small{display:block;color:var(--muted);margin-top:.2rem}
td:last-child{font-size:1.4rem;color:var(--green)}
.pending{background:#edf0f5;color:#46566c}
.processing,.checking{background:#e3efff;color:#185bb0}
.unknown,.expired{background:#fff1d5;color:#874800}
.review{background:#f3e8ff;color:#7537a2}
.succeeded{background:#dbf6e9;color:#006447}
.declined{background:#ffe6e6;color:#a52b36}
@media(max-width:700px){section{padding:.8rem}.controls{gap:.6rem}select,input{max-width:none}}
</style>
