<script setup>
import { computed, onMounted, onScopeDispose, ref } from 'vue'
import { request, url } from '../api'
import { Provider } from '../codes'
import { accountChanges, exampleDetails } from '../merchantAccounts'
import { common } from '../messages/common'
import { merchantText as text } from '../messages/merchantAccounts'

const endpoint = '/api/merchant-accounts/'
const props = defineProps({ merchant: Object, accountId: String, startNew: Boolean })
const emit = defineEmits(['close'])
const controller = new AbortController()
onScopeDispose(() => controller.abort())
const options = ref()
const draft = ref()
const error = ref('')
const saved = ref(false)
const saving = ref(false)
const canEditRecipient = computed(() => !draft.value.id || (props.merchant && !draft.value.in_use))
const fields = computed(() => Object.keys(draft.value.details).filter(key => !['network', 'asset'].includes(key)))

async function load() {
  error.value = ''
  try {
    const target = url(endpoint, { merchant_id: props.merchant?.id })
    const { data } = await request(target, { signal: controller.signal })
    if (controller.signal.aborted) return
    options.value = data
    if (props.accountId) {
      const item = data.accounts.find(account => account.id === props.accountId)
      if (item) edit(item)
      else error.value = text.missingAccount
    } else if (props.startNew || !data.accounts.length) edit()
  } catch (failure) {
    if (!controller.signal.aborted) error.value = failure.message
  }
}
onMounted(load)

function edit(item) {
  saved.value = false
  error.value = ''
  const provider = props.merchant ? Provider.CRYPTO : Provider.PAYPAL
  draft.value = item ? { ...item, details: { ...item.details } } : {
    provider, label: '', currency: '', details: exampleDetails(provider),
    active: true, receipt_mode: 'normal', pending_checks: 0,
  }
}

function close() {
  draft.value = null
  error.value = ''
  emit('close')
}

function fill() {
  const { provider, details } = draft.value
  draft.value.details = exampleDetails(provider, details.asset, details.network)
}

function changeProvider() {
  draft.value.details = exampleDetails(draft.value.provider)
  if (draft.value.provider === Provider.WISE && !draft.value.currency) draft.value.currency = 'USD'
}

function changeAsset() {
  const details = draft.value.details
  details.network = options.value.networks[details.asset][0]
  fill()
}

