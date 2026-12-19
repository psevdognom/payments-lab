<script setup>
import { computed, onMounted, onScopeDispose, ref } from 'vue'
import { request, url } from '../api'
import { InvoiceStatus, WalletEvent } from '../codes'
import { common } from '../messages/common'
import { errors } from '../messages/errors'
import { invoiceStatuses, invoiceText } from '../messages/topups'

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

const waiting = computed(() => props.invoice.status === InvoiceStatus.AWAITING_TRANSFER)
const remaining = computed(() => waiting.value ? Math.max(0, Math.ceil((Date.parse(props.invoice.expires_at) - now.value) / 1000)) : 0)
const expiry = computed(() => remaining.value
  ? invoiceText.expiresIn(Math.floor(remaining.value / 60) + ':' + String(remaining.value % 60).padStart(2, '0'))
  : invoiceText.checkingExpiry)
const receipt = computed(() => props.invoice.transfer_id || transferId.value)

async function copyAddress() {
  try {
    await navigator.clipboard.writeText(props.invoice.destination)
    copyStatus.value = invoiceText.copied
  } catch {
    address.value?.select()
    copyStatus.value = invoiceText.copyManually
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
  recordWalletEvent(WalletEvent.OPENED, dialogId)
}

defineExpose({ openWallet, canOpen: computed(() => remaining.value && !receipt.value && !sending.value) })

function walletClosed() {
  if (!dialogId) return
  recordWalletEvent(WalletEvent.CLOSED, dialogId)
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
  walletStatus.value = invoiceText.sending
  const body = {
    asset: asset.value, network: network.value, amount: amount.value, destination: props.invoice.destination,
  }
  try {
    const path = '/api/topups/' + encodeURIComponent(props.paymentId) + '/simulate-transfer/'
    const { data } = await request(url(path, { buyer_id: props.buyerId }), { body, signal: controller.signal })
    if (controller.signal.aborted) return
    transferId.value = data.transfer_id
    walletStatus.value = invoiceText.sent(data.transfer_id)
    emit('refresh')
  } catch (error) {
    if (!controller.signal.aborted) {
      walletStatus.value = error.status ? error.message : errors.retryTransfer
    }
  } finally {
    sending.value = false
  }
}
</script>

<template>
  <section class="crypto-invoice" aria-labelledby="crypto-invoice-title">
    <h3 id="crypto-invoice-title">{{ invoiceText.heading }} · {{ invoice.asset }}</h3>
    <p role="status">{{ invoiceStatuses[invoice.status] }}</p>
    <template v-if="invoice.destination">
      <dl class="account topup-identifiers">
        <dt>{{ invoiceText.amountDue }}</dt><dd>{{ invoice.amount }} {{ invoice.asset }}</dd>
        <dt>{{ common.network }}</dt><dd>{{ networkLabels[invoice.network] }}</dd>
      </dl>
      <label for="crypto-invoice-destination">{{ invoiceText.address }}</label>
      <div class="crypto-copy">
        <input id="crypto-invoice-destination" ref="address" class="code" :value="invoice.destination" readonly>
        <button type="button" @click="copyAddress">{{ invoiceText.copy }}</button>
      </div>
      <p class="form-help" role="status">{{ copyStatus }}</p>
      <p v-if="waiting" class="form-help">{{ expiry }}</p>
      <p class="form-help">{{ invoiceText.confirmations }} {{ invoice.confirmations }} / {{ invoice.required_confirmations }}</p>
      <p v-if="receipt" class="code">{{ invoiceText.transferId }} {{ receipt }}</p>
      <button v-if="remaining && !receipt" class="primary" type="button" :disabled="sending" @click="openWallet">{{ common.openWallet }}</button>
    </template>
  </section>
  <dialog ref="wallet" class="mock-wallet" aria-labelledby="mock-wallet-title" @close="walletClosed">
    <h2 id="mock-wallet-title">{{ invoiceText.wallet }} · {{ invoice.asset }}</h2>
    <form @submit.prevent="sendTransfer">
      <label for="wallet-destination">{{ invoiceText.address }}</label>
      <input id="wallet-destination" class="code" :value="invoice.destination" readonly>
      <div class="pair">
        <div>
          <label for="wallet-asset">{{ invoiceText.asset }}</label>
          <select id="wallet-asset" v-model="asset" :disabled="!lab || sending"><option v-for="(_, item) in networks" :key="item">{{ item }}</option></select>
        </div>
        <div>
          <label for="wallet-network">{{ common.network }}</label>
          <select id="wallet-network" v-model="network" :disabled="!lab || sending"><option v-for="(label, code) in networkLabels" :key="code" :value="code">{{ label }}</option></select>
        </div>
      </div>
      <label for="wallet-amount">{{ common.amount }}</label>
      <input id="wallet-amount" v-model="amount" type="text" inputmode="decimal" maxlength="48" required :readonly="!lab || sending">
      <p class="form-help" role="status">{{ walletStatus }}</p>
      <div class="topup-actions">
        <button class="primary" :disabled="sending || Boolean(receipt) || !waiting">{{ invoiceText.send }}</button>
        <button type="button" @click="wallet.close()">{{ invoiceText.close }}</button>
      </div>
    </form>
  </dialog>
</template>
