<script setup>
import { computed, onMounted, onScopeDispose, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { request, session, url } from '../api'
import {
  Asset, BrokerFault, ErrorCode, HttpStatus, Operation, Provider, Scenario, StepKind, TopUpState,
} from '../codes'
import { dateTime, money, shortId, time } from '../format'
import { common, titles } from '../messages/common'
import { errors } from '../messages/errors'
import { topUpText } from '../messages/topups'
import { requestBurst } from '../requestBurst'
import { usePolling } from '../usePolling'
import CryptoInvoice from '../components/CryptoInvoice.vue'
import ServiceFault from '../components/ServiceFault.vue'
import { faultLabel } from '../messages/faults'
import FlowDialog from '../components/FlowDialog.vue'
import { useFlow } from '../useFlow'
import '../topups.css'

const route = useRoute()
const { flow, openFlow, traceSubmission } = useFlow()
const wallet = ref()
const router = useRouter()
const lab = route.meta.lab
const administrator = session.value.administrator
const heading = route.meta.title
const endpoint = '/api/topups/'
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i
const maxAmount = 10 ** 12
const options = ref()
const optionsError = ref('')
const buyer = computed(() => administrator && typeof route.query.buyer_id === 'string' ? route.query.buyer_id : '')
const selectedId = computed(() => typeof route.query.id === 'string' ? route.query.id : '')
const ready = computed(() => Boolean(options.value && (!administrator || options.value.buyers.some(item => String(item.id) === buyer.value))))
const amount = ref(12500)
const currency = ref('')
const fault = ref({})
const method = ref(Provider.PAYPAL)
const caseIndex = ref(0)
const cases = computed(() => lab ? [
  ...options.value.cases,
  ...[2, 32].map(count => ({
    scenario: Scenario.SUCCESS, fault: BrokerFault.NONE, count,
    label: count === 2 ? topUpText.double : topUpText.burst,
    help: topUpText.burstHelp(count, !administrator),
  })),
] : options.value.cases)
const asset = computed(() => options.value?.crypto_networks[method.value] ? method.value : '')
const provider = computed(() => asset.value ? Provider.CRYPTO : method.value)
const network = ref('')
const networks = computed(() => options.value?.crypto_networks[asset.value] || [])
const key = ref(crypto.randomUUID())
let acceptedKey
watch([method, fault, network, amount, currency, caseIndex], () => {
  if (key.value === acceptedKey) {
    key.value = crypto.randomUUID()
    result.value = ''
  }
})
const result = ref('')
const replayResult = ref('')
const posting = ref(false)
const rows = ref([])
const balances = ref({})
const journalLoaded = ref(false)
const detail = ref()
const controller = new AbortController()
onScopeDispose(() => controller.abort())

async function loadOptions() {
  optionsError.value = ''
  try {
    const { data } = await request(url('/api/topup-options/', { lab: lab ? '1' : undefined }), { signal: controller.signal })
    if (controller.signal.aborted) return
    options.value = data
    if (!currency.value) currency.value = data.currencies[0]
    if (administrator && buyer.value && !ready.value) await selectBuyer('')
  } catch (error) {
    if (!controller.signal.aborted) optionsError.value = error.message
  }
}
onMounted(loadOptions)
watch(networks, values => { network.value = values[0] || '' })

function selectBuyer(value) {
  return router.replace({ query: { ...route.query, buyer_id: value || undefined, id: undefined } })
}

function selectItem(id) {
  if (id === selectedId.value) return
  return router.replace({ query: { ...route.query, id } })
}

function scopedUrl(path) {
  return url(path, { buyer_id: buyer.value })
}

const journal = usePolling(async signal => {
  if (!ready.value) return
  const { data } = await request(scopedUrl(endpoint), { signal })
  if (signal.aborted) return
  rows.value = data
  journalLoaded.value = true
  if (!selectedId.value && data.length && !posting.value) await selectItem(data[0].id)
})
const balancePoll = usePolling(async signal => {
  if (!ready.value) return
  const { data } = await request(scopedUrl('/api/balances/'), { signal })
  if (!signal.aborted) balances.value = Object.fromEntries(data.map(item => [item.currency, item.available]))
})
const detailPoll = usePolling(async signal => {
  if (!ready.value || !selectedId.value || !uuid.test(selectedId.value)) return
  const { data } = await request(scopedUrl(endpoint + encodeURIComponent(selectedId.value) + '/'), { signal })
  if (!signal.aborted) detail.value = data
})

watch([ready, buyer], () => {
  flow.value = null
  rows.value = []
  balances.value = {}
  journalLoaded.value = false
  result.value = ''
  key.value = crypto.randomUUID()
  journal.restart()
  balancePoll.restart()
}, { immediate: true })
watch([ready, buyer, selectedId], () => {
  detail.value = undefined
  replayResult.value = ''
  detailPoll.restart()
}, { immediate: true })

function providerLabel(item) {
  return item.crypto_asset === Asset.USDT
    ? item.provider_name + ' · ' + options.value.crypto_network_labels[item.crypto_network]
    : item.provider_name
}

const flowProvider = computed(() => {
  const item = flow.value?.body || rows.value.find(row => row.id === flow.value?.id) || detail.value
  return item && (item.provider_name || options.value.crypto_asset_labels[item.crypto_asset] || options.value.providers[item.provider])
})

function scenarioLabel(item) {
  if (item.fault_service) return faultLabel(item, options.value)
  if (item.broker_fault && item.broker_fault !== BrokerFault.NONE) return options.value.broker_faults[item.broker_fault]
  return item.crypto_asset ? topUpText.testTransfer : options.value.scenarios[item.scenario]
}

const labResult = computed(() => {
  const item = detail.value
  if (!item || (item.crypto_invoice && item.state !== TopUpState.SUCCEEDED)) return ''
  if (item.history.some(step => step.kind === StepKind.CREDIT)) return topUpText.credited(money(item.amount, item.currency))
  if (item.state === TopUpState.DECLINED) return topUpText.declined(providerLabel(item))
  if (item.state === TopUpState.SUCCEEDED) return topUpText.succeeded
  return item.history.at(-1)?.kind === StepKind.BROKER_WAIT
    ? topUpText.brokerWait
    : topUpText.checking
})

function refresh() {
  journal.refresh()
  balancePoll.refresh()
  detailPoll.refresh()
}

async function panelCache() {
  try {
    const { data } = await request('/api/panel/', { signal: controller.signal })
    return data.cache.result
  } catch {
    return topUpText.cacheError
  }
}

function postOrder(body, orderKey, count = 1) {
  if (administrator) body.buyer_id = buyer.value
  const send = () => request(endpoint, { body, key: orderKey, signal: controller.signal })
  if (count === 1) return traceSubmission(body, send)
  return traceSubmission(body, async () => {
    const before = administrator ? null : await panelCache()
    const response = await requestBurst(count, send)
    if (!administrator) response.burst.cache = [before, await panelCache()]
    return response
  })
}

async function createTopUp() {
  if (!ready.value || posting.value) return
  posting.value = true
  result.value = topUpText.sending
  const activeBuyer = buyer.value
  const body = { amount: amount.value, currency: currency.value, provider: provider.value, ...fault.value }
  let count = 1
  if (provider.value === Provider.CRYPTO) {
    Object.assign(body, { scenario: Scenario.SUCCESS, broker_fault: BrokerFault.NONE, crypto_asset: asset.value, crypto_network: network.value })
  } else if (fault.value.fault_service) {
    Object.assign(body, { scenario: Scenario.SUCCESS, broker_fault: BrokerFault.NONE })
  } else {
    const { scenario, fault, count: requests } = cases.value[caseIndex.value]
    count = requests || 1
    Object.assign(body, { scenario, broker_fault: fault })
  }
  try {
    const { data, status, burst } = await postOrder(body, key.value, count)
    if (controller.signal.aborted || activeBuyer !== buyer.value) return
    key.value = crypto.randomUUID()
    result.value = burst ? topUpText.burstResult(burst, data.id)
      : (status === HttpStatus.CREATED ? topUpText.created : topUpText.exists) + ' · ' + data.id
    await selectItem(data.id)
    refresh()
  } catch (error) {
    if (!controller.signal.aborted && activeBuyer === buyer.value) {
      result.value = error.status ? error.message : errors.retryTopUp
      if (error.data?.code === ErrorCode.SERVICE_FAULT && error.data.operation_id) {
        acceptedKey = key.value
        await selectItem(error.data.operation_id)
        refresh()
      }
    }
  } finally {
    posting.value = false
  }
}

async function replay(conflict) {
  if (!detail.value || posting.value) return
  const { id, key: originalKey, amount, currency, provider, scenario, broker_fault, crypto_asset, crypto_network, fault_service, fault_mode } = detail.value
  const activeBuyer = buyer.value
  const active = () => !controller.signal.aborted && buyer.value === activeBuyer && selectedId.value === id
  const changedAmount = amount < maxAmount ? amount + 1 : amount - 1
  posting.value = true
  replayResult.value = common.sendingRequest
  try {
    const { status, data } = await postOrder({
      amount: conflict ? changedAmount : amount, currency, provider, scenario, broker_fault, crypto_asset, crypto_network, fault_service, fault_mode,
    }, originalKey)
    if (!active()) return
    if (!conflict && data.id === id && key.value === originalKey) key.value = crypto.randomUUID()
    replayResult.value = !conflict && status === HttpStatus.OK && data.id === id
      ? topUpText.replayed(id)
      : topUpText.unexpected(status)
    refresh()
  } catch (error) {
    if (!active()) return
    replayResult.value = conflict && error.status === HttpStatus.CONFLICT && error.data?.code === ErrorCode.IDEMPOTENCY_CONFLICT
      ? topUpText.conflict(id)
      : error.message
  } finally {
    posting.value = false
  }
}
</script>

<template>
  <FlowDialog v-if="flow" :run="flow" :kind="Operation.TOPUPS" :buyer="buyer" :provider-name="flowProvider" :network-labels="options.crypto_network_labels"
    :can-open-wallet="Boolean(detail?.id === flow.id && wallet?.canOpen)"
    @wallet="wallet?.openWallet()" @close="flow = null" />
  <div id="topups-page">
    <h1>{{ heading }}</h1>
    <div class="topup-intro">
      <p class="muted">{{ topUpText.intro(administrator ? null : session.account.display_name) }}</p>
      <RouterLink v-if="administrator" :to="{ name: 'panel' }">{{ common.payments }}</RouterLink>
      <RouterLink v-else-if="lab" :to="{ name: 'topups' }">{{ topUpText.all }}</RouterLink>
      <RouterLink v-else :to="{ name: 'topupLab' }">{{ titles.topupLab }}</RouterLink>
    </div>

    <p v-if="optionsError" class="errorlist" role="alert">{{ optionsError }} <button @click="loadOptions">{{ common.retry }}</button></p>
    <p v-else-if="!options" role="status">{{ topUpText.loading }}</p>
    <template v-if="options">
      <section v-if="administrator" class="topup-buyer-picker" aria-labelledby="topup-buyer-label">
        <label id="topup-buyer-label" for="topup-buyer">{{ common.buyer }}</label>
        <select id="topup-buyer" :value="buyer" :disabled="posting || !options.buyers.length" @change="selectBuyer($event.target.value)">
          <option value="">{{ options.buyers.length ? common.selectBuyer : topUpText.noBuyers }}</option>
          <option v-for="item in options.buyers" :key="item.id" :value="String(item.id)">{{ item.display_name }} ({{ item.username }})</option>
        </select>
        <p class="muted form-help">{{ topUpText.buyerHelp }}</p>
      </section>

      <section aria-labelledby="topup-balance-title" class="topup-balances">
        <h2 id="topup-balance-title">{{ topUpText.available }}</h2>
        <div class="topup-balances-grid">
          <div v-for="item in options.currencies" :key="item">
            <span class="muted">{{ item }}</span>
            <strong>{{ balances[item] == null ? '—' : money(balances[item], item) }}</strong>
          </div>
        </div>
        <p class="muted form-help" role="status">{{ !ready ? topUpText.selectBuyer : balancePoll.error.value || (!Object.keys(balances).length ? common.loadingBalance : '') }}</p>
      </section>

      <div class="topup-workspace">
        <section aria-labelledby="new-topup-title">
          <h2 id="new-topup-title">{{ lab ? topUpText.run : topUpText.newTopUp }}</h2>
          <form @submit.prevent="createTopUp">
            <fieldset class="topup-inputs" :disabled="!ready || posting">
              <div class="pair">
                <div>
                  <label for="topup-amount">{{ common.amount }}</label>
                  <input id="topup-amount" v-model.number="amount" type="number" min="1" :max="maxAmount" required aria-describedby="amount-unit">
                </div>
                <div>
                  <label for="topup-currency">{{ common.currency }}</label>
                  <select id="topup-currency" v-model="currency"><option v-for="item in options.currencies" :key="item">{{ item }}</option></select>
                </div>
              </div>
              <p id="amount-unit" class="muted form-help">{{ topUpText.amountUnits }}</p>

              <label for="topup-provider">{{ common.provider }}</label>
              <select id="topup-provider" v-model="method">
                <option v-for="code in [Provider.PAYPAL, Provider.SKRILL, Provider.WISE]" :key="code" :value="code">{{ options.providers[code] }}</option>
                <optgroup :label="topUpText.crypto">
                  <option v-for="(label, code) in options.crypto_asset_labels" :key="code" :value="code">{{ label }}</option>
                </optgroup>
                <option :value="Provider.MOCK">{{ options.providers[Provider.MOCK] }}</option>
              </select>

              <div v-if="asset">
                <label for="crypto-network">{{ common.network }}</label>
                <select id="crypto-network" v-model="network" required>
                  <option v-for="item in networks" :key="item" :value="item">{{ options.crypto_network_labels[item] }}</option>
                </select>
              </div>

              <ServiceFault v-model="fault" :options="options" :provider="options.crypto_asset_labels[asset] || options.providers[provider]" />
              <fieldset v-if="!asset && !fault.fault_service" class="topup-cases">
                <legend>{{ lab ? topUpText.testCase : common.scenario }} · {{ options.providers[provider] }}</legend>
                <label v-for="(item, index) in cases" :key="item.count || item.scenario + item.fault" class="topup-case">
                  <input v-model="caseIndex" type="radio" name="scenario" :value="index">
                  <span><strong>{{ item.label }}</strong><small>{{ item.help }}</small></span>
                </label>
              </fieldset>
              <details class="topup-next-key">
                <summary>{{ topUpText.newKey }}</summary>
                <label for="topup-key" class="visually-hidden">{{ topUpText.keyHeader }}</label>
                <input id="topup-key" class="code" :value="key" readonly>
              </details>
              <button class="primary">{{ lab ? topUpText.run : topUpText.create }}</button>
            </fieldset>
            <p class="form-help" role="status">{{ result }}</p>
          </form>
        </section>

        <section aria-labelledby="topup-detail-title">
          <h2 id="topup-detail-title">{{ common.topUpFlow }}</h2>
          <p v-if="!ready" class="muted" role="status">{{ topUpText.selectBuyer }}</p>
          <p v-else-if="!selectedId" class="muted" role="status">{{ topUpText.selectOrder }}</p>
          <p v-else-if="!uuid.test(selectedId)" class="errorlist" role="alert">{{ errors.missingTopUp }}</p>
          <p v-else-if="!detail && !detailPoll.error.value" class="muted" role="status">{{ topUpText.loadingOrder }}</p>
          <p v-if="detailPoll.error.value" class="errorlist" role="status">{{ detailPoll.error.value }}</p>
          <template v-if="detail">
            <div class="topup-detail-heading">
              <strong>{{ money(detail.amount, detail.currency) }}</strong>
              <span class="topup-state" :data-state="detail.state" role="status">{{ detail.state_label }}</span>
            </div>
            <dl class="account topup-identifiers">
              <dt>{{ common.provider }}</dt><dd>{{ providerLabel(detail) }}</dd>
              <template v-if="detail.provider_reference">
                <dt>{{ common.id }} {{ detail.provider_name }}</dt><dd class="code">{{ detail.provider_reference }}</dd>
              </template>
              <template v-if="detail.provider_status">
                <dt>{{ common.status }} {{ detail.provider_name }}</dt><dd class="code">{{ detail.provider_status }}</dd>
              </template>
              <dt>{{ common.scenario }}</dt><dd>{{ scenarioLabel(detail) }}</dd>
              <dt>{{ common.uuid }}</dt><dd class="code">{{ detail.id }}</dd>
              <dt>{{ topUpText.key }}</dt><dd class="code">{{ detail.key }}</dd>
            </dl>
            <button type="button" class="flow-open" @click="openFlow(detail.id)">{{ topUpText.diagram }}</button>
            <CryptoInvoice v-if="detail.crypto_invoice" ref="wallet" :key="buyer + ':' + detail.id"
              :invoice="detail.crypto_invoice" :payment-id="detail.id" :buyer-id="buyer" :lab="lab"
              :networks="options.crypto_networks" :network-labels="options.crypto_network_labels" @refresh="refresh" />
            <p v-if="lab && labResult" class="topup-run-result" role="status">{{ labResult }}</p>
            <ol class="topup-timeline" :aria-label="topUpText.timeline">
              <li v-for="(step, index) in detail.history" :key="index">
                <strong>{{ step.label || options.steps[step.kind] }}</strong>
                <time :datetime="step.created">{{ time(step.created) }}</time>
                <p>{{ step.reason }}</p>
              </li>
            </ol>
            <p v-if="!detail.history.length" class="muted form-help">{{ detail.reason }}</p>
            <div class="topup-replay">
              <h3>{{ topUpText.idempotency }}</h3>
              <div class="topup-actions">
                <button type="button" :disabled="posting" @click="replay(false)">{{ topUpText.replay }}</button>
                <button type="button" :disabled="posting" @click="replay(true)">{{ topUpText.checkConflict }}</button>
              </div>
              <p class="form-help" role="status">{{ replayResult }}</p>
            </div>
          </template>
        </section>
      </div>

      <section class="list" aria-labelledby="topup-journal-title">
        <h2 id="topup-journal-title">{{ topUpText.journal }}</h2>
        <p v-if="!ready" class="muted form-help" role="status">{{ topUpText.selectBuyer }}</p>
        <p v-else-if="journal.error.value" class="errorlist form-help" role="status">{{ journal.error.value }}</p>
        <p v-else-if="!rows.length" class="muted form-help" role="status">{{ journalLoaded ? topUpText.empty : topUpText.loadingJournal }}</p>
        <div v-if="rows.length" class="scroll">
          <table id="topup-journal" aria-labelledby="topup-journal-title">
            <thead><tr><th scope="col">{{ topUpText.order }}</th><th scope="col">{{ topUpText.date }}</th><th scope="col">{{ common.amount }}</th><th scope="col">{{ common.provider }}</th><th scope="col">{{ common.scenario }}</th><th scope="col">{{ common.status }}</th></tr></thead>
            <tbody>
              <tr v-for="item in rows" :key="item.id">
                <td><button type="button" :title="item.id" :aria-label="topUpText.order + ' ' + item.id" :aria-pressed="item.id === selectedId" @click="selectItem(item.id)">{{ shortId(item.id) }}</button>
                  <button class="flow-open" :aria-label="common.topUpFlow + ' ' + item.id" @click="selectItem(item.id); openFlow(item.id)">{{ common.flow }}</button></td>
                <td>{{ dateTime(item.created) }}</td><td>{{ money(item.amount, item.currency) }}</td>
                <td>{{ providerLabel(item) }}</td><td class="case-label">{{ scenarioLabel(item) }}</td>
                <td><span class="topup-state" :data-state="item.state">{{ item.state_label }}</span></td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </template>
  </div>
</template>
