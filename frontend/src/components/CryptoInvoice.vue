<script setup>
import { computed, onMounted, onScopeDispose, ref } from 'vue'
import { request, url } from '../api'

const props = defineProps({
  invoice: { type: Object, required: true },
  paymentId: { type: String, required: true },
  buyerId: { type: String, default: '' },
  networks: { type: Object, required: true },
  networkLabels: { type: Object, required: true },
  lab: Boolean,
})
const emit = defineEmits(['refresh'])
const wallet = ref()
const address = ref()
const copyStatus = ref('')
const walletStatus = ref('')
const sending = ref(false)
const transferId = ref('')
const asset = ref('')
const network = ref('')
const amount = ref('')
const now = ref(Date.now())
const controller = new AbortController()
let timer
let dialogId

onMounted(() => { timer = setInterval(() => { now.value = Date.now() }, 1000) })
onScopeDispose(() => {
  controller.abort()
  clearInterval(timer)
})

const labels = {
  creating: 'Готовим счёт…',
  awaiting_transfer: 'Ожидаем перевод из тестового кошелька.',
  confirming: 'Перевод обнаружен. Ожидаем подтверждения.',
  confirmed: 'Перевод подтверждён.',
  expired: 'Срок счёта истёк.',
}
const waiting = computed(() => props.invoice.status === 'awaiting_transfer')
const remaining = computed(() => waiting.value ? Math.max(0, Math.ceil((Date.parse(props.invoice.expires_at) - now.value) / 1000)) : 0)
const expiry = computed(() => remaining.value
  ? 'До истечения ' + Math.floor(remaining.value / 60) + ':' + String(remaining.value % 60).padStart(2, '0')
  : 'Срок счёта истёк. Ожидаем сверку.')
const receipt = computed(() => props.invoice.transfer_id || transferId.value)

async function copyAddress() {
  try {
    await navigator.clipboard.writeText(props.invoice.destination)
    copyStatus.value = 'Тестовый адрес скопирован.'
  } catch {
    address.value?.select()
    copyStatus.value = 'Скопируйте выделенный адрес.'
  }
}

function openWallet() {
  if (!remaining.value || receipt.value || sending.value) return
  asset.value = props.invoice.asset
  network.value = props.invoice.network
  amount.value = props.invoice.amount
  walletStatus.value = ''
  wallet.value.showModal()
  dialogId = crypto.randomUUID()
  recordWalletEvent('opened', dialogId)
}

defineExpose({ openWallet, canOpen: computed(() => remaining.value && !receipt.value && !sending.value) })

function walletClosed() {
  if (!dialogId) return
  recordWalletEvent('closed', dialogId)
  dialogId = undefined
}

function recordWalletEvent(kind, id) {
  const path = '/api/topups/' + encodeURIComponent(props.paymentId) + '/wallet-activity/'
  request(url(path, { buyer_id: props.buyerId }), {
    body: { kind, dialog_id: id },
    keepalive: true,
  }).catch(() => {})
}

async function sendTransfer() {
  if (sending.value || !waiting.value || receipt.value) return
  sending.value = true
  walletStatus.value = 'Отправляем тестовый перевод…'
  const body = {
    asset: asset.value, network: network.value, amount: amount.value, destination: props.invoice.destination,
  }
  try {
    const path = '/api/topups/' + encodeURIComponent(props.paymentId) + '/simulate-transfer/'
    const { data } = await request(url(path, { buyer_id: props.buyerId }), { body, signal: controller.signal })
    if (controller.signal.aborted) return
    transferId.value = data.transfer_id
    walletStatus.value = 'Перевод отправлен · ' + data.transfer_id
    emit('refresh')
  } catch (error) {
    if (!controller.signal.aborted) {
      walletStatus.value = error.status ? error.message : 'Ответ потерян. Повторите перевод с теми же реквизитами.'
    }
  } finally {
    sending.value = false
  }
}
</script>

<template>
  <section class="crypto-invoice" aria-labelledby="crypto-invoice-title">
    <h3 id="crypto-invoice-title">Учебный счёт · {{ invoice.asset }}</h3>
    <p role="status">{{ labels[invoice.status] }}</p>
    <template v-if="invoice.destination">
      <dl class="account topup-identifiers">
        <dt>К отправке</dt><dd>{{ invoice.amount }} {{ invoice.asset }}</dd>
        <dt>Сеть</dt><dd>{{ networkLabels[invoice.network] }}</dd>
      </dl>
      <label for="crypto-invoice-destination">Тестовый адрес</label>
      <div class="crypto-copy">
        <input id="crypto-invoice-destination" ref="address" class="code" :value="invoice.destination" readonly>
        <button type="button" @click="copyAddress">Копировать</button>
      </div>
      <p class="form-help" role="status">{{ copyStatus }}</p>
      <p v-if="waiting" class="form-help">{{ expiry }}</p>
      <p class="form-help">Подтверждения {{ invoice.confirmations }} / {{ invoice.required_confirmations }}</p>
      <p v-if="receipt" class="code">ID перевода {{ receipt }}</p>
      <button v-if="remaining && !receipt" class="primary" type="button" :disabled="sending" @click="openWallet">Открыть тестовый кошелёк</button>
    </template>
  </section>
  <dialog ref="wallet" class="mock-wallet" aria-labelledby="mock-wallet-title" @close="walletClosed">
    <h2 id="mock-wallet-title">Тестовый кошелёк · {{ invoice.asset }}</h2>
    <form @submit.prevent="sendTransfer">
      <label for="wallet-destination">Тестовый адрес</label>
      <input id="wallet-destination" class="code" :value="invoice.destination" readonly>
      <div class="pair">
        <div>
          <label for="wallet-asset">Актив</label>
          <select id="wallet-asset" v-model="asset" :disabled="!lab || sending"><option v-for="(_, item) in networks" :key="item">{{ item }}</option></select>
        </div>
        <div>
          <label for="wallet-network">Сеть</label>
          <select id="wallet-network" v-model="network" :disabled="!lab || sending"><option v-for="(label, code) in networkLabels" :key="code" :value="code">{{ label }}</option></select>
        </div>
      </div>
      <label for="wallet-amount">Сумма</label>
      <input id="wallet-amount" v-model="amount" type="text" inputmode="decimal" maxlength="48" required :readonly="!lab || sending">
      <p class="form-help" role="status">{{ walletStatus }}</p>
      <div class="topup-actions">
        <button class="primary" :disabled="sending || Boolean(receipt) || !waiting">Отправить тестовый перевод</button>
        <button type="button" @click="wallet.close()">Закрыть</button>
      </div>
    </form>
  </dialog>
</template>