async function save() {
  if (saving.value) return
  saving.value = true
  error.value = ''
  const { id } = draft.value
  const items = options.value.accounts
  const index = items.findIndex(item => item.id === id)
  const body = id ? accountChanges(items[index], draft.value) : { ...draft.value }
  if (props.merchant) body.merchant_id = props.merchant.id
  try {
    const { data } = await request(id ? endpoint + id + '/' : endpoint, {
      body, method: id ? 'PATCH' : 'POST', signal: controller.signal,
    })
    if (controller.signal.aborted) return
    if (id) items.splice(index, 1, data)
    else items.push(data)
    close()
    saved.value = true
  } catch (failure) {
    if (!controller.signal.aborted) error.value = failure.message
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <section class="list" aria-labelledby="merchant-accounts-title">
    <h2 id="merchant-accounts-title">{{ text.title }}</h2>
    <strong v-if="merchant">{{ text.forMerchant(merchant.display_name) }}</strong>
    <p class="muted">{{ text.info }}</p>
    <template v-if="options">
      <div v-if="!draft" class="actions">
        <button class="primary" type="button" @click="edit()">{{ text.newAccount }}</button>
        <span v-if="saved" role="status">{{ text.saved }}</span>
      </div>
      <div v-if="!draft && options.accounts.length" class="accounts">
        <article v-for="item in options.accounts" :key="item.id">
          <div>
            <strong>{{ options.providers[item.provider] }} · {{ item.label }}</strong>
            <span class="tag" :class="{ disabled: !item.active }">{{ item.active ? item.currency || text.allCurrencies : text.disabled }}</span>
          </div>
          <div v-if="item.provider === Provider.CRYPTO" class="destination">
            {{ item.details.asset }} · {{ item.details.network }} · {{ item.details.address }}
          </div>
          <div v-else-if="item.provider === Provider.WISE" class="destination">
            {{ text.fields.profile_id }} {{ item.details.profile_id }} · {{ text.fields.balance_id }} {{ item.details.balance_id }}
          </div>
          <div v-else class="destination">
            <div v-if="item.details.merchant_id">{{ text.fields.merchant_id }} {{ item.details.merchant_id }}</div>
            {{ item.details.email || item.details.email_address || item.details.account_id }}
          </div>
          <div class="code">{{ item.id }}</div>
          <div class="muted">{{ text.modeLabel }} · {{ options.receipt_modes[item.receipt_mode] }}</div>
          <small v-if="item.pending_checks">{{ text.pendingCount(item.pending_checks) }}</small>
          <div class="account-actions">
            <button type="button" :aria-label="text.edit + ' ' + item.label" @click="edit(item)">{{ text.edit }}</button>
            <RouterLink v-if="merchant && item.active"
              :to="{ name: 'panel', query: { merchant_id: merchant.id, merchant_account_id: item.id } }">
              {{ text.testPayment }}
            </RouterLink>
          </div>
        </article>
      </div>
      <p v-if="!options.accounts.length" class="muted">{{ text.empty }}</p>
      <form v-if="draft" @submit.prevent="save">
        <fieldset :disabled="saving">
          <legend>{{ draft.id ? options.providers[draft.provider] + ' · ' + text.edit : text.newAccount }}</legend>
          <div class="charts">
            <div>
              <div class="pair">
                <label>{{ common.provider }}
                  <select id="account-provider" v-model="draft.provider" :disabled="!!draft.id" @change="changeProvider">
                    <option v-for="(name, code) in options.providers" :key="code" :value="code">{{ name }}</option>
                  </select>
                </label>
                <label>{{ common.currency }}
                  <select id="account-currency" v-model="draft.currency" :disabled="!canEditRecipient">
                    <option v-if="draft.provider !== Provider.WISE" value="">{{ text.allCurrencies }}</option>
                    <option v-for="currency in options.currencies" :key="currency">{{ currency }}</option>
                  </select>
                </label>
              </div>
              <label>{{ text.label }}<input v-model.trim="draft.label" maxlength="64" required></label>
              <div v-if="draft.provider === Provider.CRYPTO" class="pair">
                <label>{{ text.fields.asset }}
                  <select v-model="draft.details.asset" :disabled="!canEditRecipient" @change="changeAsset">
                    <option v-for="asset in Object.keys(options.networks)" :key="asset">{{ asset }}</option>
                  </select>
                </label>
                <label>{{ text.fields.network }}
                  <select v-model="draft.details.network" :disabled="!canEditRecipient" @change="fill">
                    <option v-for="network in options.networks[draft.details.asset]" :key="network">{{ network }}</option>
                  </select>
                </label>
              </div>
              <label v-for="key in fields" :key="key">{{ text.fields[key] }}
                <input v-model.trim="draft.details[key]" :readonly="!canEditRecipient" autocomplete="off"
                  :type="key.startsWith('email') ? 'email' : 'text'" required>
              </label>
              <p v-if="canEditRecipient && draft.provider === Provider.CRYPTO" class="muted form-help">{{ text.networkHint(draft.details.network) }}</p>
              <p v-if="draft.id" class="muted form-help">{{ canEditRecipient ? text.unused : text.readOnly }}</p>
              <button v-if="canEditRecipient" type="button" @click="fill">{{ text.example }}</button>
            </div>
            <div>
              <label>{{ text.mode }}
                <select v-model="draft.receipt_mode">
                  <option v-for="(name, code) in options.receipt_modes" :key="code" :value="code">{{ name }}</option>
                </select>
              </label>
              <label>{{ text.delay }}
                <input v-model.number="draft.pending_checks" type="number" min="0" max="6" step="1" required>
              </label>
              <p class="muted form-help">{{ text.help }}</p>
              <label class="enabled"><input v-model="draft.active" type="checkbox">{{ text.active }}</label>
              <button class="primary">{{ draft.id ? text.save : text.add }}</button>
              <button type="button" @click="close">{{ text.cancel }}</button>
            </div>
          </div>
        </fieldset>
      </form>
    </template>
    <p v-else-if="!error" role="status">{{ common.loading }}</p>
    <p v-if="error" class="errorlist" role="alert">
      {{ error }} <button v-if="!options" type="button" @click="load">{{ common.retry }}</button>
    </p>
  </section>
</template>

<style scoped>
.accounts { display: grid; gap: .75rem; grid-template-columns: repeat(auto-fit, minmax(min(100%, 20rem), 1fr)); }
.actions, .account-actions { display: flex; flex-wrap: wrap; align-items: center; gap: .75rem; }
.actions { margin-bottom: 1rem; }
.account-actions { margin-top: auto; padding-top: .75rem; }
.actions button, .account-actions button { margin: 0; }
article { display: flex; flex-direction: column; padding: 1rem; background: #f5f8f5; border-radius: .6rem; overflow-wrap: anywhere; }
.tag { margin-left: .5rem; display: inline-block; }
.tag.disabled { background: #e3e6e4; color: #4e5350; }
.code { margin: .5rem 0; }
.destination { margin-top: .5rem; }
fieldset { min-width: 0; margin: 1rem 0 0; padding: 0; border: 0; }
legend { padding: 0; font-weight: 650; font-size: 1.1rem; }
.charts { margin-bottom: 0; }
.charts > div, .pair > label { min-width: 0; }
label > :is(select, input) { font-weight: 400; margin-top: .25rem; }
input:read-only { background: #f5f8f5; }
.enabled { display: flex; gap: .5rem; align-items: center; }
.enabled input { width: 1em; height: 1em; accent-color: var(--green); }
button { margin: .75rem .5rem 0 0; }
small { display: block; }
@media (max-width: 520px) { .pair { grid-template-columns: 1fr; gap: 0; } }
</style>
