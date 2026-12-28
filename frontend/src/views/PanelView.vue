<script setup>
import { computed, onScopeDispose, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { request, session, url } from '../api'
import { ErrorCode, HttpStatus, Operation, PaymentState, Provider, Role, Scenario } from '../codes'
import { integer, money, shortId, time } from '../format'
import { common } from '../messages/common'
import { errors } from '../messages/errors'
import { panelText, scenarioHelp } from '../messages/panel'
import { accountOptions, paymentDestination } from '../merchantAccounts'
import { merchantText } from '../messages/merchantAccounts'
import { usePolling } from '../usePolling'
import { useFlow } from '../useFlow'
import ServiceFault from '../components/ServiceFault.vue'
import { faultLabel } from '../messages/faults'
import FlowDialog from '../components/FlowDialog.vue'

const { flow, openFlow, traceSubmission } = useFlow()
const route = useRoute()
const administrator = computed(() => session.value?.administrator)
const account = computed(() => session.value?.account)
const isBuyer = computed(() => account.value?.role === Role.BUYER && !administrator.value)
const pageQuery = computed(() => administrator.value ? (route.query.page ?? '1') : '1')
const panel = ref()
const panelError = ref('')
const rows = ref([])
const pageLoaded = ref(false)
const selected = ref('')
const detail = ref()
const balances = ref({})
const buyer = ref('')
const merchant = ref('')
const amount = ref(12500)
const currency = ref('')
const fault = ref({})
const provider = ref(Provider.MOCK)
const merchantAccount = ref('')
const shop = computed(() => panel.value?.merchants.find(item => item.id === merchant.value))
const accounts = computed(() => accountOptions(shop.value, provider.value, currency.value))
const providers = computed(() => Object.fromEntries(
  Object.entries(panel.value?.providers || {}).filter(([code]) => code !== Provider.CRYPTO || shop.value?.accounts?.[code]?.length),
))
const scenario = ref(Scenario.TIMEOUT)
const key = ref(crypto.randomUUID())
let usedKey
const result = ref('')
const actionError = ref('')
const submitting = ref(false)
const reconciling = ref(false)
const actions = new AbortController()
onScopeDispose(() => actions.abort())

const hasOrderOptions = computed(() => panel.value?.merchants.length && (!administrator.value || panel.value.buyers.length))
const showBalances = computed(() => administrator.value ? hasOrderOptions.value : [Role.BUYER, Role.MERCHANT].includes(account.value?.role))

function counterparty(item) {
  const payer = item.buyer?.display_name || '—'
  return administrator.value ? payer + ' → ' + item.merchant.display_name : isBuyer.value ? item.merchant.display_name : payer
}

let pageController
onScopeDispose(() => pageController?.abort())
async function loadPanel() {
  pageController?.abort()
  const active = new AbortController()
  pageController = active
  const page = pageQuery.value
  const params = administrator.value ? { page } : {}
  panelError.value = ''
  pageLoaded.value = false
  try {
    const { data } = await request(url('/api/panel/', params), { signal: active.signal })
    if (active.signal.aborted) return
    panel.value = data
    if (!currency.value) currency.value = data.currencies[0]
    if (!merchant.value && administrator.value && route.query.merchant_account_id) {
      const target = paymentDestination(data.merchants, route.query)
      if (target) {
        merchant.value = target.merchant.id
        provider.value = target.provider
        merchantAccount.value = target.account.id
        if (target.account.currency) currency.value = target.account.currency
        scenario.value = Scenario.SUCCESS
      } else {
        panelError.value = merchantText.missingAccount
      }
    } else if (!merchant.value) merchant.value = data.merchants[0]?.id || ''
    if (administrator.value) {
      const { data: payments } = await request(url('/api/payments/', params), { signal: active.signal })
      if (!active.signal.aborted) rows.value = payments
    }
    if (!active.signal.aborted) pageLoaded.value = true
  } catch (error) {
    if (!active.signal.aborted) panelError.value = error.message
  }
}

const journal = usePolling(async signal => {
  const { data } = await request('/api/payments/', { signal })
  if (!signal.aborted) rows.value = data
})
const balancePoll = usePolling(async signal => {
  if (!showBalances.value || (administrator.value && !buyer.value)) return
  const params = administrator.value ? { buyer_id: buyer.value } : {}
  const { data } = await request(url('/api/balances/', params), { signal })
  if (!signal.aborted) balances.value = Object.fromEntries(data.map(row => [row.currency, row]))
})
const detailPoll = usePolling(async signal => {
  if (!selected.value) return
  const { data } = await request('/api/payments/' + selected.value + '/', { signal })
  if (!signal.aborted) detail.value = data
})

watch(pageQuery, () => {
  rows.value = []
  selected.value = ''
  void loadPanel()
}, { immediate: true })
if (!administrator.value) journal.restart()
watch([showBalances, buyer], () => {
  balances.value = {}
  balancePoll.restart()
}, { immediate: true })
watch(buyer, () => { result.value = '' })
watch(selected, () => {
  detail.value = undefined
  actionError.value = ''
  detailPoll.restart()
})

function newKey() {
  key.value = crypto.randomUUID()
  result.value = ''
}

watch(providers, names => {
  if (!names[provider.value]) provider.value = Provider.MOCK
})
watch(accounts, options => {
  if (!options?.some(item => item.id === merchantAccount.value)) merchantAccount.value = options?.[0]?.id || ''
})
watch([merchant, merchantAccount, provider, fault], () => {
  if (key.value === usedKey) newKey()
})

function showPayment(id) {
  usedKey = key.value
  selected.value = id
  if (administrator.value) void loadPanel()
  else journal.refresh()
  balancePoll.refresh()
  detailPoll.refresh()
}

async function submitPayment() {
  if (submitting.value) return
  submitting.value = true
  result.value = panelText.sending
  const body = {
    amount: amount.value, currency: currency.value, merchant_id: merchant.value, provider: provider.value,
    scenario: fault.value.fault_service ? Scenario.SUCCESS : scenario.value, ...fault.value,
  }
  if (merchantAccount.value) body.merchant_account_id = merchantAccount.value
  if (administrator.value) body.buyer_id = buyer.value
  try {
    const { data, status } = await traceSubmission(body, () =>
      request('/api/payments/', { body, key: key.value, signal: actions.signal }))
    if (actions.signal.aborted) return
    showPayment(data.id)
    result.value = (status === HttpStatus.CREATED ? panelText.created : panelText.replayed) + ' · ' + shortId(data.id)
  } catch (error) {
    if (!actions.signal.aborted) {
      if (error.data?.code === ErrorCode.SERVICE_FAULT && error.data.operation_id) showPayment(error.data.operation_id)
      result.value = error.data?.code === ErrorCode.IDEMPOTENCY_CONFLICT ? errors.conflict(error.message) : error.message
    }
  } finally {
    submitting.value = false
  }
}

async function reconcile() {
  if (reconciling.value) return
  reconciling.value = true
  actionError.value = ''
  const paymentId = selected.value
  try {
    await request('/api/payments/' + paymentId + '/reconcile/', { body: {}, signal: actions.signal })
    if (selected.value === paymentId) detailPoll.refresh()
  } catch (error) {
    if (!actions.signal.aborted && selected.value === paymentId) actionError.value = error.message
  } finally {
    reconciling.value = false
  }
}
</script>

<template>
  <FlowDialog v-if="flow" :run="flow" :kind="Operation.PAYMENTS" :provider-name="panel.providers[flow.body?.provider]" @close="flow = null" />
  <h1>{{ panelText.heading }}</h1>
  <p class="muted">{{ administrator ? session.username + ' · ' + panelText.administrator : account?.display_name + ' · ' + account?.role_label }}</p>
  <p v-if="panelError" class="errorlist" role="alert">{{ panelError }} <button @click="loadPanel">{{ common.retry }}</button></p>
  <p v-else-if="!panel" role="status">{{ panelText.loading }}</p>

  <template v-if="panel">
    <div :class="{ grid: panel.can_create }">
      <section v-if="panel.can_create">
        <h2>{{ panelText.newPayment }}</h2>
        <form v-if="hasOrderOptions" @submit.prevent="submitPayment">
          <template v-if="administrator">
            <label for="buyer">{{ common.buyer }}</label>
            <select id="buyer" v-model="buyer" required :disabled="submitting">
              <option value="">{{ common.selectBuyer }}</option>
              <option v-for="item in panel.buyers" :key="item.id" :value="item.id">{{ item.display_name }} ({{ item.username }})</option>
            </select>
          </template>
          <label for="merchant">{{ common.merchant }}</label>
          <select id="merchant" v-model="merchant" required :disabled="submitting">
            <option v-for="item in panel.merchants" :key="item.id" :value="item.id">{{ item.display_name }}</option>
          </select>
          <p v-if="administrator && merchant" class="form-help">
            <RouterLink :to="{ name: 'merchantAccounts', query: { merchant_id: merchant } }">{{ merchantText.manage }}</RouterLink>
          </p>
          <div class="pair">
            <div><label for="amount">{{ panelText.minorAmount }}</label><input id="amount" v-model.number="amount" type="number" min="1" max="1000000000000" required :disabled="submitting"></div>
            <div><label for="currency">{{ common.currency }}</label><select id="currency" v-model="currency" :disabled="submitting"><option v-for="item in panel.currencies" :key="item">{{ item }}</option></select></div>
          </div>
          <label for="payment-provider">{{ common.provider }}</label>
          <select id="payment-provider" v-model="provider" :disabled="submitting">
            <option v-for="(name, code) in providers" :key="code" :value="code">{{ name }}</option>
          </select>
          <template v-if="accounts?.length">
            <label for="merchant-account">{{ merchantText.recipient }}</label>
            <select id="merchant-account" v-model="merchantAccount" :disabled="submitting" required>
              <option v-for="item in accounts" :key="item.id" :value="item.id">{{ item.label }} · {{ shortId(item.id) }}</option>
            </select>
            <p class="muted form-help">{{ merchantText.verification }}</p>
          </template>
          <p v-else-if="accounts" class="errorlist" role="status">{{ merchantText.unavailable }}</p>
          <ServiceFault v-model="fault" :options="panel" :provider="panel.providers[provider]" :disabled="submitting" />
          <div v-if="!fault.fault_service">
            <label for="scenario">{{ panelText.scenario }}</label>
            <select id="scenario" v-model="scenario" aria-describedby="scenario-help" :disabled="submitting">
              <option v-for="(label, value) in panel.scenarios" :key="value" :value="value">{{ label }}</option>
            </select>
            <p id="scenario-help" class="muted form-help">{{ scenarioHelp[scenario] }}</p>
          </div>
          <label for="key">{{ common.key }}</label>
          <div class="key">
            <input id="key" v-model="key" required maxlength="96" pattern="[A-Za-z0-9_.:\-]{1,96}" aria-describedby="key-help" :disabled="submitting">
            <button type="button" :disabled="submitting" @click="newKey">{{ panelText.change }}</button>
          </div>
          <p id="key-help" class="muted form-help">{{ panelText.keyHelp }}</p>
          <button class="primary" :disabled="submitting || accounts?.length === 0">{{ panelText.submit }}</button>
          <p class="form-help" role="status">{{ result }}</p>
        </form>
        <p v-else>{{ panel.merchants.length ? panelText.noBuyers : panelText.noMerchants }}</p>
      </section>

      <div>
        <section v-if="showBalances" class="balances" aria-labelledby="balance-title">
          <h2 id="balance-title">{{ administrator ? panelText.buyerBalance : panelText.balance }}</h2>
          <p class="muted form-help">{{ panelText.balanceUnits }}</p>
          <p v-if="administrator && !buyer" class="muted" role="status">{{ panelText.selectBuyer }}</p>
          <p v-else-if="balancePoll.error.value" class="muted" role="status">{{ balancePoll.error.value }}</p>
          <p v-else-if="!Object.keys(balances).length" class="muted" role="status">{{ common.loadingBalance }}</p>
          <div class="scroll">
            <table aria-labelledby="balance-title">
              <thead><tr><th scope="col">{{ common.currency }}</th><th scope="col">{{ panelText.available }}</th><th v-if="panel.can_create" scope="col">{{ panelText.reserved }}</th></tr></thead>
              <tbody>
                <tr v-for="item in panel.currencies" :key="item">
                  <th scope="row">{{ item }}</th>
                  <td>{{ balances[item] ? integer(balances[item].available) : '—' }}</td>
                  <td v-if="panel.can_create">{{ balances[item] ? integer(balances[item].reserved) : '—' }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-if="!panel.can_create"><RouterLink :to="{ name: 'profile' }">{{ merchantText.link }}</RouterLink></p>
          <p v-if="isBuyer"><RouterLink :to="{ name: 'topups' }">{{ panelText.fund }}</RouterLink></p>
        </section>

        <section>
          <h2>{{ panelText.history }}</h2>
          <div class="code">{{ selected || panelText.selectPayment }}</div>
          <p v-if="selected && !detail && !detailPoll.error.value" role="status">{{ common.loadingHistory }}</p>
          <template v-if="detail">
            <button type="button" class="flow-open" @click="openFlow(detail.id)">{{ common.paymentFlow }}</button>
            <p>{{ counterparty(detail) }} · {{ panel.states[detail.state] }} · {{ panelText.counts(detail.charges, detail.checks) }}</p>
            <p class="muted">{{ faultLabel(detail, panel) || (detail.provider_name + ' · ' + panel.scenarios[detail.scenario]) }}</p>
            <div v-if="detail.merchant_account_id">
              <strong>{{ merchantText.recipient }}</strong> · {{ detail.merchant_account_label }} · {{ shortId(detail.merchant_account_id) }}
              <div v-if="detail.provider_reference" class="code" style="overflow-wrap:anywhere">
                {{ detail.provider_reference }} {{ detail.provider_status }}
              </div>
            </div>
            <ol>
              <li v-for="(entry, index) in detail.history" :key="index">
                {{ time(entry.created) }} · {{ entry.reason }}
                <div v-if="entry.buyer_balance_after != null">
                  <strong>{{ panelText.debit }} −{{ money(detail.amount, detail.currency) }}</strong>
                  <br>{{ panelText.after }} · {{ money(entry.buyer_balance_after, detail.currency) }}
                </div>
              </li>
            </ol>
            <p v-if="detail.webhooks.length" class="muted">
              {{ detail.webhooks.map(hook => panelText.webhook(shortId(hook.event_id), hook.deliveries)).join(' / ') }}
            </p>
            <RouterLink v-if="detail.diagnostics_url" :to="detail.diagnostics_url">{{ panelText.diagnostics }}</RouterLink>
            <button v-else-if="!isBuyer && [PaymentState.REVIEW, PaymentState.UNKNOWN].includes(detail.state)" :disabled="reconciling" @click="reconcile">{{ panelText.reconcile }}</button>
          </template>
          <p v-if="actionError || detailPoll.error.value" class="errorlist" role="alert">{{ actionError || detailPoll.error.value }}</p>
        </section>
      </div>
    </div>

    <section v-if="pageLoaded" class="list">
      <h2>{{ administrator ? panelText.allPayments : panelText.journal }} <span class="tag">{{ administrator ? panelText.total : panelText.initialTotal }} · {{ panel.total }}</span></h2>
      <p v-if="journal.error.value" class="errorlist" role="status">{{ journal.error.value }}</p>
      <div class="scroll">
        <table>
          <thead><tr>
            <th scope="col">{{ common.id }}</th>
            <th v-if="!isBuyer" scope="col">{{ common.buyer }}</th>
            <th v-if="administrator || isBuyer" scope="col">{{ common.merchant }}</th>
            <th scope="col">{{ common.amount }}</th><th scope="col">{{ common.provider }}</th><th scope="col">{{ common.scenario }}</th><th scope="col">{{ common.status }}</th><th scope="col">{{ common.attempts }}</th>
          </tr></thead>
          <tbody>
            <tr v-for="item in rows" :key="item.id">
              <td><button :aria-pressed="item.id === selected" @click="selected = item.id">{{ shortId(item.id) }}</button>
                <button class="flow-open" :aria-label="common.paymentFlow + ' ' + item.id" @click="selected = item.id; openFlow(item.id)">{{ common.flow }}</button></td>
              <td v-if="!isBuyer">{{ item.buyer?.display_name || '—' }}</td>
              <td v-if="administrator || isBuyer">{{ item.merchant.display_name }}</td>
              <td>{{ money(item.amount, item.currency) }}</td><td>{{ item.provider_name }}</td><td class="case-label">{{ faultLabel(item, panel) || panel.scenarios[item.scenario] }}</td>
              <td>{{ panel.states[item.state] }}</td><td>{{ item.charges }} / {{ item.checks }}</td>
            </tr>
            <tr v-if="!rows.length"><td :colspan="administrator ? 8 : 7">{{ panelText.empty }}</td></tr>
          </tbody>
        </table>
      </div>
      <nav v-if="panel.page?.pages > 1" class="pagination" :aria-label="panelText.pages">
        <RouterLink v-if="panel.page.number > 1" :to="{ query: { page: panel.page.number - 1 } }">{{ panelText.previous }}</RouterLink>
        <span>{{ panelText.page(panel.page.number, panel.page.pages) }}</span>
        <RouterLink v-if="panel.page.number < panel.page.pages" :to="{ query: { page: panel.page.number + 1 } }">{{ panelText.next }}</RouterLink>
      </nav>
    </section>
  </template>
</template>
