<script setup>
import { computed, onScopeDispose, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { request, session, url } from '../api'
import { integer, money, shortId, time } from '../format'
import { usePolling } from '../usePolling'
import { useFlow } from '../useFlow'
import FlowDialog from '../components/FlowDialog.vue'

const { flow, openFlow, traceSubmission } = useFlow()
const route = useRoute()
const administrator = computed(() => session.value?.administrator)
const account = computed(() => session.value?.account)
const isBuyer = computed(() => account.value?.role === 'buyer' && !administrator.value)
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
const currency = ref('RUB')
const scenario = ref('timeout')
const key = ref(crypto.randomUUID())
const result = ref('')
const actionError = ref('')
const submitting = ref(false)
const reconciling = ref(false)
const actions = new AbortController()
onScopeDispose(() => actions.abort())

const hasOrderOptions = computed(() => panel.value?.merchants.length && (!administrator.value || panel.value.buyers.length))
const showBalances = computed(() => administrator.value ? hasOrderOptions.value : ['buyer', 'merchant'].includes(account.value?.role))
const help = {
  success: 'PSP сразу подтверждает оплату.',
  decline: 'PSP отклоняет платёж. Резерв возвращается на доступный баланс.',
  timeout: 'PSP проведёт списание, а ответ придёт после таймаута. Сверка найдёт оплату.',
  '5xx': 'Первый запрос получит HTTP 503. Сверка проверит, было ли списание, перед повтором.',
  rate_limit: 'Первый запрос получит HTTP 429. Повтор дождётся интервала, заданного PSP.',
  duplicate: 'PSP дважды доставит одно событие. В истории останется одна квитанция с двумя доставками.',
}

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
    if (!merchant.value) merchant.value = data.merchants[0]?.id || ''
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

async function submitPayment() {
  if (submitting.value) return
  submitting.value = true
  result.value = 'Отправка…'
  const body = { amount: amount.value, currency: currency.value, scenario: scenario.value, merchant_id: merchant.value }
  if (administrator.value) body.buyer_id = buyer.value
  try {
    const { data, status } = await traceSubmission(body, () =>
      request('/api/payments/', { body, key: key.value, signal: actions.signal }))
    if (actions.signal.aborted) return
    selected.value = data.id
    result.value = (status === 201 ? 'Платёж создан' : 'Повтор запроса · тот же платёж') + ' · ' + shortId(data.id)
    if (administrator.value) void loadPanel()
    else journal.refresh()
    balancePoll.refresh()
    detailPoll.refresh()
  } catch (error) {
    if (!actions.signal.aborted) {
      result.value = (error.data?.code === 'idempotency_conflict' ? 'Конфликт ключа · ' : '') + error.message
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
  <FlowDialog v-if="flow" :run="flow" kind="payments" @close="flow = null" />
  <h1>Управление платежами</h1>
  <p class="muted">{{ administrator ? session.username + ' · Администратор' : account?.display_name + ' · ' + account?.role_label }}</p>
  <p v-if="panelError" class="errorlist" role="alert">{{ panelError }} <button @click="loadPanel">Повторить</button></p>
  <p v-else-if="!panel" role="status">Загрузка панели…</p>

  <template v-if="panel">
    <div :class="{ grid: panel.can_create }">
      <section v-if="panel.can_create">
        <h2>Новый тестовый платёж</h2>
        <form v-if="hasOrderOptions" @submit.prevent="submitPayment">
          <template v-if="administrator">
            <label for="buyer">Покупатель</label>
            <select id="buyer" v-model="buyer" required :disabled="submitting">
              <option value="">Выберите покупателя</option>
              <option v-for="item in panel.buyers" :key="item.id" :value="item.id">{{ item.display_name }} ({{ item.username }})</option>
            </select>
          </template>
          <label for="merchant">Мерчант</label>
          <select id="merchant" v-model="merchant" required :disabled="submitting">
            <option v-for="item in panel.merchants" :key="item.id" :value="item.id">{{ item.display_name }}</option>
          </select>
          <div class="pair">
            <div><label for="amount">Сумма в копейках / центах</label><input id="amount" v-model.number="amount" type="number" min="1" max="1000000000000" required :disabled="submitting"></div>
            <div><label for="currency">Валюта</label><select id="currency" v-model="currency" :disabled="submitting"><option v-for="item in panel.currencies" :key="item">{{ item }}</option></select></div>
          </div>
          <label for="scenario">Сценарий PSP</label>
          <select id="scenario" v-model="scenario" aria-describedby="scenario-help" :disabled="submitting">
            <option v-for="(label, value) in panel.scenarios" :key="value" :value="value">{{ label }}</option>
          </select>
          <p id="scenario-help" class="muted form-help">{{ help[scenario] }}</p>
          <label for="key">Ключ идемпотентности</label>
          <div class="key">
            <input id="key" v-model="key" required maxlength="96" pattern="[A-Za-z0-9_.:\-]{1,96}" aria-describedby="key-help" :disabled="submitting">
            <button type="button" :disabled="submitting" @click="newKey">Сменить</button>
          </div>
          <p id="key-help" class="muted form-help">Отправьте те же параметры с тем же ключом, чтобы проверить повтор.</p>
          <button class="primary" :disabled="submitting">Отправить платёж</button>
          <p class="form-help" role="status">{{ result }}</p>
        </form>
        <p v-else>{{ panel.merchants.length ? 'Покупатели пока недоступны.' : 'Мерчанты пока недоступны.' }}</p>
      </section>

      <div>
        <section v-if="showBalances" class="balances" aria-labelledby="balance-title">
          <h2 id="balance-title">{{ administrator ? 'Тестовый баланс покупателя' : 'Тестовый баланс' }}</h2>
          <p class="muted form-help">Суммы в копейках или центах</p>
          <p v-if="administrator && !buyer" class="muted" role="status">Выберите покупателя, чтобы увидеть баланс.</p>
          <p v-else-if="balancePoll.error.value" class="muted" role="status">{{ balancePoll.error.value }}</p>
          <p v-else-if="!Object.keys(balances).length" class="muted" role="status">Загрузка баланса…</p>
          <div class="scroll">
            <table aria-labelledby="balance-title">
              <thead><tr><th scope="col">Валюта</th><th scope="col">Доступно</th><th v-if="panel.can_create" scope="col">В резерве</th></tr></thead>
              <tbody>
                <tr v-for="item in panel.currencies" :key="item">
                  <th scope="row">{{ item }}</th>
                  <td>{{ balances[item] ? integer(balances[item].available) : '—' }}</td>
                  <td v-if="panel.can_create">{{ balances[item] ? integer(balances[item].reserved) : '—' }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-if="isBuyer"><RouterLink :to="{ name: 'topups' }">Пополнить</RouterLink></p>
        </section>

        <section>
          <h2>История платежа</h2>
          <div class="code">{{ selected || 'Выберите платёж в журнале.' }}</div>
          <p v-if="selected && !detail && !detailPoll.error.value" role="status">Загрузка истории…</p>
          <template v-if="detail">
            <button type="button" class="flow-open" @click="openFlow(detail.id)">Ход платежа</button>
            <p>{{ counterparty(detail) }} · {{ panel.states[detail.state] }} · запросов списания {{ detail.charges }} · сверок {{ detail.checks }}</p>
            <ol><li v-for="(entry, index) in detail.history" :key="index">{{ time(entry.created) }} · {{ entry.reason }}</li></ol>
            <p v-if="detail.webhooks.length" class="muted">
              {{ detail.webhooks.map(hook => 'Webhook ' + shortId(hook.event_id) + ' · доставок ' + hook.deliveries).join(' / ') }}
            </p>
            <RouterLink v-if="detail.diagnostics_url" :to="detail.diagnostics_url">Открыть диагностику платежа</RouterLink>
            <button v-else-if="!isBuyer && ['review', 'unknown'].includes(detail.state)" :disabled="reconciling" @click="reconcile">Запросить сверку</button>
          </template>
          <p v-if="actionError || detailPoll.error.value" class="errorlist" role="alert">{{ actionError || detailPoll.error.value }}</p>
        </section>
      </div>
    </div>

    <section v-if="pageLoaded" class="list">
      <h2>{{ administrator ? 'Общий журнал' : 'Журнал' }} <span class="tag">{{ administrator ? 'Всего' : 'Всего при открытии' }} · {{ panel.total }}</span></h2>
      <p v-if="journal.error.value" class="errorlist" role="status">{{ journal.error.value }}</p>
      <div class="scroll">
        <table>
          <thead><tr>
            <th scope="col">ID</th>
            <th v-if="!isBuyer" scope="col">Покупатель</th>
            <th v-if="administrator || isBuyer" scope="col">Мерчант</th>
            <th scope="col">Сумма</th><th scope="col">Сценарий</th><th scope="col">Статус</th><th scope="col">Попытки / сверки</th>
          </tr></thead>
          <tbody>
            <tr v-for="item in rows" :key="item.id">
              <td><button :aria-pressed="item.id === selected" @click="selected = item.id">{{ shortId(item.id) }}</button>
                <button class="flow-open" :aria-label="'Ход платежа ' + item.id" @click="selected = item.id; openFlow(item.id)">Ход</button></td>
              <td v-if="!isBuyer">{{ item.buyer?.display_name || '—' }}</td>
              <td v-if="administrator || isBuyer">{{ item.merchant.display_name }}</td>
              <td>{{ money(item.amount, item.currency) }}</td><td>{{ panel.scenarios[item.scenario] }}</td>
              <td>{{ panel.states[item.state] }}</td><td>{{ item.charges }} / {{ item.checks }}</td>
            </tr>
            <tr v-if="!rows.length"><td :colspan="administrator ? 7 : 6">Платежей пока нет</td></tr>
          </tbody>
        </table>
      </div>
      <nav v-if="panel.page?.pages > 1" class="pagination" aria-label="Страницы журнала">
        <RouterLink v-if="panel.page.number > 1" :to="{ query: { page: panel.page.number - 1 } }">Назад</RouterLink>
        <span>Страница {{ panel.page.number }} из {{ panel.page.pages }}</span>
        <RouterLink v-if="panel.page.number < panel.page.pages" :to="{ query: { page: panel.page.number + 1 } }">Дальше</RouterLink>
      </nav>
    </section>
  </template>
</template>
